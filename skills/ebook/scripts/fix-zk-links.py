#!/usr/bin/env python3
"""Rewrite Obsidian [[wikilinks]] in a zettelkasten vault to standard
markdown links with relative paths, so they render on Forgejo/GitHub
while remaining first-class in Obsidian (backlinks + graph still work).

    [[slug]]              -> [slug](relative/path/to/slug.md)
    [[slug|alias]]        -> [alias](relative/path/to/slug.md)
    [[slug#heading]]      -> [slug#heading](relative/path/to/slug.md#heading)
    [[slug#heading|x]]    -> [x](relative/path/to/slug.md#heading)

Skips wikilinks inside fenced code blocks (``` / ~~~) and inline `code`
spans. Idempotent: standard markdown links are not touched.

Usage:
    fix-zk-links.py [--dry-run] [VAULT_DIR]

VAULT_DIR defaults to ./zettelkasten.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

WIKILINK_RE = re.compile(
    r"\[\[(?P<slug>[^\]|#\n]+?)(?:#(?P<anchor>[^\]|\n]+?))?(?:\|(?P<alias>[^\]\n]+?))?\]\]"
)
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
FENCE_RE = re.compile(r"^\s*(```|~~~)")


def build_slug_index(vault: Path) -> dict[str, Path]:
    index: dict[str, Path] = {}
    collisions: dict[str, list[Path]] = {}
    for md in vault.rglob("*.md"):
        slug = md.stem
        if slug in index:
            collisions.setdefault(slug, [index[slug]]).append(md)
        else:
            index[slug] = md
    if collisions:
        print(
            "WARNING: duplicate slugs found (link target ambiguous):", file=sys.stderr
        )
        for slug, paths in collisions.items():
            for p in paths:
                print(f"  {slug}: {p}", file=sys.stderr)
    return index


def anchor_to_github(anchor: str) -> str:
    """Mirror GitHub/Forgejo heading-anchor slugging well enough for our notes."""
    a = anchor.strip().lower()
    a = re.sub(r"[^\w\s-]", "", a)
    a = re.sub(r"\s+", "-", a)
    return a


def rewrite_line(
    line: str, file_dir: Path, index: dict[str, Path], unresolved: list[str]
) -> str:
    # Mask inline `code` so wikilinks inside backticks are left alone.
    placeholders: list[str] = []

    def stash(m: re.Match[str]) -> str:
        placeholders.append(m.group(0))
        return f"\x00{len(placeholders) - 1}\x00"

    masked = INLINE_CODE_RE.sub(stash, line)

    def replace(m: re.Match[str]) -> str:
        slug = m.group("slug").strip()
        anchor = m.group("anchor")
        alias = m.group("alias")
        target = index.get(slug)
        if target is None:
            unresolved.append(slug)
            return m.group(0)
        rel = os.path.relpath(target, file_dir)
        href = rel.replace(os.sep, "/")
        if anchor:
            href = f"{href}#{anchor_to_github(anchor)}"
        if alias:
            display = alias.strip()
        elif anchor:
            display = f"{slug}#{anchor.strip()}"
        else:
            display = slug
        return f"[{display}]({href})"

    rewritten = WIKILINK_RE.sub(replace, masked)
    # Restore stashed inline code spans.
    for i, original in enumerate(placeholders):
        rewritten = rewritten.replace(f"\x00{i}\x00", original)
    return rewritten


def process_file(path: Path, index: dict[str, Path]) -> tuple[str, int, list[str]]:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    in_fence = False
    out: list[str] = []
    n_links = 0
    unresolved: list[str] = []
    for line in lines:
        if FENCE_RE.match(line):
            in_fence = not in_fence
            out.append(line)
            continue
        if in_fence:
            out.append(line)
            continue
        new_line = rewrite_line(line, path.parent, index, unresolved)
        if new_line != line:
            # Count rewrites by counting [[ that disappeared.
            n_links += line.count("[[") - new_line.count("[[")
        out.append(new_line)
    return "".join(out), n_links, unresolved


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("vault", nargs="?", default="zettelkasten", type=Path)
    parser.add_argument(
        "--dry-run", action="store_true", help="show changes, write nothing"
    )
    args = parser.parse_args()

    vault: Path = args.vault.resolve()
    if not vault.is_dir():
        print(f"error: {vault} is not a directory", file=sys.stderr)
        return 2

    index = build_slug_index(vault)
    print(f"indexed {len(index)} notes under {vault}")

    files_changed = 0
    total_links = 0
    all_unresolved: dict[str, list[Path]] = {}
    for md in sorted(vault.rglob("*.md")):
        new_text, n_links, unresolved = process_file(md, index)
        for slug in unresolved:
            all_unresolved.setdefault(slug, []).append(md)
        if n_links == 0 and not unresolved:
            continue
        original = md.read_text(encoding="utf-8")
        if new_text != original:
            files_changed += 1
            total_links += n_links
            rel = md.relative_to(vault)
            print(f"  {'(dry) ' if args.dry_run else ''}{rel}: {n_links} link(s)")
            if not args.dry_run:
                md.write_text(new_text, encoding="utf-8")

    print(f"\n{files_changed} file(s), {total_links} link(s) rewritten")
    if all_unresolved:
        print(
            f"\n{len(all_unresolved)} unresolved slug(s) (left as [[...]]):",
            file=sys.stderr,
        )
        for slug, files in sorted(all_unresolved.items()):
            sample = files[0].relative_to(vault)
            extra = f" (+{len(files) - 1} more)" if len(files) > 1 else ""
            print(f"  [[{slug}]]  first seen in {sample}{extra}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
