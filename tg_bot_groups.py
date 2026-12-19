"""Новые сообщения групп Telegram из того же потока Bot API, что и личное меню."""
from aiogram import Dispatcher, F
from aiogram.types import Message

from social import SocialMessage, Source


def register_groups(dispatcher: Dispatcher, accept, *, allowed: set[int] | None = None):
    """None разрешает все группы выделенного бота, пустой набор выключает чтение."""
    @dispatcher.message(F.chat.type.in_({"group", "supergroup"}))
    async def receive(message: Message):
        chat = message.chat
        if allowed is not None and chat.id not in allowed:
            return
        author = message.from_user
        if (not author or author.is_bot or message.sender_chat or message.via_bot
                or message.forward_origin or message.forward_date or message.is_automatic_forward
                or message.message_id <= 0):
            return
        text = (message.text or message.caption or "").strip()
        if not text or text.startswith("/"):
            return
        source = Source("telegram", str(chat.id), chat.title or str(chat.id))
        contact = f"https://t.me/{author.username}" if author.username else None
        item = SocialMessage(str(message.message_id), text, message.get_url(include_thread_id=True), contact)
        await accept(source, item, chat.username)
