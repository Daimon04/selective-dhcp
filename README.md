# selective-dhcp

**Управляемый DHCP-сервер на базе `dnsmasq`, который позволяет раздавать выбранным устройствам по MAC-адресу отдельный шлюз (например, домашний VPN-шлюз) и DNS.**

> **Перед установкой проверьте более простой путь:** если на самом устройстве (например, Android TV, Apple TV или Samsung Tizen) можно стабильно прописать статический IP, шлюз и DNS прямо в меню настроек сети — сделайте это там, тогда эта утилита вам вообще не нужна.
> `selective-dhcp` нужен там, где статику задать нельзя или она слетает (например, телевизоры **LG WebOS** с USB-Ethernet адаптером), либо когда хочется централизованно управлять шлюзом устройств с сервера.

---

## Зачем это нужно и два режима работы

Многие домашние и провайдерские роутеры не умеют выдавать отдельному устройству свой шлюз и DNS по MAC-адресу. `selective-dhcp` решает эту задачу на любом маленьком Linux-хосте (LXC-контейнер в Proxmox, VM или Raspberry Pi — достаточно **256 МБ RAM**), поддерживая **два режима работы** (`network.mode` в `config.yml`):

| Режим | Когда выбирать | Что нужно сделать на роутере |
|---|---|---|
| **`allowlist`** *(по умолчанию)* | Хотите оставить обычный DHCP на роутере для всей квартиры, а этот сервер отвечает **строго только указанным MAC-адресам** (`dhcp-ignore=tag:!selective`). | Запретить роутеру отвечать по DHCP выбранным устройствам — через **`PORT FILTER`** на нужном LAN-порту либо через **MAC-фильтр DHCP** на роутере (работает и по Wi-Fi). |
| **`full`** | На роутере нет ни `PORT FILTER`, ни MAC-фильтра DHCP, и хочется, чтобы `dnsmasq` раздавал адреса **всей сети** (обычным устройствам — шлюз роутера, а выбранным MAC — VPN-шлюз). | **Выключить встроенный DHCP-сервер на роутере.** |

В обоих режимах:
- встроенный DNS в `dnsmasq` **отключён (`port=0`)** — не конфликтует с роутером, Technitium DNS, Pi-hole или AdGuard Home;
- перед применением конфиг всегда проходит проверку `dnsmasq --test`;
- сам проект не создаёт виртуальные машины и шаблоны Proxmox — целевой Debian/Ubuntu-хост вы предоставляете сами.

---

## Быстрый старт

### Шаг 1. Подготовьте любой Linux-хост (Debian / Ubuntu)

Подойдёт любой сервер, VM, Raspberry Pi или отдельный лёгкий LXC-контейнер в Proxmox.

Пример создания минимального LXC-контейнера на Proxmox (выполняется на хосте Proxmox, занимает ~15 секунд):

```bash
TMPL="$(pveam available --section system | awk '/debian-12-standard/ {print $2}' | tail -n 1)"
pveam download local "$TMPL"

pct create 150 "local:vztmpl/$TMPL" \
  --hostname selective-dhcp \
  --storage local-zfs \
  --rootfs local-zfs:2 \
  --cores 1 \
  --memory 256 \
  --swap 128 \
  --net0 name=eth0,bridge=vmbr0,ip=192.168.0.51/24,gw=192.168.0.1 \
  --nameserver 1.1.1.1 \
  --unprivileged 1 \
  --onboot 1 \
  --startup order=15 \
  --start 1
```

*(Замените `150`, `local-zfs`, `192.168.0.51/24` и `192.168.0.1` на свои значения подсети и хранилища.)*

---

### Шаг 2. Заполните `config.yml` (куда добавлять MAC-адреса)

Скопируйте шаблон конфигурации (рабочий `config.yml` добавлен в `.gitignore`, чтобы ваши домашние MAC-адреса и IP не попали в git):

```bash
cp config.example.yml config.yml
```

#### Вариант 1: режим `allowlist` (по умолчанию, параллельно с DHCP роутера)

```yaml
network:
  mode: allowlist
  interface: eth0          # сетевой интерфейс Linux-хоста (проверить: ip -br a)
  subnet: 192.168.0.0/24   # ваша локальная подсеть
  lease_time: 10m          # короткая аренда для быстрого отката при выключении сервера
  authoritative: true
  log_dhcp: true           # логировать DHCP-запросы (удобно для поиска MAC новых устройств)

profiles:
  vpn_tv:
    gateway: 192.168.0.50  # IP вашего VPN-шлюза в LAN
    dns:
      - 192.168.0.50       # DNS для этой группы (можно указать несколько адресов)

# Белый список устройств — ТОЛЬКО этим MAC-адресам сервер будет отвечать!
# Выбирайте IP вне динамического пула DHCP роутера (например, если роутер раздаёт .10-.200,
# берите адреса начиная с .210).
devices:
  - name: living-room-tv
    mac: "02:00:00:00:00:01"
    ip: 192.168.0.210
    profile: vpn_tv

  - name: bedroom-tv
    mac: "02:00:00:00:00:02"
    ip: 192.168.0.211
    profile: vpn_tv
```

