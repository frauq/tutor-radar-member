"""Предмет, география заявки и формат занятий."""
from dataclasses import dataclass
import json
from pathlib import Path
import re
import unicodedata


_CHAT_CHARS = str.maketrans({"ё": "е", "\u200b": None, "\ufeff": None, "\u00ad": None,
                             "\u2010": "-", "\u2011": "-"})


def normalize_text(text):
    """Единое написание для проверки спроса, формата и выбранных предметов."""
    return unicodedata.normalize("NFKC", text).casefold().translate(_CHAT_CHARS)


SUBJECTS = {
    "math": ("Математика", r"матем\w*|алгебр\w*|геометри\w*|матан\w*|матеш\w*|профмат(?:[аеу]|ом)?"),
    "english": ("Английский", r"англ(?:ийск\w*|[ау])?|инглиш\w*|english|ielts|toefl"),
    "russian": ("Русский язык", r"русск(?:ий|ого|ому|им|ом)|рус\.?\s*яз"),
    "literature": ("Литература", r"литератур\w*|(?<=по )лит-?ре"),
    "physics": ("Физика", r"физик\w*"),
    "cs": ("Информатика", r"информатик\w*|программирован\w*|python|питон\w*|(?<=по )инфе"),
    "chem": ("Химия", r"хими\w*"),
    "bio": ("Биология", r"биолог\w*"),
    "history": ("История", r"истори\w*"),
    "social": ("Обществознание", r"обществознан\w*|обществу|(?<=по )общаге"),
    "geo": ("География", r"географ\w*"),
    "primary": ("Начальная школа", r"начальн\w* (?:школ\w*|класс\w*)|подготовк\w* к школе|первоклассни[кц]\w*"),
    "languages": ("Другие иностранные языки", r"(?:немецк|французск|испанск|итальянск|турецк|сербск|польск|греческ|китайск|корейск|японск|арабск|португальск|узбекск|грузинск)\w*|(?<=по )немец|delf|dalf"),
    "music": ("Музыка и вокал", r"музык\w*|пианино|фортеп(?:иа|ья)но|гитар\w*|вокал\w*|сольфеджио|скрипк[аеуи]|флейт[аеуы]|виолончел[ьи]|арф[аеуы]|гармошк[аеуи]|саксофон\w*|ударны[мех] инструмент\w*|барабан\w*"),
    "speech": ("Логопедия", r"логопед\w*|дисграф\w*|дислекс\w*|постановк\w* звук\w*"),
    "chess": ("Шахматы", r"шахмат\w*"),
    "sat": ("SAT", r"sat"),
}
COUNTRIES = {
    "ru": ("Россия", r"росси[ияю]|рф|москв[аеуы]|санкт-петербург[ае]?|уф[аеы]"),
    "uz": ("Узбекистан", r"узбекистан[ае]?|ташкент[ае]?"),
    "ge": ("Грузия", r"грузи[ияю]|тбилиси|батуми"),
    "ae": ("ОАЭ", r"оаэ|эмират(?:ы|ах|ов)|дуба[йея]"),
    "id": ("Индонезия", r"индонези[ияю]|бали"),
    "kz": ("Казахстан", r"казахстан[ае]?|алматы|астан[аеы]"),
    "by": ("Беларусь", r"беларус[ьи]|минск[ае]?"),
    "am": ("Армения", r"армени[ияю]|ереван[ае]?"),
    "rs": ("Сербия", r"серби[ияю]|белград[ае]?|нови-сад[ае]?"),
}

SUBJECT_PATTERNS = {key: re.compile(rf"\b(?:{pattern})\b")
                    for key, (_, pattern) in SUBJECTS.items()}
RULES = json.loads(Path(__file__).with_name("rules.json").read_text(encoding="utf-8"))
SUBJECT = re.compile(r"\b(?:" + "|".join(p for _, p in SUBJECTS.values()) + r")\b")
_LANG = "(?:" + "|".join(SUBJECTS[k][1] for k in ("english","russian","languages")) + ")"
# «Уроки математики на английском» не являются запросом на урок английского.
INSTRUCTION_LANGUAGE = re.compile(
    rf"\b(?:на(?=\s+(?:\w+ком|англ|рус)\b)|со? знанием|владеющ\w*|(?:котор\w+ |чтобы )?(?:знает|знал[аи]?|владеет|владел[аи]?))"
    rf"\s+(?:хорошо |свободно )?{_LANG}\b(?: язык\w*)?")
ASK = re.compile(RULES["запрос"] + r"|\b(?:кто|есть|посоветовать|посоветует|подскажет)\b")
TEACHING = re.compile(RULES["специалист"] + r"|\b(?:урок|занят|позанима|подтян|подготов|помо[гж]|преподает)")
NOT_ASK = re.compile(r"\b(?:сколько (?:стоит|берет)|есть ли на сайте|у меня есть|у нас есть знаком\w*)\b"
                     r"|^есть .{0,90}, но\b")
