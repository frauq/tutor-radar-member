import asyncio
from contextlib import closing
from datetime import date,datetime,timedelta

import pytest
from bot_api import Radar
import job_boards as boards
from niches import Preferences,SUBJECTS
from social import Source,SocialMessage
from store import открыть,save_preferences


def test_site_catalog_has_all_specialties_and_distinct_pages():
    assert set(boards.SPECIALTY.values())==set(SUBJECTS)
    assert len(boards.PAGES)==len({url for _,url in boards.PAGES.values()})
    assert all(url.startswith("https://") for _,url in boards.PAGES.values())
    assert boards.SPECIALTY["sat"]=="sat"
    assert boards.SPECIALTY["piano"]=="music"
    assert boards.SPECIALTY["history_spb"]=="history"
    assert boards.SPECIALTY["social_ege"]=="social"
    assert boards.COUNTRY["social_oge"]=="ru"
    assert boards.COUNTRY["music_spb"]=="ru"

def order(stamp="Вчера",subject="Математика",body="Готовлюсь к ОГЭ. Уроки дважды в неделю.",mode="Онлайн"):
    return f'''<article class="rep-order-card" style="color:red">
    <a class="rep-subject-tag">{subject}</a>
    <span class="rep-order-card__date-label">{stamp}</span>
    <h3 class="rep-order-card__title"><a href="https://repetitorov.net/ucheniki/oge-online/">Репетитор ОГЭ</a></h3>
    <div class="rep-order-card__excerpt">{body}</div>
    <span class="rep-order-card__meta-item rep-order-card__format"><i></i>{mode}</span>
    <div class="rep-order-card__contacts">Закрытый раздел</div></article>'''

def tutor(stamp="Сегодня"):
    return f'''<a href="/order/podgotovka-k-oge-1234"><span class="publicOrders_oSubject_a">Алгебра</span>
        <p>Дистанционно. Занятия по 60 минут</p><span class="publicOrders_oTime_x">{stamp}</span>
        Откликнуться</a>'''

def profi(stamp="Сегодня",body="Помощь ребёнку с теорией.",extra=""):
    return f'''<div class="desktop_orderCard__12"><h3>Физика</h3>
     <div>{body}</div><div class="desktop_orderRow__q">{stamp}</div>{extra}
     <a class="link" href="/backoffice/n.php?o=234">Откликнуться</a></div>'''

def test_repetitorov_explicit_online_and_contact_removal():
    src=Source("sites","repetitorov","Репетиторов.Нет","ru")
    cards=list(boards.orders("repetitorov",order(body="Хочу сдать экзамен. +7(900)555-55-55 @user99 tutor@example.org")))
    assert len(cards)==1
    msg=cards[0]
    assert msg.url=="https://repetitorov.net/ucheniki/oge-online/"
    assert not any(s in msg.text for s in ("555","@user99","example.org","Закрытый раздел"))
    assert boards.matches_order(src,msg,Preferences({"math"},{"ru"}))
    assert not boards.matches_order(src,msg,Preferences({"physics"}))
    assert not boards.matches_order(src,msg,Preferences({"math"},{"by"}))
    assert not boards.matches_order(src,SocialMessage("1",msg.text,"https://other.invalid"),Preferences())
    assert not list(boards.orders("repetitorov",order().replace("repetitorov.net","other.invalid")))

@pytest.mark.parametrize("kwargs",[{"mode":"У ученика"},{"body":"Ищу учеников на онлайн занятия"},
    {"body":"Не актуально, нашли преподавателя"},{"stamp":"19.11.2018"},
    {"body":"Решить за меня контрольную работу"},{"body":"Без репетитора"},{"body":"Заказ закрыт"},
    {"body":"Покупка контакта за деньги"},{"body":"Ищу учеников"},{"body":"Набираю учеников"},
    {"body":"Нужна помощь на самом экзамене"},{"body":"Решите мне тест"},{"body":"Хочу найти репетитора, только очно"}])
def test_reject_irrelevant_orders(kwargs):
    src=Source("sites","repetitorov","Репетиторов.Нет","ru")
    assert not any(boards.matches_order(src,m,Preferences({"math"},allow_unknown_format=True))
                   for m in boards.orders("repetitorov",order(**kwargs)))

def test_dates_across_years_and_duplicates():
    t=date(2027,1,1)
    assert boards.published("31 декабря",t)==date(2026,12,31)
    assert boards.published("31.12.2026",t)==date(2026,12,31)
    assert boards.published("31 ноября",t) is None
    assert boards.published("10 минут назад",t)==t
    assert boards.published("3 дня назад",t)==date(2026,12,29)
    assert not list(boards.orders("tutorio",tutor("неизвестно"),today=t))
    assert len(list(boards.orders("tutorio",tutor()+tutor(),today=t)))==1
    assert not list(boards.orders("tutorio","<script>"+tutor()+"</script>"))
    assert not list(boards.orders("tutorio",tutor("31 декабря 2021"),today=t))

