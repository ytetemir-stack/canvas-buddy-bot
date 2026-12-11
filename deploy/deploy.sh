#!/usr/bin/env bash
# Обновление Canvas Buddy на сервере. Запускается из GitHub Actions после того, как новые файлы
# скопированы в ~/study-bot/.incoming. Делает бэкап, пересобирает образ, пересоздаёт контейнер,
# проверяет, что бот поднялся, а если нет — откатывает на прошлую версию.
# .env и data/ не трогает.
set -euo pipefail

APP="${APP:-$HOME/study-bot}"
NAME="${NAME:-study-bot}"           # имя контейнера
IMAGE="${IMAGE:-study-bot}"         # имя образа
RUN_ARGS="${RUN_ARGS:---restart unless-stopped --env-file $APP/.env -v $APP/data:/app/data}"
# Ограничения контейнера: память, процессор, только чтение кроме data, без повышения прав
LIMITS="${LIMITS:---memory 512m --cpus 1 --pids-limit 200 --read-only --tmpfs /tmp --security-opt no-new-privileges --cap-drop ALL}"
BOT_UID="${BOT_UID:-10001}"
KEEP_BACKUPS="${KEEP_BACKUPS:-5}"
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

run() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  # shellcheck disable=SC2086
  docker run -d --name "$NAME" $RUN_ARGS $LIMITS "$1" >/dev/null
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
  if docker image inspect "$IMAGE:prev" >/dev/null 2>&1; then LIMITS="--memory 512m --cpus 1"; run "$IMAGE:prev"; fi
  exit 1
}

for f in $FILES; do cp "$IN/$f" "$APP/$f"; done
cd "$APP"
# бот в контейнере работает от пользователя $BOT_UID — ему нужен доступ к своей базе
mkdir -p "$APP/data" && chown -R "$BOT_UID:$BOT_UID" "$APP/data" && chmod 700 "$APP/data"
chmod 600 "$APP/.env" 2>/dev/null || true
docker build -q -t "$IMAGE:latest" . || rollback
run "$IMAGE:latest" || rollback
healthy || rollback

echo "✅ Обновлено и работает. Контейнер $NAME, версия ${GITHUB_SHA:-?}"
docker logs --tail 5 "$NAME" 2>&1 | grep -viE "token|key|secret" || true
rm -rf "$IN"
docker image prune -f >/dev/null 2>&1 || true
