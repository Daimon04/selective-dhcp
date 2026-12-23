# Architecture — selective-dhcp

## Overview

`selective-dhcp` — одномодульный декларативный инструмент настройки `dnsmasq` в режиме строгого allowlist DHCP.
Один источник истины (`config.yml`) описывает интерфейс, подсеть, профили маршрутизации (шлюз + DNS) и список разрешённых устройств по MAC-адресу.
Чистый Python-генератор валидирует конфигурацию и рендерит детерминированный файл `/etc/dnsmasq.d/selective-dhcp.conf`, а два тонких слоя доставки (локальный bash-скрипт и Ansible-плейбук) устанавливают пакет, прогоняют `dnsmasq --test` и перезапускают службу.

## Repository structure

```text
selective-dhcp/
├── .ai/                     # Контекст проекта для AI-агентов (.ai/local в gitignore)
├── AGENTS.md                # Правила для AI-агентов
├── README.md                # Документация пользователя и пошаговый гайд
├── config.example.yml       # Шаблон конфигурации (MAC -> профиль/IP)
├── inventory.example.yml    # Шаблон Ansible inventory для удалённой установки
├── scripts/
│   ├── render_config.py     # Валидатор YAML-конфига и рендер dnsmasq.conf
│   └── install-local.sh     # Локальный установщик без Ansible (на целевом хосте)
├── playbooks/
│   ├── deploy.yml           # Удалённый деплой по SSH (Ansible)
│   └── status.yml           # Просмотр leases и последних DHCP-событий (Ansible)
└── tests/
    └── test_render_config.py # Контрактные и негативные unit-тесты генератора
```

## Architecture pattern

- **Единый генератор конфигурации:** вся валидация и генерация `dnsmasq` живёт только в `scripts/render_config.py`. Ни bash-скрипт, ни Ansible-плейбук не собирают строки `dnsmasq.conf` самостоятельно.
- **Поток применения:**
  1. Пользователь редактирует локальный `config.yml` (вне git).
  2. `render_config.py` парсит YAML, проверяет типы, MAC, IPv4, принадлежность подсети, уникальность MAC/IP и ссылки на профили.
  3. Генерируется временный файл `selective-dhcp.conf`.
  4. На целевом хосте ставится пакет `dnsmasq`, проверяется новый конфиг командой `dnsmasq --test --conf-file=<tmp>`, и только при успехе файл атомарно публикуется в `/etc/dnsmasq.d/selective-dhcp.conf`.
  5. Применяется systemd drop-in (`Restart=always`, `RestartSec=3`), служба `dnsmasq` включается и перезапускается.

## Data flow

`config.yml` → `scripts/render_config.py` (валидация + рендер) → временный файл → `dnsmasq --test` → `/etc/dnsmasq.d/selective-dhcp.conf` → `systemctl restart dnsmasq`.

## Cross-cutting

- **Безопасность LAN:**
  - `port=0` всегда отключает встроенный DNS в `dnsmasq`.
  - По умолчанию используется режим `network.mode: allowlist`: `dhcp-range=<ip>,static,<netmask>,<lease>` + `dhcp-ignore=tag:!selective` (любой неизвестный MAC игнорируется).
  - Режим `network.mode: full` включается только явно и требует указать `network.pool` (`start`/`end`) и `network.default_profile`, при этом валидатор запрещает пересечение шлюзов и статических IP устройств с динамическим пулом.
- **Секреты и личные данные:** `config.yml` и `inventory.yml` находятся в `.gitignore`; example-файлы содержат только нейтральные адреса из `192.168.0.0/24` и `02:00:00:00:00:xx`.
- **Зависимости:** `render_config.py` работает на чистом стандартном Python 3 (>=3.9) с опциональным использованием `PyYAML` (если установлен) и встроенным парсером подмножества YAML, чтобы локальная установка не требовала `pip` или `.venv` на целевом LXC.

## Things a newcomer gets wrong

- **`dhcp-range=...,static` обязателен:** без строки `dhcp-range` в режиме `static` `dnsmasq` вообще не включает DHCP-сервер на интерфейсе, даже если заданы `dhcp-host`.
- **Конфликт с роутером:** сам `dhcp-ignore=tag:!selective` защищает квартиру от нашего DHCP, но для самих ТВ нужно также не дать роутеру отвечать им быстрее — на роутерах с `PORT FILTER` достаточно отметить порт ТВ, либо заблокировать/отключить выдачу для этого порта.
- **Два тега у `dhcp-host`:** у каждого устройства вешается общий тег `selective` (разрешает выдачу) и тег его профиля (например, `vpn_tv`, выбирающий `dhcp-option` для шлюза и DNS).

## Planned but not built

- Интеграция со сторонними оркестраторами и создание LXC/VM не планируются: проект намеренно остаётся простым и независимым от гипервизора.
