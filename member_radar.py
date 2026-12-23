"""Одна вкладка для групп, к которым подключены отдельные рабочие профили."""
import asyncio
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from urllib.parse import urlsplit

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError
from aiogram.utils.token import TokenValidationError
from dotenv import dotenv_values
from playwright.async_api import Error as BrowserError

from bot_api import ConfigError, Radar, normal, positive, daily_leads, completed_days
from activity import Activity, INVITE, scan_priority
from member_auto import Joiner, login, approved_rows, DEFER, active_chat, RETIRED
from job_boards import published, MSK
from source_policy import excluded_title, topic_for
from niches import Preferences, SUBJECTS, COUNTRIES
from catalog import catalog_rows, group_address, TOPICS
from quiet_chats import quiet_chat
from setup_menu import setup_dispatcher
from social import SocialMessage, Source, SourceError
from store import открыть, отпечаток, load_preferences, save_preferences
from web_chats import browser_session, load_web_chats, WebChatReader, chat_address

LABELS = {"vk":"ВК","max":"MAX"}
ALL_LABELS = {**LABELS,"telegram":"Telegram","sites":"Сайты"}
STOP = {"limited":"ограничение частоты", "blocked":"доступ не подтверждён",
        "login":"нужно войти", "challenge":"проверка на сайте", "tab":"вкладка закрылась"}
IDENTITY = "tutor-radar-member-v1"
GUARD = """() => {
    const visible = q => [...document.querySelectorAll(q)].some(el=>el.getClientRects().length);
    if (visible('iframe[src*="captcha"],[data-testid*="captcha"],[id="captcha"]')) return 'challenge';
    if (visible('input[autocomplete="username"],input[autocomplete="current-password"],input[type="tel"]')) return 'login';
    const notices=[...document.querySelectorAll('[role=alert], [role=dialog], .errorPage, .modal')]
        .map(n=>n.innerText).join(' ');
    if (/слишком много запросов|слишком часто|превышен лимит/i.test(notices)) return 'limited';
    if (/подтвердите,? что вы не робот|проверка безопасности/i.test(notices)) return 'challenge';
    return null;
}"""


def validate_directory(folder):
    marker = folder / ".member-profile"
    if folder.is_symlink() or (folder/".radar-browser").is_symlink():
        raise ConfigError("Нужна отдельная папка рабочего профиля.")
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    if not marker.exists() and not any(folder.iterdir()):
        marker.write_text(IDENTITY, encoding="ascii")
    if not marker.is_file() or marker.read_text(encoding="ascii") != IDENTITY:
        raise ConfigError("Папка не принадлежит серверной версии. Выберите пустой каталог MEMBER_DATA.")


def norm_title(s):
    return re.sub("[^a-zа-я0-9]", "",normal(s))


def bindings(rows, path, retired=()):
    catalog={row["key"]:row for row in rows}
    chats=load_web_chats(path)
    keys=set()
    addresses=set()
    kept=[]
    for c in chats:
        if c.catalog_id in retired or not active_chat(c):
            continue
        row=catalog.get(c.catalog_id)
        if row and (row.get("topic")=="parents" or row.get("candidate") and not topic_for(c.name)):
            continue
        kept.append(c)
        if (row is None or c.platform!=row["platform"] or c.catalog_id in keys or c.url in addresses
                or not group_address(c.platform,c.url) or not norm_title(c.name)):
            raise ConfigError("Привязка не соответствует списку групп. Проверьте рабочий профиль.")
        allowed=[row["name"],row.get("invite_title",row["name"]),*row.get("aliases",[])]
        if not row.get("candidate") and norm_title(c.name) not in {norm_title(n) for n in allowed}:
            raise ConfigError("Название привязки изменилось. Нужна повторная проверка группы.")
        keys.add(c.catalog_id)
        addresses.add(c.url)
    return kept


async def single_tab(context):
    pages = list(context.pages)
    if len(pages)>1:
        raise ConfigError("В рабочем профиле открыто несколько вкладок. Оставьте одну и повторите запуск.")
    return pages[0] if pages else await context.new_page()


def discovered_entry(url,topic):
    if not isinstance(url,str) or not INVITE.fullmatch(url) or topic not in TOPICS:
        raise ConfigError("Некорректное приглашение в очереди найденных групп.")
    key=sha256(url.encode()).hexdigest()[:16]
    platform="vk" if urlsplit(url).hostname=="vk.me" else "max"
    return dict(key=key,url=url,name=f"{TOPICS[topic]} · {key[:6]}",platform=platform,
                topic=topic,candidate=True,discovered=True)


def discovered_rows(folder, retired=None):
    path=folder/"discovered.json"
    if not path.exists():
        return []
    records=json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(records,dict):
        raise ConfigError("Проверьте очередь найденных групп.")
    if retired is not None:
        retired.update(sha256(url.encode()).hexdigest()[:16] for url,topic in records.items() if topic=="parents")
    return [discovered_entry(url,topic) for url,topic in records.items() if topic!="parents" and sha256(url.encode()).hexdigest()[:16] not in RETIRED]


