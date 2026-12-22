"""Резервные копии базы data/bot.db: ежедневные (делает сам бот), перед обновлением (deploy.sh) и восстановление.

Копии лежат в data/backups. Токены в них зашифрованы так же, как в базе: без ключа (secrets/secret_key),
которым они были зашифрованы, восстановить подключения студентов нельзя. Ключ в копии не попадает.

Команды (внутри контейнера, см. README):
    python backup.py create [--kind deploy]   сделать копию
    python backup.py list                     показать копии и подходит ли к ним текущий ключ
    python backup.py restore ИМЯ              вернуть базу из копии (бот должен быть остановлен)
"""

import argparse
import os
import re
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

import db

DIR = db.DATA / "backups"
DAILY_KEEP = max(1, int(os.environ.get("BACKUP_KEEP", "7") or 7))  # сколько ежедневных копий хранить
KEEP = {"daily": DAILY_KEEP, "deploy": 5, "restore": 3}  # сколько последних копий каждого вида оставлять
MAX_AGE_DAYS = 30  # старше этого копии удаляются: данные отключившихся студентов не должны лежать вечно
EVERY = timedelta(hours=24)
NAME = re.compile(r"bot-(\d{8}T\d{6})Z-(daily|deploy|restore)\.db")


class BackupError(Exception):
    """Копию нельзя сделать или использовать; текст понятен админу."""


def _parse(path: Path) -> tuple[datetime, str] | None:
    m = NAME.fullmatch(path.name)
    return (datetime.strptime(m[1], "%Y%m%dT%H%M%S").replace(tzinfo=UTC), m[2]) if m else None


def copies(kind: str | None = None) -> list[Path]:
    """Готовые копии, новые первыми. Посторонние файлы в папке не считаются (и не удаляются)."""
    found = [(p, _parse(p)) for p in DIR.glob("bot-*.db")]
    return [p for p, meta in sorted(found, key=lambda x: x[0].name, reverse=True) if meta and kind in (None, meta[1])]


def last_time(kind: str | None = None) -> datetime | None:
    found = copies(kind)
    return _parse(found[0])[0] if found else None


def daily_due(now: datetime | None = None) -> bool:
    last = last_time("daily")
    # копия «из будущего» (сбились часы сервера) не должна отменять новые копии
    return last is None or not timedelta(0) <= (now or datetime.now(UTC)) - last < EVERY


def check(path: Path) -> int:
    """Проверить, что файл — целая база бота. Возвращает число пользователей."""
    try:
        with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as conn:
            result = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                raise BackupError(f"{path.name}: база повреждена ({result})")
            return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    except sqlite3.Error as e:
        raise BackupError(f"{path.name}: не читается как база бота ({e})") from e


def _snapshot(src: Path, dst: Path) -> None:
    """Согласованная копия через SQLite backup API: можно делать при работающем боте, в отличие от cp."""
    # mode=rw, а не ro: после аварийной остановки SQLite должен сам откатить незаконченную запись
    with closing(sqlite3.connect(f"{src.absolute().as_uri()}?mode=rw", uri=True, timeout=30)) as s, \
            closing(sqlite3.connect(dst)) as d:
        s.backup(d)


