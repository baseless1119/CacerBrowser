"""Tests for multi-format proxy parsing (TAB YAML, share URIs, Base64, v2rayN DB)."""
from __future__ import annotations

import base64
import json
import sqlite3
from pathlib import Path

from core.proxy import node_list, parse_config_text, parse_v2rayn_db


def test_parse_yaml_tolerates_trailing_tabs():
    raw = "proxies:\n  - name: JP-1\n    type: vless\n    server: 1.2.3.4\n    port: 443\n    network: tcp\t\n"
    cfg = parse_config_text(raw)
    assert [n["name"] for n in node_list(cfg)] == ["JP-1"]


def test_parse_share_uris_and_base64_subscription():
    vmess_obj = {"v": "2", "ps": "美国-VMess", "add": "us.example.com", "port": 443, "id": "11111111-1111-1111-1111-111111111111", "aid": 0, "net": "ws", "tls": "tls", "host": "us.example.com", "path": "/ws"}
    vmess_uri = "vmess://" + base64.b64encode(json.dumps(vmess_obj).encode()).decode()
    vless_uri = "vless://22222222-2222-2222-2222-222222222222@jp.example.com:443?security=reality&sni=www.apple.com&pbk=PUBKEY&sid=abcd&fp=chrome#日本-VLESS"
    trojan_uri = "trojan://secretpass@sg.example.com:443?sni=sg.example.com#新加坡-Trojan"
    ss_uri = "ss://" + base64.b64encode(b"aes-256-gcm:mypass").decode() + "@hk.example.com:8388#香港-SS"
    hy2_uri = "hy2://hy2pass@kr.example.com:443?sni=kr.example.com#韩国-HY2"

    plain = "\n".join([vmess_uri, vless_uri, trojan_uri, ss_uri, hy2_uri])
    cfg = parse_config_text(plain)
    names = [n["name"] for n in node_list(cfg)]
    assert names == ["美国-VMess", "日本-VLESS", "新加坡-Trojan", "香港-SS", "韩国-HY2"]

    b64_sub = base64.b64encode(plain.encode("utf-8")).decode("ascii")
    cfg2 = parse_config_text(b64_sub)
    assert [n["name"] for n in node_list(cfg2)] == names


def test_parse_v2rayn_sqlite_db(tmp_path: Path):
    db = tmp_path / "guiNDB.db"
    conn = sqlite3.connect(db)
    conn.execute(
        """
        CREATE TABLE ProfileItem (
            IndexId TEXT, ConfigType INTEGER, Remarks TEXT, Address TEXT, Port INTEGER,
            Id TEXT, AlterId INTEGER, Security TEXT, Network TEXT, RequestHost TEXT,
            Path TEXT, StreamSecurity TEXT, Sni TEXT, Fingerprint TEXT, PublicKey TEXT,
            ShortId TEXT, Flow TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO ProfileItem VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("1", 5, "日本东京-Reality", "jp2.example.com", 443, "33333333-3333-3333-3333-333333333333",
         0, "none", "tcp", "", "", "reality", "www.microsoft.com", "chrome", "PUB123", "1234", "xtls-rprx-vision"),
    )
    conn.execute(
        "INSERT INTO ProfileItem VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("2", 6, "美国西岸-Trojan", "us2.example.com", 443, "trpass",
         0, "", "tcp", "", "", "tls", "us2.example.com", "", "", "", ""),
    )
    conn.commit()
    conn.close()

    cfg = parse_v2rayn_db(db)
    assert [(p["name"], p["type"]) for p in cfg["proxies"]] == [
        ("日本东京-Reality", "vless"),
        ("美国西岸-Trojan", "trojan"),
    ]
    assert cfg["proxies"][0]["reality-opts"] == {"public-key": "PUB123", "short-id": "1234"}
