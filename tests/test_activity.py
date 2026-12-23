from contextlib import closing

import pytest

from activity import Activity
from niches import Preferences
from store import открыть, отпечаток
from web_chats import WebChat


A = WebChat("vk", "https://vk.ru/im/convo/2000000001", "Школа", "h2", "main", "p", "ru", "a" * 16)
B = WebChat("max", "https://web.max.ru/-42", "Родители", "h2", "main", "p", "ru", "b" * 16)
MATH = Preferences({"math"}, {"ru"})
ENGLISH = Preferences({"english"}, {"ru"})
REQUEST = "Ищу репетитора по математике онлайн для 7 класса."
OTHER = "Нужен учитель английского онлайн для сына."
AD = "Я репетитор по математике, набираю учеников онлайн."
DAY = 86400


@pytest.fixture
def db():
    with closing(открыть(":memory:")) as conn:
        yield conn


def test_first_snapshot_separate_replay_and_privacy(db):
    tracker = Activity(db)
    with db:
        tracker.observe(A, [REQUEST, OTHER, REQUEST.upper(), "  "], MATH, now=0)
        tracker.observe(A, [REQUEST, OTHER, AD, "Добрый день!"], MATH, now=600)
    tracker = Activity(db)
    with db:
        tracker.observe(A, [AD, REQUEST.replace(" ", "   ")], MATH, now=3600)
    assert tracker.rows([A], MATH, now=3600) == [
        dict(key=A.catalog_id, name=A.name, platform="vk", samples=3, hours=2, initial=2, initial_leads=1,
             new=2, leads=0, ads=1)
    ]
    dump = "\n".join(db.iterdump())
    assert all(t not in dump for t in (REQUEST, A.url, A.name, OTHER, AD))


def test_empty_first_detection_crosspost_and_order(db):
    tracker = Activity(db)
    with db:
        for chat in [A, B]:
            tracker.observe(chat, [], MATH, now=1)
        tracker.observe(B, [REQUEST], MATH, now=2)
        tracker.observe(A, [REQUEST, "Привет", "Здравствуйте"], MATH, now=3)
    b, a = tracker.rows([A, B], MATH, now=4)
    assert (b["key"], b["initial"], b["leads"], b["new"]) == (B.catalog_id, 0, 1, 1)
    assert (a["key"], a["leads"], a["new"]) == (A.catalog_id, 0, 3)


def test_find_repeated_recommendations_no_external_requests(db):
    tracker=Activity(db)
    first="https://vk.me/join/abcdefghijklmnOPQr=="
    second="https://max.ru/join/ZyxWVutsrQ987654321"
    msg="По математике рекомендую чат "+first
    with db:
        tracker.observe(A,[msg, "Вот группа с репетиторами "+second+".",
                           "Репетиторы https://vk.me.bad/join/123456789012345",
                           AD+" https://vk.me/join/adabcdefghijklmnop",
                           "Игры https://max.ru/join/zzzabcdefghijklmnop"],MATH,now=3)
        tracker.observe(B,[msg,"Чат про ЕГЭ "+first],MATH,now=5)
        tracker.observe(B,[msg,"Чат про ЕГЭ "+first],MATH,now=7)
    result=tracker.discover([],now=9)
    assert [r["url"] for r in result]==[first,second]
    assert result[0]["groups"]==2 and result[0]["mentions"]==2
    assert tracker.discover([{"url":first}],now=9)==result[1:]
    assert msg not in "\n".join(db.iterdump())
    assert tracker.discover([],now=8*DAY)==[]


@pytest.mark.parametrize("message, topic", [
    ("Вот чат для обмена учениками между репетиторами", "exchange"),
    ("Ищем репетитора по физике", "tutoring"),
    ("Бесплатная группа по поиску репетиторов", "tutoring"),
    ("Вот беседа о подготовке к ЕГЭ и ОГЭ", "exam"),
])
def test_auto_candidates_infer_topic_without_saved_text(db, message, topic):
    tracker=Activity(db)
    url="https://max.ru/join/ZyxWVutsrQ987654321"
    with db:
        tracker.observe(A,[message+" "+url],MATH,now=3)
    assert tracker.auto_candidates([],now=4)==[dict(url=url,groups=1,mentions=1,topic=topic)]
    assert tracker.auto_candidates([{"url":url}],now=4)==[]
    assert tracker.auto_candidates([],now=3+7*DAY)==[]
    assert message not in "\n".join(db.iterdump())


def test_auto_candidates_no_suspicious_or_ambiguous_context(db):
    tracker=Activity(db)
    url="https://vk.me/join/abcdefghijklmnOPQr=="
    with db:
        tracker.observe(A,[msg+" "+url for msg in (
            "Вступить в платную группу для родителей",
            "Доступ в беседу по подготовке к ЕГЭ за 300 р.",
            "Скидка для школьников",
            "Школа инвестиций, чат по крипте",
            "Не вступайте в чат родителей, там мошенники!",
            "Не рекомендую этот чат по поиску репетиторов",
            "Покупка и продажа заявок репетиторам",
            "Чат родителей https://example.com/promo",
            "А ещё игры для телефона",
        )]+["Чат родителей "+url+"?ref=ad", "Чат родителей "+url+".example.com"],MATH,now=3)
    assert tracker.auto_candidates([],now=4)==[]


