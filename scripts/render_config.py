#!/usr/bin/env python3
"""Валидатор конфигурации selective-dhcp и генератор конфига dnsmasq.

Поддерживает два режима работы (network.mode):
- allowlist (по умолчанию): отвечает СТРОГО только перечисленным MAC-адресам
  (dhcp-range=...,static + dhcp-ignore=tag:!selective), безопасно живёт рядом с роутером.
- full: полноценный DHCP на всю подсеть (когда DHCP на роутере отключён);
  всем остальным устройствам отдаётся пул network.pool и профиль network.default_profile,
  а перечисленным в devices MAC-адресам — их индивидуальный профиль (например, VPN-шлюз).

Работает на стандартном Python 3.9+ без обязательных внешних пакетов:
если установлен PyYAML — использует его, иначе применяет встроенный парсер
подмножества YAML, достаточного для config.yml.
"""

from __future__ import annotations

import argparse
import ipaddress
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAC_RE = re.compile(r"^[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5}$")
IFACE_RE = re.compile(r"^[a-zA-Z0-9_.:@-]{1,15}$")
TAG_RE = re.compile(r"^[a-zA-Z0-9_-]{1,32}$")
HOSTNAME_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")
LEASE_RE = re.compile(r"^(?:infinite|[0-9]+[smhd]?)$")
RESERVED_TAGS = frozenset({"selective", "known"})
ALLOWED_MODES = frozenset({"allowlist", "full"})


class ConfigError(ValueError):
    """Ошибка формата или валидации config.yml."""


@dataclass(frozen=True)
class PoolConfig:
    start: ipaddress.IPv4Address
    end: ipaddress.IPv4Address


@dataclass(frozen=True)
class NetworkConfig:
    mode: str
    interface: str
    subnet: ipaddress.IPv4Network
    lease_time: str
    authoritative: bool
    log_dhcp: bool
    pool: PoolConfig | None = None
    default_profile: str | None = None


@dataclass(frozen=True)
class ProfileConfig:
    name: str
    gateway: ipaddress.IPv4Address
    dns: tuple[ipaddress.IPv4Address, ...]


@dataclass(frozen=True)
class DeviceConfig:
    name: str
    mac: str
    ip: ipaddress.IPv4Address
    profile: str
    lease_time: str


@dataclass(frozen=True)
class SelectiveDhcpConfig:
    network: NetworkConfig
    profiles: dict[str, ProfileConfig]
    devices: tuple[DeviceConfig, ...]


def _strip_yaml_comment(line: str) -> str:
    """Удалить хвостовой комментарий # вне кавычек."""
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx]
    return line


def _parse_scalar(raw: str) -> Any:
    text = raw.strip()
    if not text:
        return ""
    if (text.startswith('"') and text.endswith('"')) or (
        text.startswith("'") and text.endswith("'")
    ):
        return text[1:-1]
    lower = text.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in ("null", "~"):
        return None
    if re.fullmatch(r"-?[0-9]+", text):
        return int(text)
    return text


def _split_kv(text: str, lineno: int) -> tuple[str, str]:
    in_single = False
    in_double = False
    for idx, ch in enumerate(text):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == ":" and not in_single and not in_double:
            if idx + 1 == len(text) or text[idx + 1].isspace():
                key = text[:idx].strip()
                val = text[idx + 1 :].strip()
                if not key:
                    raise ConfigError(f"Пустой ключ в строке {lineno}")
                return key, val
    raise ConfigError(f"Ожидалась пара 'ключ: значение' в строке {lineno}: {text!r}")


