"""Scanning a disc and deciding what to rip (shared by the CLI and the GUI)."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from discrip import discid, makemkv
from discrip.config import Config
from discrip.logsetup import log
from discrip.progress import fmt_duration
from discrip.robot import DiscInfo, Drive, parse_info
from discrip.thediscdb import DbDisc, TheDiscDB
from discrip.titlepick import AskFn, KnownDiscs, Pick, TitlePickError, pick_titles
from discrip.tools import Tool


@dataclass
class DiscScan:
    source: str
    info: DiscInfo
    drive: Drive | None = None
    mount: Path | None = None
    content_hash: str | None = None
    kind: str | None = None          # bluray | dvd
    db: DbDisc | None = None
    notes: list[str] = field(default_factory=list)
    stats: dict = field(default_factory=dict)   # read_errors while ripping
    lost: list[int] = field(default_factory=list)   # lengths of titles the scan lost to read errors
    meta_title: str | None = None    # the title a Blu-ray gives itself (BDMV/META), see discid.meta_title

    @property
    def disc_label(self) -> str:
        """The label burnt on the disc, as it is ('DISC1', 'HIMYM_S1_D1')."""
        return self.info.label or (self.drive.disc_name if self.drive else "")

    @property
    def label(self) -> str:
        """The name to search for: the disc's label, unless it says nothing ('DISC1', 'BD_ROM'); then the
        title the Blu-ray gives itself, from its own files or as MakeMKV read it."""
        label = self.disc_label
        if not discid.is_generic_label(label):
            return label
        if self.meta_title:
            return self.meta_title
        name = (self.info.name or "").strip()
        if name and not discid.is_generic_label(name):
            return name
        return label


def resolve_drive(tool: Tool, source: str) -> Drive | None:
    m = re.fullmatch(r"disc:(\d+)", source)
    if not m:
        return None
    for d in makemkv.list_drives(tool):
        if d.index == int(m.group(1)):
            return d
    return None


def drive_from_info(info: DiscInfo, source: str) -> Drive | None:
    """The drive `disc:N` from the DRV lines a disc scan prints anyway."""
    m = re.fullmatch(r"disc:(\d+)", source)
    if not m:
        return None
    return next((d for d in info.drives if d.index == int(m.group(1)) and d.present), None)


def disc_root(source: str, drive: Drive | None) -> Path | None:
    """The folder holding BDMV / VIDEO_TS for the ContentHash, if we can find it."""
    if source.startswith("file:"):
        return Path(source[5:])
    if source.startswith("dev:"):
        return discid.find_mount_point(source[4:], drive.disc_name if drive else "")
    if drive:
        return discid.find_mount_point(drive.device, drive.disc_name)
    return None


def kind_from_info(info: DiscInfo) -> str | None:
    """'dvd' | 'bluray' | None from MakeMKV's disc type (CINFO 1: "DVD disc", "Blu-ray disc")."""
    text = str(info.attrs.get(1, "")).lower()
    if "dvd" in text:
        return "dvd"
    if "blu-ray" in text or "bluray" in text or "bd" in text.split():
        return "bluray"
    return None


def thediscdb_client(cfg: Config) -> TheDiscDB:
    return TheDiscDB(cfg.cache_dir / "thediscdb", cfg.thediscdb.api_key, cfg.thediscdb.api_key_header)


def first_episode_from_db(cfg: Config, sc: "DiscScan", db_client: TheDiscDB | None = None) -> int | None:
    """Where this disc's episodes start, counted from the release's earlier discs on TheDiscDB
    (disc 2 after a 7-episode disc 1 -> 8). None when TheDiscDB can't tell."""
    if not sc.db or not cfg.thediscdb.enabled or sc.db.media_type.lower() != "series":
        return None
    before = (db_client or thediscdb_client(cfg)).episodes_before(sc.db)
    if before is None:
        return None
    log.info("TheDiscDB: %s is disc %d of %s; its episodes start at %d", sc.label, sc.db.disc_index,
             sc.db.release or sc.db.media_title, before + 1)
    return before + 1


SIZE_TOLERANCE = 0.02


