"""Тесты резервных копий (backup.py): целостность, удаление старых, восстановление, чужой ключ, цикл в боте."""

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.fernet import Fernet

import backup
import db

NOW = datetime(2026, 12, 22, 3, 0, tzinfo=UTC)


@pytest.fixture
def base(tmp_path, monkeypatch):
    """Настоящая база бота с одним подключённым студентом."""
    key = tmp_path / "secret_key"
    key.write_text(Fernet.generate_key().decode())
    data = tmp_path / "data"
    monkeypatch.setattr(db, "SECRET_KEY_FILE", key)
    monkeypatch.setattr(db, "DATA", data)
    monkeypatch.setattr(db, "DB_PATH", data / "bot.db")
    monkeypatch.setattr(backup, "DIR", data / "backups")
    db.init()
    add_student(1, "token-1")
    yield data
    db._conn.close()


def add_student(tg_id: int, token: str) -> None:
    db.ensure(tg_id, f"user{tg_id}")
    db.set_token(tg_id, token, f"Student {tg_id}")


def reopen() -> None:
    """Перезапуск бота."""
    db._conn.close()
    db.init()


def test_copy_is_complete_and_private(base):
    path = backup.create(now=NOW)
    assert path.name == "bot-20261222T030000Z-daily.db"
    assert backup.check(path) == 1
    assert backup.count_tokens(path) == (1, 1)
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert b"token-1" not in path.read_bytes()
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # временных файлов не осталось


def test_copy_sees_only_committed_data(base):
    """Копия во время незаконченной записи: в неё попадает последнее сохранённое состояние."""
    db._conn.execute("UPDATE users SET tg_name='half-written' WHERE tg_id=1")
    path = backup.create(now=NOW)
    db._conn.rollback()
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT tg_name FROM users").fetchone() == ("user1",)


def test_rotation_keeps_newest_and_does_not_mix_kinds(base):
    deploy = backup.create("deploy", now=NOW)
    foreign = backup.DIR / "bot-my-own-copy.db"
    foreign.write_text("руками")
    made = [backup.create(now=NOW + timedelta(days=i)) for i in range(10)]
    assert backup.copies("daily") == made[:-backup.KEEP["daily"] - 1:-1]
    assert deploy.exists()
    assert foreign.exists()


def test_copies_older_than_limit_are_deleted(base):
    old = backup.create("deploy", now=NOW)
    backup.create(now=NOW + timedelta(days=backup.MAX_AGE_DAYS))
    assert old.exists()
    backup.create(now=NOW + timedelta(days=backup.MAX_AGE_DAYS, seconds=1))
    assert not old.exists()


def test_failed_copy_keeps_old_ones(base):
    good = backup.create(now=NOW)
    db.DB_PATH.write_bytes(b"garbage" * 1000)
    with pytest.raises(backup.BackupError):
        backup.create(now=NOW + timedelta(days=60))
    assert list(backup.DIR.iterdir()) == [good]


def test_daily_due(base):
    assert backup.daily_due(NOW)
    backup.create("deploy", now=NOW)
    assert backup.daily_due(NOW)  # копия перед обновлением не заменяет ежедневную
    backup.create(now=NOW)
    assert not backup.daily_due(NOW + timedelta(hours=23, minutes=59))
    assert backup.daily_due(NOW + timedelta(hours=24))
    assert backup.daily_due(NOW - timedelta(days=1))  # часы сервера были сбиты


def test_restore_returns_data_and_saves_current(base):
    copy = backup.create(now=NOW)
    db.forget(1)
    add_student(2, "token-2")
    # журнал от прежней базы не должен попасть в восстановленную
    journal = base / "bot.db-journal"
    journal.write_bytes(b"stale")

    backup.restore(copy.name)
    assert not journal.exists()
    reopen()
    assert db.token(db.get(1)) == "token-1"
    assert db.get(2) is None

    backup.restore(backup.copies("restore")[0].name)  # восстановление можно отменить
    reopen()
    assert db.token(db.get(1)) is None
    assert db.token(db.get(2)) == "token-2"


def test_restore_over_broken_or_missing_database(base):
    copy = backup.create(now=NOW)
    db.DB_PATH.write_bytes(b"garbage" * 1000)
    backup.restore(copy.name)
    reopen()
    assert db.token(db.get(1)) == "token-1"
    assert len(list(base.glob("bot.db.broken-*"))) == 1

    db.DB_PATH.unlink()
    backup.restore(copy.name)
    reopen()
    assert db.token(db.get(1)) == "token-1"


def test_restore_with_another_key_needs_force(base):
    copy = backup.create(now=NOW)
    before = db.DB_PATH.read_bytes()
    db.SECRET_KEY_FILE.write_text(Fernet.generate_key().decode())
    with pytest.raises(backup.BackupError, match="0 из 1"):
        backup.restore(copy.name)
    assert db.DB_PATH.read_bytes() == before
    backup.restore(copy.name, force=True)
    reopen()
    assert db.get(1)["canvas_name"] == "Student 1"
    assert db.token(db.get(1)) is None


def test_restore_refuses_broken_copy(base):
    copy = backup.create(now=NOW)
    copy.write_bytes(copy.read_bytes()[:5000])
    before = db.DB_PATH.read_bytes()
    with pytest.raises(backup.BackupError):
        backup.restore(copy.name, force=True)
    assert db.DB_PATH.read_bytes() == before


def test_cli(base, capsys):
    assert backup.main(["create", "--kind", "deploy"]) == 0
    assert backup.main(["list"]) == 0
    assert "пользователей: 1, токенов подходит к ключу: 1 из 1" in capsys.readouterr().out
    assert backup.main(["restore", "нет-такой.db"]) == 1
    db.DB_PATH.unlink()
    assert backup.main(["create"]) == 1


def test_bot_loop_makes_copy_and_reports_failure_once(base, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "0:test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    import bot

    messages = []
    passes = 0

    async def fake_notify(_bot, text):
        messages.append(text)

    async def fake_sleep(_seconds):
        nonlocal passes
        passes += 1
        if passes == 1:
            assert len(backup.copies("daily")) == 1
            for p in backup.copies():
                p.unlink()
            db.DB_PATH.unlink()  # дальше копия не получится
        elif passes == 4:
            raise asyncio.CancelledError

    class App:
        bot = None

    monkeypatch.setattr(bot, "notify_admins", fake_notify)
    monkeypatch.setattr(bot.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(bot.backup_loop(App))
    assert len(messages) == 1  # три сбоя подряд — одно сообщение
