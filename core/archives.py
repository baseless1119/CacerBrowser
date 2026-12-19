"""Portable backup selection and read-only planning for preview and restore."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import zipfile

from .extensions import validate_registry
from .identity import Identity
from .recovery import check_id

PORTABLE_DIRS = ("profiles", "subscriptions", "extensions")
PORTABLE_FILES = ("settings.json", "history.jsonl")
SKIP_FILES = {"runtime.json", "helper.log", "parent.lock", "lock", ".parentlock"}
_PROFILE_CACHES = {
    "cache", "cache2", "startupCache", "shader-cache", "crashes", ".downloads-staging",
    "sessionstore-backups", "datareporting", "minidumps", "saved-telemetry-pings",
}


def backup_destination(destination: Path, root: Path) -> Path:
    """The normal in-app save folder is data/packs. Protect all live state."""
    target, root = destination.resolve(), root.resolve()
    if target.is_relative_to(root) and not target.is_relative_to(root / "packs"):
        if target.parent != root or target.suffix.lower() not in {".sfx", ".zip"}:
            raise ValueError("请将备份保存到导出目录或浏览器数据目录以外的位置")
    if destination.is_symlink():
        raise ValueError("请选择普通文件保存备份")
    return target


def _present(path: Path) -> bool:
    """Treat only a missing path as optional. Never hide access or I/O errors."""
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _check_source(path: Path, *, directory=False) -> None:
    mode = path.lstat().st_mode
    if (not (stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode))
            or (hasattr(path, "is_junction") and path.is_junction())):
        raise ValueError(f"备份来源包含链接或异常文件，请检查 {path.name}")


def _raise_walk_error(error: OSError):
    raise error


_CONFIGS = {"settings.json", "subscriptions/urls.json", "subscriptions/labels.json", "extensions/registry.json"}


def validate_config(relative: Path, content: bytes) -> None:
    name = relative.as_posix().casefold()
    try:
        data = json.loads(content)
        if name == "extensions/registry.json":
            validate_registry(data)
        elif not isinstance(data, dict) or (name.startswith("subscriptions/")
                                          and any(not isinstance(v, str) for v in data.values())):
            raise ValueError("内容格式错误")
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValueError(f"配置文件损坏，请核对 {name}") from exc


def write_tree(archive: zipfile.ZipFile, base: Path, prefix: Path, *, profile=False) -> int:
    """Never report a partial backup if directory enumeration was denied."""
    _check_source(base, directory=True)
    count = 0
    for parent, directories, files in os.walk(base, onerror=_raise_walk_error):
        folder = Path(parent)
        for name in directories.copy():
            # Mirrored add-ons and temporary swap folders are not user state.
            if profile and (name in _PROFILE_CACHES or name.startswith(".extension-sync-")
                            or (folder == base and name == "extensions")):
                directories.remove(name)
            else:
                _check_source(folder / name, directory=True)
        for name in files:
            if name.casefold() in SKIP_FILES:
                continue
            path = folder / name
            _check_source(path)
            relative = prefix / path.relative_to(base)
            if relative.as_posix().casefold() in _CONFIGS:
                validate_config(relative, path.read_bytes())
            archive.write(path, relative)
            count += 1
    return count


def write_profile(archive: zipfile.ZipFile, source: Path, *, single=False) -> int:
    _check_source(source, directory=True)
    identity = source / "identity.json"
    _check_source(identity)
    if Identity.load(identity).id != check_id(source.name):
        raise ValueError("环境配置与目录 ID 不一致，请核对后再导出")
    prefix = Path() if single else Path("profiles") / source.name
    archive.write(identity, prefix / identity.name)
    profile = source / "profile"
    if not _present(profile):
        return 1
    return 1 + write_tree(archive, profile, prefix / "profile", profile=True)


def write_shared(archive: zipfile.ZipFile, root: Path) -> int:
    count = 0
    for name in PORTABLE_DIRS:
        if name != "profiles" and _present(root / name):
            count += write_tree(archive, root / name, Path(name))
    for name in PORTABLE_FILES:
        path = root / name
        if _present(path):
            _check_source(path)
            if name in _CONFIGS:
                validate_config(Path(name), path.read_bytes())
            archive.write(path, name)
            count += 1
    return count


def restore_target(root: Path, relative: Path, profiles_dir: Path | None) -> Path:
    """The portable 'profiles/' prefix always maps to the selected CLI directory."""
    if relative.parts[0] == "profiles" and profiles_dir is not None:
        return profiles_dir / relative.relative_to("profiles")
    return root / relative


def members(archive: zipfile.ZipFile, root: Path, *, single: bool = False, profiles_dir: Path | None = None):
    """Normalize once for both collision detection and destination selection."""
    seen = set()
    parents = set()
    for member in archive.infolist():
        name = member.filename.replace("\\", "/").rstrip("/")
        parts = name.split("/")
        if (not name or any(
                p in ("", ".", "..") or ":" in p or p != p.rstrip(" .")
                or (hasattr(os.path, "isreserved") and os.path.isreserved(p))
                for p in parts)
                or (member.external_attr >> 16) & 0o170000 == 0o120000):
            raise ValueError(f"数据包包含非法路径：{member.filename}")
        if single:
            if not (name == "identity.json" or parts[0] == "profile"):
                # Earlier versions included optional metadata outside profile/.
                continue
            if not member.is_dir() and name == "profile":
                raise ValueError("身份包不能以文件替换浏览资料目录")
        elif parts[0] not in PORTABLE_DIRS and name not in PORTABLE_FILES:
            raise ValueError(f"数据包包含不支持的文件：{member.filename}")
        if member.is_dir() or parts[-1].casefold() in SKIP_FILES:
            continue
        if not single and (parts[0] in PORTABLE_DIRS and len(parts) < 2):
            raise ValueError("数据包不能以文件替换数据目录")
        if parts[0] == "profiles":
            if len(parts) < 3:
                raise ValueError("环境目录缺少文件")
            check_id(parts[1])
        relative = Path(*parts)
        dest = restore_target(root, relative, profiles_dir)
        if dest.resolve() != dest:
            raise ValueError(f"目标包含重定向路径：{member.filename}")
        key = relative.as_posix().casefold()
        ancestors = {p.as_posix().casefold() for p in relative.parents}
        if key in seen or key in parents or not ancestors.isdisjoint(seen):
            raise ValueError(f"数据包包含重复路径：{member.filename}")
        seen.add(key)
        parents.update(ancestors)
        yield member, relative


def _read_identity(archive: zipfile.ZipFile, member: zipfile.ZipInfo, key: str | None = None) -> Identity:
    try:
        item = Identity.from_dict(json.loads(archive.read(member)))
        check_id(item.id)
        if (key is not None and item.id != key) or not isinstance(item.name, str):
            raise ValueError("环境标识不匹配")
        return item
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError) as exc:
        raise ValueError(f"环境 {key or ''} 的配置损坏或与目录不符，请重新选择备份") from exc


def single_plan(archive: zipfile.ZipFile, profiles: Path, *, verify=False):
    entries = list(members(archive, profiles.resolve(), single=True))
    config = next((member for member, path in entries if path.as_posix() == "identity.json"), None)
    if config is None:
        raise ValueError("无效的身份包：缺少 identity.json")
    identity = _read_identity(archive, config)
    conflict = _present(profiles / identity.id)
    required = sum(member.file_size for member, _ in entries)
    parent = profiles.resolve()
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if shutil.disk_usage(parent).free < required:
        raise ValueError("磁盘空间不足，无法导入身份包")
    if verify and archive.testzip() is not None:
        raise ValueError("身份包校验失败，请重新选择")
    digest = hashlib.sha256()
    digest.update(repr((identity.id, conflict)).encode())
    for member, relative in entries:
        digest.update(repr((relative.as_posix(), member.CRC, member.file_size)).encode())
    return entries, identity, {
        "token": digest.hexdigest(), "name": identity.name, "id": identity.id,
        "files": len(entries), "required": required, "conflict": conflict,
    }


def plan(archive: zipfile.ZipFile, root: Path, *, profiles_dir: Path, verify=False, confirmed=False) -> tuple[list, dict]:
    if profiles_dir.parent != root or profiles_dir.name.casefold() in {"subscriptions", "extensions", "trash", "backups", "packs"}:
        raise ValueError("环境目录与共享资料目录冲突，请重新选择")
    entries = list(members(archive, root, profiles_dir=profiles_dir))
    if not entries:
        raise ValueError("数据包中没有可恢复的文件")
    digest = hashlib.sha256()
    profiles, identities, overwritten = set(), set(), set()
    checked_dirs = {root}
    changed, required = 0, 0
    for member, relative in entries:
        target = restore_target(root, relative, profiles_dir)
        if (verify or confirmed) and relative.as_posix().casefold() in _CONFIGS:
            validate_config(relative, archive.read(member))
        exists = _present(target)
        if exists and not target.is_file():
            raise ValueError(f"恢复目标不是文件：{relative}")
        for parent in target.parents:
            if parent in checked_dirs:
                break
            if parent.exists() and not parent.is_dir():
                raise ValueError(f"恢复目标的父目录不是文件夹：{relative}")
            checked_dirs.add(parent)
        if relative.parts[0] == "profiles":
            key = relative.parts[1]
            profiles.add(key)
            if len(relative.parts) == 3 and relative.name.casefold() == "identity.json":
                _read_identity(archive, member, key)
                identities.add(key)
                if exists:
                    # A local rename/edit since preview also needs a new decision.
                    digest.update(hashlib.sha256(target.read_bytes()).digest())
        if exists:
            changed += 1
            required += target.stat().st_size
            if relative.parts[0] == "profiles":
                overwritten.add(relative.parts[1])
            elif relative.name != "history.jsonl":
                stat = target.stat()
                digest.update(repr((stat.st_size, stat.st_mtime_ns)).encode())
        required += member.file_size
        digest.update(repr((relative.as_posix(), member.CRC, member.file_size, exists)).encode())
    for key in profiles:
        old = profiles_dir / key
        # The unconfirmed legacy CLI accepts partial file archives on empty
        # targets. Every manager preview and confirmed restore needs a full ID.
        if (verify or confirmed) and key not in identities:
            raise ValueError(f"环境 {key} 缺少 identity.json，无法恢复为可用环境")
        if old.is_dir() and (key not in identities or not (old / "identity.json").is_file()):
            raise ValueError(f"环境 {key} 缺少配置或有旧版留存资料，请先核对回收站")
    if shutil.disk_usage(root if root.exists() else root.parent).free < required:
        raise ValueError("存储空间不足，无法同时暂存数据和保留原文件")
    if verify and archive.testzip() is not None:
        raise ValueError("数据包校验失败，请重新选择文件")
    return entries, {
        "token": digest.hexdigest(),
        "files": len(entries), "replace": changed, "add": len(entries) - changed,
        "skipped": sum(not item.is_dir() for item in archive.infolist()) - len(entries),
        "profiles": sorted(profiles), "conflicts": sorted(overwritten),
        "required": required,
    }
