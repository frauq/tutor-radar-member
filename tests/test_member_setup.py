"""Настройка в одной вкладке. Все страницы локальные, без учётных записей."""
import asyncio

from playwright.async_api import async_playwright

from member_setup import setup
from web_chats import START, load_web_chats

VK = dict(key="a"*16, name="Математика", platform="vk", country="ru",
          url="https://vk.me/join/abcdefghijklmnop", invite_title="Учим математику")
MAX = dict(key="b"*16, name="Учимся решать ЕГЭ", platform="max", country="ru",
           url="https://max.ru/join/abcdefghijklmnop")
VK_CHAT = "https://vk.ru/im/convo/2000000055"
MAX_CHAT = "https://web.max.ru/-4242"
VK_HTML = """
<div class="ConvoMain">
<div class="ConvoHeader"><span class="ConvoTitle__title">Учим математику</span></div>
<div class="ConvoHistory__flow"><div class="ConvoHistory__messageBlock">
<div class="ConvoMessageWithoutBubble__text"><div class="MessageText">Текст ученика</div></div>
</div></div></div>
"""
MAX_HTML = """
<div class="openedChat"><div class="headerWrapper">
<h3 class="title"><span class="name"><span class="text">Учимся решать ЕГЭ</span></span></h3>
<div class="subtitle">240 участников</div></div>
<div class="history"><div class="scrollListContent--bottom">Событие</div></div></div>
"""


def fixture(scenario):
    async def offline():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                context = await browser.new_context()
                pages = {VK_CHAT:VK_HTML, MAX_CHAT:MAX_HTML}
                visits = []

                async def route(req):
                    url = req.request.url
                    visits.append(url)
                    status = 429 if url.endswith("/ratelimited123456") else 200
                    await req.fulfill(content_type="text/html; charset=utf-8",status=status,
                                      body=pages.get(url,'<button>Присоединиться</button>'))

                await context.route("**/*",route)
                page = await context.new_page()
                await scenario(page,pages,visits)
                assert len(context.pages) == 1
            finally:
                await browser.close()
    asyncio.run(offline())


def test_group_date_and_new_max_feed_are_bound_to_visible_messages():
    from member_setup import _confirmed
    from web_chats import WebChatReader
    async def scenario(page,pages,visits):
        message='<div class="messageWrapper"><div class="bordersWrapper bordersWrapper--left"><div class="bubbleContent"><span class="text">Текст</span></div></div></div>'
        pages[MAX_CHAT]=MAX_HTML.replace("scrollListContent--bottom","windowChatScrollListContent").replace(
            "Событие", message+'<div class="capsuleSeparator">Вчера</div>'+message+
            '<div class="capsuleSeparator">Сегодня</div>'+message.replace('--left','--right')+message)
        await page.goto(MAX_CHAT)
        chat=await _confirmed(page,MAX,[MAX["name"]])
        assert chat
        reader=WebChatReader(page.context,[chat])
        batch=await reader._extract(page,chat)
        assert batch["texts"]==["Текст"]*3 and batch["dates"]==["","Вчера","Сегодня"]
        pages[MAX_CHAT]=MAX_HTML.replace("Событие",message)
        await page.reload()
        assert (await reader._extract(page,chat))["texts"]==["Текст"]
        pages[VK_CHAT]=VK_HTML.replace('<div class="ConvoHistory__messageBlock">','<div class="ConvoHistory__dateStack"><div class="StickyDateSeparator"><span class="DateSeparator">22 декабря</span></div><div class="ConvoHistory__messageBlock">')+'</div>'
        await page.goto(VK_CHAT)
        vk=await _confirmed(page,VK,[VK["invite_title"]])
        assert (await reader._extract(page,vk))["dates"]==["22 декабря"]
    fixture(scenario)


