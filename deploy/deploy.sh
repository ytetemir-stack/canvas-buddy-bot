#!/usr/bin/env bash
# Обновление Canvas Buddy на сервере. Запускается из GitHub Actions после того, как новые файлы
# скопированы в ~/study-bot/.incoming. Делает бэкап, пересобирает образ, пересоздаёт контейнер,
# проверяет, что бот поднялся, а если нет — откатывает на прошлую версию.
# Базу data/bot.db не меняет, но перед заменой контейнера сохраняет её копию в data/backups (см. backup.py).
# Если копию сделать не удалось, обновление отменяется, старый бот продолжает работать. Из .env один раз переносит SECRET_KEY в отдельный файл $APP/secrets/secret_key
# (права только у пользователя бота), который монтируется в контейнер как /run/secrets/secret_key.
set -euo pipefail

APP="${APP:-$HOME/study-bot}"
NAME="${NAME:-study-bot}"           # имя контейнера
IMAGE="${IMAGE:-study-bot}"         # имя образа
RUN_ARGS="${RUN_ARGS:---restart unless-stopped --env-file $APP/.env -v $APP/data:/app/data}"
# Ограничения контейнера: память, процессор, только чтение кроме data, без повышения прав
LIMITS="${LIMITS:---memory 512m --cpus 1 --pids-limit 200 --read-only --tmpfs /tmp --security-opt no-new-privileges --cap-drop ALL}"
BOT_UID="${BOT_UID:-10001}"
KEEP_BACKUPS="${KEEP_BACKUPS:-5}"
SECRET_FILE="${SECRET_FILE:-$APP/secrets/secret_key}"
MOVE_SECRET="${MOVE_SECRET:-1}"     # 0 — оставить SECRET_KEY в .env как раньше
# Свои параметры (если контейнер запускался иначе) можно задать в ~/study-bot/deploy.conf
[ -f "$APP/deploy.conf" ] && . "$APP/deploy.conf"

IN="$APP/.incoming"
FILES=$(cd "$IN" && ls *.py requirements.txt Dockerfile .env.example 2>/dev/null || true)
[ -n "$FILES" ] || { echo "Нет новых файлов в $IN"; exit 1; }

TS=$(date +%Y%m%d-%H%M%S)
BK="$HOME/study-bot-backups/$TS"
mkdir -p "$BK"
(cd "$APP" && cp -a *.py requirements.txt Dockerfile "$BK"/ 2>/dev/null || true)
echo "Бэкап: $BK"
# держим только последние KEEP_BACKUPS бэкапов
ls -1d "$HOME"/study-bot-backups/*/ 2>/dev/null | sort | head -n -"$KEEP_BACKUPS" | xargs -r rm -rf

docker image inspect "$IMAGE:latest" >/dev/null 2>&1 && docker tag "$IMAGE:latest" "$IMAGE:prev"

# Ключ шифрования токенов: файл вместо переменной окружения. Переменные из --env-file видны
# в `docker inspect` любому, у кого есть доступ к Docker, и попадают во все копии .env.
move_secret() {
  [ "$MOVE_SECRET" = "1" ] || return 0
  local key
  key=$(grep -E '^SECRET_KEY=' "$APP/.env" 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d " \r\"'" || true)
  if [ -n "$key" ]; then
    if [ -s "$SECRET_FILE" ] && [ "$(tr -d ' \r\n' < "$SECRET_FILE")" != "$key" ]; then
      echo "⚠️ SECRET_KEY в .env и $SECRET_FILE разные — ничего не переношу, проверьте вручную"; return 0
    fi
    install -d -m 700 "$(dirname "$SECRET_FILE")"
    ( umask 077; printf '%s\n' "$key" > "$SECRET_FILE.tmp" )
    [ "$(tr -d ' \r\n' < "$SECRET_FILE.tmp")" = "$key" ] || { rm -f "$SECRET_FILE.tmp"; echo "Не удалось записать ключ"; exit 1; }
    mv "$SECRET_FILE.tmp" "$SECRET_FILE"
    sed -i 's/^SECRET_KEY=.*/# SECRET_KEY перенесён в secrets\/secret_key (см. deploy.sh)/' "$APP/.env"
    echo "🔐 SECRET_KEY перенесён из .env в $SECRET_FILE"
  fi
  if [ -s "$SECRET_FILE" ]; then
    chown "$BOT_UID:$BOT_UID" "$SECRET_FILE" && chmod 400 "$SECRET_FILE"
  fi
  # старые копии .env с ключом сводят перенос на нет — предупреждаем
  local copies
  copies=$(grep -rlE '^SECRET_KEY=.+' "$HOME"/study-bot-env-backup* "$HOME"/study-bot-backup* "$HOME"/study-bot-backups "$APP"/.env.* 2>/dev/null || true)
  [ -z "$copies" ] || { echo "⚠️ Ключ ещё лежит в старых копиях .env, удалите их:"; echo "$copies"; }
}

