#!/usr/bin/env bash
# Базовая защита сервера с ботами (Ubuntu/Debian). Запускать от root вручную:
#   bash harden-server.sh
# Что делает (перед каждым шагом спрашивает):
#   1. вход по SSH только по ключу, без паролей (root — тоже только по ключу);
#   2. файрвол ufw: входящие закрыты, открыт только SSH;
#   3. fail2ban: бан IP после 5 неудачных входов по SSH;
#   4. автоматические обновления безопасности (unattended-upgrades).
# Контейнеры ботов не трогает: Telegram-боты работают через исходящие запросы, входящие порты им не нужны.
# ВАЖНО: не закрывайте текущую SSH-сессию, пока не проверите вход в новом окне.
set -uo pipefail
trap 'echo "❌ Ошибка в строке $LINENO, скрипт остановлен"' ERR
set -e

[ "$(id -u)" = 0 ] || { echo "Запустите от root (sudo bash $0)"; exit 1; }
export DEBIAN_FRONTEND=noninteractive

ask() { read -r -p "$1 [y/N] " a; [[ "$a" =~ ^[YyДд] ]]; }

# на Ubuntu с ssh.socket каталога /run/sshd может не быть, тогда sshd -T/-t падают
mkdir -p /run/sshd && chmod 755 /run/sshd
SSH_PORT=$( (sshd -T 2>/dev/null || true) | awk '/^port /{print $2; exit}')
SSH_PORT=${SSH_PORT:-22}
echo "SSH слушает порт $SSH_PORT"

echo "== Пакеты =="
apt-get update -qq
apt-get install -y -qq ufw fail2ban unattended-upgrades >/dev/null
echo "ufw, fail2ban, unattended-upgrades установлены"

# ---------- 1. SSH только по ключу ----------
echo
echo "== 1. SSH только по ключу =="
KEYS=0
for f in /root/.ssh/authorized_keys /home/*/.ssh/authorized_keys; do
  [ -s "$f" ] && { n=$(grep -cE '^(ssh-|ecdsa-|sk-)' "$f" || true); echo "  $f: ключей $n"; KEYS=$((KEYS + n)); }
done
if [ "$KEYS" -eq 0 ]; then
  echo "❌ На сервере нет ни одного SSH-ключа. Пароль НЕ отключаю, иначе вы потеряете доступ."
elif ask "Отключить вход по паролю (останется только вход по ключу)?"; then
  # 00- — чтобы файл читался раньше 50-cloud-init.conf: в sshd побеждает первое значение
  cat > /etc/ssh/sshd_config.d/00-hardening.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
PermitEmptyPasswords no
MaxAuthTries 3
LoginGraceTime 30
X11Forwarding no
EOF
  if sshd -t; then
    systemctl reload ssh 2>/dev/null || systemctl reload sshd
    echo "✅ Пароли отключены. Проверьте вход в НОВОМ окне, не закрывая это: ssh root@<адрес>"
  else
    rm -f /etc/ssh/sshd_config.d/00-hardening.conf
    echo "❌ Ошибка в конфиге sshd, изменения отменены"
  fi
fi

# ---------- 2. Файрвол ----------
echo
echo "== 2. Файрвол ufw =="
echo "Сейчас слушают снаружи (кроме localhost):"
ss -tulnH 2>/dev/null | awk '{print $1, $5}' | grep -vE '127\.0\.0\.|\[::1\]|%lo' | sort -u | sed 's/^/  /' || true
PUBLISHED=$(docker ps --format '{{.Names}} {{.Ports}}' 2>/dev/null | grep -E '0\.0\.0\.0|:::' || true)
if [ -n "$PUBLISHED" ]; then
  echo "⚠️ У этих контейнеров открыты порты наружу (Docker обходит ufw, их ufw не закроет):"
  echo "$PUBLISHED" | sed 's/^/  /'
fi
if ask "Включить ufw: закрыть все входящие, кроме SSH ($SSH_PORT/tcp)?"; then
  ufw default deny incoming >/dev/null
  ufw default allow outgoing >/dev/null
  ufw limit "$SSH_PORT/tcp" comment 'SSH' >/dev/null
  ufw --force enable >/dev/null
  ufw status verbose
fi

# ---------- 3. fail2ban ----------
echo
echo "== 3. fail2ban =="
if ask "Включить fail2ban для SSH (бан на 1 ч после 5 неудачных попыток за 10 мин)?"; then
  cat > /etc/fail2ban/jail.d/sshd.local <<EOF
[sshd]
enabled  = true
port     = $SSH_PORT
backend  = systemd
maxretry = 5
findtime = 10m
bantime  = 1h
EOF
  systemctl enable --now fail2ban >/dev/null 2>&1
  systemctl restart fail2ban
  sleep 2
  fail2ban-client status sshd || true
fi

# ---------- 4. Автообновления ----------
echo
echo "== 4. Автообновления безопасности =="
if ask "Включить ежедневную установку обновлений безопасности (без автоперезагрузки)?"; then
  cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
EOF
  systemctl enable --now unattended-upgrades >/dev/null 2>&1 || true
  echo "✅ Включено. Проверить: unattended-upgrade --dry-run -d | tail"
fi

echo
if [ -f /var/run/reboot-required ]; then
  echo "⚠️ Нужна перезагрузка: $(tr '\n' ' ' < /var/run/reboot-required.pkgs 2>/dev/null)"
  echo "   Боты поднимутся сами (--restart unless-stopped). Команда: reboot"
fi
echo "Готово."