def register_discoveries(join,rows,additions):
    # Сначала сохраняем очередь. Любая записанная привязка будет распознана после сбоя.
    if not additions:
        return
    records={r["url"]:r["topic"] for r in [*join.rows,*additions] if r.get("discovered")}
    path=join.path.parent/"discovered.json"
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding="utf-8")
    tmp.replace(path)
    join.rows.extend(additions)
    if rows is not join.rows:
        rows.extend(additions)


class VisibleTexts(list):
    """Метки принадлежат ровно тому же снимку ленты, что и текст."""
    def __init__(self,batch):
        super().__init__(batch["texts"])
        self.dates=batch.get("dates",[])


def dated_texts(texts,today):
    dates=getattr(texts,"dates",[])
    for index,text in enumerate(texts):
        label=dates[index].strip().lower() if index<len(dates) else ""
        if re.fullmatch(r"\d\d\.\d\d",label):
            label+="."+str(today.year-(today.month==1 and label.endswith(".12")))
        day=published(label,today) if re.fullmatch(
            r"сегодня|вчера|\d{1,2} [а-я]+(?: 20\d\d)?|\d\d\.\d\d\.20\d\d",label) else None
        yield text,day


class MemberScan:
    def __init__(self, chats, radar, *, quiet=False, pause=3, settle=0.8, timeout=14,auto_new=True):
        self.chats = chats
        self.radar = radar
        self.pause, self.settle, self.timeout = pause, settle, timeout
        self.quiet=quiet
        self.auto_new=auto_new
        self.organized=set()
        self.stopped={}
        self.failed_until={}
        self.activity=Activity(radar.db)
        self.radar.counts.update(member=True, bot_only=False)
        self.set_groups(chats)

    def set_groups(self,chats):
        self.chats=chats
        for platform in LABELS:
            self.radar.counts[platform]=sum(c.platform==platform for c in chats)

    def clean_local(self):
        self.radar.clean_local()

    async def visit(self, page, reader, chat, *, opened=False):
        # Обычный переход внутри одной вкладки. Данные страницы проверяются заново после каждого перехода.
        try:
            response=None
            if not opened or chat_address(chat.platform,page.url)!=chat.url:
                response=await page.goto(chat.url,wait_until="domcontentloaded",timeout=30000)
            if response is not None and response.status>=400:
                return {401:"login",403:"blocked",429:"limited"}.get(response.status,"error"),[]
            end=time.monotonic()+self.timeout
            empty_at=None
            while time.monotonic()<end:
                if page.is_closed():
                    return "tab",[]
                if urlsplit(page.url).hostname in {"id.vk.com","id.vk.ru","login.vk.com","login.vk.ru"}:
                    return "login",[]
                warning=await page.evaluate(GUARD)
                if warning:
                    return warning,[]
                batch=await reader._extract(page,chat,latest=True)
                if batch.get("error")=="empty":
                    empty_at=empty_at or time.monotonic()
                    if time.monotonic()-empty_at>=min(self.timeout/2,2.5):
                        return "empty",[]
                else:
                    empty_at=None
                if batch.get("texts"):
                    if self.settle:
                        await asyncio.sleep(self.settle)
                        batch=await reader._extract(page,chat,latest=True)
                    if batch.get("texts") and chat_address(chat.platform,page.url)==chat.url:
                        return "read",VisibleTexts(batch)
                await asyncio.sleep(min(.3,self.timeout/5))
            return "error",[]
        except BrowserError:
            return ("tab" if page.is_closed() else "error"),[]

    async def cycle(self,page,*,diagnostic=False,join=None,rows=None):
        if not diagnostic:
            self.clean_local()
        reader=WebChatReader(page.context,self.chats)
        report={p:dict(bound=self.radar.counts[p],read=0,empty=0,error=0,skipped=0,texts=0,
                       quiet=0,stop=self.stopped.get(p)) for p in LABELS}
        start=time.monotonic()
        profile=load_preferences(self.radar.db,self.radar.owner)
        if diagnostic:
            report["preview"]={p:dict(matches=0,unique=0) for p in LABELS}
            fingerprints=set()
            today=datetime.now(MSK).date()
            recent=set()
            report["window"]={p:dict(yesterday=0,today=0,undated=0,active=0,productive=0) for p in LABELS}
        ordered=self.chats
        if profile and not diagnostic:
            ranking=self.activity.rows(self.chats,profile)
            score={r["key"]:scan_priority(r) for r in ranking}
            ordered=sorted(self.chats,key=lambda c:score[c.catalog_id])

        async def read_one(chat,*,opened=False):
            p=chat.platform
            rec=report[p]
            source=chat.source
            key=f"{p}:{source.identifier}"
            if p in self.stopped or time.monotonic()<self.failed_until.get(key,0):
                rec["skipped"]+=1
                self.radar.status[key]="ошибка"
                return
            if len(page.context.pages)!=1:
                raise ConfigError("Обход остановлен, так как открылась дополнительная вкладка.")
            status,texts=await self.visit(page,reader,chat,opened=opened)
            if status in STOP:
                rec["stop"]=self.stopped[p]=status
                status="error"
            rec[status]+=1
            if status=="error":
                self.radar.status[key]="ошибка"
                self.failed_until[key]=time.monotonic()+300
                return
            self.radar.status[key]="доступен" if status=="read" else "пусто"
            rec["texts"]+=len(texts)
            if diagnostic:
                src=self.radar.scoped(source)
                if src is not None:
                    preview=report["preview"][p]
                    window=report["window"][p]
                    active=productive=False
                    for text,day in dated_texts(texts,today):
                        current=day in (today,today-timedelta(days=1))
                        active |= current
                        if not self.radar.matches(src,SocialMessage("preview",text,chat.url),None):
                            continue
                        preview["matches"]+=1
                        fingerprint=отпечаток(text)
                        if day is None:
                            window["undated"]+=1
                        if current and fingerprint not in recent:
                            recent.add(fingerprint)
                            window["today" if day==today else "yesterday"]+=1
                            productive=True
                        if fingerprint not in fingerprints:
                            fingerprints.add(fingerprint)
                            preview["unique"]+=1
                    window["active"]+=int(active)
                    window["productive"]+=int(productive)
                return
            received=datetime.now(MSK).date()
            texts=[text for text,day in dated_texts(texts,received)
                   if day is None or day in (received,received-timedelta(days=1))]
            with self.radar.db:
                self.radar.mark_read(p)
                profile=load_preferences(self.radar.db,self.radar.owner)
                initial=True
                if profile and self.radar.scoped(source) is not None:
                    initial=self.activity.observe(chat,texts,profile)
                for text in texts:
                    self.radar.put(source,SocialMessage("web-"+отпечаток(text),text,chat.url),initial=initial)
            if self.quiet and key not in self.organized:
                if await quiet_chat(page,chat):
                    self.organized.add(key)
            if key in self.organized:
                rec["quiet"]+=1

        for i,chat in enumerate(ordered):
            if i and self.pause and chat.platform not in self.stopped:
                await asyncio.sleep(self.pause)
            await read_one(chat)

        if join is not None and not diagnostic:
            await self.expand(page,join,rows,report,read_one)
        if not diagnostic:
            profile=load_preferences(self.radar.db,self.radar.owner)
            if profile:
                selected=[c for c in self.chats if self.radar.scoped(c.source) is not None]
                report["activity"]=self.activity.rows(selected,profile)
                self.radar.counts["activity"]=report["activity"][:5]
        report.update(seconds=round(time.monotonic()-start,1),updated=int(time.time()),diagnostic=diagnostic)
        return report

    async def expand(self,page,join,rows,report,read_one):
        """При успешном вступлении читаем открытую ленту до перехода к следующей ссылке."""
        join.stopped.update(self.stopped)
        bound={c.catalog_id for c in self.chats}
        added=[]

        async def connected(chat):
            update_metadata(self.radar,rows,[chat])
            self.set_groups(list(join.chats))
            bound.add(chat.catalog_id)
            report[chat.platform]["bound"]+=1
            added.append(chat.catalog_id)
            await read_one(chat,opened=True)
            join.stopped.update(self.stopped)

        def needs_visit(row):
            if row["key"] in bound or row["platform"] in join.stopped:
                return False
            old=join.state.get(row["key"])
            if not old:
                return True
            if old["status"] in STOP or old["status"]=="error":
                return time.time()-old["checked"]>=300
            return False

        base=[r for r in join.rows if not r.get("discovered") and needs_visit(r)]
        await join.batch(page,rows=base,on_connected=connected)
        # Заявки проверяются и при отключённом поиске. Повторных нажатий нет.
        await join.batch(page,only_check=True,on_connected=connected)
        waiting=[]
        if self.auto_new:
            waiting=sorted((r for r in join.rows if r.get("discovered") and needs_visit(r)),
                           key=lambda r:join.state.get(r["key"],{}).get("checked",0))
            picks=self.activity.auto_candidates(rows)
            candidates=[discovered_entry(r["url"],r["topic"]) for r in picks]
            eligible=[r for r in candidates if r["platform"] not in join.stopped and r["key"] not in RETIRED]
            unvisited=[r for r in waiting if r["key"] not in join.state]
            retries=[r for r in waiting if r["key"] in join.state]
            fresh=eligible[:max(0,2-len(unvisited))]
            register_discoveries(join,rows,fresh)
            await join.batch(page,rows=(unvisited+fresh+retries)[:2],on_connected=connected)
            waiting=[r for r in waiting+candidates if r["key"] not in RETIRED and (r["key"] not in join.state or needs_visit(r))]
        self.stopped.update(join.stopped)
        for p,status in join.stopped.items():
            report[p]["stop"]=status
        discovered={r["key"] for r in join.rows if r.get("discovered")}
        active_ids={r["key"] for r in join.rows}
        report["invites"]=sum(k in active_ids and k not in bound and s["status"] in DEFER for k,s in join.state.items())
        report["auto"]=dict(joined=len(discovered.intersection(added)),total=len(discovered & bound),
                            queued=len(waiting),enabled=self.auto_new,
                            review=sum(s["status"] in {"review","mismatch"} and k in active_ids and k not in bound
                                       for k,s in join.state.items()))


