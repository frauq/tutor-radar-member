"""Выбранные пользователем группы в веб-версиях ВК и MAX."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import time
from urllib.parse import parse_qsl, urlsplit

from playwright.async_api import Error as BrowserError, async_playwright

from niches import COUNTRIES
from social import SocialMessage, Source, SourceError
from store import отпечаток


START = {"vk": "https://vk.com/im", "max": "https://web.max.ru/"}
PICKER = Path(__file__).with_name("web_pick.js").read_text(encoding="utf-8")
READ = r"""
config => {
    if (location.href !== config.url) return {error: 'address'};
    const header = document.querySelectorAll(config.heading);
    // Старые привязки сохраняют первый селектор. При двух разных лентах чтение запрещено.
    const maxHistory = config.platform==='max' && config.feed==='.openedChat .history .scrollListContent--bottom';
    const feeds = document.querySelectorAll(maxHistory ?
        config.feed+', .openedChat .history .windowChatScrollListContent' : config.feed);
    const visible = el => el.getClientRects().length > 0 &&
        getComputedStyle(el).visibility === 'visible' && !el.closest('[hidden],[aria-hidden=true]');
    if (header.length !== 1 || !visible(header[0]) ||
        header[0].innerText.trim().replace(/\s+/g,' ') !== config.name) return {error: 'heading'};
    if (maxHistory && (!header[0].closest('.openedChat') ||
        feeds[0]?.closest('.openedChat') !== header[0].closest('.openedChat'))) return {error:'group'};
    if (config.platform === 'max' && header[0].closest('.openedChat') &&
        !Array.from(header[0].closest('.openedChat').querySelectorAll('.headerWrapper .subtitle'))
            .some(el=>visible(el) && /\d\s*(?:тыс\.?\s*)?участни[кц]|\d\s+из\s+[\d\s]+\s+в сети/i.test(el.innerText)))
        return {error: 'group'};
    if (feeds.length !== 1 || !visible(feeds[0]) || feeds[0].contains(header[0])) return {error: 'feed'};
    const elements = Array.from(feeds[0].querySelectorAll(config.message));
    const excluded = 'nav,aside,form,[contenteditable=true],blockquote,[class*="quoted" i],'+
        '[class*="reply" i]:not([class*="--withReply" i]),[class*="forward" i],[class*="preview" i],[aria-hidden=true],'+
        '[data-outgoing=true],[data-is-out=true],[data-is-own=true],.message--out,.message--own,.is-outgoing';
    const messages = elements.filter(el => visible(el) && !el.closest(excluded) &&
        !el.parentElement?.closest(config.message))
        .slice(-200).filter(el => el.innerText.trim());
    const texts = messages.map(el => el.innerText.trim().slice(0,12000));
    const separators = [...feeds[0].querySelectorAll('.capsuleSeparator')].filter(el=>
        visible(el) && !el.closest('.messageWrapper'));
    let i=0, stamp='';
    const dates = messages.map(el=>{
        if (config.platform==='vk') {
            const label=el.closest('.ConvoHistory__dateStack')?.querySelector('.StickyDateSeparator .DateSeparator');
            return label && visible(label) ? label.innerText.trim().slice(0,32) : '';
        }
        while(i<separators.length && (separators[i].compareDocumentPosition(el)&Node.DOCUMENT_POSITION_FOLLOWING))
            stamp=separators[i++].innerText.trim().slice(0,32);
        return stamp;
    });
    const scroll=maxHistory && feeds[0].closest('.windowChatScrollListScrollable');
    if (scroll && config.latest && scroll.scrollHeight-scroll.clientHeight-scroll.scrollTop>32) {
        const buttons=[...header[0].closest('.openedChat').querySelectorAll(
            '.scrollButtonContainer button.fab-icon-button')].filter(visible);
        if (buttons.length===1 && !buttons[0].closest('form,.messageWrapper,[role=dialog]') &&
            /^[0-9\s+]*$/.test(buttons[0].innerText)) {
            buttons[0].click();
            return {error:'scrolling'};
        }
    }
    return texts.length ? {texts,dates} : {error: 'empty'};
}
"""


def chat_address(platform, value):
    """Убираем метки перехода ВК только с прямого адреса групповой беседы."""
    if platform != "vk" or not isinstance(value, str) or len(value) > 1024 or re.search(r"[\s\\]", value):
        return value
    try:
        parts = urlsplit(value)
    except ValueError:
        return value
    if (parts.query and not parts.fragment and re.fullmatch(r"/im/convo/200[0-9]{7}/?", parts.path)
            and all(key in {"entrypoint", "rp"} for key, _ in parse_qsl(parts.query, keep_blank_values=True))):
        direct = parts._replace(query="").geturl()
        if valid_address(platform, direct):
            return direct
    return value


def valid_address(platform, value):
    if not isinstance(value, str) or len(value) > 1024 or re.search(r"[\s\\]", value):
        return False
    try:
        url = urlsplit(value)
    except ValueError:
        return False
    if url.scheme != "https" or re.search(r"(?:token|password|session|code|auth|login|ticket)=", value, re.I):
        return False
    fields = parse_qsl(url.query, keep_blank_values=True)
    if any(key not in {"sel", "peer", "peer_id", "chat_id", "chatId", "conversation", "id"}
           for key, _ in fields):
        return False
    if platform == "max":
        return url.netloc == "web.max.ru"
    if platform != "vk":
        return False
    # ВК обозначает беседы как c<номер чата> или полным peer_id.
    peers = [val for key, val in fields if key in {"peer_id", "peer", "sel"}]
    path_peer = re.fullmatch(r"/im/convo/([^/]+)/?", url.path)
    if path_peer:
        peers.append(path_peer[1])
    if any(not (re.fullmatch(r"c[1-9][0-9]{0,9}", peer) or
                (re.fullmatch(r"[0-9]{10}", peer) and 2_000_000_000 < int(peer) < 2**31))
           for peer in peers):
        return False
    if url.netloc in {"web.vk.me", "messenger.vk.com", "messenger.vk.ru"}:
        return True
    return url.netloc in {"vk.com", "vk.ru", "www.vk.com", "www.vk.ru"} and (
        url.path == "/im" or url.path.startswith("/im/"))


@dataclass(frozen=True)
class WebChat:
    platform: str
    url: str
    name: str
    heading: str
    feed: str
    message: str
    country: str | None = None
    catalog_id: str | None = None

    def __post_init__(self):
        if not valid_address(self.platform, self.url):
            raise ValueError("Откройте беседу именно в веб-версии ВК или MAX.")
        if (not isinstance(self.name, str) or not 1 <= len(self.name.strip()) <= 160
                or not self.name.replace("\u200d", "").isprintable()):
            raise ValueError("Не удалось определить название группы.")
        if self.country is not None and (not isinstance(self.country, str) or self.country not in COUNTRIES):
            raise ValueError("Неизвестный код страны.")
        if self.catalog_id is not None and (not isinstance(self.catalog_id, str)
                                            or not re.fullmatch(r"[a-f0-9]{16}", self.catalog_id)):
            raise ValueError("Неизвестная запись каталога.")
        for value in (self.heading, self.feed, self.message):
            if not isinstance(value, str) or not 1 <= len(value) <= 2048:
                raise ValueError("Привяжите чат заново через --connect.")

    @property
    def source(self):
        identity = sha256(f"{self.url}\n{self.name}".encode()).hexdigest()[:24]
        return Source(self.platform, "web-" + identity, self.name, self.country)


def load_web_chats(path):
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(rows, list):
            raise ValueError
        items = [WebChat(**row) for row in rows]
        if len({item.source.identifier for item in items}) != len(items):
            raise ValueError
        return items
    except (TypeError, ValueError) as error:
        raise ValueError("Проверьте web_chats.json. Записи должны быть корректными и не повторяться.") from error


def save_web_chats(path, chats):
    data = [asdict(c) for c in chats]
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


@asynccontextmanager
async def browser_session(directory, *, background=False):
    async with async_playwright() as pw:
        try:
            context = await pw.chromium.launch_persistent_context(
                directory / ".radar-browser", headless=background, channel="chromium", accept_downloads=False,
                viewport={"width": 1200, "height": 800}, handle_sigint=False,
            )
        except BrowserError:
            raise SourceError("Не удалось открыть Chromium. Проверьте установку браузера, наличие экрана "
                              "для ручного входа и нет ли другой копии с этим профилем.") from None
        try:
            yield context
        finally:
            await context.close()


async def pick_chat(page, platform):
    address = chat_address(platform, page.url)
    if not valid_address(platform, address):
        raise SourceError("Откройте групповой чат в веб-версии выбранной площадки.")
    try:
        selection = await page.evaluate(PICKER)
    except BrowserError:
        raise SourceError("Вкладка закрыта или обновлена. Повторите выбор чата.") from None
    if selection is None:
        return None
    if address != chat_address(platform, page.url):
        raise SourceError("Во время привязки изменился адрес чата. Повторите выбор.")
    return WebChat(platform, address, **selection)


class WebChatReader:
    poll_interval = 4

    def __init__(self, context, chats):
        self.context = context
        self.chats = {c.source.identifier: c for c in chats}
        self.pages = {}
        self.opening = asyncio.Semaphore(3)
        self.last_read = {}
        self.empty = set()

    async def _extract(self, page, chat, *, latest=False):
        address = page.url
        if chat_address(chat.platform, address) != chat.url:
            return {"error": "address"}
        return await page.evaluate(READ, dict(asdict(chat), url=address,latest=latest))

    async def _open(self, chat):
        async with self.opening:
            page = await self.context.new_page()
            try:
                await page.goto(chat.url, wait_until="domcontentloaded", timeout=35000)
                self.pages[chat.source.identifier] = page
                # После загрузки оболочки списку сообщений ещё нужно время.
                for attempt in range(40):
                    try:
                        result = await self._extract(page, chat)
                    except BrowserError:
                        if page.is_closed() or attempt == 39:
                            raise
                        await asyncio.sleep(0.5)
                        continue
                    if "texts" in result or (chat.catalog_id and result.get("error") == "empty"):
                        return page
                    if attempt == 15:
                        print(f"{chat.name} · если открыт список бесед, выберите эту группу в её вкладке.",
                              flush=True)
                    await asyncio.sleep(0.5)
                return page
            except BaseException:
                self.pages.pop(chat.source.identifier, None)
                if not page.is_closed():
                    await page.close()
                raise

    async def read(self, source):
        chat = self.chats[source.identifier]
        self.empty.discard(source.identifier)
        try:
            page = self.pages.get(source.identifier)
            if page is None:
                page = await self._open(chat)
            if page.is_closed():
                self.pages.pop(source.identifier, None)
                raise SourceError("Вкладка чата закрыта. Повторное подключение при следующей проверке.")
            result = await self._extract(page, chat)
            if result.get("error") == "address":
                raise SourceError("Изменился адрес. Откройте исходную беседу в этой вкладке или войдите заново.")
        except BrowserError:
            raise SourceError("Браузер не смог открыть беседу. Проверьте соединение и вход на площадку.") from None
        if result.get("error") == "empty" and chat.catalog_id:
            self.last_read.pop(source.identifier, None)
            self.empty.add(source.identifier)
            return []
        if "texts" not in result:
            raise SourceError("Не совпадает заголовок или не видны сообщения. Проверьте вход, откройте нужную "
                              "группу, при изменении разметки повторите --connect.")
        self.last_read[source.identifier] = time.monotonic()
        return [SocialMessage("web-" + отпечаток(text), text, chat.url) for text in result["texts"]]

    async def check(self, source):
        if not await self.read(source):
            raise SourceError("Чат открыт, пока нет доступных текстовых сообщений.")
