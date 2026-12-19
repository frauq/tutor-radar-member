"""История указанных групповых бесед ВКонтакте через VK API."""

import asyncio
import re

from aiohttp import ClientError, ClientSession, ClientTimeout

from social import SocialMessage, Source, SourceError

HISTORY_URL = "https://api.vk.com/method/messages.getHistory"
BY_CMID_URL = "https://api.vk.com/method/messages.getByConversationMessageId"
CONVERSATIONS_URL = "https://api.vk.com/method/messages.getConversations"
PERMISSIONS_URL = "https://api.vk.com/method/groups.getTokenPermissions"
API_VERSION = "5.199"
HISTORY_LIMIT = 100
MAX_CATCHUP_PAGES = 100
MAX_CONVERSATION_PAGES = 100
REQUEST_INTERVAL = 0.35


class VkChatSource:
    def __init__(self, session: ClientSession, token: str, *, group_id: int | None = None):
        self._session = session
        self._token = token
        self._group_id = group_id
        self._lock = asyncio.Lock()
        self._next_request = 0.0
        self._verified_community = False

    async def verify_community(self) -> None:
        # В отличие от messages.getConversations, этот метод принимает только ключ сообщества.
        if self._verified_community:
            return
        result = await self._call(PERMISSIONS_URL, {})
        if type(result.get("mask")) is not int or result["mask"] < 0 or not isinstance(result.get("permissions"), list):
            raise SourceError("ВК: не удалось подтвердить ключ сообщества")
        self._verified_community = True

    async def discover(self) -> list[Source]:
        """Беседы сообщества. Проверка доступности истории делается отдельно через check."""
        await self.verify_community()
        groups = {}
        offset = 0
        for _ in range(MAX_CONVERSATION_PAGES):
            result = await self._call(CONVERSATIONS_URL, {"offset": offset, "count": 200, "filter": "all"})
            count, page = result.get("count"), result.get("items")
            if (type(count) is not int or count < 0 or not isinstance(page, list)
                    or len(page) > 200 or (not page and offset < count)):
                raise SourceError("ВК: неверный ответ при получении списка бесед")
            for item in page:
                source = _conversation_source(item)
                if source is not None:
                    groups[source.identifier] = source
            offset += len(page)
            if offset >= count:
                return list(groups.values())
        raise SourceError("ВК: список диалогов превысил лимит страниц. Укажите группы вручную")

    async def check(self, source: Source) -> None:
        await self._history(source, 1)

    async def read(self, source: Source) -> list[SocialMessage]:
        history = await self._history(source, HISTORY_LIMIT)
        return self._messages(reversed(history))

    async def read_since(self, source: Source, cursor: str | None) -> tuple[list[SocialMessage], str]:
        if cursor is not None and not re.fullmatch(r"[0-9]{1,19}", cursor):
            raise SourceError("ВК: некорректная сохранённая позиция чтения")
        previous = int(cursor or 0)
        history = await self._history(source, HISTORY_LIMIT)
        items = self._by_cmid(history)
        if not items or max(items) <= previous:
            return [], str(previous)

        # У сообщений от имени сообщества id часто равен нулю. Заполняем разрыв
        # по ID внутри этой беседы, не завися от смещения при новых публикациях.
        if cursor is not None and len(history) == HISTORY_LIMIT:
            oldest = min(items)
            end = min(oldest, previous + 1 + MAX_CATCHUP_PAGES * HISTORY_LIMIT)
            for start in range(previous + 1, end, HISTORY_LIMIT):
                stop = min(start + HISTORY_LIMIT, end)
                ids = ",".join(str(i) for i in range(start, stop))
                page = await self._request(source, BY_CMID_URL, {"conversation_message_ids": ids})
                missing = self._by_cmid(page)
                if any(not start <= cmid < stop for cmid in missing):
                    raise SourceError("ВК: API вернул сообщения за пределами запрошенного диапазона")
                items.update(missing)
            if end < oldest:
                # Большой разрыв обрабатываем частями, сохраняя порядок доставки.
                batch = [items[i] for i in sorted(items) if previous < i < end]
                return self._messages(batch), str(end - 1)
        batch = [items[i] for i in sorted(items) if i > previous]
        return self._messages(batch), str(max(items))

    @staticmethod
    def _by_cmid(history):
        items = {}
        for item in history:
            cmid = item.get("conversation_message_id")
            if type(cmid) is not int or cmid <= 0:
                raise SourceError("ВК: отсутствует ID сообщения внутри беседы")
            items[cmid] = item
        return items

    @staticmethod
    def _messages(history):
        messages = []
        for item in history:
            if any(item.get(flag) for flag in ("action", "deleted", "out", "is_unavailable", "is_cropped")):
                continue
            text = item.get("text")
            cmid = item.get("conversation_message_id")
            if type(cmid) is not int or cmid < 1 or not isinstance(text, str) or not text.strip():
                continue
            author = item.get("from_id")
            contact = None
            if type(author) is int and author > 0 and not item.get("fwd_messages"):
                contact = f"https://vk.com/id{author}"
            messages.append(SocialMessage(str(cmid), text.strip(), None, contact))
        return messages

    async def _history(self, source: Source, count: int) -> list[dict]:
        history = await self._request(source, HISTORY_URL, {"count": count, "rev": 0})
        return history[:count]

    async def _request(self, source: Source, url: str, params: dict) -> list[dict]:
        if not re.fullmatch(r"[0-9]{10}", source.identifier) or not 2_000_000_000 < int(source.identifier) < 2**31:
            raise SourceError("ВК: укажите peer_id групповой беседы")
        peer_id = int(source.identifier)
        result = await self._call(url, {"peer_id": peer_id, **params})
        history = result.get("items")
        if not isinstance(history, list) or not all(isinstance(item, dict) for item in history):
            raise SourceError("ВК: в ответе API отсутствует список сообщений")
        if any(item.get("peer_id") != peer_id for item in history):
            raise SourceError("ВК: peer_id в ответе не совпадает с настроенной беседой")
        if history and all(item.get("is_cropped") for item in history):
            raise SourceError("ВК: бот получил урезанные сообщения. Выдайте ему доступ ко всей переписке")
        return history

    async def _call(self, url: str, params: dict) -> dict:
        form = {**params, "access_token": self._token, "v": API_VERSION}
        if url != PERMISSIONS_URL and self._group_id is not None:
            form["group_id"] = self._group_id

        try:
            async with self._lock:
                loop = asyncio.get_running_loop()
                delay = self._next_request - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                self._next_request = loop.time() + REQUEST_INTERVAL
                async with self._session.post(
                    url, data=form, timeout=ClientTimeout(total=15), allow_redirects=False,
                    raise_for_status=False,
                ) as response:
                    if response.status != 200:
                        raise SourceError(f"ВК: ошибка запроса API (HTTP {response.status})")
                    try:
                        payload = await response.json(content_type=None)
                    except ValueError:
                        raise SourceError("ВК: ответ API не в формате JSON") from None
        except (ClientError, TimeoutError, OSError):
            raise SourceError("ВК: не удалось получить ответ API. Проверьте соединение и повторите запрос") from None

        if isinstance(payload, dict) and "error" in payload:
            raise _api_error(payload["error"])
        result = payload.get("response") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            raise SourceError("ВК: в ответе API отсутствует объект response")
        return result


