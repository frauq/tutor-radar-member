"""Проверки VPS без сетевых обращений, браузера и личных аккаунтов."""
import asyncio
from contextlib import closing
from unittest.mock import AsyncMock
from types import SimpleNamespace
import json
import pytest
from aiohttp.test_utils import TestClient, TestServer

from bot_api import Radar, ApiReader, max_app, telegram_ids, run, ConfigError
from social import Source, SocialMessage, SourceError
from niches import Preferences
from store import открыть, save_preferences, radar_option
from setup_menu import info_panel

VK = Source("vk","2000000011","Подбор репетиторов", "ru")
MX = Source("max","-22","Математика ЕГЭ", "ru")
TG = Source("telegram","-1001234567890","Группа")
ASK = "Ищу репетитора по математике онлайн для 7 класса."
def msg(n, text=ASK):
    return SocialMessage(str(n),text,None)

@pytest.fixture
def radar(tmp_path):
    with closing(открыть(tmp_path/"test.sqlite3")) as db:
        r = Radar(db,123,{})
        save_preferences(db,123,Preferences({"math"},{"ru"}))
        yield r


def test_chats_only_and_filters(radar):
    assert telegram_ids("*") is None
    assert telegram_ids("off") == set()
    assert telegram_ids("-1001,-2002")=={-1001,-2002}
    for invalid in ("1", "0", "ops", "1,-1003"):
        with pytest.raises(ConfigError):
            telegram_ids(invalid)
    radar.put(VK,msg(1,"Ищу преподавателя английского онлайн."))
    radar.put(VK,msg(2,"Я репетитор по математике онлайн, набираю учеников."))
    radar.put(VK,msg(3,"Ищу преподавателя математики только очно."))
    radar.put(VK,msg(4,"Ищу преподавателя математики онлайн. Мы в Тбилиси."))
    assert not radar.pending()
    radar.put(VK,msg(5))
    radar.put(MX,msg(8))
    assert radar.pending()==1


def test_failed_send_remains_pending_and_filters_rechecked_before_send(radar):
    async def scenario():
        radar.put(VK,msg(1))
        send=AsyncMock(side_effect=TimeoutError)
        with pytest.raises(TimeoutError):
            await radar.send_one(send)
        assert radar.pending()==1
        save_preferences(radar.db,123,Preferences({"physics"}))
        await radar.send_one(send)
        assert radar.pending()==0 and send.await_count==1
        save_preferences(radar.db,123,Preferences({"math"}))
        send.side_effect=None
        radar.put(MX,msg(9))
        await radar.send_one(send)
        assert send.await_count==2 and radar.pending()==0
        assert send.await_args.args[0]==123 and "MAX" in send.await_args.args[1]
        radar.put(VK,msg(3))
        assert not radar.pending()
    asyncio.run(scenario())


def test_api_resumes_after_restart_and_counts_only_actual_reads(radar):
    async def scenario():
        adapter=AsyncMock()
        adapter.discover.return_value=[VK,Source("vk","2000000033","Второй")]
        adapter.read_since.side_effect=[([msg(1)],'1'),SourceError("недоступно")]
        reader=ApiReader(radar,'vk',adapter,[VK],True)
        await reader.scan()
        adapter.verify_community.assert_awaited_once()
        assert radar.counts['vk']==2 and radar.pending()==1
        assert list(radar.status.values()).count('доступен')==1
        assert list(radar.status.values()).count('ошибка')==1
        r=Radar(radar.db,123,{})
        reader=ApiReader(r,'vk',adapter,[VK],False)
        adapter.read_since.side_effect=[([], '1')]
        await reader.scan()
        adapter.read_since.assert_awaited_with(VK,'1')
        assert r.pending()==1
        assert 'radar.bat' not in info_panel('sources',None,radar.counts,radar.status)[0]
    asyncio.run(scenario())


def test_no_personal_vk_token_even_for_configured_groups(radar):
    async def scenario():
        adapter=AsyncMock()
        adapter.verify_community.side_effect=SourceError('нет доступа')
        with pytest.raises(SourceError):
            await ApiReader(radar,'vk',adapter,[VK],False).scan()
        adapter.read_since.assert_not_called()
    asyncio.run(scenario())


def test_no_permission_to_deliver_until_profile_saved(tmp_path):
    async def scenario():
        with closing(открыть(tmp_path/'db')) as db:
            r=Radar(db,123,{"telegram:test_group":{"country":"ru"}})
            await r.telegram(TG,msg(1),"test_group")
            assert not r.pending()
            save_preferences(db,123,Preferences({"math"},{"ru"}))
            await r.telegram(TG,msg(2),"test_group")
            assert r.pending()==1 and r.counts["telegram"]==1
    asyncio.run(scenario())


