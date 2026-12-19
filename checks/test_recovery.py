"""Local data lifecycle. All profiles and archives are synthetic."""
import json
import zipfile
from pathlib import Path

import pytest

from checks.test_operations import make_identity
from core import cli, recovery
from core.identity import Identity


@pytest.fixture
def sample(tmp_path):
    profiles = tmp_path / "data/profiles"
    env = make_identity()
    env.disabled_extensions = ["one"]
    env.save(profiles)
    folder = profiles / env.id / "profile"
    folder.mkdir()
    (folder / "demo.txt").write_bytes(b"kept")
    return profiles, env


def run(profiles, *args):
    return cli.main(["--profiles", str(profiles), *map(str, args)])


def test_malformed_neighbors_are_visible_read_only(sample, capsys, monkeypatch):
    profiles, env = sample
    monkeypatch.setattr(cli, "_process_snapshot", lambda: set())
    bad_fields = [
        {"id": env.id}, {"name": {}}, {"created_at": 0}, {"network": []},
        {"note": 5}, {"network": {"proxy_node": {}}}, {"engine": []},
        {"geo": {**env.to_dict()["geo"], "languages": [{}]}},
        {"disabled_extensions": ["ok", False]}, {"sort_order": float("inf")},
        {"name": "\ud800"}, {"launcher": "invalid"},
    ]
    configs = [json.dumps({**env.to_dict(), "id": f"bad{i}", **fields})
               for i, fields in enumerate(bad_fields)] + ["{", "[]", "[" * 1500 + "]" * 1500]
    for i, raw in enumerate(configs):
        folder = profiles / f"bad{i}"
        folder.mkdir()
        (folder / "identity.json").write_text(raw, encoding="utf-8")
    (profiles / "bad1/runtime.json").write_text("{", encoding="utf-8")
    assert run(profiles, "list") == 0
    valid, *damaged = json.loads(capsys.readouterr().out)
    assert valid["id"] == env.id and not valid.get("damaged")
    assert len(damaged) == len(configs)
    for row in damaged:
        i = int(row["id"].removeprefix("bad"))
        assert row["damaged"] and row["name"] == "配置异常" and not row["proxy_server"]
        assert row["status"] == ("unknown" if i == 1 else "stopped")
        assert (profiles / row["id"] / "identity.json").read_text(encoding="utf-8") == configs[i]
    assert recovery.next_sort_order(profiles) == 1


def test_broken_configuration_can_be_repaired_from_verified_backup(sample, tmp_path, capsys):
    profiles, env = sample
    pack = tmp_path / "all.zip"
    assert run(profiles, "export-all", "--archive", pack) == 0
    capsys.readouterr()
    original = pack.read_bytes()
    path = profiles / env.id / "identity.json"
    path.write_bytes(b"{")
    assert run(profiles, "export-all", "--archive", pack) == 1
    assert pack.read_bytes() == original and path.read_bytes() == b"{"
    capsys.readouterr()
    assert run(profiles, "preview-restore", "--archive", pack) == 0
    plan = json.loads(capsys.readouterr().out)
    assert run(profiles, "import-all", "--archive", pack, "--token", plan["token"]) == 0
    assert Identity.load(path).to_dict() == env.to_dict()


def test_legacy_recovery_rechecks_open_profile_without_marker(sample, tmp_path, monkeypatch):
    profiles, env = sample
    item = profiles / env.id / "identity.json"
    pack = tmp_path / "legacy.sfx"
    with zipfile.ZipFile(pack, "w") as archive:
        archive.write(item, "identity.json")
    item.unlink()
    assert recovery.inventory(profiles)[0]["valid"]
    monkeypatch.setattr(recovery, "profile_busy", lambda source: True)
    assert not recovery.inventory(profiles)[0]["valid"]
    with pytest.raises(ValueError, match="退出"):
        recovery.restore(profiles, "legacy", env.id, archive=pack)
    assert not item.exists()


def test_snapshot_retention_ignores_unreadable_folders_and_keeps_latest(sample):
    profiles, env = sample
    snapshots = profiles.parent / "backups"
    def snapshot(year):
        folder = snapshots / f"{env.id}-{year}0101000000-1234abcd"
        folder.mkdir(parents=True)
        (folder / "identity.json").write_text(json.dumps(env.to_dict()), encoding="utf-8")
        return folder
    latest = snapshot(2010)  # a clock adjustment cannot prune the new snapshot
    first, second, third, damaged = (snapshot(year) for year in range(2020, 2024))
    (damaged / "identity.json").write_bytes(b"{")
    recovery.prune_snapshots(profiles, latest)
    assert not first.exists()
    assert set(snapshots.iterdir()) == {latest, second, third, damaged}