def _audio_languages(info: DiscInfo) -> set[str]:
    return {s.lang for t in info.titles for s in t.streams if s.type == "audio" and s.lang}


def size_differences(sc: "DiscScan") -> list[str]:
    """Titles whose size on this disc differs from TheDiscDB's (another release, or a disc that
    reads badly). Logged as warnings; returned as notes."""
    from discrip.titlepick import match_db_titles
    out = []
    for tid, dt in match_db_titles(sc.info, sc.db).items():
        t = sc.info.title(tid)
        if dt.size and t.size_bytes and abs(t.size_bytes - dt.size) > SIZE_TOLERANCE * dt.size:
            note = (f"{t.source_file}: {t.size_bytes / 1e9:.1f} GB on this disc, {dt.size / 1e9:.1f} GB on TheDiscDB "
                    f"(another release, or the disc reads badly)")
            log.warning("Size differs from TheDiscDB: %s", note)
            out.append(note)
    return out


LOADING_WAIT, SETTLE_WAIT = 60.0, 12.0     # seconds: for a disc that is loading, and for a tray just closed
LOADING_EVERY = 2.0


def wait_for_disc(tool: Tool, source: str, drive: Drive | None, on_progress=None) -> Drive | None:
    """The drive as it is once its disc is ready: a disc that has just gone in is waited for (the drive
    says it is loading, or, for a few seconds after the tray closed, that it is empty). An open tray, or a
    drive that stays empty, comes back as it is."""
    from discrip.robot import DRIVE_EMPTY_CLOSED, DRIVE_LOADING
    began, loading = time.monotonic(), False
    while drive is not None and drive.state in (DRIVE_LOADING, DRIVE_EMPTY_CLOSED):
        loading = loading or drive.state == DRIVE_LOADING
        if time.monotonic() - began >= (LOADING_WAIT if loading else SETTLE_WAIT):
            break
        if on_progress:
            on_progress(0.0, "Waiting for the disc to load")
        time.sleep(LOADING_EVERY)
        drive = resolve_drive(tool, source)
    return drive


def scan(cfg: Config, tool: Tool, source: str, extra: list[str], db_client: TheDiscDB | None = None,
         on_progress=None) -> DiscScan:
    """makemkvcon info (min length 0, so title ids match the rip) + ContentHash + TheDiscDB."""
    reused = _reuse_scan(cfg, source, extra)
    if reused is not None:
        info, mount, content_hash, kind = reused
        if on_progress:
            on_progress(1.0, "Scanned before: its scan is reused")
    else:
        log.info("Scanning %s ...", source)
        try:
            info = makemkv.disc_info(tool, source, 0, extra, on_progress)
        except makemkv.MakeMKVError as exc:
            from discrip import odddisc
            drive = resolve_drive(tool, source)      # only now: a separate drive listing costs a MakeMKV start
            ready = wait_for_disc(tool, source, drive, on_progress) if drive is not None and not drive.has_disc \
                else drive
            if ready is not drive and ready is not None and ready.has_disc:
                log.info("The disc is loaded now: scanning it")
                return scan(cfg, tool, source, extra, db_client, on_progress)
            drive = ready
            if drive is not None and not drive.has_disc:
                raise makemkv.MakeMKVError(odddisc.no_disc(drive.drive_name or source)) from None
            what = odddisc.explain(drive) if isinstance(exc, makemkv.NoTitlesError) else ""
            if what:
                log.info("MakeMKV said: %s", exc)
                raise makemkv.MakeMKVError(what) from None
            raise
    # the scan lists the drives too (DRV lines), so no separate `info disc:9999` run is needed
    drive = drive_from_info(info, source)
    if drive is None and source.startswith("disc:"):
        drive = resolve_drive(tool, source)
    sc = DiscScan(source, info, drive)
    log.info("Disc '%s': %d titles (%s)", sc.label, len(info.titles), info.attrs.get(1, "disc"))
    sc.lost = makemkv.lost_titles(info) if reused is None else []
    if sc.lost:
        log.warning("The drive couldn't read part of '%s' while it was scanned: MakeMKV found %d more title(s) "
                    "it then couldn't hand over (%s). Clean the disc and scan it again.", sc.label, len(sc.lost),
                    ", ".join(fmt_duration(d) for d in sc.lost))

    if reused is not None:
        sc.mount, sc.content_hash, sc.kind = mount, content_hash, kind
    else:
        sc.mount = disc_root(source, drive)
        if sc.mount and sc.mount.is_dir():
            sc.content_hash, sc.kind = discid.hash_mounted_disc(sc.mount)
        if not sc.lost:                          # a scan the drive broke off isn't kept: the next one reads again
            _keep_scan(cfg, source, extra, sc)
    if not sc.kind:
        sc.kind = kind_from_info(info)
    if sc.kind != "dvd":
        sc.meta_title = discid.meta_title(sc.mount)
    if sc.label != sc.disc_label:
        log.info("The disc's label '%s' says nothing, so the title the Blu-ray gives itself is used: '%s'",
                 sc.disc_label, sc.label)
    if sc.kind == "dvd" and sc.mount:
        from discrip import dvdifo
        dvdifo.mark_cut_short(info, sc.mount)       # an episode MakeMKV reads only the start of
    if sc.content_hash:
        log.info("ContentHash %s (%s, %s)", sc.content_hash, sc.kind, sc.mount)
    else:
        sc.notes.append("disc not mounted: no ContentHash, TheDiscDB skipped")
        log.info("Disc isn't mounted (or has no BDMV/VIDEO_TS): skipping TheDiscDB")

    if sc.content_hash and cfg.thediscdb.enabled:
        client = db_client or thediscdb_client(cfg)
        sc.db = client.lookup(sc.content_hash, sc.label, _audio_languages(sc.info))
        if sc.db:
            log.info("TheDiscDB: %s (%s), %s — %s [%s]", sc.db.media_title, sc.db.year, sc.db.release,
                     sc.db.disc_name, sc.db.source)
            sc.notes += size_differences(sc)
        else:
            save_contribution_log(cfg, sc)
    return sc


