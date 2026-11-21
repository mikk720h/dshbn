"""Running child processes so Ctrl+C / crashes never leave them behind."""

from __future__ import annotations

import os
import platform
import subprocess
import threading
from collections.abc import Callable, Iterator

from discrip.logsetup import log

IS_WINDOWS = platform.system() == "Windows"

_active: set[subprocess.Popen] = set()
_lock = threading.Lock()


class ProcessError(Exception):
    def __init__(self, cmd: list[str], returncode: int, tail: list[str]):
        self.cmd, self.returncode, self.tail = cmd, returncode, tail
        last = "\n    ".join(tail[-8:])
        super().__init__(f"{os.path.basename(cmd[0])} exited with code {returncode}" + (f":\n    {last}" if last else ""))


def child_flags() -> dict:
    """Windows: no console window per child (matters for the GUI/windowed build) and its own
    process group, so Ctrl+C reaches only us and we stop the child ourselves.
    Elsewhere: a new session, so a terminal Ctrl+C doesn't hit the child first."""
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def _popen(cmd: list[str], merge_stderr: bool) -> subprocess.Popen:
    log.debug("run: %s", subprocess.list2cmdline(cmd))
    kwargs = child_flags()
    p = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_stderr else subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        **kwargs,
    )
    with _lock:
        _active.add(p)
    return p


def _forget(p: subprocess.Popen) -> None:
    with _lock:
        _active.discard(p)


def _read_lines(stream, split_cr: bool) -> Iterator[str]:
    """Yield decoded lines; with split_cr, '\\r' also ends a line (HandBrake progress)."""
    buf = bytearray()
    while True:
        chunk = stream.read1(4096) if hasattr(stream, "read1") else stream.read(1)
        if not chunk:
            break
        for b in chunk:
            if b == 0x0A or (split_cr and b == 0x0D):
                if buf:
                    yield buf.decode("utf-8", errors="replace").rstrip("\r")
                buf.clear()
            else:
                buf.append(b)
    if buf:
        yield buf.decode("utf-8", errors="replace").rstrip("\r")


def stream(cmd: list[str], on_line: Callable[[str], None], *, split_cr: bool = False,
           merge_stderr: bool = True, check: bool = True, keep_tail: int = 40) -> int:
    """Run cmd, calling on_line for every output line. Kills the child if we're interrupted."""
    p = _popen(cmd, merge_stderr)
    tail: list[str] = []
    try:
        for line in _read_lines(p.stdout, split_cr):
            tail.append(line)
            if len(tail) > keep_tail:
                del tail[0]
            on_line(line)
        rc = p.wait()
    except BaseException:
        terminate(p)
        raise
    finally:
        if p.stdout:
            p.stdout.close()
        _forget(p)
    if check and rc != 0:
        raise ProcessError(cmd, rc, tail)
    return rc


def capture(cmd: list[str], timeout: float | None = None) -> subprocess.CompletedProcess:
    """Run to completion and capture output (used for short info/probe commands)."""
    log.debug("run: %s", subprocess.list2cmdline(cmd))
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, stdin=subprocess.DEVNULL, **child_flags())


def terminate(p: subprocess.Popen, grace: float = 5.0) -> None:
    if p.poll() is not None:
        return
    log.debug("stopping child process %s", p.pid)
    try:
        p.terminate()
        p.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        p.kill()
        try:
            p.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
    except OSError:
        pass


def terminate_matching(word: str) -> int:
    """Stop running children whose program name contains `word` (e.g. 'makemkvcon')."""
    with _lock:
        procs = [p for p in _active if word.lower() in " ".join(map(str, p.args)).lower()]
    for p in procs:
        terminate(p)
    return len(procs)


def kill_all() -> None:
    with _lock:
        procs = list(_active)
    for p in procs:
        terminate(p)
        _forget(p)