def print_report(report):
    for p,label in LABELS.items():
        row=report[p]
        print(f"{label} · привязано {row['bound']}, читается {row['read']+row['empty']}, с текстом {row['read']}, пусто {row['empty']}, "
              f"ошибок {row['error']}, пропущено {row['skipped']}, текстов {row['texts']}", flush=True)
        if row.get("stop"):
            print(f"{label} · {STOP[row['stop']]}. Проверка приостановлена до перезапуска.", flush=True)
    print(f"Проход за {report['seconds']} с. Завершён "
          + time.strftime("%Y-%m-%d %H:%M:%S",time.localtime(report['updated'])),flush=True)
    if report.get("cycle_seconds"):
        print(f"От начала предыдущего обхода до начала этого — {report['cycle_seconds']} с.",flush=True)
    if "preview" in report:
        preview=report["preview"]
        counts=", ".join(f"{label} {preview[p]['matches']}" for p,label in LABELS.items())
        number=sum(row["unique"] for row in preview.values())
        print(f"Проба фильтров на видимой ленте · {counts}, после удаления повторов {number}. "
              "Без отправки и записи в суточную статистику.",flush=True)
    for platform,window in report.get("window",{}).items():
        print(f"{LABELS[platform]} · за два дня активных групп {window['active']}, с уникальными заявками {window['productive']}. "
              f"Вчера {window['yesterday']}, сегодня {window['today']}. Совпадений без даты вне подсчёта {window['undated']}.",flush=True)
    if "invites" in report:
        print(f"Вступление · ждём одобрения или подтверждения {report['invites']}",flush=True)
    if "auto" in report:
        a=report["auto"]
        print(f"Найденные группы · подключено {a['total']}, за проход +{a['joined']}, "
              f"в очереди {a['queued']}. Требуют ручной проверки среди всех приглашений — {a['review']}.",flush=True)