def test_do_not_count_lesson_date_or_round_relative_dates_to_today():
    now=datetime(2026,12,23,10,30,tzinfo=boards.MSK)
    assert boards.published("18 часов назад",now.date(),now=now)==date(2026,12,22)
    assert boards.published("35 часов назад",now.date(),now=now)==date(2026,12,21)
    assert not list(boards.orders("physics",profi("","Начинаем сегодня")))

def test_rulesay():
    html='''<div class="break-inside-avoid"><h3>Химия</h3>
    <p class="font-semibold">Цель занятий</p><p>Готовимся к ОГЭ</p>
    <p class="text-neutral-dark">Имя, сегодня</p>чтобы выполнить этот заказ</div>'''
    msg,=boards.orders("rulesay",html)
    assert "Имя" not in msg.text and msg.url==boards.PAGES["rulesay"][1]
    assert boards.matches_order(Source("sites","rulesay","Rulesay","ru"),msg,Preferences({"chem"}))

def test_unknown_format_and_onsite_geo():
    src=Source("sites","physics","Профи.ру","ru")
    msg,=boards.orders("physics",profi())
    assert not boards.matches_order(src,msg,Preferences())
    assert boards.matches_order(src,msg,Preferences({"physics"},allow_unknown_format=True))
    assert not list(boards.orders("physics",profi(extra='<div class="desktop_orderGeo__x">Район</div>')))
    stale=(datetime.now(boards.MSK).date()-timedelta(days=2)).isoformat()
    assert not boards.matches_order(src,SocialMessage("1",f"Физика\nОнлайн\n{stale}",msg.url),Preferences())

def test_reports_first_snapshot_duplicates_and_refresh():
    with closing(открыть(":memory:")) as db:
        save_preferences(db,0,Preferences({"math","physics"},allow_unknown_format=True))
        r=Radar(db,0,{})
        boards.configure(r)
        assert boards.observe(r,"repetitorov",order())==(1,1)
        assert boards.observe(r,"repetitorov",order())==(1,0)
        assert boards.observe(r,"physics","<div>Актуальные заказы <span>от клиентов</span></div><p>Заказов не найдено</p>")==(0,0)
        assert boards.observe(r,"physics",profi())==(1,1)
        assert boards.observe(r,"physics_spb",profi())==(1,0)
        assert r.daily()["sites"]=={"history":1,"new":1,"delivered":0}
        assert db.execute("SELECT COUNT(*) FROM reading_hours WHERE platform='sites'").fetchone()[0]>=1
        with pytest.raises(ValueError):
            boards.observe(r,"physics","<html>Страница временно недоступна</html>")

def test_relisted_text_across_two_days_and_cities_counts_once():
    with closing(открыть(":memory:")) as db:
        save_preferences(db,0,Preferences({"physics"},allow_unknown_format=True))
        r=Radar(db,0,{})
        boards.configure(r)
        assert boards.observe(r,"physics",profi("Вчера"))==(1,1)
        assert boards.observe(r,"physics_spb",profi().replace("?o=234","?o=235"))==(1,0)
        assert boards.breakdown(r)=={"yesterday":1,"today":0,"online":0,"unspecified":1}

def test_hub_filters_by_order_title_and_verified_location():
    assert boards.COUNTRY["regional_irkutsk"]=="ru"
    assert boards.SPECIALTY["math_tomsk"]=="math"
    assert boards.SPECIALTY["web_programming"]=="cs"
    assert boards.SPECIALTY["english_school_spb"]=="english"
    assert boards.SPECIALTY["greek_moscow"]=="languages"
    assert boards.SPECIALTY["french_rnd"]=="languages"
    assert boards.COUNTRY["chem_minsk_orders_by"]=="by"
    with closing(открыть(":memory:")) as db:
        save_preferences(db,0,Preferences({"math"},allow_unknown_format=True))
        r=Radar(db,0,{})
        boards.configure(r)
        assert boards.observe(r,"regional_irkutsk",profi())==(1,0)
        assert boards.observe(r,"regional_irkutsk",profi(body="Онлайн, подготовка к ОГЭ").replace("Физика","Математика").replace("?o=234","?o=238"))==(1,1)
        assert boards.breakdown(r)["online"]==1

