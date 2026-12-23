"""Настройки только для групп, явно привязанных к каталогу радара."""
import asyncio
import re
from playwright.async_api import Error as BrowserError
from catalog import group_address
from web_chats import chat_address


async def same_group(page, chat):
    if (not chat.catalog_id or not group_address(chat.platform, chat.url)
            or chat_address(chat.platform, page.url) != chat.url):
        return False
    feed=chat.feed
    if chat.platform=="max" and feed==".openedChat .history .scrollListContent--bottom":
        feed+=", .openedChat .history .windowChatScrollListContent"
    return await page.evaluate("""({heading,feed,name})=>{
        const title=document.querySelectorAll(heading), history=document.querySelectorAll(feed);
        return title.length===1 && history.length===1 && title[0].getClientRects().length>0 &&
           history[0].getClientRects().length>0 &&
           title[0].innerText.trim().replace(/\\s+/g,' ')===name
    }""",dict(heading=chat.heading,feed=feed,name=chat.name))


async def reveal_row(page, row):
    area = page.locator('.scrollListScrollable:visible').filter(
        has=page.locator('.scrollListContent--top button.cell'))
    if await area.count() != 1:
        return
    for _ in range(12):
        if await row.count():
            return
        moved = await area.evaluate("""el=>{
            const y=el.scrollTop;
            el.scrollBy(0,el.clientHeight*.85);
            return el.scrollTop!==y
        }""")
        if not moved:
            return
        await asyncio.sleep(.35)


async def selected_row(page, chat):
    row = page.locator('.scrollListContent--top button.cell--selected:visible')
    if await row.count() == 0:
        archive = page.locator('button.cell:visible').filter(has=page.get_by_text("Архив", exact=True))
        await reveal_row(page,row)
        if await row.count()==0 and await archive.count()==0:
            area = page.locator('.scrollListScrollable:visible').filter(has=page.locator('.scrollListContent--top button.cell'))
            if await area.count()==1:
                await area.evaluate("el=>el.scrollTo(0,0)")
                await asyncio.sleep(.4)
        if await row.count()==0 and await archive.count()==1:
            await archive.click(timeout=2000)
            await asyncio.sleep(1.1)
            await reveal_row(page,row)
    if await row.count() != 1:
        return None
    title = row.locator('.title')
    if await title.count() != 1 or ' '.join((await title.inner_text()).split()) != chat.name:
        return None
    return row


async def quiet_chat(page, chat):
    """Идемпотентная проверка по обратным пунктам меню, без переключения вслепую."""
    vk = chat.platform == 'vk'
    archive = 'Архивировать' if vk else 'Добавить в архив'
    undo = 'Вернуть из архива' if vk else 'Вернуть в список чатов'
    mute_labels = ('Отключить уведомления', 'Выключить уведомления')
    items = page.locator(('.ConvoMainActionsMenu ' if vk else '')+'button[role=menuitem]:visible')
    opened = False
    try:
        for attempt in range(3):
            if not await same_group(page, chat) or await items.count():
                return False
            if vk:
                more = page.locator('.ConvoHeader button[aria-label="Еще"],.ConvoHeader button[title="Еще"]')
                if await more.count() != 1:
                    return False
                await more.click(timeout=3000)
            else:
                row = await selected_row(page, chat)
                if row is None or not await same_group(page, chat):
                    return False
                await row.scroll_into_view_if_needed(timeout=2500)
                await asyncio.sleep(.42)
                if await selected_row(page,chat) is None or not await same_group(page,chat):
                    return False
                await row.click(button='right', timeout=3000)
            opened = True
            await items.first.wait_for(timeout=2400)
            labels = [s.strip() for s in await items.all_inner_texts()]
            mute = next((name for name in mute_labels if name in labels), None)
            if (labels.count(archive)+labels.count(undo)!=1 or
                sum(labels.count(s) for s in mute_labels)+labels.count('Включить уведомления')!=1):
                return False
            if mute not in labels and undo in labels:
                return True
            action = mute if mute in labels else archive
            target = items.filter(has_text=re.compile(r'^\s*'+re.escape(action)+r'\s*$'))
            if await target.count()!=1 or not await same_group(page,chat):
                return False
            if not vk and await selected_row(page,chat) is None:
                return False
            await target.click(timeout=2300)
            opened = False
            await asyncio.sleep(.65)
            if action == mute:
                forever = page.locator('button[role=menuitem]:visible, .popover button:visible, [role=dialog] button:visible, .modal button:visible').filter(
                    has_text=re.compile(r'^\s*Навсегда\s*$'))
                if await forever.count()==1 and await same_group(page,chat):
                    await forever.click(timeout=2000)
                    await asyncio.sleep(.55)
            elif not vk:
                await asyncio.sleep(.55)
        return False
    except BrowserError:
        return False
    finally:
        if opened and not page.is_closed():
            try:
                if vk and await items.count() and await same_group(page,chat):
                    await more.click(timeout=1400)
                else:
                    await page.keyboard.press('Escape')
            except BrowserError:
                pass
