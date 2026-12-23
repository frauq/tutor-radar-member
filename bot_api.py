"""VPS. Только API сообществ и ботов. Прямых подключений к аккаунтам нет."""
import asyncio
from contextlib import closing, asynccontextmanager
from dataclasses import asdict, replace
import hmac
import json
import logging
import os
from pathlib import Path
import re
import sys
import time

from aiohttp import ClientSession, ClientTimeout, web
from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter
from aiogram.types import LinkPreviewOptions
from aiogram.utils.token import TokenValidationError
from dotenv import dotenv_values

from classifier import decision
from source_policy import excluded_title
from max_source import MaxSource
from setup_menu import setup_dispatcher, lead_card
from social import SocialMessage, Source, SourceError, load_sources
from store import открыть, отпечаток, load_preferences, radar_option, set_radar_option
from tg_bot_groups import register_groups
from vk_chat import VkChatSource


class ConfigError(ValueError):
    pass


def telegram_ids(value):
    if value == "*":
        return None
    if value == "off":
        return set()
    parts = [s.strip() for s in value.split(",")]
    if not all(re.fullmatch(r"-[1-9]\d{0,17}", s) for s in parts):
        raise ConfigError("TG_GROUPS должен содержать *, off или отрицательные ID групп через запятую.")
    return {int(s) for s in parts}


def normal(name):
    return " ".join(name.casefold().replace("ё","е").split())


def daily_leads(db,now=None):
    """За последние сутки отдельно учитываем историю подключения и новые совпадения."""
    now=int(time.time() if now is None else now)
    return {p:dict(new=n,history=h,delivered=d) for p,n,h,d in db.execute("""
        SELECT platform, SUM(1-initial), SUM(initial), SUM((1-initial)*delivered)
        FROM lead_events WHERE stamp>? AND stamp<=? GROUP BY platform
    """,(now-86400,now))}


