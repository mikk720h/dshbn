#!/usr/bin/env python3
"""Fake makemkvcon for tests: prints robot-mode output and 'rips' small fake MKV files.

It applies the selection rule like MakeMKV does (from the settings file in
$FAKE_MAKEMKV_SETTINGS, or from --profile=<file>), and writes <file>.tracks.json next to
each rip so fake_mkvmerge / fake_handbrake can report which tracks are inside.

Environment:
  FAKE_MAKEMKV_SETTINGS  settings.conf to read app_DefaultSelectionString from
  FAKE_MAKEMKV_STATE     JSON file {"inserted": bool, "label": str}; missing = disc inserted
  FAKE_MAKEMKV_FAIL_RIP  if set, the rip fails
  FAKE_MAKEMKV_LOG       append every invocation (argv as JSON) to this file
  FAKE_MAKEMKV_DISC      JSON file with a different disc (same shape as DISC below)
  FAKE_MAKEMKV_SAME_NAME every title is written as this one file name (like FIREFLY- DISC 1.mkv);
                         when it is already there the rip fails the way MakeMKV's does (exit 0)
  (`mkv <source> all` rips every title in one run, each like a rip of its own)
  FAKE_MAKEMKV_DURATION_OFFSET  seconds added to the ripped file's length (verify tests)
"""

import json
import os
import re
import sys
import time

DISC = {
    "name": "The Matrix",
    "volume": "THE_MATRIX",
    "titles": [
        {"name": "The Matrix", "duration": "2:16:17", "size": "34.2 GB", "bytes": 36722000000,
         "chapters": 39, "file": "00800.mpls", "segments": ",".join(str(n) for n in range(100, 121)),
         "streams": [
             ("Video", "", "", "V_MPEG4/ISO/AVC", "MPEG-4 AVC", 0, ""),
             ("Video", "", "", "V_MPEG4/ISO/MVC", "MPEG-4 MVC", 0, ""),
             ("Audio", "eng", "English", "A_DTS", "DTS-HD MA", 1024, "7.1"),
             ("Audio", "eng", "English", "A_DTS", "DTS", 256 | 2048, "5.1"),
             ("Audio", "dan", "Danish", "A_AC3", "DD", 0, "5.1"),
             ("Audio", "ger", "German", "A_AC3", "DD", 0, "5.1"),
             ("Audio", "", "", "A_AC3", "DD", 0, "2.0"),
             ("Audio", "eng", "English", "A_AC3", "DD", 1, "2.0"),
             ("Subtitles", "eng", "English", "S_HDMV/PGS", "PGS", 0, ""),
             ("Subtitles", "dan", "Danish", "S_HDMV/PGS", "PGS", 0, ""),
             ("Subtitles", "ger", "German", "S_HDMV/PGS", "PGS", 0, ""),
             ("Subtitles", "dan", "Danish", "S_HDMV/PGS", "PGS", 4096, ""),
             ("Subtitles", "", "", "S_HDMV/PGS", "PGS", 0, ""),
         ]},
        {"name": "Making of", "duration": "1:05:02", "size": "6.1 GB", "bytes": 6550000000,
         "chapters": 6, "file": "00801.mpls", "segments": "200", "streams": [
             ("Video", "", "", "V_MPEG4/ISO/AVC", "MPEG-4 AVC", 0, ""),
             ("Audio", "eng", "English", "A_AC3", "DD", 0, "2.0"),
             ("Subtitles", "dan", "Danish", "S_HDMV/PGS", "PGS", 0, ""),
         ]},
        {"name": "Trailer", "duration": "0:02:31", "size": "300 MB", "bytes": 314572800,
         "chapters": 1, "file": "00802.mpls", "segments": "300", "streams": [
             ("Video", "", "", "V_MPEG4/ISO/AVC", "MPEG-4 AVC", 0, ""),
             ("Audio", "eng", "English", "A_AC3", "DD", 0, "2.0"),
         ]},
    ],
}


