---
name: ebook
description: EPUB inspector/reader and Zettelkasten/PKM support tool. Use when the user wants to read, search, inspect, or extract content from EPUB files, or when supporting a Zettelkasten / Building-a-Second-Brain note-taking workflow against ebook sources. Triggers include "read this epub", "what's in this book", "search the book for X", "table of contents", "extract chapter", "ebook metadata", "make a literature note from", "permanent note", "zettelkasten", "slip-box", "CODE method", "PARA", "progressive summarization". Provides a pager-like CLI with TOC, full-text, section slicing, search, and citation extraction. Caches a cleaned markdown copy per book for fast repeat queries.
allowed-tools: Bash(~/.agents/skills/ebook/scripts/ebook:*)
---

# ebook — EPUB inspector / reader

A small bash CLI for reading and inspecting EPUB files. Designed for agents:
non-interactive, stdout-only, composable with `rg` / `awk` / `head`.

Wraps `pandoc`, `unzip`, and `xmllint`. Caches a cleaned markdown copy of each
book at `~/.cache/ebook/` keyed by realpath; re-conversion happens automatically
when the source file changes.

## Script location

```
~/.agents/skills/ebook/scripts/ebook
```

Invoke by absolute path, or symlink onto `$PATH`:

```bash
ln -s ~/.agents/skills/ebook/scripts/ebook ~/.local/bin/ebook
```

## Subcommands

| Command                                | Purpose                                        |
| -------------------------------------- | ---------------------------------------------- |
| `ebook meta <epub>`                    | Title, author, language, date, publisher, etc. |
| `ebook cite <epub>`                    | One-line citation for note headers             |
| `ebook toc <epub>`                     | Heading outline with line numbers              |
| `ebook text <epub>`                    | Full cleaned markdown to stdout                |
| `ebook section <epub> <heading-regex>` | Extract one section (first matching heading)   |
| `ebook search <epub> [rg-flags] <pat>` | Search the markdown (uses `rg` if installed)   |
| `ebook files <epub>`                   | List internal zip entries                      |
| `ebook chapter <epub> <internal-path>` | Surgical: one xhtml file → plain text          |
| `ebook cache-clear [epub \| --all]`    | Drop cached markdown                           |

## Typical agent workflow

```bash
# 1. Identify the book
ebook meta book.epub

# 2. Get the structural index
ebook toc book.epub

# 3. Either read a specific section …
ebook section book.epub 'The Slip-box'

# 4. …or search across the whole book
ebook search book.epub -i -C 2 'zettelkasten'

# 5. Or stream the full text to a pager / further pipeline
ebook text book.epub | rg -A 5 'pattern'
```

## Examples

### Metadata

```bash
$ ebook meta smartnotes.epub
title:       How to Take Smart Notes: One Simple Technique...
creator:     Sönke Ahrens
language:    en
date:        2017-02-20T18:30:00+00:00
publisher:   UNKNOWN
identifier:  B06WVYW33Y
```

### Table of contents

```bash
$ ebook toc smartnotes.epub | head -5
210:# Introduction
354:## 1 Everything You Need to Know
470:### 1.1 Good Solutions are Simple -- and Unexpected
602:### 1.2 The Slip-box
814:### 1.3 The slip-box manual
```

The line numbers refer to the cached markdown — useful with `ebook text` to jump
directly to an offset.

### Section extraction

`section` matches any heading line whose text contains the given regex, then
prints content up to the next heading.

```bash
$ ebook section smartnotes.epub 'The Slip-box' | head -3
###  1.2      The Slip-box

It is the 1960s, somewhere in Germany. Among the staff of a German
```

Patterns are regex — `'Chapter 5\b'`, `'^# Introduction'`, etc.

### Search

`search` passes flags through to `rg`. Common forms:

```bash
ebook search book.epub 'pattern'              # default
ebook search book.epub -i 'pattern'           # case-insensitive
ebook search book.epub -i -C 2 'pattern'      # 2 lines context
ebook search book.epub -i -m 5 'pattern'      # cap at 5 matches
ebook search book.epub -i --json 'pattern'    # structured output
```

### Surgical (no full conversion)

When a book is huge and you only want one chapter, skip the pandoc round-trip:

```bash
ebook files book.epub                              # see internal layout
ebook chapter book.epub text/part0000_split_005.html
```

