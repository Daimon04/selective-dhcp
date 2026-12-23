"""Unit-тесты валидатора и генератора конфига selective-dhcp."""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import render_config  # noqa: E402


def _valid_allowlist_raw() -> dict:
    return {
        "network": {
            "mode": "allowlist",
            "interface": "eth0",
            "subnet": "192.168.0.0/24",
            "lease_time": "10m",
            "authoritative": True,
            "log_dhcp": True,
        },
        "profiles": {
            "vpn_tv": {
                "gateway": "192.168.0.50",
                "dns": ["192.168.0.50"],
            },
            "direct_lan": {
                "gateway": "192.168.0.1",
                "dns": ["192.168.0.53", "1.1.1.1"],
            },
        },
        "devices": [
            {
                "name": "living-room-tv",
                "mac": "02:AA:BB:CC:DD:01",
                "ip": "192.168.0.210",
                "profile": "vpn_tv",
            },
            {
                "name": "kitchen-box",
                "mac": "02:00:00:00:00:02",
                "ip": "192.168.0.211",
                "profile": "direct_lan",
                "lease_time": "30m",
            },
        ],
    }


def _valid_full_raw() -> dict:
    return {
        "network": {
            "mode": "full",
            "interface": "eth0",
            "subnet": "192.168.0.0/24",
            "lease_time": "1h",
            "authoritative": True,
            "log_dhcp": True,
            "pool": {
                "start": "192.168.0.100",
                "end": "192.168.0.200",
            },
            "default_profile": "default_lan",
        },
        "profiles": {
            "default_lan": {
                "gateway": "192.168.0.1",
                "dns": ["192.168.0.1"],
            },
            "vpn_tv": {
                "gateway": "192.168.0.50",
                "dns": ["192.168.0.50"],
            },
        },
        "devices": [
            {
                "name": "living-room-tv",
                "mac": "02:00:00:00:00:01",
                "ip": "192.168.0.210",
                "profile": "vpn_tv",
                "lease_time": "10m",
            },
        ],
    }


def test_example_config_parses_identically_with_pyyaml_and_fallback() -> None:
    example_path = REPO_ROOT / "config.example.yml"
    via_default = render_config.load_yaml_file(example_path, force_fallback=False)
    via_fallback = render_config.load_yaml_file(example_path, force_fallback=True)
    assert via_default == via_fallback
    cfg = render_config.validate_config(via_fallback)
    assert cfg.network.mode == "allowlist"
    rendered = render_config.render_dnsmasq_config(cfg)
    assert "port=0\n" in rendered
    assert "dhcp-ignore=tag:!selective\n" in rendered
    assert "dhcp-range=192.168.0.210,static,255.255.255.0,10m\n" in rendered


def test_allowlist_mode_preserves_safety_invariants_and_multi_profile_options() -> None:
    cfg = render_config.validate_config(_valid_allowlist_raw())
    rendered = render_config.render_dnsmasq_config(cfg)

    assert rendered.endswith("\n")
    assert "port=0" in rendered
    assert "interface=eth0" in rendered
    assert "bind-interfaces" in rendered
    assert "dhcp-authoritative" in rendered
    assert "log-dhcp" in rendered
    assert "dhcp-range=192.168.0.210,static,255.255.255.0,10m" in rendered
    assert "dhcp-ignore=tag:!selective" in rendered

    assert "dhcp-option=tag:direct_lan,3,192.168.0.1" in rendered
    assert "dhcp-option=tag:direct_lan,6,192.168.0.53,1.1.1.1" in rendered
    assert "dhcp-option=tag:vpn_tv,3,192.168.0.50" in rendered
    assert "dhcp-option=tag:vpn_tv,6,192.168.0.50" in rendered

    assert "dhcp-host=02:aa:bb:cc:dd:01,set:selective,set:vpn_tv,192.168.0.210,living-room-tv,10m" in rendered
    assert "dhcp-host=02:00:00:00:00:02,set:selective,set:direct_lan,192.168.0.211,kitchen-box,30m" in rendered


def test_full_mode_renders_pool_default_options_and_device_overrides() -> None:
    cfg = render_config.validate_config(_valid_full_raw())
    rendered = render_config.render_dnsmasq_config(cfg)

    assert "port=0" in rendered
    assert "dhcp-ignore=tag:!selective" not in rendered
    assert "dhcp-range=192.168.0.100,192.168.0.200,255.255.255.0,1h" in rendered
    # Профиль по умолчанию идёт без tag:, чтобы его получали все обычные клиенты
    assert "dhcp-option=3,192.168.0.1" in rendered
    assert "dhcp-option=6,192.168.0.1" in rendered
    assert "dhcp-option=tag:default_lan" not in rendered
    # Профиль vpn_tv переопределяет шлюз и DNS только для помеченных устройств
    assert "dhcp-option=tag:vpn_tv,3,192.168.0.50" in rendered
    assert "dhcp-option=tag:vpn_tv,6,192.168.0.50" in rendered
    assert "dhcp-host=02:00:00:00:00:01,set:vpn_tv,192.168.0.210,living-room-tv,10m" in rendered