def update_metadata(radar,rows,chats):
    index={r["key"]:r for r in rows}
    for c in chats:
        row=index[c.catalog_id]
        radar.metadata[c.platform+":"+normal(c.name)]={"topic":row["topic"],"country":row.get("country"),
                                                       "names":[row["name"],*row.get("aliases",[])]}


async def rounds(folder, scan, interval, *, once=False, join=None, rows=None, browser_home=None):
    previous=None
    while True:
        started=time.monotonic()
        # После обхода Chromium закрывается, освобождая память до следующего прохода.
        async with browser_session(browser_home or folder,background=True) as context:
            page=await single_tab(context)
            stats=await scan.cycle(page,diagnostic=once,join=join,rows=rows)
        if previous is not None:
            stats["cycle_seconds"]=round(started-previous,1)
        previous=started
        tmp=folder/"status.tmp"
        tmp.write_text(json.dumps(stats,ensure_ascii=False),encoding="utf-8")
        tmp.replace(folder/"status.json")
        if "activity" in stats:
            temp=folder/"activity.tmp"
            temp.write_text(json.dumps(stats["activity"],ensure_ascii=False,indent=2),encoding="utf-8")
            temp.replace(folder/"activity.json")
        print_report(stats)
        if once:
            return int(any(stats[p]["error"] or stats[p]["skipped"] or
                           stats[p]["bound"] and not (stats[p]["read"] or stats[p]["empty"]) for p in LABELS))
        if not scan.chats and not stats.get("invites") and not stats.get("auto",{}).get("queued"):
            if join is None or not any(s["status"]=="error" for s in join.state.values()):
                logging.warning("Нет доступных групп. Проверьте авторизацию и приглашения через --setup и --more.")
                return 2
        if scan.chats and all(c.platform in scan.stopped for c in scan.chats) and not stats.get("invites"):
            logging.warning("Все настроенные площадки приостановлены. Проверьте вход и журнал перед перезапуском.")
            await asyncio.Event().wait()
        await asyncio.sleep(interval)


