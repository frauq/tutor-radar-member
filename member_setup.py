"""Пользователь входит и принимает приглашения сам. Сохраняются только проверенные беседы."""
import asyncio
from inspect import isawaitable
from pathlib import Path
import re
from urllib.parse import urlsplit

from playwright.async_api import Error as BrowserError

from source_policy import excluded_title, topic_for
from catalog import NETWORKS, group_address, invitation_url
from web_chats import (PICKER, START, WebChat, WebChatReader, chat_address,
                       load_web_chats, save_web_chats)


INSPECT = Path(__file__).with_name("web_catalog.js").read_text(encoding="utf-8")
STOP = {"challenge", "limited", "blocked"}
REASON = {
    "challenge":"Площадка запросила проверку пользователя",
    "limited":"Площадка ограничила частоту запросов",
    "blocked":"Доступ не подтверждён",
    "expired":"Приглашение устарело",
    "pending":"Заявка на рассмотрении",
    "channel":"Это приглашение в канал",
    "mismatch":"Название отличается от каталога",
    "duplicate":"Беседа уже подключена",
}


async def _command(ask, prompt):
    while True:
        try:
            if ask is None:
                result = await asyncio.to_thread(input, prompt)
            else:
                result = ask(prompt)
                if isawaitable(result):
                    result = await result
        except EOFError:
            return "q"
        command = result.strip().lower()
        if command in ("", "s", "r", "q"):
            return command
        print("Нажмите Enter для проверки, r для повтора, s для пропуска или q для выхода.")


async def _visit(page, url):
    response = await page.goto(url, wait_until="domcontentloaded", timeout=35000)
    if response and response.status >= 400:
        return {404:"expired", 410:"expired", 429:"limited"}.get(response.status,"blocked")
    return None


async def _state(page, row):
    names = [row["name"], row.get("invite_title",row["name"]), *row.get("aliases",[])]
    info = await page.evaluate(INSPECT, {"rows":[{"key":row["key"],"names":names}],"invite":True})
    return info["state"], names


def _direct_group(platform, url):
    # Не сохраняем фрагменты, метки приглашения и составные адреса с несколькими собеседниками.
    if not group_address(platform, url):
        return False
    parsed = urlsplit(url)
    if parsed.fragment:
        return False
    if platform == "max":
        return not parsed.query and bool(re.fullmatch(r"/(?:(?:chat|chats)/)?-[1-9]\d{0,18}/?",parsed.path))
    if not parsed.query:
        return parsed.path.startswith("/im/convo/")
    return parsed.path in ("/im","/im/") and bool(re.fullmatch(r"(sel|peer|peer_id)=(c)?[0-9]+",parsed.query))


def _identity(chat):
    """Адреса ВК с sel=c55 и /im/convo/2000000055 обозначают одну и ту же беседу."""
    parsed = urlsplit(chat.url)
    if not _direct_group(chat.platform,chat.url):
        return chat.platform, chat.url
    ident = parsed.query.partition("=")[2] if parsed.query else parsed.path.rstrip("/").rsplit("/",1)[1]
    if chat.platform == "vk" and ident.startswith("c"):
        ident = str(2_000_000_000 + int(ident[1:]))
    return chat.platform, ident


async def _confirmed(page, row, names):
    platform = row["platform"]
    address = chat_address(platform,page.url)
    if not _direct_group(platform,address):
        return None
    choice = await page.evaluate(PICKER, {"auto":True,"names":names})
    if (not choice or chat_address(platform,page.url) != address or excluded_title(choice["name"])
            or row.get("candidate") and not topic_for(choice["name"])):
        return None
    # Для MAX это также требует видимого числа участников в шапке открытой группы.
    if platform == "max" and choice["feed"] != ".openedChat .history .scrollListContent--bottom":
        return None
    try:
        chat = WebChat(platform,address,**choice,country=row.get("country"),catalog_id=row["key"])
    except ValueError:
        return None
    result = await WebChatReader(page.context,[chat])._extract(page,chat)
    if chat_address(platform,page.url) != address:
        return None
    if result.get("texts") or (result.get("error")=="empty" and chat.feed in {
        ".ConvoMain .ConvoHistory__flow",".openedChat .history .scrollListContent--bottom"
    }):
        return chat
    return None