# A disc's scan is kept by its ContentHash: put the same disc in again (after Cancel, Skip for now, a
# disc that went back in to rip what is missing) and MakeMKV's scan, minutes for some DVDs, is skipped.
# The disc's ContentHash comes from its files on the drive (a second), read before the scan from where
# that drive's disc was last time. MakeMKV still reads the disc as usual when it rips.
SCAN_KEEP_DAYS = 60


def _scans_dir(cfg: Config) -> Path:
    return Path(cfg.cache_dir) / "scans"


def _scan_key(cfg: Config, extra: list[str]) -> str:
    """The scan depends on the track rule MakeMKV was given: a scan with another rule is not reused."""
    import hashlib
    try:
        rule = makemkv.selection_rule(cfg)
    except Exception:  # noqa: BLE001 - only part of the key
        rule = ""
    return hashlib.sha1(f"{rule}|{' '.join(extra or [])}".encode("utf-8")).hexdigest()[:10]


def _scan_file(cfg: Config, content_hash: str, extra: list[str]) -> Path:
    return _scans_dir(cfg) / f"{content_hash}-{_scan_key(cfg, extra)}.txt"


def _mounts(cfg: Config) -> dict:
    import json
    try:
        data = json.loads((_scans_dir(cfg) / "mounts.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _reuse_scan(cfg: Config, source: str, extra: list[str]):
    """(info, mount, content_hash, kind) from this disc's earlier scan, or None (scan it)."""
    import time
    if not source.startswith("disc:"):
        return None
    where = _mounts(cfg).get(source)
    mount = Path(where) if where else None
    try:
        if mount is None or not mount.is_dir():
            return None
        content_hash, kind = discid.hash_mounted_disc(mount)
    except OSError:
        return None
    if not content_hash:
        return None
    path = _scan_file(cfg, content_hash, extra)
    try:
        if time.time() - path.stat().st_mtime > SCAN_KEEP_DAYS * 86400:
            return None
        info = parse_info(path.read_text(encoding="utf-8").splitlines())
    except (OSError, ValueError):
        return None
    if not info.titles:
        return None
    log.info("Disc %s was scanned before (ContentHash %s): its scan is used again, so MakeMKV's scan is "
             "skipped", info.label or source, content_hash)
    return info, mount, content_hash, kind


def _keep_scan(cfg: Config, source: str, extra: list[str], sc: DiscScan) -> None:
    import json
    if not sc.content_hash or not sc.info.titles or not sc.mount:
        return
    try:
        folder = _scans_dir(cfg)
        folder.mkdir(parents=True, exist_ok=True)
        _scan_file(cfg, sc.content_hash, extra).write_text("\n".join(sc.info.raw_lines) + "\n", encoding="utf-8")
        mounts = _mounts(cfg)
        mounts[source] = str(sc.mount)
        (folder / "mounts.json").write_text(json.dumps(mounts), encoding="utf-8")
    except OSError as exc:
        log.debug("could not keep the disc's scan: %s", exc)


def forget_scan(cfg: Config, content_hash: str) -> bool:
    """Forget this disc: its kept scan goes too, so MakeMKV scans it afresh."""
    gone = False
    for p in _scans_dir(cfg).glob(f"{content_hash}-*.txt"):
        p.unlink(missing_ok=True)
        gone = True
    return gone


def save_contribution_log(cfg: Config, sc: DiscScan) -> Path | None:
    """Keep the `makemkvcon -r --minlength=0 info` log TheDiscDB uses for new discs. Never uploaded."""
    if not sc.content_hash:
        return None
    path = cfg.state_dir / "logs" / "makemkv" / f"{sc.content_hash}.txt"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [_mask_drive(line) for line in sc.info.raw_lines]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as exc:
        log.debug("could not save MakeMKV log: %s", exc)
        return None
    log.info("This disc isn't in TheDiscDB yet. Its MakeMKV log is saved at %s — you can submit it at "
             "https://thediscdb.com/help/contributing if you like (nothing is uploaded automatically).", path)
    return path


def _mask_drive(line: str) -> str:
    """DRV lines carry drive model/serial and device path; TheDiscDB's own logs mask them as ***."""
    m = re.match(r'^DRV:(\d+),(\d+),(\d+),(\d+),', line)
    if m and m.group(2) != "256":
        return f'DRV:{m.group(1)},{m.group(2)},{m.group(3)},{m.group(4)},"***","***","***"'
    return line


def choose(cfg: Config, sc: DiscScan, *, override: list[int] | None = None, ask: AskFn | None = None) -> Pick:
    known = KnownDiscs(cfg.state_dir / "known_discs.json")
    mode = "longest" if cfg.makemkv.title_mode == "auto" else cfg.makemkv.title_mode

    def pick(min_length: int) -> Pick:
        return pick_titles(sc.info, langs=cfg.languages, min_length=min_length, mode=mode,
                           content_hash=sc.content_hash, db=sc.db, known=known, override=override,
                           preferred_cut=cfg.thediscdb.preferred_cut, ask=ask)
    try:
        return pick(cfg.makemkv.min_length_seconds)
    except TitlePickError:
        shorter = short_feature(cfg, sc)
        if override or shorter is None:
            raise
        return pick(shorter)


SHORT_FEATURE_MIN = 10 * 60


def short_feature(cfg: Config, sc: DiscScan) -> int | None:
    """No title is film-length: a disc whose own film is short (Batman: Death in the Family, 31 min).
    When TMDB (or IMDb) knows the disc's name as a film as long as its longest title, that title
    counts as the film: returns the minimum length to use instead. None otherwise."""
    from discrip import lookup
    from discrip.naming import clean_label
    longest = max((t.duration for t in sc.info.titles), default=0)
    if longest < SHORT_FEATURE_MIN:
        return None
    name = sc.db.media_title if sc.db and sc.db.media_title else clean_label(sc.label)
    found = lookup.find_movie(cfg, name, longest)
    if not found or not found.minutes or abs(found.minutes * 60 - longest) > max(180, 0.1 * longest):
        return None
    log.info("No title on '%s' is film-length, but %s (%s) is a %d-minute film: title of %d min is the film",
             sc.label, found.name, found.year or "year unknown", found.minutes, longest // 60)
    return int(longest * 0.97)
