"""Первичная настройка для опубликованных приглашений из согласованной подборки."""
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

from playwright.async_api import Error as BrowserError

from catalog import NETWORKS, invitation_url
from member_setup import _visit, _confirmed, _identity, _state, _direct_group
from web_chats import START, load_web_chats, save_web_chats, chat_address

# Фиксированный стартовый список. Ссылки из сообщений проверяются отдельно.
APPROVED = """bf52f60efdd7ccae 44997db66c5495e6 7934adbddae6e820 d239e835dc153b19 995bcfb694b29188
f0c81911866291ea ed269b8ac96e2a8f 93bad0549e3b1d2b 25f8e4c834245cc3 d552e0d5e1ea1e78
9fe94604393cff27 026dcd61c5c871d2 2a3f10b021b4b829 59d8dcde5b3d05b2 ebdb2d258ec20acc
d42bd35b0ba6342b e7f89f93f6035af3 8bd7928f67da9e49 99eb25af1d143c29 2e0d385c8b24d1b2
c7afd81664177cb0 6d201f2fc161a63c 93e774886264eb13 386ff13783575bd3 be1626f5a0100698
5062eec12c655a53 08b9d86ba7bdc528 bb9bf00d40765e15 95d783198fb9f7e6 706bf3cdc2bd72ad
b62a11e5f40df9f4 10e28d76aa1a7c29 a9b548d92372a69f 37fe79ae1d4a0505 05fede1e67a2916a
eea86748f3f30b48 8cfedb7f216ac135 00c39f885cbc28c2 c2627d6cbfaf6a59 cd58b70a13ffe6d2
c7d3411cee176f96 786eb781651526f4
de6b88a2dd6526dc 3717fbf49bf83e4a 1db3d2978f5f679b f410ac1fedc3ea71 25d4febe8f1d835f
7c6e1b6191b9b0e6 aae5999da79d19a5 2b59ee80b0d6a53f 25f4ac3605517828 ebe56576a1ca172d""".split()
STOP = {"limited","login","challenge","blocked","tab"}
DEFER = {"pending","attempt","waiting"}
VK_HOSTS = {"vk.com","vk.ru","www.vk.com","www.vk.ru","web.vk.me","messenger.vk.com","messenger.vk.ru"}
READY = """p=>{
 const visible=el=>!!el && el.getClientRects().length>0 && getComputedStyle(el).visibility!=='hidden';
 const any=q=>Array.from(document.querySelectorAll(q)).some(visible);
 if (any('input[autocomplete=username],input[type=tel],input[type=password],iframe[src*="captcha"]')) return false;
 return any(p==='vk'? '.ConvoList,.ConvoHeader,.ConvoListItem,.ConvoListHeader,.ConvoList__content,.ConvoList__empty':
   '.scrollListContent--top button.cell,.openedChat .headerWrapper,.chatsList .search,.chatsList .headerWrapper,.chatsList .scrollListContent--top');
}"""
# Только карточка приглашения. Чужие кнопки на странице, диалоги и текст сообщений исключены.
CARD = r"""p=>{
 const visible=el=>el.getClientRects().length>0 && getComputedStyle(el).visibility!=='hidden';
 const txt=n=>(n?.innerText||'').trim().replace(/\s+/g,' ');
 const modals=[...document.querySelectorAll(p==='vk'?'.ChatInvitePanel':'.modal,[role=dialog]')].filter(visible);
 if (!modals.length) return null;
 if (modals.length!==1) return {risk:true};
 const m=modals[0], t=txt(m), heads=[...m.querySelectorAll(p==='vk'?'.ChatInvitePanel__title':'h2.header')].filter(visible);
 if (heads.length>1) return {risk:true};
 const title=txt(heads[0]);
 const buttons=[...m.querySelectorAll('button,[role=button]')].filter(visible).map(txt).filter(Boolean);
 const risk=/подпис|канал|(?:^|[^а-яё])платн|оплат|плат[её]ж|рублей|стоимость входа|взнос|₽|предоставить доступ|отправить сообщение|поделиться номером|начать звонок/i.test(t)
     || /\d\s*(?:руб|р\.|₸|₴|€|\$)|сообщить номер|передать данные|подтвердить оплату/i.test(t)
     || !!m.querySelector('input:not([type=hidden]),textarea,[contenteditable=true]');
 const pending=/отменить заявку|отозвать заявку|заявк[ауи].{0,26}(отправ|одобрен|рассмотр)|ожидайте одобрения|запрос отправлен/i.test(t);
 return {title,buttons,risk,pending};
}"""

