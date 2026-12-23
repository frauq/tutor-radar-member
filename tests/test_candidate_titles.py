"""Подключение по рекомендованным ссылкам на изолированных HTML-страницах."""
import json

from catalog import invitation_url
from member_auto import Joiner
from test_member_auto import address, group, invite, row, simulate


def candidate(n, platform="max"):
    return dict(row(n,platform),name=f"Рекомендация {n}",candidate=True,discovered=True)


def test_title_from_card_or_direct_group_and_original_unchanged(tmp_path):
    async def scenario(page,pages,events):
        rows=[candidate(1),candidate(2,"vk"),candidate(3),candidate(4,"vk"),row(5)]
        rows[1].pop("discovered")
        titles=["Ищу репетитора по математике","Физмат лицеи СПб","Ищу репетитора","Занятия английским","Школа 77"]
        for i,(r,title) in enumerate(zip(rows,titles)):
            real=dict(r,name=title)
            pages[invitation_url(r)]=address(real) if i in (2,3) else invite(real)
            pages[address(real)]=group(real)
        join=Joiner(tmp_path,rows,pause=0,timeout=2)
        await join.batch(page)
        assert events==["123","123"]
        assert [c.name for c in join.chats]==titles[:4]
        assert rows[0]["name"]=="Рекомендация 1"
        saved=json.loads((tmp_path/"invites.json").read_text("utf8"))
        assert [saved[r["key"]]["title"] for r in rows[:4]]==titles[:4]
        assert not saved[rows[4]["key"]]["attempted"]
    simulate(scenario)


def test_recommendations_reject_irrelevant_paid_and_ambiguous_invites(tmp_path):
    async def scenario(page,pages,events):
        rows=[candidate(i,"vk" if i%2 else "max") for i in range(1,7)]
        for r,title in zip(rows,["Мебель в Москве","Мамы · ставки на спорт","Криптошкола",
                                 "Школа · розыгрыш","Мамочки","Репетиторы"]):
            real=dict(r,name=title)
            pages[invitation_url(r)]=invite(real)
            pages[address(r)]=group(real)
        pages[invitation_url(rows[-2])]=invite(dict(rows[-2],name="Мамочки"),info="Вход 300 руб.")
        pages[invitation_url(rows[-1])]=invite(dict(rows[-1],name="Репетиторы"),label="Оплатить")
        join=Joiner(tmp_path,rows,pause=0,timeout=1.5)
        await join.batch(page)
        assert events==[] and not join.chats
    simulate(scenario)


def test_pin_title_before_click_and_on_pending_restart(tmp_path):
    async def scenario(page,pages,events):
        first,second=candidate(1),candidate(2,"vk")
        real=dict(first,name="Репетиторы по химии")
        other=dict(second,name="Репетиторы математики")
        pages[invitation_url(first)]=invite(real)
        pages[address(first)]=group(dict(real,name="Родители 7 класса"))
        pages[invitation_url(second)]=invite(other,label="Подать заявку",custom="this.textContent='Отменить заявку'")
        join=Joiner(tmp_path,[first,second],pause=0,timeout=1.2)
        await join.batch(page)
        assert events==["123","123"] and not join.chats
        assert join.state[first["key"]]["title"]==real["name"]
        assert join.state[second["key"]]["status"]=="pending"
        pages[invitation_url(second)]=address(second)
        pages[address(second)]=group(dict(other,name="Другая школа"))
        join=Joiner(tmp_path,[second],pause=0,timeout=1.2)
        await join.batch(page,only_check=True,now=10**11)
        assert not join.chats and join.state[second["key"]]["title"]==other["name"]
        pages[address(second)]=group(other)
        await Joiner(tmp_path,[second],pause=0,timeout=1.2).batch(page)
        assert events==["123","123"]
        assert [c.name for c in Joiner(tmp_path,[second]).chats]==[other["name"]]
    simulate(scenario)


def test_direct_group_with_pending_alert_does_not_bind(tmp_path):
    async def scenario(page,pages,events):
        r=candidate(1)
        pages[invitation_url(r)]=address(r)
        pages[address(r)]=group(dict(r,name="Информатика 2027"))+'<div role="alert">Заявка на рассмотрении</div>'
        join=Joiner(tmp_path,[r],pause=0,timeout=1.5)
        await join.batch(page)
        assert not events and not join.chats
        assert join.state[r["key"]]["status"]=="pending"
    simulate(scenario)
