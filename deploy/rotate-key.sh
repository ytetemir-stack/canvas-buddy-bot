#!/usr/bin/env bash
# Смена ключа шифрования токенов (если старый ключ мог утечь). Студентам переподключаться не нужно:
# все токены в базе перешифровываются новым ключом. Запускать на сервере от root:
#   bash rotate-key.sh
# Порядок: бэкап базы и ключа → остановка бота → перешифровка во временном контейнере из образа бота →
# проверка, что все токены расшифровываются новым ключом → замена ключа → запуск бота.
# Если что-то пошло не так, база и ключ возвращаются из бэкапа.
set -euo pipefail

APP="${APP:-$HOME/study-bot}"
NAME="${NAME:-study-bot}"
IMAGE="${IMAGE:-study-bot:latest}"
BOT_UID="${BOT_UID:-10001}"
SECRET_FILE="${SECRET_FILE:-$APP/secrets/secret_key}"
[ -f "$APP/deploy.conf" ] && . "$APP/deploy.conf"

[ -s "$SECRET_FILE" ] || { echo "Нет $SECRET_FILE. Сначала обновите бота через deploy.sh"; exit 1; }
[ -s "$APP/data/bot.db" ] || { echo "Нет базы $APP/data/bot.db"; exit 1; }

TS=$(date +%Y%m%d-%H%M%S)
BK="$APP/secrets/rotate-$TS"
install -d -m 700 "$BK"
NEW="$APP/secrets/secret_key.new"

restore() {
  echo "❌ Ошибка, возвращаю базу и старый ключ"
  cp -a "$BK/bot.db" "$APP/data/bot.db"
  cp -a "$BK/secret_key" "$SECRET_FILE"
  rm -f "$NEW"
  docker start "$NAME" >/dev/null || true
  exit 1
}

echo "Останавливаю бота…"
docker stop "$NAME" >/dev/null
cp -a "$APP/data/bot.db" "$BK/bot.db"
cp -a "$SECRET_FILE" "$BK/secret_key"
trap restore ERR

( umask 077; docker run --rm --entrypoint python "$IMAGE" -c \
  "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" > "$NEW" )
chown "$BOT_UID:$BOT_UID" "$NEW"; chmod 400 "$NEW"

docker run --rm --network none --entrypoint python \
  -v "$APP/data:/app/data" \
  -v "$SECRET_FILE:/run/old:ro" -v "$NEW:/run/new:ro" \
  "$IMAGE" -c '
import sqlite3
from cryptography.fernet import Fernet, MultiFernet
old = Fernet(open("/run/old").read().strip().encode())
new = Fernet(open("/run/new").read().strip().encode())
mf = MultiFernet([new, old])
db = sqlite3.connect("/app/data/bot.db")
rows = db.execute("SELECT rowid, canvas_token FROM users WHERE canvas_token IS NOT NULL").fetchall()
for rid, tok in rows:
    db.execute("UPDATE users SET canvas_token=? WHERE rowid=?", (mf.rotate(tok.encode()).decode(), rid))
db.commit()
for rid, tok in db.execute("SELECT rowid, canvas_token FROM users WHERE canvas_token IS NOT NULL"):
    new.decrypt(tok.encode())  # упадёт, если хоть один токен не перешифрован
print(f"Перешифровано токенов: {len(rows)}")
'

mv "$NEW" "$SECRET_FILE"
trap - ERR
docker start "$NAME" >/dev/null
for _ in $(seq 1 12); do
  sleep 5
  docker logs --since 2m "$NAME" 2>&1 | grep -q "Application started" && break
done
docker logs --since 2m --tail 5 "$NAME" 2>&1 | grep -viE "token|key|secret" || true
echo "✅ Ключ заменён. Бэкап старой базы и ключа: $BK"
echo "   Проверьте бота в Telegram, затем удалите бэкап (в нём старый ключ): rm -rf $BK"
if ls "$APP"/data/backups/bot-*.db >/dev/null 2>&1; then
  echo "⚠️ Копии базы в $APP/data/backups зашифрованы СТАРЫМ ключом: к новому они не подходят, а если старый"
  echo "   ключ утёк, то и опасны. Удалите их: rm -f $APP/data/backups/bot-*.db"
  echo "   Новую копию бот сделает сам в течение часа."
fi
