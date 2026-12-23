from contextlib import closing
from dataclasses import replace
import asyncio
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import async_playwright

from member_radar import MemberScan, bindings, run, ConfigError, validate_directory
from bot_api import Radar
from niches import Preferences
from store import открыть, save_preferences
from web_chats import WebChat,save_web_chats


def group(n, network="vk"):
    url=f"https://vk.ru/im/convo/{2000000000+n}" if network=="vk" else f"https://web.max.ru/-{n}"
    return WebChat(network,url,f"Класс {n}","h2","main","p","ru",f"{n:016x}")


def test_dates_only_count_labeled_requests_and_deduplicate_between_platforms():
    from member_radar import VisibleTexts
    from types import SimpleNamespace
    with closing(открыть(":memory:")) as db:
        save_preferences(db,0,Preferences({"math"},{"ru"}))
        radar=Radar(db,0,{})
        scan=MemberScan([group(1),group(2,"max")],radar,pause=0)
        page=SimpleNamespace(context=SimpleNamespace(pages=[None]))
        msg="Ищу репетитора по математике онлайн для дочки."
        first=VisibleTexts(dict(texts=[msg]*3,dates=["01.01.2019","","Вчера"]))
        second=VisibleTexts(dict(texts=[msg],dates=["Сегодня"]))
        scan.visit=AsyncMock(side_effect=[("read",first),("read",second)])
        result=asyncio.run(scan.cycle(page,diagnostic=True))["window"]
        assert result["vk"]==dict(yesterday=1,today=0,undated=1,active=1,productive=1)
        assert result["max"]==dict(yesterday=0,today=0,undated=0,active=1,productive=0)


def test_old_visible_leads_not_delivered_or_ranked_as_new():
    from member_radar import VisibleTexts
    from types import SimpleNamespace
    with closing(открыть(":memory:")) as db:
        save_preferences(db,0,Preferences({"math"},{"ru"}))
        radar=Radar(db,0,{})
        scan=MemberScan([group(1)],radar,pause=0)
        page=SimpleNamespace(context=SimpleNamespace(pages=[None]))
        batch=VisibleTexts(dict(texts=["Ищу репетитора по математике онлайн для дочки.",
                                      "Нужен репетитор по математике онлайн для 6 класса."],
                                dates=["31.12.2020","Сегодня"]))
        scan.visit=AsyncMock(return_value=("read",batch))
        report=asyncio.run(scan.cycle(page))
        assert radar.pending()==1 and report["activity"][0]["initial_leads"]==1


def test_diagnostic_counts_visible_requests_without_delivery_or_recording(capsys):
    import json
    from types import SimpleNamespace
    from member_radar import print_report
    with closing(открыть(":memory:")) as db:
        save_preferences(db,0,Preferences({"math"},{"ru"}))
        radar=Radar(db,0,{})
        scan=MemberScan([group(1),group(2,"max")],radar,pause=0)
        page=SimpleNamespace(context=SimpleNamespace(pages=[None]))
        relevant="Ищу репетитора по математике онлайн для дочки."
        other="Нужен преподаватель английского языка онлайн."
        advert="Я репетитор по математике, набираю учеников."
        second="Подскажите хорошего репетитора по математике для занятий онлайн."
        scan.visit=AsyncMock(side_effect=[("read",[relevant,other,advert]),("read",[relevant,second])])
        report=asyncio.run(scan.cycle(page,diagnostic=True))
        assert report["preview"]=={"vk":{"matches":1,"unique":1},"max":{"matches":2,"unique":1}}
        print_report(report)
        output=capsys.readouterr().out
        assert "после удаления повторов 2" in output
        for text in (relevant,other,advert,second):
            assert text not in json.dumps(report,ensure_ascii=False)+output
        for table in ("outbox","seen","lead_events","reading_hours","activity_samples","suggestions"):
            assert not db.execute("SELECT * FROM "+table).fetchall()


def test_diagnostic_uses_saved_recipient_preferences_in_read_only_mode(tmp_path):
    from member_radar import preview_profile
    path=tmp_path/"leads.sqlite3"
    settings={"BOT_TOKEN":"demo","SUBJECTS":"physics","LEAD_RECIPIENT_ID":"123"}
    assert preview_profile(tmp_path,settings).subjects=={"physics"}
    assert not path.exists()
    saved=Preferences({"math"},{"ru"})
    with closing(открыть(path)) as db:
        save_preferences(db,123,saved)
    before=path.read_bytes()
    assert preview_profile(tmp_path,settings)==saved
    assert preview_profile(tmp_path,{**settings,"LEAD_RECIPIENT_ID":"456"}).subjects=={"physics"}
    assert preview_profile(tmp_path,{}).subjects==frozenset()
    assert path.read_bytes()==before


def test_same_tab_42_groups_and_cross_platform_dedup(tmp_path):
    async def scenario():
        groups = [group(i,"vk" if i<=19 else "max") for i in range(1,43)]
        with closing(открыть(tmp_path/"data.db")) as db:
            save_preferences(db,1,Preferences({"math"},{"ru"}))
            radar = Radar(db,1,{})
            async with async_playwright() as pw:
                browser=await pw.chromium.launch()
                try:
                    page=await browser.new_page()
                    peak = []
                    async def reply(route):
                        peak.append(len(page.context.pages))
                        c=next(g for g in groups if g.url==route.request.url)
                        content=f"<h2>{c.name}</h2><main><p>Ищу репетитора по математике онлайн для 7 класса.</p><p>Ищу репетитора по физике онлайн.</p></main>"
                        await route.fulfill(body=content,content_type='text/html;charset=utf-8')
                    await page.route("**/*",reply)
                    scan=MemberScan(groups,radar,pause=0,settle=0,timeout=1)
                    data=await scan.cycle(page)
                    assert data['vk']['read']==19 and data['max']['read']==23
                    assert data['vk']['texts']==38 and data['max']['texts']==46
                    assert radar.pending()==1 and max(peak)==1 and len(peak)==42
                    assert len(page.context.pages)==1
                finally:
                    await browser.close()
    asyncio.run(scenario())