# Копия базы через SQLite backup API: старый бот в это время ещё работает, простой cp мог бы её испортить
backup_db() {
  [ -f "$APP/data/bot.db" ] || { echo "Базы ещё нет, копировать нечего"; return 0; }
  # shellcheck disable=SC2086
  docker run --rm --network none $LIMITS -v "$APP/data:/app/data" --entrypoint python "$IMAGE:latest" \
    backup.py create --kind deploy
}

run() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  local extra=""
  if [ -s "$SECRET_FILE" ]; then
    extra="-v $SECRET_FILE:/run/secrets/secret_key:ro"
    # старый образ (до переноса) умеет читать ключ только из окружения
    [ "${2:-}" = "legacy" ] && extra="-e SECRET_KEY=$(tr -d ' \r\n' < "$SECRET_FILE")"
  fi
  # shellcheck disable=SC2086
  docker run -d --name "$NAME" $RUN_ARGS $extra $LIMITS "$1" >/dev/null
}

healthy() {
  for _ in $(seq 1 12); do
    sleep 5
    [ "$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null)" = "true" ] || return 1
    docker logs "$NAME" 2>&1 | grep -q "Application started" && return 0
  done
  return 1
}

rollback() {
  echo "❌ Бот не поднялся. Последние строки лога:"
  docker logs --tail 40 "$NAME" 2>&1 | grep -viE "token|key|secret" || true
  echo "Откатываю на прошлую версию…"
  (cd "$BK" && cp -a ./* "$APP"/)
  # старый образ работал от root — без ограничений на пользователя
  if docker image inspect "$IMAGE:prev" >/dev/null 2>&1; then LIMITS="--memory 512m --cpus 1"; run "$IMAGE:prev" legacy; fi
  echo "База не откатывалась. Копия, сделанная перед обновлением, лежит в $APP/data/backups"
  exit 1
}

for f in $FILES; do cp "$IN/$f" "$APP/$f"; done
cd "$APP"
# бот в контейнере работает от пользователя $BOT_UID — ему нужен доступ к своей базе
mkdir -p "$APP/data" && chown -R "$BOT_UID:$BOT_UID" "$APP/data" && chmod 700 "$APP/data"
chmod 600 "$APP/.env" 2>/dev/null || true
docker build -q -t "$IMAGE:latest" . || rollback
if ! backup_db; then
  echo "❌ Копия базы не сделана, обновление отменено. Старый бот работает как раньше."
  (cd "$BK" && cp -a ./* "$APP"/) || true
  docker tag "$IMAGE:prev" "$IMAGE:latest" 2>/dev/null || true
  exit 1
fi
move_secret
run "$IMAGE:latest" || rollback
healthy || rollback

echo "✅ Обновлено и работает. Контейнер $NAME, версия ${GITHUB_SHA:-?}"
docker logs --tail 5 "$NAME" 2>&1 | grep -viE "token|key|secret" || true
rm -rf "$IN"
docker image prune -f >/dev/null 2>&1 || true
