"""Общий формат источника и цикл чтения для новых площадок."""
import asyncio
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re

from niches import COUNTRIES


@dataclass(frozen=True)
class Source:
    platform: str
    identifier: str
    name: str
    country: str | None = None
    # Совместимость с прежним адаптером. В настройках радара разрешены только беседы.
    comments: bool = False


@dataclass(frozen=True)
class SocialMessage:
    id: str
    text: str
    url: str | None
    contact: str | None = None


class SourceError(Exception):
    """Ошибка источника с сообщением, пригодным для журнала."""


def load_sources(path: Path) -> list[Source]:
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    return parse_sources(raw, path.name)


def parse_sources(raw, filename="social_sources.json"):
    if not isinstance(raw, dict):
        raise ValueError(f"{filename} должен содержать объект с площадками.")
    sources = []
    seen = set()
    for platform, entries in raw.items():
        if platform not in {"vk", "max"} or not isinstance(entries, list):
            raise ValueError(f"{filename}: неизвестная площадка или список задан неверно ({platform}).")
        for number, item in enumerate(entries, 1):
            label = f"{filename}, {platform}, запись {number}"
            if not isinstance(item, dict) or item.keys() - {"id", "name", "country"}:
                raise ValueError(f"{label}: проверьте поля id, name и country.")
            raw_id = item.get("id")
            identifier = str(raw_id).strip() if type(raw_id) in (str, int) else ""
            if platform == "max":
                if not re.fullmatch(r"-?[1-9][0-9]{0,18}", identifier) or not -(2**63) <= int(identifier) < 2**63:
                    raise ValueError(f"{label}: укажите числовой chat_id MAX.")
            else:
                if not re.fullmatch(r"[0-9]{10}", identifier) or not 2_000_000_001 <= int(identifier) <= 2_147_483_647:
                    raise ValueError(f"{label}: укажите peer_id групповой беседы ВК.")
            name, country = item.get("name"), item.get("country")
            if not isinstance(name, str) or not name.strip() or not name.isprintable() or len(name) > 160:
                raise ValueError(f"{label}: укажите название источника в одну строку.")
            if country is not None and (not isinstance(country, str) or country not in COUNTRIES):
                raise ValueError(f"{label}: неизвестный код country.")
            key = platform, identifier
            if key in seen:
                raise ValueError(f"{label}: этот источник уже добавлен.")
            seen.add(key)
            sources.append(Source(platform, identifier, name.strip(), country))
    return sources


async def check_source(source, adapter):
    try:
        await adapter.check(source)
    except SourceError as error:
        print(f"{source.name} ({source.identifier}) | {source.platform} | ошибка | {error}")
        return False
    print(f"{source.name} ({source.identifier}) | {source.platform} | доступен | чтение подтверждено")
    return True


async def poll_source(source, adapter, accept, once, *, db=None, lock=None, status=None):
    key = f"{source.platform}:{source.identifier}"
    # Старые адаптеры возвращают снимок, API умеют дочитывать историю с сохранённой позиции.
    resumable = callable(getattr(type(adapter), "read_since", None))
    cursor = None
    if resumable and db is not None:
        row = db.execute("SELECT position FROM source_offsets WHERE source=?", (key,)).fetchone()
        cursor = row[0] if row else None
    delay = getattr(type(adapter), "poll_interval", 60)
    failures = 0
    while True:
        try:
            if resumable:
                messages, next_cursor = await adapter.read_since(source, cursor)
            else:
                messages = await adapter.read(source)
        except SourceError as error:
            failures += 1
            if failures == 1 or failures % 10 == 0:
                logging.warning("%s · %s: %s", source.platform, source.name, error)
            if status is not None:
                status[key] = "ошибка"
            if once:
                return False
        else:
            if not failures and status is not None and key not in status:
                logging.info("%s · %s: чтение началось", source.platform, source.name)
            if failures:
                logging.info("%s · %s: чтение восстановлено", source.platform, source.name)
            failures = 0
            if status is not None:
                status[key] = "доступен"
            for message in messages:
                await accept(source, message)
            if resumable and next_cursor is not None and next_cursor != cursor:
                if db is not None:
                    async with lock:
                        with db:
                            db.execute("INSERT OR REPLACE INTO source_offsets VALUES (?, ?)", (key, next_cursor))
                cursor = next_cursor
            if once:
                return True
        await asyncio.sleep(min(120, delay * 2 ** min(failures, 4)))