def test_auth_limit_and_empty_do_not_leak_between_chats(tmp_path):
    async def scenario():
        groups=[group(1),group(2),group(3,"max"),group(4,"max")]
        with closing(открыть(tmp_path/'data.db')) as db:
            async with async_playwright() as pw:
                browser=await pw.chromium.launch()
                try:
                    page=await browser.new_page()
                    touched=[]
                    async def reply(route):
                        url=route.request.url
                        touched.append(url)
                        status=429 if url==groups[0].url else 200
                        name="Класс 3"
                        await route.fulfill(body=f"<h2>{name}</h2><main>Загружается</main>",status=status,
                                            content_type='text/html;charset=utf-8')
                    await page.route("**/*",reply)
                    scan=MemberScan(groups,Radar(db,1,{}),pause=0,settle=0,timeout=.25)
                    report=await scan.cycle(page)
                    assert report["vk"]["stop"]=="limited" and groups[1].url not in touched
                    assert report["max"]["empty"]==1 and report["max"]["error"]==1
                    assert report["max"]["read"]==0 and len(touched)==3
                finally:
                    await browser.close()
    asyncio.run(scenario())


def test_bind_only_chosen_catalog_entries(tmp_path):
    f=tmp_path/"bindings.json"
    c=group(1)
    row={"platform":"vk","name":c.name,"key":c.catalog_id,"country":"ru"}
    save_web_chats(f,[c])
    assert bindings([row],f)==[c]
    for wrong in (replace(c,name="Другие"),replace(c,catalog_id="b"*16),replace(c,url="https://vk.ru/im")):
        save_web_chats(f,[wrong])
        with pytest.raises(ConfigError):
            bindings([row],f)


def test_refuse_personal_profile_and_unknown_directory(tmp_path):
    (tmp_path/'.radar-browser').mkdir()
    with pytest.raises(ConfigError):
        validate_directory(tmp_path)
    assert not (tmp_path/'bindings.json').exists()
    root=tmp_path/'work-only'
    validate_directory(root)
    validate_directory(root)
    assert root.is_dir()


def test_no_binding_does_not_open_browser_or_take_old_chats(tmp_path,monkeypatch):
    save_web_chats(tmp_path/'web_chats.json',[group(1)])
    monkeypatch.setattr("member_radar.catalog_rows", lambda root:[{"platform":"vk","name":"Класс 1","key":"1"*16}])
    monkeypatch.setattr("member_radar.browser_session",lambda *a,**kw:pytest.fail("browser opened"))
    assert asyncio.run(run(tmp_path,{},'--check'))==2


def test_local_expired_lead_does_not_reappear(tmp_path):
    from social import SocialMessage
    chat=group(1)
    with closing(открыть(tmp_path/"local-leads.sqlite3")) as db:
        save_preferences(db,0,Preferences({"math"}))
        radar=Radar(db,0,{})
        scan=MemberScan([chat],radar)
        with db:
            msg=SocialMessage("web-001","Ищу репетитора по математике онлайн для 7 класса.",chat.url)
            radar.put(chat.source,msg)
            assert radar.pending()==1
            db.execute("UPDATE outbox SET created=1")
            scan.clean_local()
            radar.put(chat.source,msg)
            assert radar.pending()==0


def test_discovery_only_opens_explicit_choice(tmp_path):
    from member_radar import recommendations, add_recommendation
    from catalog import catalog_rows
    from activity import Activity
    url="https://max.ru/join/zRC123456789987654321"
    validate_directory(tmp_path)
    with closing(открыть(tmp_path/"local-leads.sqlite3")) as db, db:
        Activity(db).observe(group(1),["Для поиска репетитора есть чат "+url],Preferences({"math"}))
    choices=recommendations(tmp_path,{},[])
    assert choices==[{"url":url,"groups":1,"mentions":1}]
    assert not (tmp_path/"selected").exists()
    entry=add_recommendation(tmp_path,choices,1,"tutoring","ru")
    assert entry["country"]=="ru" and entry["topic"]=="tutoring"
    assert entry["url"]==url and entry["candidate"] and entry["platform"]=="max"
    assert recommendations(tmp_path,{},catalog_rows(tmp_path/"selected"))==[]
    assert len(catalog_rows(tmp_path/"selected"))==1
    with pytest.raises(ConfigError):
        add_recommendation(tmp_path,choices,0)
    with pytest.raises(ConfigError):
        add_recommendation(tmp_path,[{"url":"https://example.com/join/zRC123456789987654321"}],1)
    assert len(catalog_rows(tmp_path/"selected"))==1


def test_one_tab_scope_and_delivery_link(tmp_path):
    from setup_menu import info_panel
    from social import SocialMessage
    async def scenario():
        group1=group(1)
        with closing(открыть(tmp_path/"data.db")) as db:
            save_preferences(db,1,Preferences({"math"}))
            radar=Radar(db,1,{})
            MemberScan([group1],radar)
            radar.status["vk:x"]="пусто"
            text=info_panel("sources",None,radar.counts,radar.status)[0]
            assert "radar.bat" not in text and "пуст" in text
            with db:
                radar.put(group1.source,SocialMessage("web-001","Ищу репетитора по математике онлайн для 7 класса.",group1.url))
            deliver=AsyncMock()
            await radar.send_one(deliver)
            button=deliver.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
            assert button.text=="Открыть чат" and button.url==group1.url
    asyncio.run(scenario())
