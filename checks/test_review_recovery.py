"""No live processes, real archives or external services are used here."""
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import cli
from checks.test_identity import make_identity


@pytest.fixture
def example(tmp_path, monkeypatch):
    profiles = tmp_path / "data" / "profiles"
    identity = make_identity()
    identity.save(profiles)
    notes = profiles / identity.id / "profile" / "demo.txt"
    notes.parent.mkdir(exist_ok=True)
    notes.write_text("sample", encoding="utf-8")
    args = SimpleNamespace(profiles=profiles, archive=str(tmp_path / "sample.sfx"),
                           id=identity.id, purge_profile=False)
    monkeypatch.setattr(cli, "_process_snapshot", lambda: set())
    return args


@pytest.mark.parametrize("command", [cli.cmd_export, cli.cmd_export_all])
def test_archive_write_failure_preserves_previous_backup(example, monkeypatch, command):
    assert command(example) == 0
    path = Path(example.archive)
    before = path.read_bytes()
    original = zipfile.ZipFile.write

    def fail_late(z, name, *args, **kwargs):
        if Path(name).name == "demo.txt":
            raise OSError("disk full")
        return original(z, name, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "write", fail_late)
    with pytest.raises(OSError, match="disk full"):
        command(example)
    assert path.read_bytes() == before
    assert not list(path.parent.glob(".cacer-export-*"))


def test_reimport_keeps_retained_files_and_assigns_new_id(example):
    assert cli.cmd_export(example) == 0
    # Legacy removal only unlinked identity.json, leaving the profile behind.
    (example.profiles / example.id / "identity.json").unlink()
    previous = example.profiles / example.id / "profile" / "demo.txt"
    previous.write_bytes(b"retained")
    assert cli.cmd_import(example) == 0
    published = list(example.profiles.glob("*/identity.json"))
    assert len(published) == 1
    directory = published[0].parent
    assert directory.name != example.id
    assert json.loads(published[0].read_text(encoding="utf-8"))["id"] == directory.name
    assert (directory / "profile" / "demo.txt").read_bytes() == b"sample"
    assert previous.read_bytes() == b"retained"


def test_interrupted_import_never_publishes_identity(example, monkeypatch):
    assert cli.cmd_export(example) == 0
    example.profiles = example.profiles.parent / "fresh"
    original = Path.open

    def fail(path, mode="r", *args, **kwargs):
        if path.name == "demo.txt" and mode == "xb":
            raise OSError("disk full")
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail)
    with pytest.raises(OSError, match="disk full"):
        cli.cmd_import(example)
    assert not list(example.profiles.iterdir())
    assert not list(example.profiles.parent.glob(".cacer-import-*"))


@pytest.mark.parametrize("exited", [False, True])
def test_stop_requires_observed_exit(example, monkeypatch, exited):
    runtime = example.profiles / example.id / "runtime.json"
    state = {"pid": 987654321, "created": 42, "status": "running"}
    runtime.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(cli, "_process_start_time", lambda _: 42)
    release, history = Mock(), Mock()
    monkeypatch.setattr(cli, "_kill_tree", lambda *args: False)
    monkeypatch.setattr(cli, "_pid_alive", lambda pid: not exited)
    monkeypatch.setattr(cli, "_release_proxy", release)
    monkeypatch.setattr(cli, "record_history", history)
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    args = (example.profiles, example.id, state)
    if exited:
        assert cli._stop_one(*args)["stopped"] == example.id
    else:
        with pytest.raises(RuntimeError, match="无法确认"):
            cli._stop_one(*args)
    assert release.called == history.called == exited
    assert runtime.exists() != exited


def test_stop_all_reports_partial_failure(example, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_running_ids", lambda _: ["one", "two"])
    monkeypatch.setattr(cli, "runtime_state", lambda *args: {"pid": 0})
    stop = Mock(side_effect=[RuntimeError("still running"), {"stopped": "two"}])
    monkeypatch.setattr(cli, "_stop_one", stop)
    assert cli.cmd_stop_all(example) == 1
    assert stop.call_count == 2
    assert "one" in json.loads(capsys.readouterr().out)["error"]