QUOTED = re.compile(r'^[ \t]*>[^\n]*|«[^«»]+»|“[^“”]+”|„[^„“]+“|"[^"\n]+"', re.MULTILINE)
SETTLED = re.compile(r"\b(?:уже наш(?:ли|ла|ел)|наш(?:ли|ла|ел) (?:репетитора|учителя|преподавателя)|"
                     r"не нуж(?:ен|на|ны)|уже (?:закрыли|есть)|не актуально|неактуально)\b")


def inquiry_text(text):
    """Не переносим предмет и условия из цитаты или отдельного закрытого запроса."""
    def replace(match):
        body = match[0]
        if body.lstrip().startswith(">") or ASK.search(body):
            return " "
        return body
    text = QUOTED.sub(replace, normalize_text(text))
    if not SETTLED.search(text):
        return text
    clauses = re.split(r"([,.!?;\n])", text)
    closed = {i for i, part in enumerate(clauses) if SETTLED.search(part) and SUBJECT.search(part)}
    if closed:
        # «Репетитора по математике уже нашли, нужен по физике».
        if any(re.search(RULES["специалист"], clauses[i]) for i in closed):
            for i, part in enumerate(clauses):
                if i not in closed and SUBJECT.search(part):
                    clauses[i] = re.sub(r"^(\s*(?:а |теперь )?нужен) (?=по )", r"\1 репетитор ", part)
        remaining = "".join(part for i, part in enumerate(clauses) if i not in closed)
        if ASK.search(remaining) and TEACHING.search(remaining):
            requested = {k for k, p in SUBJECT_PATTERNS.items() if p.search(remaining)}
            for i in closed:
                if not any(SUBJECT_PATTERNS[k].search(clauses[i]) for k in requested):
                    clauses[i] = ""
            return "".join(clauses)
    return text


NEGATED_SUBJECT = re.compile(
    rf"\b(?:не|кроме|исключая|без)\s+(?:по\s+)?{SUBJECT.pattern}(?:\s+язык\w*)?"
    rf"|{SUBJECT.pattern}(?:\s+язык\w*)?\s+(?:(?:уже|больше)\s+)?"
    r"(?:не\s+(?:надо|нуж\w*|интересу\w*|требу\w*|ищ\w*)|наш(?:ла|ли|ел)|есть|закрыт\w*)\b")
BREAK = re.compile(
    r"[;.!?…\n]+|,\s*(?=а по )|(?:,\s*|\s+и\s+)(?=(?:(?:а|но|еще|теперь|сейчас|я|мы)\s+){0,3}"
    r"(?:ищу|ищем|нужен|нужна|требуется|"
    r"посоветуйте|порекомендуйте|репетитор\b|преподаватель\b|учитель\b))")
SUBJECT_LINE = re.compile(
    r"(?:\d{1,2} кл(?:асс\w*)?[, ]+)?(?:(?:предмет\w*|дисциплин\w*)\s*[:—-]?\s*)?(?:по[ -])?#(?: язык\w*)?"
    r"(?:\s*(?:,|/|\bи\b|\bили\b)\s*(?:по[ -])?#(?: язык\w*)?)*")
GOAL_LINE = re.compile(
    r"(?:нужна |цель[ :—-]+)?подготовка к (?:[ео]гэ|впр|мцко|экзамену|дви|олимпиаде) по #(?: языку)?")
INCIDENTAL = re.compile(
    r",\s*(?:а\s+)?(?:с\s+\w+\s+(?:все|уже)|в школе|сами |я |у нас |сын |дочь |"
    r"(?:по\s+)?\w+\s+(?:уже |не нужна|не нужен)|раньше |до этого )[^,]*")


def request_parts(text):
    """Привязываем предмет и формат к одной просьбе, в том числе в нескольких строках."""
    text = re.sub(r"\b(рус|доп|англ|яз|кл)\.(?=\s|занятия|яз)", r"\1 ", text)
    text = INSTRUCTION_LANGUAGE.sub(" ",text)
    parts = []
    prefix = ""
    for raw in BREAK.split(text):
        part = " ".join(raw.split()).strip(", ")
        if not part:
            continue
        part = NEGATED_SUBJECT.sub(" ", INCIDENTAL.sub(" ", part))
        if NOT_ASK.search(part):
            continue
        if ASK.search(part) and TEACHING.search(part):
            parts.append((prefix + " " + part).strip())
            prefix = ""
        elif SUBJECT.search(part):
            label = SUBJECT.sub("#", part)
            if parts and GOAL_LINE.fullmatch(label):
                parts[-1]+=" "+part
            elif parts and label.startswith("а по #"):
                parts.append(part)
            elif SUBJECT_LINE.fullmatch(label):
                if parts:
                    parts[-1] += " " + part
                else:
                    prefix = part
        elif parts:
            parts[-1] += ". " + part
    return parts or [text]


