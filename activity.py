"""Семидневные счётчики, отпечатки и рекомендации бесед без текстов сообщений."""
import json
import re
import time

from classifier import decision
from store import отпечаток


WINDOW = 7 * 86400
INVITE = re.compile(r"(?<![\w/])https://(?:vk\.me|max\.ru)/join/[A-Za-z0-9_+/=-]{15,140}(?=[.,!?»)\]]*(?:$|\s))")
TOPIC_PATTERNS = (
    ("exchange", re.compile(r"\bобмен\w*\s+(?:учениками|заявками|занятиями)|переда\w*\s+ученик",re.I)),
    ("exam", re.compile(r"\b(?:[ео]гэ|гиа|впр)\b|олимпиад|подготовк\w*.{0,16}экзамен",re.I)),
    ("tutoring", re.compile(r"репетитор|частн\w+\s+(?:урок|преподавател)|индивидуальн\w+\s+занят",re.I)),
    ("parents", re.compile(r"\b(?:родител|школ|гимнази|лице[йяеи]|ученик|мамочк|мамы\b|папы\b)",re.I)),
)
PROMO = re.compile(
    r"набираю|записывайтесь|скидк|промокод|заработ|распродаж|продаж|прода[её]м|ваканси|реклам|подпис"
    r"|\bплатн|оплат|плат[её]ж|взнос|стоимост|комисси|₽|\d\s*(?:руб|р\.|р\b|[$€])"
    r"|казино|крипт|инвестиц|ставки|розыгрыш|мошен|спам|обман|фейк|18\+"
    r"|\bне\s+(?:совет|рекоменд|заход|переход|вступ|присоедин|открыва)", re.I)


def recommended_links(text):
    """Не переносим тему одного приглашения на посторонние ссылки в рассылке."""
    links=INVITE.findall(text)
    if not 1<=len(links)<=4 or len(re.findall(r"https?://",text,re.I))!=len(links):
        return
    if PROMO.search(INVITE.sub(" ",text)):
        return
    for line in ([text] if len(links)==1 else text.splitlines()):
        urls=INVITE.findall(line)
        if len(urls)!=1:
            continue
        context=INVITE.sub(" ",line)
        for topic,pattern in TOPIC_PATTERNS:
            if pattern.search(context):
                yield urls[0],topic
                break


def profile_key(profile):
    return отпечаток(json.dumps([sorted(profile.subjects), sorted(profile.countries),
                                 profile.allow_unknown_format]))