This is faster than `ebook text` for one-shot extraction of a known internal
file, but doesn't populate the cache and doesn't give you the heading index.

## Zettelkasten / second-brain workflows

This skill supports a personal-knowledge-management workflow that synthesizes
Sönke Ahrens's _How to Take Smart Notes_ (Luhmann's Zettelkasten) and Tiago
Forte's _Building a Second Brain_ (CODE/PARA).

**Read [`references/zettelkasten.md`](references/zettelkasten.md) before
starting a note-taking session against an ebook source.** It covers:

- The three note types (fleeting, literature, permanent)
- The four-step pipeline: fleeting → literature → permanent → structure
- PARA as an optional secondary organization for active projects
- Progressive Summarization for literature notes
- Intermediate Packets (IPs) for project work
- Where Ahrens and Forte agree, and where they disagree

**Note templates** are in `templates/`:

- [`literature-note.md`](templates/literature-note.md) — for one-source notes
- [`permanent-note.md`](templates/permanent-note.md) — atomic, linked, one-idea
- [`structure-note.md`](templates/structure-note.md) — entry-point/index notes

### Recipe: produce a literature note from an ebook

```bash
EPUB="/path/to/book.epub"

# 1. Citation header
ebook cite "$EPUB"

# 2. Orient yourself in the book
ebook toc "$EPUB"

# 3. Read the relevant section
ebook section "$EPUB" 'Chapter 5'

# 4. Pull supporting quotes around a theme
ebook search "$EPUB" -i -C 3 'concept'
```

Then write up using `templates/literature-note.md`. From the literature note,
extract one or more **permanent notes** (atomic claims in your own words) and
link them into the slip-box.

### Recipe: make wikilinks render in Forgejo/GitHub

Obsidian `[[slug]]` wikilinks don't render in Git web UIs. Author with
whichever syntax is fastest, then normalize the whole vault to standard
markdown links with relative paths:

```bash
# preview
python3 ~/.claude/skills/ebook/scripts/fix-zk-links.py --dry-run zettelkasten

# apply
python3 ~/.claude/skills/ebook/scripts/fix-zk-links.py zettelkasten
```

The result (`[slug](relative/path/slug.md)`) renders correctly in
Forgejo/GitHub _and_ still counts as a first-class link in Obsidian's
backlinks and graph view. The script is idempotent, skips fenced code
blocks and inline `code` spans, and reports any unresolved slugs.

### Recipe: hunt for cross-book connections

```bash
# Same query, multiple sources — find conceptual overlap
for f in ~/library/*.epub; do
  echo "=== $(basename "$f") ==="
  ebook search "$f" -i -m 3 'attention residue' || true
done
```

Cross-references are the highest-value moves in a Zettelkasten — they're
what turn a collection into a thinking partner.

## Notes & gotchas

- **First call is slow, repeat calls are instant.** Pandoc conversion runs once
  per book and is cached at `~/.cache/ebook/<sha1>.md`. A ~35MB epub converts
  in ~1s. Use `cache-clear` if a book on disk was modified in place (mtime
  changes auto-invalidate; explicit clear is for unusual cases).

- **Calibre-produced EPUBs sprinkle non-breaking spaces (U+00A0) in headings.**
  `ebook toc` normalises them for display. When passing a heading regex to
  `section`, match on the readable text portion only (e.g. `'The Slip-box'`,
  not `'\s+1\.2\s+The Slip-box'`).

- **`meta` may emit multiple values for some fields** (multiple identifiers,
  authors, etc.). That's normal EPUB metadata.

- **Pandoc-extension disable string** used internally:
  `markdown-raw_html-bracketed_spans-fenced_divs-native_spans-native_divs-header_attributes-link_attributes`.
  This strips Calibre's residual HTML span/attribute cruft while keeping
  heading structure intact.

## Dependencies

Required: `bash`, `pandoc`, `unzip`, `xmllint` (libxml2-utils).
Optional: `rg` (ripgrep) — falls back to `grep -n -i` if missing.

## When to load another skill

- The user wants to **edit** an epub → install Calibre (`ebook-edit`), not this.
- The user wants a TUI **reader experience** → `epy` (`uv tool install epy-reader`).
- The user wants to **convert between** formats → `pandoc` directly, or Calibre's `ebook-convert`.
- The file is a **PDF**, not an EPUB → use the [[opendataloader-pdf]] skill.