def test_max_signed_group_notifications_only(radar):
    async def scenario():
        secret='r'*32
        app=max_app(radar, secret)
        async with TestClient(TestServer(app)) as client:
            event={"update_type":"bot_added","chat_id":-22,"is_channel":False,"timestamp":30}
            assert (await client.post('/max',json=event)).status==403
            assert not radar.max_ids()
            async def post(obj):
                response=await client.post('/max',json=obj,headers={"X-Max-Bot-Api-Secret":secret})
                assert response.status==200
            await post(dict(event,is_channel=True))
            await post({"update_type":"message_created","message":{"recipient":{"chat_type":"dialog","chat_id":-22}}})
            assert not radar.max_ids()
            await post(event)
            await post(event)
            assert radar.max_ids()=={'-22'}
            await post(dict(event,update_type='bot_removed',timestamp=50))
            await post(event)
            assert not radar.max_ids()
            await post({"update_type":"message_created","timestamp":72,"message":{
                "recipient":{"chat_type":"chat","chat_id":-44},"body":{"text":"не сохранять из webhook"}}})
            assert radar.max_ids()=={'-44'} and not radar.pending()
            adapter=AsyncMock()
            adapter.group.return_value=Source("max","-44","Школа","ru")
            adapter.read_since.return_value=([msg(1)],'cursor')
            await ApiReader(radar,'max',adapter,[],True).scan()
            assert radar.pending()==1
    asyncio.run(scenario())


def test_diagnostic_no_delivery_no_cursors(radar):
    async def scenario():
        reader=ApiReader(radar,'max',AsyncMock(),[MX],False)
        await reader.scan(check=True)
        reader.adapter.check.assert_awaited_once_with(MX)
        reader.adapter.read_since.assert_not_called()
        assert not radar.pending()
        assert radar.db.execute('select count(*) from source_offsets').fetchone()[0]==0
    asyncio.run(scenario())


def test_api_never_uses_web_chat_or_telegram_personal_config(tmp_path):
    (tmp_path/'web_chats.json').write_text('invalid',encoding='utf8')
    (tmp_path/'.env').write_text('TG_SESSION=fake\nVK_ACCESS_TOKEN=fake\n',encoding='utf8')
    with pytest.raises(ConfigError):
        asyncio.run(run(tmp_path,{},'--check'))


def test_prevent_cross_recipient_queue_reuse(radar):
    with radar.db:
        radar.put(VK,msg(1))
    with pytest.raises(ConfigError):
        Radar(radar.db,456,{})


def test_failed_discovery_does_not_skip_known_vk_groups(radar):
    async def scenario():
        adapter=AsyncMock()
        adapter.discover.side_effect=SourceError("недоступно")
        adapter.read_since.return_value=([msg(1)],'1')
        reader=ApiReader(radar,'vk',adapter,[VK],True)
        await reader.scan()
        assert radar.pending()==1
        assert radar.status["vk:"+VK.identifier]=="доступен"
    asyncio.run(scenario())


def test_escaped_name_and_automatic_scope(radar):
    meta={"vk:репетиторы":{"country":"ru","topic":"tutoring","names":["Москва"]}}
    r=Radar(radar.db,123,meta,topic="tutoring",query="москва")
    r.put(Source("vk","2000000021","Репетиторы"),msg(1))
    r.put(Source("max","-445","Репетиторы"),msg(2,ASK+" Москва"))
    assert r.pending()==1


def test_ignore_legacy_parent_groups_even_for_matching_request(radar):
    sources=[Source("vk",str(2000000030+i),name,"ru")
             for i,name in enumerate(["Родители","Мамы","ЖКХ и репетиторы","Школа 19"])]
    radar.metadata["vk:школа 19"]={"topic":"parents"}
    adapter=AsyncMock()
    adapter.discover.return_value=sources[1:]
    assert asyncio.run(ApiReader(radar,"vk",adapter,sources[:1],True).scan())==0
    adapter.read_since.assert_not_called()
    for src in sources:
        radar.put(src,msg(10))
    assert not radar.pending()


def test_revalidate_max_identity_before_read(radar):
    async def scenario():
        adapter=AsyncMock()
        adapter.verify_bot.side_effect=SourceError("не бот")
        with pytest.raises(SourceError):
            await ApiReader(radar,'max',adapter,[MX],False).scan()
        adapter.read_since.assert_not_called()
    asyncio.run(scenario())
