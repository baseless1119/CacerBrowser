"""ShadowFox backend CLI: identity + browser process orchestration.

The GUI calls these commands and parses their JSON stdout. `launch` spawns a
DETACHED helper process (`_run`) that owns the Camoufox persistent context for
as long as the browser window lives; the CLI call itself returns at once.

Commands:
  list                          identities + runtime state
  create NAME [--os X] [--country Y] [--network direct|proxy]
  delete ID [--purge-profile]  refuse while running
  cookies ID --output FILE     export cookies as JSON (works while running)
  launch ID [--no-wait]         refuse if already running
  stop ID                       kill the process tree, clear runtime.json
  status                        all running instances
  _run ID                       internal: detached browser holder (not for users)

All output is JSON on stdout (one object per line for lists). Exit code 0 on
success, 1 on error (message in {"error": ...}).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from .fsutil import file_lock, write_bytes_atomic, write_text_atomic
from . import archives, recovery
from .instances import (
    _kill_tree, _pid_alive, _process_snapshot, _process_start_time,
    profile_busy, read_marker, same_instance,
)
from .identity import Identity, create_identity, next_sort_order
from .launcher import build_launch_options, host_downloads_dir
from .extensions import (
    ExtensionSyncError,
    import_local as import_extension,
    install_from_amo,
    list_extensions,
    remove_extension,
    search_extensions,
)
from .proxy import (
    acquire_mihomo,
    data_root as proxy_data_root,
    delete_source,
    detect_core,
    discover_clash_configs,
    import_subscription,
    list_sources,
    load_settings,
    load_source,
    node_list,
    refresh_source,
    release_mihomo,
    rename_source,
    save_settings,
)
from .daemon import (
    clear_hibernated_tabs,
    daemon_rpc,
    ensure_daemon,
    read_hibernated_tabs,
    run_daemon,
)

DEFAULT_PROFILES_DIR = Path("data") / "profiles"


@contextmanager
def _mutation_lock(profiles_dir: Path):
    """Serialize mutating commands across processes.

    The GUI now dispatches several commands concurrently, so two writes could
    otherwise interleave (e.g. create + reorder). Reads never take this lock.
    """
    data_root = Path(profiles_dir).expanduser().resolve().parent
    with file_lock(data_root / ".shadowfox.lock"):
        yield


def migrate_legacy_profiles(profiles_dir: Path) -> None:
    """Move the legacy <root>/profiles list into the unified data root.

    The GUI has always read <root>/data/profiles while the VBS launcher and
    the CLI defaulted to <root>/profiles, so one machine could hold two
    separate identity lists (and the GUI looked empty). This runs before every
    command and becomes a cheap no-op once the move happened.
    """
    target = profiles_dir.expanduser().resolve()
    if target.is_dir():
        for child in target.iterdir():
            if (child / "identity.json").is_file():
                return
    legacy = target.parent.parent / "profiles"
    if (target.name != "profiles" or target.parent.name != "data"
            or legacy.resolve() == target or not legacy.is_dir()):
        return
    target.mkdir(parents=True, exist_ok=True)
    moved = 0
    for child in sorted(legacy.iterdir()):
        if not child.is_dir():
            continue
        destination = target / child.name
        if destination.exists():
            continue
        try:
            shutil.move(str(child), str(destination))
            moved += 1
        except OSError:
            continue
    if moved:
        try:
            legacy.rmdir()
        except OSError:
            pass


# ------------------------------------------------------------- runtime io


def _runtime_path(profiles_dir: Path, identity_id: str) -> Path:
    return profiles_dir / identity_id / "runtime.json"


def _release_proxy(profiles_dir: Path, identity_id: str, state: Optional[Dict[str, Any]]) -> None:
    """Drop this identity's shared-core listener (best effort)."""
    try:
        release_mihomo(profiles_dir, identity_id, (state or {}).get("mihomo_source"))
    except Exception:
        pass


def _marker_guard(profiles_dir: Path, identity_id: str):
    # Keep the lock outside an environment that can be moved to the recycle bin.
    key = recovery.check_id(identity_id)
    return file_lock(profiles_dir.parent / ".instances" / f"{key}.lock", timeout=8)


def runtime_state(
        profiles_dir: Path,
        identity_id: str,
        snapshot: Optional[Set[int]] = None,
) -> Optional[Dict[str, Any]]:
    """An unverifiable instance must not look stopped to a destructive operation."""
    path = _runtime_path(profiles_dir, identity_id)
    unknown = {"status": "unknown"}
    state = read_marker(path)
    if state is None:
        return unknown if profile_busy(path.parent) else None
    if state["status"] == "unknown":
        return state
    pid = state["pid"]
    alive = _pid_alive(pid, snapshot)
    if alive is None:
        return unknown
    if alive:
        actual = _process_start_time(pid)
        if os.name == "nt" and (actual is None or not state.get("created")):
            return unknown
        if actual is None or actual == state.get("created"):
            return state
    # Confirm ownership again under the same lock used by a launching helper.
    # The old helper may have exited and already been replaced.
    with _marker_guard(profiles_dir, identity_id):
        current = read_marker(path)
        if not same_instance(state, current):
            return current or (unknown if profile_busy(path.parent) else None)
        if profile_busy(path.parent):
            return unknown
        _release_proxy(profiles_dir, identity_id, current)
        if current.get("stop_requested"):
            event = "cancelled" if current["status"] == "starting" else "stop"
        else:
            event = "failed" if current["status"] == "starting" else "interrupted"
        record_history(profiles_dir, identity_id, event)
        path.unlink(missing_ok=True)
        return None


def _write_runtime(profiles_dir: Path, identity_id: str, state: Dict[str, Any]) -> None:
    path = _runtime_path(profiles_dir, identity_id)
    write_text_atomic(path, json.dumps(state, indent=2))


def _publish_stage(profiles_dir: Path, identity_id: str, request: str, changes: dict) -> None:
    with _marker_guard(profiles_dir, identity_id):
        marker = read_marker(_runtime_path(profiles_dir, identity_id))
        if (not marker or marker.get("request_id") != request or marker.get("pid") != os.getpid()
                or marker.get("stop_requested")):
            raise RuntimeError("启动请求已取消或被替换")
        marker.update(changes)
        _write_runtime(profiles_dir, identity_id, marker)
        if changes.get("status") == "running":
            record_history(profiles_dir, identity_id, "ready")


def _finish_instance(profiles_dir: Path, identity_id: str, request: str, event: str) -> None:
    path = _runtime_path(profiles_dir, identity_id)
    with _marker_guard(profiles_dir, identity_id):
        current = read_marker(path)
        if not current or current.get("request_id") != request or current.get("pid") != os.getpid():
            return
        # Keep proof of ownership until the browser has really let go.
        if not current.get("stop_requested") and not profile_busy(path.parent):
            record_history(profiles_dir, identity_id, event)
            _release_proxy(profiles_dir, identity_id, current)
            path.unlink(missing_ok=True)


HISTORY_FILE = "history.jsonl"
_HISTORY_LIMIT = 500


def _history_path(root: Path) -> Path:
    return Path(root) / HISTORY_FILE


def append_history(root: Path, record: Dict[str, Any]) -> None:
    """Append one launch/stop event. The file is capped so it stays cheap."""
    path = _history_path(root)
    try:
        with file_lock(path.with_suffix(".lock"), timeout=5):
            lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
            lines.append(json.dumps(record, ensure_ascii=False))
            write_text_atomic(path, "\n".join(lines[-_HISTORY_LIMIT:]) + "\n")
    except (OSError, UnicodeError):
        pass


def _network_label(ident: Identity) -> str:
    if ident.network_mode != "proxy":
        return "直连"
    return ident.proxy_node or "手动代理"


def record_history(profiles_dir: Path, identity_id: str, event: str) -> None:
    try:
        ident = Identity.load(Path(profiles_dir) / identity_id / "identity.json")
    except Exception:
        return
    append_history(proxy_data_root(profiles_dir), {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "event": event,
        "id": ident.id,
        "name": ident.name,
        "network": _network_label(ident),
    })


# ---------------------------------------------------------------- commands


