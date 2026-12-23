"""Открытые страницы заказов. Только чтение списков, без входа и отклика."""
import asyncio
from datetime import date, datetime, timedelta, timezone
import html
import json
import logging
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

import aiohttp

from classifier import причина_отсева
from niches import (normalize_text, lesson_format, request_countries,
                    SUBJECT_PATTERNS, SUBJECT)
from social import Source, SocialMessage
from store import load_preferences, отпечаток

MSK = timezone(timedelta(hours=3))
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
PROFI = "https://profi.ru/rabota/repetitor/"
SLUGS = {
    "math":"chastnyj-repetitor-po-matematike", "english":"anglijskij-yazyk",
    "russian":"russkij-yazyk", "physics":"fizika", "cs":"informatika", "chem":"himiya",
    "bio":"biologiya", "social":"obshchestvoznanie", "literature":"literatura",
    "history":"istoriya", "geo":"geografiya", "primary":"nachalnaya-shkola",
    "languages":"kitajskij-yazyk", "music":"muzyka", "chess":"shahmaty", "speech":"logopedy",
}
REGIONS = {"spb":"Санкт-Петербург","ekt":"Екатеринбург","nsk":"Новосибирск",
           "kzn":"Казань","ksdr":"Краснодар","smr":"Самара","ufa":"Уфа","nnov":"Нижний Новгород",
           "vrn":"Воронеж","prm":"Пермь","rnd":"Ростов-на-Дону","chel":"Челябинск","krsk":"Красноярск"}
ABROAD={"minsk":("Минск","by","https://profi-bel.by"),
        "astana":("Астана","kz","https://profi.kz"),
        "almaty":("Алматы","kz","https://profi.kz/geo-alm")}
REGIONAL_SUBJECTS=("math","english","russian","physics","cs","primary")
FULL_REGIONS={"spb","ekt","nsk"}
EXTRAS={"german":("languages","nemetskij-yazyk"), "french":("languages","frantsuzskij-yazyk"),
        "spanish":("languages","ispanskij-yazyk"), "singing":("music","vokal"),
        "primary_prep":("primary","podgotovka-k-shkole"), "math_ege":("math","repetitor-ege-po-matematike-bazovyj-uroven"),
        "physics_ege":("physics","repetitor-po-podgotovke-k-ege-po-fizike"),
        "math_profile":("math","repetitor-ege-po-matematike-profilnyj-uroven"),
        "math_vpr":("math","repetitor-po-podgotovke-k-vpr-po-matematike"),
        "russian_vpr":("russian","repetitor-po-podgotovke-k-vpr-po-russkomu-yazyku"),
        "math_oge":("math","repetitor-oge-matematike"), "cs_oge":("cs","repetitor-oge-informatike"),
        "english_oge":("english","repetitor-oge-po-anglijskomu-yazyku"),
        "toefl":("english","repetitor-po-podgotovke-k-toefl"),
        "ielts":("english","repetitor-po-ielts"), "sat":("sat","repetitor-po-sat"),
        "social_ege":("social","repetitor-po-podgotovke-k-ege-po-obshchestvoznaniyu"),
        "social_oge":("social","repetitor-oge-obshchestvoznaniyu"),
        "piano":("music","pupils-at-piano"), "keyboards":("music","klavishnye-muzykalnye-instrumenty")}
