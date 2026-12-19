"""История настроенных групповых чатов через MAX Bot API."""

import asyncio
import json
import re
import ssl
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSSLError, ClientTimeout, ContentTypeError

from social import SocialMessage, Source, SourceError


API_URL = "https://platform-api2.max.ru"
HISTORY_LIMIT = 100
MAX_CATCHUP_PAGES = 100
REQUEST_INTERVAL = 0.05


class MaxSource:
    def __init__(self, session, token, *, ca_file=None):
        self._session = session
        self._token = token
        self._ssl = True
        self._group_ids = set()
        self._request_lock = asyncio.Lock()
        self._next_request = 0.0
        if ca_file:
            try:
                self._ssl = ssl.create_default_context()
                self._ssl.load_verify_locations(cafile=ca_file)
            except (OSError, ValueError):
                raise SourceError("MAX: не удалось загрузить сертификат из MAX_CA_FILE") from None

    async def _request(self, path, *, params=None, payload=None):
        async with self._request_lock:
            loop = asyncio.get_running_loop()
            delay = self._next_request - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            self._next_request = loop.time() + REQUEST_INTERVAL
        try:
            send = self._session.get if payload is None else self._session.post
            async with send(
                f"{API_URL}{path}",
                **({"params": params} if payload is None else {"json": payload}),
                headers={"Authorization": self._token},
                timeout=ClientTimeout(total=15),
                ssl=self._ssl,
                allow_redirects=False,
                raise_for_status=False,
            ) as response:
                if response.status == 401:
                    raise SourceError("MAX: недействительный токен бота (HTTP 401)")
                if response.status in (403, 404) and path not in ("/subscriptions", "/me"):
                    raise SourceError(
                        f"MAX: доступ к чату или его истории отсутствует (HTTP {response.status}). "
                        "Проверьте chat_id и права бота-администратора (read_all_messages)"
                    )
                if response.status == 429:
                    raise SourceError("MAX: превышен лимит запросов (HTTP 429)")
                if response.status != 200:
                    raise SourceError(f"MAX: ошибка запроса (HTTP {response.status})")
                return await response.json()
        except ClientSSLError:
            raise SourceError("MAX: ошибка TLS. Проверьте доверие к сертификату Минцифры или MAX_CA_FILE") from None
        except (ContentTypeError, ValueError):
            raise SourceError("MAX: API вернул ответ в неожиданном формате") from None
        except (ClientError, TimeoutError, OSError):
            raise SourceError("MAX: API недоступен. Проверьте соединение и повторите запрос") from None

    async def verify_bot(self) -> None:
        bot = await self._request("/me")
        if not isinstance(bot, dict) or bot.get("is_bot") is not True:
            raise SourceError("MAX: API не подтвердил, что токен принадлежит боту")

    async def subscribe(self, url: str, secret: str) -> None:
        if not isinstance(secret, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{5,256}", secret):
            raise SourceError("MAX: секрет Webhook должен содержать 5–256 символов из A–Z, a–z, 0–9, _ и -")
        try:
            parsed = urlsplit(url) if isinstance(url, str) else None
        except ValueError:
            parsed = None
        if (not parsed or parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or ":" in parsed.netloc or "#" in url or re.search(r"[\s\\\x00-\x1f\x7f]", url)):
            raise SourceError("MAX: укажите HTTPS-адрес Webhook без порта, данных входа и фрагмента")
        result = await self._request("/subscriptions", payload={
            "url": url, "secret": secret,
            "update_types": ["bot_added", "bot_removed", "message_created", "bot_admin_permissions_changed"],
        })
        if not isinstance(result, dict) or result.get("success") is not True:
            raise SourceError("MAX: API не подтвердил подписку на события Webhook")

    async def group(self, chat_id: str | int) -> Source:
        chat_id = str(chat_id)
        if not re.fullmatch(r"-?[1-9][0-9]{0,18}", chat_id) or not -(2**63) <= int(chat_id) < 2**63:
            raise SourceError("MAX: недопустимый chat_id")
        chat = await self._request(f"/chats/{chat_id}")
        if not isinstance(chat, dict) or str(chat.get("chat_id")) != chat_id:
            raise SourceError("MAX: API вернул данные другого чата или не указал его chat_id")
        if chat.get("type") != "chat":
            raise SourceError("MAX: выбранный источник должен быть групповым чатом")
        if chat.get("status") != "active":
            raise SourceError("MAX: бот не является активным участником чата")
        title = chat.get("title")
        name = " ".join(title.split()) if isinstance(title, str) else ""
        name = "".join(c for c in name if c.isprintable())[:160].strip()
        return Source("max", chat_id, name or f"MAX {chat_id}")

    async def _verify_group(self, source):
        chat_id = source.identifier
        if chat_id in self._group_ids:
            return
        await self.group(chat_id)
        member = await self._request(f"/chats/{chat_id}/members/me")
        if (not isinstance(member, dict) or member.get("is_admin") is not True
                or not isinstance(member.get("permissions"), list)
                or "read_all_messages" not in member["permissions"]):
            raise SourceError("MAX: для чтения истории назначьте бота администратором с правом read_all_messages")
        self._group_ids.add(chat_id)

    async def _history(self, source, count, **period):
        await self._verify_group(source)
        payload = await self._request("/messages", params={"chat_id": source.identifier, "count": count, **period})
        if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
            raise SourceError("MAX: в ответе API отсутствует список сообщений")
        return payload["messages"]

    async def check(self, source):
        self._group_ids.discard(source.identifier)
        rows = await self._history(source, 1)
        if any(not isinstance(item, dict) or not _in_chat(item, source) for item in rows):
            raise SourceError("MAX: история не соответствует настроенному групповому чату")

    async def read(self, source):
        history = await self._history(source, HISTORY_LIMIT)
        return self._messages(source, reversed(history))

    async def read_since(self, source: Source, cursor: str | None) -> tuple[list[SocialMessage], str]:
        previous, known = _position(cursor)
        # История идёт от новых к старым. Перекрываем одну миллисекунду
        # по обеим границам: в одном чате сообщения могут иметь одинаковое время.
        # В GET /messages параметр to задаёт нижнюю границу, from — верхнюю.
        period = {"to": max(0, previous - 1)} if cursor else {}
        oldest = None
        newest = previous
        seen = set(known)
        pending = {}
        for _ in range(MAX_CATCHUP_PAGES):
            page = await self._history(source, HISTORY_LIMIT, **period)
            if not page:
                break
            timestamps = []
            for item in page:
                stamp = item.get("timestamp") if isinstance(item, dict) else None
                if type(stamp) is not int or not 0 <= stamp < 2**63:
                    raise SourceError("MAX: некорректное время сообщения в истории")
                if not _in_chat(item, source):
                    raise SourceError("MAX: история не соответствует настроенному групповому чату")
                timestamps.append(stamp)
                if stamp < previous:
                    continue
                if stamp > newest:
                    newest = stamp
                    seen.clear()
                body = item.get("body")
                mid = body.get("mid") if isinstance(body, dict) else None
                if not isinstance(mid, str) or not mid:
                    continue
                if stamp == newest:
                    seen.add(mid)
                if stamp > previous or mid not in known:
                    pending.setdefault(mid, item)
            lower = min(timestamps)
            if cursor is None or len(page) < HISTORY_LIMIT or lower < previous:
                break
            if oldest is not None and lower >= oldest:
                raise SourceError("MAX: повторилась граница истории. Проверьте интервал времени и плотность сообщений")
            oldest = lower
            period["from"] = oldest + 1
        else:
            raise SourceError("MAX: за один проход превышен предел в 100 страниц. Позиция чтения сохранена")
        # При одинаковом времени сохраняем обратный к выдаче API порядок.
        ordered = sorted(reversed(pending.values()), key=lambda item: item["timestamp"])
        return self._messages(source, ordered), json.dumps([newest, sorted(seen)], separators=(",", ":"))

    @staticmethod
    def _messages(source, history):
        messages = []
        for item in history:
            if not isinstance(item, dict) or not isinstance(item.get("body"), dict):
                continue
            if not _in_chat(item, source):
                continue
            body = item["body"]
            message_id = body.get("mid")
            message_text = body.get("text")
            if not isinstance(message_id, str) or not message_id:
                continue
            if not isinstance(message_text, str) or not message_text.strip():
                continue
            sender = item.get("sender")
            if isinstance(sender, dict) and sender.get("is_bot") is True:
                continue
            messages.append(SocialMessage(message_id, message_text, None))
        return messages


def _in_chat(item, source):
    recipient = item.get("recipient")
    return (isinstance(recipient, dict) and recipient.get("chat_type") == "chat"
            and str(recipient.get("chat_id")) == source.identifier)


def _position(cursor):
    if cursor is None:
        return 0, set()
    try:
        timestamp, ids = json.loads(cursor)
        if (type(timestamp) is int and 0 <= timestamp < 2**63 and isinstance(ids, list)
                and all(isinstance(item, str) for item in ids)):
            return timestamp, set(ids)
    except (ValueError, TypeError):
        pass
    raise SourceError("MAX: некорректная сохранённая позиция чтения")
