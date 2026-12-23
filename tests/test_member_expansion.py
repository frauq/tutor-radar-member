"""Имитация выдачи рекомендаций, присоединения и чтения в одной вкладке."""
from contextlib import closing, asynccontextmanager
import asyncio
from unittest.mock import patch, AsyncMock

from catalog import invitation_url
from member_auto import Joiner, approved_rows
from member_radar import MemberScan, bindings, discovered_rows, update_metadata, run, validate_directory
from bot_api import Radar
from store import открыть, save_preferences
from niches import Preferences
from test_member_auto import row, group, address, invite, simulate, bundled_rows
from web_chats import WebChat,save_web_chats


def scan_for(db, join):
    save_preferences(db,0,Preferences({"math"}))
    radar=Radar(db,0,{})
    update_metadata(radar,join.rows,join.chats)
    return MemberScan(list(join.chats),radar,pause=0,settle=0)


REQUEST="Ищу репетитора по математике онлайн для 7 класса."


def test_service_upgrade_joins_subject_groups_without_reentering_old(tmp_path):
    async def scenario(page,pages,events):
        chosen=approved_rows(bundled_rows())
        folder=tmp_path/"member-data"
        validate_directory(folder)
        old=[]
        for i,r in enumerate(chosen,1):
            template=dict(row(i,r["platform"]),name=r["name"])
            if not r.get("candidate"):
                old.append(WebChat(r["platform"],address(template),r["name"],"h2","main","p","ru",r["key"]))
                pages[address(template)]=f"<h2>{r['name']}</h2><main><p>Добрый день!</p></main>"
            else:
                r["url"]=template["url"]
                pages[invitation_url(template)]=invite(template)
                pages[address(template)]=group(template)
        save_web_chats(folder/"bindings.json",old)
        @asynccontextmanager
        async def local(*args,**kwargs):
            yield page.context
        async def cycle(folder,scan,interval,**kwargs):
            scan.pause=scan.settle=kwargs["join"].pause=0
            result=await scan.cycle(page,**kwargs)
            assert result["vk"]["read"]==sum(row["platform"]=="vk" for row in chosen)
            assert result["max"]["read"]==sum(row["platform"]=="max" for row in chosen)
            assert scan.radar.pending()==1
            return 0
        with patch("member_radar.catalog_rows",return_value=chosen),patch("member_radar.approved_rows",return_value=chosen),patch("member_radar.browser_session",local),patch("member_radar.rounds",side_effect=cycle):
            assert await run(tmp_path,{"QUIET":"no"},"--run")==0
            assert len(events)==len(chosen)-len(old)>0
            assert await run(tmp_path,{"QUIET":"no"},"--run")==0
            assert len(events)==len(chosen)-len(old)
    simulate(scenario)


def test_pending_rotation_before_next_batch(tmp_path):
    rows=[row(i) for i in range(1,5)]
    join=Joiner(tmp_path,rows,pause=0)
    for r,stamp in zip(rows,[55,6,9,12]):
        join.state[r["key"]]=dict(checked=stamp,status="pending",attempted=True)
    page=AsyncMock()
    page.is_closed=lambda:False
    page.context.pages=[page]
    with patch.object(join,"visit",new_callable=AsyncMock,return_value="pending") as visit:
        assert asyncio.run(join.batch(page,only_check=True,now=340))==2
        assert [c.args[1] for c in visit.await_args_list]==rows[1:3]
        assert all(c.kwargs["only_check"] for c in visit.await_args_list)


def test_discovery_joins_reads_and_restarts_in_same_profile(tmp_path):
    async def scenario(page,pages,events):
        a,b=row(31),row(32,"max")
        b["name"]="Репетиторы для школьников"
        for r in (a,b):
            pages[invitation_url(r)]=invite(r)
        pages[address(a)]=group(a).replace(REQUEST,"Рекомендую чат репетиторов по математике "+b["url"])
        pages[address(b)]=group(b)
        join=Joiner(tmp_path,[a],pause=0,timeout=2)
        with closing(открыть(tmp_path/"local-leads.sqlite3")) as db:
            scan=scan_for(db,join)
            rows=[a]
            data=await scan.cycle(page,join=join,rows=rows)
            assert len(events)==2 and scan.radar.pending()==1
            assert data["vk"]["read"]==data["max"]["read"]==1
            assert data["max"]["bound"]==1 and data["auto"]["joined"]==1
            assert len(scan.chats)==len(rows)==2
            assert rows[-1]["topic"]=="tutoring"
            recovered=[a]+discovered_rows(tmp_path)
            assert len(bindings(recovered,join.path))==2
            assert REQUEST not in (tmp_path/"discovered.json").read_text("utf8")
            again=Joiner(tmp_path,recovered,pause=0,timeout=2)
            scan=scan_for(db,again)
            data=await scan.cycle(page,join=again,rows=recovered)
            assert len(events)==2 and scan.radar.pending()==1
            assert data["auto"]["joined"]==0 and data["max"]["read"]==1
    simulate(scenario)


def test_discovered_pending_read_on_approval_no_repeat(tmp_path):
    async def scenario(page,pages,events):
        a,b=row(41,"max"),row(42)
        pages[invitation_url(a)]=invite(a)
        pages[address(a)]=group(a).replace(REQUEST,"Советую чат репетиторов по математике "+b["url"])
        pages[invitation_url(b)]=invite(b,label="Подать заявку",custom="this.textContent='Отменить заявку'")
        join=Joiner(tmp_path,[a],pause=0,timeout=2)
        with closing(открыть(tmp_path/"local-leads.sqlite3")) as db:
            scan=scan_for(db,join)
            rows=[a]
            data=await scan.cycle(page,join=join,rows=rows)
            assert data["invites"]==1 and len(events)==2 and scan.radar.pending()==0
            key=rows[-1]["key"]
            join.state[key]["checked"]=0
            pages[invitation_url(b)]=address(b)
            pages[address(b)]=group(b)
            data=await scan.cycle(page,join=join,rows=rows)
            assert data["invites"]==0 and data["vk"]["read"]==1
            assert len(events)==2 and scan.radar.pending()==1
    simulate(scenario)


def test_no_auto_in_check_or_when_disabled_and_limit_is_resumable(tmp_path):
    async def scenario(page,pages,events):
        a=row(1)
        links=[row(i,"max") for i in range(2,5)]
        for r in [a]+links:
            pages[invitation_url(r)]=invite(r)
            pages[address(r)]=group(r)
        join=Joiner(tmp_path,[a],pause=0,timeout=2)
        with closing(открыть(tmp_path/"local-leads.sqlite3")) as db:
            scan=scan_for(db,join)
            rows=[a]
            await scan.cycle(page,diagnostic=True,join=join,rows=rows)
            assert not events
            scan.auto_new=False
            await scan.cycle(page,join=join,rows=rows)
            assert len(events)==1
            def findings(known):
                return [dict(url=r["url"],topic="tutoring",groups=1,mentions=1) for r in links
                        if r["url"] not in {x["url"] for x in known}]
            with patch.object(scan.activity,"auto_candidates",side_effect=findings):
                await scan.cycle(page,join=join,rows=rows)
                assert len(events)==1
                scan.auto_new=True
                data=await scan.cycle(page,join=join,rows=rows)
                assert len(events)==3 and data["auto"]["joined"]==2
                assert data["auto"]["queued"]==1
                data=await scan.cycle(page,join=join,rows=rows)
                assert len(events)==4 and data["auto"]["joined"]==1
                assert data["auto"]["queued"]==0
    simulate(scenario)