# У новых ссылок подпись публикации не обязательно совпадает с названием в мессенджере.
TOPICAL = re.compile(
    r"\b(?:школ|родител|мам(?:а|ы|о|у|е|и|к|очки|\b)|пап[аы]|репетитор|учител|училк|ученик|уч[её]б|"
    r"олимпиад|экзамен|лице[йяеи]|гимнази|физмат|математик|алгебр|геометри|русский язык|"
    r"английск|физик|хими[яиюе]|менделеев|обществознан|географ|информатик|литератур|биолог|"
    r"логопед|развиваш|[ео]гэ\b|впр\b|\d{1,2}\s*[-а-я]?\s*класс)",re.I)
UNSUITABLE = re.compile(
    r"подпис|канал|\bплатн|оплат|плат[её]ж|рублей|взнос|₽|казино|крипт|ставки|заработ|"
    r"инвестиц|розыгрыш|лотере|продаж|барахол|реклам|18\+|https?://|[\x00-\x1f\u202a-\u202e\u2066-\u2069]",re.I)


async def candidate_title(page,platform,card):
    if card:
        return card.get("title","")
    if not _direct_group(platform,chat_address(platform,page.url)):
        return ""
    heading=(".ConvoHeader .ConvoTitle__title" if platform=="vk"
             else ".openedChat .headerWrapper .title .name .text")
    heads=await page.locator(heading+":visible").all_inner_texts()
    return " ".join(heads[0].split()) if len(heads)==1 else ""


def approved_rows(rows):
    by_key={r["key"]:r for r in rows}
    result=[]
    for key in APPROVED:
        r=by_key.get(key)
        if not r or sha256(r["url"].encode()).hexdigest()[:16]!=key:
            raise ValueError("Стартовый каталог из 52 ссылок изменился.")
        result.append(r)
    return result


def trusted(platform,url):
    parsed=urlsplit(url)
    return parsed.scheme=="https" and parsed.netloc in (VK_HOSTS if platform=="vk" else {"web.max.ru"})


async def login(page,platform,*,timeout=600):
    print(f"{NETWORKS[platform]} · войдите в рабочий профиль. Продолжение автоматическое.",flush=True)
    try:
        if await _visit(page,START[platform]):
            return False
    except BrowserError:
        return False
    until=time.monotonic()+timeout
    stable=0
    while time.monotonic()<until and not page.is_closed():
        try:
            if trusted(platform,page.url) and await page.evaluate(READY,platform):
                stable+=1
                if stable>=2:
                    return True
            else:
                stable=0
        except BrowserError:
            stable=0
        await asyncio.sleep(.5)
    return False


def pick_action(row,card):
    if not card or card.get("risk") or card.get("pending"):
        return None
    title=" ".join((row.get("invite_title") or row["name"]).split())
    if not title or card.get("title")!=title:
        return None
    buttons=card.get("buttons",[])
    for action in ("Присоединиться","Вступить","Вступить в чат","Подать заявку","Отправить заявку","Принять"):
        if row["platform"]=="vk":
            if action!="Принять" and buttons==[action]:
                return action
        elif sorted(buttons)==sorted([action,"Отклонить"]):
            return action
    return None


