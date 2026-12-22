"""Сквозные тесты: сообщение или нажатие студента → ответ бота (подмены в conftest.py)."""

import asyncio
import base64
from datetime import UTC, datetime, timedelta

import pytest
from conftest import TOKEN

import bot
import db

WRONG = "Что-то пошло не так"


def soon(hours: float) -> str:
    return (datetime.now(UTC) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def errors(chat) -> list[str]:
    return [t for t in chat.texts if WRONG in t]


@pytest.mark.parametrize("command", [
    "/start", "/today", "/deadlines", "/grades", "/gpa", "/attendance", "/credits", "/hw", "/need", "/exams", "/calendar",
    "/files", "/teachers", "/privacy", "/new", "/settings", "/morning 06:45", "/idea", "/analyze", "/disconnect", "/connect"])
def test_commands_answer(chat, command):
    chat.send(command)
    assert chat.texts
    assert not errors(chat)


# ---------------------------------------------------------------- ответы ИИ

def test_code_with_angle_brackets_is_not_lost(chat, claude, tg):
    claude.answer = "#include <iostream>\nif (a < 5 && b > 3) <b>ok</b>"
    chat.send("код")
    assert chat.last["text"] == "#include &lt;iostream&gt;\nif (a &lt; 5 &amp;&amp; b &gt; 3) <b>ok</b>"


def test_second_analysis_waits_for_the_first(chat, claude):
    async def twice():
        await asyncio.gather(*(chat.app.process_update(chat.message(text="/analyze")) for _ in range(2)))
    chat.run(twice())
    assert len(claude.requests) == 1
    assert any("Ещё отвечаю" in t for t in chat.texts)


def test_heic_gets_a_clear_answer(chat, claude):
    chat.send_file("photo.heic", "image/heic")
    assert "JPEG" in chat.last["text"]
    assert not claude.requests


def send_album(chat, *files: dict) -> None:
    """Альбом: Telegram присылает его отдельными сообщениями."""
    async def deliver():
        await asyncio.gather(*(chat.app.process_update(chat.message(media_group_id="7", **f)) for f in files))
    chat.run(deliver())


def photo(name: str, **extra) -> dict:
    return {"photo": [{"file_id": name, "file_unique_id": name, "width": 9, "height": 9, "file_size": 5}], **extra}


@pytest.fixture
def files(monkeypatch):
    """Содержимое файла в Telegram — его file_id."""
    async def get_file(self, file_id, **kw):
        class File:
            async def download_as_bytearray(self):
                return bytearray(file_id.encode())
        return File()

    monkeypatch.setattr(type(bot.build_app().bot), "get_file", get_file)
    monkeypatch.setattr(bot, "ALBUM_WAIT", 0.01)


def test_album_is_one_question(chat, claude, files):
    send_album(chat, *(photo(f"p{i}", **({"caption": "проверь"} if i == 0 else {})) for i in range(10)))
    assert chat.texts == ["Ответ"]
    [[question]] = claude.requests
    *images, text = question["content"]
    assert text["text"] == "проверь"
    assert [base64.b64decode(b["source"]["data"]) for b in images] == [f"p{i}".encode() for i in range(10)]
    assert db.get(chat.uid)["ai_count"] == 1
    assert len(bot._hits[chat.uid]) == 1


def test_album_skips_only_the_bad_file(chat, claude, files):
    heic = {"document": {"file_id": "h", "file_unique_id": "h", "file_name": "a.heic", "mime_type": "image/heic", "file_size": 5}}
    send_album(chat, heic, photo("ok"))
    assert "JPEG" in chat.texts[0]
    assert chat.texts[1:] == ["Ответ"]
    assert len(claude.requests[0][0]["content"]) == 2


def test_album_respects_daily_limit(chat, claude, files):
    for _ in range(bot.DAILY_AI_LIMIT):
        db.ai_inc(chat.uid, datetime.now(bot.TZ).date().isoformat())
    send_album(chat, photo("a"), photo("b"))
    assert not claude.requests
    assert ["лимит вопросов" in t for t in chat.texts] == [True]


# ---------------------------------------------------------------- токен

@pytest.mark.parametrize("before", ["/idea", "/files"])
def test_token_never_becomes_an_idea_or_a_search(chat, tg, before):
    chat.send(before)
    if before == "/files":
        chat.press("Programming")
    chat.send(TOKEN)
    assert "deleteMessage" in [name for name, _ in tg.calls]
    assert db.last_ideas() == []
    assert not any(TOKEN in str(params) for _, params in tg.calls)


# ---------------------------------------------------------------- кнопки

def test_double_tap_is_not_an_error(chat):
    chat.send("/calendar")
    card = dict(chat.last)
    label = card["reply_markup"]["inline_keyboard"][0][0]["text"]
    chat.press(label, card)
    chat.press(label, card)
    assert not errors(chat)


def test_button_works_when_telegram_no_longer_waits_for_the_answer(chat, tg):
    tg.fail["answerCallbackQuery"] = (400, "Bad Request: query is too old and response timeout expired or query ID is invalid")
    chat.send("/calendar")
    before = chat.last["text"]
    chat.press(chat.last["reply_markup"]["inline_keyboard"][0][0]["text"])
    assert chat.last["text"] != before
    assert not errors(chat)


def test_changing_group_under_teachers_shows_teachers(chat):
    db.set_field(chat.uid, "group_no", 5)
    chat.send("/teachers")
    chat.press("👥 Сменить группу")
    chat.press("3-я")
    assert "Преподаватели 3-й группы" in chat.last["text"]


def test_menu_button_counts_once_in_rate_limit(chat):
    for _ in range(bot.RATE_PER_MIN):
        chat.send(bot.BTN_CAL)
    assert not any("Слишком много" in t for t in chat.texts)
    chat.send(bot.BTN_CAL)
    assert "Слишком много" in chat.last["text"]


def test_no_homework_message(chat):
    chat.send("/hw")
    assert "Заданий на ближайшие 3 недели нет" in chat.last["text"]


def test_credits_must_be_a_number(chat):
    chat.send("/credits IFT101 nan")
    assert "Формат" in chat.last["text"]


def test_block_keeps_the_name(chat):
    chat.user = {"id": 999, "is_bot": False, "first_name": "Boss"}
    chat.send(f"/block {chat.uid}")
    assert db.get(chat.uid)["blocked"] == 1
    assert db.get(chat.uid)["tg_name"] == "alice"


# ---------------------------------------------------------------- сдача работ

@pytest.fixture
def submitted(canvas, monkeypatch) -> list[tuple[int, str]]:
    canvas.add_assignment(11, "Lab 1")
    canvas.add_assignment(12, "Essay")
    done = []

    async def submit_file(tok, cid, aid, name, data, mime):
        done.append((aid, name))

    async def get_file(self, file_id, **kw):
        class File:
            async def download_as_bytearray(self):
                return bytearray(b"hello")
        return File()

    monkeypatch.setattr(bot.canvas, "submit_file", submit_file)
    monkeypatch.setattr(type(bot.build_app().bot), "get_file", get_file)
    return done


def open_card(chat, aid: int) -> dict:
    """Карточка задания, как после выбора в /hw."""
    menu = {"message_id": 1, "date": 0, "chat": {"id": chat.uid, "type": "private"}, "text": "Выберите задание:",
            "reply_markup": {"inline_keyboard": [[{"text": "x", "callback_data": f"hw:1:{aid}"}]]}}
    chat.press("x", menu)
    return chat.last


def test_each_confirmation_submits_its_own_file(chat, submitted):
    open_card(chat, 11)
    chat.press("📤 Сдать файл в Canvas")
    chat.send_file("first.pdf")
    first = chat.last
    chat.send_file("second.pdf")
    chat.press("✅ Да, сдать", first)
    assert submitted == [(11, "first.pdf")]


def test_buttons_of_an_older_card_use_its_own_assignment(chat, submitted, claude):
    lab = open_card(chat, 11)
    open_card(chat, 12)
    chat.press("📤 Сдать файл в Canvas", lab)
    chat.send_file("lab.pdf")
    chat.press("✅ Да, сдать")
    assert submitted == [(11, "lab.pdf")]


def test_file_for_another_assignment_goes_to_the_tutor(chat, submitted):
    open_card(chat, 11)
    chat.press("📤 Сдать файл в Canvas")
    open_card(chat, 12)
    chat.press("✅ Проверить решение")
    chat.send_file("essay.pdf")
    assert chat.last["text"] == "Ответ"


# ---------------------------------------------------------------- материалы

def test_file_keeps_its_name(chat, canvas, tg):
    canvas.data["/files/5"] = {"id": 5, "display_name": "Лекция 5.pdf", "filename": "%D0%9B+5.pdf", "size": 3,
                              "url": f"{bot.canvas.CANVAS_URL}/download"}
    canvas.data["/download"] = b"pdf"
    canvas.data["/courses/1/files"] = [{"id": 5, "display_name": "Лекция 5.pdf"}]
    chat.send("/files")
    chat.press("Programming")
    chat.send("лекция 5")
    chat.press("📄 Лекция 5.pdf")
    sent = next(params for name, params in tg.calls if name == "sendDocument")
    assert next(iter(sent["files"].values()))[0] == "Лекция 5.pdf"


def test_empty_file_is_explained(chat, canvas, tg):
    canvas.data["/files/5"] = {"id": 5, "display_name": "a.txt", "size": 0, "url": f"{bot.canvas.CANVAS_URL}/download"}
    canvas.data["/download"] = b""
    canvas.data["/courses/1/files"] = [{"id": 5, "display_name": "a.txt"}]
    chat.send("/files")
    chat.press("Programming")
    chat.send("a")
    if "Нашёл" not in chat.last["text"]:
        chat.press("🆕 Последние файлы")
    chat.press("📄 a.txt")
    assert "0 байт" in chat.last["text"]


# ---------------------------------------------------------------- Canvas недоступен

@pytest.mark.parametrize("command", ["/today", "/grades", "/attendance", "/hw"])
def test_canvas_outage_is_named(chat, canvas, command):
    canvas.fail = 503
    chat.send(command)
    assert "Canvas: сейчас не отвечает" in chat.last["text"]


# ---------------------------------------------------------------- фоновые уведомления

def test_grade_is_sent_again_if_telegram_refused(chat, canvas, tg):
    grades = canvas.data["/courses/1/students/submissions"] = []
    chat.run(bot.check_grades(chat.app, db.get(chat.uid)))  # первый прогон запоминает старые оценки
    grades.append({"id": 1, "score": 9, "grade": "9", "graded_at": soon(-1), "assignment": {"name": "Lab", "points_possible": 10}})
    tg.fail["sendMessage"] = (500, "Internal Server Error")
    chat.run(bot._for_user(chat.app, db.get(chat.uid), bot.check_grades))
    assert chat.texts == []
    chat.run(bot.check_grades(chat.app, db.get(chat.uid)))
    chat.run(bot.check_grades(chat.app, db.get(chat.uid)))
    assert len(chat.texts) == 1


def test_reminder_is_sent_again_if_telegram_refused(chat, canvas, tg):
    canvas.data["/planner/items"] = [{"plannable_type": "assignment", "plannable_id": 1, "course_id": 1,
                                      "plannable": {"title": "Lab", "due_at": soon(1)}, "submissions": {}}]
    tg.fail["sendMessage"] = (500, "Internal Server Error")
    chat.run(bot._for_user(chat.app, db.get(chat.uid), bot.check_reminders))
    assert chat.texts == []
    chat.run(bot.check_reminders(chat.app, db.get(chat.uid)))
    chat.run(bot.check_reminders(chat.app, db.get(chat.uid)))
    assert len(chat.texts) == 1


def test_announcement_is_sent_again_if_telegram_refused(chat, canvas, tg):
    news = canvas.data["/announcements"] = []
    chat.run(bot.check_announcements(chat.app, db.get(chat.uid)))
    news += [{"id": i, "title": f"Новость {i}", "message": "x", "posted_at": soon(i - 5), "context_code": "course_1"} for i in (1, 2)]
    tg.fail["sendMessage"] = (500, "Internal Server Error")
    for _ in range(3):
        chat.run(bot._for_user(chat.app, db.get(chat.uid), bot.check_announcements))
    assert ["Новость 1" in t for t in chat.texts] == [True, False]


def test_slow_canvas_does_not_skip_morning_plans(chat, monkeypatch):
    """Рассылка в 08:00 зависла, а план в 08:01 всё равно уходит вовремя."""
    clock = datetime(2026, 12, 22, 7, 59, 30, tzinfo=bot.TZ)
    real_sleep = asyncio.sleep
    served = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock

    async def sleep(seconds):
        nonlocal clock
        clock += timedelta(seconds=seconds)
        await real_sleep(0.001)

    async def send_morning(app, user):
        served.append(user["tg_id"])
        await real_sleep(60)

    db.set_field(chat.uid, "morning", "08:00")
    db.ensure(6, "bob")
    db.set_token(6, TOKEN, "Bob")
    db.set_field(6, "morning", "08:01")
    monkeypatch.setattr(bot, "datetime", Clock)
    monkeypatch.setattr(bot.asyncio, "sleep", sleep)
    monkeypatch.setattr(bot, "send_morning", send_morning)

    async def run():
        loop = asyncio.create_task(bot.morning_loop(chat.app))
        await real_sleep(0.2)
        loop.cancel()

    chat.run(run())
    assert served == [chat.uid, 6]