EXTRAS.update({
    "english_school":("english","podrabotka-repetitorom-anglijskogo-yazyka-dlya-shkolnikov"),
    "web_programming":("cs","repetitor-po-web-programmirovaniyu"),
    "russian_lessons":("russian","podrabotka-repetitorom-po-russkomu-yazyku"),
    "history_oge":("history","repetitor-oge-istorii"),
    "turkish":("languages","turetskij-yazyk"),
    "italian":("languages","italyanskij-yazyk"),
    "chem_ege":("chem","repetitor-ege-po-himii"),
    "geo_oge":("geo","repetitor-oge-geografii"),
    "chem_prep":("chem","repetitor-po-podgotovke-k-ege-po-himii"),
})
# Общая региональная страница и разделы с явно указанным предметом.
# В разделе без специализации проверяем предмет каждой карточки.
MORE_REGIONS={
    "kzn":("Казань",("german",)),
    "rnd":("Ростов-на-Дону",("french",)),
    "spb":("Санкт-Петербург",("english_school",)),
    "smr":("Самара",("bio",)),
    "tomsk":("Томск",("math",)), "dagestan":("Махачкала",("math","regional")),
    "yar":("Ярославль",("russian",)),
    "irkutsk":("Иркутск",("regional",)), "primorie":("Владивосток",("regional",)),
    "stavropol":("Ставрополь",("regional",)), "vladimir":("Владимир",("regional",)),
    "chechnya":("Грозный",("regional",)),
}

def regional_page(city,key):
    base=PROFI.replace("/rabota/",f"/geo-{city}/rabota/")
    if key=="regional":
        return base
    return base+(EXTRAS[key][1] if key in EXTRAS else SLUGS[key])+"/"

SECTIONS={
    "prog_rnd":("cs","Ростов-на-Дону","https://profi.ru/geo-rnd/registration/repetitor/prog/"),
    "rki_moscow":("russian","Москва","https://profi.ru/registration/repetitor/rki/"),
    "russian_brest":("russian","Брест","https://profi-bel.by/geo-brest/registration/repetitor/russian/"),
    "exams_almaty":(None,"Алматы","https://profi.kz/geo-alm/registration/repetitor/"),
    "chem_minsk_orders_by":("chem","Минск","https://profi-bel.by/registration/repetitor/chemistry/"),
    "greek_moscow":("languages","Москва","https://profi.ru/registration/repetitor/greek/"),
    "italian_moscow":("languages","Москва","https://profi.ru/registration/repetitor/italiano/"),
}
PAGES = {
    **{key:("Профи · "+city,url) for key,(_,city,url) in SECTIONS.items()},
    "tutorio":("Tutorio","https://tutorio.ru/orders/online"),
    "rulesay":("Rulesay","https://rulesay.com/vacancies/online"),
    "repetitorov":("Репетиторов.Нет","https://repetitorov.net/ucheniki/"),
    **{key:("Профи.ру",PROFI+slug+"/") for key,slug in SLUGS.items()},
    **{key:("Профи.ру",PROFI+slug+"/") for key,(_,slug) in EXTRAS.items()},
    **{key+"_"+city:("Профи.ру · "+label,regional_page(city,key))
       for city,(label,keys) in MORE_REGIONS.items() for key in keys},
    **{key+"_"+city:("Профи.ру · "+label,PROFI.replace("/rabota/","/geo-"+city+"/rabota/")+SLUGS[key]+"/")
       for city,label in REGIONS.items() for key in (SLUGS if city in FULL_REGIONS else REGIONAL_SUBJECTS)},
    **{key+"_"+city:("Профи · "+label,base+"/rabota/repetitor/"+SLUGS[key]+"/")
       for city,(label,_,base) in ABROAD.items() for key in REGIONAL_SUBJECTS},
}
def section(key):
    base=key if key in EXTRAS else key.rsplit("_",1)[0]
    return EXTRAS[base][0] if base in EXTRAS else base

SPECIALTY={k:section(k) for k in PAGES if "/rabota/repetitor/" in PAGES[k][1] and not k.startswith("regional_")}
SPECIALTY.update({key:subject for key,(subject,_,_) in SECTIONS.items() if subject})
COUNTRY={key:ABROAD[key.split("_")[-1]][1] if key.split("_")[-1] in ABROAD else "ru" for key in PAGES}
for key,(_,_,url) in SECTIONS.items():
    COUNTRY[key]={"profi.kz":"kz","profi-bel.by":"by","profi.ru":"ru"}[urlsplit(url).netloc]