def _identity_summary(
    ident: Identity,
    running: Optional[Dict[str, Any]],
    profiles_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    is_running = bool(running and running.get("status") in ("starting", "running"))
    hibernated_tabs = (
        len(read_hibernated_tabs(profiles_dir, ident.id))
        if profiles_dir is not None and not is_running
        else 0
    )
    hibernated = (
        (profiles_dir is not None and not is_running and (Path(profiles_dir) / ident.id / "hibernated-tabs.json").is_file())
    )
    return {
        "id": ident.id,
        "status": (running or {}).get("status", "stopped"),
        "name": ident.name,
        "note": ident.note,
        "os": ident.engine_os,
        "country": ident.geo.country,
        "locale": ident.geo.locale,
        "timezone": ident.geo.timezone,
        "languages": ident.geo.languages,
        "created_at": ident.created_at,
        "network_mode": ident.network_mode,
        "proxy_server": ident.proxy_server,
        "proxy_source": ident.proxy_source,
        "proxy_node": ident.proxy_node,
        "ui_locale": ident.launcher.ui_locale,
        "memory_cache": ident.launcher.memory_cache,
        "disabled_extensions": ident.disabled_extensions,
        "running": is_running,
        "pid": running.get("pid") if running else None,
        "hibernated": hibernated,
        "hibernated_tabs": hibernated_tabs,
    }


def _load_identities(profiles_dir: Path, damaged: Optional[List[str]] = None) -> List[Identity]:
    out = []
    if not profiles_dir.exists():
        return out
    for d in sorted(profiles_dir.iterdir()):
        if not d.is_dir() or d.is_symlink() or (hasattr(d, "is_junction") and d.is_junction()):
            continue
        try:
            recovery.check_id(d.name)
        except ValueError:
            continue
        try:
            out.append(recovery.load_profile(d, d.name))
        except FileNotFoundError:
            # Legacy removals may have left just a profile. Recovery lists those.
            continue
        except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
            if damaged is not None:
                damaged.append(d.name)
    # Drag-and-drop position first; identities created before sorting existed
    # all carry sort_order=0 and keep their historical (creation) order.
    out.sort(key=lambda i: (i.sort_order, i.created_at, i.id))
    return out


def _emit(payload: Any) -> int:
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def _fail(message: str) -> int:
    print(json.dumps({"error": message}, ensure_ascii=False))
    return 1


def _history_records(root: Path) -> List[Dict[str, str]]:
    try:
        lines = _history_path(root).read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return []
    items = []
    for line in reversed(lines[-_HISTORY_LIMIT:]):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or not all(
                isinstance(entry.get(key), str) for key in ("id", "event", "at")):
            continue
        label = entry.get("network")
        if not isinstance(label, str):
            label = "—"
        if "://" in label or "@" in label or label.count(":") >= 3:
            label = "手动代理"
        items.append({"id": entry["id"], "event": entry["event"], "at": entry["at"],
                      "name": entry.get("name") if isinstance(entry.get("name"), str) else "",
                      "network": label})
    return items


def cmd_list(args):
    profiles_dir = Path(args.profiles)
    snapshot = _process_snapshot()
    result = []
    damaged = []
    for ident in _load_identities(profiles_dir, damaged):
        result.append(_identity_summary(
            ident, runtime_state(profiles_dir, ident.id, snapshot), profiles_dir=profiles_dir))
    for key in damaged:
        # Runtime ownership is independent of the unreadable configuration.
        # Keep the real directory ID visible so the user can find their data.
        state = runtime_state(profiles_dir, key, snapshot) or {}
        status = state.get("status", "stopped")
        result.append({
            "id": key, "name": "配置异常", "damaged": True,
            "note": "identity.json 无法读取或与目录不符，请检查原文件或从备份恢复",
            "os": "", "country": "", "locale": "", "timezone": "", "languages": [],
            "created_at": "", "network_mode": "", "proxy_server": None,
            "proxy_source": None, "proxy_node": None, "ui_locale": None,
            "memory_cache": False, "disabled_extensions": [], "status": status,
            "running": status in ("starting", "running"), "pid": state.get("pid"),
        })
    # A detached startup can fail after the UI receives its acknowledgement.
    # Read once, after stale helper cleanup has recorded any failures.
    latest = {}
    try:
        for item in _history_records(proxy_data_root(profiles_dir)):
            latest.setdefault(item["id"], item["event"])
    except OSError:
        pass  # A history error must not make a live instance disappear.
    for item in result:
        event = latest.get(item["id"])
        if item["status"] == "stopped" and event in {"failed", "interrupted", "network_failed", "extension_failed"}:
            item["last_failure"] = event
    return _emit(result)


def _save_new_identity(profiles: Path, ident: Identity) -> None:
    target = profiles / recovery.check_id(ident.id)
    try:
        target.lstat()
    except FileNotFoundError:
        ident.sort_order = next_sort_order(profiles)
        ident.save(profiles)
        return
    raise ValueError("该环境 ID 已有资料，未覆盖原目录。请重新生成")


def cmd_create(args):
    ident = create_identity(
        args.name, os=args.os, country=args.country,
        profiles_dir=Path(args.profiles), max_draws=args.max_draws,
        network_mode=args.network, proxy_server=args.proxy_server or None,
        proxy_source=args.proxy_source or None,
        proxy_node=args.proxy_node or None,
        note=args.note or "",
        ui_locale=args.ui_locale,
        memory_cache=args.memory_cache,
        persist=False,
    )
    with _mutation_lock(Path(args.profiles)):
        _save_new_identity(Path(args.profiles), ident)
    return _emit(_identity_summary(ident, None))


def cmd_clone(args):
    profiles_dir = Path(args.profiles)
    if runtime_state(profiles_dir, args.id):
        return _fail("环境正在运行中，请先停止后再复制")
    source_file = profiles_dir / args.id / "identity.json"
    if not source_file.is_file():
        return _fail(f"找不到环境：{args.id}")
    original = source_file.read_bytes()
    source = Identity.from_dict(json.loads(original))
    if source.id != args.id:
        return _fail("环境配置与目录不匹配，未复制")
    clone = create_identity(
        args.name,
        os=source.engine_os,
        country=source.geo.country,
        profiles_dir=profiles_dir,
        network_mode=source.network_mode,
        proxy_server=source.proxy_server,
        proxy_source=source.proxy_source,
        proxy_node=source.proxy_node,
        note=source.note,
        ui_locale=source.launcher.ui_locale or "",
        memory_cache=source.launcher.memory_cache,
        persist=False,
    )
    clone.disabled_extensions = list(source.disabled_extensions)
    with _mutation_lock(profiles_dir):
        if (runtime_state(profiles_dir, args.id) or not source_file.is_file()
                or source_file.read_bytes() != original):
            return _fail("原环境状态或配置已变更，请重新核对后再复制")
        _save_new_identity(profiles_dir, clone)
    return _emit(_identity_summary(clone, None))


@contextmanager
def _atomic_zip(destination: Path):
    """A failed write or failed validation must leave the old backup intact."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".cacer-export-",
                                     suffix=".tmp", delete=False) as handle:
        staged = Path(handle.name)
    try:
        with zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED) as archive:
            yield archive
        with zipfile.ZipFile(staged) as check:
            if check.testzip() is not None:
                raise OSError("导出文件校验失败，已保留原文件")
        os.replace(staged, destination)
    finally:
        staged.unlink(missing_ok=True)


def cmd_export(args):
    profiles_dir = Path(args.profiles)
    if runtime_state(profiles_dir, args.id):
        return _fail("环境正在运行中，请先停止后再导出")
    source = profiles_dir / args.id
    identity_file = source / "identity.json"
    if not identity_file.is_file():
        return _fail(f"找不到环境：{args.id}")
    destination = archives.backup_destination(Path(args.archive).expanduser(), profiles_dir.parent)
    with _atomic_zip(destination) as archive:
        archives.write_profile(archive, source, single=True)
    return _emit({"archive": str(destination), "id": args.id})


def _running_ids(profiles_dir: Path) -> List[str]:
    """Probe runtime.json files directly so a damaged identity cannot block
    the whole export/import (and stale states are pruned on the way)."""
    root = Path(profiles_dir)
    if not root.is_dir():
        return []
    snapshot = _process_snapshot()
    return [child.name for child in root.iterdir()
            if child.is_dir() and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", child.name)
            and (os.path.lexists(child / "runtime.json") or profile_busy(child))
            and runtime_state(root, child.name, snapshot)]


def _archive_path(raw: str) -> Path:
    """Absolute paths are used as-is; a bare name lands in the user's Downloads."""
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path
    return host_downloads_dir() / path


def cmd_export_all(args):
    """Zip the portable part of the data root: environments, subscriptions,
    the extension repository, settings and launch history."""
    profiles_dir = Path(args.profiles)
    if _running_ids(profiles_dir):
        print(json.dumps({"error": "请先停止所有正在运行的浏览器，再导出全部数据"}, ensure_ascii=False))
        return 1
    root = proxy_data_root(profiles_dir)
    destination = archives.backup_destination(_archive_path(args.archive), root)
    active = recovery.active_ids(profiles_dir)
    with _atomic_zip(destination) as archive:
        count = archives.write_shared(archive, root)
        for key in sorted(active):
            count += archives.write_profile(archive, profiles_dir / key)
    print(json.dumps({"archive": str(destination), "files": count, "profiles": len(active)}, ensure_ascii=False))
    return 0


def cmd_preview_restore(args):
    profiles_dir = Path(args.profiles).resolve()
    root = profiles_dir.parent
    root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(_archive_path(args.archive)) as archive:
        _, preview = archives.plan(archive, root, profiles_dir=profiles_dir, verify=True)
    return _emit(preview)


def cmd_import_all(args):
    """Validate and stage a full archive, then restore with rollback on failure."""
    profiles_dir = Path(args.profiles).resolve()
    if _running_ids(profiles_dir):
        raise ValueError("请先停止所有正在运行的浏览器，再导入数据")
    source = _archive_path(args.archive)
    if not source.is_file():
        raise ValueError(f"找不到数据包：{source}")
    root = proxy_data_root(profiles_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".shadowfox-restore-", dir=root.parent))
    staged, backups = work / "staged", work / "backups"
    entries = []
    applied = []
    created_dirs = []
    keep_backup = False
    try:
        with zipfile.ZipFile(source) as archive:
            plan, preview = archives.plan(archive, root, profiles_dir=profiles_dir,
                                          confirmed=bool(getattr(args, "token", None)))
            if getattr(args, "token", None) and args.token != preview["token"]:
                raise ValueError("数据包或本机冲突范围已经变化，请重新预览")
            for member, relative in plan:
                target = archives.restore_target(root, relative, profiles_dir)
                prepared = staged / relative
                prepared.parent.mkdir(parents=True, exist_ok=True)
                # Reading to EOF also verifies ZIP CRC before any live write.
                with archive.open(member) as src, open(prepared, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                entries.append((relative, target, prepared))
        # Back up every existing destination before the first replacement.
        for relative, target, _ in entries:
            if target.exists():
                if not target.is_file():
                    raise ValueError(f"恢复目标不是文件：{target}")
                backup = backups / relative
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup)
        try:
            for relative, target, prepared in entries:
                missing = []
                parent = target.parent
                while not parent.exists():
                    missing.append(parent)
                    parent = parent.parent
                for directory in reversed(missing):
                    directory.mkdir()
                    created_dirs.append(directory)
                os.replace(prepared, target)
                applied.append((relative, target))
        except BaseException as exc:
            failures = []
            for relative, target in reversed(applied):
                try:
                    backup = backups / relative
                    if backup.is_file():
                        os.replace(backup, target)
                    else:
                        target.unlink()
                except OSError as rollback_error:
                    failures.append(str(rollback_error))
            for directory in reversed(created_dirs):
                try:
                    directory.rmdir()
                except OSError:
                    pass
            if failures:
                keep_backup = True
                raise RuntimeError(f"恢复失败，部分文件无法回滚；原文件备份保留在 {backups}") from exc
            raise
    finally:
        if not keep_backup:
            shutil.rmtree(work, ignore_errors=True)
    print(json.dumps({"archive": str(source), "files": len(entries), "data": str(root)}, ensure_ascii=False))
    return 0