def test_failed_reorder_restores_original_bytes_and_keeps_extra_metadata(sample, monkeypatch):
    profiles, env = sample
    first = profiles / env.id / "identity.json"
    other = make_identity()
    other.id = "other"
    other.sort_order = 1
    other.save(profiles)
    second = profiles / other.id / "identity.json"
    second.write_text(json.dumps({**other.to_dict(), "future": "kept"}), encoding="utf-8")
    before = first.read_bytes(), second.read_bytes()
    write = cli.write_bytes_atomic

    def busy(path, payload):
        if path == first:
            raise PermissionError("busy")
        write(path, payload)

    args = ("reorder", "--ids", f"{other.id},{env.id}")
    with monkeypatch.context() as patch:
        patch.setattr(cli, "write_bytes_atomic", busy)
        assert run(profiles, *args) == 1
    assert (first.read_bytes(), second.read_bytes()) == before
    assert run(profiles, *args) == 0
    assert json.loads(second.read_bytes())["future"] == "kept"
    assert [Identity.load(p).sort_order for p in (first, second)] == [1, 0]


@pytest.mark.parametrize("event", ["edited", "collision", "success"])
def test_clone_checks_source_and_never_merges_profile_data(sample, monkeypatch, event):
    profiles, env = sample
    copy = make_identity()
    copy.id, copy.name = "duplicate", "New"
    if event == "collision":
        existing = profiles / copy.id / "profile"
        existing.mkdir(parents=True)
        (existing / "original").write_bytes(b"kept")

    def generate(*args, **kwargs):
        assert not kwargs["persist"]
        if event == "edited":
            env.name = "Other"
            env.save(profiles)
        return copy

    monkeypatch.setattr(cli, "create_identity", generate)
    assert run(profiles, "clone", env.id, "New") == int(event != "success")
    path = profiles / copy.id / "identity.json"
    if event == "success":
        assert Identity.load(path).disabled_extensions == ["one"]
        assert not (path.parent / "profile").exists()
    else:
        assert not path.exists()
        if event == "collision":
            assert (existing / "original").read_bytes() == b"kept"


@pytest.mark.parametrize("single", [True, False])
def test_unreadable_directory_never_replaces_backup(sample, tmp_path, monkeypatch, single):
    profiles, env = sample
    target = tmp_path / "previous.zip"
    target.write_bytes(b"original")
    blocked = profiles / env.id / "profile/private"
    blocked.mkdir()
    scan = cli.os.scandir

    def fail(path):
        if isinstance(path, (str, Path)) and Path(path) == blocked:
            raise PermissionError("access denied")
        return scan(path)

    monkeypatch.setattr(cli.os, "scandir", fail)
    cmd = ["export", env.id] if single else ["export-all", "--archive"]
    assert run(profiles, *cmd, target) == 1
    assert target.read_bytes() == b"original"
    assert not list(target.parent.glob(".cacer-export-*"))


def test_export_protects_other_profiles_and_skips_mirrors(sample):
    profiles, env = sample
    target = profiles / "other" / "identity.json"
    assert run(profiles, "export", env.id, target) == 1
    assert not target.exists()
    for name in ["extensions", ".extension-sync-leftover", "cache2"]:
        d = profiles / env.id / "profile" / name
        d.mkdir()
        (d / "omit.txt").write_text("not portable")
    pack = profiles.parent / "packs/test.zip"
    assert run(profiles, "export-all", "--archive", pack) == 0
    with zipfile.ZipFile(pack) as z:
        assert all(not name.endswith("omit.txt") for name in z.namelist())
        assert len(z.namelist()) == 2


@pytest.mark.parametrize("name,value", [
    ("settings.json", "{"), ("subscriptions/urls.json", "[]"),
    ("subscriptions/labels.json", '{"key": 42}'), ("extensions/registry.json", '[{"slug":"one"}]'),
])
def test_preview_rejects_broken_shared_configuration(sample, tmp_path, name, value):
    profiles, _ = sample
    pack = tmp_path / "invalid.zip"
    with zipfile.ZipFile(pack, "w") as z:
        z.writestr(name, value)
    assert run(profiles, "preview-restore", "--archive", pack) == 1
    assert not (profiles.parent / name).exists()


def test_id_mismatch_blocks_single_export(sample, tmp_path):
    profiles, env = sample
    source = profiles / env.id / "identity.json"
    invalid = dict(env.to_dict(), id="other")
    source.write_text(json.dumps(invalid), encoding="utf-8")
    target = tmp_path / "export.sfx"
    assert run(profiles, "export", env.id, target) == 1
    assert not target.exists()