if os.environ.get("FAKE_MAKEMKV_DISC"):
    with open(os.environ["FAKE_MAKEMKV_DISC"], encoding="utf-8") as _fh:
        DISC = json.load(_fh)


def q(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def file_name(t, i):
    """The file MakeMKV writes a title to, as its scan says (TINFO 27)."""
    return f"{t['name'].replace(' ', '_')}_t{i:02d}.mkv"


def secs(d):
    h, m, s = (int(x) for x in d.split(":"))
    return h * 3600 + m * 60 + s


def load_state():
    path = os.environ.get("FAKE_MAKEMKV_STATE")
    if not path or not os.path.exists(path):
        return {"inserted": True, "label": DISC["volume"]}
    with open(path) as fh:
        return json.load(fh)


# ------------------------------------------------------------------ mini selection engine

KNOWN = {"all", "favlang", "nolang", "single", "special", "forced", "video", "audio", "subtitle",
         "mvcvideo", "lossy", "lossless", "havelossless", "mono", "stereo", "multi", "havemulti",
         "core", "havecore", "truehd", "dtshdma"}


class RuleError(Exception):
    pass


def tokenize(expr):
    return re.findall(r"[a-z]+|[|&!()]", expr)


def evaluate(expr, stream, favlang):
    toks = tokenize(expr)
    pos = [0]

    def peek():
        return toks[pos[0]] if pos[0] < len(toks) else None

    def take():
        pos[0] += 1
        return toks[pos[0] - 1]

    def atom():
        t = take()
        if t == "(":
            v = alt()
            if take() != ")":
                raise RuleError("missing )")
            return v
        if t == "!":
            return not atom()
        if t not in KNOWN and not re.fullmatch(r"[a-z]{3}", t):
            raise RuleError(t)
        typ, lang, _, codec, _, flags, _ = stream
        typ = {"Subtitles": "subtitle"}.get(typ, typ.lower())
        return {
            "all": True, "video": typ == "video", "audio": typ == "audio", "subtitle": typ == "subtitle",
            "nolang": lang in ("", "und"), "favlang": lang == favlang, "mvcvideo": "MVC" in codec,
            "core": bool(flags & 256), "forced": bool(flags & 4096), "special": bool(flags & 3),
        }.get(t, lang == t)

    def conj():
        v = atom()
        while peek() == "&":
            take()
            v = atom() and v
        return v

    def alt():
        v = conj()
        while peek() == "|":
            take()
            v = conj() or v
        return v

    result = alt()
    if pos[0] != len(toks):
        raise RuleError("trailing input")
    return result


def apply_rule(rule, streams, favlang):
    selected = [False] * len(streams)
    for item in rule.split(","):
        m = re.match(r"^([+\-=])(sel|\d+):(.+)$", item.strip())
        if not m:
            raise RuleError(item)
        op, kind, expr = m.groups()
        for i, s in enumerate(streams):
            hit = evaluate(expr, s, favlang)
            if kind == "sel" and hit:
                selected[i] = op == "+"
    return selected


def current_rule(argv):
    for a in argv:
        if a.startswith("--profile="):
            with open(a.split("=", 1)[1], encoding="utf-8") as fh:
                m = re.search(r'defaultSelection="([^"]*)"', fh.read())
            return m.group(1).replace("&amp;", "&"), ""
    rule, fav = "-sel:all,+sel:(favlang|nolang),-sel:mvcvideo", ""
    path = os.environ.get("FAKE_MAKEMKV_SETTINGS")
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                m = re.match(r'\s*(\w+)\s*=\s*"(.*)"', line)
                if m and m.group(1) == "app_DefaultSelectionString":
                    rule = m.group(2)
                elif m and m.group(1) == "app_PreferredLanguage":
                    fav = m.group(2)
    return rule, fav


# ------------------------------------------------------------------ commands

def main(argv, inner=False):
    if os.environ.get("FAKE_MAKEMKV_LOG") and not inner:
        with open(os.environ["FAKE_MAKEMKV_LOG"], "a") as fh:
            fh.write(json.dumps(argv) + "\n")
    switches = [a for a in argv if a.startswith("-")]
    args = [a for a in argv if not a.startswith("-")]
    known = ("-r", "--robot", "--cache", "--progress", "--minlength", "--profile", "--noscan", "--messages", "--debug")
    for s in switches:
        if not s.startswith(known):
            print(f"makemkvcon: unrecognized option '{s}'")
            return 1
    if not args:
        print("Use: makemkvcon [switches] Command [Parameters]")
        return 1
    minlength = 120
    for s in switches:
        if s.startswith("--minlength="):
            minlength = int(s.split("=")[1])
    print(f'MSG:1005,0,1,"MakeMKV v1.18.4 fake started","%1 started","MakeMKV v1.18.4 fake"')
    state = load_state()
    cmd = args[0]

    if cmd == "info" and args[1] == "disc:9999":
        disc = q(state.get("label", "")) if state.get("inserted") else '""'
        print(f'DRV:0,{2 if state.get("inserted") else 0},999,1,"BD-ROM FAKE DRIVE",{disc},"/dev/sr0"')
        print('DRV:1,256,999,0,"","",""')
        print("TCOUNT:0")
        return 0

    if not state.get("inserted"):
        print('MSG:5010,0,0,"Failed to open disc","Failed to open disc"')
        print("TCOUNT:0")
        return 0

    titles = [t for t in DISC["titles"] if secs(t["duration"]) >= minlength]
    rule, fav = current_rule(argv)
    try:
        for t in titles:
            apply_rule(rule, t["streams"], fav)
    except RuleError as exc:
        print(f'MSG:2003,0,1,"Invalid token \'{exc}\'","Invalid token \'%1\'","{exc}"')
        rule = "-sel:all,+sel:(favlang|nolang),-sel:mvcvideo"

    if cmd == "info":
        print(f"TCOUNT:{len(titles)}")
        print(f'CINFO:1,6209,{q(DISC.get("type", "Blu-ray disc"))}')
        print(f"CINFO:2,0,{q(state.get('name', DISC['name']))}")
        print(f"CINFO:32,0,{q(state.get('label', DISC['volume']))}")
        for i, t in enumerate(titles):
            print(f"TINFO:{i},2,0,{q(t['name'])}")
            print(f"TINFO:{i},8,0,{q(t['chapters'])}")
            print(f"TINFO:{i},9,0,{q(t['duration'])}")
            print(f"TINFO:{i},10,0,{q(t['size'])}")
            print(f"TINFO:{i},11,0,{q(t['bytes'])}")
            print(f"TINFO:{i},16,0,{q(t['file'])}")
            if t.get("segments"):
                print(f"TINFO:{i},25,0,{q(len(t['segments'].split(',')))}")
                print(f"TINFO:{i},26,0,{q(t['segments'])}")
            print(f"TINFO:{i},27,0,{q(os.environ.get('FAKE_MAKEMKV_SAME_NAME') or file_name(t, i))}")
            for j, (typ, lang, lname, cid, cshort, flags, layout) in enumerate(t["streams"]):
                print(f"SINFO:{i},{j},1,6201,{q(typ)}")
                print(f"SINFO:{i},{j},5,0,{q(cid)}")
                print(f"SINFO:{i},{j},6,0,{q(cshort)}")
                if lang:
                    print(f"SINFO:{i},{j},3,0,{q(lang)}")
                    print(f"SINFO:{i},{j},4,0,{q(lname)}")
                if flags:
                    print(f"SINFO:{i},{j},22,0,{q(flags)}")
                if layout:
                    print(f"SINFO:{i},{j},40,0,{q(layout)}")
        return 0

    if cmd == "mkv" and args[2] == "all":         # every title in one run, each written like a rip of its own
        code = 0
        for i in range(len(titles)):
            code = main([*switches, "mkv", args[1], str(i), args[3]], inner=True) or code
        return code

    if cmd == "mkv":
        tid, dest = int(args[2]), args[3]
        t = titles[tid]
        print(f'PRGT:5018,0,"Saving to MKV file"')
        print(f'PRGC:5017,0,"Saving to MKV file"')
        pause = float(os.environ.get("FAKE_MAKEMKV_PAUSE", "0"))    # seconds stuck at 25% (a hard spot)
        stuck_at = 0 if os.environ.get("FAKE_MAKEMKV_PAUSE_AT_START") else 16384
        for k in range(0, 65537, 16384):
            print(f"PRGV:{k},{k},65536", flush=True)
            time.sleep(pause if k == stuck_at else 0.01)
        for _ in range(int(os.environ.get("FAKE_MAKEMKV_READ_ERRORS", "0"))):
            print('MSG:2003,0,3,"Error \'Scsi error - MEDIUM ERROR:L-EC UNCORRECTABLE ERROR\' occurred while '
                  'reading \'/BDMV/STREAM/00800.m2ts\' at offset \'1048576\'","%1","x"')
        if os.environ.get("FAKE_MAKEMKV_FAIL_RIP"):
            print('MSG:5003,0,1,"Failed to save title 0 to file","Failed to save title %1 to file","0"')
            return 1
        os.makedirs(dest, exist_ok=True)
        same = os.environ.get("FAKE_MAKEMKV_SAME_NAME")
        out = os.path.join(dest, same or file_name(t, tid))
        if same and os.path.exists(out):
            print(f'MSG:5003,0,1,"Failed to save title {tid} to file {out}","Failed to save title %1 to file %2","x"')
            print('MSG:5037,0,1,"Copy complete. 0 titles saved, 1 failed.","Copy complete. %1 titles saved, %2 failed.","0","1"')
            return 0
        with open(out, "wb") as fh:
            fh.write(b"\x1a\x45\xdf\xa3" + b"\0" * 4096)
        sel = apply_rule(rule, t["streams"], fav)
        tracks, prev_sub = [], None
        stream_lines = t.get("stream_lines", {})       # {stream index: lines}, whichever tracks are written
        stream_text = t.get("stream_text", {})         # {stream index: language its text is really in}
        for n, (s, keep) in enumerate(zip(t["streams"], sel)):
            if not keep:
                continue
            if s[0] == "Subtitles":
                # like MakeMKV: a forced-only stream goes into the full subtitle track right before it
                if s[5] & 4096 and prev_sub is not None and not prev_sub[5] & 4096 and prev_sub[1] == s[1]:
                    prev_sub = s
                    continue
                prev_sub = s
            tracks.append({"type": {"Subtitles": "subtitles"}.get(s[0], s[0].lower()), "lang": s[1] or "und",
                           "codec": s[4], **({"lines": stream_lines[str(n)]} if str(n) in stream_lines else {}),
                           **({"text": stream_text[str(n)]} if str(n) in stream_text else {})})
        sub_lines = iter(t.get("sub_lines", []))      # lines per written subtitle track (subtitle checks)
        for tr in tracks:
            if tr["type"] == "subtitles" and "lines" not in tr:
                tr["lines"] = next(sub_lines, 3)
        duration = secs(t["duration"]) + float(os.environ.get("FAKE_MAKEMKV_DURATION_OFFSET", "0"))
        with open(out + ".tracks.json", "w") as fh:
            json.dump({"duration": duration, "tracks": tracks, "chapters": t.get("chapter_times", [])}, fh)
        print(f'MSG:5036,0,1,"Copy complete. 1 titles saved.","Copy complete. %1 titles saved.","1"')
        return 0

    print(f"unknown command {cmd}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
