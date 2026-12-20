"""Local process observation and ownership checks for managed windows."""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import subprocess
from typing import Dict, List, Optional, Set


def _process_snapshot() -> Optional[Set[int]]:
    """All live PIDs in ONE Toolhelp snapshot (or tasklist fallback off-Windows)."""
    if os.name == "nt":
        children = _process_children(include_all=True)
        return children if isinstance(children, set) else None
    try:
        out = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=10,
            encoding="utf-8", errors="replace",
        )
    except Exception:
        return None
    if out.returncode != 0:
        return None
    pids: Set[int] = set()
    for line in out.stdout.splitlines():
        row = next(csv.reader([line]), [])
        if len(row) >= 2 and row[1].strip().isdigit():
            pids.add(int(row[1]))
    return pids or None


def _process_start_time(pid: int) -> Optional[int]:
    """Creation timestamp of a live process (Windows), or None if unknown.

    Used to distinguish "our helper is still running" from "the OS reused that
    PID for an unrelated process", which a bare pid check cannot do.
    """
    if os.name != "nt" or pid <= 0:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class FileTime(ctypes.Structure):
            _fields_ = [
                ("dwLowDateTime", wintypes.DWORD),
                ("dwHighDateTime", wintypes.DWORD),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(FileTime)] * 4
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            created = FileTime()
            exited = FileTime()
            kernel = FileTime()
            user = FileTime()
            ok = kernel32.GetProcessTimes(
                handle, ctypes.byref(created), ctypes.byref(exited),
                ctypes.byref(kernel), ctypes.byref(user),
            )
            if not ok:
                return None
            return (created.dwHighDateTime << 32) | created.dwLowDateTime
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


def _pid_alive(pid: int, snapshot: Optional[Set[int]] = None) -> Optional[bool]:
    """None means the operating system could not confirm the process state."""
    if pid <= 0:
        return None
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return None
        return True
    # A list snapshot may predate a just-published launch. Never remove a
    # marker on a negative snapshot without checking again.
    if snapshot is not None and pid in snapshot:
        return True
    live = _process_snapshot()
    return None if live is None else pid in live


def profile_busy(directory: Path) -> bool:
    """Account for an open browser whose helper record was lost.

    A leftover parent.lock file alone is normal. Windows denies write access
    to the live profile lock. Never create or remove it while probing.
    """
    if os.name != "nt":
        return False
    try:
        with (directory / "profile" / "parent.lock").open("r+b"):
            return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def read_marker(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if (isinstance(data, dict) and type(data.get("pid")) is int
                and data["pid"] > 0 and data.get("status") in ("starting", "running")
                and ("created" not in data or type(data["created"]) is int)):
            return data
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        pass
    return {"status": "unknown"}


def same_instance(left: Optional[dict], right: Optional[dict]) -> bool:
    if not left or not right or not left.get("pid"):
        return False
    return all(left.get(k) == right.get(k) for k in ("pid", "created", "request_id"))


def _process_children(*, include_all: bool = False):
    """Parent -> children map from one Toolhelp snapshot (no child processes)."""
    children: Dict[int, List[int]] = {}
    all_pids: Set[int] = set()
    if os.name != "nt":
        return all_pids if include_all else children
    try:
        import ctypes
        from ctypes import wintypes

        class ProcessEntry32(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_char * 260),
            ]

        TH32CS_SNAPPROCESS = 0x00000002
        invalid = ctypes.c_void_p(-1).value
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.Process32First.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(ProcessEntry32)]
        kernel32.Process32Next.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(ProcessEntry32)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snapshot or snapshot == invalid:
            return None if include_all else children
        entry = ProcessEntry32()
        entry.dwSize = ctypes.sizeof(ProcessEntry32)
        try:
            ok = kernel32.Process32First(snapshot, ctypes.byref(entry))
            while ok:
                child_pid = int(entry.th32ProcessID)
                all_pids.add(child_pid)
                children.setdefault(
                    int(entry.th32ParentProcessID), []
                ).append(child_pid)
                ok = kernel32.Process32Next(snapshot, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snapshot)
    except Exception:
        return None if include_all else {}
    return (all_pids or None) if include_all else children


def _kill_tree(pid: int, exclude: Optional[Set[int]] = None) -> bool:
    """Kill this process and its descendants, sparing `exclude`.

    A plain `taskkill /T` is wrong now: the subscription proxy core is started
    by whichever helper needed it first, so it sits in that helper's tree while
    serving every identity. Killing the tree blindly would drop the proxy for
    all other running environments.
    """
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 15)
            return True
        except OSError:
            return False
    skip = {int(value) for value in (exclude or set()) if int(value) > 0}
    children = _process_children()
    if not children:
        # A tree-wide termination could also stop a shared service.
        if skip:
            return False
        args = ["taskkill", "/F", "/T", "/PID", str(pid)]
        try:
            return subprocess.run(
                args, capture_output=True, text=True, timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW,
            ).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    targets: List[int] = []
    queue = [pid]
    visited = set()
    while queue:
        current = queue.pop()
        if current in skip or current in visited:
            continue
        visited.add(current)
        targets.append(current)
        queue.extend(children.get(current, []))
    if not targets:
        return False
    args = ["taskkill", "/F"]
    for target in targets:
        args.extend(["/PID", str(target)])
    try:
        return subprocess.run(
            args, capture_output=True, text=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
