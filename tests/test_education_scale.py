"""Нагрузочный сценарий не требует сессий и доступа к сети."""
import asyncio
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import types

import edu_telegram as tg
from bot_api import Radar
from classifier import decision
from niches import Preferences
from social import Source, SocialMessage
from store import открыть, save_preferences

def test_batched_polling_at_cap(monkeypatch):
    class Client:
        def __init__(self):
            self.batches=[]
            self.fetched=[]
        async def get_entity(self,username):
            num=int(username[5:])
            return types.Channel(id=num,title="ЕГЭ по математике",username=username,megagroup=True,
                                 access_hash=4920122,photo=None,date=None)
        async def get_messages(self,entity,**options):
            self.fetched.append(entity.id)
            return [SimpleNamespace(id=5,chat=entity,out=False,raw_text="",sender=None)]
        async def __call__(self,request):
            ids=[row.peer.channel_id for row in request.peers]
            self.batches.append(len(ids))
            return SimpleNamespace(dialogs=[SimpleNamespace(peer=types.PeerChannel(n),top_message=6 if n==3 else 5)
                                           for n in ids if n!=44])

    monkeypatch.setattr(tg.asyncio,"sleep",AsyncMock())
    records=[dict(username=f"math_{n}",name="Математика",topic="exam",subjects=["math"])
             for n in range(1,401)]
    with closing(открыть(":memory:")) as db:
        save_preferences(db,0,Preferences())
        client=Client()
        reader=tg.Reader(client,Radar(db,0,{}),records)
        before=asyncio.run(reader.cycle())
        assert before["bound"]==400 and before["error"]==0 and len(client.fetched)==400
        client.fetched.clear()
        after=asyncio.run(reader.cycle())
        assert after["unchanged"]==398 and after["error"]==0
        assert client.batches==[40]*10
        assert client.fetched==[3,44]  # Изменившийся и пропущенный в ответе.
        reader.cycle_no=10
        client.fetched.clear()
        assert asyncio.run(reader.cycle())["unchanged"]==0 and len(client.fetched)==400


def test_skip_old_telegram_requests_but_advance_cursor(monkeypatch):
    from datetime import datetime,timedelta,timezone
    now=datetime.now(timezone.utc)
    group=types.Channel(id=111,title="Чат репетиторов",username="class_online",megagroup=True,
                        access_hash=50,photo=None,date=now)
    rows=[dict(username="class_online",name=group.title,topic="tutoring",subjects=[])]
    recent="Нужен репетитор по математике онлайн для шестиклассника."
    def message(i,hours,text):
        return SimpleNamespace(id=i,chat=group,raw_text=text,date=now-timedelta(hours=hours),
                               sender=types.User(id=100+i))
    client=SimpleNamespace(get_entity=AsyncMock(return_value=group),
           get_messages=AsyncMock(side_effect=[[message(5,500,"Ищу репетитора по физике онлайн."),
                                                message(6,2,recent)],[]]))
    monkeypatch.setattr(tg.asyncio,"sleep",AsyncMock())
    with closing(открыть(":memory:")) as db:
        save_preferences(db,0,Preferences())
        radar=Radar(db,0,{})
        reader=tg.Reader(client,radar,rows)
        assert asyncio.run(reader.cycle())["texts"]==1
        assert radar.pending()==1
        asyncio.run(reader.cycle())
        assert client.get_messages.await_args.kwargs["min_id"]==6

def test_distinguish_backfill_and_new_unique_leads(monkeypatch):
    clock=[1000000]
    monkeypatch.setattr("bot_api.time.time",lambda:clock[0])
    with closing(открыть(":memory:")) as db:
        save_preferences(db,0,Preferences({"math"}))
        radar=Radar(db,0,{})
        vk=Source("vk","123","Математика")
        mx=Source("max","456","Репетиторы")
        new=SocialMessage("2","Нужен репетитор по математике онлайн для 6 класса.",None)
        with db:
            assert radar.put(vk,SocialMessage("1","Ищу репетитора по математике онлайн.",None),initial=True)
            assert radar.put(mx,new)
            assert not radar.put(vk,new)
            assert not radar.put(vk,SocialMessage("3","Ищу репетитора по физике онлайн.",None))
        assert radar.daily()=={"vk":dict(new=0,history=1,delivered=0),"max":dict(new=1,history=0,delivered=0)}
        send=AsyncMock()
        assert asyncio.run(radar.send_one(send))
        assert asyncio.run(radar.send_one(send))
        assert radar.daily()["max"]["delivered"]==1 and send.await_count==2
        assert not radar.put(vk,new)
        clock[0]+=86400
        assert not radar.daily()

