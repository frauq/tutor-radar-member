"""Локальные ответы клиента. Реальных сессий и обращений к Telegram нет."""
import asyncio
from contextlib import closing
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from telethon import errors, types

import edu_telegram as tg
from bot_api import Radar, ConfigError
from niches import Preferences
from store import открыть, save_preferences

SETTINGS={"API_ID":"12345","API_HASH":"a"*32}
ROW={"username":"math_help","name":"Репетиторы математики","topic":"tutoring","country":"ru",
     "subjects":["math"]}
REQUEST="Ищу репетитора по математике онлайн для 7 класса."


def setup_catalog(folder,rows=None):
    (folder/"sources.json").write_text(json.dumps({"tutoring_groups":rows or [ROW]}),encoding="utf8")
    return tg.load_groups(folder)


def public_group(**attrs):
    params=dict(id=100,title=ROW["name"],username="Math_Help",megagroup=True,photo=None,date=None)
    params.update(attrs)
    return types.Channel(**params)


def message(n,**attrs):
    params=dict(id=n,out=False,raw_text=REQUEST,chat=public_group(),sender=types.User(id=20,username="TutorStudent"))
    params.update(attrs)
    return SimpleNamespace(**params)


@pytest.fixture
def radar():
    with closing(открыть(":memory:")) as db:
        save_preferences(db,0,Preferences({"math"},{"ru"}))
        yield Radar(db,0,{})


@pytest.fixture
def client(monkeypatch):
    mock=SimpleNamespace(get_entity=AsyncMock(return_value=public_group()), get_messages=AsyncMock(return_value=[]),
                         start=AsyncMock(),connect=AsyncMock(),is_user_authorized=AsyncMock(return_value=True),
                         get_me=AsyncMock(return_value=types.User(id=42)),disconnect=AsyncMock(),
                         session=SimpleNamespace(save_entities=True))
    monkeypatch.setattr(tg,"TelegramClient",Mock(return_value=mock))
    monkeypatch.setattr(tg.asyncio,"sleep",AsyncMock())
    return mock


def test_two_calendar_days_ignore_duplicates_stale_ads_and_missing_dates(tmp_path,client,radar,monkeypatch):
    from datetime import datetime,timedelta
    from job_boards import MSK
    now=datetime.now(MSK)
    yesterday=now-timedelta(days=1)
    monkeypatch.setattr(tg,"PAGE",3)
    client.get_messages.side_effect=[
        [message(9,date=now),message(8,date=now,raw_text="Ищу учеников по математике онлайн."),
         message(7,date=now,raw_text="Ищу репетитора по химии онлайн.")],
        [message(6,date=yesterday),message(5,date=yesterday,raw_text="Нужен репетитор по математике онлайн для 5 класса."),
         message(4,date=now-timedelta(days=2))]]
    reader=tg.Reader(client,radar,setup_catalog(tmp_path))
    stats=asyncio.run(reader.audit(now))
    assert (stats["yesterday"],stats["today"])==(2,0)
    assert stats["read"]==1 and stats["partial"]==0
    assert client.get_messages.await_args.kwargs["offset_id"]==7
    assert "математике" not in json.dumps(stats,ensure_ascii=False)
    assert not radar.pending() and not radar.db.execute("SELECT * FROM source_offsets").fetchall()
    client.get_messages.side_effect=[[message(3),message(2,date=now+timedelta(hours=1))]]
    stats=asyncio.run(reader.audit(now))
    assert stats["today"]==stats["yesterday"]==0

def test_dated_check_reports_truncation_and_refuses_reassigned_groups(tmp_path,client,radar,monkeypatch):
    from datetime import datetime
    from job_boards import MSK
    now=datetime.now(MSK)
    monkeypatch.setattr(tg,"PAGE",1)
    client.get_messages.side_effect=[[message(i,date=now)] for i in range(20,0,-1)]
    reader=tg.Reader(client,radar,setup_catalog(tmp_path))
    stats=asyncio.run(reader.audit(now))
    assert stats["partial"]==stats["today"]==1
    client.get_entity.return_value=public_group(broadcast=True)
    assert asyncio.run(reader.audit(now))["error"]==1

def test_catalog_unique_only_groups(tmp_path,radar):
    invalid=["fivetutors","@FIVETUTORS","-100023","https://t.me/+ExampleInvite","bad	name","a"*33,"a/b","@math_HELP"]
    data=[ROW]+[dict(ROW,username=u) for u in invalid]
    data.extend([dict(ROW,username="homes5",name="Районный чат ЖК"),dict(ROW,username="motherchat",name="Мамочки")])
    groups=setup_catalog(tmp_path,data)
    assert len(groups)==1
    tg.configure(radar,groups)
    assert radar.counts["telegram"]==1 and radar.metadata["telegram:math_help"]["country"]=="ru"
    assert len(setup_catalog(tmp_path,[dict(ROW,username=f"math_{i}") for i in range(430)]))==400


