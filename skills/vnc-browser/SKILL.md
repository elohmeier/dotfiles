---
name: vnc-browser
description: Share a headed agent-browser session over noVNC so a human can watch or take over mid-flow. Use when the user wants to remote-control a browser the agent is driving (2FA handoff, CAPTCHA, pair debugging, observing automation live), needs noVNC/VNC/web-based browser sharing, asks to "share my browser session", "let me take over", "watch the agent", sets up Tailscale-scoped browser handoff, or when headless Chrome is stuck on a bot check ("Security Check", "Verifying your connection") or `--headed` fails with "Missing X server or $DISPLAY". Builds on the agent-browser skill — that one covers the actual browser commands.
allowed-tools: Bash(vnc-browser:*), Bash(agent-browser:*), Bash(secret-entry status:*), Bash(tailscale:*), Bash(ss:*)
---

# vnc-browser

`vnc-browser` (on PATH via the dotfiles) runs Xvfb `:99` + fluxbox + x11vnc +
noVNC in a Fedora distrobox. The host drives Chrome on that display with
`DISPLAY=:99 agent-browser …`; a human watches or takes over in any browser.
agent-browser uses CDP, not OS input, so both can act at once.

Load the `agent-browser` skill for `snapshot`/`click`/`fill`. This skill
covers the shared display, logins, and browsing preferences.

## Browsing preferences

- **Cookies: no consent.** Dismiss consent banners with "Reject all" /
  "Alle ablehnen" / "Nur notwendige". Never accept optional cookies or tick
  marketing, measurement, preference, or social-media purposes.
- Decline Chrome's "Save password?" bubble ("Never"); credentials live in
  `secret-entry`.

## Start

```bash
vnc-browser up       # creates the distrobox on first use, starts what's missing, verifies, prints URL
vnc-browser status   # per-component up/DOWN, exit 1 if anything is down
vnc-browser url      # noVNC URL only
vnc-browser down     # closes the vnc session's Chrome and stops the stack
```

Give the user the printed URL
(`http://<tailscale-ip>:6080/vnc.html?autoconnect=1&resize=scale`).
`up` is safe to rerun: it never restarts a healthy Xvfb, so Chrome and its
logins survive. It fails with log tails (`/tmp/vnc-browser/*.log`) instead of
printing a dead URL.

x11vnc listens only on the Unix socket `/tmp/vnc-browser/vnc.sock` — no TCP
port, so GNOME Remote Desktop on 5900 can never be proxied by mistake.
websockify binds the `tailscale0` IPv4 (fallback `127.0.0.1`; override with
`BIND_IP`). There is no VNC password: anyone on the tailnet who can reach
port 6080 can drive the browser; restrict with Tailscale ACLs.

## Drive the browser

Use a shell function — `A="agent-browser …"; $A` breaks in zsh:

```bash
A() { DISPLAY=:99 agent-browser --session vnc "$@"; }
A --headed open https://example.com
A snapshot -i
```

Only the first command of a session needs `--headed`. For logins that should
survive a browser restart, add `--session-name <site>` to that first `open`.

## Log in with a stored credential

Check the credential with `secret-entry status --host KEY` (see the
`secret-entry` skill; ask the user to run `secret-entry request --host KEY` in
their own terminal if missing). Then pipe it into the page so the value never
appears in arguments or output:

```bash
A fill "input[type=email]" "user@example.com"
secret-entry read KEY | python3 -I -c '
import sys, json
pw = json.dumps(sys.stdin.read().rstrip("\n"))
print("""(() => { const el = document.querySelector("input[type=password]");
 Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(el, %s);
 for (const t of ["input", "change"]) el.dispatchEvent(new Event(t, {bubbles: true}));
 return "filled " + el.value.length; })()""" % pw)' | A eval --stdin
A find role button click --name "Anmelden"
```

Dismiss the cookie banner first (Reject all); it often covers the submit
button.

## Handoff (2FA / CAPTCHA)

Drive the flow up to the prompt, give the user the URL, then wait:

```bash
A wait --url "**/dashboard" --timeout 120000
```

For pair debugging, leave the session running and `snapshot`/`screenshot`
between manual steps.

## Troubleshooting

- **Component DOWN**: read `/tmp/vnc-browser/<part>.log`, then `vnc-browser up`.
- **Chrome window gone**: Xvfb was restarted (kills all X clients).
  `A close`, then `A --headed open <url>`.
- **Window not maximized**:
  `distrobox enter vnc-browser -- env DISPLAY=:99 wmctrl -r chrome -b add,maximized_vert,maximized_horz`
- **Reset everything**: `vnc-browser down && distrobox rm --force vnc-browser`.
