# selective-dhcp

Автономный инструмент для настройки управляемого DHCP-сервера (`dnsmasq`) на любом уже готовом Debian/Ubuntu-хосте (LXC, VM, Raspberry Pi).
Поддерживает два режима (`network.mode`): безопасный `allowlist` по умолчанию (отвечает строго перечисленным MAC-адресам через `dhcp-ignore=tag:!selective`, живёт параллельно с роутером) и явный `full` (полноценный DHCP на всю сеть при выключенном DHCP на роутере, с общим профилем по умолчанию и отдельным профилем VPN-шлюза для выбранных MAC).
Сам проект не создаёт виртуальные машины и шаблоны Proxmox — целевой Linux-хост предоставляет пользователь.

## Who uses it

Один владелец (домашняя сеть / self-hosting), а также любой пользователь, которому нужно развернуть точечный allowlist DHCP поверх уже существующей домашней LAN.

## Artifact language

Русский (технические термины — в оригинале, если перевод ухудшает точность).

## Repo map

| What | Path |
|---|---|
| Documentation | `README.md` |
| Configuration templates | `config.example.yml`, `inventory.example.yml` |
| Renderer & validator | `scripts/render_config.py` |
| Local installer (no Ansible) | `scripts/install-local.sh` |
| Ansible playbooks | `playbooks/deploy.yml`, `playbooks/status.yml` |
| Tests | `tests/` |
| Agent context | `.ai/` (tracked), `.ai/local/` (gitignored) |

## How to run locally

- Проверка и генерация конфига из шаблона без изменений на целевом хосте:
  `python3 scripts/render_config.py --config config.example.yml`
- Запуск автотестов: `pytest -q`
- Локальная установка прямо на целевом Debian/Ubuntu-хосте:
  `sudo ./scripts/install-local.sh config.yml`
- Удалённая установка по SSH через Ansible:
  `ansible-playbook -i inventory.yml playbooks/deploy.yml`
- Изолированное тестовое окружение на задачу: да (чистые unit-тесты `pytest` без живой сети и root-прав).

## Production

Целевой Linux-хост (например, LXC/VM в домашней сети), указанный в локальном gitignored-файле `inventory.yml`, и его активная служба `dnsmasq` в домашней LAN.
Любая ошибка в DHCP-конфиге потенциально затрагивает домашнюю сеть, поэтому конфиг всегда проходит `dnsmasq --test` перед перезапуском и жёстко ограничен белым списком MAC-адресов.

## Commands

- Lint: `ruff check scripts/ tests/`
- Test: `pytest -q`
- Syntax check (Ansible): `ansible-playbook --syntax-check playbooks/deploy.yml playbooks/status.yml`
- Dry-run render: `python3 scripts/render_config.py --config config.example.yml`
- Code generation: none

## Branches

- Integration / default branch: `develop` (стабильная ветка релизов: `master`; вся разработка идёт в `develop`)
- Branch naming: `feat/<slug>`, `fix/<slug>`, `chore/<slug>` (для мелких правок — напрямую в `develop`)

## Commit convention

Conventional Commits на русском языке:
`feat(render): добавить поддержку нескольких профилей шлюза/DNS`

## Units

Проект единый (монорепозитория с независимыми юнитами нет):

| Unit | Kind | Path | Stack |
|---|---|---|---|
| selective-dhcp | jobs | `.` | Python 3 (>=3.9), Bash, Ansible, dnsmasq |

## Worktree mirror

```lead-worktree
copy config.yml
copy inventory.yml
```