class Joiner:
    def __init__(self,folder,rows,*,pause=5,timeout=14):
        self.rows=rows
        self.path=Path(folder)/"bindings.json"
        self.journal=Path(folder)/"invites.json"
        self.state=json.loads(self.journal.read_text("utf8")) if self.journal.exists() else {}
        self.pause,self.timeout=pause,timeout
        self.stopped={}
        self.chats=load_web_chats(self.path)

    def mark(self,row,status,*,attempted=False,title=None):
        key=row["key"]
        pinned=self.state.get(key,{}).get("title") or title
        self.state[key]={"platform":row["platform"],"status":status,"checked":int(time.time()),
                         "attempted":attempted or self.state.get(key,{}).get("attempted",False)}
        if pinned:
            self.state[key]["title"]=pinned
        tmp=self.journal.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state,ensure_ascii=False,indent=2),encoding="utf-8")
        tmp.replace(self.journal)

    async def click(self,page,row,card,action):
        p=row["platform"]
        root='.ChatInvitePanel:visible' if p=="vk" else '.modal:visible,[role=dialog]:visible'
        box=page.locator(root)
        target=box.locator("button:visible,[role=button]:visible").filter(
            has_text=re.compile(r"^\s*"+re.escape(action)+r"\s*$"))
        if await box.count()!=1 or await target.count()!=1 or not trusted(p,page.url):
            return False
        state,_=await _state(page,row)
        if state in STOP or state in {"expired","pending","channel","mismatch"}:
            return False
        if await page.evaluate(CARD,p)!=card or not trusted(p,page.url):
            return False
        # Сначала отметка на диске. Даже после сбоя повторное нажатие исключено.
        self.mark(row,"attempt",attempted=True,title=card["title"] if row.get("candidate") else None)
        await target.click(timeout=4500)
        return True

    async def visit(self,page,row,*,only_check):
        # У короткой ссылки бывает сначала ответ 200, а затем переход через JS.
        # Проверяем все загрузки основной страницы до конца обработки приглашения.
        errors=[]
        def watch(response):
            if (response.status>=400 and response.request.is_navigation_request()
                    and response.frame==page.main_frame):
                errors.append({401:"login",404:"expired",410:"expired",429:"limited"}.get(response.status,"blocked"))
        page.on("response",watch)
        try:
            result=await self._open(page,row,only_check,errors)
        except BrowserError:
            if not errors:
                raise
        finally:
            page.remove_listener("response",watch)
        return errors[0] if errors else result

    async def _open(self,page,row,only_check,errors):
        p,key=row["platform"],row["key"]
        check=only_check or self.state.get(key,{}).get("attempted",False)
        error=await _visit(page,invitation_url(row))
        if error:
            return error
        clicked=False
        until=time.monotonic()+self.timeout
        while time.monotonic()<until:
            if page.is_closed() or len(page.context.pages)!=1:
                return "tab"
            await asyncio.sleep(.25)
            if errors:
                return errors[0]
            if not trusted(p,page.url):
                if urlsplit(page.url).hostname in {"id.vk.com","id.vk.ru","login.vk.com","login.vk.ru"}:
                    return "login"
                if p=="vk" and urlsplit(page.url).netloc=="vk.me" and page.url==row["url"]:
                    continue
                return "outside"
            card=await page.evaluate(CARD,p)
            title=await candidate_title(page,p,card) if row.get("candidate") else ""
            pinned=self.state.get(key,{}).get("title")
            current=dict(row,name=title,invite_title=title,aliases=[]) if title else row
            state,names=await _state(page,current)
            if state in STOP or state in {"expired","channel","mismatch"}:
                return state
            pending=state=="pending" or (card and card.get("pending"))
            if pending and pinned:
                return "pending"
            if title:
                if pinned and title!=pinned:
                    return "mismatch"
                if len(title)>160 or UNSUITABLE.search(title) or not TOPICAL.search(title):
                    return "review"
            if pending:
                if title and card and not card.get("risk"):
                    self.mark(row,"pending",title=title)
                return "pending"
            if card:
                if card.get("risk"):
                    return "review"
                if clicked or not card.get("title") or not card.get("buttons"):
                    continue
                action=pick_action(current,card)
                if not action:
                    return "review"
                if check:
                    return "waiting"
                if errors or not await self.click(page,current,card,action):
                    return "review"
                clicked=True
                until=time.monotonic()+self.timeout
                continue
            if not state and (title or not row.get("candidate")):
                chat=await _confirmed(page,current,names)
                if chat:
                    if title and chat.name!=title:
                        return "mismatch"
                    if any(_identity(c)==_identity(chat) for c in self.chats):
                        return "duplicate"
                    save_web_chats(self.path,[*self.chats,chat])
                    self.chats.append(chat)
                    if title and not pinned:
                        self.mark(row,"connected",title=title)
                    return "connected"
            if await page.locator("input[type=tel]:visible, input[type=password]:visible").count():
                return "login"
        return "waiting" if clicked or check else "review"

    async def batch(self,page,*,only_check=False,now=None,rows=None,on_connected=None):
        stamp=time.time() if now is None else now
        bound={c.catalog_id for c in self.chats}
        visits=0
        order=self.rows if rows is None else rows
        if only_check:
            order=sorted(order,key=lambda r:self.state.get(r["key"],{}).get("checked",0))
        for row in order:
            p,key=row["platform"],row["key"]
            if key in bound or p in self.stopped:
                continue
            old=self.state.get(key,{})
            if only_check and (old.get("status") not in DEFER or stamp-old["checked"]<300):
                continue
            if only_check and visits>=2:
                break
            if page.is_closed() or len(page.context.pages)!=1:
                self.stopped.update(dict.fromkeys(NETWORKS,"tab"))
                break
            delay=getattr(self,"next_visit",0)-time.monotonic()
            if delay>0:
                await asyncio.sleep(delay)
            visits+=1
            try:
                status=await self.visit(page,row,only_check=only_check)
            except BrowserError:
                status="waiting" if self.state.get(key,{}).get("attempted") else "error"
            self.mark(row,status)
            self.next_visit=time.monotonic()+self.pause
            if status in STOP:
                self.stopped[p]=status
            if status=="connected":
                bound.add(key)
                if on_connected:
                    await on_connected(self.chats[-1])
            label=self.state[key].get("title",row["name"])
            print(f"{NETWORKS[p]} · {label} · {status} (подключено {len(bound)})",flush=True)
        return visits