def test_each_confirmed_group_saved_immediately_and_resumable(tmp_path):
    path = tmp_path / "groups.json"

    async def scenario(page,pages,visits):
        pages[VK_CHAT+"?entrypoint=link&rp=x"] = VK_HTML
        steps = iter(["",VK_CHAT+"?entrypoint=link&rp=x","q"])
        async def first(prompt):
            cmd = next(steps)
            if cmd.startswith("https:"):
                await page.goto(cmd)
                return ""
            if cmd == "q":
                assert [chat.url for chat in load_web_chats(path)] == [VK_CHAT]
            return cmd
        assert await setup(page,[VK,MAX],path,ask=first) == 0
        assert "Текст ученика" not in path.read_text("utf8")
        visits.clear()
        retry = iter(["","r",MAX_CHAT])
        async def second(prompt):
            cmd = next(retry)
            if cmd.startswith("https:"):
                await page.goto(cmd)
                return ""
            return cmd
        assert await setup(page,[VK,MAX],path,ask=second) == 0
        assert START["vk"] not in visits and VK["url"] not in visits
        assert visits.count("https://web.max.ru/join/abcdefghijklmnop") == 2
        assert [c.catalog_id for c in load_web_chats(path)] == [VK["key"],MAX["key"]]
        visits.clear()
        assert await setup(page,[VK,MAX],path,ask=lambda _:1/0) == 0
        assert not visits
    fixture(scenario)


def test_refuse_private_chat_changed_title_or_invitation(tmp_path):
    path = tmp_path / "groups.json"

    async def scenario(page,pages,visits):
        private = "https://web.max.ru/1234"
        wrong = "https://web.max.ru/-4567"
        dialog = "https://web.max.ru/-6789"
        pages[private] = MAX_HTML
        pages[wrong] = MAX_HTML.replace("Учимся решать ЕГЭ","Хобби")
        pages[dialog] = MAX_HTML.replace("240 участников","в сети")
        invite = "https://web.max.ru/join/abcdefghijklmnop"
        pages[invite] = '<button onclick="window.accepted=true">Присоединиться</button>'
        steps = iter(["","",private,wrong,dialog,"s"])

        async def ask(prompt):
            cmd = next(steps)
            if cmd.startswith("https:"):
                assert not path.exists()
                if page.url == invite:
                    assert not await page.evaluate("window.accepted")
                await page.goto(cmd)
                return ""
            return cmd

        assert await setup(page,[MAX],path,ask=ask) == 2
        assert not path.exists()
    fixture(scenario)


def test_duplicate_binding_and_rate_limit(tmp_path):
    path = tmp_path / "groups.json"

    async def scenario(page,pages,visits):
        duplicate = dict(VK,key='c'*16,url='https://vk.me/join/fghijklmnopqrstuv')
        limit = dict(VK,key='d'*16,url='https://vk.me/join/ratelimited123456')
        last = dict(VK,key='e'*16,url='https://vk.me/join/endinvite12345678')
        steps = iter(["",VK_CHAT,VK_CHAT])
        async def ask(prompt):
            cmd = next(steps)
            if cmd:
                await page.goto(cmd)
            return ""
        assert await setup(page,[VK,duplicate,limit,last],path,ask=ask) == 0
        assert limit['url'] in visits and last['url'] not in visits
        assert [chat.url for chat in load_web_chats(path)] == [VK_CHAT]
    fixture(scenario)


def test_skip_service_and_cancel_cleanly(tmp_path):
    path = tmp_path / "groups.json"

    async def scenario(page,pages,visits):
        steps=iter(["s","q"])
        assert await setup(page,[VK,MAX],path,ask=lambda _:next(steps)) == 2
        assert visits == [START["vk"],START["max"]]
        assert not path.exists()
    fixture(scenario)


def test_equivalent_vk_address_is_a_duplicate(tmp_path):
    path = tmp_path / "groups.json"

    async def scenario(page,pages,visits):
        alt = "https://vk.com/im?sel=c55"
        pages[alt] = VK_HTML
        same = dict(VK,key='f'*16,url='https://vk.me/join/samegroup1234567')
        steps = iter(["",VK_CHAT,alt])
        async def ask(prompt):
            cmd = next(steps)
            if cmd:
                await page.goto(cmd)
            return ""
        assert await setup(page,[VK,same],path,ask=ask) == 0
        assert [c.url for c in load_web_chats(path)] == [VK_CHAT]
    fixture(scenario)


def test_captcha_stops_platform_without_automatic_retry(tmp_path):
    path = tmp_path / "groups.json"

    async def scenario(page,pages,visits):
        pages[START["vk"]] = '<h1>Проверяем, что вы не робот</h1>'
        steps = iter(["r","q"])
        assert await setup(page,[VK],path,ask=lambda _:next(steps)) == 2
        assert visits == [START["vk"]]
        assert not path.exists()
    fixture(scenario)
