"""Change values in config.toml without losing the user's comments and layout.

Only what our config uses is supported: [section] tables with string, int, bool and
list-of-string values. A key is replaced on its own line (keeping any trailing comment);
missing keys are appended to their section; missing sections are appended to the file.
"""

from __future__ import annotations

import re

_SECTION_RE = re.compile(r"^\s*\[([A-Za-z0-9_.-]+)\]\s*(#.*)?$")
_KEY_RE = re.compile(r"^(\s*)([A-Za-z0-9_-]+)(\s*=\s*)(.*)$")


def format_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(format_value(x) for x in v) + "]"
    s = str(v)
    if "\\" in s and "'" not in s and "\n" not in s:
        return f"'{s}'"                       # literal string: Windows paths stay readable
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _split_comment(rest: str) -> tuple[str, str]:
    """'"a # b"   # note' -> ('"a # b"', '   # note'): find a # outside quotes/brackets."""
    in_s = in_d = False
    depth = 0
    i = 0
    while i < len(rest):
        c = rest[i]
        if in_d:
            if c == "\\":
                i += 1
            elif c == '"':
                in_d = False
        elif in_s:
            if c == "'":
                in_s = False
        elif c == '"':
            in_d = True
        elif c == "'":
            in_s = True
        elif c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
        elif c == "#" and depth == 0:
            value = rest[:i].rstrip()
            return value, rest[len(value):]
        i += 1
    return rest.rstrip(), ""


def update_toml(text: str, changes: dict[str, dict]) -> str:
    lines = text.splitlines()
    pending = {sec: dict(vals) for sec, vals in changes.items()}
    out: list[str] = []
    section = None

    def flush_section():
        if section in pending and pending[section]:
            # insert missing keys after the last non-blank line of the section
            insert_at = len(out)
            while insert_at > 0 and not out[insert_at - 1].strip():
                insert_at -= 1
            for k, v in pending[section].items():
                out.insert(insert_at, f"{k} = {format_value(v)}")
                insert_at += 1
            pending[section] = {}

    for line in lines:
        m = _SECTION_RE.match(line)
        if m:
            flush_section()
            section = m.group(1)
            out.append(line)
            continue
        km = _KEY_RE.match(line)
        if km and section in pending and km.group(2) in pending[section]:
            value = pending[section].pop(km.group(2))
            _, comment = _split_comment(km.group(4))
            out.append(f"{km.group(1)}{km.group(2)}{km.group(3)}{format_value(value)}{comment}")
            continue
        out.append(line)
    flush_section()
    for sec, vals in pending.items():
        if vals:
            if out and out[-1].strip():
                out.append("")
            out.append(f"[{sec}]")
            out.extend(f"{k} = {format_value(v)}" for k, v in vals.items())
    return "\n".join(out) + "\n"
