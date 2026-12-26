#!/usr/bin/env python3
"""Detect duplicate IDs and frontmatter/filename mismatches in a zettelkasten.

Permanent notes are named `{YYYYMMDDhhmm}-{slug}.md` and carry the same
ID in their frontmatter `id:` field. Two failure modes this script
catches:

1. **Duplicate IDs** — two files sharing the same 12-digit prefix.
   This breaks Obsidian's id-based linking and silently overwrites
   one note's identity. The usual cause: a new note authored with an
   arbitrary timestamp that collides with one created in a different
   session.
2. **Frontmatter/filename mismatch** — a file named `202605221900-foo.md`
   whose frontmatter `id:` says `202605221700`, which happens after a
   rename if the frontmatter wasn't updated alongside.

Exits 1 with a clear error message on any violation, 0 otherwise.
Designed to be a pre-commit hook.

Usage:
  check-zk-ids.py [DIR ...]

Defaults to checking `zettelkasten/permanent` if no dirs are given.
"""

from __future__ import annotations

import pathlib
import re
import sys
from collections import defaultdict

ID_RE = re.compile(r"^(\d{12})-")
FM_ID_RE = re.compile(r"^id:\s*(\d{12})\s*$", re.MULTILINE)


def check(roots: list[str]) -> int:
    paths: list[pathlib.Path] = []
    for root in roots:
        p = pathlib.Path(root)
        if not p.exists():
            print(f"warning: {root} does not exist", file=sys.stderr)
            continue
        paths.extend(sorted(p.rglob("*.md")))

    by_id: dict[str, list[pathlib.Path]] = defaultdict(list)
    mismatches: list[tuple[pathlib.Path, str, str]] = []

    for md in paths:
        m = ID_RE.match(md.name)
        if not m:
            continue
        file_id = m.group(1)
        by_id[file_id].append(md)
        try:
            text = md.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        fm = FM_ID_RE.search(text)
        if fm and fm.group(1) != file_id:
            mismatches.append((md, file_id, fm.group(1)))

    duplicates = {k: v for k, v in by_id.items() if len(v) > 1}

    if not duplicates and not mismatches:
        return 0

    if duplicates:
        print("Duplicate zettelkasten IDs found:", file=sys.stderr)
        for note_id, files in sorted(duplicates.items()):
            print(f"  ID {note_id}:", file=sys.stderr)
            for f in files:
                print(f"    {f}", file=sys.stderr)
        print(file=sys.stderr)
        print(
            "Each permanent note must have a unique YYYYMMDDhhmm ID. "
            "Use the actual creation timestamp (`date +%Y%m%d%H%M`) for "
            "new notes; arbitrary contiguous IDs collide when multiple "
            "sessions extend the vault.",
            file=sys.stderr,
        )

    if mismatches:
        if duplicates:
            print(file=sys.stderr)
        print("Frontmatter ID does not match filename:", file=sys.stderr)
        for f, fname_id, fm_id in mismatches:
            print(
                f"  {f}: filename={fname_id}, frontmatter id={fm_id}",
                file=sys.stderr,
            )

    return 1


if __name__ == "__main__":
    sys.exit(check(sys.argv[1:] or ["zettelkasten/permanent"]))
