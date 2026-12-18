---
name: mail-compose
description: Draft and open unsent emails or replies with attachments in macOS Mail.app using the mail-compose CLI, bridging with msgvault when replying to existing emails. Use when the user asks to compose an email, draft a reply to an email from msgvault, prepare a message with attachments, or open an unsent draft in Mail.app for review.
---

# Mail Compose

`mail-compose` (installed at `~/.local/bin/mail-compose` on macOS) opens an **unsent** compose window in Apple Mail.app for human review. It never sends mail.

## Commands

```sh
mail-compose --list-accounts
mail-compose --list-signatures

mail-compose \
  [--from ADDRESS] \
  --to ADDRESS [--to ADDRESS ...] \
  [--cc ADDRESS ...] [--bcc ADDRESS ...] \
  --subject SUBJECT \
  (--body TEXT | --body-file FILE) \
  [--signature NAME|none] \
  [--attach FILE ...]
```

Repeat `--to`, `--cc`, `--bcc`, and `--attach` as needed.

- Prefer `--body-file` (UTF-8 temp file) for multi-paragraph or non-ASCII text to avoid shell quoting issues.
- End the body text with a trailing newline (`\n\n`) when combining with a signature or attachments.
- Verify every `--attach` path exists before invoking `mail-compose`.
- Run `mail-compose --list-accounts` and `mail-compose --list-signatures` whenever sender or signature selection is not explicitly specified; never guess exact signature names.

## Replying to an Email via `msgvault`

When the user asks to reply to an existing email, use the `msgvault` skill to locate and inspect the message first, then bridge its metadata into `mail-compose`:

1. **Locate the message**: `msgvault search <query> --json` (and `msgvault show-thread <id> --json` when multi-message context matters).
2. **Read full details**: `msgvault show-message <id> --json` for `from`, `to`, `cc`, `subject`, `sent_at`, and `body_text`. Use `msgvault export-eml <id>` if you need to check a `Reply-To` header.
3. **Discover local identities**: `mail-compose --list-accounts` and `mail-compose --list-signatures`.
4. **Derive reply fields**:
   - `--to`: original `from` address (or `Reply-To` if different).
   - `--cc`: for reply-all (default whenever the original message has other recipients unless the user asks for sender-only), include original `to` and `cc` addresses minus the user's own addresses from `--list-accounts` and minus `--to`.
   - `--from`: the user's address that received the message (found in original `to`/`cc`), unless the user asks to reply from another identity.
   - `--subject`: prefix with `Re: ` unless the subject already starts with `Re:` or `AW:` (normalize leading `AW:` to `Re:` if appropriate).
   - `--signature`: pick the signature matching the chosen `--from` identity/context from `--list-signatures`, or omit to use Mail.app's default.
5. **Match tone and context**:
   - Match the thread's language and formality; check prior sent messages to the same recipient in `msgvault` when unsure about salutation style.
   - Optionally append a plain-text quoted excerpt (`> ...`) of the original `body_text` with a brief attribution line when quoting adds clarity.
6. **Open the draft**: write the body to a temp file and run `mail-compose --body-file ...` with all verified `--attach` paths.

## Reporting & Caveats

- After opening the draft, report a brief summary: `From`, `To`, `Cc`, `Subject`, `Signature`, and attached filenames.
- `mail-compose` creates a `Mail.OutgoingMessage` so body text and attachments work reliably (Apple Mail's native `reply` scripting command fails on `content` edits and attachments). Because Mail.app does not expose `In-Reply-To`/`References` headers on outgoing messages, replies thread in mail clients by matching `Re:` subject rather than RFC 5322 threading headers.
