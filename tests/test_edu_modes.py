import asyncio
from unittest.mock import patch, AsyncMock
from pathlib import Path
import json
from member_radar import run
from test_edu_telegram import setup_catalog
from store import load_preferences
from setup_menu import info_panel
from social import Source, SocialMessage

def test_vps_login_enables_first_headless_join_only_after_both_accounts(tmp_path):
    from contextlib import asynccontextmanager
    from member_radar import validate_directory
    folder=tmp_path/"member-data"
    validate_directory(folder)
    journal=folder/"invites.json"
    @asynccontextmanager
    async def browser(directory,*,background):
        assert not background and directory==folder
        yield object()
    with patch("member_radar.browser_session",browser),patch("member_radar.single_tab",new_callable=AsyncMock),\
         patch("member_radar.login",side_effect=[True,False,True,True,True,True]):
        assert asyncio.run(run(tmp_path,{},"--vps-login"))==2
        assert not journal.exists()
        assert asyncio.run(run(tmp_path,{},"--vps-login"))==0
        assert json.loads(journal.read_text())=={}
        journal.write_text('{"one":{"status":"pending"}}')
        assert asyncio.run(run(tmp_path,{},"--vps-login"))==0
        assert json.loads(journal.read_text())["one"]["status"]=="pending"

def test_tg_only_uses_saved_filters_and_no_browser(tmp_path):
    setup_catalog(tmp_path)
    async def telegram(root,folder,settings,radar):
        assert load_preferences(radar.db,0).subjects=={"math"}
        assert radar.counts["telegram"]==1
        assert radar.metadata["telegram:math_help"]["topic"]=="tutoring"
        text=info_panel("sources",None,radar.counts,{"telegram:math_help":"доступен"})[0]
        assert "Telegram" in text and "читается 1" in text
        return 0
    with patch("member_radar.catalog_rows",return_value=[]),patch("member_radar.browser_session",side_effect=AssertionError("browser opened")),patch("edu_telegram.monitor",side_effect=telegram) as m:
        assert asyncio.run(run(tmp_path,{"SUBJECTS":"math"},"--tg"))==0
        assert m.await_count==1

def test_tg_only_status_and_top(tmp_path,capsys):
    from member_radar import validate_directory
    folder=tmp_path/"member-data"
    validate_directory(folder)
    data=dict(bound=1,read=1,empty=0,error=0,texts=1,updated=1000,seconds=4,
              activity=[dict(key="telegram:math_help",name="ЕГЭ математика",platform="telegram",leads=1,new=2,ads=0,samples=2,initial_leads=0,initial=20)])
    (folder/"tg-status.json").write_text(json.dumps(data))
    with patch("member_radar.catalog_rows",return_value=[]):
        for command in ("--status","--top"):
            assert asyncio.run(run(tmp_path,{},command))==0
    report=capsys.readouterr().out
    assert "Telegram" in report and "ЕГЭ математика" in report

def test_three_networks_run_and_single_queue(tmp_path):
    setup_catalog(tmp_path)
    from member_radar import validate_directory
    folder=tmp_path/"member-data"
    validate_directory(folder)
    (folder/"invites.json").write_text("{}")
    refs=[]
    async def web(folder,scan,*args,**kwargs):
        refs.append(scan.radar)
        return 0
    async def telegram(root,folder,settings,radar):
        refs.append(radar)
        return 0
    with patch("member_radar.catalog_rows",return_value=[]),patch("member_radar.approved_rows",return_value=[]),patch("member_radar.rounds",side_effect=web),patch("edu_telegram.monitor",side_effect=telegram):
        assert asyncio.run(run(tmp_path,{"TELEGRAM_ENABLED":"yes"},"--run"))==0
    assert len(refs)==2 and refs[0] is refs[1]

def test_sites_without_social_accounts_and_daily(tmp_path,capsys):
    async def reader(folder,radar):
        assert radar.counts["sites"]>40
        with radar.db:
            assert radar.put(Source("max","test","Физика"),
                SocialMessage("1","Ищу репетитора по физике онлайн.",None),initial=True)
            assert radar.put(Source("vk","trial","Физика"),
                SocialMessage("2","Нужен репетитор по физике онлайн в 9 классе.",None))
        text=info_panel("sources",None,radar.counts,radar.status)[0]
        assert "Страницы заказов" in text and "Новых за 24 ч · 1" in text
        send=AsyncMock()
        await radar.send_one(send)
        assert "первого обхода" in send.await_args.args[1]
        await radar.send_one(send)
        assert "Новая заявка" in send.await_args.args[1]
        return 0
    with patch("member_radar.browser_session",side_effect=AssertionError("browser opened")),patch("job_boards.monitor",side_effect=reader) as m:
        assert asyncio.run(run(tmp_path,{"SUBJECTS":"physics"},"--sites"))==0
        assert m.await_count==1
        assert asyncio.run(run(tmp_path,{},"--daily"))==0
    out=capsys.readouterr().out
    assert "ВК · 1 / 0 / 1" in out and "MAX · 0 / 1 / 0" in out and "Всего новых · 1" in out

def test_enabled_boards_use_same_storage_without_opening_browser(tmp_path):
    setup_catalog(tmp_path)
    stores=[]
    async def boards(folder,radar):
        stores.append(radar)
    async def telegram(root,folder,settings,radar):
        stores.append(radar)
    with patch("member_radar.browser_session",side_effect=AssertionError("browser")),patch("member_radar.catalog_rows",return_value=[]),patch("edu_telegram.monitor",side_effect=telegram),patch("job_boards.monitor",side_effect=boards):
        assert asyncio.run(run(tmp_path,{"SITES_ENABLED":"yes","TELEGRAM_ENABLED":"yes"},"--run"))==0
    assert len(stores)==2 and stores[0] is stores[1]


def test_empty_but_accessible_sources_and_daily_breakdown():
    counts=dict(member=True,telegram=4,vk=1,max=1,sites=1,
                daily=lambda:{"telegram":dict(new=2,history=50,delivered=2),
                              "sites":dict(new=1,history=10,delivered=0)})
    states={"telegram:a":"доступен","telegram:b":"пусто","telegram:c":"ошибка",
            "max:foo":"пусто","vk:bar":"доступен","sites:math":"доступен"}
    text=info_panel("sources",None,counts,states)[0]
    assert "читается 2" in text and "без проверки 1" in text and "ошибок 1" in text
    assert "Новых за 24 ч · 3" in text and "отправлено 2" in text
    assert "Telegram 2" in text and "Сайты 1" in text
    assert "50" not in text and "60" not in text
