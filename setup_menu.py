"""Приветствие и меню настроек владельца."""
import asyncio
from dataclasses import replace
from html import escape
import logging
from pathlib import Path

from aiogram import Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup

from niches import COUNTRIES, SUBJECTS, Preferences
from store import load_preferences, save_preferences


COUNTRY_OPTIONS = {**COUNTRIES, "unknown": ("Страна не указана", "")}
PLATFORMS = {"telegram": "Telegram", "vk": "ВК", "max": "MAX"}
SAMPLE_TEXT = "Ищу репетитора по математике для 8 класса. Занятия онлайн дважды в неделю."


def home_button(label, action):
    return InlineKeyboardButton(text=label, callback_data=f"home:{action}")


def menu_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[[home_button("‹ Главное меню", "menu")]])


def welcome_card():
    return dict(
        photo=FSInputFile(Path(__file__).with_name("assets") / "welcome.png"),
        caption="Получайте запросы учеников и родителей по вашим предметам.\n\n"
                "<b>Настройте поиск</b> по предметам, странам и формату занятий.",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [home_button("Предметы", "subjects"), home_button("Страны и формат", "countries")],
            [home_button("Мои настройки", "profile"), home_button("Источники", "sources")],
            [home_button("Как это работает", "help"), home_button("Пример заявки", "sample")],
        ]),
    )


def render(profile, step):
    def button(label, action):
        return InlineKeyboardButton(text=label, callback_data=f"radar:{step}:{action}")

    subjects = step == "subjects"
    options = SUBJECTS if subjects else COUNTRY_OPTIONS
    selected = profile.subjects if subjects else profile.countries
    title = ("<b>Предметы</b> <i>· 1 из 2</i>\n\n"
             "Выберите предметы, по которым хотите получать заявки. Можно отметить несколько."
             if subjects else "<b>Страны и формат</b> <i>· 2 из 2</i>\n\n"
             "Выберите страны учеников. Если в заявке страна не указана, радар проверит страну чата.")
    all_label = "Все предметы" if subjects else "Все страны"
    rows = [[button(("✓ " if not selected else "") + all_label, "all")]]
    buttons = [button(("✓ " if key in selected else "") + label, key)
               for key, (label, _) in options.items()]
    rows.extend(buttons[i:i+2] for i in range(0, len(buttons), 2))
    if subjects:
        rows.append([home_button("‹ Главное меню", "menu"), button("Дальше ›", "next")])
    else:
        title += ("\n\n<b>Формат</b>\n"
                  "Радар ищет онлайн-занятия. Можно добавить заявки без указанного формата.")
        rows.append([button(("✓ " if profile.allow_unknown_format else "☐ ") + "Включать без формата", "format")])
        rows.append([button("‹ Предметы", "back"), button("Сохранить", "save")])
    return title, InlineKeyboardMarkup(inline_keyboard=rows)


def summary(profile, *, title="Настройки сохранены"):
    def labels(keys, options, default):
        return ", ".join(label for key, (label, _) in options.items() if key in keys) or default
    mode = "онлайн и без указанного формата" if profile.allow_unknown_format else "только онлайн"
    return (f"<b>{title}</b>\n\n<b>Предметы</b> · {labels(profile.subjects, SUBJECTS, 'все')}\n"
            f"<b>Страны</b> · {labels(profile.countries, COUNTRY_OPTIONS, 'все')}\n"
            f"<b>Формат</b> · {mode}")


def lead_card(text, platform, source, origin=None, contact=None, *, example=False, chat_link=False, initial=False):
    title = "Пример заявки" if example else ("Из первого обхода" if initial else "Новая заявка")
    label = "Заказы" if platform=="sites" else PLATFORMS[platform]
    body = f"<b>{title}</b>\n{label} · {escape(source)}\n\n{escape(text[:600])}"
    if platform=="sites":
        body+="\n\n<i>Отклик на сайте. Может потребоваться регистрация или оплата.</i>"
    if example:
        body += "\n\n<i>Это демонстрация. Реальные заявки приходят сюда.</i>"
        return body, menu_keyboard()
    links = []
    if origin:
        label = ("Открыть заказы" if "rulesay.com/" in origin else "Открыть заказ") if platform=="sites" else ("Открыть чат" if chat_link else "Открыть сообщение")
        links.append(InlineKeyboardButton(text=label, url=origin))
    if contact:
        label = "Профиль автора" if platform == "vk" else "Написать автору"
        links.append(InlineKeyboardButton(text=label, url=contact))
    return body, InlineKeyboardMarkup(inline_keyboard=[links]) if links else None


