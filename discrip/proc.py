"""Running child processes so Ctrl+C / crashes never leave them behind."""

from __future__ import annotations

import os
import platform
import queue
import subprocess
import threading
import time
from collections.abc import Callable, Iterator

from discrip.logsetup import log

IS_WINDOWS = platform.system() == "Windows"

_active: set[subprocess.Popen] = set()
_paused: dict[subprocess.Popen, set[str]] = {}     # frozen child -> who wants it frozen ("rip", "you")
_lock = threading.Lock()

USER = "you"                          # the Pause button
RIP, ENCODE = SIDES = ("ripping", "encoding")     # what Pause and Cancel can be about, one by one or both
ENCODE_THREADS = ("encoder", "encode-check", "danish-subtitles", "xxx-warning")   # their mkvmerge isn't the rip's
_user: dict[str, float] = {}          # the sides the Pause button holds, and since when
_for_rip = {"rips": 0}                # rips going on that the encoding waits for


class ProcessError(Exception):
    def __init__(self, cmd: list[str], returncode: int, tail: list[str]):
        self.cmd, self.returncode, self.tail = cmd, returncode, tail
        last = "\n    ".join(tail[-8:])
        super().__init__(f"{os.path.basename(cmd[0])} exited with code {returncode}" + (f":\n    {last}" if last else ""))


class Blocked(OSError):
    """Windows (Smart App Control, or a rule on the PC) wouldn't let the program start."""

    def __init__(self, program: str):
        self.program = program
        super().__init__(f"Windows blocked {program}, so it couldn't start. Windows checks programs it doesn't know "
                         "online, and often lets them through a little later: try again in a minute")


_BLOCKED = (4551, 1260)       # Windows' own numbers: blocked by an application control policy / by a rule


def _why(exc: OSError, cmd: list[str]) -> OSError:
    if getattr(exc, "winerror", None) not in _BLOCKED:
        return exc
    log.warning("Windows blocked %s (error %s)", cmd[0], exc.winerror)
    return Blocked(os.path.basename(cmd[0]))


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
    try:
        p = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merge_stderr else subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            **kwargs,
        )
    except OSError as exc:
        raise _why(exc, cmd) from exc
    p.started_by = threading.current_thread().name
    with _lock:
        _active.add(p)
    return p


def background(cmd: list[str], env: dict | None = None) -> subprocess.Popen:
    """A program that runs beside DiscRip until end_background(), or until DiscRip closes. What it writes is dropped."""
    log.debug("run: %s", subprocess.list2cmdline(cmd))
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                             **child_flags())
    except OSError as exc:
        raise _why(exc, cmd) from exc
    with _lock:
        _active.add(p)
    return p


def end_background(p: subprocess.Popen) -> None:
    terminate(p)
    _forget(p)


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


AFTER_EXIT_GRACE = 3.0        # seconds to wait for the last output once the program itself has ended


def _reader(stream, split_cr: bool, out: queue.Queue) -> None:
    try:
        for line in _read_lines(stream, split_cr):
            out.put(line)
    except (OSError, ValueError):
        pass
    out.put(None)                                     # end of output


def stream(cmd: list[str], on_line: Callable[[str], None], *, split_cr: bool = False,
           merge_stderr: bool = True, check: bool = True, keep_tail: int = 40,
           on_start: Callable[[subprocess.Popen], None] | None = None,
           on_tick: Callable[[subprocess.Popen], None] | None = None) -> int:
    """Run cmd, calling on_line for every output line. Kills the child if we're interrupted.

    Ends when the program ends, even when a helper it started keeps running and holds the output
    open (MakeMKV's Java helper for BD+ / BD-J discs does): that helper is then stopped.
    `on_tick(process)` comes about twice a second, output or not; what it raises stops the program."""
    p = _popen(cmd, merge_stderr)
    if _user and _side(p) in _user:
        _hold(p, USER)                # started while you have paused: it waits too
    if on_start:
        on_start(p)
    tail: list[str] = []
    lines: queue.Queue = queue.Queue()
    threading.Thread(target=_reader, args=(p.stdout, split_cr, lines), name="child-output", daemon=True).start()
    ended_at = None
    try:
        while True:
            try:
                line = lines.get(timeout=0.5)
            except queue.Empty:
                if p.poll() is None:
                    if on_tick:
                        on_tick(p)
                    continue
                ended_at = ended_at or time.monotonic()
                if time.monotonic() - ended_at < AFTER_EXIT_GRACE:
                    continue
                left = kill_leftovers(p.pid)
                log.debug("%s ended but its output stayed open%s", os.path.basename(cmd[0]),
                          f"; stopped what it left running: {', '.join(left)}" if left else "")
                break
            if line is None:
                break
            tail.append(line)
            if len(tail) > keep_tail:
                del tail[0]
            on_line(line)
            if on_tick:
                on_tick(p)
        rc = p.wait()
    except BaseException:
        terminate(p)
        raise
    finally:
        if p.stdout:
            try:
                p.stdout.close()
            except OSError:
                pass
        _forget(p)
    if check and rc != 0:
        raise ProcessError(cmd, rc, tail)
    return rc