def parse_yaml_fallback(text: str) -> dict[str, Any]:
    """Минимальный парсер подмножества YAML без сторонних зависимостей."""
    tokens: list[tuple[int, int, str]] = []
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        cleaned = _strip_yaml_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue
        if "\t" in cleaned[: len(cleaned) - len(cleaned.lstrip(" \t"))]:
            raise ConfigError(f"Табуляция в отступе не поддерживается (строка {lineno})")
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        tokens.append((lineno, indent, cleaned[indent:]))

    if not tokens:
        return {}

    def parse_block(idx: int, min_indent: int) -> tuple[Any, int]:
        lineno, indent, content = tokens[idx]
        if content.startswith("- ") or content == "-":
            return parse_list(idx, indent)
        return parse_mapping(idx, indent)

    def parse_list(idx: int, list_indent: int) -> tuple[list[Any], int]:
        items: list[Any] = []
        while idx < len(tokens):
            lineno, indent, content = tokens[idx]
            if indent < list_indent:
                break
            if indent > list_indent or not (content.startswith("- ") or content == "-"):
                raise ConfigError(f"Неожиданный отступ списка в строке {lineno}")
            rest = content[1:].strip()
            idx += 1
            if not rest:
                if idx < len(tokens) and tokens[idx][1] > list_indent:
                    child, idx = parse_block(idx, tokens[idx][1])
                    items.append(child)
                else:
                    items.append(None)
                continue
            has_mapping = False
            try:
                key, val = _split_kv(rest, lineno)
                has_mapping = True
            except ConfigError:
                key, val = "", ""
            if has_mapping:
                entry: dict[str, Any] = {}
                if val:
                    entry[key] = _parse_scalar(val)
                elif idx < len(tokens) and tokens[idx][1] > list_indent + 2:
                    entry[key], idx = parse_block(idx, tokens[idx][1])
                else:
                    entry[key] = None
                while idx < len(tokens) and tokens[idx][1] > list_indent:
                    sub_lineno, sub_indent, sub_content = tokens[idx]
                    sub_key, sub_val = _split_kv(sub_content, sub_lineno)
                    idx += 1
                    if sub_val:
                        entry[sub_key] = _parse_scalar(sub_val)
                    elif idx < len(tokens) and tokens[idx][1] > sub_indent:
                        entry[sub_key], idx = parse_block(idx, tokens[idx][1])
                    else:
                        entry[sub_key] = None
                items.append(entry)
            else:
                items.append(_parse_scalar(rest))
        return items, idx

    def parse_mapping(idx: int, map_indent: int) -> tuple[dict[str, Any], int]:
        mapping: dict[str, Any] = {}
        while idx < len(tokens):
            lineno, indent, content = tokens[idx]
            if indent < map_indent:
                break
            if indent > map_indent:
                raise ConfigError(f"Неожиданный отступ в строке {lineno}")
            if content.startswith("- ") or content == "-":
                break
            key, val = _split_kv(content, lineno)
            idx += 1
            if val:
                mapping[key] = _parse_scalar(val)
            elif idx < len(tokens) and tokens[idx][1] > map_indent:
                child, idx = parse_block(idx, tokens[idx][1])
                mapping[key] = child
            else:
                mapping[key] = None
        return mapping, idx

    parsed, next_idx = parse_block(0, tokens[0][1])
    if next_idx != len(tokens):
        raise ConfigError(f"Неразобранный остаток конфигурации со строки {tokens[next_idx][0]}")
    if not isinstance(parsed, dict):
        raise ConfigError("Корень config.yml должен быть YAML-словарём")
    return parsed


def load_yaml_file(path: Path, *, force_fallback: bool = False) -> dict[str, Any]:
    """Прочитать YAML-файл через PyYAML или встроенный парсер."""
    if not path.is_file():
        raise ConfigError(f"Файл конфигурации не найден: {path}")
    text = path.read_text(encoding="utf-8")
    if not force_fallback:
        try:
            import yaml  # type: ignore[import-untyped]
        except ImportError:
            yaml = None
        if yaml is not None:
            try:
                data = yaml.safe_load(text)
            except Exception as exc:
                raise ConfigError(f"Ошибка синтаксиса YAML в {path}: {exc}") from exc
            if data is None:
                return {}
            if not isinstance(data, dict):
                raise ConfigError("Корень config.yml должен быть YAML-словарём")
            return data
    return parse_yaml_fallback(text)


def _validate_lease_time(raw: Any, field: str) -> str:
    text = str(raw).strip()
    if not LEASE_RE.fullmatch(text):
        raise ConfigError(
            f"Некорректный {field}: {raw!r} (ожидается например '10m', '1h', '12h' или 'infinite')"
        )
    if text.isdigit() and int(text) < 120:
        raise ConfigError(f"Слишком короткий {field}: {text}с (минимум 120 секунд)")
    return text