def info_panel(action, saved, source_counts, source_status=None):
    if action == "profile":
        text = (summary(saved, title="Мои настройки") if saved else
                "<b>Мои настройки</b>\n\nФильтры ещё не сохранены. Выберите предметы и страны, чтобы получать заявки.")
        return text, InlineKeyboardMarkup(inline_keyboard=[
            [home_button("‹ Главное меню", "menu"), home_button("Изменить фильтры", "subjects")],
        ])
    if action == "sources":
        def display(key):
            count = source_counts.get(key)
            if count is None:
                return "проверьте конфигурацию"
            result = f"<b>{count}</b>"
            if (key != "telegram" or source_counts.get("member")) and count and source_status is not None:
                states = [value for chat, value in source_status.items() if chat.startswith(key + ":")]
                readable=states.count("доступен")+states.count("пусто")
                result += f" · читается {readable}"
                if "пусто" in states:
                    result += f" (из них пусто {states.count('пусто')})"
                if "ошибка" in states:
                    result += f", ошибок {states.count('ошибка')}"
                if count > len(states):
                    result += f", без проверки {count - len(states)}"
            return result

        if source_counts.get("member"):
            counts = "\n".join(f"{PLATFORMS[key]} · {display(key)}" for key in ("telegram","vk","max"))
            if source_counts.get("sites"):
                counts+="\nСтраницы заказов · "+display("sites")
            if callable(source_counts.get("daily")):
                results=source_counts["daily"]()
                new=sum(item["new"] for item in results.values())
                sent=sum(item["delivered"] for item in results.values())
                by_source=" · ".join(f"{label} {results.get(key,{}).get('new',0)}"
                                      for key,label in {**PLATFORMS,"sites":"Сайты"}.items()
                                      if key in results or source_counts.get(key))
                counts+=f"\n\n<b>Новых за 24 ч · {new}</b>, отправлено {sent}"
                if by_source:
                    counts+="\n"+by_source
                counts+="\nБез истории первого обхода и повторов."
            if source_counts.get("telegram_error"):
                counts+="\nЧтение Telegram остановлено. Проверьте вход."
            best = sorted(source_counts.get("activity", [])+source_counts.get("tg_activity",[]),
                          key=lambda r:(-r["leads"],-r["new"]))[:5]
            ranking = ("\n\n<b>За 7 дней · заявки / новые тексты</b>\n"+
                       "\n".join(f"{escape(r['name'][:55])} · {r['leads']} / {r['new']}" for r in best)
                       + "\nПервый снимок истории не учитывается.") if best else ""
            return (f"<b>Источники</b>\n\n{counts}\n\n"
                    "Telegram показывает размер списка, ВК и MAX — подключённые беседы. "
                    "В Telegram «пусто» означает, что новых текстов нет. На сайтах считаются страницы заказов."+ranking,
                    menu_keyboard())
        counts = "\n".join(f"{label} · {display(key)}" for key, label in PLATFORMS.items())
        if source_counts.get("bot_only"):
            return (f"<b>Источники</b>\n\n{counts}\n\n"
                    "ВК и MAX · группы ботов и результат последнего чтения.\n"
                    "Telegram · группы, откуда с запуска пришли сообщения участников.\n\n"
                    "Личные аккаунты не используются.", menu_keyboard())
        text = (f"<b>Источники</b>\n\n{counts}\n\n"
                "Числа у площадок показывают, сколько источников указано в настройках.\n\n"
                "Поиск по каталогу на ПК — <code>radar.bat</code>\n"
                "Добавить вручную — <code>run.bat --connect</code>\n"
                "Проверить доступ — <code>run.bat --check</code>.")
        return text, menu_keyboard()
    if action == "help":
        return ("<b>Как это работает</b>\n\n"
                "Радар ищет запросы на репетиторов в подключённых чатах. "
                "Выберите предметы, страны и формат. Подходящие заявки придут сюда.\n\n"
                "Из карточки можно открыть оригинал или написать автору, если площадка даёт ссылку.",
                menu_keyboard())
    return lead_card(SAMPLE_TEXT, "telegram", "Учебный чат", example=True)


