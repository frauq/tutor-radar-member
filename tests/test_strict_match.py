"""Подбираем действующий запрос, а не случайные слова из одного сообщения."""
import pytest

from classifier import decision
from niches import Preferences


def match(text, subject, *, unknown=True):
    profile = Preferences(subjects={subject}, allow_unknown_format=unknown)
    return decision(text, profile=profile) == "lead"


@pytest.mark.parametrize("text", [
    "У сына пятёрка по математике. Ищу репетитора по физике.",
    "Ищу репетитора по физике. По математике уже занимаемся.",
    "Ищу репетитора по физике, с математикой всё хорошо.",
    "Я репетитор по алгебре. Ищу для сына преподавателя физики онлайн.",
    "По математике уже нашли, нужен репетитор по физике.",
    "Репетитор по математике уже есть. Подскажите преподавателя физики!",
    "Ищу репетитора не по математике, а по физике.",
    "Нужен репетитор по физике, а не по математике.",
    "> Ищу учителя математики онлайн.\nНужен репетитор по физике.",
    "«Нужен репетитор по математике». А мне нужен учитель физики.",
    "Нужен репетитор по физике, в школе математический уклон.",
])
def test_positive_subject_must_belong_to_request(text):
    assert not match(text, "math")
    assert match(text, "physics")
    assert not Preferences(subjects={"math"}, allow_unknown_format=True).matches(text, None)


@pytest.mark.parametrize("text", [
    "Ищу репетитора по геометрии и физике для сына, онлайн.",
    "Физика и алгебра. Нужен репетитор для дочки онлайн.",
    "Ищу репетитора онлайн.\nПредметы: математика, физика.",
    "Нужен репетитор по математике и по физике. Можно дистанционно.",
    "Ищу учителя физики онлайн. Ещё ищем репетитора по алгебре онлайн.",
])
def test_two_requested_subjects_match_independently(text):
    assert match(text, "math", unknown=False)
    assert match(text, "physics", unknown=False)
    assert not match(text, "english")


@pytest.mark.parametrize("text", [
    "Ищу репетитора по математике. Оплата онлайн.",
    "Я онлайн только вечером. Ищу репетитора по математике.",
    "Учим английский онлайн. Нужен репетитор по алгебре.",
    "Нужен преподаватель математики. Занимаемся музыкой дистанционно.",
    "Ищу репетитора по математике. Раньше занимались онлайн.",
    "Ищу репетитора по математике, учимся в онлайн-школе.",
    "> Подскажите репетитора по математике онлайн!\nНужен репетитор по математике.",
])
def test_unrelated_remote_terms_do_not_confirm_lesson_format(text):
    assert not match(text, "math", unknown=False)
    assert match(text, "math")


def test_do_not_mix_subject_and_format_across_two_requests():
    msg = "Ищу учителя физики онлайн. Ещё нужен репетитор по математике."
    assert not match(msg, "math", unknown=False)
    assert match(msg, "physics", unknown=False)
    assert match(msg, "math")


def test_mixed_formats_are_checked_per_subject():
    msg = "Ищу учителя физики онлайн, а репетитор по математике нужен только очно."
    assert match(msg, "physics", unknown=False)
    assert not match(msg, "math")
    assert not match("Ищу репетитора по алгебре, очно. Оплата онлайн.", "math")


def test_ignore_quoted_location_and_respect_real_source_country():
    msg = "> Я в Тбилиси. Ищу учителя математики онлайн.\nНужен учитель физики онлайн."
    p = Preferences(subjects={"physics"}, countries={"ru"})
    assert decision(msg, profile=p, country="ru") == "lead"
    assert decision(msg, profile=p, country="ge") == "profile"


@pytest.mark.parametrize("msg", [
    "Ищу учителя математики онлайн, Россия. Нужен также учитель физики онлайн, Грузия.",
    "Ищу учителя математики онлайн в Москве. Ищу учителя физики онлайн в Тбилиси.",
    "Москва. Ищу учителя математики онлайн. Ищу учителя физики онлайн, мы из Грузии.",
])
def test_country_and_subject_belong_to_same_request(msg):
    for subject, country in (("math","ru"), ("physics","ge")):
        for selected in ("ru", "ge", "uz"):
            profile = Preferences(subjects={subject}, countries={selected})
            assert decision(msg, profile=profile, country="uz") == ("lead" if country == selected else "profile")


def test_country_of_second_request_does_not_override_chat_for_first():
    msg = "Ищу репетитора по математике онлайн. Ещё ищу учителя физики онлайн, мы в Тбилиси."
    assert decision(msg, profile=Preferences({"math"}, {"ru"}), country="ru") == "lead"
    assert decision(msg, profile=Preferences({"math"}, {"ge"}), country="ru") == "profile"


def test_exclude_subject_explicitly_declined_with_ne_nado():
    msg = "Ищу репетитора по математике, физику не надо."
    assert match(msg, "math")
    assert not match(msg, "physics")


@pytest.mark.parametrize("text", [
    "Нужен репетитор по математике? Звоните, научу решать задачи!",
    "Ищете хорошего репетитора по алгебре? Я помогу!",
    "Нужен учитель математики? Обучаю онлайн, первое занятие за полцены.",
    "Нужен репетитор по математике? Меня зовут Ольга, стаж 15 лет.",
    "Ищу репетитора по математике. Подберём вам преподавателя бесплатно!",
    "Нужен репетитор по математике. Заявка №523. Цена контакта 300 руб.",
    "Ищем репетитора по математике. Комиссия — договорная.",
    "Нужен репетитор по математике. Контакт после оплаты.",
    "Нужен репетитор по математике. Спасибо, преподавателя нашли!",
    "Ищу репетитора по математике. Нашли, больше не ищем.",
    "«Ищу репетитора по математике» — популярный запрос в нашем чате.",
    "Сын любит математику. Подскажите репетитора?",
    "Подскажите репетитора? Математика у нас уже закрыта.",
    "Нужен репетитор по математике? Есть места на лето.",
    "Репетитор по математике больше не нужен, спасибо!",
])
def test_not_a_current_direct_buyer_request(text):
    assert decision(text) != "lead"