def test_interactive_login_only_explicit(tmp_path,client,radar):
    setup_catalog(tmp_path)
    with pytest.raises(ConfigError):
        asyncio.run(tg.login(tmp_path,{}))
    tg.TelegramClient.assert_not_called()
    assert asyncio.run(tg.login(tmp_path,SETTINGS))==0
    assert str(tg.TelegramClient.call_args.args[0]).endswith("telegram.session")
    client.start.assert_awaited_once()
    client.disconnect.assert_awaited_once()
    (tmp_path/"telegram.session").touch()
    client.is_user_authorized.return_value=False
    with pytest.raises(ConfigError,match="tg-login"):
        asyncio.run(tg.monitor(tmp_path,tmp_path,SETTINGS,radar))
    client.start.assert_awaited_once()
    assert client.disconnect.await_count==2


@pytest.mark.parametrize("entity",[
    public_group(megagroup=False,broadcast=True),public_group(broadcast=True),
    public_group(username=None),public_group(username="different"),
    public_group(title="Репетиторы · мамочки ЖК"),types.User(id=4),
])
def test_ignore_channels_renamed_groups_and_non_tutoring(tmp_path,client,radar,entity):
    client.get_entity.return_value=entity
    stats=asyncio.run(tg.Reader(client,radar,setup_catalog(tmp_path)).cycle())
    client.get_messages.assert_not_awaited()
    assert stats["error"]==1 and radar.status["telegram:math_help"]=="ошибка"


def test_filter_history_persist_order_and_flood_wait(tmp_path,client,radar):
    groups=setup_catalog(tmp_path)
    messages=[message(9,out=True),message(8,sender=types.User(id=11,bot=True)),message(7,sender=None),
              message(6,fwd_from=object()),message(5,via_bot_id=5),
              message(4,raw_text="Ищу репетитора по физике онлайн."),
              message(3,raw_text="Я репетитор по математике, набираю учеников онлайн."),message(2)]
    client.get_messages.side_effect=[errors.FloodWaitError(request=None,capture=17),messages,
                                     [message(10,raw_text="Нужен репетитор по алгебре онлайн для 8 класса.")]]
    result=asyncio.run(tg.Reader(client,radar,groups).cycle())
    assert any(call.args[0]>=17 for call in tg.asyncio.sleep.await_args_list)
    assert result["bound"]==result["read"]==1 and result["texts"]==3 and radar.pending()==1
    assert radar.status["telegram:math_help"]=="доступен"
    src,body=radar.db.execute("SELECT source,message FROM outbox").fetchone()
    assert json.loads(src)["country"]=="ru" and json.loads(src)["identifier"]=="math_help"
    assert json.loads(body)["url"]=="https://t.me/math_help/2"
    second=asyncio.run(tg.Reader(client,radar,groups).cycle())
    args=client.get_messages.await_args.kwargs
    assert args["min_id"]==9 and args["reverse"] and second["texts"]==1
    assert second["activity"][0]["leads"]==1


def test_cursor_rollback_when_storage_fails(tmp_path,client,radar,monkeypatch):
    client.get_messages.return_value=[message(20)]
    monkeypatch.setattr(radar,'put',Mock(side_effect=RuntimeError("storage")))
    with pytest.raises(RuntimeError):
        asyncio.run(tg.Reader(client,radar,setup_catalog(tmp_path)).cycle())
    assert not radar.db.execute("SELECT * FROM source_offsets").fetchall()


def test_no_cross_chat_history_or_alias_reassignment(tmp_path,client,radar):
    groups=setup_catalog(tmp_path)
    client.get_messages.return_value=[message(22,chat=public_group(username="elsewhere"))]
    assert asyncio.run(tg.Reader(client,radar,groups).cycle())["error"]==1
    assert not radar.pending()
    client.get_messages.return_value=[message(22)]
    assert asyncio.run(tg.Reader(client,radar,groups).cycle())["read"]==1
    client.get_entity.return_value=public_group(id=101)
    assert asyncio.run(tg.Reader(client,radar,groups).cycle())["error"]==1
    assert client.get_messages.await_count==2

def test_catalog_title_switched_to_unrelated_topic(tmp_path,client,radar):
    groups=setup_catalog(tmp_path)
    client.get_entity.return_value=public_group(title="Муниципальные новости и события")
    assert asyncio.run(tg.Reader(client,radar,groups).cycle())["error"]==1
    client.get_messages.assert_not_awaited()


def test_monitor_writes_report_and_disconnects(tmp_path,client,radar,monkeypatch):
    setup_catalog(tmp_path)
    (tmp_path/"telegram.session").touch()
    def stop(seconds):
        if seconds==90:
            raise asyncio.CancelledError
    tg.asyncio.sleep.side_effect=stop
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tg.monitor(tmp_path,tmp_path,SETTINGS,radar))
    client.start.assert_not_called()
    client.disconnect.assert_awaited_once()
    result=json.loads((tmp_path/"tg-status.json").read_text("utf8"))
    assert result["empty"]==1 and result["read"]==result["texts"]==result["error"]==0
    assert all(type(result[k]) is int for k in ("updated","seconds","bound"))
    assert radar.status["telegram:math_help"]=="пусто"
