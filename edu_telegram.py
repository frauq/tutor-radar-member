"""Чтение доступной истории публичных учебных супергрупп без вступления."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import re
import time

from telethon import TelegramClient, errors, types, functions, utils

from activity import Activity, scan_priority
from bot_api import ConfigError, normal
from niches import COUNTRIES
from social import Source, SocialMessage
from source_policy import excluded_title, normal_title, topic_for, stale_message
from store import load_preferences, отпечаток
from job_boards import MSK

USERNAME = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{3,30}[a-zA-Z0-9]")
AUTH_ERRORS = (errors.AuthKeyError, errors.UnauthorizedError)
LOGIN_REQUIRED = "Войдите в рабочий профиль Telegram через --tg-login."
MAX_GROUPS = 400
DIALOG_BATCH = 40
FIRST_PAGE = 20
PAGE = 50


def load_groups(root):
    """Берём только открытые имена из списков каталога. Ссылки на вступление не разрешаем."""
    contents = json.loads((Path(root)/"sources.json").read_text(encoding="utf-8-sig"))
    if not isinstance(contents, dict):
        raise ConfigError("В sources.json ожидаются разделы с группами Telegram.")
    groups = {}
    for section, entries in contents.items():
        if section in {"local_and_parent_groups", "tutoring_channels"} or not isinstance(entries, list):
            continue
        for row in entries:
            if not isinstance(row, dict):
                continue
            raw = row.get("username")
            if not isinstance(raw, str):
                continue
            username = raw.strip().removeprefix("@").lower()
            name = row.get("name")
            topic = row.get("topic") or ("exam" if section.startswith("exam") else "tutoring")
            country = row.get("country")
            if (not USERNAME.fullmatch(username) or username in groups or username == "fivetutors"
                    or not isinstance(name, str) or not name.strip() or len(name)>160
                    or excluded_title(name) or excluded_title(username)
                    or topic not in ("tutoring","exam","exchange")
                    or country is not None and (not isinstance(country,str) or country not in COUNTRIES)):
                continue
            groups[username] = dict(row,username=username,name=" ".join(name.split()),topic=topic,country=country)
            if len(groups) == MAX_GROUPS:
                break
        if len(groups) == MAX_GROUPS:
            break
    if not groups:
        raise ConfigError("В sources.json нет пригодных открытых учебных групп Telegram.")
    return list(groups.values())


def configure(radar, groups):
    radar.counts["telegram"] = len(groups)
    for row in groups:
        username = row["username"]
        radar.metadata["telegram:"+normal(username)] = {
            "topic":row["topic"], "country":row.get("country"), "names":[row["name"],username],
            "subjects":row.get("subjects",[])
        }


def _client(folder,settings,*,interactive):
    api_id = str(settings.get("API_ID","")).strip()
    api_hash = str(settings.get("API_HASH","")).strip()
    if not re.fullmatch(r"[1-9][0-9]{0,9}",api_id) or int(api_id)>=2**31 or not re.fullmatch(r"[0-9a-fA-F]{32}",api_hash):
        raise ConfigError("Для Telegram задайте API_ID и API_HASH в member.env.")
    path = Path(folder)/"telegram.session"
    if path.is_symlink() or (not interactive and not path.is_file()):
        raise ConfigError(LOGIN_REQUIRED)
    client = TelegramClient(str(path),int(api_id),api_hash,receive_updates=False,flood_sleep_threshold=0)
    client.session.save_entities = False
    return client


async def login(folder,settings):
    client = _client(folder,settings,interactive=True)
    try:
        await client.start()
        user = await client.get_me()
        if not isinstance(user, types.User) or user.bot:
            raise ConfigError("Нужен рабочий пользователь Telegram.")
        print("Вход в рабочий профиль Telegram выполнен.",flush=True)
        return 0
    except errors.FloodWaitError as exc:
        raise ConfigError(f"Telegram запросил паузу перед повторным входом на {exc.seconds} с.") from None
    except (errors.RPCError,OSError,ValueError) as exc:
        raise ConfigError(f"Вход в Telegram не подтверждён ({type(exc).__name__}).") from None
    finally:
        await client.disconnect()


@dataclass(frozen=True)
class _Group:
    catalog_id: str
    name: str
    country: str | None
    platform: str = "telegram"


def _verify(entity,username,expected=None):
    if (not isinstance(entity,types.Channel) or not entity.megagroup or entity.broadcast
            or entity.scam or entity.fake or not entity.title or excluded_title(entity.title)
            or (entity.username or "").casefold() != username
            or (expected and normal_title(entity.title)!=normal_title(expected) and not topic_for(entity.title))):
        raise ValueError("Telegram не подтвердил открытую учебную группу.")


def _source_message(item,username):
    author = getattr(item,"sender",None)
    if (stale_message(item) or getattr(item,"out",False) or getattr(item,"post",False)
            or getattr(item,"via_bot_id",None) or getattr(item,"fwd_from",None)
            or not isinstance(author,types.User) or author.bot or author.is_self or author.deleted):
        return None
    text = (getattr(item,"raw_text",None) or "").strip()
    if not text:
        return None
    contact = f"https://t.me/{author.username}" if USERNAME.fullmatch(author.username or "") else None
    return SocialMessage(str(item.id),text,f"https://t.me/{username}/{item.id}",contact)


class Reader:
    """Один клиент и один запрос за раз. Все площадки используют общую очередь заявок."""
    def __init__(self,client,radar,groups):
        self.client = client
        self.radar = radar
        self.groups = groups
        self.cache = {}
        self.cycle_no = 0
        self.activity = Activity(radar.db)
        self.labels = {r["username"]:_Group("telegram:"+r["username"],r["name"],r.get("country")) for r in groups}
        self.last_request = None
        configure(radar,groups)

    async def _request(self,operation,*args,**kwargs):
        while True:
            if self.last_request is not None:
                await asyncio.sleep(max(0,1.5-(time.monotonic()-self.last_request)))
            self.last_request = time.monotonic()
            try:
                return await operation(*args,**kwargs)
            except errors.FloodWaitError as exc:
                logging.warning("Telegram запросил паузу на %s с.",exc.seconds)
                await asyncio.sleep(exc.seconds+1)

    def _offset(self,key):
        row = self.radar.db.execute("SELECT position FROM source_offsets WHERE source=?",(key,)).fetchone()
        return int(row[0]) if row else None

    async def _unchanged(self, rows):
        """Пропускаем историю только при подтверждении текущего номера сообщения."""
        if not callable(self.client) or self.cycle_no % 10 == 1:
            return set()
        peers = {}
        now = time.monotonic()
        for row in rows:
            name = row["username"]
            entity, expiry = self.cache.get(name,(None,0))
            if expiry <= now or not getattr(entity,"access_hash",None):
                continue
            cursor = self._offset(self.labels[name].catalog_id)
            if cursor and self._offset("tg-origin:"+name)==entity.id:
                peers[entity.id] = (name, cursor, types.InputDialogPeer(utils.get_input_peer(entity)))
        if not peers:
            return set()
        try:
            result = await self._request(self.client,functions.messages.GetPeerDialogsRequest(
                [p[2] for p in peers.values()]))
        except AUTH_ERRORS:
            raise ConfigError(LOGIN_REQUIRED) from None
        except (errors.RPCError, OSError, ValueError):
            return set()
        unchanged=set()
        for dialog in getattr(result,"dialogs",()):
            item=peers.get(getattr(dialog.peer,"channel_id",None))
            if item and dialog.top_message==item[1]:
                unchanged.add(item[0])
        return unchanged

    async def audit(self,now):
        """Отдельная проба без продвижения курсоров и записи сообщений."""
        start=now.replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=1)
        report=dict(read=0,active=0,partial=0,error=0,yesterday=0,today=0,top=[])
        first={}
        for row in self.groups:
            name=row["username"]
            try:
                entity=await self._request(self.client.get_entity,name)
                _verify(entity,name,row["name"])
                if self._offset("tg-origin:"+name) not in (None,entity.id):
                    raise ValueError("Сменилась группа")
                src=self.radar.scoped(Source("telegram",name,entity.title,row.get("country")),name)
                if src is None:
                    continue
                offset=0
                active=False
                hits={}
                for _ in range(10):
                    batch=await self._request(self.client.get_messages,entity,limit=PAGE,offset_id=offset)
                    reached=False
                    for item in batch:
                        stamp=getattr(item,"date",None)
                        if not isinstance(stamp,datetime):
                            continue
                        if stamp.tzinfo is None:
                            stamp=stamp.replace(tzinfo=timezone.utc)
                        if stamp<start:
                            reached=True
                            continue
                        if stamp>now:
                            continue
                        if getattr(item,"chat",None) is not None:
                            _verify(item.chat,name,row["name"])
                            if item.chat.id!=entity.id:
                                raise ValueError("Другая группа")
                        msg=_source_message(item,name)
                        if msg is None:
                            continue
                        active=True
                        if self.radar.matches(src,msg,name):
                            fp=отпечаток(msg.text)
                            hits[fp]=min(stamp,hits.get(fp,stamp))
                    if reached or len(batch)<PAGE:
                        break
                    next_id=min(m.id for m in batch)
                    if offset and offset<=next_id:
                        raise ValueError("Повтор страницы")
                    offset=next_id
                else:
                    report["partial"]+=1
            except AUTH_ERRORS:
                raise ConfigError(LOGIN_REQUIRED) from None
            except (errors.RPCError,OSError,ValueError):
                report["error"]+=1
                continue
            report["read"]+=1
            report["active"]+=int(active)
            for fp,stamp in hits.items():
                first[fp]=min((stamp,name),first.get(fp,(stamp,name)))
        counts={}
        for stamp,name in first.values():
            report["today" if stamp.astimezone(MSK).date()==now.date() else "yesterday"]+=1
            counts[name]=counts.get(name,0)+1
        report["top"]=sorted(counts.items(),key=lambda pair:-pair[1])[:10]
        return report

    async def _read(self,username):
        entity,expiry = self.cache.get(username,(None,0))
        label = self.labels[username]
        if time.monotonic() >= expiry:
            entity = await self._request(self.client.get_entity,username)
            _verify(entity,username,label.name)
            self.cache[username] = (entity,time.monotonic()+6*3600)
        key = label.catalog_id
        # Переназначенный username не должен переключить выдачу на чужой чат.
        pinned = self._offset("tg-origin:"+username)
        if pinned is not None and pinned!=entity.id:
            raise ValueError("Адрес передан другой группе.")
        cursor = self._offset(key)
        options = {"limit":FIRST_PAGE} if cursor is None else {"limit":PAGE,"min_id":cursor,"reverse":True}
        batch = await self._request(self.client.get_messages,entity,**options)
        source = Source("telegram",username,entity.title,label.country)
        newest = cursor or 0
        messages = []
        for item in sorted(batch,key=lambda m:m.id):
            current = getattr(item,"chat",None)
            if current is not None:
                _verify(current,username,label.name)
                if current.id!=entity.id:
                    raise ValueError("Сообщение из другой группы.")
            if item.id<=newest:
                continue
            newest = item.id
            message = _source_message(item,username)
            if message:
                messages.append(message)
        db = self.radar.db
        with db:
            self.radar.mark_read("telegram")
            profile = load_preferences(db,self.radar.owner)
            if profile is not None and self.radar.scoped(source,username) is not None:
                self.activity.observe(label,[m.text for m in messages],profile)
            for message in messages:
                self.radar.put(source,message,username,initial=cursor is None)
            db.executemany("INSERT OR REPLACE INTO source_offsets(source,position) VALUES (?,?)",
                           [(key,str(newest)),("tg-origin:"+username,str(entity.id))])
        return len(messages)

    async def cycle(self):
        started = time.monotonic()
        self.radar.clean_local()
        report = dict(bound=len(self.groups),read=0,empty=0,error=0,texts=0,unchanged=0)
        self.cycle_no+=1
        profile=load_preferences(self.radar.db,self.radar.owner)
        ordered=self.groups
        if profile:
            priority={r["key"]:scan_priority(r) for r in self.activity.rows(self.labels.values(),profile)}
            ordered=sorted(self.groups,key=lambda r:priority[self.labels[r["username"]].catalog_id])
        for i,row in enumerate(ordered):
            if i%DIALOG_BATCH==0:
                unchanged=await self._unchanged(ordered[i:i+DIALOG_BATCH])
                if unchanged:
                    with self.radar.db:
                        self.radar.mark_read("telegram")
            username = row["username"]
            status = "telegram:"+username
            if username in unchanged:
                self.radar.status[status]="пусто"
                report["empty"]+=1
                report["unchanged"]+=1
                continue
            try:
                count = await self._read(username)
            except AUTH_ERRORS:
                raise ConfigError(LOGIN_REQUIRED) from None
            except (errors.RPCError,OSError,ValueError) as exc:
                self.cache.pop(username,None)
                logging.warning("Telegram · @%s · %s",username,type(exc).__name__)
                self.radar.status[status] = "ошибка"
                report["error"] += 1
            else:
                self.radar.status[status] = "доступен" if count else "пусто"
                report["read" if count else "empty"] += 1
                report["texts"] += count
        profile = load_preferences(self.radar.db,self.radar.owner)
        if profile:
            report["activity"] = self.activity.rows(self.labels.values(),profile)
            self.radar.counts["tg_activity"]=report["activity"][:5]
        report.update(updated=int(time.time()),seconds=round(time.monotonic()-started))
        return report


async def monitor(root,folder,settings,radar,*,audit=False):
    groups = load_groups(root)
    pause = int(settings.get("CYCLE_PAUSE") or 90)
    if not 30 <= pause <= 86400:
        raise ConfigError("CYCLE_PAUSE должен быть от 30 до 86400 секунд.")
    client = _client(folder,settings,interactive=False)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise ConfigError(LOGIN_REQUIRED)
        me = await client.get_me()
        if not isinstance(me,types.User) or me.bot:
            raise ConfigError(LOGIN_REQUIRED)
        reader = Reader(client,radar,groups)
        if audit:
            report=await reader.audit(datetime.now(MSK))
            print(f"Telegram · прочитано {report['read']}, активных {report['active']}, "
                  f"история неполная {report['partial']}, ошибок {report['error']}. "
                  f"Вчера {report['yesterday']}, сегодня {report['today']}, "
                  f"уникальных заявок {report['yesterday']+report['today']}.")
            for name,count in report["top"]:
                print(f"@{name} · {count}")
            return 0 if report["read"] else 2
        while True:
            # Не сдвигаем позицию до сохранения фильтров пользователя.
            if load_preferences(radar.db,radar.owner) is None:
                await asyncio.sleep(5)
                continue
            report = await reader.cycle()
            tmp = Path(folder)/"tg-status.tmp"
            tmp.write_text(json.dumps(report,ensure_ascii=False),encoding="utf-8")
            tmp.replace(Path(folder)/"tg-status.json")
            print(f"Telegram · групп {report['bound']}, доступно {report['read']+report['empty']}, с текстами {report['read']}, "
                  f"без новых текстов {report['empty']}, ошибок {report['error']}, "
                  f"текстов {report['texts']}, за {report['seconds']} с.",flush=True)
            await asyncio.sleep(pause)
    except AUTH_ERRORS:
        raise ConfigError(LOGIN_REQUIRED) from None
    except (errors.RPCError,OSError) as exc:
        raise ConfigError(f"Не удалось подключиться к Telegram ({type(exc).__name__}).") from None
    finally:
        await client.disconnect()
