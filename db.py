"""Пользователи бота: зашифрованный токен Canvas, настройки, увиденные оценки, лимит ИИ (SQLite)."""

import json
import os
import sqlite3
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

DATA = Path(os.environ.get("DATA_DIR", "data"))
DB_PATH = DATA / "bot.db"
_lock = threading.Lock()
_conn: sqlite3.Connection | None = None


# Ключ шифрования токенов. Лучше держать его не в .env, а в отдельном файле, который
# монтируется в контейнер только для чтения (Docker secret): так ключ не виден в `docker inspect`,
# в /proc/*/environ и не попадает в копии .env и data/. SECRET_KEY в .env оставлен для совместимости.
SECRET_KEY_FILE = Path(os.environ.get("SECRET_KEY_FILE", "/run/secrets/secret_key"))


def _load_key() -> str:
    if SECRET_KEY_FILE.is_file():
        return SECRET_KEY_FILE.read_text(encoding="utf-8").strip()
    return os.environ.get("SECRET_KEY", "").strip()


def _fernet() -> Fernet:
    key = _load_key()
    os.environ.pop("SECRET_KEY", None)  # не держать копию ключа в окружении процесса
    if not key:
        raise SystemExit(f"Не задан ключ шифрования: нет файла {SECRET_KEY_FILE} и SECRET_KEY в .env. Сгенерировать: "
                         "python3 -c \"import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())\"")
    return Fernet(key.encode())


FERNET: Fernet | None = None


def init() -> None:
    global _conn, FERNET
    FERNET = _fernet()
    DATA.mkdir(parents=True, exist_ok=True)
    _conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    _conn.row_factory = sqlite3.Row
    _conn.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        tg_id INTEGER PRIMARY KEY,
        tg_name TEXT,
        canvas_token TEXT,          -- зашифровано Fernet(SECRET_KEY)
        canvas_name TEXT,
        token_ok INTEGER DEFAULT 1,
        morning TEXT DEFAULT '08:00',  -- '' = выключено
        notify_grades INTEGER DEFAULT 1,
        credits TEXT DEFAULT '{}',
        seen_grades TEXT DEFAULT '{}',
        grades_initialized INTEGER DEFAULT 0,
        ai_day TEXT,
        ai_count INTEGER DEFAULT 0,
        ai_total INTEGER DEFAULT 0,
        blocked INTEGER DEFAULT 0,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS ideas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tg_id INTEGER,
        text TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cols = {r[1] for r in _conn.execute("PRAGMA table_info(users)")}
    if "group_no" not in cols:  # миграция для старых баз
        _conn.execute("ALTER TABLE users ADD COLUMN group_no INTEGER")
    if "ai_mode_until" not in cols:
        _conn.execute("ALTER TABLE users ADD COLUMN ai_mode_until TEXT")
    for col, ddl in {
        "remind_hours": "TEXT DEFAULT '2'",          # за сколько часов напоминать о дедлайне: '2', '24,2', '' = выкл
        "seen_reminders": "TEXT DEFAULT '{}'",       # уже отправленные напоминания: {"assignment:id|часы": due}
        "notify_announce": "INTEGER DEFAULT 1",      # объявления курсов и сообщения преподавателей
        "seen_announce": "TEXT DEFAULT '{}'",
        "announce_initialized": "INTEGER DEFAULT 0",
        "weekly": "INTEGER DEFAULT 1",               # итог недели в воскресенье вечером
    }.items():
        if col not in cols:
            _conn.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
    _conn.commit()


def _exec(sql: str, args=()) -> None:
    with _lock:
        _conn.execute(sql, args)
        _conn.commit()


def get(tg_id: int) -> dict | None:
    with _lock:
        row = _conn.execute("SELECT * FROM users WHERE tg_id=?", (tg_id,)).fetchone()
    return dict(row) if row else None