@pytest.mark.parametrize("text", [
    "Нужен репетитор по математике? Подскажите контакты, пожалуйста.",
    "Дочке нужен репетитор по математике онлайн. Опыт работы с детьми обязателен.",
    "Ищу репетитора по математике для сына. Комиссию не оплачиваем.",
    "Ищу репетитора по математике, посредники не нужны.",
    "Ищем репетитора по математике. Пока никого не нашли.",
    "Не подскажете репетитора по математике для 7 класса?",
    "Ищу репетитора по математике, не только очно, но и онлайн.",
])
def test_keep_genuine_demand(text):
    assert match(text, "math")


@pytest.mark.parametrize("text", [
    "Уже нашли репетитора по математике, теперь нужен учитель физики.",
    "Нужен репетитор по физике, по математике уже нашли.",
    "Репетитор по математике нам больше не нужен, ищем преподавателя физики.",
    "По математике преподаватель не нужен. Ищем репетитора по физике!",
    "Ищу преподавателя физики онлайн. Математику уже закрыли, спасибо.",
])
def test_do_not_archive_a_second_open_request(text):
    assert match(text, "physics")
    assert not match(text, "math")


@pytest.mark.parametrize("text", [
    "Нужен репетитор по математике? Тогда вам ко мне!",
    "Нужен репетитор по математике? Мои занятия помогут подготовиться к экзамену.",
    "Ищем репетитора по физике. Плата за контакт 800 рублей.",
    "Нужен преподаватель математики? Я — опытный педагог, занятия онлайн.",
    "Ищу репетитора по математике. Уже договорились с преподавателем, спасибо.",
    "Нужен репетитор по математике. Преподаватель найден.",
    "Ищу репетитора по математике. В поиске больше нет необходимости.",
    "Репетитор по математике нам больше не нужен.",
    "Нужен учитель по физике. Интересуют только рекомендации. Уже нашли, спасибо.",
])
def test_no_unsolicited_offer_or_resolved_request(text):
    assert decision(text) != "lead"


@pytest.mark.parametrize("text", [
    "Ищу репетитора по математике онлайн. Для сына нужен и учитель физики.",
    "Репетитор по алгебре нужен онлайн. По физике ищу преподавателя.",
])
def test_other_request_cannot_supply_missing_format(text):
    assert match(text, "math", unknown=False)
    assert not match(text, "physics", unknown=False)


@pytest.mark.parametrize("text", [
    "Ищу репетитора по математике для 6 класса, в Москве.",
    "Ищу репетитора по алгебре, Москва.",
])
def test_explicit_location_overrides_chat_default(text):
    profile = Preferences(subjects={"math"}, countries={"ge"}, allow_unknown_format=True)
    assert decision(text, profile=profile, country="ge") == "profile"


def test_do_not_match_two_different_requests_by_just_a_keyword():
    msg = "Ищу репетитора по русскому языку онлайн. У кого есть учебники по математике?"
    assert not match(msg, "math")
    assert match(msg, "russian", unknown=False)


def test_scope_remote_to_current_subject_in_list():
    msg = "Ищу репетитора по физике онлайн, а по математике только очно."
    assert match(msg, "physics", unknown=False)
    assert not match(msg, "math")


def test_accept_inline_heading_and_ordinary_request():
    msg = "Нужен репетитор для дочки. 8 класс, математика. Занятия онлайн."
    assert match(msg, "math", unknown=False)


def test_exclude_unrelated_remote_details():
    msg = "Нужен репетитор по математике. Расписание смотрим онлайн."
    assert not match(msg, "math", unknown=False)


@pytest.mark.parametrize("text", [
    "У сына пятёрка по математике, а я ищу репетитора по физике.",
    "Сын сдал математику и теперь ищем репетитора по физике.",
    "Я учитель математики и ищу репетитора по физике для сына.",
    "Нужен репетитор по физике. У меня есть знакомый учитель математики.",
    "Ищу преподавателя физики. Есть учитель математики, но физику он не ведёт.",
    "Репетитора по математике уже нашли, нужен по физике.",
])
def test_exclude_subject_describing_the_author_or_current_teacher(text):
    assert not match(text, "math")
    assert match(text, "physics")


@pytest.mark.parametrize("text", [
    "Ищу учителя химии. Как ваши дела? Есть ли на сайте уроки математики?",
    "Нужен учитель английского. У кого есть конспекты по математике?",
    "Нужен преподаватель физики. Кто знает, сколько стоит репетитор по математике?",
    "Нужен репетитор по химии. У кого есть учебники по математике?",
])
def test_unrelated_question_is_not_a_second_request_for_a_tutor(text):
    assert not match(text, "math")


@pytest.mark.parametrize("text", [
    "Ищу репетитора по математике, а по физике уже есть учитель.",
    "Здравствуйте! Ищу учителя по математике. Нам нужен онлайн-формат.",
    "Ищу репетитора по математике и геометрии, ребёнок во втором классе.",
    "Я учитель физики, а сейчас ищу репетитора по математике для сына.",
])
def test_keep_request_after_context(text):
    assert match(text, "math")
