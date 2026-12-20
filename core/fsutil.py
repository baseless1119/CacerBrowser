"""Small filesystem helpers shared by the CLI, identity and proxy modules."""

from __future__ import annotations

import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def file_lock(path: Path, timeout: float = 60):
    """A process-scoped lock on a stable sibling, independent of atomic replacements."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                import errno
                if os.name == "nt":
                    # msvcrt.locking raises EACCES / EDEADLK on contention; fail fast on others.
                    contention = exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or getattr(exc, "winerror", None) in (32, 33)
                else:
                    contention = exc.errno in (errno.EACCES, errno.EAGAIN)
                if not contention:
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError("另一个操作正在进行，请稍后重试") from exc
                time.sleep(0.04)
        # Closing the handle releases the lock even if the operation raises.
        yield


def write_text_atomic(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Write a file in one atomic replace.

    The GUI runs commands in parallel with its polling loop, so a plain
    write_text can be observed half-written (`list` would then fail to parse
    the identity). A sibling temp file plus os.replace avoids that window.
    """
    write_bytes_atomic(path, text.encode(encoding))


def write_bytes_atomic(path: Path, data: bytes) -> None:
    """Preserve the exact bytes when rolling back a multi-file change."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