DATE = re.compile(r"\b(?:сегодня|вчера|только что|(?:\d+|час|минуту) (?:минут\w*|час\w*|секунд\w*|день|дня|дней) назад|"
                  r"\d{1,2} (?:"+"|".join(MONTHS)+r")(?: 20\d\d)?)\b",re.I)
CONTACT = re.compile(r"https?://\S+|[\w.-]+@[\w.-]+|@\w+|\+?\d(?:[\s()\-]*\d){9,}")
BAD = re.compile(r"платная заявка|покупка контакта|[сз]да(?:ть|йте) за |помочь на самом экзамене|"
                 r"(?:решить|написать|выполнить) (?:за меня |мне )?(?:тест|дз|домашку|контрольную|курсовую)|"
                 r"(?:сдать|пройти|написать) (?:мне |за меня |вместо меня )?(?:экзамен|пробник) (?:за |вместо )|"
                 r"требуются преподаватели|приглашаем на работу|онлайн-школа ищет|без репетитора|не нужен|не нужна|"
                 r"заказ закрыт|уже нашли|ищу учеников|не актуально|неактуально|помощь на (?:самом )?экзамене")
LIMIT = 3_000_000

def clean(s):
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ",s)).split())

def published(label,today,*,now=None):
    value=normalize_text(label.strip())
    if value=="вчера":
        return today-timedelta(days=1)
    if value in ("только что","сегодня"):
        return today
    value={"час назад":"1 час назад","минуту назад":"1 минуту назад"}.get(value,value)
    if "назад" in value:
        match=re.fullmatch(r"(\d+) (д\w+|час\w*|минут\w*|секунд\w*) назад",value)
        if not match:
            return None
        n=int(match[1])
        if n>99999:
            return None
        if match[2].startswith("д"):
            return today-timedelta(days=n)
        seconds=3600 if match[2].startswith("час") else 60 if match[2].startswith("мин") else 1
        if now is not None:
            return (now-timedelta(seconds=n*seconds)).date()
        return today-timedelta(seconds=n*seconds)
    try:
        if re.fullmatch(r"\d{1,2}\.\d{1,2}\.20\d\d",value):
            return datetime.strptime(value,"%d.%m.%Y").date()
        d,m,*year=value.split()
        month=MONTHS.index(m)+1
        return date(int(year[0]) if year else today.year-(month>today.month),month,int(d))
    except ValueError:
        return None

def plain_body(page):
    # Данные берутся из видимых карточек. Не анализируем скрипты и встроенное состояние.
    return re.sub(r"<!--.*?-->|<(script|style)\b[^>]*>.*?</\1>","",page,flags=re.S|re.I)

EXAM_SUBJECT=re.compile(r"\b(?:егэ|огэ|впр|госэкзамен\w*|экзамен\w*|сесси[яию]) по ("+SUBJECT.pattern+r")")

def order_title(title,details):
    """Уточняем только общее название услуги и только по явной цели уроков."""
    heading=normalize_text(title)
    if heading not in {"репетитор (подготовка к экзаменам)","репетитор (госэкзамены)",
                       "репетитор по рки (рки)","репетитор (рки)"}:
        return title
    text=normalize_text(details)
    if re.search(r"\b(?:не нуж\w*|не требуется|не ищ\w*|уже сдал\w*|сдал\w* уже|не по|вместо)\b",text):
        return title
    if "рки" in heading:
        return title+" · Русский язык как иностранный" if "русский язык как иностранный" in text else title
    exams={m[1] for m in EXAM_SUBJECT.finditer(text)}
    if len(exams)!=1:
        return title
    subject=next(iter(exams))
    return title+" · "+subject