def cmd_cookies(args):
    """Dump this identity's cookies as Playwright-compatible JSON.

    Works while the browser is running: the database (plus its WAL) is copied
    to a temp directory first, so SQLite never hands us a half-written page
    and we never block on the live file.
    """
    profiles_dir = Path(args.profiles)
    database = profiles_dir / args.id / "profile" / "cookies.sqlite"
    if not database.is_file():
        return _fail("该环境暂无 Cookie 记录（请先启动浏览器访问网站）")
    destination = Path(args.output).expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    same_site = {0: "None", 1: "Lax", 2: "Strict"}
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "cookies.sqlite"
        shutil.copy2(database, copy)
        for suffix in ("-wal", "-shm"):
            extra = database.with_name(database.name + suffix)
            if extra.is_file():
                shutil.copy2(extra, copy.with_name(copy.name + suffix))
        connection = sqlite3.connect(copy)
        try:
            user_version = int(connection.execute("PRAGMA user_version").fetchone()[0] or 0)
            rows = connection.execute(
                "SELECT name, value, host, path, expiry, isSecure, isHttpOnly, sameSite"
                " FROM moz_cookies"
            ).fetchall()
        finally:
            connection.close()
    is_ms = user_version >= 16
    cookies = [
        {
            "name": name,
            "value": value,
            "domain": host,
            "path": path,
            "expires": ((expiry // 1000) if is_ms else expiry) if expiry else -1,
            "httpOnly": bool(http_only),
            "secure": bool(secure),
            "sameSite": same_site.get(site, "Lax"),
        }
        for name, value, host, path, expiry, secure, http_only, site in rows
    ]
    write_text_atomic(destination, json.dumps(cookies, ensure_ascii=False, indent=2))
    return _emit({"archive": str(destination), "id": args.id, "count": len(cookies)})


def _parse_same_site(value: Any) -> int:
    if isinstance(value, int) and value in (0, 1, 2):
        return value
    text = str(value or "").strip().lower()
    if text in ("none", "no_restriction"):
        return 0
    if text == "strict":
        return 2
    return 1  # Lax default


def _ensure_cookies_table(connection: sqlite3.Connection) -> Set[str]:
    rows = connection.execute("PRAGMA table_info(moz_cookies)").fetchall()
    if not rows:
        connection.execute(
            """
            CREATE TABLE moz_cookies (
                id INTEGER PRIMARY KEY,
                originAttributes TEXT NOT NULL DEFAULT '',
                name TEXT,
                value TEXT,
                host TEXT,
                path TEXT,
                expiry INTEGER,
                lastAccessed INTEGER,
                creationTime INTEGER,
                isSecure INTEGER,
                isHttpOnly INTEGER,
                inBrowserElement INTEGER DEFAULT 0,
                sameSite INTEGER DEFAULT 0,
                rawSameSite INTEGER DEFAULT 0,
                schemeMap INTEGER DEFAULT 0,
                CONSTRAINT moz_uniqueid UNIQUE (name, host, path, originAttributes)
            )
            """
        )
        connection.execute("PRAGMA user_version = 15")
        rows = connection.execute("PRAGMA table_info(moz_cookies)").fetchall()
    return {row[1] for row in rows}


def cmd_cookies_import(args):
    """Import Playwright / Cookie-Editor JSON cookies into an identity's cookies.sqlite."""
    profiles_dir = Path(args.profiles)
    if runtime_state(profiles_dir, args.id):
        return _fail("环境正在运行中，请先停止后再导入 Cookie")
    ident_dir = profiles_dir / args.id
    if not (ident_dir / "identity.json").is_file():
        return _fail("找不到目标环境")
    source = Path(args.input).expanduser()
    if not source.is_file():
        return _fail(f"找不到 Cookie 文件：{source}")
    try:
        raw = json.loads(source.read_text(encoding="utf-8-sig"))
    except Exception as e:
        return _fail(f"Cookie 文件不是有效的 JSON：{e}")
    if isinstance(raw, dict) and isinstance(raw.get("cookies"), list):
        raw = raw["cookies"]
    if not isinstance(raw, list):
        return _fail("Cookie 文件格式不正确：应为 JSON 数组")

    profile = ident_dir / "profile"
    profile.mkdir(parents=True, exist_ok=True)
    database = profile / "cookies.sqlite"

    now_us = int(time.time() * 1_000_000)
    default_expiry = int(time.time()) + 365 * 24 * 3600
    imported = 0
    skipped = 0

    connection = sqlite3.connect(database)
    try:
        columns = _ensure_cookies_table(connection)
        user_version = int(connection.execute("PRAGMA user_version").fetchone()[0] or 0)
        is_ms = user_version >= 16
        for item in raw:
            if not isinstance(item, dict):
                skipped += 1
                continue
            name = str(item.get("name") or "")
            host = str(item.get("domain") or item.get("host") or "").strip()
            if not name or not host:
                skipped += 1
                continue
            value = str(item.get("value") if item.get("value") is not None else "")
            path = str(item.get("path") or "/")
            exp_raw = item.get("expires")
            if exp_raw is None:
                exp_raw = item.get("expirationDate")
            try:
                import math
                exp_val = float(exp_raw) if exp_raw is not None else float(default_expiry)
                expiry = int(exp_val) if math.isfinite(exp_val) else default_expiry
            except (TypeError, ValueError, OverflowError):
                expiry = default_expiry
            if expiry <= 0:
                expiry = default_expiry
            if is_ms and expiry < 10_000_000_000:
                expiry *= 1000
            is_secure = 1 if item.get("secure") else 0
            is_http_only = 1 if item.get("httpOnly") else 0
            same_site = _parse_same_site(item.get("sameSite"))
            scheme_map = 2 if is_secure else 3  # 2=https, 3=http|https

            record: Dict[str, Any] = {
                "originAttributes": "",
                "name": name,
                "value": value,
                "host": host,
                "path": path,
                "expiry": expiry,
                "lastAccessed": now_us,
                "creationTime": now_us,
                "isSecure": is_secure,
                "isHttpOnly": is_http_only,
                "inBrowserElement": 0,
                "sameSite": same_site,
                "rawSameSite": same_site,
                "schemeMap": scheme_map,
            }
            if "baseDomain" in columns:
                parts = host.lstrip(".").split(".")
                record["baseDomain"] = ".".join(parts[-2:]) if len(parts) >= 2 else host.lstrip(".")

            cols = [c for c in record if c in columns]
            placeholders = ", ".join("?" for _ in cols)
            col_sql = ", ".join(cols)
            connection.execute(
                f"INSERT OR REPLACE INTO moz_cookies ({col_sql}) VALUES ({placeholders})",
                [record[c] for c in cols],
            )
            imported += 1
        connection.commit()
    finally:
        connection.close()

    return _emit({"id": args.id, "imported": imported, "skipped": skipped, "file": str(source)})


def cmd_preview_import(args):
    with zipfile.ZipFile(Path(args.archive).expanduser()) as archive:
        _, _, preview = archives.single_plan(archive, Path(args.profiles), verify=True)
    return _emit(preview)


def cmd_import(args):
    profiles_dir = Path(args.profiles)
    archive_path = Path(args.archive).expanduser()
    if not archive_path.is_file():
        return _fail(f"找不到身份包：{archive_path}")
    with zipfile.ZipFile(archive_path) as archive:
        entries, imported, preview = archives.single_plan(archive, profiles_dir)
        if getattr(args, "token", None) and args.token != preview["token"]:
            raise ValueError("身份包或本地同 ID 资料已经改变，请重新预览")
        target_id = imported.id
        while os.path.lexists(profiles_dir / target_id):
            target_id = uuid.uuid4().hex[:12]
            imported.id = target_id
        # Append the imported environment to the end of the current ordering.
        imported.sort_order = next_sort_order(profiles_dir)
        target = profiles_dir / target_id
        profiles_dir.mkdir(parents=True, exist_ok=True)
        # Keep unfinished imports outside the folder enumerated by the UI.
        with tempfile.TemporaryDirectory(dir=profiles_dir.parent, prefix=".cacer-import-") as temp:
            stage = Path(temp) / "pending"
            stage.mkdir()
            for member, relative in entries:
                if relative.parts[0] == "profile" and len(relative.parts) > 1:
                    out = stage / relative
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as src, out.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
            write_text_atomic(
                stage / "identity.json",
                json.dumps(imported.to_dict(), ensure_ascii=False, indent=2),
            )
            stage.rename(target)
    return _emit(_identity_summary(imported, None))


def cmd_rebuild(args):
    profiles_dir = Path(args.profiles)
    if runtime_state(profiles_dir, args.id):
        raise ValueError("identity is running; stop it first")
    target = profiles_dir / args.id
    source_file = target / "identity.json"
    original = source_file.read_bytes()
    source = Identity.from_dict(json.loads(original))
    if source.id != recovery.check_id(args.id):
        return _fail("原环境 ID 与目录不一致")
    _apply_edit(source, args, profiles_dir, persist=False)
    # Generate without publishing a temporary environment or holding the lock.
    rebuilt = create_identity(
        source.name,
        os=args.os or source.engine_os,
        country=args.country or source.geo.country,
        profiles_dir=profiles_dir,
        max_draws=args.max_draws,
        network_mode=source.network_mode,
        proxy_server=source.proxy_server,
        proxy_source=source.proxy_source,
        proxy_node=source.proxy_node,
        note=source.note,
        ui_locale=source.launcher.ui_locale or "",
        memory_cache=source.launcher.memory_cache,
        sort_order=source.sort_order,
        persist=False,
    )
    with _mutation_lock(profiles_dir):
        if runtime_state(profiles_dir, args.id):
            raise ValueError("identity is running; stop it first")
        if not source_file.is_file() or source_file.read_bytes() != original:
            raise ValueError("环境在生成指纹期间已变更，请重新打开后重试")
        rebuilt.id = source.id
        rebuilt.disabled_extensions = list(source.disabled_extensions)
        with tempfile.TemporaryDirectory(dir=profiles_dir.parent, prefix=".cacer-rebuild-") as temp:
            rebuilt.save(Path(temp))
            backup = recovery.new_entry(profiles_dir, args.id, "snapshot")
            target.rename(backup)
            try:
                (Path(temp) / source.id).rename(target)
            except BaseException:
                backup.rename(target)
                raise
        recovery.prune_snapshots(profiles_dir, backup)
    print(json.dumps(_identity_summary(rebuilt, None), ensure_ascii=False))
    return 0


def cmd_delete(args):
    profiles_dir = Path(args.profiles)
    if runtime_state(profiles_dir, args.id):
        return _fail("环境正在运行中，请先停止后再删除")
    d = profiles_dir / args.id
    if not (d / "identity.json").is_file():
        return _fail(f"找不到环境：{args.id}")
    return _emit(recovery.discard(profiles_dir, args.id, args.purge_profile))


def cmd_recovery_list(args):
    return _emit(recovery.inventory(Path(args.profiles)))


def cmd_recovery_restore(args):
    restored = recovery.restore(Path(args.profiles), args.kind, args.key,
                                as_copy=args.as_copy, archive=args.archive)
    return _emit(_identity_summary(restored, None))


def cmd_recovery_purge(args):
    return _emit(recovery.purge(Path(args.profiles), args.kind, args.key))


def cmd_edit(args):
    profiles_dir = Path(args.profiles)
    ident_file = profiles_dir / args.id / "identity.json"
    if not ident_file.is_file():
        return _fail(f"找不到环境：{args.id}")
    if runtime_state(profiles_dir, args.id) and any((
        args.network is not None,
        args.proxy_server is not None,
        args.proxy_source is not None,
        args.proxy_node is not None,
        args.clear_proxy,
    )):
        return _fail("浏览器运行中只能修改名称、备注、界面语言、内存缓存和扩展开关；网络与代理设置请先停止浏览器")
    ident = Identity.load(ident_file)
    if ident.id != args.id:
        return _fail("环境 ID 与目录不一致")
    _apply_edit(ident, args, profiles_dir)
    return _emit(_identity_summary(ident, None))


def _apply_edit(ident, args, profiles_dir, *, persist=True):
    ident.update_meta(
        name=args.name, note=args.note, network_mode=args.network,
        proxy_server=args.proxy_server,
        proxy_source=args.proxy_source,
        proxy_node=args.proxy_node,
        clear_proxy=args.clear_proxy,
        ui_locale=args.ui_locale,
        memory_cache=args.memory_cache,
        disabled_extensions=(
            [slug.strip() for slug in (args.disabled_extensions or "").split(",") if slug.strip()]
            if args.disabled_extensions is not None else None
        ),
        profiles_dir=profiles_dir, persist=persist,
    )


def cmd_reorder(args):
    """Persist a GUI drag-and-drop ordering (safe while browsers run)."""
    profiles_dir = Path(args.profiles)
    requested = [x.strip() for x in (args.ids or "").split(",") if x.strip()]
    if not requested:
        return _fail("排序列表不能为空")
    existing = _load_identities(profiles_dir)
    by_id = {ident.id: ident for ident in existing}
    requested = list(dict.fromkeys(requested))
    unknown = [ident_id for ident_id in requested if ident_id not in by_id]
    if unknown:
        return _fail(f"找不到环境：{unknown[0]}")
    # Any identity the caller did not mention keeps its relative position after
    # the explicitly ordered ones.
    selected = set(requested)
    ordered = requested + [ident.id for ident in existing if ident.id not in selected]
    changed = []
    try:
        for index, ident_id in enumerate(ordered):
            if by_id[ident_id].sort_order == index:
                continue
            path = profiles_dir / ident_id / "identity.json"
            before = path.read_bytes()
            data = json.loads(before)
            if data.get("id") != ident_id:
                raise ValueError("环境列表已变更，请刷新后重试")
            # Preserve metadata introduced by other versions.
            data["sort_order"] = index
            after = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            write_bytes_atomic(path, after)
            changed.append((path, before, after))
    except Exception as exc:
        failed = []
        for path, before, after in reversed(changed):
            try:
                if path.read_bytes() != after:
                    failed.append(path.parent.name)
                else:
                    write_bytes_atomic(path, before)
            except OSError:
                failed.append(path.parent.name)
        if failed:
            raise RuntimeError("部分环境的排序未能还原，请重新核对：" + "、".join(failed)) from exc
        raise
    return _emit({"order": ordered})


def cmd_font_requirements(args):
    """Resolve the engine's final font draw without starting a browser."""
    from .launcher import required_font_families
    profiles_dir = Path(args.profiles)
    if args.id == "__all__":
        fonts_set: Set[str] = set()
        languages_set: Set[str] = set()
        countries_set: Set[str] = set()
        for ident in _load_identities(profiles_dir):
            try:
                fonts_set.update(required_font_families(ident))
            except Exception:
                pass
            if ident.geo.country:
                countries_set.add(ident.geo.country)
            if ident.geo.locale:
                languages_set.add(ident.geo.locale)
            if ident.launcher.ui_locale:
                languages_set.add(ident.launcher.ui_locale)
            for lang in (ident.geo.languages or []):
                if lang:
                    languages_set.add(lang)
        return _emit({
            "fonts": sorted(fonts_set),
            "countries": sorted(countries_set),
            "languages": sorted(languages_set),
        })
    if not args.id or not all(char.isascii() and (char.isalnum() or char in "-_") for char in args.id):
        raise ValueError("无效环境 ID")
    identity = Identity.load(profiles_dir / args.id / "identity.json")
    return _emit({"fonts": required_font_families(identity),
                  "country": identity.geo.country,
                  "languages": identity.geo.languages,
                  "locale": identity.geo.locale,
                  "ui_locale": identity.launcher.ui_locale})


def _request_launch(profiles_dir: Path, identity_id: str):
    """Reserve the identity before the helper may start any browser work."""
    state = runtime_state(profiles_dir, identity_id)
    if state:
        raise ValueError("无法核对运行状态，请检查本地窗口" if state["status"] == "unknown" else "该环境已在运行中")
    folder = profiles_dir / identity_id
    if not (folder / "identity.json").is_file():
        raise ValueError(f"找不到环境：{identity_id}")
    ident = Identity.load(folder / "identity.json")
    if ident.id != identity_id:
        raise ValueError("环境 ID 与目录不一致")
    request = uuid.uuid4().hex
    use_daemon = os.environ.get("CACER_DISABLE_DAEMON", "") != "1"
    if use_daemon:
        try:
            dstate = ensure_daemon(profiles_dir, timeout=10.0)
            with _marker_guard(profiles_dir, identity_id):
                record_history(profiles_dir, identity_id, "requested")
                state = {
                    "pid": int(dstate["pid"]),
                    "mode": "daemon",
                    "request_id": request,
                    "name": ident.name,
                    "status": "starting",
                    "network_mode": ident.network_mode,
                    "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                }
                if dstate.get("created") is not None:
                    state["created"] = dstate["created"]
                _write_runtime(profiles_dir, identity_id, state)
                resp = daemon_rpc(
                    profiles_dir,
                    {"action": "launch", "id": identity_id, "request_id": request},
                    timeout=10.0,
                )
                if not resp.get("ok"):
                    _runtime_path(profiles_dir, identity_id).unlink(missing_ok=True)
                    raise RuntimeError(str(resp.get("error") or "守护进程拒绝启动"))
            return None, state
        except Exception:
            # Fall back transparently to the proven single-process _run helper
            # (e.g. when a test mocks Popen or the daemon cannot bind loopback).
            path = _runtime_path(profiles_dir, identity_id)
            cur = read_marker(path)
            if cur and cur.get("request_id") == request:
                path.unlink(missing_ok=True)
    helper_python = sys.executable
    if os.name == "nt":
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        if pythonw.is_file():
            helper_python = str(pythonw)
    with _marker_guard(profiles_dir, identity_id), (folder / "helper.log").open("wb") as log_file:
        record_history(profiles_dir, identity_id, "requested")
        try:
            proc = subprocess.Popen(
                [helper_python, str(Path(__file__).with_name("bootstrap.py")),
                 "--profiles", str(profiles_dir), "_run", identity_id, "--request-id", request],
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                cwd=str(Path(__file__).resolve().parent.parent),
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                stdout=log_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            )
            state = {
                "pid": proc.pid, "request_id": request, "name": ident.name, "status": "starting",
                "network_mode": ident.network_mode, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            }
            created = _process_start_time(proc.pid)
            if created is not None:
                state["created"] = created
            if proc.poll() is not None or (os.name == "nt" and not created):
                raise RuntimeError("启动助手未能正常登记，请检查运行环境。")
            # If this write fails the helper cannot pass _publish_stage and exits.
            _write_runtime(profiles_dir, identity_id, state)
        except BaseException:
            record_history(profiles_dir, identity_id, "failed")
            raise
    return proc, state


def cmd_launch(args):
    profiles_dir = Path(args.profiles).resolve()
    with _mutation_lock(profiles_dir):
        proc, initial = _request_launch(profiles_dir, args.id)
    if args.no_wait:
        return _emit(initial)

    # Only the short reservation takes the mutation lock. Stop remains
    # available while the browser is preparing, even for a synchronous caller.
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        state = runtime_state(profiles_dir, args.id)
        if not same_instance(state, initial) or (proc is not None and proc.poll() is not None):
            return _fail("启动未完成，窗口已关闭或状态无法核实，请检查启动记录。")
        if state["status"] == "running":
            return _emit(state)
        time.sleep(0.25)
    record_history(profiles_dir, args.id, "timeout")
    return _fail("等待窗口就绪超时（60 秒）。启动请求仍在列表中，请核对状态或取消启动。")


def _stop_one(
    profiles_dir: Path,
    identity_id: str,
    state: Dict[str, Any],
    *,
    hibernate: bool = False,
) -> Dict[str, Any]:
    path = _runtime_path(profiles_dir, identity_id)
    with _marker_guard(profiles_dir, identity_id):
        current = read_marker(path)
        if state.get("status") == "unknown" or not same_instance(state, current):
            raise RuntimeError("无法确认窗口归属，请重新核对状态")
        pid = current["pid"]
        is_daemon = current.get("mode") == "daemon"
        if os.name == "nt" and (not current.get("created") or _process_start_time(pid) != current["created"]):
            raise RuntimeError("无法确认进程归属，已取消停止")
        current["stop_requested"] = True
        _write_runtime(profiles_dir, identity_id, current)
        ok = False
        used_daemon_rpc = False
        if is_daemon:
            try:
                resp = daemon_rpc(
                    profiles_dir,
                    {
                        "action": "stop",
                        "id": identity_id,
                        "request_id": current["request_id"],
                        "hibernate": hibernate,
                    },
                    timeout=12.0,
                )
                if resp.get("ok"):
                    ok = True
                    used_daemon_rpc = True
            except Exception:
                pass
            if not used_daemon_rpc:
                bpid = int(current.get("browser_pid") or 0)
                bcreated = current.get("browser_created")
                if bpid > 0 and (os.name != "nt" or not bcreated or _process_start_time(bpid) == bcreated):
                    ok = _kill_tree(bpid, {int(current.get("mihomo_pid") or 0)})
        else:
            ok = _kill_tree(pid, {int(current.get("mihomo_pid") or 0)})
    if used_daemon_rpc:
        for _ in range(25):
            if not read_marker(path) and not profile_busy(path.parent):
                return {"stopped": identity_id, "pid": pid, "killed": ok, "hibernated": hibernate}
            time.sleep(0.2)
    check_pid = int(current.get("browser_pid") or 0) if is_daemon else pid
    for _ in range(21):
        pid_dead = True if (is_daemon and check_pid <= 0) else (_pid_alive(check_pid) is False)
        if pid_dead and not profile_busy(path.parent):
            break
        time.sleep(0.25)
    else:
        raise RuntimeError(f"无法确认环境 {identity_id} 已退出，请检查浏览器窗口并重试")
    with _marker_guard(profiles_dir, identity_id):
        latest = read_marker(path)
        if latest and not same_instance(latest, current):
            raise RuntimeError("运行记录已改变，请重新核对状态")
        if latest:
            _release_proxy(profiles_dir, identity_id, latest)
            path.unlink(missing_ok=True)
            event = "hibernate" if hibernate else ("cancelled" if current.get("status") == "starting" else "stop")
            record_history(profiles_dir, identity_id, event)
    return {"stopped": identity_id, "pid": pid, "killed": ok, "hibernated": hibernate}


def cmd_hibernate(args):
    profiles_dir = Path(args.profiles)
    state = runtime_state(profiles_dir, args.id)
    if not state:
        return _fail("该环境当前未在运行")
    return _emit(_stop_one(profiles_dir, args.id, state, hibernate=True))


def cmd_hibernate_all(args):
    profiles_dir = Path(args.profiles)
    snapshot = _process_snapshot()
    stopped = []
    failed = []
    for identity_id in _running_ids(profiles_dir):
        state = runtime_state(profiles_dir, identity_id, snapshot)
        if state:
            try:
                stopped.append(_stop_one(profiles_dir, identity_id, state, hibernate=True))
            except (OSError, RuntimeError) as exc:
                failed.append(f"{identity_id}（{exc}）")
    if failed:
        return _fail(f"已休眠 {len(stopped)} 个，未能休眠 {len(failed)} 个。" + "、".join(failed))
    return _emit({"hibernated": stopped, "count": len(stopped)})


def cmd_runtime_prefs(args):
    from .launcher import PERFORMANCE_MODES
    root = proxy_data_root(Path(args.profiles))
    if args.performance_mode:
        mode = args.performance_mode.strip().lower()
        if mode not in PERFORMANCE_MODES:
            raise ValueError("不支持的性能模式")
        save_settings(root, {"performance_mode": mode})
    mode = str(load_settings(root).get("performance_mode") or "balanced")
    if mode not in PERFORMANCE_MODES:
        mode = "balanced"
    return _emit({"performance_mode": mode})


def cmd_daemon(args):
    return run_daemon(Path(args.profiles))


def cmd_stop(args):
    profiles_dir = Path(args.profiles)
    state = runtime_state(profiles_dir, args.id)
    if not state:
        return _fail("该环境当前未在运行")
    return _emit(_stop_one(profiles_dir, args.id, state))


def cmd_stop_all(args):
    profiles_dir = Path(args.profiles)
    snapshot = _process_snapshot()
    stopped = []
    failed = []
    for identity_id in _running_ids(profiles_dir):
        state = runtime_state(profiles_dir, identity_id, snapshot)
        if state:
            try:
                stopped.append(_stop_one(profiles_dir, identity_id, state))
            except (OSError, RuntimeError) as exc:
                failed.append(f"{identity_id}（{exc}）")
    if failed:
        return _fail(f"已确认停止 {len(stopped)} 个，未能确认 {len(failed)} 个。"
                     + "、".join(failed))
    return _emit({"stopped": stopped, "count": len(stopped)})


def cmd_status(args):
    profiles_dir = Path(args.profiles)
    snapshot = _process_snapshot()
    running = []
    for ident in _load_identities(profiles_dir):
        state = runtime_state(profiles_dir, ident.id, snapshot)
        if state:
            running.append(_identity_summary(ident, state))
    print(json.dumps(running, ensure_ascii=False))
    return 0


def cmd_history(args):
    try:
        items = _history_records(proxy_data_root(Path(args.profiles)))
    except OSError as exc:
        raise ValueError("启动记录暂时无法读取，请重试") from exc
    return _emit({"items": items[: max(1, int(args.limit))]})


# ------------------------------------------------------------ _run helper


def _unique_download_path(directory: Path, suggested_name: str) -> Path:
    """Resolve a non-colliding host path inside Downloads for a browser download."""
    raw = Path(suggested_name or "download").name
    cleaned = "".join("_" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in raw).strip(" .")
    if not cleaned:
        cleaned = "download"
    candidate = directory / cleaned
    if not candidate.exists():
        return candidate
    stem = candidate.stem or "download"
    suffix = candidate.suffix
    for idx in range(1, 1000):
        numbered = directory / f"{stem} ({idx}){suffix}"
        if not numbered.exists():
            return numbered
    return directory / f"{stem}-{uuid.uuid4().hex[:6]}{suffix}"


_DOWNLOAD_TOAST_JS = """(payload) => {
  try {
    const HOST_ID = "__cacer_download_toast_host__";
    let host = document.getElementById(HOST_ID);
    let root;
    if (!host) {
      host = document.createElement("div");
      host.id = HOST_ID;
      host.style.cssText = "position:fixed;top:16px;right:16px;z-index:2147483647;pointer-events:none;";
      root = host.attachShadow({ mode: "closed" });
      const style = document.createElement("style");
      style.textContent = `
        .stack { display:flex; flex-direction:column; gap:8px; font-family:system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif; }
        .toast {
          pointer-events:auto; display:flex; align-items:flex-start; gap:10px;
          min-width:260px; max-width:360px; padding:11px 14px; border-radius:10px;
          background:#ffffff; color:#18181b; border:1px solid #e4e4e7;
          box-shadow:0 10px 28px rgba(0,0,0,.14); font-size:13px; line-height:1.45;
          opacity:0; transform:translateY(-6px); transition:opacity .18s ease, transform .18s ease;
        }
        .toast.show { opacity:1; transform:translateY(0); }
        .dot { width:8px; height:8px; border-radius:999px; margin-top:5px; flex:0 0 auto; background:#16a34a; }
        .toast.started .dot { background:#2563eb; }
        .toast.fail .dot { background:#dc2626; }
        .body { flex:1; min-width:0; }
        .title { font-weight:600; color:#18181b; }
        .name { margin-top:2px; color:#27272a; word-break:break-all; }
        .dir { margin-top:2px; font-size:11.5px; color:#71717a; word-break:break-all; }
        .close {
          border:none; background:transparent; color:#71717a; cursor:pointer;
          font-size:16px; line-height:1; padding:0 2px; flex:0 0 auto;
        }
        .close:hover { color:#18181b; }
      `;
      const stack = document.createElement("div");
      stack.className = "stack";
      root.append(style, stack);
      (document.documentElement || document.body).appendChild(host);
      host._cacerStack = stack;
    }
    const stack = host._cacerStack;
    if (!stack) return;
    const item = document.createElement("div");
    const state = payload.state || (payload.failed ? "failed" : "completed");
    item.className = state === "failed" ? "toast fail" : state === "started" ? "toast started" : "toast";
    const dot = document.createElement("span");
    dot.className = "dot";
    const body = document.createElement("div");
    body.className = "body";
    const title = document.createElement("div");
    title.className = "title";
    title.textContent = state === "failed" ? "下载失败" : state === "started" ? "开始下载" : "下载完成";
    const name = document.createElement("div");
    name.className = "name";
    name.textContent = payload.filename || "download";
    const dir = document.createElement("div");
    dir.className = "dir";
    dir.textContent = state === "failed"
      ? (payload.directory || "请重试")
      : state === "started"
        ? ("正在保存至 " + (payload.directory || ""))
        : ("已保存至 " + (payload.directory || ""));
    body.append(title, name, dir);
    const close = document.createElement("button");
    close.className = "close";
    close.type = "button";
    close.textContent = "×";
    const remove = () => {
      item.classList.remove("show");
      setTimeout(() => {
        item.remove();
        if (!stack.childElementCount) host.remove();
      }, 180);
    };
    close.addEventListener("click", remove);
    item.append(dot, body, close);
    stack.appendChild(item);
    requestAnimationFrame(() => item.classList.add("show"));
    setTimeout(remove, state === "started" ? 3000 : 5000);
  } catch (_) {}
}"""


def _notify_download_toast(
    context,
    page,
    filename: str,
    directory: str,
    state: str = "completed",
) -> None:
    """Show a non-intrusive download status toast in the active browser page."""
    candidates = []
    if page is not None:
        candidates.append(page)
    for existing in reversed(list(getattr(context, "pages", []) or [])):
        if existing is not page:
            candidates.append(existing)
    for target_page in candidates:
        try:
            is_closed = getattr(target_page, "is_closed", None)
            if callable(is_closed) and is_closed():
                continue
            target_page.evaluate(
                _DOWNLOAD_TOAST_JS,
                {"filename": filename, "directory": directory, "state": state},
            )
            return
        except Exception:
            continue


def _downloads_log_path(profiles_dir: Path) -> Path:
    data_root = Path(profiles_dir).expanduser().resolve().parent
    data_root.mkdir(parents=True, exist_ok=True)
    return data_root / "downloads.json"


def _load_download_records(profiles_dir: Path) -> List[Dict[str, Any]]:
    path = _downloads_log_path(profiles_dir)
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    raw = json.loads(content)
    if not isinstance(raw, list) or not all(isinstance(item, dict) for item in raw):
        raise ValueError("下载记录格式异常，已保留原文件")
    ids = set()
    for item in raw:
        key = item.get("id")
        if not isinstance(key, str) or not key:
            raise ValueError("下载记录缺少标识，已保留原文件")
        if key in ids:
            raise ValueError("下载记录标识重复，已保留原文件")
        ids.add(key)
    return raw


def _record_download(
    profiles_dir: Optional[Path],
    *,
    filename: str,
    path: str,
    directory: str,
    size: Optional[int],
    identity_id: str,
    identity_name: str,
    status: str,
) -> None:
    if profiles_dir is None:
        return
    try:
        item = {
            "id": uuid.uuid4().hex[:12],
            "filename": filename,
            "path": path,
            "directory": directory,
            "size": max(0, int(size)) if size is not None else None,
            "identity_id": identity_id,
            "identity_name": identity_name,
            "status": status,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        log = _downloads_log_path(profiles_dir)
        with file_lock(log.with_suffix(".lock"), timeout=5):
            records = _load_download_records(profiles_dir)
            records.insert(0, item)
            write_text_atomic(log, json.dumps(records[:200], ensure_ascii=False, indent=2))
    except (OSError, ValueError, TypeError, RecursionError, OverflowError) as exc:
        # A history error must never turn a completed file into a failed download.
        print(f"无法保存下载记录：{type(exc).__name__}", file=sys.stderr)


def cmd_downloads_list(args):
    records = _load_download_records(Path(args.profiles))
    enriched = []
    for item in records:
        entry = dict(item)
        p = entry.get("path") or ""
        entry["exists"] = bool(isinstance(p, str) and p and Path(p).is_file())
        enriched.append(entry)
    _emit(enriched)
    return 0


def cmd_downloads_clear(args):
    path = _downloads_log_path(Path(args.profiles))
    with file_lock(path.with_suffix(".lock"), timeout=5):
        _load_download_records(Path(args.profiles))
        write_text_atomic(path, "[]")
    _emit({"ok": True})
    return 0


def _save_download(download, directory: Path, suggested: str) -> Path:
    """Finish in staging and publish without overwriting a concurrent download."""
    with tempfile.TemporaryDirectory(prefix=".cacer-download-", dir=directory, ignore_cleanup_errors=True) as staging:
        staged = Path(staging) / "partial"
        download.save_as(str(staged))
        for _ in range(1000):
            target = _unique_download_path(directory, suggested)
            try:
                if os.name == "nt":
                    # Windows rename fails when the destination already exists.
                    staged.rename(target)
                else:
                    os.link(staged, target)
                return target
            except FileExistsError:
                continue
        raise FileExistsError("无法分配新的下载文件名")


def _attach_download_persistence(
    context,
    downloads_dir: Path,
    *,
    profiles_dir: Optional[Path] = None,
    identity_id: str = "",
    identity_name: str = "",
) -> None:
    """Persist Playwright-intercepted downloads with their real filenames on the host.

    Playwright stores downloads under UUID names in a temporary staging folder.
    Saving each download explicitly keeps the user's downloaded files in their
    host Downloads folder, deletes the staging artifact, records the download
    for Cacer Manager's Downloads view, and shows start/finish toasts in the
    browser window.
    """
    downloads_dir.mkdir(parents=True, exist_ok=True)
    attached: Set[int] = set()

    def _bind(page) -> None:
        key = id(page)
        if key in attached:
            return
        attached.add(key)

        def _on_download(download) -> None:
            suggested = getattr(download, "suggested_filename", "") or "download"
            _notify_download_toast(context, page, suggested, str(downloads_dir), state="started")
            try:
                target = _save_download(download, downloads_dir, suggested)
            except Exception:
                _record_download(
                    profiles_dir,
                    filename=suggested,
                    path="",
                    directory=str(downloads_dir),
                    size=0,
                    identity_id=identity_id,
                    identity_name=identity_name,
                    status="failed",
                )
                _notify_download_toast(context, page, suggested, str(downloads_dir), state="failed")
                return
            # Publication succeeded. Cleanup, metadata or history failures
            # must never trigger a second, contradictory failure entry.
            try:
                download.delete()
            except Exception:
                pass
            try:
                size = target.stat().st_size
            except OSError:
                size = None
            _record_download(
                profiles_dir,
                filename=target.name,
                path=str(target),
                directory=str(target.parent),
                size=size,
                identity_id=identity_id,
                identity_name=identity_name,
                status="completed",
            )
            _notify_download_toast(context, page, target.name, str(target.parent), state="completed")

        try:
            page.on("download", _on_download)
            page.on("close", lambda *_: attached.discard(key))
        except Exception:
            attached.discard(key)

    for existing in list(getattr(context, "pages", []) or []):
        _bind(existing)
    try:
        context.on("page", _bind)
    except Exception:
        pass


def cmd_run(args):
    """Internal: detached process that owns the browser until the window closes."""
    profiles_dir = Path(args.profiles)
    request = args.request_id
    event = "failed"
    try:
        _publish_stage(profiles_dir, args.id, request, {})
        ident = Identity.load(profiles_dir / args.id / "identity.json")

        # Subscription routing: attach to the subscription's shared mihomo core,
        # which gives this identity its own listener port. Manual proxy_server
        # keeps its existing behaviour.
        mihomo = None
        proxy_override = None
        if ident.network_mode == "proxy" and ident.proxy_source and ident.proxy_node:
            event = "network_failed"
            _publish_stage(profiles_dir, args.id, request, {"mihomo_source": ident.proxy_source})
            mihomo = acquire_mihomo(
                profiles_dir, args.id, ident.proxy_source, ident.proxy_node
            )
            event = "failed"
            proxy_override = f"socks5://127.0.0.1:{mihomo.port}"
        details = {}
        if mihomo is not None:
            details.update(mihomo_pid=mihomo.pid, mihomo_source=mihomo.source, mihomo_port=mihomo.port)
        _publish_stage(profiles_dir, args.id, request, details)
        label = f"{ident.name} · {ident.id[-6:]}"
        opts = build_launch_options(
            ident, profiles_dir=profiles_dir,
            proxy_override=proxy_override,
            marker_label=label,
        )

        from camoufox.sync_api import Camoufox

        with Camoufox(**opts) as browser:
            _attach_download_persistence(
                browser,
                host_downloads_dir(),
                profiles_dir=profiles_dir,
                identity_id=ident.id,
                identity_name=ident.name,
            )
            # The persistent context already opens one page of its own;
            # reusing it instead of new_page() avoids double windows.
            page = browser.pages[0] if browser.pages else browser.new_page()
            saved_tabs = read_hibernated_tabs(profiles_dir, args.id)
            if saved_tabs:
                clear_hibernated_tabs(profiles_dir, args.id)
                for idx, url in enumerate(saved_tabs):
                    try:
                        target_page = page if idx == 0 else browser.new_page()
                        target_page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    except Exception:
                        pass
            # Keep instance-specific text out of the engine-wide style sheet.
            try:
                page.evaluate("document.title = " + json.dumps("Cacer · " + label))
            except Exception:
                pass
            _publish_stage(profiles_dir, args.id, request, {"status": "running"})
            event = "closed"
            try:
                # Camoufox returns a BrowserContext here, not Browser. Watch
                # the underlying browser connection; calling is_connected()
                # directly on the context raises and would close the window.
                engine = getattr(browser, "browser", None)
                if engine is not None:
                    while engine.is_connected():
                        # Keep servicing the Playwright connection. An idle
                        # client keeps queueing protocol events (console
                        # messages from script-heavy pages such as Google's
                        # sign-in flow) until the pipe fills and the browser's
                        # main thread blocks: typing, navigation and even the
                        # window's remote commands all hang. A client-side
                        # wait drains those events without touching the page.
                        try:
                            live = [p for p in browser.pages if not p.is_closed()]
                        except Exception:
                            live = []
                        if live:
                            try:
                                live[0].wait_for_timeout(250)
                            except Exception:
                                time.sleep(0.5)
                        else:
                            time.sleep(0.5)
                else:
                    # Fallback for engines that do not expose context.browser.
                    # The startup page may be replaced, so inspect all pages.
                    empty_since = None
                    while True:
                        pages = [p for p in browser.pages if not p.is_closed()]
                        if pages:
                            empty_since = None
                        else:
                            empty_since = empty_since or time.monotonic()
                            if time.monotonic() - empty_since > 2:
                                break
                        time.sleep(0.5)
            except Exception:
                # Browser process died under us; the context manager reaps.
                event = "interrupted"
    except ExtensionSyncError:
        event = "extension_failed"
        raise
    finally:
        _finish_instance(profiles_dir, args.id, request, event)
    return 0


# ------------------------------------------------------------ proxy admin


def cmd_proxy_sources(args):
    root = proxy_data_root(Path(args.profiles))
    print(json.dumps({
        "sources": list_sources(root),
        "core": detect_core(root),
    }, ensure_ascii=False))
    return 0


def cmd_proxy_nodes(args):
    root = proxy_data_root(Path(args.profiles))
    config = load_source(root, args.source)
    print(json.dumps({
        "source": Path(args.source).name,
        "nodes": node_list(config),
    }, ensure_ascii=False))
    return 0


def cmd_proxy_import(args):
    root = proxy_data_root(Path(args.profiles))
    result = import_subscription(
        root, kind=args.kind, value=args.value, name=args.name, label=args.label,
        conflict=args.conflict, expected=args.expected,
        commit_lock=_mutation_lock(Path(args.profiles)),
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0


def cmd_proxy_rename(args):
    root = proxy_data_root(Path(args.profiles))
    print(json.dumps(rename_source(root, args.source, args.label), ensure_ascii=False))
    return 0


def cmd_proxy_delete(args):
    root = proxy_data_root(Path(args.profiles))
    print(json.dumps(delete_source(root, args.source), ensure_ascii=False))
    return 0


def cmd_proxy_refresh(args):
    profiles_dir = Path(args.profiles)
    root = proxy_data_root(profiles_dir)
    result = refresh_source(root, args.source, commit_lock=_mutation_lock(profiles_dir))
    return _emit(result)


def cmd_proxy_set_core(args):
    root = proxy_data_root(Path(args.profiles))
    path = Path(args.path).expanduser()
    if not path.is_file():
        print(json.dumps({"error": f"文件不存在：{path}"}, ensure_ascii=False))
        return 1
    save_settings(root, {"mihomo_path": str(path)})
    print(json.dumps(detect_core(root), ensure_ascii=False))
    return 0


def cmd_proxy_discover(args):
    print(json.dumps({"configs": discover_clash_configs()}, ensure_ascii=False))
    return 0


# ---------------------------------------------------------- extension center


def cmd_ext_list(args):
    print(json.dumps({
        "extensions": list_extensions(Path(args.profiles)),
    }, ensure_ascii=False))
    return 0


def cmd_ext_search(args):
    try:
        result = search_extensions(Path(args.profiles), args.query, args.limit)
    except Exception as exc:
        print(json.dumps({"error": f"搜索扩展失败：{exc}"}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


def cmd_ext_install(args):
    try:
        entry = install_from_amo(Path(args.profiles), args.slug,
                                 commit_lock=_mutation_lock(Path(args.profiles)))
    except Exception as exc:
        print(json.dumps({"error": f"安装扩展失败：{exc}"}, ensure_ascii=False))
        return 1
    print(json.dumps(entry, ensure_ascii=False))
    return 0


def cmd_ext_import(args):
    try:
        entry = import_extension(Path(args.profiles), args.path,
                                 commit_lock=_mutation_lock(Path(args.profiles)))
    except Exception as exc:
        print(json.dumps({"error": f"导入扩展失败：{exc}"}, ensure_ascii=False))
        return 1
    print(json.dumps(entry, ensure_ascii=False))
    return 0


def cmd_ext_remove(args):
    try:
        result = remove_extension(Path(args.profiles), args.slug)
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


# ------------------------------------------------------------------- main


def _edit_arguments(p):
    p.add_argument("--name", default=None)
    p.add_argument("--note", default=None)
    p.add_argument("--network", default=None, choices=["proxy", "direct"])
    p.add_argument("--proxy-server", default=None)
    p.add_argument("--proxy-source", default=None,
                   help="subscription file name; empty string clears it")
    p.add_argument("--proxy-node", default=None,
                   help="node name; empty string clears it")
    p.add_argument("--clear-proxy", action="store_true",
                   help="clear the stored proxy_server")
    p.add_argument("--ui-locale", default=None,
                   help="browser UI language, e.g. zh-CN / en-US; empty string = follow identity")
    p.add_argument("--memory-cache", dest="memory_cache", action="store_const",
                   const=True, default=None,
                   help="enable the browser memory cache")
    p.add_argument("--no-memory-cache", dest="memory_cache", action="store_const",
                   const=False, help="disable the browser memory cache")
    p.add_argument("--disabled-extensions", default=None,
                   help="comma-separated extension slugs this environment skips; "
                        "empty string enables every installed extension")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="core.cli")
    ap.add_argument("--profiles", default=str(DEFAULT_PROFILES_DIR))
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list")

    p = sub.add_parser("create")
    p.add_argument("name")
    p.add_argument("--os", default=None, choices=["windows", "macos", "linux"])
    p.add_argument("--country", default=None)
    p.add_argument("--network", default="direct", choices=["proxy", "direct"])
    p.add_argument("--proxy-server", default=None,
                   help="e.g. socks5://127.0.0.1:1080 (required for --network proxy)")
    p.add_argument("--proxy-source", default=None,
                   help="subscription file name under subscriptions/")
    p.add_argument("--proxy-node", default=None,
                   help="node name selected from that subscription")
    p.add_argument("--note", default="")
    p.add_argument("--max-draws", type=int, default=40)
    p.add_argument("--ui-locale", default="zh-CN",
                   help="browser UI language, e.g. zh-CN / en-US; empty string = follow identity")
    p.add_argument("--no-memory-cache", dest="memory_cache", action="store_false",
                   default=True,
                   help="keep the engine's disk-only cache (stock camoufox behaviour)")

    p = sub.add_parser("clone")
    p.add_argument("id")
    p.add_argument("name")

    p = sub.add_parser("export")
    p.add_argument("id")
    p.add_argument("archive")

    p = sub.add_parser("cookies")
    p.add_argument("id")
    p.add_argument("--output", required=True)

    p = sub.add_parser("import")
    p.add_argument("archive")
    p.add_argument("--token")
    p = sub.add_parser("preview-import")
    p.add_argument("archive")

    p = sub.add_parser("export-all")
    p.add_argument("--archive", required=True,
                   help="zip path; a bare file name is written to Downloads")
    p = sub.add_parser("preview-restore")
    p.add_argument("--archive", required=True)
    p = sub.add_parser("import-all")
    p.add_argument("--archive", required=True)
    p.add_argument("--token")

    edits = argparse.ArgumentParser(add_help=False)
    _edit_arguments(edits)
    p = sub.add_parser("rebuild", parents=[edits])
    p.add_argument("id")
    p.add_argument("--os", default=None, choices=["windows", "macos", "linux"])
    p.add_argument("--country", default=None)
    p.add_argument("--max-draws", type=int, default=80)

    p = sub.add_parser("delete")
    p.add_argument("id")
    p.add_argument("--purge-profile", action="store_true")

    sub.add_parser("recovery-list")
    p = sub.add_parser("recovery-restore")
    p.add_argument("kind", choices=["trash", "snapshot", "legacy"])
    p.add_argument("key")
    p.add_argument("--as-copy", action="store_true")
    p.add_argument("--archive")
    p = sub.add_parser("recovery-purge")
    p.add_argument("kind", choices=["trash", "snapshot"])
    p.add_argument("key")

    p = sub.add_parser("edit", parents=[edits])
    p.add_argument("id")

    p = sub.add_parser("reorder")
    p.add_argument("--ids", required=True,
                   help="comma-separated identity ids in display order")

    p = sub.add_parser("font-requirements")
    p.add_argument("id")

    p = sub.add_parser("launch")
    p.add_argument("id")
    p.add_argument("--no-wait", action="store_true",
                   help="return after helper initialization; browser continues starting")

    sub.add_parser("stop-all")
    p = sub.add_parser("stop")
    p.add_argument("id")
    sub.add_parser("hibernate-all")
    p = sub.add_parser("hibernate")
    p.add_argument("id")
    p = sub.add_parser("runtime-prefs")
    p.add_argument("--performance-mode", choices=["balanced", "low_memory", "performance"], default=None)
    sub.add_parser("_daemon")

    sub.add_parser("status")

    p = sub.add_parser("history")
    p.add_argument("--limit", type=int, default=100)

    p = sub.add_parser("proxy-sources")
    p = sub.add_parser("proxy-nodes")
    p.add_argument("--source", required=True)
    p = sub.add_parser("proxy-import")
    p.add_argument("--kind", required=True, choices=["file", "url", "text"])
    p.add_argument("--value", required=True)
    p.add_argument("--conflict", choices=["copy", "ask", "replace", "skip"], default="copy")
    p.add_argument("--expected", default="")
    p.add_argument("--name", default=None)
    p.add_argument("--label", default=None)
    p = sub.add_parser("proxy-rename")
    p.add_argument("--source", required=True)
    p.add_argument("--label", default="")
    p = sub.add_parser("proxy-delete")
    p.add_argument("--source", required=True)
    p = sub.add_parser("proxy-refresh")
    p.add_argument("--source", required=True)
    p = sub.add_parser("proxy-set-core")
    p.add_argument("--path", required=True)
    sub.add_parser("proxy-discover")

    p = sub.add_parser("ext-list")
    p = sub.add_parser("ext-search")
    p.add_argument("--query", required=True)
    p.add_argument("--limit", type=int, default=20)
    p = sub.add_parser("ext-install")
    p.add_argument("--slug", required=True)
    p = sub.add_parser("ext-import")
    p.add_argument("--path", required=True)
    p = sub.add_parser("ext-remove")
    p.add_argument("--slug", required=True)

    sub.add_parser("downloads-list")
    sub.add_parser("downloads-clear")

    p = sub.add_parser("cookies-import")
    p.add_argument("id")
    p.add_argument("--input", required=True)

    p = sub.add_parser("_run")
    p.add_argument("id")
    p.add_argument("--request-id", required=True)

    args = ap.parse_args(argv)
    args.profiles = str(Path(args.profiles).expanduser())
    if args.cmd not in {"preview-import", "preview-restore"}:
        migrate_legacy_profiles(Path(args.profiles))
    handlers = {
        "list": cmd_list, "create": cmd_create, "clone": cmd_clone, "export": cmd_export, "cookies": cmd_cookies, "cookies-import": cmd_cookies_import, "import": cmd_import, "rebuild": cmd_rebuild, "delete": cmd_delete,
        "preview-import": cmd_preview_import,
        "export-all": cmd_export_all, "import-all": cmd_import_all, "preview-restore": cmd_preview_restore,
        "recovery-list": cmd_recovery_list, "recovery-restore": cmd_recovery_restore,
        "recovery-purge": cmd_recovery_purge,
        "edit": cmd_edit, "launch": cmd_launch, "stop": cmd_stop, "stop-all": cmd_stop_all,
        "hibernate": cmd_hibernate, "hibernate-all": cmd_hibernate_all,
        "runtime-prefs": cmd_runtime_prefs, "_daemon": cmd_daemon,
        "font-requirements": cmd_font_requirements,
        "reorder": cmd_reorder,
        "status": cmd_status, "_run": cmd_run,
        "history": cmd_history,
        "downloads-list": cmd_downloads_list,
        "downloads-clear": cmd_downloads_clear,
        "proxy-sources": cmd_proxy_sources, "proxy-nodes": cmd_proxy_nodes,
        "proxy-import": cmd_proxy_import, "proxy-rename": cmd_proxy_rename,
        "proxy-delete": cmd_proxy_delete,
        "proxy-refresh": cmd_proxy_refresh,
        "proxy-set-core": cmd_proxy_set_core,
        "proxy-discover": cmd_proxy_discover,
        "ext-list": cmd_ext_list,
        "ext-search": cmd_ext_search,
        "ext-install": cmd_ext_install,
        "ext-import": cmd_ext_import,
        "ext-remove": cmd_ext_remove,
    }
    # Slow preparation runs outside the lock; those handlers acquire it only
    # when committing. Other mutations retain the full-command lock.
    mutating = {
        "delete", "edit", "reorder", "recovery-restore", "recovery-purge",
        "export", "export-all",
        "stop", "stop-all", "hibernate", "hibernate-all", "import", "import-all", "cookies-import",
        "proxy-rename", "proxy-delete", "proxy-set-core",
        "ext-remove",
    }
    try:
        if getattr(args, "id", None) is not None:
            recovery.check_id(args.id)
        if args.cmd in mutating:
            with _mutation_lock(Path(args.profiles)):
                return handlers[args.cmd](args)
        return handlers[args.cmd](args)
    except Exception as e:  # noqa: BLE001 -- CLI boundary
        return _fail(str(e) or type(e).__name__)


if __name__ == "__main__":
    sys.exit(main())