def _validate_ipv4(raw: Any, field: str) -> ipaddress.IPv4Address:
    try:
        return ipaddress.IPv4Address(str(raw).strip())
    except ValueError as exc:
        raise ConfigError(f"Некорректный IPv4 в {field}: {raw!r}") from exc


def _is_host_in_subnet(ip: ipaddress.IPv4Address, subnet: ipaddress.IPv4Network) -> bool:
    return ip in subnet and ip not in (subnet.network_address, subnet.broadcast_address)


def validate_config(raw: dict[str, Any]) -> SelectiveDhcpConfig:
    """Проверить структуру и значения config.yml."""
    if not isinstance(raw, dict):
        raise ConfigError("Конфигурация должна быть словарём")

    net_raw = raw.get("network")
    if not isinstance(net_raw, dict):
        raise ConfigError("Отсутствует обязательный раздел 'network'")

    mode = str(net_raw.get("mode", "allowlist")).strip().lower()
    if mode not in ALLOWED_MODES:
        raise ConfigError(
            f"Некорректный режим network.mode: {mode!r} (допустимы: allowlist, full)"
        )

    interface = str(net_raw.get("interface", "")).strip()
    if not IFACE_RE.fullmatch(interface):
        raise ConfigError(f"Некорректное имя сетевого интерфейса network.interface: {interface!r}")

    subnet_raw = str(net_raw.get("subnet", "")).strip()
    try:
        subnet = ipaddress.IPv4Network(subnet_raw, strict=False)
    except ValueError as exc:
        raise ConfigError(
            f"Некорректная подсеть network.subnet: {subnet_raw!r} (пример: 192.168.0.0/24)"
        ) from exc
    if subnet.prefixlen >= 31:
        raise ConfigError(f"Подсеть network.subnet слишком узкая: {subnet}")

    default_lease = _validate_lease_time(net_raw.get("lease_time", "10m"), "network.lease_time")
    authoritative = bool(net_raw.get("authoritative", True))
    log_dhcp = bool(net_raw.get("log_dhcp", True))

    pool: PoolConfig | None = None
    default_profile: str | None = None
    if mode == "full":
        pool_raw = net_raw.get("pool")
        if not isinstance(pool_raw, dict):
            raise ConfigError(
                "В режиме network.mode=full обязателен раздел network.pool (start и end)"
            )
        pool_start = _validate_ipv4(pool_raw.get("start", ""), "network.pool.start")
        pool_end = _validate_ipv4(pool_raw.get("end", ""), "network.pool.end")
        if not _is_host_in_subnet(pool_start, subnet) or not _is_host_in_subnet(pool_end, subnet):
            raise ConfigError(
                f"Границы network.pool ({pool_start}..{pool_end}) должны быть хостами внутри {subnet}"
            )
        if pool_start > pool_end:
            raise ConfigError(
                f"network.pool.start ({pool_start}) больше network.pool.end ({pool_end})"
            )
        pool = PoolConfig(start=pool_start, end=pool_end)
        default_profile = str(net_raw.get("default_profile", "")).strip()
        if not default_profile:
            raise ConfigError(
                "В режиме network.mode=full обязателен параметр network.default_profile "
                "(профиль по умолчанию для всех остальных устройств в сети)"
            )
    else:
        if net_raw.get("pool") is not None:
            raise ConfigError(
                "Раздел network.pool используется только при network.mode=full "
                "(в режиме allowlist динамический пул запрещён)"
            )

    profiles_raw = raw.get("profiles")
    if not isinstance(profiles_raw, dict) or not profiles_raw:
        raise ConfigError("Раздел 'profiles' должен содержать хотя бы один профиль")

    profiles: dict[str, ProfileConfig] = {}
    for prof_name, prof_val in profiles_raw.items():
        name_str = str(prof_name).strip()
        if not TAG_RE.fullmatch(name_str) or name_str.lower() in RESERVED_TAGS:
            raise ConfigError(f"Некорректное или зарезервированное имя профиля: {name_str!r}")
        if not isinstance(prof_val, dict):
            raise ConfigError(f"Профиль {name_str!r} должен быть словарём")
        gateway = _validate_ipv4(prof_val.get("gateway", ""), f"profiles.{name_str}.gateway")
        if not _is_host_in_subnet(gateway, subnet):
            raise ConfigError(
                f"Шлюз profiles.{name_str}.gateway ({gateway}) должен быть хостом внутри {subnet}"
            )
        if pool is not None and pool.start <= gateway <= pool.end:
            raise ConfigError(
                f"Шлюз profiles.{name_str}.gateway ({gateway}) не должен попадать "
                f"в динамический пул {pool.start}..{pool.end}"
            )
        dns_raw = prof_val.get("dns")
        if isinstance(dns_raw, str):
            dns_list_raw = [dns_raw]
        elif isinstance(dns_raw, list) and dns_raw:
            dns_list_raw = dns_raw
        else:
            raise ConfigError(f"У профиля {name_str!r} должен быть непустой список 'dns'")
        dns_servers = tuple(
            _validate_ipv4(item, f"profiles.{name_str}.dns[{idx}]")
            for idx, item in enumerate(dns_list_raw)
        )
        profiles[name_str] = ProfileConfig(name=name_str, gateway=gateway, dns=dns_servers)

    if default_profile is not None and default_profile not in profiles:
        raise ConfigError(
            f"network.default_profile={default_profile!r} не найден в profiles "
            f"(доступны: {', '.join(sorted(profiles))})"
        )

    network = NetworkConfig(
        mode=mode,
        interface=interface,
        subnet=subnet,
        lease_time=default_lease,
        authoritative=authoritative,
        log_dhcp=log_dhcp,
        pool=pool,
        default_profile=default_profile,
    )

    devices_raw = raw.get("devices")
    if mode == "allowlist":
        if not isinstance(devices_raw, list) or not devices_raw:
            raise ConfigError(
                "В режиме allowlist раздел 'devices' должен содержать хотя бы одно устройство"
            )
    else:
        if devices_raw is None:
            devices_raw = []
        if not isinstance(devices_raw, list):
            raise ConfigError("Раздел 'devices' должен быть списком")

    devices: list[DeviceConfig] = []
    seen_macs: set[str] = set()
    seen_ips: set[ipaddress.IPv4Address] = set()
    seen_names: set[str] = set()

    for idx, dev in enumerate(devices_raw):
        prefix = f"devices[{idx}]"
        if not isinstance(dev, dict):
            raise ConfigError(f"Запись {prefix} должна быть словарём")

        name = str(dev.get("name", "")).strip()
        if not HOSTNAME_RE.fullmatch(name):
            raise ConfigError(
                f"Некорректное имя устройства {prefix}.name: {name!r} (латиница, цифры, дефис)"
            )
        if name.lower() in seen_names:
            raise ConfigError(f"Дублирующееся имя устройства: {name!r}")
        seen_names.add(name.lower())

        mac_raw = str(dev.get("mac", "")).strip()
        if not MAC_RE.fullmatch(mac_raw):
            raise ConfigError(
                f"Некорректный MAC у {name!r}: {mac_raw!r} (ожидается формат aa:bb:cc:dd:ee:ff)"
            )
        mac = mac_raw.lower()
        if mac in seen_macs:
            raise ConfigError(f"Дублирующийся MAC-адрес: {mac}")
        seen_macs.add(mac)

        ip = _validate_ipv4(dev.get("ip", ""), f"{prefix}.ip ({name})")
        if not _is_host_in_subnet(ip, subnet):
            raise ConfigError(
                f"IP устройства {name!r} ({ip}) должен быть хостом внутри подсети {subnet}"
            )
        if pool is not None and pool.start <= ip <= pool.end:
            raise ConfigError(
                f"Статический IP устройства {name!r} ({ip}) пересекается "
                f"с динамическим пулом {pool.start}..{pool.end}"
            )
        if ip in seen_ips:
            raise ConfigError(f"Дублирующийся IP-адрес: {ip}")
        seen_ips.add(ip)

        profile = str(dev.get("profile", "")).strip()
        if profile not in profiles:
            raise ConfigError(
                f"Устройство {name!r} ссылается на неизвестный профиль {profile!r} "
                f"(доступны: {', '.join(sorted(profiles))})"
            )

        lease = _validate_lease_time(
            dev.get("lease_time", default_lease), f"{prefix}.lease_time ({name})"
        )
        devices.append(DeviceConfig(name=name, mac=mac, ip=ip, profile=profile, lease_time=lease))

    return SelectiveDhcpConfig(network=network, profiles=profiles, devices=tuple(devices))


