"""Проверка двух обходов в Chromium с изолированной локальной разметкой групп."""
import asyncio
from contextlib import closing
from pathlib import Path
import sys
import tempfile

from bot_api import Radar
from catalog import catalog_rows
from member_radar import MemberScan, single_tab
from niches import Preferences
from setup_menu import setup_dispatcher
from store import открыть, save_preferences
from web_chats import WebChat, browser_session

VK_FEED=".ConvoMain .ConvoHistory__flow"
MAX_FEED=".openedChat .history .scrollListContent--bottom"


def fixture(i,*,vk_count=19):
    name=f"Класс {i}"
    platform="vk" if i<=vk_count else "max"
    lead=f"Ищу репетитора по математике онлайн для седьмого класса. Группа {i}."
    messages=["Ищу репетитора по физике онлайн." if j%7==0 else
              "Я репетитор по математике, набираю учеников онлайн." if j%10==0 else
              f"Кто подскажет, когда начинаются каникулы и какие задания нам дали? Вопрос {j}."
              for j in range(99)]+[lead]
    if platform=="vk":
        chat=WebChat("vk",f"https://vk.ru/im/convo/{2000000000+i}",name,
                     ".ConvoHeader .ConvoTitle__title",VK_FEED,
                     ".ConvoHistory__messageBlock .ConvoMessage__text > .MessageText","ru",f"{i:016x}")
        text="".join(f'<div class="ConvoHistory__messageBlock"><div class="ConvoMessage__text">'
                     f'<div class="MessageText">{t}</div></div></div>' for t in messages)
        body=(f'<section class="ConvoMain"><header class="ConvoHeader"><span class="ConvoTitle__title">{name}</span>'
              f'</header><div class="ConvoHistory__flow">{text}</div></section>')
    else:
        chat=WebChat("max",f"https://web.max.ru/-{i}",name,
                     ".openedChat .headerWrapper .title .name .text",MAX_FEED,
                     '.messageWrapper .bordersWrapper[class*="--left"] .bubbleContent > span.text',"ru",f"{i:016x}")
        text="".join(f'<div class="messageWrapper"><div class="bordersWrapper bordersWrapper--left">'
                     f'<div class="bubbleContent"><span class="text">{t}</span></div></div></div>' for t in messages)
        body=(f'<div class="openedChat"><header class="headerWrapper"><h3 class="title">'
              f'<span class="name"><span class="text">{name}</span></span></h3>'
              f'<div class="subtitle">350 участников</div></header>'
              f'<div class="history"><div class="scrollListContent--bottom">{text}</div></div></div>')
    return chat,body


async def bench(root, *, paced=False):
    folder=Path(__file__).resolve().parent
    links=catalog_rows(folder)+catalog_rows(folder/"more")
    vk=sum(r["platform"]=="vk" for r in links)
    total=len(links)
    pairs=[fixture(i,vk_count=vk) for i in range(1,total+1)]
    groups=[g for g,_ in pairs]
    html={c.url:body for c,body in pairs}
    delivered=[]
    async def sink(owner,body,**opts):
        assert owner==1 and "математике" in body
        delivered.append(body)
    with closing(открыть(root/"leads.sqlite3")) as db:
        save_preferences(db,1,Preferences({"math"},{"ru"}))
        radar=Radar(db,1,{})
        menu=setup_dispatcher(db,1,asyncio.Lock(),source_counts=radar.counts,source_status=radar.status)
        scan=MemberScan(groups,radar) if paced else MemberScan(groups,radar,pause=0,settle=0)
        for iteration in ((1,) if paced else (1,2)):
            events=[]
            async with browser_session(root,background=True) as ctx:
                async def reply(route):
                    body=html.get(route.request.url)
                    if not body:
                        return await route.abort()
                    events.append(len(ctx.pages))
                    await route.fulfill(body=body,content_type='text/html;charset=utf-8')
                await ctx.route("**/*",reply)
                page=await single_tab(ctx)
                stats=await scan.cycle(page)
                assert stats["vk"]["read"]==vk and stats["max"]["read"]==total-vk
                assert stats["vk"]["texts"]+stats["max"]["texts"]==100*total
                assert len(events)==total and max(events)==1
                n=radar.pending()
                assert n==(total if iteration==1 else 0)
                assert sum(r["history"] for r in radar.daily().values())==total
                assert sum(r["new"] for r in radar.daily().values())==0
                while await radar.send_one(sink):
                    pass
                print(f"cycle={iteration}, tabs={max(events)}, groups={total}, texts={100*total}, selected={n}, "
                      f"seconds={stats['seconds']}",flush=True)
        assert len(set(delivered))==len(delivered)==total
        print("Offline HTML fixture. No live accounts or message delivery.",flush=True)


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as temp:
        asyncio.run(bench(Path(temp),paced="--paced" in sys.argv))
