import asyncio
from unittest.mock import patch, AsyncMock
from pathlib import Path
import json
from member_radar import run
from test_edu_telegram import setup_catalog
from store import load_preferences
from setup_menu import info_panel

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