def render_dnsmasq_config(cfg: SelectiveDhcpConfig) -> str:
    """Сформировать детерминированный файл /etc/dnsmasq.d/selective-dhcp.conf."""
    lines: list[str] = [
        "# Сгенерировано selective-dhcp — не редактируйте этот файл вручную.",
        "# Изменяйте config.yml и применяйте повторно.",
        f"# Режим: {cfg.network.mode}",
        "",
        "# Отключаем встроенный DNS (только DHCP)",
        "port=0",
        f"interface={cfg.network.interface}",
        "bind-interfaces",
    ]
    if cfg.network.authoritative:
        lines.append("dhcp-authoritative")
    if cfg.network.log_dhcp:
        lines.append("log-dhcp")

    if cfg.network.mode == "allowlist":
        anchor_ip = cfg.devices[0].ip
        lines.extend(
            [
                "",
                "# Режим allowlist: static + белый список, неизвестные MAC строго игнорируются",
                f"dhcp-range={anchor_ip},static,{cfg.network.subnet.netmask},{cfg.network.lease_time}",
                "dhcp-ignore=tag:!selective",
                "",
                "# Профили шлюза (option 3) и DNS (option 6)",
            ]
        )
    else:
        assert cfg.network.pool is not None
        assert cfg.network.default_profile is not None
        def_prof = cfg.profiles[cfg.network.default_profile]
        def_dns_csv = ",".join(str(ip) for ip in def_prof.dns)
        lines.extend(
            [
                "",
                "# Режим full: полноценный DHCP на всю подсеть (DHCP на роутере должен быть выключен)",
                f"dhcp-range={cfg.network.pool.start},{cfg.network.pool.end},"
                f"{cfg.network.subnet.netmask},{cfg.network.lease_time}",
                "",
                f"# Профиль по умолчанию для остальных устройств ({def_prof.name})",
                f"dhcp-option=3,{def_prof.gateway}",
                f"dhcp-option=6,{def_dns_csv}",
                "",
                "# Индивидуальные профили шлюза (option 3) и DNS (option 6)",
            ]
        )

    for prof_name in sorted(cfg.profiles):
        if cfg.network.mode == "full" and prof_name == cfg.network.default_profile:
            continue
        prof = cfg.profiles[prof_name]
        dns_csv = ",".join(str(ip) for ip in prof.dns)
        lines.append(f"dhcp-option=tag:{prof.name},3,{prof.gateway}")
        lines.append(f"dhcp-option=tag:{prof.name},6,{dns_csv}")

    if cfg.devices:
        lines.extend(["", "# Статические привязки устройств (MAC -> теги -> IP)"])
        for dev in cfg.devices:
            if cfg.network.mode == "allowlist":
                tags = f"set:selective,set:{dev.profile}"
            else:
                tags = f"set:{dev.profile}"
            lines.append(f"dhcp-host={dev.mac},{tags},{dev.ip},{dev.name},{dev.lease_time}")

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Валидация config.yml и генерация /etc/dnsmasq.d/selective-dhcp.conf"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config.yml"),
        help="Путь к YAML-конфигурации (по умолчанию config.yml)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Куда записать сгенерированный конфиг (если не указан — вывод в stdout)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Только проверить конфигурацию без вывода конфига",
    )
    args = parser.parse_args(argv)

    try:
        raw = load_yaml_file(args.config)
        cfg = validate_config(raw)
        rendered = render_dnsmasq_config(cfg)
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        return 1

    if args.check:
        print(
            f"OK [{cfg.network.mode}]: {len(cfg.devices)} устр., {len(cfg.profiles)} проф., "
            f"интерфейс {cfg.network.interface} ({cfg.network.subnet})"
        )
        return 0

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