def _cards(key,page):
    if key=="repetitorov":
        for card in re.findall(r'<article class="rep-order-card"[^>]*>(.*?)</article>',page,re.S):
            tags=re.findall(r'<a [^>]*class="rep-subject-tag"[^>]*>(.*?)</a>',card,re.S)
            stamp=re.search(r'<span class="rep-order-card__date-label">(.*?)</span>',card,re.S)
            headline=re.search(r'<h3 class="rep-order-card__title">\s*<a href="https://repetitorov\.net/ucheniki/([a-z0-9_-]+)/"[^>]*>(.*?)</a>',card,re.S)
            info=re.search(r'<div class="rep-order-card__excerpt">(.*?)</div>',card,re.S)
            mode=re.search(r'<span class="[^"]*rep-order-card__format">(.*?)</span>',card,re.S)
            if not (tags and stamp and headline and info and mode and clean(mode[1])=="Онлайн"):
                continue
            details="Онлайн · "+clean(headline[2])+" · "+clean(info[1])
            link=PAGES[key][1]+headline[1]+"/"
            yield "rn-"+отпечаток(link)[:24],", ".join(map(clean,tags)),details,clean(stamp[1]),link
    elif key=="tutorio":
        for m in re.finditer(r'<a\b[^>]*\bhref="/order/([a-z0-9-]+-(\d+))"[^>]*>(.*?)</a>',page,re.S):
            slug,number,body=m.groups()
            title=re.search(r'<span[^>]*publicOrders_oSubject[^>]*>(.*?)</span>',body,re.S)
            stamp=re.search(r'<span[^>]*publicOrders_oTime[^>]*>(.*?)</span>',body,re.S)
            if not title or not stamp or not re.search("Откликнуться|Получить контакты",body):
                continue
            details=clean(body[title.end():stamp.start()])
            if "Дистанционно" in details:
                yield "tu-"+number,clean(title[1]),details,clean(stamp[1]),"https://tutorio.ru/order/"+slug
    elif key=="rulesay":
        for block in re.split(r'<div [^>]*class="[^"]*break-inside-avoid[^"]*"[^>]*>',page)[1:]:
            title=re.search('<h3[^>]*>([^<]+)</h3>',block)
            stamp=re.search(r'<p[^>]*text-neutral-dark[^>]*>[^<]*?,\s*([^<]+)</p>',block)
            if not title or not stamp:
                continue
            parts=re.findall(r'<p[^>]*font-semibold[^>]*>([^<]+)</p>\s*<p[^>]*>([^<]+)</p>',block[:stamp.start()])
            details=" · ".join(clean(v) for k,v in parts if k in ("Пожелание к заявке","Цель занятий","Класс","Ученик"))
            if details and "чтобы выполнить этот заказ" in block:
                ident="rs-"+отпечаток(title[1]+details+stamp[1])[:24]
                yield ident,clean(title[1]),"Онлайн · "+details,clean(stamp[1]),PAGES[key][1]
    else:
        for block in re.split(r'<div [^>]*class="[^"]*desktop_orderCard__[^"]*"[^>]*>',page)[1:]:
            button=re.search(r'<a [^>]*href="/backoffice/n\.php\?o=(\d+)"[^>]*>',block)
            if not button:
                continue
            card=block[:button.start()]
            title=re.search('<h3[^>]*>(.*?)</h3>',card,re.S)
            dates=DATE.findall(clean(card.partition("desktop_orderRow__")[2]))
            if not dates or not title:
                continue
            # Названия станций и адреса выездного занятия не собираем.
            if "desktop_orderGeo__" in card:
                continue
            details=clean(card[title.end():].split("desktop_orderRow__")[0].rsplit("<div",1)[0])
            if details:
                domain=urlsplit(PAGES[key][1]).netloc
                yield "pr-"+button[1],order_title(clean(title[1]),details),details,dates[-1],"https://"+domain+"/backoffice/n.php?o="+button[1]

def orders(key,page,*,today=None,now=None):
    if today is None:
        now=now or datetime.now(MSK)
        today=now.date()
    seen=set()
    for ident,subject,body,label,link in _cards(key,plain_body(page)):
        if ident in seen:
            continue
        day=published(label,today,now=now)
        if day is None or not 0<=(today-day).days<=1:
            continue
        seen.add(ident)
        text=CONTACT.sub("…",subject[:180])+"\n"+CONTACT.sub("…",body[:1200])+"\n"+day.isoformat()
        yield SocialMessage(ident,text,link)