def ensure(tg_id: int, tg_name: str) -> dict:
    _exec("INSERT INTO users(tg_id, tg_name) VALUES(?, ?) ON CONFLICT(tg_id) DO UPDATE SET tg_name=excluded.tg_name",
          (tg_id, tg_name))
    return get(tg_id)


def all_connected() -> list[dict]:
    with _lock:
        rows = _conn.execute("SELECT * FROM users WHERE canvas_token IS NOT NULL AND token_ok=1 AND blocked=0").fetchall()
    return [dict(r) for r in rows]


def all_users() -> list[dict]:
    with _lock:
        rows = _conn.execute("SELECT * FROM users ORDER BY created_at").fetchall()
    return [dict(r) for r in rows]


def token(user: dict) -> str | None:
    if not user or not user.get("canvas_token"):
        return None
    try:
        return FERNET.decrypt(user["canvas_token"].encode()).decode()
    except InvalidToken:
        return None


def set_token(tg_id: int, tok: str, canvas_name: str) -> None:
    enc = FERNET.encrypt(tok.encode()).decode()
    _exec("UPDATE users SET canvas_token=?, canvas_name=?, token_ok=1, seen_grades='{}', grades_initialized=0, "
          "seen_announce='{}', announce_initialized=0, seen_reminders='{}' "
          "WHERE tg_id=?", (enc, canvas_name, tg_id))


def forget(tg_id: int) -> None:
    """Удалить всё о пользователе, кроме записи о блокировке и счётчика ИИ."""
    _exec("UPDATE users SET canvas_token=NULL, canvas_name=NULL, credits='{}', seen_grades='{}', "
          "grades_initialized=0, seen_announce='{}', announce_initialized=0, seen_reminders='{}' WHERE tg_id=?", (tg_id,))


def set_field(tg_id: int, field: str, value) -> None:
    assert field in {"token_ok", "morning", "notify_grades", "blocked", "grades_initialized", "group_no", "ai_mode_until",
                     "remind_hours", "notify_announce", "announce_initialized", "weekly"}
    _exec(f"UPDATE users SET {field}=? WHERE tg_id=?", (value, tg_id))


def get_json(user: dict, field: str) -> dict:
    try:
        return json.loads(user.get(field) or "{}")
    except ValueError:
        return {}


def set_json(tg_id: int, field: str, value: dict) -> None:
    assert field in {"credits", "seen_grades", "seen_reminders", "seen_announce"}
    _exec(f"UPDATE users SET {field}=? WHERE tg_id=?", (json.dumps(value, ensure_ascii=False), tg_id))


def ai_used_today(user: dict, today: str) -> int:
    return (user.get("ai_count") or 0) if user.get("ai_day") == today else 0


def ai_inc(tg_id: int, today: str) -> None:
    _exec("UPDATE users SET ai_count = CASE WHEN ai_day=? THEN ai_count+1 ELSE 1 END, ai_day=?, "
          "ai_total=ai_total+1 WHERE tg_id=?", (today, today, tg_id))


def add_idea(tg_id: int, text: str) -> int:
    with _lock:
        cur = _conn.execute("INSERT INTO ideas(tg_id, text) VALUES(?, ?)", (tg_id, text))
        _conn.commit()
        return cur.lastrowid


def ideas_today(tg_id: int) -> int:
    with _lock:
        return _conn.execute("SELECT COUNT(*) FROM ideas WHERE tg_id=? AND date(created_at)=date('now')",
                             (tg_id,)).fetchone()[0]


def last_ideas(n: int = 20) -> list[dict]:
    with _lock:
        rows = _conn.execute("SELECT i.*, u.tg_name, u.canvas_name FROM ideas i LEFT JOIN users u ON u.tg_id=i.tg_id "
                             "ORDER BY i.id DESC LIMIT ?", (n,)).fetchall()
    return [dict(r) for r in rows]


def count_users() -> int:
    with _lock:
        return _conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
