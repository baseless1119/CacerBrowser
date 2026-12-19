"""Only synthetic extension files in pytest's private directories."""
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from core import cli, extensions as ext
from checks.test_instances import events, reserve, sample


def addon(directory, addon_id="unit@offline.test", version="1"):
    directory.mkdir(parents=True)
    (directory / "manifest.json").write_text(json.dumps({
        "manifest_version": 2, "name": "Unit test", "version": version,
        "browser_specific_settings": {"gecko": {"id": addon_id}},
    }), encoding="utf-8")
    (directory / "content.txt").write_text(version, encoding="utf-8")
    return directory


@pytest.fixture
def store(tmp_path, monkeypatch):
    profiles = tmp_path / "data" / "profiles"
    profile = profiles / "unit" / "profile"
    monkeypatch.setattr(ext, "_engine_dir", lambda: None)
    entry = ext.import_local(profiles, str(addon(tmp_path / "source")))
    target = profile / "extensions" / entry["addon_id"]
    assert ext.sync_profile_extensions(profile, profiles) == [entry["addon_id"]]
    return profiles, profile, target, entry["slug"]


def test_disable_enable_only_managed(store):
    profiles, profile, target, slug = store
    other = addon(target.parent / "other", "other")
    assert ext.sync_profile_extensions(profile, profiles, [slug]) == []
    assert not target.exists() and other.is_dir()
    assert ext.sync_profile_extensions(profile, profiles, []) == [target.name]
    assert target.is_dir() and other.is_dir()


def test_missing_required_files_do_not_erase_previous_install(store):
    profiles, profile, target, slug = store
    (ext.repo_root(profiles) / slug / "1/manifest.json").unlink()
    assert ext.list_extensions(profiles)[0]["present"] is False
    with pytest.raises(ext.ExtensionSyncError):
        ext.sync_profile_extensions(profile, profiles)
    assert target.exists()
    assert ext.sync_profile_extensions(profile, profiles, [slug]) == []
    assert not target.exists()


def test_changed_registry_directory_is_rejected(store):
    profiles, profile, target, _ = store
    root = ext.repo_root(profiles)
    [item] = ext._load_registry(root)
    item["dir"] = "../other"
    ext._save_registry(root, [item])
    with pytest.raises(ext.ExtensionSyncError):
        ext.sync_profile_extensions(profile, profiles)
    assert target.exists()


def test_disable_failed_can_retry(store, monkeypatch):
    profiles, profile, target, slug = store
    state = profile / ext.SYNC_STATE_FILE
    before = state.read_bytes()
    rename = Path.rename

    def locked(path, dest):
        if path == target:
            raise PermissionError("blocked")
        return rename(path, dest)

    with monkeypatch.context() as m:
        m.setattr(Path, "rename", locked)
        with pytest.raises(ext.ExtensionSyncError):
            ext.sync_profile_extensions(profile, profiles, [slug])
    assert target.exists() and state.read_bytes() == before
    assert ext.sync_profile_extensions(profile, profiles, [slug]) == []
    assert not target.exists()


@pytest.mark.parametrize("failure", ["staging", "final"])
def test_sync_failure_reverts_version(store, tmp_path, monkeypatch, failure):
    profiles, profile, target, _ = store
    ext.import_local(profiles, str(addon(tmp_path / "new", version="2")))
    with monkeypatch.context() as m:
        if failure == "staging":
            m.setattr(ext.shutil, "copytree", Mock(side_effect=OSError("full")))
        else:
            m.setattr(ext, "write_text_atomic", Mock(side_effect=OSError("full")))
        with pytest.raises(ext.ExtensionSyncError):
            ext.sync_profile_extensions(profile, profiles)
    assert ext._manifest_meta(target)["version"] == "1"
    assert ext.sync_profile_extensions(profile, profiles) == [target.name]
    assert ext._manifest_meta(target)["version"] == "2"


@pytest.mark.parametrize("corrupt", ["state", "registry", "bad-id"])
def test_bad_state_keeps_existing_extension(store, corrupt):
    profiles, profile, target, _ = store
    path = ext.repo_root(profiles) / ext.REGISTRY_FILE if corrupt == "registry" else profile / ext.SYNC_STATE_FILE
    bad = b'{"ids":["../unit"]}' if corrupt == "bad-id" else b"{"
    path.write_bytes(bad)
    with pytest.raises(ext.ExtensionSyncError):
        ext.sync_profile_extensions(profile, profiles)
    assert path.read_bytes() == bad and target.exists()


def test_reinstall_same_version_registry_failure_preserves_payload(store, tmp_path, monkeypatch):
    profiles, profile, target, slug = store
    source = addon(tmp_path / "same")
    (source / "content.txt").write_text("modified", encoding="utf-8")
    monkeypatch.setattr(ext, "_upsert", Mock(side_effect=OSError("unavailable")))
    with pytest.raises(OSError):
        ext.import_local(profiles, str(source))
    assert (ext.repo_root(profiles) / slug / "1" / "content.txt").read_text() == "1"
    assert (target / "content.txt").read_text() == "1"


def test_launch_history_shows_sync_error_without_private_data(sample, monkeypatch, capsys):
    reserve(sample)
    monkeypatch.setattr(cli, "build_launch_options", Mock(side_effect=ext.ExtensionSyncError("PRIVATE_INPUT")))
    with pytest.raises(ext.ExtensionSyncError):
        cli.cmd_run(sample)
    assert events(sample) == ["requested", "extension_failed"]
    assert b"PRIVATE_INPUT" not in (sample.profiles.parent / "history.jsonl").read_bytes()
    capsys.readouterr()
    cli.cmd_list(sample)
    assert json.loads(capsys.readouterr().out)[0]["last_failure"] == "extension_failed"
    cli.record_history(sample.profiles, sample.id, "closed")
    cli.cmd_list(sample)
    assert "last_failure" not in json.loads(capsys.readouterr().out)[0]