LOCATION = (r"(?:^|[\n,;.!?])\s*(?:(?:страна|город|локация)\s*[:—-]\s*)?(?:(?:в|из|на)\s+)?"
            r"|\b(?:онлайн|дистанционно|переехали|переехала|переехал)\s+(?:в|на)\s+"
            r"|\b(?:живу|живем|живет|проживаю|нахожусь|находимся|мы|я|ученик|ученица|ребенок|семья)"
            r"\s+(?:сейчас\s+)?(?:в|на|из)\s+")
COUNTRY_PATTERNS = {key: re.compile(rf"(?:{LOCATION})(?:{pattern})\b")
                    for key, (_, pattern) in COUNTRIES.items()}


def request_countries(text):
    return {key for key, pattern in COUNTRY_PATTERNS.items() if pattern.search(text)}

REMOTE = (r"(?:он[ -]?лайн(?:е)?(?![- ](?:школ|курс|платформ|сервис))|online|дистанционн(?:о|ый|ые|ом)|"
          r"удаленн(?:о|ый)|на удаленке|(?:по|в|через) (?:zoom|skype|зум[еу]?|скайп[еу]?|"
          r"видеосвяз[ьи]|видеозвон(?:ку|ок)))")
LOCAL = (r"(?:очно(?:го|м|е|й|ый)?|очны[ехй]|оф[ф]?[ -]?лайн(?:е)?|offline|"
         r"(?:у (?:нас|меня|ученика|преподавателя|репетитора) (?:на дому|дома)|на дому|"
         r"с выездом|с приездом|выезд к ученику|(?:занятия |формат\s*:\s*)у (?:ученика|репетитора|преподавателя)|"
         r"вживую|личны[ех] (?:встречи?|занятия)|личное присутствие|на (?:вашей|нашей) территории))")
REJECTION = r"(?:не (?:подход\w*|рассматрива\w*|предлага\w*|интересу\w*|беспокои\w*|нуж\w*|хот\w*|устраива\w*)|исключен\w*|нельзя|нет)"


def rejected(mode):
    return re.compile(rf"\b(?:{mode}(?:[- ]формат| занятия)?\s*[,—:-]?\s*{REJECTION}|"
                      rf"не (?:хотим |хочу |готовы |могу |можем |рассматриваем |рассматриваю |"
                      rf"предлагать )?(?:заниматься |в )?{mode}|без\s+{mode})\b")


NO_REMOTE, NO_LOCAL = rejected(REMOTE), rejected(LOCAL)
ONLY_LOCAL = re.compile(rf"\b(?:(?:строго|только|исключительно|обязательно)\s+{LOCAL}|{LOCAL}\s+обязательно)\b")
HYBRID = re.compile(r"\b(?:гибридный формат|смешанный формат|часть (?:занятий|уроков) очно|"
                    r"(?:очно и онлайн|онлайн и очно) (?:по очереди|поочередно))\b")


def lesson_format(text):
    text = " ".join(normalize_text(text).split())
    # «Не только очно, но и онлайн» допускает оба формата.
    text = text.replace("не только ", "")
    text = NO_LOCAL.sub(" ", text)
    if NO_REMOTE.search(text) or ONLY_LOCAL.search(text) or HYBRID.search(text):
        return "offline"
    text = re.sub(rf"\b(?:оплат\w*|платить|оплачива\w*|я|раньше занимались|учимся|учится|смотрим|смотрю|"
                  rf"расписание|покупаю|покупаем|магазин|платформа|общение|консультация) "
                  rf"(?:только )?{REMOTE}\b|\b{REMOTE}[- ](?:оплата|школ\w*|курс\w*)\b", " ", text)
    if re.search(rf"\b{REMOTE}\b", text):
        return "online"
    return "offline" if re.search(rf"\b{LOCAL}\b", text) else "unknown"


@dataclass(frozen=True)
class Preferences:
    subjects: frozenset = frozenset()
    countries: frozenset = frozenset()
    allow_unknown_format: bool = False

    def matches(self, text, source, source_country=None):
        text = inquiry_text(text)
        if (source or "").casefold() == "fivetutors" and re.match(r"\s*id:\s*\d+", text):
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            requests = [(lines[1] if len(lines) > 1 else "", text)]
        else:
            requests = [(part, part) for part in request_parts(text)]
        shared = set()
        if self.countries:
            # Вводная «Мы в Москве» относится ко всем просьбам без своего города.
            if len(requests) == 1:
                shared = request_countries(text)
            else:
                for clause in BREAK.split(text):
                    if ASK.search(clause) and TEACHING.search(clause):
                        break
                    shared.update(request_countries(clause))
        for subject, body in requests:
            if not self._accepts_request(subject, body):
                continue
            if not self.countries:
                return True
            countries = request_countries(body) or shared or {source_country or "unknown"}
            if self.countries.intersection(countries):
                return True
        return False

    def _accepts_request(self, subject_text, body):
        mode = lesson_format(body)
        if mode == "offline" or (mode == "unknown" and not self.allow_unknown_format):
            return False
        return not self.subjects or any(SUBJECT_PATTERNS[key].search(subject_text) for key in self.subjects)
