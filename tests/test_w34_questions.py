"""Пакет B волны 34 (Д78): вопросы не повторяются после ответа.

Красные на старом коде проверки (до пакета B):

* закрытая тема, у вопроса которой появился ЕЩЁ один называющий объект, снова
  считалась незакрытой (ключ темы = «самый длинный» id, а не набор);
* вопрос, переписанный новыми словами/уточнением в скобках, снова «ждал
  ответа», хотя ответ на ту же тему уже был;
* в «От вас нужно» одна тема стояла двумя строками (дословная склейка).

Сферы фикстур — нейтральные: химчистка (`laundry`) и кофейня (`cafe`).
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

import answers as answers_mod          # noqa: E402
import contract_w34_questions as contract_q  # noqa: E402
import questions as questions_mod      # noqa: E402

#: вопрос, на который человек уже ответил
ANSWERED = "Оформлен ли VAT (налог)/ISIC (классификатор) на директора химчистки?"
#: тот же вопрос, переписанный с новыми уточнениями (новый id у той же темы)
REPEATED = "Оформлен ли VAT (налог)/ISIC (классификатор) на директора (дата, ОКВЭД (классификатор), контадор)?"
#: другой вопрос с тем же сокращением — закрывать его ответом нельзя
OTHER = "Какие документы нужны для VAT (налог) при приёме вещей?"


def _q(qid, text, **extra):
    item = {"id": qid, "text": text, "for": "mikhail", "answered": False,
            "source": "card", "blocking": False}
    item.update(extra)
    return item


def _answered(qid, text, answer="Да, оформлен 12.11", at=100):
    return _q(qid, text, answered=True, answer=answer, answered_at=at, answer_state="applied")


class SameAnswerTopicTests(unittest.TestCase):
    """Тема ответа: шире строгого сравнения, но не «общее слово = дубль»."""

    def test_reworded_question_is_same_topic(self):
        self.assertTrue(questions_mod.same_answer_topic(REPEATED, ANSWERED))

    def test_new_named_object_is_same_topic(self):
        # «Канал для проверки спроса: бот, QR или вручную?» и «Канал связи …»
        self.assertTrue(questions_mod.same_answer_topic(
            "Канал для проверки спроса: бот, QR или вручную?",
            "Канал связи (бот / QR / вручную) — один блокер на пункт плана"))

    def test_same_abbreviation_but_different_ask_is_not_topic(self):
        self.assertFalse(questions_mod.same_answer_topic(OTHER, ANSWERED))

    def test_named_object_alone_is_not_topic(self):
        """Совпадение id без общего значимого слова — не тема (иначе теряем вопрос)."""
        left = "Доставка на старте: самовывоз или сразу ОКВЭД (классификатор)?"
        right = REPEATED
        self.assertFalse(questions_mod.same_answer_topic(left, right))


class ClosedTopicByIdTests(unittest.TestCase):
    """Закрытая тема: тот же вопрос с новым id-объектом — скрыт; другой — нет."""

    def test_closed_topic_matches_same_question_with_new_named_id(self):
        """«ИП/ИНН…» + появившийся ОКВЭД — ТОТ ЖЕ вопрос, он скрыт (Д78)."""
        topics = {"cnpj": {"topic_key": "cnpj", "question_id": "q_old",
                           "text": "Оформлен ли ИП/ИНН на Женю?"}}
        question = _q("q_new", "Оформлен ли ИП/ИНН на Женю (дата, ОКВЭД, контадор)?")
        question["topic_key"] = "cnae"          # вычисленный ключ стал другим
        visible, hidden = questions_mod.dedupe([question], topics)
        self.assertEqual(visible, [])
        self.assertEqual(len(hidden), 1)
        self.assertEqual(hidden[0].get("duplicate_reason"), "closed_topic")

    def test_closed_topic_does_not_hide_other_question_with_same_id(self):
        """C-11: закрытый вопрос про оформление ИНН не прячет налог/ОКВЭД.

        Совпадение ОДНОГО названного объекта — не тема: иначе человек терял
        реальные вопросы «Когда платить налог по ИНН за январь?» и «Какой ОКВЭД
        указывать при регистрации?».
        """
        topics = {"cnpj": {"topic_key": "cnpj", "question_id": "q_old",
                           "text": "Оформлен ли ИП/ИНН на Женю?"}}
        questions = [
            _q("q_tax", "Когда платить налог по ИНН за январь?"),
            _q("q_cnae", "Какой ОКВЭД указывать при регистрации?"),
        ]
        visible, hidden = questions_mod.dedupe(questions, topics)
        self.assertEqual([item["id"] for item in visible], ["q_tax", "q_cnae"])
        self.assertEqual(hidden, [])

    def test_closed_topic_survives_verb_rewording(self):
        """Тот же вопрос с другим глаголом и теми же id — закрытая тема молчит."""
        topics = {"vat": {"topic_key": "vat", "question_id": "q_old",
                          "text": "Можно ли подавать документы по VAT до регистрации ISIC?"}}
        question = _q("q_new", "Можно ли подать документы по VAT до регистрации ISIC "
                               "(номер записи)?")
        visible, hidden = questions_mod.dedupe([question], topics)
        self.assertEqual(visible, [])
        self.assertEqual(hidden[0].get("duplicate_reason"), "closed_topic")

    def test_closed_timing_question_does_not_hide_status_question(self):
        """Закрытый вопрос «Когда оформляем ИП?» не прячет «Оформлен ли ИП?».

        Разные типы вопроса (срок / статус) — разные вопросы; иначе человек
        теряет живой вопрос о состоянии дел (C-11).
        """
        topics = {"mei": {"topic_key": "mei", "question_id": "q_old",
                          "text": "Когда оформляем ИП на Женю?"}}
        question = _q("q_new", "Оформлен ли ИП/ИНН на Женю (дата, ОКВЭД, контадор)?")
        visible, hidden = questions_mod.dedupe([question], topics)
        self.assertEqual([item["id"] for item in visible], ["q_new"])
        self.assertEqual(hidden, [])

    def test_answered_history_stays_visible(self):
        """Отвеченный вопрос не прячем из-за закрытой темы: это история ответа."""
        topics = {"isic": {"topic_key": "isic", "question_id": "q_old",
                           "text": "Совсем другой вопрос про ОКВЭД (классификатор)"}}
        question = _answered("q_hist", REPEATED)
        visible, hidden = questions_mod.dedupe([question], topics)
        self.assertEqual(len(visible), 1)
        self.assertEqual(hidden, [])


class PolarityTests(unittest.TestCase):
    """C-10: противоположный смысл — НЕ повтор, даже если слова совпали."""

    def test_free_and_paid_are_different_questions(self):
        self.assertFalse(questions_mod.same_answer_topic(
            "Доставка на старте бесплатная?", "Доставка на старте платная?"))
        self.assertFalse(questions_mod.is_same_topic(
            "Доставка на старте бесплатная?", "Доставка на старте платная?"))

    def test_negation_changes_the_question(self):
        self.assertFalse(questions_mod.same_answer_topic(
            "Включать доставку в чек?", "Не включать доставку в чек?"))

    def test_before_and_after_are_different(self):
        self.assertFalse(questions_mod.same_answer_topic(
            "Оплата до получения?", "Оплата после получения?"))
        self.assertFalse(questions_mod.same_answer_topic(
            "Срок ответа — до пятницы?", "Срок ответа — после пятницы?"))

    def test_different_numbers_are_different_questions(self):
        self.assertFalse(questions_mod.same_answer_topic("Цена 210?", "Цена 250?"))
        self.assertFalse(questions_mod.same_answer_topic(
            "Срок — 2 недели?", "Срок — 3 недели?"))

    def test_different_months_are_different_questions(self):
        self.assertFalse(questions_mod.same_answer_topic(
            "Дедлайн в январе?", "Дедлайн в феврале?"))

    def test_same_numbers_do_not_block_a_rewording(self):
        self.assertTrue(questions_mod.same_answer_topic(
            "Цена за килограмм: 210 или 240?", "Цена за килограмм — 210 или 240 рублей?"))


class SameTopicPairTests(unittest.TestCase):
    """Наборы пар «должны склеиться» / «не должны» (Д78, C-10).

    Сферы нейтральные: доставка/оплата/сроки/цена в кофейне, химчистке и
    грузоперевозках. Правило продукта: в сомнении НЕ склеивать — лишний вопрос
    лучше потерянного; но точные повторы и переформулировки обязаны склеиваться.
    """

    #: одна и та же суть разными словами/порядком (31 пара)
    MUST_MERGE = (
        # доставка
        ("Доставка на старте: только самовывоз или сразу курьер по городу?",
         "Как доставляем на старте — самовывоз или курьер по городу?"),
        ("Доставка на старте: самовывоз клиенту или уже курьер по городу?",
         "На старте: самовывоз клиенту или курьер по городу?"),
        ("Курьер по городу на старте или самовывоз?",
         "На старте — самовывоз или курьер по городу?"),
        ("Доставка по городу: сколько стоит?", "Доставка по городу: какая цена?"),
        ("Доставка по городу бесплатная?", "По городу доставка бесплатная?"),
        ("Доставка до двери или до пункта выдачи?",
         "Доставляем до двери или в пункт выдачи?"),
        # оплата
        ("Оплата заказа: карта на месте или перевод по ссылке?",
         "Как принимаем оплату — картой на месте или переводом по ссылке?"),
        ("Оплата наличными или картой?", "Принимаем оплату наличными либо картой?"),
        ("Предоплата или оплата при получении?",
         "Оплата: предоплата или при получении?"),
        ("Оплата сразу или после получения?",
         "Оплата сразу либо по факту получения?"),
        ("Нужна ли предоплата?", "Предоплата нужна?"),
        # сроки
        ("К какому сроку нужен первый результат?",
         "К какому сроку ждём первый результат?"),
        ("Крайний срок — пятница?", "Крайний срок — пятница или понедельник?"),
        ("Срок ответа — 2 недели?", "К какому сроку ответ — 2 недели?"),
        ("Конец месяца — крайний срок оплаты счёта?",
         "Счёт оплатить до конца месяца?"),
        # цена
        ("Цена за килограмм: 210 или 240?",
         "Цена за килограмм — 210 или 240 рублей?"),
        ("Цена стирки пуховика?", "Стирка пуховика: цена?"),
        ("Стоимость доставки одного заказа?",
         "Сколько стоит доставка одного заказа?"),
        ("Цена 210 за килограмм?", "Цена — 210 рублей за килограмм?"),
        # прочее (кофейня / химчистка / грузоперевозки)
        ("Упаковка заказов: плотный пакет или жёсткий бокс?",
         "Заказы упаковываем в плотный пакет или жёсткий бокс?"),
        ("Чистку пометок в карте делать",
         "Чистку пометок в карте делать (выполнена, ред. 3.5)"),
        ("Канал связи: бот, QR или вручную?",
         "Канал для связи — бот, QR или вручную?"),
        ("Груз до тонны: своя газель или наёмный перевозчик?",
         "До тонны: своя газель или наёмный перевозчик?"),
        ("Возврат вещей: переделываем бесплатно или скидка?",
         "Возврат: бесплатно переделываем или скидка?"),
        ("Смена курьера: один человек на весь день или два?",
         "Курьер на день один или два человека?"),
        ("Помещение приёмки: аренда 42 000 в месяц или угол в цехе?",
         "Приёмка: арендуем за 42 000 в месяц или угол в цехе?"),
        ("Вывеска на входе: световая коробка или табличка?",
         "На входе — световая коробка или простая табличка?"),
        ("Реклама первые недели: листовки или посты в группах?",
         "Первые недели: листовки по подъездам или посты в группах?"),
        ("Тариф по ISIC 9601-0/02 подходит?",
         "Подходит ли тариф по ISIC 9601-0/02?"),
        ("Документы на груз: товарная накладная или транспортная?",
         "На груз — товарная накладная или упрощённая транспортная?"),
        ("Открывать точку в январе или феврале — когда запуск?",
         "Когда запуск точки: январь или февраль?"),
        ("Можно ли подавать документы по VAT до регистрации ISIC?",
         "Можно ли подать документы по VAT до регистрации ISIC (номер записи)?"),
    )

    #: разные вопросы, которые легко спутать (32 пары)
    MUST_DIFFER = (
        # доставка
        ("Доставка на старте бесплатная?", "Доставка на старте платная?"),
        ("Доставка по городу: самовывоз?", "Доставка по городу: курьер?"),
        ("Доставка до двери?", "Доставка после оплаты?"),
        ("Доставка в январе?", "Доставка в феврале?"),
        ("Доставка — 2 дня?", "Доставка — 3 дня?"),
        ("Доставка бесплатная?", "Доставка по городу?"),
        ("Самовывоз на старте?", "Курьер на старте?"),
        # оплата
        ("Оплата картой?", "Оплата наличными?"),
        ("Оплата до получения?", "Оплата после получения?"),
        ("Включать доставку в чек?", "Не включать доставку в чек?"),
        ("Оплата 50% вперёд?", "Оплата 100% вперёд?"),
        ("Оплата в январе?", "Оплата в феврале?"),
        ("Оплата при получении?", "Оплата по счёту?"),
        ("Предоплата?", "Оплата после получения?"),
        ("Возврат денег на карту?", "Возврат денег наличными?"),
        # сроки
        ("Срок ответа — до пятницы?", "Срок ответа — после пятницы?"),
        ("Срок — 2 недели?", "Срок — 3 недели?"),
        ("Дедлайн в январе?", "Дедлайн в феврале?"),
        ("Срок ответа до обеда?", "Срок ответа после обеда?"),
        ("Запуск до праздников?", "Запуск после праздников?"),
        ("Срок — конец месяца?", "Срок — начало месяца?"),
        # цена
        ("Цена 210?", "Цена 250?"),
        ("Цена за килограмм 210?", "Цена за штуку 210?"),
        ("Стоимость доставки 300?", "Стоимость доставки 400?"),
        ("Цена выше рынка?", "Цена ниже рынка?"),
        # прочее
        ("Открывать точку?", "Закрывать точку?"),
        ("Увеличить закупку на 10%?", "Уменьшить закупку на 10%?"),
        ("Курьер нужен на 1 день?", "Курьер нужен на 2 дня?"),
        ("Доставка бесплатная, да?", "Доставка бесплатная, нет?"),
        # один называющий объект — не тема (C-11)
        ("Когда платить налог по ИНН за январь?",
         "Оформлен ли ИП/ИНН на Женю?"),
        ("Какой ОКВЭД указывать при регистрации?",
         "Оформлен ли ИП/ИНН на Женю?"),
        # две РАЗНЫЕ задачи одной комнаты (общие слова «задачи/агенты/TaskFlow»)
        ("Задачи агентам в TaskFlow: вариант А (ставит default, работа карточками "
         "комнаты) или Б (4 учётки агентов)",
         "Нужен ли отдельный профиль/учётки агентов в TaskFlow при росте потока задач"),
    )

    def test_pairs_that_must_merge(self):
        for left, right in self.MUST_MERGE:
            with self.subTest(left=left, right=right):
                self.assertTrue(questions_mod.same_answer_topic(left, right))

    def test_pairs_that_must_not_merge(self):
        for left, right in self.MUST_DIFFER:
            with self.subTest(left=left, right=right):
                self.assertFalse(questions_mod.same_answer_topic(left, right))

    def test_merge_pairs_cover_the_required_spheres(self):
        """Набор не «подогнан» под одну тему: доставка/оплата/сроки/цена есть."""
        joined = " ".join(left + " " + right for left, right in self.MUST_MERGE).lower()
        for word in ("достав", "оплат", "срок", "цен"):
            self.assertIn(word, joined)


class UnknownAnswerTests(unittest.TestCase):
    """C-13: «не знаю» откладывает, «нет» — окончательный ответ (Д78)."""

    def _shape_with_answer(self, answer):
        detail = {"id": "t1", "title": "Химчистка", "open_questions": [
            _answered("q_old", ANSWERED, answer=answer),
            _q("q_new", REPEATED),
        ]}
        return questions_mod.shape(detail, room_id="", cfg=None)

    def test_dont_know_postpones_and_keeps_new_question(self):
        out = self._shape_with_answer("Не знаю")
        ids = [q.get("id") for q in out["open_questions"]]
        self.assertIn("q_new", ids, "новый вопрос нельзя терять из-за «не знаю»")
        self.assertEqual(out["questions_repeat"]["hidden_count"], 0)
        old = next(q for q in out["open_questions"] if q.get("id") == "q_old")
        self.assertFalse(old.get("answered"))
        self.assertEqual(old.get("answer_state"), "postponed")
        self.assertTrue(old.get("answer_unknown"))
        self.assertEqual(out["questions_summary"]["postponed"], 1)
        self.assertEqual(out["questions_summary"]["open"], 1)

    def test_no_is_final_and_closes_a_repeat(self):
        out = self._shape_with_answer("Нет")
        ids = [q.get("id") for q in out["open_questions"]]
        self.assertNotIn("q_new", ids)
        self.assertEqual(out["questions_repeat"]["hidden_count"], 1)
        self.assertEqual(out["questions_repeat"]["items"][0]["answered_ref"], "q_old")
        self.assertEqual(out["questions_summary"]["open"], 0)

    def test_not_yet_is_an_answer_not_unknown(self):
        """«Пока нет» — ответ «нет», а не «не знаю»: тема закрыта окончательно."""
        out = self._shape_with_answer("Пока нет")
        self.assertNotIn("q_new", [q.get("id") for q in out["open_questions"]])
        self.assertEqual(out["questions_repeat"]["hidden_count"], 1)

    def test_dont_know_in_registry_does_not_close_a_new_question(self):
        detail = {"id": "t1", "title": "Химчистка",
                  "open_questions": [_q("q_new", REPEATED)]}
        stored = {"q_old": {"text": "Не знаю", "status": "sent", "at": 100,
                            "question_text": ANSWERED}}
        out = questions_mod.shape(detail, room_id="", cfg=None, stored=stored)
        self.assertEqual([q.get("id") for q in out["open_questions"]], ["q_new"])
        self.assertEqual(out["questions_repeat"]["hidden_count"], 0)


class ClosedDoesNotReviveTests(unittest.TestCase):
    """Урок 1.9.0: снятое/отложенное не «оживает» и не закрывает новое."""

    def test_dismissed_question_stays_dismissed(self):
        question = _q("q_dis", ANSWERED, dismissed=True, answer_state="dismissed")
        out = questions_mod.shape({"id": "t1", "open_questions": [question]},
                                  room_id="", cfg=None)
        item = out["open_questions"][0]
        self.assertEqual(item.get("answer_state"), "dismissed")
        self.assertFalse(item.get("answered"))
        self.assertEqual(out["questions_summary"]["open"], 0)

    def test_dismissed_record_does_not_close_a_new_question(self):
        detail = {"id": "t1", "title": "Химчистка",
                  "open_questions": [_q("q_new", REPEATED)]}
        stored = {"q_old": {"text": "Не актуально", "status": "dismissed", "at": 100,
                            "question_text": ANSWERED}}
        out = questions_mod.shape(detail, room_id="", cfg=None, stored=stored)
        self.assertEqual([q.get("id") for q in out["open_questions"]], ["q_new"])
        self.assertEqual(out["questions_repeat"]["hidden_count"], 0)


class ShapeRepeatTests(unittest.TestCase):
    """``questions_repeat`` (K2) в детали задачи."""

    def test_repeat_closed_by_answer_and_not_published(self):
        detail = {"id": "t1", "title": "Химчистка", "open_questions": [
            _answered("q_old", ANSWERED),
            _q("q_new", REPEATED),
        ]}
        out = questions_mod.shape(detail, room_id="", cfg=None)
        ids = [q.get("id") for q in out["open_questions"]]
        self.assertIn("q_old", ids)
        self.assertNotIn("q_new", ids)
        repeat = out["questions_repeat"]
        self.assertEqual(repeat["hidden_count"], 1)
        self.assertEqual(repeat["items"][0]["id"], "q_new")
        self.assertEqual(repeat["items"][0]["answered_ref"], "q_old")
        self.assertEqual(out["questions_summary"]["repeats"], 1)
        # счётчик «ждёт ответа» не вырос от повтора
        self.assertEqual(out["questions_summary"]["open"], 0)

    def test_answer_from_registry_closes_returned_question(self):
        """Ответ живёт в реестре записи, а вопрос вернулся в новой версии свода."""
        detail = {"id": "t1", "title": "Химчистка",
                  "open_questions": [_q("q_new", REPEATED)]}
        stored = {"q_old": {"text": "Да, оформлен 12.11", "status": "applied", "at": 100,
                            "question_text": REPEATED}}
        out = questions_mod.shape(detail, room_id="", cfg=None, stored=stored)
        self.assertEqual([q.get("id") for q in out["open_questions"]], [])
        self.assertEqual(out["questions_repeat"]["items"][0]["answered_ref"], "q_old")

    def test_own_id_is_not_repeat(self):
        """Тот же id с ответом — это ответ, а не повтор: обратная совместимость."""
        detail = {"id": "t1", "title": "Химчистка",
                  "open_questions": [_answered("q_old", ANSWERED)]}
        out = questions_mod.shape(detail, room_id="", cfg=None)
        self.assertEqual(out["questions_repeat"]["hidden_count"], 0)
        self.assertEqual(len(out["open_questions"]), 1)
        self.assertTrue(out["open_questions"][0]["answered"])

    def test_dismissed_is_not_repeat(self):
        detail = {"id": "t1", "title": "Химчистка", "open_questions": [
            _q("q_dis", OTHER, answered=False, dismissed=True, answer_state="dismissed"),
        ]}
        out = questions_mod.shape(detail, room_id="", cfg=None)
        self.assertEqual(out["questions_repeat"]["hidden_count"], 0)
        self.assertEqual(len(out["open_questions"]), 1)

    def test_different_question_survives_answer_on_same_word(self):
        detail = {"id": "t1", "title": "Химчистка", "open_questions": [
            _answered("q_old", ANSWERED),
            _q("q_other", OTHER),
        ]}
        out = questions_mod.shape(detail, room_id="", cfg=None)
        self.assertIn("q_other", [q.get("id") for q in out["open_questions"]])
        self.assertEqual(out["questions_repeat"]["hidden_count"], 0)

    def test_no_questions_still_has_repeat_field(self):
        out = questions_mod.shape({"id": "t1", "open_questions": []}, room_id="", cfg=None)
        self.assertEqual(out["questions_repeat"], {"hidden_count": 0, "items": []})

    def test_not_repeat_returns_question_to_list(self):
        """W34-G3 (P1-5): «Это не повтор, показать» сильнее правила темы."""
        detail = {"id": "t1", "title": "Химчистка", "open_questions": [
            _answered("q_old", ANSWERED),
            _q("q_new", REPEATED),
        ]}
        stored = {"q_new": {"question_id": "q_new", "question_text": REPEATED,
                            "status": "open", "answered": False, "not_repeat": True, "at": 100}}
        out = questions_mod.shape(detail, room_id="", cfg=None, stored=stored)
        ids = [q.get("id") for q in out["open_questions"]]
        self.assertIn("q_new", ids, "повтор, который человек вернул, снова виден")
        question = [q for q in out["open_questions"] if q.get("id") == "q_new"][0]
        self.assertFalse(question.get("answered"))
        self.assertFalse(question.get("repeat_of"))
        self.assertTrue(question.get("needs_answer"))
        self.assertEqual(out["questions_repeat"]["hidden_count"], 0)
        self.assertEqual(questions_mod.not_repeat_ids(stored), {"q_new"})

    def test_repeat_item_names_its_request(self):
        """Вкладка складывает повторы задач и показывает, чей это ответ."""
        detail = {"id": "t1", "title": "Химчистка", "open_questions": [
            _answered("q_old", ANSWERED),
            _q("q_new", REPEATED),
        ]}
        out = questions_mod.shape(detail, room_id="", cfg=None)
        item = out["questions_repeat"]["items"][0]
        self.assertEqual(item["request_id"], "t1")


class RecordForTopicTests(unittest.TestCase):
    def test_record_for_does_not_topic_match(self):
        """Реестр записи закрывает только дословного близнеца: тема — в shape."""
        records = {"q_old": {"text": "Да, оформлен 12.11", "status": "applied", "at": 100,
                             "question_text": ANSWERED}}
        question = _q("q_new", REPEATED)
        self.assertIsNone(answers_mod.record_for(question, records))
        self.assertNotIn("repeat_of", question)

    def test_record_for_text_twin_still_works(self):
        records = {"q_old": {"text": "Да, оформлен 12.11", "status": "applied", "at": 100,
                             "question_text": ANSWERED}}
        question = _q("q_new", ANSWERED)
        self.assertIsNotNone(answers_mod.record_for(question, records))

    def test_record_for_keeps_own_id(self):
        records = {"q_new": {"text": "Да", "status": "applied", "at": 100,
                             "question_text": REPEATED}}
        question = _q("q_new", REPEATED)
        record = answers_mod.record_for(question, records)
        self.assertIsNotNone(record)
        self.assertNotIn("repeat_of", question)

    def test_waiting_explanation_does_not_close_topic(self):
        records = {"q_old": {"text": "Поясни, что значит VAT", "status": "waiting_explanation",
                             "at": 100, "question_text": ANSWERED}}
        question = _q("q_new", REPEATED)
        self.assertIsNone(answers_mod.record_for(question, records))


class BacklogRepeatTests(unittest.TestCase):
    """«От вас нужно»: одна тема — одна строка, ответ закрывает переписанный вопрос."""

    def _view(self, items):
        return {"room": "laundry", "items": items}

    def test_open_topic_line_merges_with_answered_twin(self):
        """Одна тема: отвеченная строка важнее открытой, повтор посчитан (K2)."""
        view = self._view([
            {"id": "t1:q_old", "kind": "open_question", "text": ANSWERED,
             "status": "done", "answer_state": "applied", "answered_at": 100,
             "answer": "Да, оформлен", "source_request": "t1"},
            {"id": "t1:q_new", "kind": "open_question", "text": REPEATED,
             "status": "open", "source_request": "t1"},
        ])
        out = answers_mod.backlog_overlay(view, [{"root_id": "t1", "answers": {
            "q_old": {"text": "Да, оформлен", "answered": True, "status": "sent", "at": 100,
                      "question_text": ANSWERED}}}], {})
        self.assertEqual(len(out["items"]), 1)
        self.assertEqual(out["items"][0]["status"], "done")
        self.assertEqual(out["questions_repeat"]["hidden_count"], 1)
        self.assertEqual(out["questions_repeat"]["items"][0]["answered_ref"], "q_old")

    def test_not_repeat_keeps_backlog_line_and_is_not_counted(self):
        """W34-G3 (P1-5): «Вернуть в список» — строка остаётся, цифра меньше на 1."""
        view = self._view([
            {"id": "t1:q_old", "kind": "open_question", "text": ANSWERED,
             "status": "done", "answer_state": "applied", "answered_at": 100,
             "answer": "Да, оформлен", "source_request": "t1"},
            {"id": "t1:q_new", "kind": "open_question", "text": REPEATED,
             "status": "open", "source_request": "t1"},
        ])
        records = [{"root_id": "t1", "answers": {
            "q_old": {"text": "Да, оформлен", "answered": True, "status": "sent", "at": 100,
                      "question_text": ANSWERED},
            "q_new": {"question_id": "q_new", "question_text": REPEATED, "status": "open",
                      "answered": False, "not_repeat": True, "at": 110}}}]
        out = answers_mod.backlog_overlay(view, records, {})
        ids = [i.get("id") for i in out["items"]]
        self.assertIn("t1:q_new", ids, "возвращённый вопрос снова отдельная строка")
        self.assertEqual(out["questions_repeat"]["hidden_count"], 0)

    def test_repeat_item_names_request_and_question(self):
        view = self._view([
            {"id": "t1:q_old", "kind": "open_question", "text": ANSWERED,
             "status": "done", "answered_at": 100, "answer": "Да", "source_request": "t1"},
            {"id": "t1:q_new", "kind": "open_question", "text": REPEATED,
             "status": "open", "source_request": "t1"},
        ])
        out = answers_mod.backlog_overlay(view, [{"root_id": "t1", "answers": {
            "q_old": {"text": "Да", "answered": True, "status": "sent", "at": 100,
                      "question_text": ANSWERED}}}], {})
        item = out["questions_repeat"]["items"][0]
        self.assertEqual(item["request_id"], "t1")
        self.assertEqual(item["question_id"], "q_new")
        self.assertEqual(item["answered_ref"], "q_old")

    def test_room_repeats_sums_task_details_once(self):
        """W34-G3 (P1-5): вкладка = сумма повторов деталей, без двойного счёта."""
        view = {"items": [], "questions_repeat": {"hidden_count": 1, "items": [
            {"id": "t1:q_a", "text": "Тема", "answered_ref": "q_old", "request_id": "t1",
             "question_id": "q_a"}]}}
        records = [{"root_id": "t1", "answers": {}}, {"root_id": "t2", "answers": {}}]

        def detail_for(root, rec):
            return {"id": root, "title_short": "Задача " + root, "open_questions": []}

        def shape_for(detail, stored):
            qid = "q_a" if detail["id"] == "t1" else "q_b"
            detail["questions_repeat"] = {"hidden_count": 1, "items": [
                {"id": qid, "text": "Тема " + qid, "answered_ref": "q_o", "answered_at": 1}]}

        out = answers_mod.room_repeats(view, records, detail_for, shape_for, room_id="laundry-g3")
        self.assertEqual(out["questions_repeat"]["hidden_count"], 2)
        pairs = sorted((i.get("request_id"), i.get("question_id"))
                       for i in out["questions_repeat"]["items"])
        self.assertEqual(pairs, [("t1", "q_a"), ("t2", "q_b")])
        self.assertTrue(all(i.get("request_id") for i in out["questions_repeat"]["items"]))

    def test_same_topic_questions_merged_into_one_line(self):
        view = self._view([
            {"id": "t1:q_a", "kind": "open_question", "text": "Чистку пометок в карте делать",
             "status": "open", "source_request": "t1"},
            {"id": "t1:q_b", "kind": "open_question",
             "text": "Чистку пометок в карте делать (выполнена, ред. 3.5)",
             "status": "open", "source_request": "t1"},
        ])
        out = answers_mod.backlog_overlay(view, [], {})
        self.assertEqual(len(out["items"]), 1)
        self.assertIn("t1:q_b", out["items"][0].get("aliases") or [])

    def test_different_request_is_not_merged(self):
        view = self._view([
            {"id": "t1:q_a", "kind": "open_question", "text": "Чистку пометок в карте делать",
             "status": "open", "source_request": "t1"},
            {"id": "t2:q_b", "kind": "open_question", "text": "Чистку пометок в карте делать сейчас",
             "status": "open", "source_request": "t2"},
        ])
        out = answers_mod.backlog_overlay(view, [], {})
        self.assertEqual(len(out["items"]), 2)

    def test_backlog_does_not_merge_opposite_questions(self):
        """C-10: «бесплатная» и «платная» — две строки, ответ не закрывает одну."""
        view = self._view([
            {"id": "t1:q_free", "kind": "open_question",
             "text": "Доставка на старте бесплатная?", "status": "open",
             "source_request": "t1"},
            {"id": "t1:q_paid", "kind": "open_question",
             "text": "Доставка на старте платная?", "status": "open",
             "source_request": "t1"},
        ])
        out = answers_mod.backlog_overlay(view, [], {})
        self.assertEqual(len(out["items"]), 2)

    def test_backlog_does_not_merge_by_one_named_id(self):
        """C-11: общий ИНН не склеивает налог и оформление в одну строку."""
        view = self._view([
            {"id": "t1:q_tax", "kind": "open_question",
             "text": "Когда платить налог по ИНН за январь?", "status": "open",
             "source_request": "t1"},
            {"id": "t1:q_mei", "kind": "open_question",
             "text": "Оформлен ли ИП/ИНН на Женю?", "status": "open",
             "source_request": "t1"},
        ])
        out = answers_mod.backlog_overlay(view, [], {})
        self.assertEqual(len(out["items"]), 2)

    def test_decided_decision_stays_done(self):
        """Урок регрессии 1.9.0: принятое решение не «оживает»."""
        view = self._view([{"id": "t1:d_1", "kind": "decision", "text": "Цена 55",
                            "status": "open", "source_request": "t1"}])
        records = [{"root_id": "t1", "answers": {
            "d_1": {"text": "принято", "action": "accept", "at": 100}}}]
        out = answers_mod.backlog_overlay(view, records, {})
        self.assertEqual(out["items"][0]["status"], "done")


class ContractRuleTests(unittest.TestCase):
    def test_rule_mentions_repeats_and_answers(self):
        text = contract_q.section_text()
        self.assertIn("повтор", text.lower())
        self.assertIn("ответ", text.lower())

    def test_rule_explains_unknown_answer(self):
        """C-13: контракт говорит агенту, что «не знаю» — не решение."""
        text = contract_q.section_text().lower()
        self.assertIn("не знаю", text)
        self.assertIn("откладывается", text)

    def test_resolved_line_lists_answers(self):
        line = contract_q.resolved_line([{"text": ANSWERED, "answer": "Да, оформлен"}])
        self.assertIn("не спрашивай", line.lower())
        self.assertIn("оформлен", line.lower())

    def test_resolved_line_empty_without_answers(self):
        self.assertEqual(contract_q.resolved_line([{"text": ANSWERED, "answer": ""}]), "")

    def test_contract_questions_rule_includes_w34(self):
        """Правило волны 34 подключено к контракту руководителя."""
        import contract
        self.assertIn("Повторные вопросы", contract.questions_rule())
        self.assertIn("Не спрашивай заново", contract.questions_rule(short=True))


class JsonShapeTests(unittest.TestCase):
    def test_repeat_item_shape(self):
        detail = {"id": "t1", "open_questions": [_answered("q_old", ANSWERED), _q("q_new", REPEATED)]}
        out = questions_mod.shape(detail, room_id="", cfg=None)
        item = out["questions_repeat"]["items"][0]
        self.assertEqual(set(item), {"id", "text", "answered_ref", "answered_at", "request_id"})
        self.assertEqual(item["request_id"], "t1")
        json.dumps(item, ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()