async def acknowledge(query, text=None):
    try:
        await query.bot(query.answer(text), request_timeout=3)
    except TelegramBadRequest as exc:
        if "query is too old" not in exc.message and "query id is invalid" not in exc.message.lower():
            raise
    except (TelegramNetworkError, TelegramRetryAfter):
        # Это короткоживущее подтверждение лишь снимает индикатор на кнопке.
        logging.info("Telegram не подтвердил нажатие вовремя")


async def edit_menu(message, text, keyboard=None):
    # При потере ответа повторяем ту же правку, включая набор галочек.
    while True:
        try:
            await message.edit_text(text, reply_markup=keyboard, parse_mode=ParseMode.HTML)
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in exc.message.lower():
                return
            raise
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after)
        except TelegramNetworkError:
            logging.warning("Нет связи с Telegram при обновлении меню, повтор через 2 секунды")
            await asyncio.sleep(2)


def setup_dispatcher(db, owner, lock, ready=None, *, allowed_ids=(), source_counts=None, source_status=None):
    dispatcher = Dispatcher()
    allowed = {owner, *allowed_ids}
    drafts = {}

    @dispatcher.message(Command("start", "menu"), F.chat.type == "private", F.from_user.id.in_(allowed))
    async def start(message):
        await message.answer_photo(**welcome_card())

    async def open_step(message, user, step):
        saved = load_preferences(db, user) or Preferences()
        title, keyboard = render(saved, step)
        reply = await message.answer(title, reply_markup=keyboard, parse_mode=ParseMode.HTML)
        drafts[user] = (saved, step, reply.message_id)

    @dispatcher.message(Command("settings"), F.chat.type == "private", F.from_user.id.in_(allowed))
    async def open_settings(message):
        await open_step(message, message.from_user.id, "subjects")

    @dispatcher.callback_query(F.data.startswith("home:"), F.from_user.id.in_(allowed))
    async def home(query):
        user = query.from_user.id
        if not query.message or query.message.chat.type != "private" or query.message.chat.id != user:
            return
        await acknowledge(query)
        action = query.data.partition(":")[2]
        if action in {"subjects", "countries"}:
            await open_step(query.message, user, action)
        elif action == "menu":
            await query.message.answer_photo(**welcome_card())
        elif action in {"profile", "sources", "help", "sample"}:
            saved = load_preferences(db, user) if action == "profile" else None
            text, keyboard = info_panel(action, saved, source_counts or {}, source_status)
            await query.message.answer(text, reply_markup=keyboard, parse_mode=ParseMode.HTML)

    @dispatcher.callback_query(F.data.startswith("radar:"), F.from_user.id.in_(allowed))
    async def select(query):
        user = query.from_user.id
        draft = drafts.get(user)
        if (not draft or not query.message or query.message.chat.type != "private"
                or query.message.chat.id != user or query.message.message_id != draft[2]):
            await acknowledge(query, "Откройте настройки заново через /menu.")
            return
        profile, step, message_id = draft
        _, from_step, action = query.data.split(":", 2)
        if from_step != step:
            await acknowledge(query)
            return
        next_step, next_profile = step, profile
        if step == "countries" and action == "save":
            async with lock:
                save_preferences(db, user, profile)
            try:
                await edit_menu(query.message, summary(profile), menu_keyboard())
                drafts.pop(user, None)
                await acknowledge(query, "Сохранено")
            finally:
                if user == owner and ready is not None:
                    ready.set()
            return
        if step == "subjects" and action == "next":
            next_step = "countries"
        elif step == "countries" and action == "back":
            next_step = "subjects"
        elif step == "countries" and action == "format":
            next_profile = replace(profile, allow_unknown_format=not profile.allow_unknown_format)
        else:
            options = SUBJECTS if step == "subjects" else COUNTRY_OPTIONS
            selected = getattr(profile, step)
            if action == "all" and selected:
                selected = frozenset()
            elif action in options:
                selected = selected.symmetric_difference({action})
            else:
                await acknowledge(query)
                return
            next_profile = replace(profile, **{step: selected})
        title, keyboard = render(next_profile, next_step)
        await edit_menu(query.message, title, keyboard)
        drafts[user] = (next_profile, next_step, message_id)
        await acknowledge(query)

    return dispatcher
