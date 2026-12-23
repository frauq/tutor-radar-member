"""Только локальные HTML-ответы. Никаких реальных вступлений."""
import asyncio
import json
from pathlib import Path
from unittest.mock import patch, AsyncMock
from contextlib import asynccontextmanager
import pytest
from playwright.async_api import async_playwright

from member_auto import Joiner, login, approved_rows
from web_chats import START, load_web_chats
from catalog import invitation_url, catalog_rows
from member_radar import run

def row(n=1,platform="vk"):
    host="vk.me" if platform=="vk" else "max.ru"
    return dict(name=f"Репетиторы {n}",platform=platform,topic="tutoring",key=f"{n:016x}",
                country="ru",url=f"https://{host}/join/abcdefghijklmnop{n}")


def address(r):
    n=int(r["key"],16)
    return f"https://vk.ru/im/convo/{2000000000+n}" if r["platform"]=="vk" else f"https://web.max.ru/-{n}"

def group(r):
    title=r["name"]
    text="Ищу репетитора по математике онлайн для 7 класса."
    if r["platform"]=="vk":
        return f'<div class="ConvoMain"><div class="ConvoHeader"><span class="ConvoTitle__title">{title}</span></div><div class="ConvoHistory__flow"><div class="ConvoHistory__messageBlock"><div class="ConvoMessage__text"><span class="MessageText">{text}</span></div></div></div></div>'
    return f'<div class="openedChat"><div class="headerWrapper"><h3 class="title"><span class="name"><span class="text">{title}</span></span></h3><div class="subtitle">350 участников</div></div><div class="history"><div class="scrollListContent--bottom"><div class="messageWrapper"><div class="bordersWrapper bordersWrapper--left"><div class="bubbleContent"><span class="text">{text}</span></div></div></div></div></div></div>'


def invite(r, label=None, info="150 участников", custom=None):
    vk=r["platform"]=="vk"
    box="ChatInvitePanel" if vk else "modal"
    head="ChatInvitePanel__title" if vk else "header"
    label=label or ("Присоединиться" if vk else "Принять")
    other="" if vk else "<button>Отклонить</button>"
    act=custom or f"location.href='{address(r)}'"
    return f'<div class="{box}"><h2 class="{head}">{r["name"]}</h2><p>{info}</p><button onclick="console.log(123); {act}">{label}</button>{other}</div>'


def simulate(fn):
    async def scenario():
        async with async_playwright() as pw:
            browser=await pw.chromium.launch()
            try:
                ctx=await browser.new_context()
                pages={url:'<nav class="ConvoList"><div role="listitem">Беседы</div></nav>' for url in START.values()}
                pages[START["max"]]='<div class="scrollListContent--top"><button class="cell">Тест</button></div>'
                events=[]
                async def local(route):
                    url=route.request.url
                    if url.startswith("https://vk.me/join/"):
                        dest=json.dumps(url.replace("vk.me/","vk.ru/"))
                        return await route.fulfill(content_type="text/html",body=f"<script>setTimeout(()=>location.replace({dest}),40)</script>")
                    body=pages.get(url.replace("vk.ru/join/","vk.me/join/"),'<div>Нет сведений</div>')
                    if isinstance(body,int):
                        return await route.fulfill(status=body,body="paused")
                    if body.startswith("https:"):
                        body='<script>setTimeout(()=>location.href="'+body+'",40)</script>'
                    await route.fulfill(content_type="text/html; charset=utf-8",body=body)
                await ctx.route("**/*",local)
                page=await ctx.new_page()
                page.on("console",lambda msg:events.append(msg.text) if msg.text=="123" else None)
                await fn(page,pages,events)
                assert len(ctx.pages)==1
            finally:
                await browser.close()
    asyncio.run(scenario())


def bundled_rows():
    root=Path(__file__).resolve().parents[1]
    return catalog_rows(root)+catalog_rows(root/"more")


def test_approved_catalog_fixed_to_subject_groups():
    rows=bundled_rows()
    approved=approved_rows(rows)
    assert len(approved)==len(rows)
    assert {r["platform"] for r in approved}=={"vk","max"}
    assert not any(r.get("topic")=="parents" for r in approved)
    assert all(r.get("candidate") or r.get("invite_title") or r["name"] for r in approved)
    assert row(55) not in approved_rows([*rows,row(55)])
    first=approved[0]
    with pytest.raises(ValueError):
        approved_rows([dict(r, url=row(55)["url"]) if r["key"]==first["key"] else r for r in rows])


def test_empty_max_work_profile():
    async def scenario(page,pages,events):
        empty='<div class="chatsList"><div class="scrollListContent--top">Нет чатов</div></div>'
        pages[START["max"]]=empty+'<input type="tel">'
        assert not await login(page,"max",timeout=.8)
        pages[START["max"]]=empty
        assert await login(page,"max",timeout=1.5)
        assert not events
    simulate(scenario)


def test_login_join_both_resume_no_double_actions(tmp_path):
    async def scenario(page,pages,events):
        rows=[row(),row(2,"max")]
        for r in rows:
            pages[invitation_url(r)]=invite(r)
            pages[address(r)]=group(r)
        assert await login(page,"vk",timeout=2)
        assert await login(page,"max",timeout=2)
        join=Joiner(tmp_path,rows,pause=0,timeout=2)
        await join.batch(page)
        assert events==["123","123"]
        assert len(load_web_chats(tmp_path/"bindings.json"))==2
        await Joiner(tmp_path,rows,pause=0,timeout=2).batch(page)
        assert len(events)==2
    simulate(scenario)


