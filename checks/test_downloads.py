"""History is shared by several independent browser helpers."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import cli, fsutil


def log_one(profiles, name):
    cli._record_download(profiles, filename=name, path="", directory="", size=1,
                         identity_id="env", identity_name="Env", status="completed")


def test_concurrent_download_and_history_writers(tmp_path):
    profiles = tmp_path / "data/profiles"
    barrier = threading.Barrier(10, timeout=10)

    def work(i):
        barrier.wait()
        log_one(profiles, str(i))
        cli.append_history(profiles.parent, {"id": i})

    with ThreadPoolExecutor(max_workers=10) as workers:
        list(workers.map(work, range(10)))
    assert sorted(int(item["filename"]) for item in cli._load_download_records(profiles)) == list(range(10))
    history = (profiles.parent / "history.jsonl").read_text("utf-8").splitlines()
    assert sorted(json.loads(line)["id"] for line in history) == list(range(10))


def test_clear_and_write_share_a_lock(tmp_path, monkeypatch):
    profiles = tmp_path / "data/profiles"
    started = threading.Event()
    proceed = threading.Event()
    load = cli._load_download_records

    def delayed(*args):
        prior = load(*args)
        started.set()
        assert proceed.wait(5)
        return prior

    monkeypatch.setattr(cli, "_load_download_records", delayed)
    with ThreadPoolExecutor(max_workers=2) as executor:
        writing = executor.submit(log_one, profiles, "test")
        assert started.wait(5)
        clearing = executor.submit(cli.cmd_downloads_clear, SimpleNamespace(profiles=profiles))
        try:
            with pytest.raises(TimeoutError):
                with fsutil.file_lock(profiles.parent / "downloads.lock", timeout=0.12):
                    pass
            assert not clearing.done()
        finally:
            proceed.set()
        writing.result()
        clearing.result()
    assert load(profiles) == []


@pytest.mark.parametrize("original", [
    b"{broken", b"{}", b"[null]", b'[{"id":4}]', b'[{"filename":"new"}]',
    b'[{"id":""}]', b'[{"id":"same"},{"id":"same"}]',
])
def test_bad_download_log_is_preserved(tmp_path, original):
    log = tmp_path / "downloads.json"
    log.write_bytes(original)
    log_one(tmp_path / "profiles", "another")
    assert cli.main(["--profiles", str(tmp_path / "profiles"), "downloads-clear"]) == 1
    assert log.read_bytes() == original


@pytest.mark.parametrize("fault", ["locked_log", "missing_stat", "save_failure", "none"])
def test_download_callback_reports_exactly_one_outcome(tmp_path, monkeypatch, fault):
    folder = tmp_path / "Downloads"
    profiles = tmp_path / "data/profiles"
    events, hooks, states = {}, {}, []
    page = SimpleNamespace(on=events.__setitem__, evaluate=lambda _, payload: states.append(payload["state"]))
    context = SimpleNamespace(pages=[page], on=hooks.__setitem__)
    cli._attach_download_persistence(context, folder, profiles_dir=profiles)
    first = events["download"]
    hooks["page"](page)
    assert events["download"] is first

    def save(path):
        Path(path).write_bytes(b"done")
        if fault == "save_failure":
            raise OSError("interrupted")

    def busy():
        raise PermissionError("temporary file busy")

    target = folder / "example.pdf"
    log = profiles.parent / "downloads.json"
    if fault == "locked_log":
        log.parent.mkdir(parents=True)
        log.write_bytes(b'[{"id":"original"}]')
        monkeypatch.setattr(cli, "write_text_atomic", lambda *_: busy())
    with monkeypatch.context() as patch:
        if fault == "missing_stat":
            stat = Path.stat

            def stat_file(path, *args, **kwargs):
                if path == target and path.name in [item.name for item in folder.iterdir()]:
                    raise PermissionError("cannot stat after rename")
                return stat(path, *args, **kwargs)

            patch.setattr(Path, "stat", stat_file)
        first(SimpleNamespace(suggested_filename=target.name, save_as=save, delete=busy))
    events["close"]()
    hooks["page"](page)
    assert events["download"] is not first
    outcome = "failed" if fault == "save_failure" else "completed"
    assert states == ["started", outcome]
    if outcome == "completed":
        assert target.read_bytes() == b"done"
    else:
        assert not target.exists()
    if fault == "locked_log":
        assert log.read_bytes() == b'[{"id":"original"}]'
        return
    record, = cli._load_download_records(profiles)
    assert record["status"] == outcome
    assert record["size"] == {"missing_stat": None, "save_failure": 0}.get(fault, 4)


def test_download_history_retains_latest_200(tmp_path):
    log = tmp_path / "downloads.json"
    log.write_text(json.dumps([{"id": str(i)} for i in range(200)]), encoding="utf-8")
    log_one(tmp_path / "profiles", "latest")
    rows = json.loads(log.read_bytes())
    assert len(rows) == 200 and rows[0]["filename"] == "latest" and rows[-1]["id"] == "198"


def test_concurrent_equal_download_names_and_partial_failure(tmp_path):
    (tmp_path / "same.pdf").write_bytes(b"existing")
    barrier = threading.Barrier(6, timeout=5)

    def work(i):
        def save_as(path):
            Path(path).write_text(str(i))
            barrier.wait()
        return cli._save_download(SimpleNamespace(save_as=save_as), tmp_path, "same.pdf")

    with ThreadPoolExecutor(max_workers=6) as workers:
        paths = list(workers.map(work, range(6)))
    assert len(set(paths)) == 6
    assert [path.read_text() for path in paths] == [str(i) for i in range(6)]
    assert (tmp_path / "same.pdf").read_bytes() == b"existing"

    def fail(path):
        Path(path).write_bytes(b"incomplete")
        raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        cli._save_download(SimpleNamespace(save_as=fail), tmp_path, "partial.pdf")
    assert sorted(tmp_path.iterdir()) == sorted([tmp_path / "same.pdf", *paths])