#### Вариант 2: режим `full` (полноценный DHCP на всю сеть, без DHCP на роутере)

Используйте, если на роутере нет `PORT FILTER` / MAC-фильтра DHCP. **Перед запуском выключите DHCP на роутере!**

```yaml
network:
  mode: full
  interface: eth0
  subnet: 192.168.0.0/24
  lease_time: 1h
  authoritative: true
  log_dhcp: true
  pool:
    start: 192.168.0.100   # динамический пул для всех остальных устройств квартиры
    end: 192.168.0.200
  default_profile: default_lan

profiles:
  default_lan:             # обычный шлюз и DNS для телефонов/ноутбуков/ПК
    gateway: 192.168.0.1
    dns:
      - 192.168.0.1
  vpn_tv:                  # отдельный шлюз и DNS только для перечисленных ТВ
    gateway: 192.168.0.50
    dns:
      - 192.168.0.50

devices:
  - name: living-room-tv
    mac: "02:00:00:00:00:01"
    ip: 192.168.0.210      # должен быть ВНЕ динамического пула 100..200
    profile: vpn_tv
    lease_time: 10m
```

Проверить конфиг перед применением (без изменений на сервере):

```bash
python3 scripts/render_config.py --config config.yml --check
python3 scripts/render_config.py --config config.yml
```

---

### Шаг 3. Запустите установку

#### Способ А — Локально прямо на целевом Linux-хосте (Ansible не нужен)

Скрипт работает на стандартном `python3` из Debian/Ubuntu — ни `pip`, ни `.venv`, ни Ansible не требуются:

```bash
sudo ./scripts/install-local.sh config.yml
```

#### Способ Б — Удалённо по SSH с Mac / ПК через Ansible

1. Скопируйте шаблон `inventory.example.yml` → `inventory.yml` и укажите IP и пользователя вашего хоста/LXC:

   ```bash
   cp inventory.example.yml inventory.yml
   ```

2. Примените конфигурацию:

   ```bash
   ansible-playbook -i inventory.yml playbooks/deploy.yml
   ```

---

### Шаг 4. Настройка роутера и аварийный откат

- **В режиме `allowlist`:**
  - Если на роутере есть **`PORT FILTER`** (обычно в разделе *Сервисы / LAN → DHCP → Port Filter*), отметьте LAN-порт телевизора — роутер перестанет отвечать этому порту по DHCP и пропустит запрос к `selective-dhcp`.
  - Если на роутере есть **MAC-фильтр DHCP** (Keenetic, MikroTik, OpenWrt, pfSense и др.), запретите выдачу DHCP для MAC-адресов телевизоров — это работает и по Wi-Fi.
  - **Без фильтрации на роутере** два DHCP-сервера будут «гоняться» за ответ, и шлюз на ТВ начнёт случайно прыгать между роутером и VPN.
  - **Быстрый откат (если сервер выключен):** просто снимите фильтр на роутере — благодаря `lease_time: 10m` ТВ сам вернётся на обычный шлюз роутера через несколько минут (или сразу после переподключения кабеля / перезагрузки ТВ).
- **В режиме `full`:**
  - Выключите встроенный DHCP-сервер на роутере (убедитесь, что в сети остался только один DHCP-сервер — `selective-dhcp`).
  - **Быстрый откат:** включите обратно DHCP на роутере и остановите службу `dnsmasq` на сервере (`systemctl stop dnsmasq`).

---

## Как добавить новое устройство и узнать его MAC

1. Подключите устройство к сети (в режиме `allowlist` — в порт/под правилом без DHCP роутера).
2. Посмотрите журнал запросов — MAC устройства появится в логе `dnsmasq`:
   - локально на хосте:
     ```bash
     journalctl -u dnsmasq -n 40 --no-pager
     cat /var/lib/misc/dnsmasq.leases
     ```
   - или удалённо через Ansible:
     ```bash
     ansible-playbook -i inventory.yml playbooks/status.yml
     ```
3. Добавьте новый блок `- name / mac / ip / profile` в `config.yml` и повторно запустите `install-local.sh` или `playbooks/deploy.yml`.

---

## Разработка и тесты

```bash
# Автотесты валидатора и генератора
pytest -q

# Линтер Python
ruff check scripts/ tests/

# Проверка синтаксиса Ansible-плейбуков
ansible-playbook --syntax-check playbooks/deploy.yml playbooks/status.yml
```

---

## Лицензия

Проект распространяется под лицензией [Apache 2.0](LICENSE) — можно свободно использовать, изменять и распространять.