def test_discard_excludes_from_backup_and_restores_entire_directory(sample, tmp_path):
    profiles, env = sample
    assert run(profiles, "delete", env.id) == 0
    assert not (profiles / env.id).exists()
    [entry] = recovery.inventory(profiles)
    assert entry["kind"] == "trash" and entry["valid"]
    retained = profiles / "old" / "profile"
    retained.mkdir(parents=True)
    (retained / "private.txt").write_bytes(b"legacy")
    assert run(profiles, "export-all", "--archive", tmp_path / "all.zip") == 0
    with zipfile.ZipFile(tmp_path / "all.zip") as archive:
        assert not any("private" in name or "demo" in name or "identity" in name for name in archive.namelist())
    assert run(profiles, "recovery-restore", "trash", entry["key"]) == 0
    assert (profiles / env.id / "profile/demo.txt").read_bytes() == b"kept"
    assert Identity.load(profiles / env.id / "identity.json").disabled_extensions == ["one"]
    assert [item["kind"] for item in recovery.inventory(profiles)] == ["legacy"]


def test_restore_collision_never_overwrites_and_purge_is_scoped(sample):
    profiles, env = sample
    removed = recovery.discard(profiles, env.id, False)
    env.name = "Other"
    env.save(profiles)
    with pytest.raises(ValueError):
        recovery.restore(profiles, "trash", removed["key"])
    copy = recovery.restore(profiles, "trash", removed["key"], as_copy=True)
    assert copy.id != env.id
    assert (profiles / copy.id / "profile/demo.txt").read_bytes() == b"kept"
    assert Identity.load(profiles / env.id / "identity.json").name == "Other"
    with pytest.raises(ValueError):
        recovery.purge(profiles, "trash", "../profiles")
    assert run(profiles, "recovery-purge", "trash", removed["key"]) == 0
    assert recovery.inventory(profiles) == []
    assert len(list(profiles.iterdir())) == 2


def test_legacy_claim_needs_matching_configuration(sample, tmp_path):
    profiles, env = sample
    (profiles / env.id / "identity.json").unlink()
    pack = tmp_path / "original.sfx"
    for expected, key in [(1, "other"), (0, env.id)]:
        with zipfile.ZipFile(pack, "w") as archive:
            archive.writestr("identity.json", json.dumps({**env.to_dict(), "id": key}))
            archive.writestr("profile/demo.txt", "do not overwrite")
        assert run(profiles, "recovery-restore", "legacy", env.id, "--archive", pack) == expected
        assert (profiles / env.id / "identity.json").exists() == (expected == 0)
    assert (profiles / env.id / "profile/demo.txt").read_bytes() == b"kept"


def test_rebuild_edit_has_single_commit_and_recoverable_snapshot(sample, monkeypatch):
    profiles, env = sample
    before = (profiles / env.id / "identity.json").read_bytes()
    args = ("rebuild", env.id, "--name", "New", "--disabled-extensions", "two")
    def fail(*args, **kwargs):
        raise ValueError("failed generation")
    monkeypatch.setattr(cli, "create_identity", fail)
    assert run(profiles, *args) == 1
    assert (profiles / env.id / "identity.json").read_bytes() == before
    def generate(name, **kwargs):
        updated = make_identity()
        updated.name = name
        return updated
    monkeypatch.setattr(cli, "create_identity", generate)
    assert run(profiles, *args) == 0
    updated = Identity.load(profiles / env.id / "identity.json")
    assert updated.name == "New" and updated.disabled_extensions == ["two"]
    [entry] = recovery.inventory(profiles)
    assert entry["kind"] == "snapshot"
    assert (Path(entry["path"]) / "identity.json").read_bytes() == before
    restored = recovery.restore(profiles, "snapshot", entry["key"], as_copy=True)
    assert restored.id != env.id and restored.disabled_extensions == ["one"]


def test_preview_changed_package_is_not_committed(sample, tmp_path, capsys):
    profiles, env = sample
    original = profiles / env.id / "profile/demo.txt"
    pack = tmp_path / "backup.zip"
    assert run(profiles, "export-all", "--archive", pack) == 0
    capsys.readouterr()
    assert run(profiles, "preview-restore", "--archive", pack) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["replace"] == 2 and plan["conflicts"] == [env.id]
    with zipfile.ZipFile(pack, "a") as archive:
        archive.writestr("settings.json", "changed")
    assert run(profiles, "import-all", "--archive", pack, "--token", plan["token"]) == 1
    assert original.read_bytes() == b"kept"
    assert not (profiles.parent / "settings.json").exists()