def test_refuse_unrelated_paid_and_stopped(tmp_path):
    async def scenario(page,pages,events):
        rows=[row(i) for i in range(1,7)]
        pages[invitation_url(rows[0])]=invite(row(50))
        pages[invitation_url(rows[1])]=invite(rows[1],info="подписка на канал")
        pages[invitation_url(rows[2])]=invite(rows[2],info="платный чат, 500 ₽")
        pages[invitation_url(rows[3])]=invite(rows[3],label="Написать")
        pages[invitation_url(rows[4])]=429
        pages[invitation_url(rows[5])]=invite(rows[5])
        join=Joiner(tmp_path,rows,pause=0,timeout=.6)
        await join.batch(page)
        assert not events and not load_web_chats(tmp_path/"bindings.json")
        assert join.stopped["vk"]=="limited"
    simulate(scenario)


def test_slow_free_invite_and_paid_word_without_price(tmp_path):
    async def scenario(page,pages,events):
        first,second=row(),row(2)
        pages[invitation_url(first)]=invite(first,info="Платный чат")
        pages[invitation_url(second)]=(
            '<div class="ChatInvitePanel"></div><script>setTimeout(()=>{'
            'document.querySelector(".ChatInvitePanel").outerHTML='+
            json.dumps(invite(second,info="Бесплатный чат"))+'},440)</script>')
        pages[address(second)]=group(second)
        join=Joiner(tmp_path,[first,second],pause=0,timeout=2)
        await join.batch(page)
        assert events==["123"]
        assert join.state[first["key"]]["status"]=="review"
        assert join.state[second["key"]]["status"]=="connected"
    simulate(scenario)


def test_pending_not_double_clicked_then_attached(tmp_path):
    async def scenario(page,pages,events):
        r=row()
        pages[invitation_url(r)]=invite(r,label="Подать заявку",custom="this.textContent='Отменить заявку'")
        join=Joiner(tmp_path,[r],pause=0,timeout=.9)
        await join.batch(page)
        assert events==["123"] and not load_web_chats(tmp_path/"bindings.json")
        assert join.state[r['key']]['status']=='pending'
        join=Joiner(tmp_path,[r],pause=0,timeout=.9)
        await join.batch(page)
        assert events==["123"]
        pages[invitation_url(r)]=address(r)
        pages[address(r)]=group(r)
        await join.batch(page,only_check=True,now=10**11)
        assert len(load_web_chats(tmp_path/"bindings.json"))==1
        assert events==["123"]
    simulate(scenario)


def test_start_without_bot_reaches_reader(tmp_path):
    async def scenario(page,pages,events):
        rows=[row(),row(2,"max")]
        for r in rows:
            pages[invitation_url(r)]=invite(r)
            pages[address(r)]=group(r)
        @asynccontextmanager
        async def local(*args,**kwargs):
            yield page.context
        async def one_cycle(folder,scan,interval,**kwargs):
            scan.pause=0
            scan.settle=0
            kwargs["join"].pause=0
            data=await scan.cycle(page,**kwargs)
            assert data['max']['read']==data['vk']['read']==1
            assert scan.radar.pending()==1
            return 0
        with patch("member_radar.catalog_rows",return_value=rows),patch("member_radar.approved_rows",return_value=rows),patch("member_radar.browser_session",local),patch("member_radar.rounds",side_effect=one_cycle) as worker:
            assert await run(tmp_path,{"QUIET":"no"},"--start")==0
            worker.assert_awaited_once()
        assert len(events)==2
    simulate(scenario)


def test_all_saved_invitation_titles_with_no_live_network(tmp_path):
    async def scenario(page,pages,events):
        chosen=approved_rows(bundled_rows())
        for i,entry in enumerate(chosen,1):
            # Фиктивные адреса и штатная разметка приглашений. Нет переходов к реальным ссылкам.
            entry["url"]=row(i,entry["platform"])["url"]
            template=dict(row(i,entry["platform"]),name=entry.get("invite_title",entry["name"]))
            pages[invitation_url(entry)]=invite(template)
            pages[address(template)]=group(template)
        join=Joiner(tmp_path,chosen,pause=0,timeout=1.5)
        await join.batch(page)
        assert len(events)==len(chosen)
        assert len(load_web_chats(tmp_path/"bindings.json"))==len(chosen)
        assert set(s["status"] for s in join.state.values())=={"connected"}
    simulate(scenario)


def test_ignored_when_channel_terms_or_captcha(tmp_path):
    async def scenario(page,pages,events):
        rows=[row(i,"max") for i in range(1,5)]
        pages[invitation_url(rows[0])]=invite(rows[0],info="Вы будете подписаны на канал")
        pages[invitation_url(rows[1])]=invite(rows[1],info="Вход за 500 ₽")
        pages[invitation_url(rows[2])]='<title>Captcha</title>'+invite(rows[2])
        pages[invitation_url(rows[3])]=invite(rows[3])
        join=Joiner(tmp_path,rows,pause=0,timeout=.9)
        await join.batch(page)
        assert not events and join.stopped=={"max":"challenge"}
    simulate(scenario)
