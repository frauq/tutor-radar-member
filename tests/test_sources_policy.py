import asyncio,json
from pathlib import Path
import pytest
from source_policy import excluded_title,topic_for
from activity import recommended_links
from member_auto import Joiner,approved_rows
from member_radar import bindings,discovered_rows,run
from test_member_auto import row,invite,simulate,bundled_rows
from web_chats import WebChat, save_web_chats,load_web_chats
from catalog import invitation_url
from niches import SUBJECTS
from bot_api import Radar
from social import Source
from store import открыть
from contextlib import closing

ROOT=Path(__file__).resolve().parents[1]

@pytest.mark.parametrize("name",[
    "Мамочки Тушино", "Мамы ищут репетитора", "Родители школьников", "ЖКХ и школа №2",
    "Чат ЖК Весна | обмен учениками", "Мамы и папы Новой Москвы", "Чат собственников • математика",
    "Соседи. Уроки английского", "Ж.К.Х. — ЕГЭ", "Пособия и репетиторы для мамочек",
    "Объявления района", "История района", "Чат 5 Б", "Слив ответов ЕГЭ", "Вакансии для репетиторов",
    "ГДЗ по химии", "ЖК Лица · подготовка к школе", "ЖКХ", "Родительский чат ЕГЭ",
    "ОТВЕТЫ ОГЭ чат все регионы", "ЕГЭ ответы", "Домовой чат. Математика", "Забрать ответы на ЕГЭ",
])
def test_no_domestic_discovery(name):
    url='https://vk.me/join/abcdefghijklmnopqrstuvw'
    assert topic_for(name) is None
    assert not list(recommended_links(name+' '+url))

def test_qa_on_exam_preparation_is_not_an_answer_shop():
    assert topic_for("Математика ОГЭ · ответы на вопросы учеников")=="exam"

def test_old_parent_recommendations_and_queue_disabled(tmp_path):
    url="https://max.ru/join/abcdefghijklmnopqr"
    (tmp_path/"discovered.json").write_text(json.dumps({url:"parents"}))
    assert not discovered_rows(tmp_path)
    with closing(открыть(":memory:")) as db:
        assert Radar(db,0,{}).scoped(Source('max','test','Мамы Москвы')) is None

def test_decline_domestic_card_even_if_link_was_recommended(tmp_path):
    async def scenario(page,pages,events):
        rows=[dict(row(i,"max"),candidate=True,discovered=True) for i in range(1,4)]
        for r,title in zip(rows,["Мамы Тушино", "ЖК Сосны · репетиторы", "Чат родителей 6 класса"]):
            pages[invitation_url(r)]=invite(dict(r,name=title))
        join=Joiner(tmp_path,rows,pause=0,timeout=1)
        await join.batch(page)
        assert not events and not join.chats
    simulate(scenario)

def test_total_catalog_coverage():
    all_tg=sum(json.loads((ROOT/'sources.json').read_text('utf8')).values(),[])
    web=approved_rows(bundled_rows())
    from edu_telegram import load_groups
    assert 300<=len(all_tg)==len({r['username'].lower() for r in all_tg})==len(load_groups(ROOT))<=400
    assert len({r['url'] for r in web})==len(web)
    assert 100<=sum(r['platform']=='max' for r in web)<=150
    assert sum(r['platform']=='vk' for r in web)>27
    assert set(SUBJECTS)=={s for r in all_tg+web for s in r['subjects']}
    for r in web+all_tg:
        assert not excluded_title(r['name'])
        assert r['topic'] in ('tutoring','exam','exchange')
        assert r['evidence'].startswith('https://')
    assert all(topic_for(r['name']) for r in web if r.get('candidate'))

def test_migration_filters_archived_groups_without_leaving_or_losing_others(tmp_path):
    saved=json.loads((ROOT/'web_sources.json').read_text("utf8"))
    r=bundled_rows()[0]
    a=WebChat('vk','https://vk.ru/im/convo/2000000112','Семейное обучение','h2','main','p','ru',saved['retired'][0])
    b=WebChat(r['platform'],'https://web.max.ru/-1234',r['name'],'h2','main','p',r.get('country'),r["key"])
    path=tmp_path/'bindings.json'
    save_web_chats(path,[a,b])
    assert bindings(bundled_rows(),path)==[b]
    assert load_web_chats(path)==[a,b]
    assert Joiner(tmp_path,bundled_rows()).chats==[b]
