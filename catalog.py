"""Каталог опубликованных приглашений, отдельно от проверенных чатов."""
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit, parse_qs

from niches import COUNTRIES
from web_chats import chat_address, valid_address


TOPICS = {"tutoring": "Поиск репетитора", "parents": "Родители", "exchange": "Обмен учениками",
          "exam": "Подготовка к экзаменам"}
NETWORKS = {"vk": "ВК", "max": "MAX"}


def matches_scope(source, row, scope):
    if scope.get("platform") and source.platform != scope["platform"]:
        return False
    if scope.get("topic") and (not row or row.get("topic") != scope["topic"]):
        return False
    def norm(s):
        return " ".join(s.lower().replace("ё", "е").split())
    query = norm(scope.get("query", ""))
    if not query:
        return True
    labels = [row["name"], row.get("invite_title", ""), *row.get("aliases", [])] if row else [source.name]
    return any(query in norm(label) for label in labels)


def catalog_rows(directory):
    rows = json.loads((directory / "chat_catalog.json").read_text(encoding="utf-8-sig"))
    if not isinstance(rows, list) or not rows or len(rows) > 200:
        raise ValueError("Проверьте размер каталога групп.")
    ids = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Проверьте запись каталога.")
        platform = row.get("platform")
        if platform not in NETWORKS or row.get("topic") not in TOPICS:
            raise ValueError("Неизвестная площадка или раздел каталога.")
        host = r"vk\.me" if platform == "vk" else r"max\.ru"
        if not re.fullmatch(r"https://" + host + r"/join/[A-Za-z0-9_+/=-]{15,140}", row.get("url", "")):
            raise ValueError("В каталоге должна быть ссылка-приглашение ВК или MAX.")
        if row.get("country") is not None and row["country"] not in COUNTRIES:
            raise ValueError("Неизвестная страна в каталоге.")
        if not isinstance(row.get("aliases", []), list) or not all(
                isinstance(s, str) and 1 <= len(s.strip()) <= 160
                for s in [row.get("name"), row.get("invite_title", row.get("name")), *row.get("aliases", [])]):
            raise ValueError("Проверьте названия групп.")
        # Для отдельных олимпиад объявление и приглашение находятся на главной.
        if not re.fullmatch(r"https://[a-zA-Z0-9.-]+/[^\s]*", row.get("evidence", "")):
            raise ValueError("Нужна ссылка на публикацию.")
        key = sha256(row["url"].encode()).hexdigest()[:16]
        if key in ids:
            raise ValueError("В каталоге повторяется приглашение.")
        row["key"] = key
        ids.add(key)
    return rows


def invitation_url(row):
    """Вход по приглашению в том же веб-клиенте, где открыт список групп."""
    url = row["url"]
    if row["platform"] == "max":
        if not re.fullmatch(r"https://max\.ru/join/[A-Za-z0-9_+/=-]{15,140}", url):
            raise ValueError("Ожидается приглашение в группу MAX.")
        return "https://web.max.ru" + urlsplit(url).path
    return url


def group_address(platform, value):
    """Положительные ID пользователей и общая страница со списком бесед не подходят."""
    value = chat_address(platform, value)
    if not valid_address(platform, value):
        return False
    parsed = urlsplit(value)
    fields = parse_qs(parsed.query)
    if platform == "vk":
        return bool(re.fullmatch(r"/im/convo/(?:c[0-9]+|[0-9]{10})/?", parsed.path)
                    or {"sel", "peer", "peer_id"} & fields.keys())
    # Публичные каналы дополнительно отсеиваются по заголовку страницы.
    parts = [parsed.path, parsed.fragment, *(fields.get("chat_id") or []), *(fields.get("chatId") or [])]
    return any(re.fullmatch(r"/?(?:(?:chat|chats)/)?-[1-9][0-9]{0,18}/?", p) for p in parts)
