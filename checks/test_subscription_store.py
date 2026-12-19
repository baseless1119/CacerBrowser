"""Local-only tests for subscription IDs, conflict confirmation and atomic metadata."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from core import proxy


def sample(name):
    return "proxies: [{name: " + name + ", type: socks5, server: 127.0.0.1, port: 1}]"


def add(root, name="daily", label="示例", **options):
    return proxy.import_subscription(root, kind="text", value=sample("new"), name=name, label=label, **options)


def test_distinct_files_keep_both_sources(tmp_path):
    for folder in ("a", "b"):
        path = tmp_path / folder / "same.yaml"
        path.parent.mkdir()
        path.write_text(sample(folder), encoding="utf-8")
        proxy.import_subscription(tmp_path, kind="file", value=str(path), label="展示名")
    sources = proxy.list_sources(tmp_path)
    assert len({s["label"] for s in sources}) == 2
    assert {s["name"] for s in sources} == {"same.yaml", "same-2.yaml"}
    assert proxy.node_list(proxy.load_source(tmp_path, "same.yaml"))[0]["name"] == "a"
    assert proxy.node_list(proxy.load_source(tmp_path, "same-2.yaml"))[0]["name"] == "b"


def test_concurrent_default_imports_allocate_distinct_keys(tmp_path):
    with ThreadPoolExecutor(max_workers=4) as pool:
        keys = list(pool.map(lambda i: add(tmp_path, "A" if i % 2 else "a")["name"], range(8)))
    assert len({key.casefold() for key in keys}) == len(proxy.list_sources(tmp_path)) == 8


def test_replace_requires_current_revision_and_removes_stale_indexes(tmp_path, monkeypatch):
    monkeypatch.setattr(proxy, "_fetch", lambda _: sample("original").encode())
    proxy.import_subscription(tmp_path, kind="url", value="https://example.invalid/daily?private=demo", label="原备注")
    proposal = add(tmp_path, conflict="ask")
    assert proposal["conflict"] and proposal["remote"]
    assert "private" not in json.dumps(proposal)
    assert add(tmp_path, conflict="skip")["skipped"]
    assert len(proxy.list_sources(tmp_path)) == 1
    proxy.rename_source(tmp_path, "daily.yaml", "用户修改")
    with pytest.raises(ValueError, match="变化"):
        add(tmp_path, conflict="replace", expected=proposal["revision"])
    revision = add(tmp_path, conflict="ask")["revision"]
    replaced = add(tmp_path, label="", conflict="replace", expected=revision)
    assert replaced["name"] == "daily.yaml"
    assert not proxy.load_urls(tmp_path) and not proxy.load_labels(tmp_path)
    with pytest.raises(ValueError, match="本地文件"):
        proxy.refresh_source(tmp_path, "daily.yaml")


def test_refresh_never_resurrects_deleted_source(tmp_path, monkeypatch):
    monkeypatch.setattr(proxy, "_fetch", lambda _: sample("original").encode())
    proxy.import_subscription(tmp_path, kind="url", value="https://example.invalid/daily", label="原备注")
    assert proxy.refresh_source(tmp_path, "daily.yaml")["label"] == "原备注"

    def interrupted(_):
        proxy.delete_source(tmp_path, "daily.yaml")
        return sample("updated").encode()

    monkeypatch.setattr(proxy, "_fetch", interrupted)
    with pytest.raises(ValueError, match="已移除"):
        proxy.refresh_source(tmp_path, "daily.yaml")
    assert not proxy.list_sources(tmp_path)


@pytest.mark.parametrize("failed_file", ["urls.json", "daily.yaml"])
def test_index_and_file_failure_rolls_back_exactly(tmp_path, monkeypatch, failed_file):
    folder = proxy.subscriptions_dir(tmp_path)
    monkeypatch.setattr(proxy, "_fetch", lambda _: sample("original").encode())
    proxy.import_subscription(tmp_path, kind="url", value="https://example.invalid/daily", label="原备注")
    revision = add(tmp_path, conflict="ask")["revision"]
    saved = {p.name: p.read_bytes() for p in folder.iterdir()}
    write = proxy.write_text_atomic

    def inject(path, text):
        if path.name == failed_file:
            raise OSError("disk full")
        write(path, text)

    monkeypatch.setattr(proxy, "write_text_atomic", inject)
    with pytest.raises(OSError):
        add(tmp_path, conflict="replace", expected=revision)
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == saved


def test_unreadable_index_is_not_silently_reset(tmp_path):
    bad = proxy.subscriptions_dir(tmp_path) / "labels.json"
    bad.write_text("{")
    with pytest.raises(ValueError, match="索引"):
        add(tmp_path)
    assert bad.read_text() == "{"
    assert not (bad.parent / "daily.yaml").exists()