@pytest.mark.parametrize("subject,text",[
    ("math","I am looking for an online math tutor for my daughter, grade 7."),
    ("physics","Can anyone recommend a good physics teacher for online lessons?"),
    ("english","Looking for a private IELTS tutor online. My target is 7.5."),
    ("sat","I need an online SAT math tutor for the spring exam."),
    ("russian","Can you recommend an online tutor for Russian?"),
    ("cs","We are looking for a Python tutor online."),
    ("languages","I need an online German teacher for A1."),
    ("music","I'm looking for an online piano tutor for my son."),
    ("chess","I need an online chess coach for a beginner."),
])
def test_clear_requests_in_international_study_groups(subject,text):
    assert decision(text,profile=Preferences({subject}))=="lead"
    assert decision(text,profile=Preferences({"bio"}))!="lead"
    assert decision(text,profile=Preferences({subject},{"ru"}))!="lead"

@pytest.mark.parametrize("text",[
    "Need an online math tutor? Book my free trial class today!",
    "I am looking for an online math tutor for our school. Apply now.",
    "Looking for an English tutor to do my homework online.",
    "We are hiring online tutors in physics for our academy.",
    "I need an online math teacher but we already found one.",
    "I don't need an online math teacher.",
    "Looking for an English tutor in person only, no online classes.",
    "I teach English. I need an online maths tutor.",
    "I am looking for a math tutor online. I already have an English teacher.",
    "I need an online math tutor to take my exam.",
    "Anyone looking for an online English tutor?",
    "Looking for online English tutors, send your CV and rate.",
    "My student is looking for an online English tutor. Commission 10%.",
    'Example: "I need an online English tutor" is a request.',
    "Can you recommend an English textbook for an online math tutor?",
    "Looking for an English tutor. Online payment only.",
])
def test_no_english_ads_homework_or_unrelated_conditions(text):
    profile=Preferences({"english"}) if text.startswith(("I teach","I am looking for a math tutor online")) else Preferences()
    assert decision(text,profile=profile)!="lead"

def test_english_specificity():
    t="Looking for a chemistry tutor."
    assert decision(t,profile=Preferences({"chem"}))!="lead"
    assert decision(t,profile=Preferences({"chem"},allow_unknown_format=True))=="lead"
    assert decision(t,profile=Preferences({"math"},allow_unknown_format=True))!="lead"


def test_completed_days_distinguish_no_checks_from_quiet_hours(monkeypatch):
    from bot_api import completed_days
    from datetime import datetime,timezone
    # В Москве уже наступило 23 декабря, в UTC ещё 22-е.
    midnight=int(datetime(2026,12,22,21,tzinfo=timezone.utc).timestamp())
    with closing(открыть(":memory:")) as db:
        save_preferences(db,0,Preferences({"math"}))
        radar=Radar(db,0,{})
        assert not completed_days(db,midnight)
        with db:
            radar.mark_read("max",midnight-7200)
            radar.mark_read("max",midnight-7100)
            radar.mark_read("max",midnight-300)
            radar.mark_read("vk",midnight-500)
            radar.mark_read("sites",midnight-7*86400)
            radar.mark_read("vk",midnight-7*86400-1)
            radar.mark_read("telegram",midnight)
            db.executemany("INSERT INTO lead_events VALUES (?,?,?,?,?)",[
                ("past","telegram",midnight-7*86400-1,0,1),
                ("1","max",midnight-3600,1,1),("2","max",midnight-2,0,1),
                ("3","max",midnight-1,0,0),("4","vk",midnight,0,1)])
        rows=completed_days(db,midnight+1200)
        assert list(rows)==["16.12.2026","22.12.2026"]
        assert rows["16.12.2026"]==dict(new=0,delivered=0,hours={"sites":1})
        assert rows["22.12.2026"]==dict(new=2,delivered=1,hours={"max":2,"vk":1})
        with db:
            db.execute("DROP TABLE reading_hours")
        assert completed_days(db,midnight)["22.12.2026"]==dict(new=2,delivered=1,hours={})