def _write_checked(src: Path, dst: Path) -> None:
    """Копия появляется под своим именем только целиком записанной и проверенной."""
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.unlink(missing_ok=True)
    try:
        os.close(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        _snapshot(src, tmp)
        check(tmp)
        os.replace(tmp, dst)
    except (sqlite3.Error, OSError) as e:
        raise BackupError(f"Не удалось записать {dst.name}: {e}") from e
    finally:
        tmp.unlink(missing_ok=True)


def prune(kind: str, now: datetime) -> None:
    """Удалить лишние копии этого вида и слишком старые копии всех видов."""
    oldest = now - timedelta(days=MAX_AGE_DAYS)
    extra = copies(kind)[KEEP[kind]:]
    for p in {*extra, *(p for p in copies() if _parse(p)[0] < oldest)}:
        p.unlink(missing_ok=True)


def create(kind: str = "daily", now: datetime | None = None) -> Path:
    now = now or datetime.now(UTC)
    if not db.DB_PATH.is_file():
        raise BackupError(f"Нет базы {db.DB_PATH}")
    DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    dst = DIR / f"bot-{now:%Y%m%dT%H%M%S}Z-{kind}.db"
    _write_checked(db.DB_PATH, dst)
    prune(kind, now)  # только после удачной копии: если копии перестали получаться, старые остаются
    return dst


def count_tokens(path: Path) -> tuple[int, int]:
    """(расшифровываются текущим ключом, всего токенов)."""
    key = db._load_key()
    if not key:
        raise BackupError(f"Нет ключа шифрования ({db.SECRET_KEY_FILE})")
    try:
        fernet = Fernet(key.encode())
    except ValueError as e:
        raise BackupError("Ключ шифрования повреждён или записан не полностью") from e
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as conn:
        tokens = [r[0] for r in conn.execute("SELECT canvas_token FROM users WHERE canvas_token IS NOT NULL")]
    good = 0
    for t in tokens:
        try:
            fernet.decrypt(t.encode())
            good += 1
        except InvalidToken:
            pass
    return good, len(tokens)


def restore(name: str, force: bool = False) -> str:
    """Заменить базу копией. Бот должен быть остановлен. Текущая база перед заменой сохраняется."""
    src = DIR / name if "/" not in name else Path(name)
    if not src.is_file():
        raise BackupError(f"Нет копии {src}")
    users = check(src)
    if not force:
        good, total = count_tokens(src)
        if good < total:
            raise BackupError(f"Текущий ключ расшифровывает {good} из {total} токенов в этой копии: она сделана с другим "
                              "ключом. Верните прежний secrets/secret_key или повторите с --force, тогда этим студентам "
                              "придётся заново подключить Canvas через /connect")

    # сначала рядом с базой готовим проверенную новую, и только потом трогаем текущую
    fresh = db.DATA / "bot.db.restored"
    _write_checked(src, fresh)
    saved = "текущей базы не было"
    if db.DB_PATH.exists():
        try:
            saved = f"прежняя база сохранена: backups/{create('restore').name}"
        except BackupError:  # текущая база битая, её и чиним: сохраняем файл как есть
            broken = db.DATA / f"bot.db.broken-{datetime.now(UTC):%Y%m%dT%H%M%S}Z"
            shutil.copy2(db.DB_PATH, broken)
            saved = f"прежняя база повреждена, файл сохранён как {broken.name}"
    # журнал от прежней базы SQLite применил бы к новой и испортил её
    for suffix in ("-journal", "-wal", "-shm"):
        db.DB_PATH.with_name(db.DB_PATH.name + suffix).unlink(missing_ok=True)
    os.replace(fresh, db.DB_PATH)
    return f"База восстановлена из {src.name}, пользователей: {users}; {saved}"


def _describe(path: Path) -> str:
    try:
        users = check(path)
        good, total = count_tokens(path)
        return f"{path.name}  пользователей: {users}, токенов подходит к ключу: {good} из {total}"
    except BackupError as e:
        return f"{path.name}  ⚠️ {e}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Резервные копии базы Canvas Buddy")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("create", help="сделать копию")
    p.add_argument("--kind", choices=["daily", "deploy"], default="daily")
    sub.add_parser("list", help="показать копии")
    p = sub.add_parser("restore", help="вернуть базу из копии (бот должен быть остановлен)")
    p.add_argument("name", help="имя файла из list")
    p.add_argument("--force", action="store_true", help="восстановить, даже если ключ не подходит к токенам")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "create":
            print(f"Копия базы: backups/{create(args.kind).name}")
        elif args.cmd == "list":
            print("\n".join(_describe(p) for p in copies()) or "Копий пока нет")
        else:
            print(restore(args.name, args.force))
    except BackupError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
