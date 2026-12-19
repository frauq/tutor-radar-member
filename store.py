"""Запоминаем доставку только после успешной отправки."""
import hashlib
import json
import sqlite3
import unicodedata
from niches import Preferences


def открыть(путь):
    база = sqlite3.connect(путь)
    база.execute("""CREATE TABLE IF NOT EXISTS seen (
        chat_id INTEGER NOT NULL, msg_id INTEGER NOT NULL, hash TEXT NOT NULL UNIQUE,
        PRIMARY KEY (chat_id, msg_id))""")
    база.execute("""CREATE TABLE IF NOT EXISTS preferences (
        owner INTEGER PRIMARY KEY, subjects TEXT NOT NULL, countries TEXT NOT NULL,
        allow_unknown_format INTEGER NOT NULL)""")
    база.execute("""CREATE TABLE IF NOT EXISTS source_offsets (
        source TEXT PRIMARY KEY, position TEXT NOT NULL)""")
    база.execute("CREATE TABLE IF NOT EXISTS radar_options (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return база


def radar_option(db, name, default):
    row = db.execute("SELECT value FROM radar_options WHERE name=?", (name,)).fetchone()
    return json.loads(row[0]) if row else default


def set_radar_option(db, name, value):
    db.execute("INSERT OR REPLACE INTO radar_options(name,value) VALUES (?,?)",
               (name, json.dumps(value, ensure_ascii=False)))


def load_preferences(db, owner):
    row = db.execute("SELECT subjects, countries, allow_unknown_format FROM preferences WHERE owner=?",
                     (owner,)).fetchone()
    if row:
        return Preferences(frozenset(json.loads(row[0])), frozenset(json.loads(row[1])), bool(row[2]))
    return None


def save_preferences(db, owner, profile):
    with db:
        db.execute("INSERT OR REPLACE INTO preferences VALUES (?, ?, ?, ?)",
                   (owner, json.dumps(sorted(profile.subjects)), json.dumps(sorted(profile.countries)),
                    profile.allow_unknown_format))


def отпечаток(текст):
    строка = " ".join(unicodedata.normalize("NFKC", текст).casefold().split())
    return hashlib.sha256(строка.encode("utf-8")).hexdigest()