def matches_order(src,msg,profile):
    if src.identifier not in PAGES or not msg.url:
        return False
    origin=PAGES[src.identifier][1]
    url=urlsplit(msg.url)
    if url.scheme!="https" or url.netloc!=urlsplit(origin).netloc:
        return False
    try:
        title,body,stamp=msg.text.split("\n")
        age=(datetime.now(MSK).date()-date.fromisoformat(stamp)).days
    except ValueError:
        return False
    if not 0<=age<=1:
        return False
    subject=normalize_text(title)
    content=normalize_text(body)
    if not SUBJECT.search(subject) or BAD.search(content) or причина_отсева(content):
        return False
    if profile.subjects and not any(SUBJECT_PATTERNS[s].search(subject) for s in profile.subjects):
        return False
    mode=lesson_format(content)
    if mode=="offline" or (mode=="unknown" and not profile.allow_unknown_format):
        return False
    countries=request_countries(content) or {src.country or "unknown"}
    return not profile.countries or bool(profile.countries.intersection(countries))

def configure(radar):
    # Одна карточка может появиться в нескольких разделах и сменить описание.
    # Идентификатор сайта и заказа храним как отпечаток без текста сообщения.
    radar.db.execute("""CREATE TABLE IF NOT EXISTS board_seen (
                     item TEXT PRIMARY KEY, stamp INTEGER NOT NULL, selected INTEGER NOT NULL)""")
    radar.db.execute("CREATE INDEX IF NOT EXISTS board_seen_stamp ON board_seen(stamp)")
    for key,(name,_) in PAGES.items():
        radar.metadata["sites:"+name.casefold()]={"topic":"tutoring","names":[name]}
    radar.counts["sites"]=len(PAGES)

async def fetch(session,url):
    if url not in {u for _,u in PAGES.values()}:
        raise ValueError("Страница вне списка заказов")
    async with session.get(url,allow_redirects=False) as response:
        if response.status in {401,403,429}:
            raise PermissionError("Сайт ограничил чтение")
        if response.status!=200 or response.content_type!="text/html":
            raise ValueError("Страница заказов недоступна")
        data=bytearray()
        async for chunk in response.content.iter_chunked(32768):
            if len(data)+len(chunk)>LIMIT:
                raise ValueError("Слишком большая страница")
            data.extend(chunk)
        return data.decode("utf-8")

def observe(radar,key,page):
    name,url=PAGES[key]
    source=Source("sites",key,name,COUNTRY[key])
    markers={"tutorio":"publicOrders_", "repetitorov":"rep-order-card", "rulesay":"чтобы выполнить этот заказ"}
    visible=plain_body(page)
    empty=("/repetitor/" in url and "Заказов не найдено" in visible and
           "Актуальные заказы от клиентов Заказов не найдено" in clean(visible))
    if not empty and markers.get(key,"desktop_orderCard__") not in visible:
        raise ValueError("Не найдены карточки заказов")
    rowkey="sites:"+key
    initial=not radar.db.execute("SELECT 1 FROM source_offsets WHERE source=?",(rowkey,)).fetchone()
    count=matched=0
    stamp=int(time.time())
    host=urlsplit(url).netloc
    with radar.db:
        radar.mark_read("sites",stamp)
        for msg in orders(key,page):
            count+=1
            item=отпечаток(host+"/"+msg.id)
            # Перепубликация с другим номером, городом или датой.
            content="body:"+отпечаток(normalize_text(msg.text.rsplit("\n",1)[0]))
            previous=radar.db.execute("SELECT selected FROM board_seen WHERE item=?",(item,)).fetchone()
            repeated=radar.db.execute("SELECT selected FROM board_seen WHERE item=? AND stamp>=?",
                                      (content,stamp-48*3600)).fetchone()
            if (previous and previous[0]) or (repeated and repeated[0]):
                continue
            # Смена фильтра не превращает уже видимую заявку в новую.
            selected=bool(radar.put(source,msg,initial=initial or previous is not None or repeated is not None))
            radar.db.executemany("INSERT OR REPLACE INTO board_seen VALUES (?,?,?)",
                                 [(k,stamp,int(selected)) for k in (item,content)])
            if selected:
                matched+=1
        radar.db.execute("INSERT OR REPLACE INTO source_offsets VALUES (?,?)",(rowkey,str(stamp)))
    return count,matched

