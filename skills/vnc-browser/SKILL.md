---
name: vnc-browser
description: Share a headed real Google Chrome session over HTTPS VNC (PiKVM-style UI) so a human can watch or take over mid-flow. Use when the user wants to remote-control a browser the agent is driving (2FA handoff, CAPTCHA, pair debugging, observing automation live), needs noVNC/VNC/web-based browser sharing, asks to "share my browser session", "let me take over", "watch the agent", sets up Tailscale-scoped browser handoff, or when headless Chrome / Chrome for Testing is stuck on a bot check ("Security Check", "Request on Hold", "Verifying your connection") or `--headed` fails with "Missing X server or $DISPLAY". Builds on the agent-browser skill — that one covers the actual browser commands.
allowed-tools: Bash(vnc-browser:*), Bash(agent-browser:*), Bash(secret-entry status:*), Bash(tailscale:*)
---

# vnc-browser

`vnc-browser` (on PATH via the dotfiles) runs TigerVNC `Xvnc :99` + `fluxbox` +
real **Google Chrome stable** (`--remote-debugging-port=9224`) + `websockify` in
a Fedora container (`distrobox` on Linux, `docker`/`podman` on macOS or Linux
without distrobox; native `x86_64` and `aarch64`), serving a PiKVM-based VNC web
UI over **Tailscale HTTPS**.

Because Chrome is real `google-chrome-stable` launched without automation flags
(`navigator.webdriver === false`, real `"Google Chrome"` brand), sites like
Hetzner Console that block Chrome for Testing work normally. `agent-browser`
attaches over loopback CDP (`127.0.0.1:9224`), not OS input, so agent and human
can act at once.

Load the `agent-browser` skill for `snapshot`/`click`/`fill`. This skill covers
the shared browser, web UI, logins, and browsing preferences.

## Browsing preferences

- **Cookies: no consent.** Dismiss consent banners with "Reject all" /
  "Alle ablehnen" / "Nur notwendige". Never accept optional cookies or tick
  marketing, measurement, preference, or social-media purposes.
- Chrome's "Save password?" bubble is disabled via managed policy; credentials
  live in `secret-entry`.

## Start

```bash
vnc-browser up          # builds/provisions container, starts Xvnc+Chrome+web+HTTPS, prints URL
vnc-browser status      # per-component up/DOWN, exit 1 if anything is down
vnc-browser url         # HTTPS URL (or http://127.0.0.1:6085/ without Tailscale)
vnc-browser cdp         # loopback CDP URL (http://127.0.0.1:9224)
vnc-browser https-login # one-time Tailscale login for docker/podman HTTPS sidecar (macOS)
vnc-browser down        # stops HTTPS, websockify, Chrome, fluxbox, Xvnc (and containers)
```

Give the user the printed HTTPS URL (`https://<tailscale-dns>:6080/` via host
Tailscale, or `https://vnc-browser.<tailnet>.ts.net/` via the container
sidecar). `up` is safe to rerun: it never restarts a healthy `Xvnc` or Chrome,
so open tabs and logins survive (`~/.local/share/vnc-browser/chrome` on
distrobox, Docker volume `vnc-browser-profile` on docker/podman; set
`PROFILE_DIR=/tmp/...` for an ephemeral profile).

Security & transport:

- `Xvnc` listens only on Unix socket `/tmp/vnc-browser/vnc.sock` inside the
  container (no TCP port, no clash with GNOME Remote Desktop or macOS Screen
  Sharing on 5900).
- `websockify` and CDP are exposed strictly on host `127.0.0.1` (`6085` and
  `9224`, distinct from `agent-chrome` on `9222`).
- **HTTPS**: uses host `tailscale serve --bg --https=6080` when the host
  Tailscale CLI is reachable (Linux or admin macOS). On non-admin macOS (where
  `Tailscale.app`'s CLI requires admin privileges), run `vnc-browser https-login`
  once (or pass `TS_AUTHKEY=...`) to authenticate a persistent userspace
  Tailscale sidecar (`vnc-browser-ts`) serving HTTPS on port `443` — future
  `vnc-browser up` calls reconnect automatically. Without Tailscale HTTPS,
  `url` falls back to `http://127.0.0.1:6085/` (a browser Secure Context on the
  local Mac). There is no VNC password: anyone on the tailnet who can reach the
  HTTPS endpoint can drive the browser; restrict with Tailscale ACLs.

## Web UI features (PiKVM-based)

- **Dynamic resize**: TigerVNC `-AcceptSetDesktopSize` resizes Chrome to fit
  desktop or mobile viewports (switchable in _System → Viewport mode_: Resize /
  Scale / 1:1).
- **Text menu**: Type text as keypresses (works when clipboard paste is blocked,
  with _Hide input text_ masking for passwords/OTPs), one-click UTF-8 clipboard
  paste (`Paste (Ctrl+V)` or `Paste directly from local clipboard`), and remote
  clipboard copy-back.
- **OSD Keyboard & Mouse**: PiKVM floating desktop/mobile OSD keyboard and
  Left/Mid/Right mouse buttons (tap, long-press to hold, middle-click to lock),
  plus a **Native Mobile Keyboard (IME / Autofill)** trigger for phone password
  managers.
- **Shortcuts menu**: Browser shortcuts (`Ctrl+L`, `Ctrl+T`, `Ctrl+W`, `Ctrl+R`,
  `Alt+←/→`, `Ctrl+A/C/V`, `F12`, etc.) without local browser interception.
- **System menu**: _View-only_ toggle (watch the agent safely), quality &
  compression sliders, client-side screenshot, and reconnect.

## Drive the browser

Use `vnc-browser ab ...` (wraps `agent-browser --cdp 9224 --session vnc`):

```bash
vnc-browser ab open https://example.com
vnc-browser ab snapshot -i
```

No `--headed` or `DISPLAY=:99` is needed — Chrome is already running headed on
`:99` and attached via CDP.

## Log in with a stored credential

Check the credential with `secret-entry status --host KEY` (see the
`secret-entry` skill; ask the user to run `secret-entry request --host KEY` in
their own terminal if missing). Then pipe it into the page so the value never
appears in arguments or output:

```bash
vnc-browser ab fill "input[type=email]" "user@example.com"
secret-entry read KEY | python3 -I -c '
import sys, json
pw = json.dumps(sys.stdin.read().rstrip("\n"))
print("""(() => { const el = document.querySelector("input[type=password]");
 Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(el, %s);
 for (const t of ["input", "change"]) el.dispatchEvent(new Event(t, {bubbles: true}));
 return "filled " + el.value.length; })()""" % pw)' | vnc-browser ab eval --stdin
vnc-browser ab find role button click --name "Anmelden"
```

Dismiss the cookie banner first (Reject all); it often covers the submit button.

## Handoff (2FA / CAPTCHA)

Drive the flow up to the prompt, give the user the HTTPS URL, then wait:

```bash
vnc-browser ab wait --url "**/dashboard" --timeout 120000
```

For pair debugging, leave the session running and `snapshot`/`screenshot`
between manual steps.

## Troubleshooting

- **Component DOWN**: run `vnc-browser logs [part]`, then `vnc-browser up`.
- **Chrome window closed**: `vnc-browser up` restarts only Chrome on the
  existing `Xvnc` display.
- **Window not maximized**: `vnc-browser maximize`.
- **Reset everything** (preserves Chrome profile & Tailscale auth):
  `vnc-browser reset`.