def test_full_mode_parses_with_fallback_yaml_parser(tmp_path: Path) -> None:
    yaml_text = """
network:
  mode: full
  interface: eth0
  subnet: 192.168.0.0/24
  lease_time: 1h
  pool:
    start: 192.168.0.100
    end: 192.168.0.200
  default_profile: default_lan

profiles:
  default_lan:
    gateway: 192.168.0.1
    dns:
      - 192.168.0.1
  vpn_tv:
    gateway: 192.168.0.50
    dns:
      - 192.168.0.50

devices:
  - name: living-room-tv
    mac: "02:00:00:00:00:01"
    ip: 192.168.0.210
    profile: vpn_tv
"""
    cfg_path = tmp_path / "full.yml"
    cfg_path.write_text(yaml_text, encoding="utf-8")
    via_default = render_config.load_yaml_file(cfg_path, force_fallback=False)
    via_fallback = render_config.load_yaml_file(cfg_path, force_fallback=True)
    assert via_default == via_fallback
    cfg = render_config.validate_config(via_fallback)
    assert cfg.network.mode == "full"
    assert cfg.network.pool is not None


def test_optional_flags_can_be_disabled() -> None:
    raw = _valid_allowlist_raw()
    raw["network"]["authoritative"] = False
    raw["network"]["log_dhcp"] = False
    rendered = render_config.render_dnsmasq_config(render_config.validate_config(raw))
    assert "dhcp-authoritative" not in rendered
    assert "log-dhcp" not in rendered


@pytest.mark.parametrize(
    "mutator,expected_msg",
    [
        (lambda r: r["network"].update(mode="hybrid"), "Некорректный режим"),
        (
            lambda r: r["network"].update(pool={"start": "192.168.0.100", "end": "192.168.0.200"}),
            "только при network.mode=full",
        ),
        (lambda r: r["devices"][0].update(mac="not-a-mac"), "Некорректный MAC"),
        (
            lambda r: r["devices"][1].update(mac=r["devices"][0]["mac"].lower()),
            "Дублирующийся MAC",
        ),
        (lambda r: r["devices"][1].update(ip=r["devices"][0]["ip"]), "Дублирующийся IP"),
        (lambda r: r["devices"][1].update(name="LIVING-ROOM-TV"), "Дублирующееся имя"),
        (lambda r: r["devices"][0].update(ip="10.0.0.5"), "внутри подсети"),
        (lambda r: r["devices"][0].update(ip="192.168.0.255"), "внутри подсети"),
        (lambda r: r["devices"][0].update(profile="missing_prof"), "неизвестный профиль"),
        (lambda r: r["profiles"]["vpn_tv"].update(gateway="10.0.0.1"), "должен быть хостом внутри"),
        (lambda r: r["profiles"]["vpn_tv"].update(dns=[]), "непустой список 'dns'"),
        (
            lambda r: r["profiles"].update(selective={"gateway": "192.168.0.1", "dns": ["1.1.1.1"]}),
            "зарезервированное",
        ),
        (lambda r: r["network"].update(interface="bad iface!"), "интерфейса"),
        (lambda r: r["network"].update(lease_time="30"), "Слишком короткий"),
        (lambda r: r["network"].update(lease_time="forever"), "Некорректный network.lease_time"),
        (lambda r: r.update(devices=[]), "хотя бы одно устройство"),
    ],
)
def test_allowlist_validation_rejects_invalid_configs(mutator, expected_msg: str) -> None:
    raw = copy.deepcopy(_valid_allowlist_raw())
    mutator(raw)
    with pytest.raises(render_config.ConfigError, match=expected_msg):
        render_config.validate_config(raw)


@pytest.mark.parametrize(
    "mutator,expected_msg",
    [
        (lambda r: r["network"].pop("pool"), "обязателен раздел network.pool"),
        (lambda r: r["network"].pop("default_profile"), "обязателен параметр network.default_profile"),
        (lambda r: r["network"].update(default_profile="unknown"), "не найден в profiles"),
        (
            lambda r: r["network"]["pool"].update(start="192.168.0.200", end="192.168.0.100"),
            "больше network.pool.end",
        ),
        (
            lambda r: r["network"]["pool"].update(start="10.0.0.10", end="10.0.0.20"),
            "должны быть хостами внутри",
        ),
        (
            lambda r: r["devices"][0].update(ip="192.168.0.150"),
            "пересекается с динамическим пулом",
        ),
        (
            lambda r: r["profiles"]["vpn_tv"].update(gateway="192.168.0.120"),
            "не должен попадать в динамический пул",
        ),
    ],
)
def test_full_mode_validation_rejects_invalid_configs(mutator, expected_msg: str) -> None:
    raw = copy.deepcopy(_valid_full_raw())
    mutator(raw)
    with pytest.raises(render_config.ConfigError, match=expected_msg):
        render_config.validate_config(raw)


def test_cli_check_and_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    example_path = REPO_ROOT / "config.example.yml"
    out_file = tmp_path / "out" / "selective-dhcp.conf"

    assert render_config.main(["--config", str(example_path), "--check"]) == 0
    assert "OK [allowlist]: 1 устр." in capsys.readouterr().out

    assert render_config.main(["--config", str(example_path), "--output", str(out_file)]) == 0
    assert out_file.is_file()
    assert "dhcp-ignore=tag:!selective" in out_file.read_text(encoding="utf-8")


def test_cli_missing_file_returns_nonzero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = render_config.main(["--config", str(tmp_path / "does-not-exist.yml")])
    assert rc == 1
    assert "не найден" in capsys.readouterr().err