async def _join_manually(page, row, ask, chats, path):
    command = "r"
    while True:
        if command == "r":
            state = await _visit(page,invitation_url(row))
            if state:
                return state
        state, _ = await _state(page,row)
        if state in STOP:
            return state
        command = await _command(ask,"Откройте нужную беседу в этой вкладке. "
                                  "Enter — проверить, r — открыть приглашение снова, s — пропуск, q — выход: ")
        if command == "q" or page.is_closed():
            return "q"
        state, names = await _state(page,row)
        if state in STOP:
            return state
        if command == "s":
            return "skip"
        if command == "r":
            continue
        if state in REASON:
            return state
        chat = await _confirmed(page,row,names) if not state else None
        if (not chat and row.get("candidate") and not state and ask is None
                and _direct_group(row["platform"],chat_address(row["platform"],page.url))):
            # У дополнительных рекомендаций из форумов бывает известно лишь описание.
            actual=await asyncio.to_thread(input,"Проверьте группу. Введите точное название из шапки "
                                                  "этой беседы или Enter для пропуска: ")
            actual=actual.strip()
            if not actual:
                return "skip"
            chat=await _confirmed(page,row,[actual])
        if not chat:
            print("Группа не подтверждена. Дождитесь открытия беседы и проверьте название.")
            continue
        identity = _identity(chat)
        if any(_identity(c) == identity for c in chats):
            return "duplicate"
        save_web_chats(path,[*chats,chat])
        chats.append(chat)
        print(f"Подключена группа «{chat.name}».",flush=True)
        return "ok"


async def setup(page, rows, path, *, ask=None) -> int:
    """Обходит только непривязанные приглашения. Повторный запуск продолжает настройку."""
    chats = load_web_chats(path)
    requested = {r["key"] for r in rows}
    existing = {c.catalog_id for c in chats}
    print("Вход и вступление выполняются вручную в браузере. В консоль вводите только команды.")
    for platform, label in NETWORKS.items():
        todo = [r for r in rows if r["platform"]==platform and r["key"] not in existing]
        if not todo:
            continue
        try:
            while True:
                state = await _visit(page,START[platform])
                if not state:
                    state, _ = await _state(page,todo[0])
                if state in STOP or state == "expired":
                    print(f"{label} · {REASON[state]}. Настройка площадки остановлена.")
                    command = "s"
                    break
                command = await _command(ask, f"{label} · Войдите в рабочий профиль. "
                                          "Enter — продолжить, r — повтор, s — пропуск площадки, q — выход: ")
                if command == "r":
                    state, _ = await _state(page,todo[0])
                    if state in STOP:
                        print(f"{label} · {REASON[state]}. Настройка площадки остановлена.")
                        command = "s"
                if command!="r":
                    break
            if command == "q" or page.is_closed():
                break
            if command == "s":
                continue
            state, _ = await _state(page,todo[0])
            if state in STOP:
                print(f"{label} · {REASON[state]}. Настройка площадки остановлена.")
                continue
            for index, row in enumerate(todo,1):
                print(f"{label} · {index}/{len(todo)} · {row.get('invite_title',row['name'])}", flush=True)
                result = await _join_manually(page,row,ask,chats,path)
                if result in REASON:
                    print(REASON[result])
                if result in STOP or result=="q":
                    break
            if result=="q":
                break
        except BrowserError:
            print(f"{label} · Вкладка недоступна. Настройку можно продолжить повторным запуском.")
            if page.is_closed():
                break
    total = len(requested & {c.catalog_id for c in chats})
    print(f"Сохранено привязок из каталога — {total} из {len(requested)}.",flush=True)
    return 0 if total else 2