@pytest.mark.parametrize("change", ["none", "archive", "conflict"])
def test_single_preview_requires_same_package_and_target(sample, tmp_path, capsys, change):
    profiles, env = sample
    archive = tmp_path / "env.sfx"
    assert run(profiles, "export", env.id, archive) == 0
    capsys.readouterr()
    assert run(profiles, "preview-import", archive) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["conflict"] and preview["files"] == 2 and preview["name"] == env.name
    if change == "archive":
        with zipfile.ZipFile(archive, "a") as z:
            z.writestr("profile/extra", b"later")
    elif change == "conflict":
        assert run(profiles, "delete", env.id) == 0
    before = set(profiles.iterdir())
    result = run(profiles, "import", archive, "--token", preview["token"])
    if change != "none":
        assert result == 1 and set(profiles.iterdir()) == before
    else:
        assert result == 0
        [copy] = set(profiles.iterdir()) - before
        assert copy.name != env.id
        assert (copy / "profile/demo.txt").read_bytes() == b"kept"


def test_single_import_rejects_case_collisions(sample, tmp_path):
    profiles, env = sample
    pack = tmp_path / "same.sfx"
    with zipfile.ZipFile(pack, "w") as archive:
        archive.writestr("identity.json", json.dumps(env.to_dict()))
        archive.writestr("profile/a", "first")
        archive.writestr("profile/A", "second")
    assert run(profiles, "import", pack) == 1
    assert len(list(profiles.iterdir())) == 1


@pytest.mark.parametrize("invalid", ["missing", "broken", "mismatch", "conflict"])
def test_preview_rejects_unusable_profiles(sample, tmp_path, invalid):
    profiles, env = sample
    pack = tmp_path / "damaged.zip"
    with zipfile.ZipFile(pack, "w") as archive:
        archive.writestr("profiles/new/profile/demo.txt", "data")
        if invalid != "missing":
            payload = {**env.to_dict(), "id": "other" if invalid == "mismatch" else "new"}
            archive.writestr("profiles/new/identity.json", "{" if invalid == "broken" else json.dumps(payload))
        if invalid == "conflict":
            archive.writestr("profiles/new/profile", "also a file")
    assert run(profiles, "preview-restore", "--archive", pack) == 1
    assert not (profiles / "new").exists()


def test_local_edit_requires_new_preview(sample, tmp_path, capsys):
    profiles, env = sample
    pack = tmp_path / "all.zip"
    assert run(profiles, "export-all", "--archive", pack) == 0
    capsys.readouterr()
    assert run(profiles, "preview-restore", "--archive", pack) == 0
    plan = json.loads(capsys.readouterr().out)
    env.name = "Edited after preview"
    env.save(profiles)
    assert run(profiles, "import-all", "--archive", pack, "--token", plan["token"]) == 1
    assert Identity.load(profiles / env.id / "identity.json").name == env.name


def test_verified_full_restore_in_new_directory(sample, tmp_path, capsys):
    profiles, env = sample
    dest = tmp_path / "dest" / "profiles"
    pack = tmp_path / "all.zip"
    assert run(profiles, "export-all", "--archive", pack) == 0
    capsys.readouterr()
    assert run(dest, "preview-restore", "--archive", pack) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["conflicts"] == [] and plan["add"] == 2
    assert run(dest, "import-all", "--archive", pack, "--token", plan["token"]) == 0
    assert Identity.load(dest / env.id / "identity.json").name == env.name
    assert (dest / env.id / "profile/demo.txt").read_bytes() == b"kept"


def test_full_backup_uses_selected_profiles_directory(sample, tmp_path, capsys):
    profiles, env = sample
    selected = profiles.parent / "自定义目录"
    env.save(selected)
    folder = selected / env.id / "profile"
    folder.mkdir()
    (folder / "demo.txt").write_bytes(b"selected")
    pack = tmp_path / "custom.zip"
    assert run(selected, "export-all", "--archive", pack) == 0
    with zipfile.ZipFile(pack) as z:
        assert z.read(f"profiles/{env.id}/profile/demo.txt") == b"selected"
    capsys.readouterr()
    dest = profiles.parent / "restored"
    assert run(dest, "preview-restore", "--archive", pack) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["conflicts"] == [] and plan["add"] == 2
    assert run(dest, "import-all", "--archive", pack, "--token", plan["token"]) == 0
    assert (dest / env.id / "profile/demo.txt").read_bytes() == b"selected"
    assert (profiles / env.id / "profile/demo.txt").read_bytes() == b"kept"


@pytest.mark.parametrize("blocked", ["settings.json", "subscriptions", "profile"])
def test_denied_optional_source_preserves_previous_backup(sample, tmp_path, monkeypatch, blocked):
    profiles, env = sample
    target = tmp_path / "previous.zip"
    target.write_bytes(b"original")
    inaccessible = (profiles / env.id if blocked == "profile" else profiles.parent) / blocked
    original = Path.lstat

    def denied(path, *args, **kwargs):
        if path == inaccessible:
            raise PermissionError("access denied")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", denied)
    assert run(profiles, "export-all", "--archive", target) == 1
    assert target.read_bytes() == b"original"