def capture(cmd: list[str], timeout: float | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    """Run to completion and capture output (used for short info/probe commands)."""
    log.debug("run: %s", subprocess.list2cmdline(cmd))
    try:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, stdin=subprocess.DEVNULL, env=env, **child_flags())
    except OSError as exc:
        raise _why(exc, cmd) from exc


def _descendants(pid: int) -> list[tuple[int, str]]:
    """(pid, program) of every process started by `pid`, and by those (Windows; else [])."""
    if not IS_WINDOWS:
        return []
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260)]

    k32 = ctypes.windll.kernel32                                    # type: ignore[attr-defined]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)                    # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    procs = []
    try:
        e = Entry()
        e.dwSize = ctypes.sizeof(Entry)
        ok = k32.Process32First(snap, ctypes.byref(e))
        while ok:
            procs.append((e.th32ProcessID, e.th32ParentProcessID, e.szExeFile.decode(errors="replace")))
            ok = k32.Process32Next(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    out, parents = [], {pid}
    while True:
        found = [(c, name) for c, par, name in procs if par in parents and c not in parents and c != par]
        if not found:
            return out
        out += found
        parents |= {c for c, _ in found}


def _io_operations(pid: int) -> int | None:
    """Read + other (device command) operations a process has done so far; None if unknown."""
    if IS_WINDOWS:
        import ctypes
        from ctypes import wintypes

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.GetProcessIoCounters.argtypes = (wintypes.HANDLE, ctypes.POINTER(IoCounters))
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            io = IoCounters()
            if not k32.GetProcessIoCounters(handle, ctypes.byref(io)):
                return None
            return int(io.ReadOperationCount + io.OtherOperationCount)
        finally:
            k32.CloseHandle(handle)
    try:
        with open(f"/proc/{pid}/io", encoding="ascii") as fh:
            fields = dict(line.split(":", 1) for line in fh if ":" in line)
        return int(fields["syscr"])
    except (OSError, KeyError, ValueError):
        return None


def read_count(pid: int) -> int | None:
    """How many reads a program and the helpers it started have made so far (Windows: also
    device commands, which is how a disc drive is asked for data). Rising while a rip shows no
    progress = the drive is still being asked, i.e. re-reading a hard spot, not hung. None when
    the system won't tell."""
    first = _io_operations(pid)
    if first is None:
        return None
    return first + sum(n for child, _ in _descendants(pid) if (n := _io_operations(child)) is not None)


def _kill_pid(pid: int) -> None:
    if IS_WINDOWS:
        import ctypes
        k32 = ctypes.windll.kernel32                                # type: ignore[attr-defined]
        h = k32.OpenProcess(0x0001, False, pid)                     # PROCESS_TERMINATE
        if h:
            try:
                k32.TerminateProcess(h, 1)
            finally:
                k32.CloseHandle(h)
    else:
        import signal
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def kill_leftovers(pid: int) -> list[str]:
    """Stop what a (finished or stopping) child left running; returns their program names."""
    left = _descendants(pid)
    for child, _ in left:
        _kill_pid(child)
    return [name for _, name in left]


def terminate(p: subprocess.Popen, grace: float = 5.0) -> None:
    if p.poll() is not None:
        kill_leftovers(p.pid)
        return
    kill_leftovers(p.pid)              # e.g. MakeMKV's Java helper: it holds the output open
    if p in _paused:                     # a frozen process can't act on a stop request
        with _lock:
            _paused.pop(p, None)
        _set_frozen(p, False)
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


# --------------------------------------------------------------------------- pause / resume

def _set_frozen(p: subprocess.Popen, frozen: bool) -> bool:
    """Freeze or unfreeze a running child in place (it carries on where it was)."""
    try:
        if IS_WINDOWS:
            import ctypes
            k32, nt = ctypes.windll.kernel32, ctypes.windll.ntdll   # type: ignore[attr-defined]
            handle = k32.OpenProcess(0x0800, False, p.pid)            # PROCESS_SUSPEND_RESUME
            if not handle:
                return False
            try:
                return (nt.NtSuspendProcess if frozen else nt.NtResumeProcess)(handle) == 0
            finally:
                k32.CloseHandle(handle)
        import signal
        # the child leads its own process group (start_new_session): this also reaches the real
        # HandBrakeCLI inside a Flatpak wrapper
        os.killpg(p.pid, signal.SIGSTOP if frozen else signal.SIGCONT)
        return True
    except (OSError, AttributeError) as exc:
        log.debug("couldn't %s process %s: %s", "pause" if frozen else "resume", p.pid, exc)
        return False


def _matches(p: subprocess.Popen, words) -> bool:
    cmd = " ".join(map(str, p.args)).lower()
    return any(w.lower() in cmd for w in words)


def _hold(p: subprocess.Popen, reason: str) -> bool:
    """`reason` wants p frozen. True when this is new for that reason (and p is frozen now)."""
    with _lock:
        reasons = _paused.get(p)
        if reasons is not None:
            if reason in reasons:
                return False
            reasons.add(reason)               # already frozen for someone else: nothing to do
            return True
    if p.poll() is not None or not _set_frozen(p, True):
        return False
    with _lock:
        _paused.setdefault(p, set()).add(reason)
    return True


def _release(p: subprocess.Popen, reason: str) -> None:
    """`reason` no longer wants p frozen: it carries on once nobody does."""
    with _lock:
        reasons = _paused.get(p)
        if reasons is None or reason not in reasons:
            return
        reasons.discard(reason)
        if reasons:
            return                            # e.g. you paused it while a rip had it frozen
        del _paused[p]
    if p.poll() is None:
        _set_frozen(p, False)


def pause_matching(word: str, reason: str = "rip") -> list[subprocess.Popen]:
    """Freeze running children whose command contains `word`; returns them for resume()."""
    with _lock:
        procs = [p for p in _active if p.poll() is None and _matches(p, (word,))]
    return [p for p in procs if _hold(p, reason)]


def resume(procs: list[subprocess.Popen], reason: str = "rip") -> None:
    for p in procs:
        _release(p, reason)


def is_paused(p: subprocess.Popen) -> bool:
    return p in _paused


def _side(p: subprocess.Popen) -> str | None:
    """RIP or ENCODE: what a running program works for. mkvmerge does both (cutting a rip into episodes, and
    joining or adding subtitles to an encoded file), so there it counts who started it."""
    for text in (_name(p).lower(), " ".join(map(str, p.args)).lower()):
        if "handbrake" in text:
            return ENCODE
        if "makemkvcon" in text:
            return RIP
        if "mkvmerge" in text:
            return ENCODE if getattr(p, "started_by", "") in ENCODE_THREADS else RIP
    return None


def _running(side: str) -> list[subprocess.Popen]:
    with _lock:
        active = list(_active)
    return [p for p in active if p.poll() is None and _side(p) == side]


def pause_by_user(*sides: str) -> int:
    """The Pause button: freeze ripping, encoding or (neither named) both where they are, and whatever of those
    starts while paused. Returns how many programs were running."""
    sides = sides or SIDES
    for side in sides:
        _user.setdefault(side, time.monotonic())
    procs = [p for side in sides for p in _running(side)]
    for p in procs:
        _hold(p, USER)
    if RIP in sides:                          # the disc stands still: an encode that waited for it may go on
        _release_all("rip")
    log.info("Paused %s%s", " and ".join(sides),
             f": {', '.join(sorted({_name(p) for p in procs}))}" if procs else " (nothing running yet)")
    return len(procs)


def resume_by_user(*sides: str) -> float:
    """Resume ripping, encoding or both: it carries on where it was. Returns how long it was paused."""
    now = time.monotonic()
    since = {side: _user.pop(side) for side in (sides or SIDES) if side in _user}
    if RIP in since:
        _hold_for_rip()
    with _lock:
        procs = [p for p, why in _paused.items() if USER in why]
    for p in procs:
        if _side(p) not in _user:
            _release(p, USER)
    paused = now - min(since.values()) if since else 0.0
    if since:
        log.info("Carrying on with %s after a pause of %d s", " and ".join(since), paused)
    return paused


def user_paused(side: str | None = None) -> bool:
    """Did you pause this side (RIP or ENCODE)? Without one: is anything paused?"""
    return side in _user if side else bool(_user)


def _release_all(reason: str) -> None:
    with _lock:
        procs = [p for p, why in _paused.items() if reason in why]
    for p in procs:
        _release(p, reason)


def _hold_for_rip() -> int:
    if not _for_rip["rips"] or user_paused(RIP):
        return 0
    return sum(_hold(p, "rip") for p in _running(ENCODE))


def rip_begins() -> int:
    """A disc rips and encoding waits for it: freeze the running encode. Pausing the rip lets it go on until the
    rip carries on. Returns how many were frozen."""
    _for_rip["rips"] += 1
    return _hold_for_rip()


def rip_ends() -> None:
    _for_rip["rips"] = max(0, _for_rip["rips"] - 1)
    if not _for_rip["rips"]:
        _release_all("rip")


def _name(p: subprocess.Popen) -> str:
    return os.path.basename(str(p.args[0] if isinstance(p.args, (list, tuple)) else p.args)).split(".")[0]


def terminate_matching(word: str) -> int:
    """Stop running children whose program name contains `word` (e.g. 'makemkvcon')."""
    with _lock:
        procs = [p for p in _active if word.lower() in " ".join(map(str, p.args)).lower()]
    for p in procs:
        terminate(p)
    return len(procs)


def terminate_side(side: str) -> int:
    """Cancel: stop what is ripping (or cutting a rip into episodes), or HandBrake. Returns how many were running."""
    procs = [p for p in _running(side) if side == RIP or _matches(p, ("handbrake",))]
    for p in procs:
        terminate(p)
    return len(procs)


def kill_all() -> None:
    with _lock:
        procs = list(_active)
    for p in procs:
        p.closed_with_discrip = True                 # what waits for it can tell this from a program that failed
        terminate(p)
        _forget(p)