@pytest.mark.parametrize("heading,body,topic",[
    ("Репетитор (подготовка к экзаменам)","10 класс. ЕГЭ по математике (профильный уровень)","math"),
    ("Репетитор (госэкзамены)","Скоро сессия по англ языку, нужно подготовиться.","english"),
    ("Репетитор по РКИ (РКИ)","Русский язык как иностранный","russian"),
])
def test_generic_board_heading_requires_explicit_subject(heading,body,topic):
    src=Source("sites","regional_dagestan","Профи.ру","ru")
    page=profi(body=body).replace("Физика",heading)
    msg,=boards.orders(src.identifier,page)
    assert boards.matches_order(src,msg,Preferences({topic},allow_unknown_format=True))
    assert not boards.matches_order(src,msg,Preferences({"history"},allow_unknown_format=True))
    assert not boards.matches_order(src,msg,Preferences({topic}))

@pytest.mark.parametrize("body",["Хочу заниматься на английском языке","Экзамен по вождению. В школе изучал математику.",
                                "Не нужна подготовка к ЕГЭ по математике","Сессия по экономике, на английском языке.",
                                "Решить за меня контрольную, ЕГЭ по математике", "Экзамен по математике уже сдал"])
def test_generic_exam_does_not_infer_incidental_subject(body):
    src=Source("sites","regional_dagestan","Профи.ру","ru")
    page=profi(body=body).replace("Физика","Репетитор (госэкзамены)")
    assert not any(boards.matches_order(src,msg,Preferences(allow_unknown_format=True))
                   for msg in boards.orders(src.identifier,page))

def test_no_requests_when_outside_allowlist():
    with pytest.raises(ValueError):
        asyncio.run(boards.fetch(None,"https://example.com/"))


def test_order_identifier_survives_edits_other_pages_and_restart():
    with closing(открыть(":memory:")) as db:
        save_preferences(db,0,Preferences({"physics"},allow_unknown_format=True))
        r=Radar(db,0,{})
        boards.configure(r)
        assert boards.observe(r,"physics",profi())==(1,1)
        again=Radar(db,0,{})
        boards.configure(again)
        # Изменился текст, дата и раздел, но это всё тот же заказ.
        edited=profi("Вчера","Готовлюсь к ЕГЭ, нужен второй урок в неделю.")
        assert boards.observe(again,"physics_spb",edited)==(1,0)
        assert boards.observe(again,"physics",edited)==(1,0)
        assert again.daily()["sites"]=={"new":0,"history":1,"delivered":0}
        assert boards.observe(again,"physics",edited.replace("?o=234","?o=875"))==(1,1)
        assert again.daily()["sites"]["new"]==1


def test_previously_visible_ad_cannot_become_new_when_filter_changes():
    with closing(открыть(":memory:")) as db:
        save_preferences(db,0,Preferences({"english"}))
        r=Radar(db,0,{})
        boards.configure(r)
        assert boards.observe(r,"repetitorov",order())==(1,0)
        save_preferences(db,0,Preferences({"math"}))
        assert boards.observe(r,"repetitorov",order())==(1,1)
        assert r.daily()["sites"]["new"]==0

def test_regional_links_respect_country_and_city():
    for key,host,code in (("math_almaty","profi.kz","kz"),("math_minsk","profi-bel.by","by"),
                          ("math_spb","profi.ru","ru")):
        msg,=boards.orders(key,profi(body="Подготовка онлайн."))
        assert msg.url=="https://"+host+"/backoffice/n.php?o=234"
        src=Source("sites",key,boards.PAGES[key][0],boards.COUNTRY[key])
        assert src.country==code
        assert boards.matches_order(src,msg,Preferences({"physics"},{code}))
        assert not boards.matches_order(src,msg,Preferences({"physics"},{"ge"}))

def test_miscategorized_order_still_needs_the_requested_subject():
    src=Source("sites","math","Профи.ру","ru")
    msg,=boards.orders("math",profi(body="Онлайн для школьника."))
    assert not boards.matches_order(src,msg,Preferences({"math"}))

def test_selected_subjects_and_backoff(monkeypatch):
    calls=[]
    async def fetch(session,url):
        calls.append(url)
        if "profi.ru/" in url:
            raise PermissionError("429")
        if "repetitorov" in url:
            return order()
        if "tutorio" in url:
            return tutor()
        return "чтобы выполнить этот заказ"
    async def skip(*args):
        pass
    monkeypatch.setattr(boards,"fetch",fetch)
    monkeypatch.setattr(boards.asyncio,"sleep",skip)
    with closing(открыть(":memory:")) as db:
        save_preferences(db,0,Preferences({"math"}))
        r=Radar(db,0,{})
        boards.configure(r)
        result=asyncio.run(boards.cycle(None,r))
        assert sum("profi.ru/" in u for u in calls)==1
        assert not any("fizika" in u for u in calls)
        assert result["checked"]>=3 and result["failed"] and result["matched"]==2
