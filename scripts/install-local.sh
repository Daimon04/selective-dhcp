#!/usr/bin/env bash
# Локальная установка и применение selective-dhcp прямо на целевом Debian/Ubuntu-хосте (без Ansible).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
CONFIG_FILE="${1:-${REPO_ROOT}/config.yml}"
TARGET_CONF="/etc/dnsmasq.d/selective-dhcp.conf"
DROPIN_DIR="/etc/systemd/system/dnsmasq.service.d"
DROPIN_FILE="${DROPIN_DIR}/restart.conf"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Ошибка: запустите скрипт от root (например: sudo $0 config.yml)" >&2
  exit 1
fi

if [[ ! -f "${CONFIG_FILE}" ]]; then
  echo "Ошибка: файл конфигурации '${CONFIG_FILE}' не найден." >&2
  echo "Скопируйте config.example.yml в config.yml и заполните свои устройства." >&2
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "Ошибка: требуется python3." >&2
  exit 1
fi

TMP_CONF="$(mktemp /tmp/selective-dhcp.XXXXXX.conf)"
trap 'rm -f "${TMP_CONF}"' EXIT

echo "[1/5] Валидация и генерация конфига из ${CONFIG_FILE}..."
python3 "${SCRIPT_DIR}/render_config.py" --config "${CONFIG_FILE}" --output "${TMP_CONF}"

if ! command -v dnsmasq >/dev/null 2>&1; then
  echo "[2/5] Установка пакета dnsmasq..."
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq dnsmasq
else
  echo "[2/5] Пакет dnsmasq уже установлен."
fi

echo "[3/5] Проверка синтаксиса через dnsmasq --test..."
dnsmasq --test --conf-file="${TMP_CONF}"

echo "[4/5] Установка конфигурации и systemd drop-in..."
install -d -m 0755 /etc/dnsmasq.d
install -m 0644 "${TMP_CONF}" "${TARGET_CONF}"

install -d -m 0755 "${DROPIN_DIR}"
cat > "${DROPIN_FILE}" <<'EOF'
[Service]
Restart=always
RestartSec=3
EOF

echo "[5/5] Перезапуск и проверка dnsmasq..."
systemctl daemon-reload
systemctl enable dnsmasq >/dev/null
systemctl restart dnsmasq
systemctl is-active --quiet dnsmasq

echo "Готово: selective-dhcp активен (${TARGET_CONF})."
echo "Просмотр логов DHCP: journalctl -u dnsmasq -f"
echo "Активные аренды:     cat /var/lib/misc/dnsmasq.leases"