def test_auto_candidates_rank_by_groups_and_separate_each_link(db):
    tracker=Activity(db)
    first="https://vk.me/join/abcdefghijklmnOPQr=="
    second="https://max.ru/join/ZyxWVutsrQ987654321"
    unknown="https://max.ru/join/unk0123456789012345"
    list_text=f"Чат репетиторов {first}\nЧат для подготовки к ОГЭ {second}\nПрочее {unknown}"
    with db:
        tracker.observe(A,[list_text],MATH,now=3)
        tracker.observe(B,["Тут есть репетиторы "+first, "Чат родителей "+first],MATH,now=4)
        tracker.observe(B,["Чат родителей "+first],MATH,now=5)
    assert tracker.auto_candidates([],now=6)==[
        dict(url=first,groups=2,mentions=2,topic="tutoring"),
        dict(url=second,groups=1,mentions=1,topic="exam"),
    ]


def test_legacy_recommendation_needs_fresh_context(db):
    url="https://max.ru/join/ZyxWVutsrQ987654321"
    message="Группа для подготовки к ЕГЭ "+url
    with db:
        db.execute("""CREATE TABLE suggestions (
                       url TEXT,chat TEXT,fingerprint BLOB,stamp INTEGER,
                       PRIMARY KEY (url,chat,fingerprint)) WITHOUT ROWID""")
        db.execute("INSERT INTO suggestions VALUES (?,?,?,?)",
                   (url,A.catalog_id,bytes.fromhex(отпечаток(message)),4))
    tracker=Activity(db)
    discover=[dict(url=url,groups=1,mentions=1)]
    assert tracker.discover([],now=5)==discover
    assert tracker.auto_candidates([],now=5)==[]
    with db:
        tracker.observe(A,[],MATH,now=6)
        db.execute("INSERT INTO activity_seen VALUES (?,?,?,?)",
                   (A.catalog_id,bytes.fromhex(отпечаток(message)),6,0))
        tracker.observe(A,[message],MATH,now=7)
    assert tracker.auto_candidates([],now=8)==[dict(**discover[0],topic="exam")]
    assert tracker.discover([],now=8)==discover
    assert tracker.rows([A],MATH,now=8)[0]["new"]==0
    assert tracker.auto_candidates([],now=4+7*DAY)==[]


def test_no_credit_for_initial_crosspost_or_new_filter(db):
    tracker = Activity(db)
    with db:
        tracker.observe(B, [REQUEST], MATH, now=0)
        tracker.observe(A, [], MATH, now=0)
        tracker.observe(A, [REQUEST, OTHER], MATH, now=1)
        assert tracker.rows([A], MATH, now=2)[0]["leads"] == 0
        assert tracker.rows([A], ENGLISH, now=2)[0]["samples"] == 0
        tracker.observe(A, [REQUEST, OTHER], ENGLISH, now=2)
        tracker.observe(A, [OTHER], ENGLISH, now=3)
    row = tracker.rows([A], ENGLISH, now=3)[0]
    assert (row["initial"], row["initial_leads"], row["new"], row["leads"]) == (2, 1, 0, 0)


def test_rolling_seven_days_and_gaps(db):
    tracker = Activity(db)
    with db:
        tracker.observe(A, [], MATH, now=0)
        tracker.observe(A, [REQUEST], MATH, now=4)
        tracker.observe(A, [REQUEST, AD], MATH, now=6 * DAY)
        tracker.observe(A, [REQUEST, AD, OTHER], MATH, now=7 * DAY + 5)
    row = tracker.rows([A], MATH, now=7 * DAY + 5)[0]
    assert (row["leads"], row["new"], row["ads"], row["samples"], row["hours"]) == (0, 2, 1, 2, 2)
    assert tracker.rows([A], MATH, now=15 * DAY)[0]["samples"] == 0
    with db:
        tracker.observe(A, [REQUEST], MATH, now=15 * DAY)
    row = tracker.rows([A], MATH, now=15 * DAY)[0]
    assert (row["initial"], row["initial_leads"], row["new"], row["leads"]) == (1, 1, 0, 0)


def test_does_not_commit_caller_transaction(db):
    with pytest.raises(RuntimeError), db:
        db.execute("INSERT INTO seen VALUES (1,2,'test')")
        Activity(db).observe(A, [REQUEST], MATH, now=9)
        raise RuntimeError
    assert not db.execute("SELECT * FROM seen").fetchall()
    assert Activity(db).rows([A], MATH, now=9)[0]["samples"] == 0


def test_ranking_discounts_ads_and_prioritizes_requests():
    from activity import scan_priority
    quiet=dict(leads=0,initial_leads=0,new=2,ads=0)
    ads=dict(quiet,new=100,ads=99)
    snapshot=dict(quiet,initial_leads=1)
    live=dict(quiet,leads=1)
    assert sorted([ads,quiet,snapshot,live],key=scan_priority)==[live,snapshot,quiet,ads]

def test_rank_by_new_then_stable_order(db):
    tracker = Activity(db)
    with db:
        for chat in (A, B):
            tracker.observe(chat, [], MATH, now=1)
        tracker.observe(B, [AD], MATH, now=1)
        tracker.observe(A, [REQUEST], MATH, now=0)  # Часы сдвинулись назад.
    b, a = tracker.rows([A, B], MATH, now=1)
    assert b["key"] == B.catalog_id and b["samples"] == 2 and a["samples"] == 1
    assert a["leads"] == b["leads"] == 0
