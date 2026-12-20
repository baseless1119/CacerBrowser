"""Tests for memory optimization modes, global mihomo merging, hibernate tabs, and daemon IPC."""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace

from core import cli, daemon, launcher, proxy


def test_performance_prefs_modes():
    bal = launcher.performance_prefs("balanced", memory_cache_enabled=True)
    assert bal["browser.cache.memory.capacity"] == 65536
    assert bal["dom.ipc.processCount"] == 4
    assert bal["browser.sessionhistory.max_total_viewers"] == 2
    assert bal["browser.tabs.unloadOnLowMemory"] is True

    low = launcher.performance_prefs("low_memory", memory_cache_enabled=True)
    assert low["browser.cache.memory.capacity"] == 32768
    assert low["dom.ipc.processCount"] == 2
    assert low["dom.ipc.processCount.webIsolated"] == 1
    assert low["browser.sessionhistory.max_total_viewers"] == 0

    low_nocache = launcher.performance_prefs("low_memory", memory_cache_enabled=False)
    assert "browser.cache.memory.capacity" not in low_nocache

    assert launcher.performance_prefs("performance", memory_cache_enabled=True) == {}


def test_global_mihomo_merges_multiple_subscriptions():
    configs = {
        "sub_a.yaml": {"proxies": [{"name": "JP-1", "type": "ss", "server": "1.1.1.1", "port": 8388}]},
        "sub_b.yaml": {"proxies": [{"name": "US-1", "type": "trojan", "server": "2.2.2.2", "port": 443}]},
    }
    entries = {
        "env_a": proxy._entry("env_a", "JP-1", 18001, source_name="sub_a.yaml"),
        "env_b": proxy._entry("env_b", "US-1", 18002, source_name="sub_b.yaml"),
    }
    runtime = proxy._shared_runtime_config(
        {}, entries, 19000, "secret", configs_by_source=configs,
    )
    assert len(runtime["proxies"]) == 2
    assert len(runtime["listeners"]) == 2
    by_listener = {item["name"]: item for item in runtime["listeners"]}
    assert by_listener["shadowfox-env_a"]["port"] == 18001
    assert by_listener["shadowfox-env_a"]["proxy"] == "SHADOWFOX-env_a"
    assert by_listener["shadowfox-env_b"]["port"] == 18002
    assert by_listener["shadowfox-env_b"]["proxy"] == "SHADOWFOX-env_b"


def test_hibernated_tabs_roundtrip_filters_unsafe_urls(tmp_path: Path):
    profiles = tmp_path / "profiles"
    (profiles / "env1").mkdir(parents=True)
    saved = daemon.save_hibernated_tabs(
        profiles, "env1",
        [
            "https://example.com/a",
            "about:blank",
            "file:///C:/secret.txt",
            "https://example.com/a",
            "http://localhost:3000/test",
            "javascript:alert(1)",
        ],
    )
    assert saved == 2
    assert daemon.read_hibernated_tabs(profiles, "env1") == [
        "https://example.com/a",
        "http://localhost:3000/test",
    ]
    daemon.clear_hibernated_tabs(profiles, "env1")
    assert daemon.read_hibernated_tabs(profiles, "env1") == []


def test_runtime_prefs_persists_performance_mode(tmp_path: Path, capsys):
    profiles = tmp_path / "data" / "profiles"
    profiles.mkdir(parents=True)
    assert cli.cmd_runtime_prefs(SimpleNamespace(profiles=str(profiles), performance_mode="low_memory")) == 0
    out = json.loads(capsys.readouterr().out.strip())
    assert out["performance_mode"] == "low_memory"
    assert cli.cmd_runtime_prefs(SimpleNamespace(profiles=str(profiles), performance_mode=None)) == 0
    out2 = json.loads(capsys.readouterr().out.strip())
    assert out2["performance_mode"] == "low_memory"


def test_daemon_rpc_ping_and_auth(tmp_path: Path):
    profiles = tmp_path / "data" / "profiles"
    profiles.mkdir(parents=True)
    d = daemon.BrowserDaemon(profiles)

    async def _serve():
        d.server = await asyncio.start_server(d._handle_client, "127.0.0.1", 0)
        port = int(d.server.sockets[0].getsockname()[1])
        state = {"pid": d.pid, "port": port, "token": d.token}
        if d.created is not None:
            state["created"] = d.created
        daemon.daemon_state_path(profiles).write_text(json.dumps(state), encoding="utf-8")
        try:
            await asyncio.wait_for(d.shutdown_event.wait(), timeout=5.0)
        finally:
            d.server.close()
            await d.server.wait_closed()

    t = threading.Thread(target=lambda: asyncio.run(_serve()), daemon=True)
    t.start()
    try:
        # Wait until state file is written
        import time
        for _ in range(50):
            if daemon.daemon_state_path(profiles).is_file():
                break
            time.sleep(0.02)
        pong = daemon.daemon_rpc(profiles, {"action": "ping"}, timeout=2.0)
        assert pong["ok"] is True and pong["count"] == 0
        # Reject wrong token
        raw_state = json.loads(daemon.daemon_state_path(profiles).read_text(encoding="utf-8"))
        import socket
        with socket.create_connection(("127.0.0.1", raw_state["port"]), timeout=2.0) as sock:
            sock.sendall(b'{"action":"ping","token":"wrong"}\n')
            resp = json.loads(sock.recv(4096).decode("utf-8").strip())
        assert resp["ok"] is False
        assert daemon.daemon_rpc(profiles, {"action": "shutdown"}, timeout=2.0)["ok"] is True
    finally:
        t.join(timeout=5.0)