class Activity:
    def __init__(self, db):
        self.db = db
        # executescript сделал бы неявный COMMIT транзакции вызывающего кода.
        db.execute("""CREATE TABLE IF NOT EXISTS activity_base (
                    chat TEXT PRIMARY KEY, profile TEXT, latest INTEGER,
                    initial INTEGER, initial_leads INTEGER)""")
        db.execute("""CREATE TABLE IF NOT EXISTS activity_seen (
                    chat TEXT, fingerprint BLOB, last_seen INTEGER, lead INTEGER,
                    PRIMARY KEY (chat, fingerprint)) WITHOUT ROWID""")
        db.execute("""CREATE INDEX IF NOT EXISTS activity_recent
                      ON activity_seen(last_seen)""")
        db.execute("""CREATE INDEX IF NOT EXISTS activity_requests
                      ON activity_seen(fingerprint) WHERE lead=1""")
        db.execute("""CREATE TABLE IF NOT EXISTS activity_samples (
                    chat TEXT, stamp INTEGER, messages INTEGER, leads INTEGER, ads INTEGER)""")
        db.execute("CREATE INDEX IF NOT EXISTS activity_group ON activity_samples(chat,stamp)")
        db.execute("CREATE INDEX IF NOT EXISTS activity_age ON activity_samples(stamp)")
        db.execute("""CREATE TABLE IF NOT EXISTS suggestions (
                    url TEXT, chat TEXT, fingerprint BLOB, stamp INTEGER, topic TEXT,
                    PRIMARY KEY (url,chat,fingerprint)) WITHOUT ROWID""")
        # У записей старой версии нет текста. Тему подтвердит следующее чтение.
        if "topic" not in {row[1] for row in db.execute("PRAGMA table_info(suggestions)")}:
            db.execute("ALTER TABLE suggestions ADD COLUMN topic TEXT")
        db.execute("CREATE INDEX IF NOT EXISTS suggestion_age ON suggestions(stamp)")

    def discover(self, rows, *, now=None):
        """Рейтинг рекомендаций, в том числе из предыдущей версии."""
        return self._rank(rows,now,automatic=False)

    def auto_candidates(self, rows, *, now=None):
        """Только приглашения с подтверждённым тематическим контекстом."""
        return self._rank(rows,now,automatic=True)

    def _rank(self, rows, now, *, automatic):
        now=int(time.time() if now is None else now)
        known={r["url"] for r in rows}
        results=self.db.execute("""SELECT url, COUNT(DISTINCT chat), COUNT(DISTINCT fingerprint)
            FROM suggestions WHERE stamp>? AND stamp<=? AND (?=0 OR topic IS NOT NULL)
            GROUP BY url ORDER BY 2 DESC,3 DESC,url""", (now-WINDOW,now,automatic))
        found=[]
        for url,groups,mentions in results:
            if url not in known and INVITE.fullmatch(url):
                row=dict(url=url,groups=groups,mentions=mentions)
                if automatic:
                    # Одна ссылка может встречаться в нескольких разных контекстах.
                    row["topic"]=self.db.execute("""SELECT topic FROM suggestions
                        WHERE url=? AND stamp>? AND stamp<=? AND topic IS NOT NULL
                        GROUP BY topic ORDER BY COUNT(DISTINCT chat) DESC,
                        COUNT(DISTINCT fingerprint) DESC, MAX(stamp) DESC, topic LIMIT 1""",
                        (url,now-WINDOW,now)).fetchone()[0]
                found.append(row)
                if len(found)==50:
                    break
        return found

    def observe(self, chat, texts, profile, *, now=None):
        """Вызывать внутри транзакции только при успешном чтении, в том числе пустой ленты."""
        now = int(time.time() if now is None else now)
        cutoff = now - WINDOW
        key = chat.catalog_id or chat.source.identifier
        prefs = profile_key(profile)
        execute = self.db.execute
        prior = execute("SELECT profile,latest FROM activity_base WHERE chat=?", (key,)).fetchone()
        if prior and now < prior[1]:
            return
        initial = not prior or prior[0] != prefs or prior[1] <= cutoff
        execute("DELETE FROM activity_seen WHERE last_seen<=?", (cutoff,))
        execute("DELETE FROM activity_samples WHERE stamp<=?", (cutoff,))
        execute("DELETE FROM activity_base WHERE latest<=?", (cutoff,))
        execute("DELETE FROM suggestions WHERE stamp<=?", (cutoff,))
        if initial:
            execute("DELETE FROM activity_seen WHERE chat=?", (key,))
            execute("DELETE FROM activity_samples WHERE chat=?", (key,))

        new = leads = ads = 0
        unique = {bytes.fromhex(отпечаток(t)): t for t in texts if t.strip()}
        for digest, text in unique.items():
            refreshed = execute("""UPDATE activity_seen SET last_seen=?
                                   WHERE chat=? AND fingerprint=?""", (now, key, digest))
            if refreshed.rowcount and "/join/" not in text:
                continue
            reason = decision(text, profile=profile, country=chat.country)
            if "/join/" in text and reason not in {"ad","vacancy","intermediary","closed","negated"}:
                for url,topic in recommended_links(text):
                    if refreshed.rowcount:
                        execute("""UPDATE suggestions SET topic=?
                            WHERE url=? AND chat=? AND fingerprint=? AND topic IS NULL""",
                            (topic,url,key,digest))
                    else:
                        execute("""INSERT INTO suggestions (url,chat,fingerprint,stamp,topic)
                            VALUES (?,?,?,?,?) ON CONFLICT(url,chat,fingerprint)
                            DO UPDATE SET topic=excluded.topic WHERE suggestions.topic IS NULL""",
                            (url,key,digest,now,topic))
            if refreshed.rowcount:
                continue
            new += 1
            ads += reason == "ad"
            if reason == "lead":
                # Первый снимок описывает саму группу. Для новых заявок зачитываем
                # только первое появление среди групп с этими же настройками.
                if initial or not execute("""SELECT 1 FROM activity_seen JOIN activity_base USING (chat)
                                             WHERE fingerprint=? AND lead=1 AND profile=? LIMIT 1""",
                                          (digest, prefs)).fetchone():
                    leads += 1
            execute("INSERT INTO activity_seen VALUES (?,?,?,?)", (key, digest, now, reason == "lead"))

        if initial:
            execute("INSERT OR REPLACE INTO activity_base VALUES (?,?,?,?,?)", (key, prefs, now, new, leads))
            new = leads = ads = 0
        else:
            execute("UPDATE activity_base SET latest=? WHERE chat=?", (now, key))
        execute("INSERT INTO activity_samples (chat,stamp,messages,leads,ads) VALUES (?,?,?,?,?)",
                (key, now, new, leads, ads))

    def rows(self, chats, profile, *, now=None):
        """hours — число часов UTC, в которых была хотя бы одна успешная проверка."""
        now = int(time.time() if now is None else now)
        fields = ("new", "leads", "ads", "hours", "samples", "initial", "initial_leads")
        records = self.db.execute("""
            SELECT chat, SUM(messages), SUM(leads), SUM(ads), COUNT(DISTINCT stamp/3600), COUNT(*),
                   initial, initial_leads
            FROM activity_base JOIN activity_samples USING (chat)
            WHERE profile=? AND stamp>? AND stamp<=? GROUP BY chat
            """, (profile_key(profile), now - WINDOW, now))
        data = {row[0]:row[1:] for row in records}
        rows = []
        for chat in chats:
            key = chat.catalog_id or chat.source.identifier
            counts = dict(zip(fields, data.get(key, (0,) * len(fields))))
            rows.append(dict(key=key, name=chat.name, platform=chat.platform, **counts))
        return sorted(rows, key=lambda row: (-row["leads"], -row["new"], row["key"]))
