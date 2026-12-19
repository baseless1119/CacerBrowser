"""Lifecycle safety checks. Never start or terminate an OS process in these tests."""
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from checks.test_operations import make_identity
from core import cli, instances
from core.fsutil import file_lock


@pytest.fixture
def sample(tmp_path, monkeypatch):
    profiles = tmp_path / "data" / "profiles"
    ident = make_identity()
    ident.save(profiles)
    monkeypatch.setattr(cli, "_process_start_time", lambda _: 42)
    monkeypatch.setattr(cli, "_pid_alive", lambda *args: True)
    monkeypatch.setattr(cli, "_process_snapshot", lambda: {os.getpid()})
    monkeypatch.setattr(cli, "_release_proxy", Mock())
    monkeypatch.setattr(cli, "_kill_tree", Mock(side_effect=AssertionError("unexpected termination")))
    monkeypatch.setattr(cli.subprocess, "Popen", Mock(return_value=SimpleNamespace(pid=os.getpid(), poll=lambda: None)))
    return SimpleNamespace(profiles=profiles, id=ident.id, no_wait=True,
                           marker=profiles / ident.id / "runtime.json")


def events(sample):
    return [json.loads(line)["event"] for line in
            (sample.profiles.parent / "history.jsonl").read_text("utf-8").splitlines()]


def reserve(sample):
    assert cli.cmd_launch(sample) == 0
    state = instances.read_marker(sample.marker)
    assert state["status"] == "starting" and state["pid"] == os.getpid()
    sample.request_id = state["request_id"]
    assert events(sample) == ["requested"]
    return state


def test_launch_and_close_order(sample, monkeypatch):
    reserve(sample)
    with pytest.raises(ValueError, match="运行中"):
        cli.cmd_launch(sample)
    browser = MagicMock()
    browser.browser.is_connected.return_value = False
    context = MagicMock()
    context.__enter__.return_value = browser
    monkeypatch.setitem(sys.modules, "camoufox.sync_api", SimpleNamespace(Camoufox=lambda **kw: context))
    monkeypatch.setattr(cli, "build_launch_options", lambda *a, **kw: {})
    monkeypatch.setattr(cli, "host_downloads_dir", lambda: sample.profiles.parent)
    monkeypatch.setattr(cli, "_attach_download_persistence", lambda *a, **kw: None)
    assert cli.cmd_run(sample) == 0
    assert not sample.marker.exists()
    assert events(sample) == ["requested", "ready", "closed"]


def test_failure_before_context_retains_no_success(sample, monkeypatch):
    reserve(sample)
    monkeypatch.setattr(cli, "build_launch_options", Mock(side_effect=RuntimeError("fixture")))
    with pytest.raises(RuntimeError, match="fixture"):
        cli.cmd_run(sample)
    assert not sample.marker.exists()
    assert events(sample) == ["requested", "failed"]


def test_dead_helper_before_ready_is_reported_once(sample, monkeypatch):
    reserve(sample)
    monkeypatch.setattr(cli, "_pid_alive", lambda *a: False)
    assert cli.runtime_state(sample.profiles, sample.id) is None
    assert cli.runtime_state(sample.profiles, sample.id) is None
    assert events(sample) == ["requested", "failed"]


def test_late_exit_does_not_clear_new_owner(sample):
    state = reserve(sample)
    state["request_id"] = "another"
    cli._write_runtime(sample.profiles, sample.id, state)
    cli._finish_instance(sample.profiles, sample.id, sample.request_id, "closed")
    assert instances.read_marker(sample.marker) == state
    with pytest.raises(RuntimeError):
        cli._publish_stage(sample.profiles, sample.id, sample.request_id, {"status": "running"})
    assert not cli._release_proxy.called
    assert events(sample) == ["requested"]


@pytest.mark.parametrize("raw", ["{", "null", "{}", '{"pid":-1}', '{"pid":true,"status":"running"}'])
def test_bad_marker_disables_mutations(sample, raw):
    sample.marker.write_text(raw, encoding="utf-8")
    state = cli.runtime_state(sample.profiles, sample.id)
    assert state["status"] == "unknown"
    assert cli._running_ids(sample.profiles) == [sample.id]
    with pytest.raises(ValueError, match="核对"):
        cli.cmd_launch(sample)
    with pytest.raises(RuntimeError):
        cli.cmd_stop(sample)
    assert sample.marker.read_text(encoding="utf-8") == raw
    assert not cli._kill_tree.called


def test_failed_probe_and_open_profile_are_not_stopped(sample, monkeypatch):
    state = reserve(sample)
    monkeypatch.setattr(cli, "_pid_alive", lambda *a: None)
    assert cli.runtime_state(sample.profiles, sample.id)["status"] == "unknown"
    monkeypatch.setattr(cli, "_pid_alive", lambda *a: False)
    monkeypatch.setattr(cli, "profile_busy", lambda _: True)
    assert cli.runtime_state(sample.profiles, sample.id)["status"] == "unknown"
    assert instances.read_marker(sample.marker) == state
    sample.marker.unlink()
    assert cli._running_ids(sample.profiles) == [sample.id]


def test_cancel_is_not_a_successful_launch(sample, monkeypatch):
    state = reserve(sample)
    monkeypatch.setattr(cli, "_kill_tree", lambda *a: True)
    monkeypatch.setattr(cli, "_pid_alive", lambda *a: False)
    assert cli._stop_one(sample.profiles, sample.id, state)["killed"]
    assert not sample.marker.exists()
    assert events(sample) == ["requested", "cancelled"]


def test_wait_timeout_leaves_marker_and_releases_global_lock(sample, monkeypatch):
    sample.no_wait = False
    original = cli.runtime_state
    times = iter((1, 2, 65))

    def probe(*args):
        if sample.marker.exists():
            with file_lock(sample.profiles.parent / ".shadowfox.lock", timeout=0):
                pass
        return original(*args)

    monkeypatch.setattr(cli, "runtime_state", probe)
    monkeypatch.setattr(cli, "time", SimpleNamespace(
        monotonic=lambda: next(times), sleep=lambda _: None, strftime=lambda _: "test"))
    assert cli.cmd_launch(sample) == 1
    assert sample.marker.exists()
    assert events(sample) == ["requested", "timeout"]


def test_reused_pid_does_not_stop_another_process(sample, monkeypatch):
    reserve(sample)
    monkeypatch.setattr(cli, "_process_start_time", lambda _: 99)
    assert cli.cmd_stop(sample) == 1
    assert not cli._kill_tree.called
    assert not sample.marker.exists()


def test_private_window_label_never_written_to_shared_css(tmp_path, monkeypatch):
    from core import engine, launcher
    css = tmp_path / "chrome.css"
    css.write_text("/* base */", encoding="utf-8")
    monkeypatch.setattr(engine, "get_path", lambda _: str(css))
    assert launcher.ensure_engine_chrome_css("PRIVATE_WINDOW_A")
    first = css.read_bytes()
    assert launcher.ensure_engine_chrome_css("PRIVATE_WINDOW_B")
    assert b"PRIVATE_WINDOW" not in first and css.read_bytes() == first
    assert b"PRIVATE_WINDOW_A" in (launcher.profile_dir(tmp_path, "env", "PRIVATE_WINDOW_A")
                                  / "chrome/userChrome.css").read_bytes()