def _conversation_source(item) -> Source | None:
    conversation = item.get("conversation") if isinstance(item, dict) else None
    if not isinstance(conversation, dict) or not isinstance(conversation.get("peer"), dict):
        raise SourceError("ВК: в списке бесед отсутствуют данные о собеседнике")
    peer = conversation["peer"]
    peer_id = peer.get("id")
    if peer.get("type") != "chat" or type(peer_id) is not int or not 2_000_000_000 < peer_id < 2**31:
        return None
    settings = conversation.get("chat_settings")
    if not isinstance(settings, dict) or settings.get("state") != "in" or settings.get("is_group_channel"):
        return None
    last = item.get("last_message")
    if isinstance(last, dict) and last.get("is_cropped"):
        return None
    title = settings.get("title")
    if not isinstance(title, str):
        return None
    name = " ".join("".join(c if c.isprintable() else " " for c in title).split())[:160]
    return Source("vk", str(peer_id), name) if name else None


def _api_error(error: object) -> SourceError:
    code = error.get("error_code") if isinstance(error, dict) else None
    if type(code) is not int:
        return SourceError("ВК: API вернул ошибку")
    suffix = f" (код API {code})"
    if code in (5, 27):
        return SourceError("ВК: проверьте токен" + suffix)
    if code in (20, 21, 28, 1051):
        return SourceError("ВК: токен или приложение не поддерживает чтение сообщений" + suffix)
    if code in (7, 15, 917, 922, 927, 932, 935, 936):
        return SourceError("ВК: история недоступна. Проверьте peer_id и доступ ко всей переписке" + suffix)
    return SourceError("ВК: ошибка запроса API" + suffix)
