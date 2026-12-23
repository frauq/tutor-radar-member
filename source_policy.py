"""Проверка назначения беседы. Текст запроса родителя проверяется отдельно."""
import re
import unicodedata
from datetime import datetime, timezone
from niches import SUBJECT,normalize_text

EXCLUDE=re.compile(
    r"\b(?:мам(?:а|ы|у|е|оч\w*|ул\w*|ск\w*|к[аи]|ыи\w*|аш\w*)?|пап(?:ы|а|очки)|родител\w*|"
    r"многодет\w*|декрет\w*|детсад\w*|детск\w+ сад\w*|школьн\w+ чат|семейн\w+ (?:обучен|образован)\w*|"
    r"жкх?|жилищн\w*|тсж|снт|жск|мкд|жильц\w*|жител\w*|собственник\w*|микрорайон\w*|"
    r"мкр\w*|сосед\w*|подъезд\w*|квартир\w*|коммунал\w*|управляющ\w+ компани\w*|новострой\w*|"
    r"район\w*|городск\w+ чат\w*|чат (?:дом\w*|района|города|класс[аов]*)|все обо всем|"
    r"болтал\w*|флуд\w*|барахол\w*|куплю|продам|отдам|услуги района|знакомств\w*|ваканси\w*|"
    r"готов\w+ ответ\w*|слив\w* (?:[ео]гэ|ответ\w*)|ответы (?:на |по )?[ео]гэ|[ео]гэ ответы(?! на вопрос)|"
    r"(?:купить|куплю|продам|забрать|бесплатные) (?:ответы|вип)|закрытая группа|домов\w+ чат|"
    r"гдз|казино|крипт\w*|ставки|заработ\w*|"
    r"розыгрыш\w*|покупк\w+ (?:лид\w*|заяв\w*)|продаж\w+ (?:лид\w*|заяв\w*)|инвестиц\w*)\b"
    r"|18\+|(?:^|\W)(?:ж[.\s-]*к[.\s-]*х|ж[.\s-]*к|т[.\s-]*с[.\s-]*ж)(?:$|\W|\d)"
    r"|\b(?:moms?|mommies|mothers|parents|mama|мамочки|мамы|мамский)(?=\d|[а-яё]|\b)")
TUTOR=re.compile(r"\b(?:репетитор\w*|репет\w*|репетера|repet\w*|tutors?|tutoring|ищу (?:учител|преподавател|педагог)\w*|"
                 r"индивидуальн\w+ занят\w*|частн\w+ (?:урок|преподавател)\w*)\b")
EXAM=re.compile(r"\b(?:к?[ео]гэ|гиа|впр|цт|дви|олимпиад\w*|физмат\w*|физтех\w*|началка|химбиогео|"
                r"олмат|профиматика|школково|фоксфорд|егэ\d{2,4}|огэ\d{2,4}|"
                r"математик\w*|учим (?:английский|русский)|экзамен\w*|иняз|языков\w+ курс\w*)\b")
EXCHANGE=re.compile(r"\b(?:обмен\w* (?:учениками|заявками|занятиями)|переда\w* ученик\w*)\b")

def normal_title(text):
    return " ".join("".join(c if c.isalnum() or c=="+" else " "
                            for c in normalize_text(text) if unicodedata.category(c)!="Cf").split())

def excluded_title(text):
    return bool(EXCLUDE.search(normal_title(text)))


def stale_message(message):
    """Старые публикации в редко обновляемых группах пропускаем с продвижением позиции."""
    stamp=getattr(message,"date",None)
    if not isinstance(stamp,datetime):
        return False
    if stamp.tzinfo is None:
        stamp=stamp.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc)-stamp).total_seconds()>48*3600

def topic_for(text):
    title=normal_title(text)
    if not title or EXCLUDE.search(title):
        return None
    if EXCHANGE.search(title):
        return "exchange"
    if TUTOR.search(title):
        return "tutoring"
    if EXAM.search(title) or SUBJECT.search(title):
        return "exam"
    return None
