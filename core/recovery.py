"""Whole-directory recovery for removed environments and rebuild snapshots.

Mutations are invoked under the CLI's data lock. No directory without a valid
identity is silently associated with a different environment.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time
import uuid
import zipfile

from .identity import Identity, next_sort_order
from .instances import profile_busy

_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ENTRY = re.compile(r"([A-Za-z0-9_-]{1,128})-(\d{14})-([0-9a-f]{8})")
_FOLDERS = {"trash": "trash", "snapshot": "backups"}


def check_id(value: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value) or (
        hasattr(os.path, "isreserved") and os.path.isreserved(value)
    ):
        raise ValueError("环境 ID 无效")
    return value


def _plain(path: Path) -> Path:
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise ValueError("无法操作链接目录，请检查资料位置")
    return path


def _bucket(profiles: Path, kind: str) -> Path:
    if kind not in _FOLDERS:
        raise ValueError("未知恢复类型")
    return _plain(profiles.parent / _FOLDERS[kind])


def load_profile(path: Path, expected: str) -> Identity:
    item = Identity.load(_plain(_plain(path) / "identity.json"))
    if check_id(item.id) != expected:
        raise ValueError("环境标识与目录不一致")
    return item


def active_ids(profiles: Path) -> set[str]:
    _plain(profiles)
    try:
        mode = profiles.lstat().st_mode
    except FileNotFoundError:
        return set()
    if not stat.S_ISDIR(mode):
        raise ValueError("环境资料路径不是文件夹")
    active = set()
    for folder in profiles.iterdir():
        _plain(folder)
        if not stat.S_ISDIR(folder.lstat().st_mode):
            continue
        try:
            (folder / "identity.json").lstat()
        except FileNotFoundError:
            continue
        # Corrupt visible records are a backup error, not a reason to quietly
        # omit someone's files and declare that the backup is complete.
        load_profile(folder, folder.name)
        active.add(folder.name)
    return active


def new_entry(profiles: Path, identity_id: str, kind: str) -> Path:
    folder = _bucket(profiles, kind)
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{check_id(identity_id)}-{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"


def _resolve(profiles: Path, kind: str, key: str) -> tuple[Path, Identity]:
    match = _ENTRY.fullmatch(key)
    if not match:
        raise ValueError("恢复记录无效")
    source = _bucket(profiles, kind) / key
    item = load_profile(source, match[1])
    if (source / "runtime.json").exists() or profile_busy(source):
        raise ValueError("目录中有未核实的运行记录，请先检查资料")
    return source, item


def inventory(profiles: Path) -> list[dict]:
    entries = []
    for kind in _FOLDERS:
        parent = _bucket(profiles, kind)
        if not parent.is_dir():
            continue
        for source in parent.iterdir():
            match = _ENTRY.fullmatch(source.name)
            if not match or not source.is_dir():
                continue
            try:
                _, item = _resolve(profiles, kind, source.name)
                name, valid = item.name, True
            except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
                name, valid = "资料不完整", False
            entries.append({
                "kind": kind, "key": source.name, "name": name, "id": match[1],
                "stamp": match[2], "path": str(source), "valid": valid,
                "conflict": (profiles / match[1]).exists(),
            })
    if profiles.is_dir():
        for source in profiles.iterdir():
            if (not source.is_dir() or not _ID.fullmatch(source.name)
                    or (source / "identity.json").exists()
                    or not (source / "profile").is_dir()):
                continue
            entries.append({
                "kind": "legacy", "key": source.name, "name": "旧版保留的浏览资料",
                "id": source.name, "stamp": "", "path": str(source),
                "valid": not (source / "runtime.json").exists() and not profile_busy(source),
                "conflict": False,
            })
    return sorted(entries, key=lambda row: (row["stamp"], row["key"]), reverse=True)


def discard(profiles: Path, identity_id: str, permanent: bool) -> dict:
    source = profiles / check_id(identity_id)
    load_profile(source, identity_id)
    if (source / "runtime.json").exists() or profile_busy(source):
        raise ValueError("尚未确认环境退出")
    if not permanent:
        target = new_entry(profiles, identity_id, "trash")
        source.rename(target)
        return {"deleted": identity_id, "purged": False, "key": target.name}

    # The legacy CLI --purge-profile option includes snapshots. Explicit
    # deletion from the recovery UI below always targets exactly one entry.
    # Validate and stage everything before permanently removing any directory
    # so a locked/failing target never leaves snapshots half-deleted.
    id_key = identity_id.casefold()
    snapshots = [row for row in inventory(profiles)
                 if row["kind"] == "snapshot" and row["id"].casefold() == id_key]
    targets = [source]
    for entry in snapshots:
        snap_path, _ = _resolve(profiles, "snapshot", entry["key"])
        targets.append(snap_path)
    staged: list[Path] = []
    stage_root = Path(tempfile.mkdtemp(prefix=".purge-stage-", dir=profiles.parent))
    try:
        for idx, target in enumerate(targets):
            dest = stage_root / str(idx)
            target.rename(dest)
            staged.append(dest)
    except BaseException:
        for idx, dest in enumerate(reversed(staged)):
            orig = targets[len(staged) - 1 - idx]
            try:
                if dest.exists() and not orig.exists():
                    dest.rename(orig)
            except OSError:
                pass
        try:
            stage_root.rmdir()
        except OSError:
            pass
        raise
    shutil.rmtree(stage_root, ignore_errors=True)
    return {"deleted": identity_id, "purged": True, "snapshots": len(snapshots)}


def purge(profiles: Path, kind: str, key: str) -> dict:
    source, _ = _resolve(profiles, kind, key)
    shutil.rmtree(source)
    return {"purged": key}


def prune_snapshots(profiles: Path, latest: Path, keep: int = 3) -> None:
    """An old/incomplete folder must never displace a usable recovery point."""
    match = _ENTRY.fullmatch(latest.name)
    if not match or keep < 1:
        return
    errors = (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError)
    try:
        # Keep this exact snapshot even when the clock went backwards or
        # several rebuilds occurred in the same second.
        _resolve(profiles, "snapshot", latest.name)
        older = []
        for path in _bucket(profiles, "snapshot").iterdir():
            entry = _ENTRY.fullmatch(path.name)
            if not entry or entry[1] != match[1] or path == latest:
                continue
            try:
                _resolve(profiles, "snapshot", path.name)
                older.append((entry[2], path.stat().st_mtime_ns, path.name))
            except errors:
                continue
    except errors:
        return
    for _, _, key in sorted(older, reverse=True)[keep - 1:]:
        try:
            purge(profiles, "snapshot", key)
        except errors:
            continue


def _copy_members(path, names):
    for name in names:
        _plain(Path(path) / name)
    return {"runtime.json", "parent.lock", ".parentlock", "helper.log"}


def restore(profiles: Path, kind: str, key: str, *, as_copy=False, archive=None) -> Identity:
    if kind == "legacy":
        # Only recover the missing metadata. Never merge the imported profile
        # into the unidentified directory or overwrite its existing contents.
        source = _plain(profiles / check_id(key))
        if not (source / "profile").is_dir() or (source / "identity.json").exists():
            raise ValueError("旧目录已变更，请刷新列表")
        if not archive or (source / "runtime.json").exists() or profile_busy(source):
            raise ValueError("请在环境退出后选择原身份包")
        with zipfile.ZipFile(archive) as pack:
            if pack.namelist().count("identity.json") != 1:
                raise ValueError("请选择包含原环境配置的身份包")
            item = Identity.from_dict(json.loads(pack.read("identity.json")))
        if item.id != key:
            raise ValueError("身份包与本地资料的 ID 不一致，未修改任何资料")
        item.save(profiles)
        return item

    source, item = _resolve(profiles, kind, key)
    profiles.mkdir(parents=True, exist_ok=True)
    target = profiles / item.id
    if not as_copy:
        if kind == "snapshot" or target.exists():
            raise ValueError("原环境仍在，请选择恢复为新环境")
        source.rename(target)
        return item

    # A copy retains its source and never replaces an existing environment.
    item.id = uuid.uuid4().hex[:12]
    item.name += " · 已恢复"
    item.sort_order = next_sort_order(profiles)
    with tempfile.TemporaryDirectory(dir=profiles.parent, prefix=".cacer-recover-") as stage:
        staged = Path(stage) / item.id
        shutil.copytree(source, staged, ignore=_copy_members)
        item.save(Path(stage))
        staged.rename(profiles / item.id)
    return item
