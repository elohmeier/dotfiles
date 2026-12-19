---
name: obsigio-browser
description: Drive an isolated, Space-governed remote Google Chrome browser on Obsigio SaaS (https://app.obsigio.com) from a local Mac or Linux agent with OpenBao brokered secret entry and PiKVM-grade TigerVNC RFB human takeover. Use when the user wants a local agent to perform sensitive backoffice or portal workflows (banking, ERP, finance, admin consoles) inside a dedicated Obsigio Space without raw secrets ever touching the local machine, or needs a human-in-the-loop secret approval (/handoffs/<id>) or live 2FA/photoTAN/CAPTCHA/transfer confirmation takeover (/takeover/<session_id>).
allowed-tools: Bash(obsigio:*)
---

# obsigio-browser

`obsigio-browser` drives a remote **Google Chrome** instance running inside an
isolated Kata microVM on **Obsigio SaaS** (`https://app.obsigio.com`) using the
`obsigio` CLI (or `obsigio mcp`). Unlike local `vnc-browser`:

- **Space isolation:** Each local context (`obsigio --context <name>`) is backed
  by a Space-scoped `agent:space` token locked to one Obsigio Space and its
  egress allowlist (`allowlist_only`). It cannot read secrets or sessions from
  other Spaces and cannot self-approve its own requests.
- **Zero local secrets:** Credentials stay in Obsigio's OpenBao vault. Never ask
  the user for passwords/PINs in chat and never use `secret-entry` for
  Obsigio-managed accounts. Instead, call `request-secret` (which opens
  `/handoffs/<id>` for the human to select or store a credential in OpenBao) and
  inject it server-side via `fill-secret`.
- **Mandatory human takeover for 2FA, CAPTCHA, and sensitive confirmations:**
  Calling `takeover --wait` locks `cdp-guard` (`423 Locked`), prints a
  standalone PiKVM-grade VNC URL (`/takeover/<session_id>?handoff=<id>`), and
  blocks until the human completes 2FA/photoTAN/CAPTCHA/confirmation and clicks
  **Hand Back**.

## Browsing preferences

- **Cookies: no consent.** Dismiss cookie banners with "Reject all" / "Alle
  ablehnen" / "Nur notwendige". Never accept optional marketing or tracking
  cookies.
- **Never bypass 2FA, CAPTCHA, or transaction signing.** Always hand off to the
  user via `obsigio --context <name> browser takeover --reason "..." --wait`.
- **Never finalize irrevocable financial actions** (such as confirming a wire
  transfer or payment release) autonomously: prepare the form up to the final
  review/TAN step, summarize the exact recipient, IBAN, amount, and reference,
  then call `takeover --wait` so the user inspects and signs it themselves.

## One-time Space setup (human)

1. In `https://app.obsigio.com`, create a dedicated Space (e.g., `backoffice`).
2. Under **Secrets → Space Browser Egress Policy**, set mode to **Allowlist
   only**, add only the required origin patterns (e.g.,
   `https://*.example-bank.de`), and optionally adjust **Obsigio Content
   Shield** if a portal's anti-fraud script conflicts with DNR blocking.
3. Open **API Tokens**, select the Space and scope **Space-scoped Local Agent
   (`agent:space`)**, mint a token, and bind a local profile:

```bash
obsigio --context backoffice login \
  --url https://app.obsigio.com \
  --token obsg_tok_...
```

Contexts live in `~/.config/obsigio/config.toml` (`0600`) with tokens sealed in
macOS Keychain / `systemd-creds`. You can also set `OBSIGIO_CONTEXT=backoffice`
instead of repeating `--context backoffice`.

## Drive the remote browser

```bash
# Open (or resume) a Space-governed Chrome session with an encrypted S3 profile
obsigio --context backoffice browser open \
  --url https://portal.example.com \
  --profile default

# Inspect page state & interactive elements
obsigio --context backoffice browser status
obsigio --context backoffice browser url
obsigio --context backoffice browser snapshot
obsigio --context backoffice browser screenshot --out /tmp/page.png

# Interact via accessibility ref or CSS selector
obsigio --context backoffice browser navigate https://portal.example.com/login
obsigio --context backoffice browser click 'button:has-text("Alle ablehnen")'
obsigio --context backoffice browser fill '#recipient' 'Acme GmbH'
obsigio --context backoffice browser press Enter
obsigio --context backoffice browser scroll --delta-y 400
obsigio --context backoffice browser wait --ms 1500
```

The active Obsigio session ID is saved automatically alongside `config.toml` so
subsequent commands reuse the same session until `suspend` (or pass
`--session <uuid>` explicitly).

## Log in with Obsigio OpenBao secrets

1. Request a human-approved credential lease (the user can pick an existing
   OpenBao handle or create a new one via the printed `/handoffs/<id>` URL; if
   connected over MCP, you can also list existing opaque handles first with
   `secret_list_handles`):

```bash
obsigio --context backoffice browser request-secret \
  --origin https://portal.example.com \
  --handle-hint portal-login \
  --reason "Sign in to portal" \
  --wait
```

Give the user the printed `handoff_url` if the command is running interactively
or open it directly, then read the returned `selected_secret_handle` (e.g.
`obsg://vault/backoffice/portal-login`).

2. Inject each field directly inside the sandbox via `obsigio broker` +
   `cdp-guard` (masked; raw value never enters agent output or transcripts):

```bash
obsigio --context backoffice browser fill-secret \
  --handle obsg://vault/backoffice/portal-login \
  --field username \
  --selector 'input[name="username"]'

obsigio --context backoffice browser fill-secret \
  --handle obsg://vault/backoffice/portal-login \
  --field password \
  --selector 'input[type="password"]'
```

## Human takeover (2FA / photoTAN / CAPTCHA / transfer sign-off)

Drive the flow up to the 2FA challenge or final confirmation screen, then lock
the browser and hand the standalone VNC URL to the user:

```bash
obsigio --context backoffice browser takeover \
  --reason "Approve photoTAN / 2FA challenge and verify transfer details" \
  --wait --timeout-seconds 600
```

While takeover is active:

- `cdp-guard` returns `423 Locked` to any agent browser action.
- Privacy mask suspends frame snapshots and keystroke logging.
- The user drives real Google Chrome over TigerVNC RFB (`/ws/vnc`) with dynamic
  resize, HiDPI 2x, masked Paste-as-Keystrokes, and native mobile keyboard.
- When the user clicks **Hand Back**, `takeover --wait` exits `0` with
  `post_takeover_url` and `post_takeover_title` so the agent can continue.

## Archive downloaded PDFs directly into Paperless / DMS (zero local bytes)

When a portal downloads a PDF (e.g. bank statement or vendor invoice) inside the
Kata browser sandbox, list captured downloads and stream the PDF directly from
Chrome through `obsigio broker` to Paperless-ngx (neither the PDF nor the
Paperless DRF token ever touches the local Mac or LLM context):

```bash
obsigio --context backoffice browser downloads
obsigio --context backoffice browser upload-download \
  --download-id <id> \
  --handle obsg://vault/backoffice/paperless-convexio-ingest \
  --url http://paperless-convexio.paperless-convexio.svc.cluster.local/api/documents/post_document/ \
  --header Host=paperless-convexio.pug-coho.ts.net \
  --header "Accept=application/json; version=10" \
  --auth-template "Token {secret}" \
  --field title="Kontoauszug 2026-12"
```

## Suspend and checkpoint cookies/session

When finished, suspend the browser so its encrypted profile (cookies, trusted
device state) is checkpointed to S3 for the next run:

```bash
obsigio --context backoffice browser suspend
```

## MCP equivalent (`obsigio --context <name> mcp`)

If connected over MCP, the exact same flow is available via:
`browser_open`, `browser_action`, `secret_list_handles`,
`secret_request_credential`, `browser_fill_secret`, `browser_downloads_list`,
`browser_download_upload`, `browser_request_takeover` (with `wait: true`),
`handoff_get`, and `browser_suspend`.
