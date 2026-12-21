"""Archive msgvault emails or .eml files as PDF/A-3 via headless Chrome and Typst."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email import message_from_bytes, policy
from email.headerregistry import AddressHeader
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime
from html import escape
from html.parser import HTMLParser
from pathlib import Path

import rich_click as click
from PIL import Image, ImageOps

CHROME_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
)
SKIP_CONTENT_TAGS = frozenset(
    {"script", "noscript", "iframe", "object", "embed", "applet"}
)
VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    }
)
URL_ATTRS = frozenset({"src", "srcset", "background", "poster", "data"})
CSS_URL_RE = re.compile(r"url\(\s*(['\"]?)(.*?)\1\s*\)", re.IGNORECASE)
CSS_IMPORT_RE = re.compile(r"@import\s+[^;]+;", re.IGNORECASE)
SVG_DIM_RE = re.compile(r'height="[^"]+"')
SVG_VIEWBOX_RE = re.compile(r'viewBox="([^"]+)"')
CSP_HEADER = (
    "default-src 'none'; style-src 'unsafe-inline' data:; img-src data:; "
    "font-src data:; script-src 'none'; connect-src 'none'; "
    "media-src 'none'; frame-src 'none';"
)


def is_external_url(value: str) -> bool:
    v = value.strip().lower()
    return v.startswith(("http://", "https://", "//", "ftp://"))


def sanitize_css(css: str, cid_map: dict[str, str]) -> tuple[str, bool]:
    blocked = False
    if CSS_IMPORT_RE.search(css):
        css = CSS_IMPORT_RE.sub("", css)
        blocked = True

    def replace_url(match: re.Match[str]) -> str:
        nonlocal blocked
        url = match.group(2).strip()
        if url.lower().startswith("cid:"):
            cid = url[4:].strip("<>").lower()
            if cid in cid_map:
                return f'url("{cid_map[cid]}")'
            return "none"
        if is_external_url(url):
            blocked = True
            return "none"
        return match.group(0)

    return CSS_URL_RE.sub(replace_url, css), blocked


class _HTMLSanitizer(HTMLParser):
    def __init__(self, cid_map: dict[str, str]) -> None:
        super().__init__(convert_charrefs=False)
        self.cid_map = cid_map
        self.out: list[str] = []
        self.blocked = False
        self._skip_depth = 0
        self._in_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if self._skip_depth > 0:
            if t not in VOID_TAGS:
                self._skip_depth += 1
            return
        if t in SKIP_CONTENT_TAGS:
            if t not in VOID_TAGS:
                self._skip_depth = 1
            self.blocked = True
            return
        if t == "base":
            return
        if t == "link":
            href = dict(attrs).get("href") or ""
            if is_external_url(href):
                self.blocked = True
                return
        if t == "meta":
            equiv = (dict(attrs).get("http-equiv") or "").lower()
            if equiv in {"refresh", "content-security-policy"}:
                return

        clean_attrs: list[tuple[str, str | None]] = []
        drop_img = False
        for k, v in attrs:
            kl = k.lower()
            if kl.startswith("on"):
                continue
            if v is None:
                clean_attrs.append((k, None))
                continue
            if kl == "style":
                v, style_blocked = sanitize_css(v, self.cid_map)
                self.blocked = self.blocked or style_blocked
            elif kl in URL_ATTRS:
                val = v.strip()
                if val.lower().startswith("cid:"):
                    cid = val[4:].strip("<>").lower()
                    if cid in self.cid_map:
                        v = self.cid_map[cid]
                    elif t == "img":
                        drop_img = True
                elif is_external_url(val):
                    self.blocked = True
                    if t == "img":
                        drop_img = True
                    else:
                        continue
            clean_attrs.append((k, v))

        if drop_img:
            return
        if t == "style":
            self._in_style = True
        attr_str = "".join(
            f' {k}="{escape(v, quote=True)}"' if v is not None else f" {k}"
            for k, v in clean_attrs
        )
        self.out.append(f"<{tag}{attr_str}>")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._skip_depth > 0:
            if t not in VOID_TAGS:
                self._skip_depth -= 1
            return
        if t in VOID_TAGS:
            return
        if t == "style":
            self._in_style = False
        self.out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_style:
            data, style_blocked = sanitize_css(data, self.cid_map)
            self.blocked = self.blocked or style_blocked
        self.out.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._skip_depth == 0:
            self.out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._skip_depth == 0:
            self.out.append(f"&#{name};")


def prepare_html_document(
    raw_html: str,
    cid_map: dict[str, str],
    *,
    first_page_mm: int = 165,
    page_mm: int = 240,
) -> tuple[str, bool]:
    sanitizer = _HTMLSanitizer(cid_map)
    sanitizer.feed(raw_html)
    sanitizer.close()
    cleaned = "".join(sanitizer.out)
    injected = (
        f'<meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP_HEADER}">'
        "<style>"
        f"@page {{ size: 170mm {page_mm}mm; margin: 0; }}"
        f"@page :first {{ size: 170mm {first_page_mm}mm; margin: 0; }}"
        "html, body { margin: 0; padding: 0; background: #fff; color: #1f2937; "
        'font-family: "IBM Plex Sans", -apple-system, sans-serif; '
        "font-size: 9.5pt; line-height: 1.45; overflow-wrap: anywhere; }"
        "img { max-width: 100%; height: auto; }"
        "table { max-width: 100%; }"
        "a { color: #004b6f; }"
        "</style>"
    )
    if re.search(r"<head\b[^>]*>", cleaned, re.IGNORECASE):
        doc = re.sub(
            r"(<head\b[^>]*>)", r"\1" + injected, cleaned, count=1, flags=re.IGNORECASE
        )
    elif re.search(r"<html\b[^>]*>", cleaned, re.IGNORECASE):
        doc = re.sub(
            r"(<html\b[^>]*>)",
            r"\1<head>" + injected + "</head>",
            cleaned,
            count=1,
            flags=re.IGNORECASE,
        )
    else:
        doc = (
            f"<!doctype html><html><head>{injected}</head><body>{cleaned}</body></html>"
        )
    return doc, sanitizer.blocked


def find_chrome() -> str:
    env_bin = os.environ.get("CHROME_BIN")
    if env_bin and Path(env_bin).exists():
        return env_bin
    for path in CHROME_CANDIDATES:
        if Path(path).exists():
            return path
    for name in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
    ):
        found = shutil.which(name)
        if found:
            return found
    raise click.ClickException(
        "Google Chrome / Chromium not found (set CHROME_BIN to override)."
    )


def parse_bbox_xml(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    ns = ""
    if root.tag.startswith("{"):
        ns = root.tag.split("}")[0] + "}"
    pages: list[dict] = []
    for page in root.iter(f"{ns}page"):
        words = [
            {
                "x1": round(float(w.attrib["xMin"]), 2),
                "y1": round(float(w.attrib["yMin"]), 2),
                "x2": round(float(w.attrib["xMax"]), 2),
                "y2": round(float(w.attrib["yMax"]), 2),
                "t": w.text or "",
            }
            for w in page.iter(f"{ns}word")
            if w.text
        ]
        pages.append(
            {
                "width_pt": round(float(page.attrib["width"]), 2),
                "height_pt": round(float(page.attrib["height"]), 2),
                "words": words,
            }
        )
    return pages


def crop_svg_height(
    svg_path: Path, pdf_path: Path, page_num: int, page_h_pt: float
) -> float:
    preview_prefix = svg_path.with_suffix(".crop")
    subprocess.run(
        [
            "pdftoppm",
            "-png",
            "-r",
            "72",
            "-f",
            str(page_num),
            "-l",
            str(page_num),
            str(pdf_path),
            str(preview_prefix),
        ],
        check=True,
        stderr=subprocess.DEVNULL,
    )
    pngs = sorted(svg_path.parent.glob(f"{preview_prefix.name}-*.png"))
    if not pngs:
        return page_h_pt
    with Image.open(pngs[0]) as img:
        bbox = ImageOps.invert(img.convert("L")).getbbox()
        img_h = img.height
    pngs[0].unlink(missing_ok=True)
    if not bbox or img_h <= 0:
        return min(36.0, page_h_pt)
    bottom_pt = min(page_h_pt, max(24.0, (bbox[3] / img_h) * page_h_pt + 8.0))
    if bottom_pt >= page_h_pt - 4.0:
        return page_h_pt
    svg_text = svg_path.read_text(encoding="utf-8")
    svg_text = SVG_DIM_RE.sub(f'height="{bottom_pt:.2f}pt"', svg_text, count=1)

    def update_vb(m: re.Match[str]) -> str:
        parts = m.group(1).split()
        if len(parts) == 4:
            parts[3] = f"{bottom_pt:.2f}"
        return f'viewBox="{" ".join(parts)}"'

    svg_text = SVG_VIEWBOX_RE.sub(update_vb, svg_text, count=1)
    svg_path.write_text(svg_text, encoding="utf-8")
    return round(bottom_pt, 2)


def render_html_pages(
    raw_html: str,
    cid_map: dict[str, str],
    work_dir: Path,
    prefix: str,
    *,
    first_page_mm: int = 165,
) -> tuple[list[dict], bool]:
    doc_html, blocked = prepare_html_document(
        raw_html, cid_map, first_page_mm=first_page_mm
    )
    html_path = work_dir / f"{prefix}.html"
    pdf_path = work_dir / f"{prefix}.pdf"
    profile_dir = work_dir / f"{prefix}_chrome_profile"
    html_path.write_text(doc_html, encoding="utf-8")

    chrome = find_chrome()
    subprocess.run(
        [
            chrome,
            "--headless=new",
            "--disable-gpu",
            "--no-pdf-header-footer",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-sync",
            "--metrics-recording-only",
            "--no-first-run",
            "--host-resolver-rules=MAP * ~NOTFOUND",
            f"--user-data-dir={profile_dir}",
            f"--print-to-pdf={pdf_path}",
            html_path.as_uri(),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    shutil.rmtree(profile_dir, ignore_errors=True)

    bbox_res = subprocess.run(
        ["pdftotext", "-bbox", str(pdf_path), "-"],
        check=True,
        capture_output=True,
        text=True,
    )
    pages = parse_bbox_xml(bbox_res.stdout)
    total = len(pages)
    for idx, page in enumerate(pages, start=1):
        svg_name = f"{prefix}-p{idx}.svg"
        svg_path = work_dir / svg_name
        subprocess.run(
            [
                "pdftocairo",
                "-svg",
                "-f",
                str(idx),
                "-l",
                str(idx),
                str(pdf_path),
                str(svg_path),
            ],
            check=True,
            stderr=subprocess.DEVNULL,
        )
        if idx == total:
            cropped_h = crop_svg_height(svg_path, pdf_path, idx, page["height_pt"])
            page["height_pt"] = cropped_h
            page["words"] = [w for w in page["words"] if w["y1"] <= cropped_h]
        page["svg"] = svg_name
    return pages, blocked


def parse_plain_text(text: str) -> list[dict]:
    if not text:
        return []
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    sig_idx = next((i for i, line in enumerate(lines) if line == "-- "), None)
    sig_lines = lines[sig_idx:] if sig_idx is not None else []
    body_lines = lines[:sig_idx] if sig_idx is not None else lines

    blocks: list[dict] = []
    buf: list[str] = []
    buf_kind: str | None = None
    buf_depth = 0

    def flush() -> None:
        nonlocal buf, buf_kind, buf_depth
        content = "\n".join(buf).strip()
        if content:
            blk: dict = {"type": buf_kind or "paragraph", "text": content}
            if buf_kind == "quote":
                blk["depth"] = buf_depth
            blocks.append(blk)
        buf = []
        buf_kind = None
        buf_depth = 0

    for line in body_lines:
        stripped = line.lstrip()
        if stripped.startswith(">"):
            depth = 0
            rest = stripped
            while rest.startswith(">"):
                depth += 1
                rest = rest[1:].lstrip(" ")
            if buf_kind != "quote" or buf_depth != depth:
                flush()
                buf_kind = "quote"
                buf_depth = depth
            buf.append(rest)
        elif not stripped:
            flush()
        else:
            if buf_kind != "paragraph":
                flush()
                buf_kind = "paragraph"
            buf.append(line)
    flush()

    sig_text = "\n".join(sig_lines).strip()
    if sig_text:
        blocks.append({"type": "signature", "text": sig_text})
    return blocks


def extract_eml_details(eml_bytes: bytes) -> dict:
    msg: EmailMessage = message_from_bytes(eml_bytes, policy=policy.default)  # type: ignore[assignment]
    cid_map: dict[str, str] = {}
    body_text_parts: list[str] = []
    body_html_parts: list[str] = []
    attachments: list[dict] = []

    for part in msg.walk():
        if part.is_multipart():
            continue
        cid = part.get("Content-ID")
        ctype = part.get_content_type()
        disp = (part.get_content_disposition() or "").lower()
        raw_payload = part.get_payload(decode=True)
        payload = raw_payload if isinstance(raw_payload, bytes) else b""
        if cid:
            clean_cid = cid.strip().strip("<>").lower()
            b64 = base64.b64encode(payload).decode("ascii")
            cid_map[clean_cid] = f"data:{ctype};base64,{b64}"
        filename = part.get_filename()
        if disp == "attachment" or (filename and not cid):
            attachments.append(
                {
                    "filename": filename or "attachment",
                    "mime_type": ctype,
                    "size": len(payload),
                    "content_hash": hashlib.sha256(payload).hexdigest(),
                }
            )
            continue
        if disp != "inline" or ctype in {"text/plain", "text/html"}:
            if ctype == "text/plain" and not filename:
                body_text_parts.append(part.get_content())
            elif ctype == "text/html" and not filename:
                body_html_parts.append(part.get_content())

    def parse_addr_header(name: str) -> list[dict[str, str]]:
        hdr = msg.get(name)
        if not hdr:
            return []
        if isinstance(hdr, AddressHeader):
            return [
                {"name": a.display_name or "", "email": a.addr_spec}
                for a in hdr.addresses
            ]
        return [{"name": n, "email": e} for n, e in getaddresses([str(hdr)]) if n or e]

    sent_at = None
    if msg.get("Date"):
        try:
            sent_at = parsedate_to_datetime(str(msg["Date"])).isoformat()
        except (TypeError, ValueError):
            sent_at = str(msg["Date"])

    return {
        "subject": str(msg.get("Subject", "")),
        "from": parse_addr_header("From"),
        "to": parse_addr_header("To"),
        "cc": parse_addr_header("Cc"),
        "bcc": parse_addr_header("Bcc"),
        "reply_to": parse_addr_header("Reply-To"),
        "sent_at": sent_at,
        "rfc822_message_id": str(msg.get("Message-ID", "")).strip(),
        "body_text": "\n".join(body_text_parts).strip(),
        "body_html": "\n".join(body_html_parts).strip(),
        "attachments": attachments,
        "cid_map": cid_map,
    }


def normalize_addresses(raw: list[dict] | None) -> list[dict[str, str]]:
    if not raw:
        return []
    return [
        {
            "name": a.get("name") or a.get("Name") or "",
            "email": a.get("email") or a.get("Email") or "",
        }
        for a in raw
    ]


def format_auth_summary(sender_auth: dict | None) -> str | None:
    if not sender_auth:
        return None
    parts = [
        f"{k.upper()}: {sender_auth[k]}"
        for k in ("spf", "dkim", "dmarc")
        if sender_auth.get(k)
    ]
    return " · ".join(parts) if parts else None


def slugify(text: str, max_len: int = 48) -> str:
    norm = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", norm).strip("-").lower()
    return slug[:max_len].rstrip("-") or "mail"


def default_filename(msg: dict, *, is_thread: bool = False) -> str:
    sent = (msg.get("sent_at") or "")[:10]
    date_part = (
        sent
        if re.match(r"^\d{4}-\d{2}-\d{2}$", sent)
        else datetime.now().strftime("%Y-%m-%d")
    )
    senders = msg.get("from") or []
    sender_label = (
        (senders[0].get("name") or senders[0].get("email") or "sender")
        if senders
        else "sender"
    )
    subject = msg.get("subject") or "no-subject"
    suffix = "-thread" if is_thread else ""
    return f"{date_part}_{slugify(sender_label, 24)}_{slugify(subject, 48)}{suffix}.pdf"


def parse_unix_timestamp(iso_str: str | None) -> int | None:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return int(dt.timestamp())
    except ValueError:
        return None


def run_msgvault_json(*args: str) -> dict:
    res = subprocess.run(
        ["msgvault", *args, "--json"], check=True, capture_output=True, text=True
    )
    return json.loads(res.stdout)


def export_msgvault_eml(message_id: str | int) -> bytes | None:
    res = subprocess.run(
        ["msgvault", "export", "eml", str(message_id), "-o", "-"],
        check=False,
        capture_output=True,
    )
    return res.stdout if res.returncode == 0 and res.stdout else None


def build_message_entry(
    raw_msg: dict,
    eml_bytes: bytes | None,
    work_dir: Path,
    idx: int,
    *,
    body_mode: str,
    is_thread: bool,
) -> tuple[dict, bool]:
    eml_info = extract_eml_details(eml_bytes) if eml_bytes else {}
    cid_map: dict[str, str] = eml_info.get("cid_map", {})
    body_html = raw_msg.get("body_html") or eml_info.get("body_html") or ""
    body_text = raw_msg.get("body_text") or eml_info.get("body_text") or ""

    use_html = body_mode == "html" or (body_mode == "auto" and bool(body_html.strip()))
    html_pages: list[dict] = []
    text_blocks: list[dict] = []
    trackers_blocked = False

    if use_html and body_html.strip():
        html_pages, trackers_blocked = render_html_pages(
            body_html,
            cid_map,
            work_dir,
            f"msg-{idx}",
            first_page_mm=155 if is_thread else 165,
        )
    else:
        text_blocks = parse_plain_text(body_text)

    entry = {
        "id": raw_msg.get("id"),
        "subject": raw_msg.get("subject") or eml_info.get("subject") or "",
        "from": normalize_addresses(raw_msg.get("from")) or eml_info.get("from", []),
        "to": normalize_addresses(raw_msg.get("to")) or eml_info.get("to", []),
        "cc": normalize_addresses(raw_msg.get("cc")) or eml_info.get("cc", []),
        "bcc": normalize_addresses(raw_msg.get("bcc")) or eml_info.get("bcc", []),
        "reply_to": eml_info.get("reply_to", []),
        "sent_at": raw_msg.get("sent_at") or eml_info.get("sent_at"),
        "rfc822_message_id": raw_msg.get("rfc822_message_id")
        or eml_info.get("rfc822_message_id"),
        "labels": raw_msg.get("labels") or [],
        "auth_summary": format_auth_summary(raw_msg.get("sender_auth")),
        "attachments": raw_msg.get("attachments") or eml_info.get("attachments", []),
        "html_pages": html_pages,
        "text_blocks": text_blocks,
    }
    return entry, trackers_blocked


@click.command()
@click.argument("message_id", required=False)
@click.option(
    "--eml",
    "eml_file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Convert a standalone .eml file instead of querying msgvault.",
)
@click.option(
    "-o",
    "--output",
    type=click.Path(path_type=Path),
    help="Output PDF path or directory.",
)
@click.option(
    "--thread",
    is_flag=True,
    help="Archive the entire chronological thread containing MESSAGE_ID.",
)
@click.option(
    "--profile",
    type=click.Choice(["archive", "print"]),
    default="archive",
    show_default=True,
)
@click.option(
    "--lang", type=click.Choice(["de", "en"]), default="de", show_default=True
)
@click.option(
    "--body",
    "body_mode",
    type=click.Choice(["auto", "html", "text"]),
    default="auto",
    show_default=True,
)
@click.option(
    "--embed",
    type=click.Choice(["eml", "all", "none"]),
    default=None,
    help="Files embedded into PDF/A-3 (default: eml for archive, none for print).",
)
@click.option(
    "--standard",
    type=click.Choice(["a-3b", "a-3u", "a-3a", "a-2b"]),
    default="a-3b",
    show_default=True,
)
@click.option(
    "--extract-attachments",
    type=click.Path(file_okay=False, path_type=Path),
    help="Also export message attachments into this directory.",
)
@click.option(
    "--strip-quoted/--no-strip-quoted",
    default=None,
    help="Strip quoted reply history (default: on for --thread, off otherwise).",
)
@click.option(
    "--json", "as_json", is_flag=True, help="Print JSON metadata summary to stdout."
)
@click.option(
    "--open", "open_pdf", is_flag=True, help="Open the resulting PDF after compilation."
)
def main(
    message_id: str | None,
    eml_file: Path | None,
    output: Path | None,
    thread: bool,
    profile: str,
    lang: str,
    body_mode: str,
    embed: str | None,
    standard: str,
    extract_attachments: Path | None,
    strip_quoted: bool | None,
    as_json: bool,
    open_pdf: bool,
) -> None:
    """Export a msgvault email/thread or .eml file to an archival PDF/A-3 document."""
    if not message_id and not eml_file:
        raise click.UsageError("Provide MESSAGE_ID or --eml PATH.")
    if embed is None:
        embed = "none" if (profile == "print" or standard == "a-2b") else "eml"
    if standard == "a-2b" and embed != "none":
        raise click.UsageError(
            "--standard a-2b does not support embedded files; use a-3b/a-3u/a-3a or --embed none."
        )
    if strip_quoted is None:
        strip_quoted = thread

    raw_items: list[tuple[dict, bytes | None]] = []
    if eml_file:
        eml_bytes = eml_file.read_bytes()
        raw_items.append((extract_eml_details(eml_bytes), eml_bytes))
    else:
        assert message_id is not None
        ids: list[str]
        if thread:
            page = run_msgvault_json("thread", "show", message_id, "--limit", "500")
            ids = [str(m["id"]) for m in page.get("messages", [])] or [message_id]
        else:
            ids = [message_id]
        show_flags = ["--strip-quoted"] if strip_quoted else []
        for mid in ids:
            msg = run_msgvault_json("show", mid, *show_flags)
            raw_items.append((msg, export_msgvault_eml(mid)))

    with tempfile.TemporaryDirectory(prefix="msgvault-pdf-") as tmp:
        work_dir = Path(tmp)
        messages: list[dict] = []
        embedded_files: list[dict] = []
        any_trackers_blocked = False
        participants: list[str] = []
        seen_participants: set[str] = set()
        extracted_paths: list[str] = []

        for idx, (raw_msg, eml_bytes) in enumerate(raw_items, start=1):
            entry, blocked = build_message_entry(
                raw_msg,
                eml_bytes,
                work_dir,
                idx,
                body_mode=body_mode,
                is_thread=thread and len(raw_items) > 1,
            )
            messages.append(entry)
            any_trackers_blocked = any_trackers_blocked or blocked

            for addr in entry["from"] + entry["to"] + entry["cc"]:
                label = addr["email"] or addr["name"]
                if label and label.lower() not in seen_participants:
                    seen_participants.add(label.lower())
                    participants.append(
                        f"{addr['name']} <{addr['email']}>"
                        if addr["name"] and addr["email"]
                        else label
                    )

            if eml_bytes and embed in {"eml", "all"}:
                eml_name = (
                    f"{idx:02d}-msg-{entry['id'] or idx}.eml"
                    if len(raw_items) > 1
                    else (eml_file.name if eml_file else f"msg-{entry['id'] or 1}.eml")
                )
                eml_rel = f"embed-{idx}.eml"
                (work_dir / eml_rel).write_bytes(eml_bytes)
                embedded_files.append(
                    {
                        "name": eml_name,
                        "path": eml_rel,
                        "mime_type": "message/rfc822",
                        "relationship": "source",
                        "description": "Original RFC 5322 email",
                        "sha256": hashlib.sha256(eml_bytes).hexdigest(),
                    }
                )

            if not eml_file and entry["id"] and (embed == "all" or extract_attachments):
                att_dir = extract_attachments or (work_dir / f"att-{idx}")
                att_dir.mkdir(parents=True, exist_ok=True)
                if entry["attachments"]:
                    before = set(att_dir.iterdir())
                    subprocess.run(
                        [
                            "msgvault",
                            "export",
                            "attachments",
                            str(entry["id"]),
                            "-o",
                            str(att_dir),
                        ],
                        check=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    new_files = sorted(set(att_dir.iterdir()) - before)
                    for nf in new_files:
                        if extract_attachments:
                            extracted_paths.append(str(nf))
                        if embed == "all":
                            rel = f"att-{idx}-{nf.name}"
                            shutil.copy2(nf, work_dir / rel)
                            embedded_files.append(
                                {
                                    "name": nf.name,
                                    "path": rel,
                                    "mime_type": "application/octet-stream",
                                    "relationship": "supplement",
                                    "description": f"Email attachment: {nf.name}",
                                    "sha256": hashlib.sha256(
                                        nf.read_bytes()
                                    ).hexdigest(),
                                }
                            )

        primary = messages[0]
        fname = default_filename(primary, is_thread=thread and len(messages) > 1)
        if output is None:
            out_path = Path.cwd() / fname
        elif output.is_dir() or str(output).endswith("/"):
            output.mkdir(parents=True, exist_ok=True)
            out_path = output / fname
        else:
            output.parent.mkdir(parents=True, exist_ok=True)
            out_path = output

        archived_at = datetime.now().astimezone().isoformat(timespec="seconds")
        payload = {
            "lang": lang,
            "profile": profile,
            "is_thread": thread and len(messages) > 1,
            "archived_at": archived_at,
            "trackers_blocked": any_trackers_blocked,
            "participants": participants,
            "messages": messages,
            "embedded_files": embedded_files,
        }
        (work_dir / "mail.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
        (work_dir / "main.typ").write_text(
            '#import "@local/mail:1.0.0": mail-archive\n'
            '#mail-archive(json("mail.json"), load: p => read(p, encoding: none))\n',
            encoding="utf-8",
        )

        cmd = ["typst", "compile", "--pdf-standard", standard, "--root", str(work_dir)]
        ts = parse_unix_timestamp(primary.get("sent_at"))
        if ts is not None:
            cmd.extend(["--creation-timestamp", str(ts)])
        cmd.extend([str(work_dir / "main.typ"), str(out_path)])
        subprocess.run(cmd, check=True)

    summary = {
        "output": str(out_path.resolve()),
        "sha256": hashlib.sha256(out_path.read_bytes()).hexdigest(),
        "pdf_standard": standard,
        "profile": profile,
        "lang": lang,
        "message_count": len(messages),
        "subject": primary["subject"],
        "from": primary["from"],
        "sent_at": primary["sent_at"],
        "trackers_blocked": any_trackers_blocked,
        "embedded_files": [f["name"] for f in embedded_files],
        "extracted_attachments": extracted_paths,
    }
    if as_json:
        click.echo(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        click.echo(str(out_path))
    if open_pdf:
        subprocess.run(["open", str(out_path)], check=False)


if __name__ == "__main__":
    main()
