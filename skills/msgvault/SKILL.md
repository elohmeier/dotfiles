---
name: msgvault
description: Search, inspect, and archive emails from the msgvault archive (including exporting emails or threads to PDF/A-3 archives via msgvault-pdf for DMS upload, archival, or printout).
allowed-tools: Bash(msgvault:*), Bash(msgvault-pdf:*)
---

## Instructions

You are helping the user find, inspect, and archive emails in their msgvault email archive. Translate their natural language request into the appropriate `msgvault` or `msgvault-pdf` CLI commands, run them, and present the results.

Always use `--json` output for programmatic parsing, then present results in a readable format.

### Argument: $ARGUMENTS

The user's description of what emails they're looking for or want to archive.

## Available Commands

### Search (primary tool)

```bash
msgvault search <query> [--limit N] [--offset N] [--json] [--account EMAIL]
```

Gmail-like query syntax:

- `from:EMAIL` - sender email
- `to:EMAIL` - recipient email
- `cc:EMAIL` / `bcc:EMAIL` - CC/BCC recipients
- `subject:TEXT` - subject text
- `label:NAME` (or `l:NAME`) - Gmail label
- `has:attachment` - messages with attachments
- `before:YYYY-MM-DD` / `after:YYYY-MM-DD` - date range
- `older_than:7d` / `newer_than:30d` - relative dates (d/w/m/y)
- `larger:5M` / `smaller:100K` - size filters
- Bare words and `"quoted phrases"` for full-text search

### Show Message Detail, Thread & Raw Export

```bash
msgvault show <id> [--strip-quoted] [--json]
msgvault thread show <id> [--limit N] [--offset N] [--strip-quoted] [--json]
msgvault export eml <id> [-o msg.eml] [--thread]
msgvault export attachments <id> [-o ./dir]
```

Shows full message content including body, headers, and attachments (`show`), chronological thread history (`thread show`), raw RFC 5322 MIME (`export eml`), or sanitized attachment binaries (`export attachments`).

### Archive / Export to PDF/A (`msgvault-pdf`)

`msgvault-pdf` converts a `msgvault` message, a full thread, or a standalone `.eml` file into a searchable **PDF/A-3b** archive (using `@local/mail:1.0.0` in Typst and tracker-blocked headless Chrome for HTML messages).

```bash
# Single email → PDF/A-3b archive (German labels, original .eml embedded + archive notice)
msgvault-pdf <id> [-o out.pdf|./dir/] [--json]

# Full chronological thread (quotes stripped by default, all .eml files embedded)
msgvault-pdf <id> --thread [-o out.pdf|./dir/] [--json]

# Clean printout (omits technical headers and .eml embedding)
msgvault-pdf <id> --profile print [--lang de|en]

# DMS / Paperless-NGX preparation (PDF/A-3b + extracted attachments + JSON metadata)
msgvault-pdf <id> --extract-attachments ./out/ -o ./out/ --json

# Standalone .eml file (outside msgvault)
msgvault-pdf --eml message.eml [-o out.pdf] [--lang de|en]
```

Key flags:

- `--profile archive|print` — `archive` (default) includes technical headers (`Message-ID`, `Archiv-ID`, `Labels`, SPF/DKIM/DMARC), SHA-256 hashes, and embeds the original `.eml` with an archival notice in the PDF; `print` produces a clean correspondence printout.
- `--lang de|en` — German labels by default; pass `--lang en` for English emails.
- `--body auto|html|text` — `auto` (default) renders HTML messages via offline, tracker-blocked headless Chrome (`--host-resolver-rules="MAP * ~NOTFOUND"` + strict CSP + `cid:` inlining) with an invisible positioned text layer for full-text search, and plain-text messages natively in Typst.
- `--embed eml|all|none` — embeds original `.eml` by default in `archive` mode (`none` in `print` mode); `all` also embeds extracted attachments as PDF/A-3 supplements.
- `--standard a-3b|a-3u|a-3a|a-2b` — defaults to `a-3b` (required for embedded `.eml`; `a-2b` requires `--embed none`).
- `--extract-attachments DIR` — writes sanitized attachments alongside the PDF for separate DMS ingestion (automatically disables inline attachment rendering unless `--inline-attachments` is also passed).
- `--inline-attachments / --no-inline-attachments` — appends rendered PDF, Office (via LibreOffice), image, and text attachment pages as a linked, searchable appendix (on by default unless `--extract-attachments` is used).
- `--max-attachment-pages N` — limits rendered pages per PDF/Office attachment (default `10`, `0` = unlimited).
- `--open` — opens the generated PDF immediately after compilation.

### Aggregation Commands

```bash
msgvault sender list [--limit N] [--after DATE] [--before DATE] [--json]
msgvault domain list [--limit N] [--after DATE] [--before DATE] [--json]
msgvault label list [--limit N] [--after DATE] [--before DATE] [--json]
msgvault stats
```

## Workflow

1. Parse the user's natural language request into the best query
2. Run `msgvault search` with appropriate filters and `--json`
3. If the search returns results, summarize them clearly (date, sender, subject, snippet, and message ID)
4. If the user wants to read a specific message, use `msgvault show <id> --json`
5. If the user wants a PDF/A archive, DMS upload package, or printout:
   - Default to `msgvault-pdf <id> --json` (or add `--thread` for a full conversation, `--lang en` for English mails, `--profile print` for printouts).
   - For Paperless-NGX / DMS uploads, add `--extract-attachments <dir>` when attachments should be uploaded separately, then pass the returned `output`, `subject`, `sent_at`, and `from` metadata into the `paperless` skill.
6. If the first query doesn't find what they want, try broader/narrower queries or different operators
7. When presenting results, always mention the message ID so the user can drill down

## Tips

- Combine operators: `from:alice@example.com after:2024-01-01 has:attachment`
- Use `--limit` to control result count (default 50)
- Default PDF filename is `YYYY-MM-DD_<sender>_<subject>.pdf`, ready for DMS consumption
- Use `--account` flag if the user has multiple accounts and wants to search a specific one