def completed_days(db,now=None):
    """Завершённые дни по Москве. Пробел в наблюдениях не приравниваем к нулевому спросу."""
    now=int(time.time() if now is None else now)
    midnight=(now+3*3600)//86400*86400-3*3600
    first=midnight-7*86400
    rows={}
    def day(stamp):
        key=time.strftime("%d.%m.%Y",time.gmtime(stamp+3*3600))
        return rows.setdefault(key,dict(new=0,delivered=0,hours={}))
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reading_hours'").fetchone():
        for hour,platform in db.execute("""SELECT hour,platform FROM reading_hours
                                       WHERE hour>=? AND hour<? ORDER BY hour""",
                                       (first//3600,midnight//3600)):
            hours=day(hour*3600)["hours"]
            hours[platform]=hours.get(platform,0)+1
    for stamp,number,sent in db.execute("""
        SELECT MIN(stamp),COUNT(*),SUM(delivered) FROM lead_events
        WHERE stamp>=? AND stamp<? AND initial=0 GROUP BY (stamp+10800)/86400
    """,(first,midnight)):
        day(stamp).update(new=number,delivered=sent)
    return dict(sorted(rows.items(),key=lambda item:item[0].split(".")[::-1]))


class Radar:
    """Очередь в SQLite. Переписка, не прошедшая фильтр, на диск не попадает."""
    def __init__(self, db, owner, metadata, *, topic="", query=""):
        self.db = db
        self.owner = owner
        if owner:
            with db:
                saved_owner = radar_option(db,"delivery_owner",None)
                if saved_owner is None:
                    set_radar_option(db,"delivery_owner",owner)
                elif saved_owner != owner:
                    raise ConfigError("База принадлежит другому получателю. Для нового получателя укажите отдельный RADAR_DATA.")
        self.metadata = metadata
        self.topic = topic
        self.query = normal(query)
        self.counts = dict(vk=0, max=0, telegram=0, bot_only=True)
        self.status = {}
        self.wake = asyncio.Event()
        self.max_wake = asyncio.Event()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS outbox (
                hash TEXT PRIMARY KEY, source TEXT NOT NULL, message TEXT NOT NULL, username TEXT,
                created INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS max_groups (
                chat_id TEXT PRIMARY KEY, stamp INTEGER NOT NULL, active INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS lead_events (
                hash TEXT PRIMARY KEY, platform TEXT NOT NULL, stamp INTEGER NOT NULL,
                initial INTEGER NOT NULL, delivered INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS lead_event_time ON lead_events(stamp);
            CREATE TABLE IF NOT EXISTS reading_hours (
                hour INTEGER NOT NULL, platform TEXT NOT NULL,
                PRIMARY KEY(hour,platform)) WITHOUT ROWID;
        """)
        self.clean_local()
        self.counts["daily"]=self.daily

    def daily(self,now=None):
        return daily_leads(self.db,now)

    def mark_read(self,platform,now=None):
        """Одно успешное чтение в течение часа. Вызывать внутри транзакции чтения."""
        hour=int(time.time() if now is None else now)//3600
        self.db.execute("INSERT OR IGNORE INTO reading_hours VALUES (?,?)",(hour,platform))

    def clean_local(self):
        now=int(time.time())
        with self.db:
            self.db.execute("DELETE FROM lead_events WHERE stamp < ?",(now-31*86400,))
            self.db.execute("DELETE FROM reading_hours WHERE hour < ?",(now//3600-8*24,))
            if not self.owner:
                # После семи дней оставляем только отпечатки из локальной выдачи.
                cutoff=now-7*86400
                self.db.execute("""INSERT OR IGNORE INTO seen (chat_id,msg_id,hash)
                                   SELECT 'local',hash,hash FROM outbox WHERE created<?""",(cutoff,))
                self.db.execute("DELETE FROM outbox WHERE created<?",(cutoff,))

    def scoped(self, src, username=None):
        if excluded_title(src.name):
            return None
        label = (username or src.identifier) if src.platform == "telegram" else src.name
        meta = self.metadata.get(src.platform + ":" + normal(label), {})
        if meta.get("topic")=="parents":
            return None
        if self.topic and meta.get('topic') != self.topic:
            return None
        if self.query and not any(self.query in normal(name) for name in (src.name, *meta.get("names",[]))):
            return None
        return replace(src, country=src.country or meta.get("country"))

    def max_ids(self):
        return {r[0] for r in self.db.execute("SELECT chat_id FROM max_groups WHERE active=1")}

    def max_event(self, event):
        if not isinstance(event, dict):
            return
        kind = event.get("update_type")
        stamp = event.get("timestamp")
        if type(stamp) is not int or not 0 <= stamp < 2**63:
            return
        if kind == "message_created":
            msg = event.get("message")
            target = msg.get("recipient") if isinstance(msg, dict) else None
            if not isinstance(target, dict) or target.get("chat_type") != "chat":
                return
            chat = target.get("chat_id")
        elif kind in ("bot_added","bot_removed","bot_admin_permissions_changed"):
            if event.get("is_channel") is not False:
                return
            chat = event.get("chat_id")
        else:
            return
        if type(chat) is not int or chat == 0 or not -(2**63) <= chat < 2**63:
            return
        # Не доверяем присланному тексту. Права и историю проверяет API.
        with self.db:
            changed = self.db.execute("""
                INSERT INTO max_groups VALUES (?,?,?)
                ON CONFLICT(chat_id) DO UPDATE SET stamp=excluded.stamp, active=excluded.active
                WHERE excluded.stamp>max_groups.stamp
                    OR (excluded.stamp=max_groups.stamp AND excluded.active=0)
            """,(str(chat), stamp, int(kind != "bot_removed"))).rowcount
        if changed:
            self.max_wake.set()

    def matches(self, src, msg, username):
        profile = load_preferences(self.db, self.owner)
        if src.platform=="sites" and profile is not None:
            from job_boards import matches_order
            return matches_order(src,msg,profile)
        return profile is not None and decision(msg.text, username, profile=profile, country=src.country) == "lead"

    def put(self, source, msg, username=None, *, initial=False):
        # Одна транзакция на всю страницу истории, включая курсор.
        src = self.scoped(source, username)
        if src is None or not self.matches(src, msg, username):
            return
        fingerprint = отпечаток(msg.text)
        if self.db.execute("SELECT 1 FROM seen WHERE hash=?", (fingerprint,)).fetchone():
            return
        inserted=self.db.execute("INSERT OR IGNORE INTO outbox VALUES (?,?,?,?,?)",
                        (fingerprint, json.dumps(asdict(src),ensure_ascii=False),
                         json.dumps(asdict(msg),ensure_ascii=False), username, int(time.time())))
        if inserted.rowcount:
            self.db.execute("INSERT OR IGNORE INTO lead_events(hash,platform,stamp,initial) VALUES(?,?,?,?)",
                            (fingerprint,src.platform,int(time.time()),int(initial)))
            self.wake.set()
            return True
        return False

    async def telegram(self, source, msg, username):
        key = "telegram:" + source.identifier
        if key not in self.status:
            self.counts["telegram"] += 1
        self.status[key] = "доступен"
        with self.db:
            self.put(source, msg, username)

    def pending(self):
        return self.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]

    async def send_one(self, send):
        row = self.db.execute("""SELECT o.hash,o.source,o.message,o.username,e.initial
            FROM outbox o LEFT JOIN lead_events e ON o.hash=e.hash ORDER BY o.rowid LIMIT 1""").fetchone()
        if row is None:
            return False
        key, src_json, msg_json, username, initial = row
        src, msg = Source(**json.loads(src_json)), SocialMessage(**json.loads(msg_json))
        valid = self.scoped(src, username) is not None and self.matches(src, msg, username)
        if valid:
            text, buttons = lead_card(msg.text, src.platform, src.name, msg.url, msg.contact,
                                      initial=bool(initial),
                                      chat_link=src.platform in ("vk","max") and msg.id.startswith("web-"))
            await send(self.owner, text, parse_mode=ParseMode.HTML, reply_markup=buttons,
                       link_preview_options=LinkPreviewOptions(is_disabled=True))
        with self.db:
            if valid:
                self.db.execute("UPDATE lead_events SET delivered=1 WHERE hash=?",(key,))
                self.db.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?)",
                                (f"{src.platform}:{src.identifier}",msg.id,key))
            self.db.execute("DELETE FROM outbox WHERE hash=?", (key,))
        return True

    async def deliver(self, bot):
        while True:
            self.wake.clear()
            try:
                if not await self.send_one(bot.send_message):
                    await self.wake.wait()
            except TelegramRetryAfter as exc:
                await asyncio.sleep(exc.retry_after + 1)
            except (TelegramAPIError, OSError, TimeoutError) as exc:
                logging.warning("Доставка отложена (%s), очередь сохранена",type(exc).__name__)
                await asyncio.sleep(15)


class ApiReader:
    """Один последовательный обход на платформу, без задачи и сетевого клиента на каждый чат."""
    def __init__(self, radar, platform, adapter, manual, discover):
        self.radar, self.platform, self.adapter = radar, platform, adapter
        self.manual = {s.identifier:s for s in manual if s.platform == platform}
        self.discover = discover
        self.known = {}
        self.refresh = 0.0
        self.retry = {}
        self.last_summary = None
        self.discovery_error = False
        self.bot_verified = False

    async def groups(self, check):
        if self.platform == "vk":
            await self.adapter.verify_community()
            if self.discover and (check or time.monotonic() >= self.refresh):
                try:
                    self.known = {s.identifier:s for s in await self.adapter.discover()}
                except SourceError as exc:
                    self.discovery_error = True
                    if not self.known and not self.manual:
                        raise
                    logging.warning("Не удалось обновить список ВК. %s", exc)
                else:
                    self.discovery_error = False
                self.refresh = time.monotonic() + (60 if self.discovery_error else 300)
        else:
            if not self.bot_verified or check:
                await self.adapter.verify_bot()
                self.bot_verified = True
        if self.platform == "max" and self.discover:
            self.discovery_error = False
            ids = self.radar.max_ids() - self.manual.keys()
            self.known = {k:v for k,v in self.known.items() if k in ids}
            for ident in sorted(ids - self.known.keys()):
                try:
                    self.known[ident] = await self.adapter.group(ident)
                except SourceError as error:
                    self.discovery_error = True
                    logging.warning("MAX · нет подтверждения группы. %s", error)
        return {key:src for key,src in (self.known | self.manual).items()
                if self.radar.scoped(src) is not None}

    async def scan(self, check=False):
        r = self.radar
        groups = await self.groups(check)
        prefix = self.platform + ":"
        for key in list(r.status):
            if key.startswith(prefix) and key[len(prefix):] not in groups:
                del r.status[key]
                self.retry.pop(key, None)
        r.counts[self.platform] = len(groups)
        checked = 0
        for ident, src in groups.items():
            key = prefix + ident
            if not check and self.retry.get(key, 0) > time.monotonic():
                continue
            try:
                if check:
                    await self.adapter.check(src)
                else:
                    cursor = r.db.execute("SELECT position FROM source_offsets WHERE source=?", (key,)).fetchone()
                    items, position = await self.adapter.read_since(src, cursor[0] if cursor else None)
                    with r.db:
                        for msg in items:
                            r.put(src, msg)
                        if position is not None and (not cursor or cursor[0] != position):
                            r.db.execute("INSERT OR REPLACE INTO source_offsets VALUES (?,?)", (key, position))
                    del items
            except SourceError as error:
                if r.status.get(key) != "ошибка" or check:
                    logging.warning("%s · группа %s · %s", self.platform, ident, error)
                r.status[key] = "ошибка"
                self.retry[key] = time.monotonic() + 180
            else:
                r.status[key] = "доступен"
                self.retry.pop(key,None)
                checked += 1
        summary = (sum(r.status.get(prefix+k)=="доступен" for k in groups),len(groups))
        if self.last_summary != summary or check:
            logging.info("%s · подтверждено чтение %s из %s", self.platform,*summary)
            self.last_summary = summary
        return checked

    async def watch(self, interval):
        while True:
            if self.platform == "max":
                self.radar.max_wake.clear()
            try:
                await self.scan()
            except SourceError as error:
                logging.warning("%s · %s", self.platform, error)
                await asyncio.sleep(60)
                continue
            if self.platform == "max" and self.discover:
                await asyncio.sleep(3)
                try:
                    await asyncio.wait_for(self.radar.max_wake.wait(), timeout=interval-3)
                except TimeoutError:
                    pass
            else:
                await asyncio.sleep(interval)


def max_app(radar, secret):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{16,256}", secret):
        raise ConfigError("Задайте MAX_WEBHOOK_SECRET из 16–256 букв, цифр, дефисов или подчёркиваний.")
    async def receive(request):
        token = request.headers.get("X-Max-Bot-Api-Secret","")
        if not hmac.compare_digest(token.encode("utf8"),secret.encode("ascii")):
            raise web.HTTPForbidden()
        try:
            event = await request.json()
        except (ValueError,TypeError):
            raise web.HTTPBadRequest() from None
        radar.max_event(event)
        return web.Response(text="OK")
    app = web.Application(client_max_size=1024*1024)
    app.router.add_post('/max',receive)
    return app


@asynccontextmanager
async def web_listener(radar, secret):
    if not secret:
        yield
        return
    runner = web.AppRunner(max_app(radar, secret), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner,"127.0.0.1",8765).start()
        yield
    finally:
        await runner.cleanup()


def positive(value, name):
    if not re.fullmatch(r"[1-9][0-9]{0,17}",value):
        raise ConfigError(f"В {name} нужен положительный числовой ID.")
    return int(value)


def make_readers(http, radar, settings, sources):
    readers = []
    vk_key = settings.get("VK_COMMUNITY_TOKEN")
    mx_key = settings.get("MAX_BOT_TOKEN")
    group = settings.get("VK_GROUP_ID")
    if vk_key:
        vk = VkChatSource(http,vk_key,group_id=positive(group, "VK_GROUP_ID") if group else None)
        auto = settings.get("VK_DISCOVER","yes")
        if auto not in {"yes","no"}:
            raise ConfigError("VK_DISCOVER допускает yes и no.")
        if auto == "no" and not any(s.platform == "vk" for s in sources):
            raise ConfigError("Укажите беседы ВК или включите VK_DISCOVER.")
        readers.append(ApiReader(radar, "vk", vk, sources, auto=="yes"))
    if mx_key:
        mx = MaxSource(http,mx_key,ca_file=settings.get("MAX_CA_FILE") or None)
        hook = bool(settings.get("MAX_WEBHOOK_SECRET"))
        if not hook and not any(s.platform == "max" for s in sources):
            raise ConfigError("Для MAX добавьте ID групп в social_sources.json или настройте MAX_WEBHOOK_SECRET.")
        readers.append(ApiReader(radar, "max", mx, sources, hook))
    if (settings.get("MAX_WEBHOOK_SECRET") or settings.get("MAX_WEBHOOK_URL")) and not mx_key:
        raise ConfigError("Для MAX укажите MAX_BOT_TOKEN.")
    if {s.platform for s in sources} - {r.platform for r in readers}:
        raise ConfigError("Для перечисленных в social_sources.json групп не хватает ключа ВК или MAX.")
    return readers


async def run(root, settings, mode):
    token = settings.get("BOT_TOKEN")
    vk, mx = settings.get("VK_COMMUNITY_TOKEN"), settings.get("MAX_BOT_TOKEN")
    check = mode == "--check"
    if not (vk or mx or token):
        raise ConfigError("Нет ключей ботов. Скопируйте api.env.example в api.env и заполните нужные поля.")
    if not check and mode!="--subscribe-max" and not token:
        raise ConfigError("Для доставки нужен BOT_TOKEN вашего Telegram-бота.")
    secret = settings.get("MAX_WEBHOOK_SECRET","")
    owner = positive(settings.get("LEAD_RECIPIENT_ID",""), "LEAD_RECIPIENT_ID") if token else 0
    allowed = telegram_ids(settings.get("TG_GROUPS","*"))
    delay = positive(settings.get("POLL_SECONDS","30"),"POLL_SECONDS")
    if not 10 <= delay <= 3600:
        raise ConfigError("POLL_SECONDS должен быть в диапазоне от 10 до 3600 секунд.")
    if not vk and not mx and allowed == set():
        raise ConfigError("Все источники выключены.")
    topic = settings.get("CHAT_TOPIC","")
    if topic not in ("","tutoring","exam","exchange"):
        raise ConfigError("Проверьте CHAT_TOPIC.")
    data = Path(settings.get("RADAR_DATA") or root/"data")
    data.mkdir(mode=0o700,parents=True,exist_ok=True)
    file = root/"groups_index.json"
    metadata = json.loads(file.read_text("utf8")) if file.exists() else {}
    sources = load_sources(root/"social_sources.json") if (root/"social_sources.json").exists() else []
    with closing(открыть(data/"api.sqlite3")) as db:
        radar = Radar(db,owner,metadata,topic=topic,query=settings.get("CHAT_QUERY",""))
        async with ClientSession(timeout=ClientTimeout(total=15)) as http:
            readers = make_readers(http,radar,settings,sources)
            if secret:
                max_app(radar,secret)
            if mode=="--subscribe-max":
                if not (mx and secret and settings.get("MAX_WEBHOOK_URL")):
                    raise ConfigError("Укажите MAX_BOT_TOKEN, MAX_WEBHOOK_URL и MAX_WEBHOOK_SECRET.")
                adapter = next(r.adapter for r in readers if r.platform=="max")
                await adapter.verify_bot()
                await adapter.subscribe(settings["MAX_WEBHOOK_URL"],secret)
                print("MAX подтвердил подписку. Теперь добавьте бота в групповые чаты.")
                return 0
            if check:
                errors = False
                for reader in readers:
                    try:
                        checked = await reader.scan(check=True)
                        total = radar.counts[reader.platform]
                        if checked < total or not total or reader.discovery_error:
                            errors = True
                    except SourceError as exc:
                        errors = True
                        logging.error("%s",exc)
                if token:
                    async with Bot(token) as bot:
                        me = await bot.get_me()
                        if not me.is_bot:
                            raise ConfigError("Нужен токен Telegram-бота.")
                        chat = await bot.get_chat(owner)
                        if chat.type != "private" or chat.id != owner:
                            raise ConfigError("Telegram не подтвердил личный чат получателя.")
                        print("Telegram · бот и получатель подтверждены. Группы проверяются по входящим событиям.")
                print("Проверка без отправки завершена. В очереди",radar.pending())
                return int(errors)
            async with Bot(token) as bot, web_listener(radar,secret):
                ready = asyncio.Event()
                if load_preferences(db,owner) is not None:
                    ready.set()
                dp = setup_dispatcher(db,owner,asyncio.Lock(),ready,
                                      source_counts=radar.counts,source_status=radar.status)
                register_groups(dp,radar.telegram,allowed=allowed)
                async def polling():
                    while True:
                        try:
                            await dp.start_polling(bot,handle_as_tasks=False,handle_signals=False,
                                                   close_bot_session=False)
                            raise ConfigError("Остановлен приём событий Telegram.")
                        except TelegramNetworkError:
                            await asyncio.sleep(10)
                async with asyncio.TaskGroup() as jobs:
                    jobs.create_task(polling())
                    if not ready.is_set():
                        logging.info("Сначала отправьте Telegram-боту /menu и сохраните фильтры.")
                        await ready.wait()
                    logging.info("Фильтры загружены. Источники работают через API.")
                    jobs.create_task(radar.deliver(bot))
                    for reader in readers:
                        jobs.create_task(reader.watch(delay))
    return 0


def main():
    if hasattr(sys.stdout,"reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("aiogram").setLevel(logging.WARNING)
    root = Path(__file__).resolve().parent
    mode = sys.argv[1:] or ["--run"]
    if len(mode)!=1 or mode[0] not in {"--run","--check","--subscribe-max"}:
        print("python bot_api.py [--run | --check | --subscribe-max]")
        return 2
    try:
        # Изолированная конфигурация VPS. Локальные аккаунты десктопа не загружаются.
        keys = ("BOT_TOKEN","LEAD_RECIPIENT_ID","VK_COMMUNITY_TOKEN","VK_GROUP_ID","VK_DISCOVER",
                "MAX_BOT_TOKEN","MAX_CA_FILE","MAX_WEBHOOK_SECRET","MAX_WEBHOOK_URL",
                "TG_GROUPS","POLL_SECONDS","RADAR_DATA","CHAT_TOPIC","CHAT_QUERY")
        config = dotenv_values(root/"api.env",encoding="utf-8-sig",interpolate=False)
        settings = {k:(os.environ.get(k,config.get(k)) or "").strip() for k in keys}
        return asyncio.run(run(root,{k:v for k,v in settings.items() if v},mode[0]))
    except (SourceError,ConfigError) as error:
        logging.error("%s",error)
    except (TelegramAPIError, TokenValidationError):
        logging.error("Telegram не подтвердил бота или получателя. Проверьте BOT_TOKEN, LEAD_RECIPIENT_ID и /start.")
    except (ValueError,OSError) as exc:
        logging.error("Проверьте файлы настроек, каталог данных и доступность порта (%s).",type(exc).__name__)
    except ExceptionGroup as exc:
        logging.error("Завершение процесса из-за ошибки %s.", type(exc.exceptions[0]).__name__)
    except KeyboardInterrupt:
        return 0
    return 2


if __name__=="__main__":
    sys.exit(main())