def local_filters(settings):
    def options(key,choices):
        selected=frozenset(s.strip() for s in settings.get(key,"").split(",") if s.strip())
        if selected-set(choices):
            raise ConfigError(f"Недопустимое значение {key}. Допустимы " + ", ".join(choices))
        return selected
    unknown=settings.get("ALLOW_UNKNOWN_FORMAT","yes")
    if unknown not in ("yes","no"):
        raise ConfigError("ALLOW_UNKNOWN_FORMAT принимает yes или no.")
    return Preferences(options("SUBJECTS",SUBJECTS),options("COUNTRIES",COUNTRIES),unknown=="yes")


def preview_profile(folder,settings):
    """При диагностике берём сохранённые фильтры этого получателя без изменения рабочей базы."""
    path=folder/"leads.sqlite3"
    recipient=settings.get("LEAD_RECIPIENT_ID","")
    if settings.get("BOT_TOKEN") and recipient and path.is_file():
        owner=positive(recipient,"LEAD_RECIPIENT_ID")
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            profile=load_preferences(db,owner)
            if profile is not None:
                return profile
    return local_filters(settings)


def daily(folder, settings):
    path=folder/("leads.sqlite3" if settings.get("BOT_TOKEN") else "local-leads.sqlite3")
    if not path.is_file():
        print("Данных по заявкам пока нет. Начните мониторинг.")
        return 2
    with closing(открыть(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lead_events'").fetchone():
            print("Счётчик начнёт работать после запуска новой версии.")
            return 2
        print("Уникальные заявки за последние 24 часа · новые / первый снимок / отправлено новых")
        now=int(time.time())
        counts=daily_leads(db,now)
        for p,label in ALL_LABELS.items():
            row=counts.get(p,dict(new=0,history=0,delivered=0))
            print(f"{label} · {row['new']} / {row['history']} / {row['delivered']}")
        total=sum(row["new"] for row in counts.values())
        print(f"Всего новых · {total}. До 50 осталось {max(0,50-total)}, до 100 осталось {max(0,100-total)}.")
        days=completed_days(db,now)
        if days:
            print("Последние 7 завершённых дней по Москве · только дни с данными")
            for label,row in days.items():
                hours=", ".join(f"{name} {row['hours'][p]}/24" for p,name in ALL_LABELS.items() if p in row["hours"])
                print(f"{label} · новых {row['new']}, из них отправлено {row['delivered']} · "
                      f"часов с успешной проверкой — {hours or 'нет данных'}")
            print("Час учитывается, если за него удалось проверить хотя бы один источник площадки.")
    return 0


def top(folder):
    path=folder/"activity.json"
    tg=folder/"tg-status.json"
    results=json.loads(path.read_text("utf8")) if path.exists() else []
    if tg.exists():
        results+=json.loads(tg.read_text("utf8")).get("activity",[])
    if not results:
        print("Пока нет завершённого обхода с выбранными фильтрами.")
        return 2
    print("За семь дней · новые заявки / новые тексты / реклама · проверки · история при подключении")
    for r in sorted(results,key=lambda r:(-r["leads"],-r["new"],r["name"])):
        if excluded_title(r["name"]) or r.get("key") in RETIRED:
            continue
        print(f"{ALL_LABELS[r['platform']]} · {r['name']} · {r['leads']} / {r['new']} / {r['ads']} · "
              f"{r['samples']} · {r['initial_leads']} из {r['initial']}")
    return 0


def local_leads(folder):
    path=folder/"local-leads.sqlite3"
    if not path.exists():
        print("Результатов локального поиска пока нет.")
        return 2
    with closing(открыть(path)) as db:
        for src,body in db.execute("SELECT source,message FROM outbox ORDER BY rowid DESC LIMIT 25"):
            src,msg=json.loads(src),json.loads(body)
            if excluded_title(src["name"]):
                continue
            text="".join(c for c in msg['text'] if c.isprintable() or c=="\n")
            print(f"\n{ALL_LABELS[src['platform']]} · {src['name']}\n{text}\n{msg['url']}")
    return 0


def recommendations(folder,settings,rows):
    path=folder/("leads.sqlite3" if settings.get("BOT_TOKEN") else "local-leads.sqlite3")
    if not path.exists():
        return []
    with closing(открыть(path)) as db:
        return Activity(db).discover(rows)


def add_recommendation(folder,choices,number,topic="tutoring",country=None):
    if not 1<=number<=len(choices):
        raise ConfigError("Выберите номер из списка.")
    url=choices[number-1]["url"]
    if not INVITE.fullmatch(url):
        raise ConfigError("Ссылка не является приглашением в чат ВК или MAX.")
    if topic=="parents" or topic not in TOPICS or country is not None and country not in COUNTRIES:
        raise ConfigError("Неизвестная тема или страна.")
    directory=folder/"selected"
    directory.mkdir(exist_ok=True,mode=0o700)
    path=directory/"chat_catalog.json"
    rows=catalog_rows(directory) if path.exists() else []
    if len(rows)>=200 or any(row["url"]==url for row in rows):
        raise ConfigError("Список заполнен или приглашение уже есть в нём.")
    platform="vk" if urlsplit(url).hostname=="vk.me" else "max"
    rows.append(dict(platform=platform,name="Рекомендация из беседы "+str(len(rows)+1),
                     url=url,evidence=url,candidate=True,topic=topic,country=country))
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")
    tmp.replace(path)
    return catalog_rows(directory)[-1]


async def run(root,settings,mode):
    folder=Path(settings.get("MEMBER_DATA") or root/"member-data")
    validate_directory(folder)
    if mode=="--vps-login":
        # The graphical step exits before systemd starts the headless browser.
        async with browser_session(folder,background=False) as ctx:
            page=await single_tab(ctx)
            for p,label in LABELS.items():
                if not await login(page,p):
                    print(f"{label} · вход не подтверждён. Повторите подключение.",flush=True)
                    return 2
        # --run uses the journal to distinguish a new web setup from sites-only mode.
        try:
            with (folder/"invites.json").open("x",encoding="utf8") as journal:
                journal.write("{}")
        except FileExistsError:
            pass
        return 0
    if mode=="--tg-login":
        import edu_telegram
        return await edu_telegram.login(folder,settings)
    if mode in {"--tg-check","--sites-check"}:
        with closing(открыть(":memory:")) as db:
            save_preferences(db,0,preview_profile(folder,settings))
            radar=Radar(db,0,{},topic=settings.get("CHAT_TOPIC",""),query=settings.get("CHAT_QUERY",""))
            if mode=="--sites-check":
                import job_boards
                return await job_boards.monitor(folder,radar,audit=True)
            import edu_telegram
            path=folder/("leads.sqlite3" if settings.get("BOT_TOKEN") else "local-leads.sqlite3")
            if path.is_file():
                with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as old:
                    if old.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_offsets'").fetchone():
                        db.executemany("INSERT OR REPLACE INTO source_offsets(source,position) VALUES (?,?)",
                                       old.execute("SELECT source,position FROM source_offsets WHERE source LIKE 'tg-origin:%'"))
            return await edu_telegram.monitor(root,folder,settings,radar,audit=True)
    if mode=="--daily":
        return daily(folder,settings)
    sites=settings.get("SITES_ENABLED","no")
    if sites not in {"yes","no"}:
        raise ConfigError("SITES_ENABLED принимает yes или no.")
    use_sites=mode=="--sites" or (sites=="yes" and mode in {"--start","--run"})
    solo=mode in {"--tg","--sites"}
    telegram=settings.get("TELEGRAM_ENABLED","no")
    if telegram not in {"yes","no"}:
        raise ConfigError("TELEGRAM_ENABLED принимает yes или no.")
    use_tg=mode=="--tg" or (telegram=="yes" and mode in {"--start","--run"})
    if use_tg:
        import edu_telegram
        groups=edu_telegram.load_groups(root)
    path=folder/"bindings.json"
    if mode=="--top":
        return top(folder)
    if mode=="--leads":
        return local_leads(folder)
    rows=catalog_rows(root) if not solo else []
    extras=[]
    if not solo and (root/"more"/"chat_catalog.json").exists():
        extras=catalog_rows(root/"more")
    bundled=rows+extras
    if not solo and (folder/"selected"/"chat_catalog.json").exists():
        extras+=[r for r in catalog_rows(folder/"selected") if r["key"] not in RETIRED]
    retired=set()
    auto_rows=discovered_rows(folder,retired) if not solo else []
    extras+=auto_rows
    all_rows=rows+extras
    extras=[r for r in extras if r.get("topic")!="parents"]
    if mode in {"--discover","--add"}:
        choices=recommendations(folder,settings,all_rows)
        if not choices:
            print("За семь дней пока нет новых тематических приглашений.")
            return 0
        print("Рекомендации за семь дней. Частота заявок внутри этих бесед пока неизвестна.")
        for n,r in enumerate(choices,1):
            print(f"{n}. {r['url']} · групп с упоминанием {r['groups']} · разных текстов {r['mentions']}")
        if mode=="--discover":
            return 0
        number=(await asyncio.to_thread(input,"Номер приглашения для ручной проверки или Enter для выхода — ")).strip()
        if not number:
            return 0
        if not number.isdecimal():
            raise ConfigError("Ожидается номер приглашения.")
        category=(await asyncio.to_thread(input,"Тема группы (tutoring, exam, exchange) и код страны "
                                           "через пробел. Enter — tutoring без указания страны. ")).strip().split()
        if len(category)>2:
            raise ConfigError("Введите тему и при необходимости код страны.")
        extras=[add_recommendation(folder,choices,int(number),*category)]
        all_rows+=extras
        mode="--more"
    if mode=="--status":
        report=folder/"status.json"
        tg=folder/"tg-status.json"
        site_status=folder/"sites-status.json"
        if site_status.exists():
            last=json.loads(site_status.read_text("utf8"))
            print("Заказы · "+time.strftime("%Y-%m-%d %H:%M:%S",time.localtime(last["updated"]))+
                  f" · проверено страниц {last['checked']}, ошибок {last['failed']}, "
                  f"сегодня и вчера {last['fresh']}, добавлено {last['matched']}.")
        if tg.exists():
            data=json.loads(tg.read_text("utf8"))
            print("Последний завершённый проход Telegram · "+
                  time.strftime("%Y-%m-%d %H:%M:%S",time.localtime(data["updated"])))
            print(f"Групп {data['bound']}, доступно {data['read']+data['empty']}, "
                  f"с новыми текстами {data['read']}, без новых текстов {data['empty']}, "
                  f"ошибок {data['error']}, текстов {data['texts']}, за {data['seconds']} с.")
        if not report.exists():
            if tg.exists() or site_status.exists():
                return 0
            print("Завершённых проходов ещё нет.")
            return 2
        print("Последний завершённый проход")
        print_report(json.loads(report.read_text("utf8")))
        return 0
    chats=bindings(all_rows,path,retired) if not solo else []
    if not solo and mode not in {"--check","--login"} and path.exists() and len(chats)!=len(load_web_chats(path)):
        # Храним локальную копию старых привязок. Никакого выхода из бесед на сайтах.
        from web_chats import save_web_chats
        backup=folder/"bindings.before-subject-filter.json"
        if not backup.exists():
            backup.write_bytes(path.read_bytes())
        save_web_chats(path,chats)
        print("Исключены устаревшие и непрофильные источники. Список сохранён локально.")
    if mode in {"--setup","--login","--more"}:
        from member_setup import setup
        from web_chats import START
        async with browser_session(folder,background=False) as ctx:
            page=await single_tab(ctx)
            if mode=="--login":
                for p,label in LABELS.items():
                    await page.goto(START[p],wait_until="domcontentloaded",timeout=30000)
                    await asyncio.to_thread(input,f"{label} · войдите в рабочий профиль в окне браузера. Затем нажмите Enter здесь. ")
                return 0
            return await setup(page,extras if mode=="--more" else rows,path)
    join=None
    auto_new=settings.get("AUTO_NEW","yes")
    if auto_new not in {"yes","no"}:
        raise ConfigError("AUTO_NEW принимает yes или no.")
    if mode=="--start" or (mode=="--run" and ((folder/"invites.json").exists() or chats)):
        join=Joiner(folder,approved_rows(bundled)+auto_rows)
    if mode=="--start":
        async with browser_session(folder,background=False) as ctx:
            page=await single_tab(ctx)
            for p in LABELS:
                if not await login(page,p):
                    join.stopped[p]="login"
                    print(f"{LABELS[p]} · вход не подтверждён, пропускаю площадку.",flush=True)
        if len(join.stopped)==len(LABELS):
            return 2
        print("Переходим к фоновому подключению и чтению групп.",flush=True)
    if not chats and join is None and not (use_tg or use_sites):
        print("Рабочие группы не подключены. Запустите start.bat или sh start.sh. Для ручной проверки есть --setup.")
        return 2
    if mode=="--check":
        with closing(открыть(":memory:")) as db:
            save_preferences(db,0,preview_profile(folder,settings))
            radar=Radar(db,0,{},topic=settings.get("CHAT_TOPIC",""),query=settings.get("CHAT_QUERY",""))
            update_metadata(radar,all_rows,chats)
            return await rounds(folder,MemberScan(chats,radar),0,once=True)
    token=settings.get("BOT_TOKEN")
    owner=positive(settings.get("LEAD_RECIPIENT_ID",""),"LEAD_RECIPIENT_ID") if token else 0
    interval=positive(settings.get("CYCLE_PAUSE","90"),"CYCLE_PAUSE")
    if not 30<=interval<=86400:
        raise ConfigError("CYCLE_PAUSE должен быть от 30 до 86400 секунд.")
    topic=settings.get("CHAT_TOPIC","")
    if topic=="parents":
        raise ConfigError("Родительские группы исключены. Уберите CHAT_TOPIC=parents из member.env.")
    quiet=settings.get("QUIET","yes" if join else "no")
    if (topic and topic not in TOPICS) or quiet not in {"yes","no"}:
        raise ConfigError("Проверьте CHAT_TOPIC и QUIET в member.env.")
    with closing(открыть(folder/("leads.sqlite3" if token else "local-leads.sqlite3"))) as db:
        radar=Radar(db,owner,{},topic=topic,query=settings.get("CHAT_QUERY",""))
        if use_sites:
            import job_boards
            job_boards.configure(radar)
        if use_tg:
            edu_telegram.configure(radar,groups)
        update_metadata(radar,all_rows,chats)
        scan=MemberScan(chats,radar,quiet=quiet=="yes",auto_new=auto_new=="yes")
        if join:
            scan.stopped.update(join.stopped)

        async def workers():
            web=bool(chats or join)
            if web and not use_tg and not use_sites:
                return await rounds(folder,scan,interval,join=join,rows=all_rows)
            if use_tg and not web and not use_sites:
                return await edu_telegram.monitor(root,folder,settings,radar)
            if use_sites and not web and not use_tg:
                return await job_boards.monitor(folder,radar)
            async def telegram_worker():
                try:
                    await edu_telegram.monitor(root,folder,settings,radar)
                except ConfigError as exc:
                    logging.warning("Чтение Telegram остановлено. %s",exc)
                    radar.counts["telegram_error"]=True
            async with asyncio.TaskGroup() as tasks:
                if use_tg:
                    tasks.create_task(telegram_worker())
                if web:
                    tasks.create_task(rounds(folder,scan,interval,join=join,rows=all_rows))
                if use_sites:
                    tasks.create_task(job_boards.monitor(folder,radar))
            return 0

        if not token:
            save_preferences(db,0,local_filters(settings))
            scan.clean_local()
            with db:
                for key,source,body in db.execute("SELECT hash,source,message FROM outbox").fetchall():
                    saved=Source(**json.loads(source))
                    if not radar.scoped(saved) or not radar.matches(saved,SocialMessage(**json.loads(body)),None):
                        db.execute("DELETE FROM outbox WHERE hash=?",(key,))
            print("Локальная выдача включена. Команда для просмотра — python member_radar.py --leads",flush=True)
            return await workers()
        ready=asyncio.Event()
        if (mode=="--start" or use_tg or use_sites) and load_preferences(db,owner) is None:
            save_preferences(db,owner,local_filters(settings))
        if load_preferences(db,owner) is not None:
            ready.set()
        dispatcher=setup_dispatcher(db,owner,asyncio.Lock(),ready,
                                    source_counts=radar.counts,source_status=radar.status)
        async with Bot(token) as bot:
            async def menu():
                while True:
                    try:
                        await dispatcher.start_polling(bot,handle_as_tasks=False,handle_signals=False,
                                                       close_bot_session=False,allowed_updates=["message","callback_query"])
                        raise ConfigError("Получение событий меню остановлено.")
                    except TelegramNetworkError:
                        await asyncio.sleep(10)
            async with asyncio.TaskGroup() as jobs:
                jobs.create_task(menu())
                async def monitor():
                    if await workers():
                        raise ConfigError("Не удалось подключить ни одной группы.")
                jobs.create_task(monitor())
                if not ready.is_set():
                    logging.info("Сначала сохраните фильтры через /menu.")
                    await ready.wait()
                jobs.create_task(radar.deliver(bot))
    return 0


def main():
    if hasattr(sys.stdout,"reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("aiogram").setLevel(logging.WARNING)
    root=Path(__file__).resolve().parent
    mode=sys.argv[1:] or ["--run"]
    if len(mode)!=1 or mode[0] not in {"--run","--check","--status","--setup","--login","--vps-login","--start","--top","--leads","--more","--discover","--add","--tg","--tg-login","--tg-check","--sites","--sites-check","--daily"}:
        print("python member_radar.py [--tg-login | --tg | --tg-check | --sites | --sites-check | --start | --setup | --login | --check | --run | --status | --daily | --leads | --top | --more | --discover | --add]")
        return 2
    try:
        config=dotenv_values(root/"member.env",encoding="utf-8-sig",interpolate=False)
        keys=("MEMBER_DATA","BOT_TOKEN","LEAD_RECIPIENT_ID","CYCLE_PAUSE","CHAT_TOPIC","CHAT_QUERY","QUIET","AUTO_NEW",
              "SUBJECTS","COUNTRIES","ALLOW_UNKNOWN_FORMAT","API_ID","API_HASH","TELEGRAM_ENABLED","SITES_ENABLED")
        settings={k:(os.environ.get(k,config.get(k)) or "").strip() for k in keys}
        return asyncio.run(run(root,{k:v for k,v in settings.items() if v},mode[0]))
    except (ConfigError,SourceError) as error:
        logging.error("%s",error)
    except (BrowserError,OSError,EOFError,ValueError,TelegramAPIError,TokenValidationError) as error:
        logging.error("Проверьте профиль, подключение и настройки (%s).",type(error).__name__)
    except ExceptionGroup as error:
        cause=error.exceptions[0]
        logging.error("Служба остановлена. %s",cause if isinstance(cause,(SourceError,ConfigError)) else type(cause).__name__)
    except KeyboardInterrupt:
        return 0
    return 2


if __name__=="__main__":
    sys.exit(main())