async def cycle(session,radar):
    result=dict(checked=0,failed=0,fresh=0,matched=0)
    radar.clean_local()
    with radar.db:
        radar.db.execute("DELETE FROM board_seen WHERE stamp<?",(int(time.time())-31*86400,))
    profile=load_preferences(radar.db,radar.owner)
    if not profile:
        return result
    active=[k for k in PAGES if (k not in SPECIALTY or not profile.subjects or SPECIALTY[k] in profile.subjects)
            and (not profile.countries or COUNTRY[k] in profile.countries)
            and radar.scoped(Source("sites",k,PAGES[k][0],COUNTRY[k])) is not None]
    radar.counts["sites"]=len(active)
    for k in PAGES:
        if k not in active:
            radar.status.pop("sites:"+k,None)
    deferred=set()
    for i,key in enumerate(active):
        host=urlsplit(PAGES[key][1]).netloc
        if host in deferred:
            result["failed"]+=1
            radar.status["sites:"+key]="ошибка"
            continue
        if i:
            await asyncio.sleep(4)
        try:
            page=await fetch(session,PAGES[key][1])
            count,matched=observe(radar,key,page)
        except (OSError,ValueError,asyncio.TimeoutError,aiohttp.ClientError) as e:
            if isinstance(e,PermissionError):
                deferred.add(host)
            logging.warning("Заказы · %s · %s",key,type(e).__name__)
            radar.status["sites:"+key]="ошибка"
            result["failed"]+=1
        else:
            radar.status["sites:"+key]="доступен" if count else "пусто"
            result["checked"]+=1
            result["fresh"]+=count
            result["matched"]+=matched
    return result

def breakdown(radar):
    """Только для отдельной пробы с пустой очередью в оперативной памяти."""
    today=datetime.now(MSK).date()
    result=dict(yesterday=0,today=0,online=0,unspecified=0)
    for (raw,) in radar.db.execute("SELECT message FROM outbox"):
        _,details,label=json.loads(raw)["text"].split("\n")
        if label not in {today.isoformat(),(today-timedelta(days=1)).isoformat()}:
            continue
        result["today" if label==today.isoformat() else "yesterday"]+=1
        result["online" if lesson_format(details)=="online" else "unspecified"]+=1
    return result

async def monitor(folder,radar,*,audit=False):
    configure(radar)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=22),cookie_jar=aiohttp.DummyCookieJar(),
                                    headers={"User-Agent":"TutorRadar/2.0 (public order listings)"}) as session:
        while True:
            if not load_preferences(radar.db,radar.owner):
                await asyncio.sleep(5)
                continue
            stats=await cycle(session,radar)
            if audit:
                summary=breakdown(radar)
                print(f"Сайты · проверено {stats['checked']}, ошибок {stats['failed']}. "
                      f"Вчера {summary['yesterday']}, сегодня {summary['today']}. "
                      f"Онлайн {summary['online']}, формат не указан {summary['unspecified']}.")
                return 0 if stats["checked"] else 2
            temp=Path(folder)/"sites-status.tmp"
            temp.write_text(json.dumps(dict(stats,updated=int(time.time()))),encoding="utf8")
            temp.replace(Path(folder)/"sites-status.json")
            print(f"Заказы · проверено страниц {stats['checked']}, ошибок {stats['failed']}, "
                  f"сегодня и вчера {stats['fresh']}, добавлено в очередь {stats['matched']}",flush=True)
            await asyncio.sleep(3600)
