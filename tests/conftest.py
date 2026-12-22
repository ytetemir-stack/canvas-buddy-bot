"""Бот целиком, без сети: настоящие обработчики, а Telegram, Canvas и Claude подменены.

chat — личный чат студента: chat.send("/today"), chat.press("Кнопка"), chat.texts (что ответил бот)."""

import asyncio
import base64
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from telegram import Update
from telegram.request import HTTPXRequest

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "1:test")
os.environ.setdefault("ANTHROPIC_API_KEY", "test")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ["ADMIN_IDS"] = "999"

import bot as bot_module  # noqa: E402  (сначала нужно окружение)
import canvas as canvas_module  # noqa: E402
import db  # noqa: E402

TOKEN = "1234~" + "A" * 64


class FakeTelegram:
    """Отвечает на запросы бота и помнит их."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.messages: dict[int, dict] = {}
        self.fail: dict[str, tuple[int, str]] = {}  # метод → ошибка на следующий запрос
        self.next_id = 100

    async def do_request(self, request, url, method, request_data=None, **_kw):
        name = url.rsplit("/", 1)[-1]
        params = dict(request_data.parameters) if request_data else {}
        if request_data and request_data.multipart_data:
            params["files"] = request_data.multipart_data
        self.calls.append((name, params))
        code, result = 200, True
        if name in self.fail:
            code, result = self.fail.pop(name)
        elif name == "getMe":
            result = {"id": 1, "is_bot": True, "first_name": "Bot", "username": "test_bot"}
        elif name in ("sendMessage", "sendDocument"):
            self.next_id += 1
            markup = params.get("reply_markup") or {}
            result = {"message_id": self.next_id, "date": int(time.time()), "chat": {"id": params["chat_id"], "type": "private"},
                      "text": params.get("text") or params.get("caption", "")}
            if "inline_keyboard" in markup:
                result["reply_markup"] = markup
            self.messages[self.next_id] = result
        elif name == "editMessageText":
            message = self.messages[params["message_id"]]
            new = {"text": params["text"], "reply_markup": params.get("reply_markup")}
            if new == {"text": message["text"], "reply_markup": message.get("reply_markup")}:
                code, result = 400, "Bad Request: message is not modified"
            else:
                message.update(new)
                result = {k: v for k, v in message.items() if v is not None}
        if code != 200:
            return code, json.dumps({"ok": False, "error_code": code, "description": result}).encode()
        return code, json.dumps({"ok": True, "result": result}).encode()


class FakeCanvas:
    """Ответы Canvas по пути запроса; fail — код ошибки для всех запросов."""

    def __init__(self) -> None:
        self.courses = [{"id": 1, "name": "Programming", "course_code": "IFT101",
                         "enrollments": [{"type": "student", "computed_current_score": 91.5}]}]
        self.data: dict[str, object] = {}
        self.fail: int | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        if self.fail and path != "/courses":
            return httpx.Response(self.fail, json={})
        if path in self.data:
            value = self.data[path]
            return httpx.Response(200, content=value) if isinstance(value, bytes) else httpx.Response(200, json=value)
        if path == "/courses":
            return httpx.Response(200, json=self.courses)
        if path == "/users/self":
            return httpx.Response(200, json={"id": 7, "name": "Студент"})
        return httpx.Response(200, json=[])

    def add_assignment(self, aid: int, name: str) -> None:
        self.data[f"/courses/1/assignments/{aid}"] = {
            "id": aid, "name": name, "submission_types": ["online_upload"], "points_possible": 10.0,
            "html_url": f"{canvas_module.CANVAS_URL}/courses/1/assignments/{aid}"}
        self.data[f"/courses/1/assignments/{aid}/submissions/self"] = {"workflow_state": "unsubmitted"}


class Chat:
    def __init__(self, runner: asyncio.Runner, app, tg: FakeTelegram, uid: int = 5) -> None:
        self.runner, self.app, self.tg, self.uid = runner, app, tg, uid
        self.n = 0
        self.user = {"id": uid, "is_bot": False, "first_name": "Alice", "username": "alice"}

    def run(self, coro):
        return self.runner.run(coro)

    def _update(self, **content) -> Update:
        self.n += 1
        return Update.de_json({"update_id": self.n, **content}, self.app.bot)

    def message(self, **content) -> Update:
        self.n += 1
        text = content.get("text", "")
        if text.startswith("/"):
            content["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
        return self._update(message={"message_id": self.n, "date": int(time.time()), "from": self.user,
                                     "chat": {"id": self.uid, "type": "private", "first_name": "Alice"}, **content})

    def send(self, text: str = "", **content) -> None:
        self.run(self.app.process_update(self.message(**({"text": text} if text else {}), **content)))

    def send_file(self, name: str, mime: str = "application/pdf") -> None:
        self.send(document={"file_id": name, "file_unique_id": name, "file_name": name, "mime_type": mime, "file_size": 5})

    def press(self, label: str, message: dict | None = None) -> None:
        """Нажать кнопку в указанном сообщении или в последнем, где она есть."""
        found = [(m, b) for m in ([message] if message else reversed(self.tg.messages.values()))
                 for row in (m.get("reply_markup") or {}).get("inline_keyboard", []) for b in row if b["text"] == label]
        assert found, f"нет кнопки {label!r}"
        source, button = found[0]
        self.run(self.app.process_update(self._update(callback_query={
            "id": "1", "from": self.user, "chat_instance": "1", "data": button["callback_data"],
            "message": {k: v for k, v in source.items() if v is not None}})))

    @property
    def last(self) -> dict:
        return list(self.tg.messages.values())[-1]

    @property
    def texts(self) -> list[str]:
        return [m["text"] for m in self.tg.messages.values()]


@pytest.fixture
def tg(monkeypatch) -> FakeTelegram:
    fake = FakeTelegram()

    async def do_request(self, *args, **kw):
        return await fake.do_request(self, *args, **kw)

    monkeypatch.setattr(HTTPXRequest, "do_request", do_request)
    return fake


@pytest.fixture
def canvas(monkeypatch) -> FakeCanvas:
    fake = FakeCanvas()
    client = httpx.AsyncClient(base_url=canvas_module.CANVAS_URL, transport=httpx.MockTransport(fake.handle))
    monkeypatch.setattr(canvas_module, "_client", client)
    return fake


@pytest.fixture
def claude(monkeypatch) -> SimpleNamespace:
    """answer — что ответит Claude, requests — что у него спросили."""
    fake = SimpleNamespace(answer="Ответ", requests=[])

    async def run(model, system, messages, tools=None):
        fake.requests.append(list(messages))
        await asyncio.sleep(0)
        return fake.answer

    monkeypatch.setattr(bot_module.tutor, "_run", run)
    return fake


@pytest.fixture
def chat(tg, canvas, claude, tmp_path, monkeypatch):
    """Студент с уже подключённым Canvas."""
    monkeypatch.setenv("SECRET_KEY", base64.urlsafe_b64encode(b"1" * 32).decode())
    monkeypatch.setattr(db, "SECRET_KEY_FILE", tmp_path / "none")
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "bot.db")
    monkeypatch.setattr(db, "_conn", None)
    monkeypatch.setattr(db, "FERNET", None)
    for name in ("_hits", "_strikes", "_muted", "_ai_busy"):
        getattr(bot_module, name).clear()
    monkeypatch.setattr(bot_module, "_ai_sem", None)
    db.init()
    with asyncio.Runner() as runner:
        app = bot_module.build_app()
        runner.run(app.initialize())
        chat = Chat(runner, app, tg)
        db.ensure(chat.uid, "alice")
        db.set_token(chat.uid, TOKEN, "Студент")
        yield chat
        db._conn.close()
