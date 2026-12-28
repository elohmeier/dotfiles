"""Archive msgvault emails or .eml files as PDF/A-3 via headless Chrome and Typst."""

from __future__ import annotations

import base64
import hashlib
import io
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
SOFFICE_CANDIDATES = (
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    "/opt/homebrew/bin/soffice",
)
OFFICE_EXTS = frozenset(
    {".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".odt", ".ods", ".odp", ".rtf"}
)
OFFICE_MIMES = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/msword",
        "application/vnd.ms-excel",
        "application/vnd.ms-powerpoint",
        "application/vnd.oasis.opendocument.text",
        "application/vnd.oasis.opendocument.spreadsheet",
        "application/vnd.oasis.opendocument.presentation",
        "application/rtf",
        "text/rtf",
    }
)
IMAGE_EXTS = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic"}
)
TEXT_EXTS = frozenset(
    {
        ".txt",
        ".md",
        ".csv",
        ".tsv",
        ".json",
        ".yaml",
        ".yml",
        ".xml",
        ".log",
        ".ini",
        ".toml",
        ".conf",
        ".diff",
        ".patch",
        ".py",
        ".sh",
        ".sql",
        ".ics",
        ".vcf",
    }
)
SVG_MAX_BYTES = 1_500_000
TEXT_PREVIEW_MAX_CHARS = 16_000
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
CSS_AT_PAGE_RE = re.compile(r"@page\b[^{]*\{[^{}]*\}", re.IGNORECASE | re.DOTALL)
CSS_PAGE_PROP_RE = re.compile(r"(?<![-\w])page\s*:\s*[^;}]+;?", re.IGNORECASE)
SVG_DIM_RE = re.compile(r'height="[^"]+"')
SVG_VIEWBOX_RE = re.compile(r'viewBox="([^"]+)"')
RICH_HTML_TAGS = frozenset(
    {
        "img",
        "svg",
        "table",
        "ul",
        "ol",
        "li",
        "a",
        "b",
        "strong",
        "i",
        "em",
        "u",
        "s",
        "strike",
        "del",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "blockquote",
        "pre",
        "code",
        "hr",
        "figure",
        "canvas",
    }
)
RICH_STYLE_RE = re.compile(
    r"(?:background(?:-color|-image)?|border|font-weight\s*:\s*(?:bold|[6-9]00)|"
    r"font-style\s*:\s*italic|text-decoration\s*:\s*underline|"
    r"(?<![-\w])color\s*:\s*(?!windowtext\b|inherit\b|initial\b|black\b|#000\b|#000000\b))",
    re.IGNORECASE,
)
AUTH_RESULT_RE = re.compile(r"\b(spf|dkim|dmarc)\s*=\s*([a-z0-9_-]+)", re.IGNORECASE)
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
    css = CSS_AT_PAGE_RE.sub("", css)
    css = CSS_PAGE_PROP_RE.sub("", css)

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


class _SimpleHTMLCheck(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rich = False
        self._in_body = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "body":
            self._in_body = True
            return
        if not self._in_body:
            return
        if t in RICH_HTML_TAGS:
            self.rich = True
            return
        for k, v in attrs:
            if k.lower() == "style" and v and RICH_STYLE_RE.search(v):
                self.rich = True
                return


def is_simple_html(raw_html: str) -> bool:
    checker = _SimpleHTMLCheck()
    checker.feed(raw_html)
    checker.close()
    return not checker.rich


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
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            equiv = attr_map.get("http-equiv", "").lower()
            if (
                equiv in {"refresh", "content-security-policy", "content-type"}
                or "charset" in attr_map
            ):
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
    head_prefix = (
        f'<meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP_HEADER}">'
        "<style>"
        "html, body { background: #fff; color: #1f2937; "
        'font-family: "IBM Plex Sans", -apple-system, sans-serif; '
        "font-size: 9.5pt; line-height: 1.45; overflow-wrap: anywhere; }"
        "a { color: #004b6f; }"
        "</style>"
    )
    head_override = (
        "<style>"
        f"@page {{ size: 170mm {page_mm}mm; margin: 0 !important; }}"
        f"@page :first {{ size: 170mm {first_page_mm}mm; margin: 0 !important; }}"
        "html, body { margin: 0 !important; padding: 0 !important; }"
        "img { max-width: 100%; height: auto; }"
        "table { max-width: 100%; }"
        "</style>"
    )
    if re.search(r"<head\b[^>]*>", cleaned, re.IGNORECASE):
        doc = re.sub(
            r"(<head\b[^>]*>)",
            r"\1" + head_prefix,
            cleaned,
            count=1,
            flags=re.IGNORECASE,
        )
        if re.search(r"</head>", doc, re.IGNORECASE):
            doc = re.sub(
                r"(</head>)",
                head_override + r"\1",
                doc,
                count=1,
                flags=re.IGNORECASE,
            )
        else:
            doc += head_override
    elif re.search(r"<html\b[^>]*>", cleaned, re.IGNORECASE):
        doc = re.sub(
            r"(<html\b[^>]*>)",
            r"\1<head>" + head_prefix + head_override + "</head>",
            cleaned,
            count=1,
            flags=re.IGNORECASE,
        )
    else:
        doc = (
            f"<!doctype html><html><head>{head_prefix}{head_override}</head>"
            f"<body>{cleaned}</body></html>"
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


def find_soffice() -> str | None:
    env_bin = os.environ.get("SOFFICE_BIN")
    if env_bin and Path(env_bin).exists():
        return env_bin
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    for path in SOFFICE_CANDIDATES:
        if Path(path).exists():
            return path
    return None


def render_pdf_attachment(
    pdf_path: Path, work_dir: Path, prefix: str, max_pages: int
) -> dict | None:
    bbox_res = subprocess.run(
        ["pdftotext", "-bbox-layout", str(pdf_path), "-"],
        check=True,
        capture_output=True,
        text=True,
    )
    pages = parse_bbox_xml(bbox_res.stdout)
    total = len(pages)
    if total == 0:
        return None
    limit = total if max_pages <= 0 else min(total, max_pages)
    rendered: list[dict] = []
    for idx in range(1, limit + 1):
        pg = pages[idx - 1]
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
        file_name = svg_name
        fmt = "svg"
        if svg_path.stat().st_size > SVG_MAX_BYTES:
            svg_path.unlink(missing_ok=True)
            jpg_prefix = work_dir / f"{prefix}-p{idx}"
            subprocess.run(
                [
                    "pdftoppm",
                    "-jpeg",
                    "-r",
                    "180",
                    "-f",
                    str(idx),
                    "-l",
                    str(idx),
                    "-singlefile",
                    str(pdf_path),
                    str(jpg_prefix),
                ],
                check=True,
                stderr=subprocess.DEVNULL,
            )
            file_name = f"{prefix}-p{idx}.jpg"
            fmt = "jpg"
        rendered.append(
            {
                "file": file_name,
                "format": fmt,
                "width_pt": pg["width_pt"],
                "height_pt": pg["height_pt"],
                "lines": pg["lines"],
            }
        )
    return {
        "kind": "pages",
        "total_pages": total,
        "truncated": total > limit,
        "pages": rendered,
    }


def render_attachment(
    payload: bytes,
    filename: str,
    mime_type: str,
    work_dir: Path,
    prefix: str,
    *,
    max_pages: int,
) -> dict | None:
    if not payload:
        return None
    ext = Path(filename).suffix.lower()
    mime = (mime_type or "").lower()

    try:
        if mime == "application/pdf" or ext == ".pdf":
            pdf_path = work_dir / f"{prefix}-src.pdf"
            pdf_path.write_bytes(payload)
            return render_pdf_attachment(pdf_path, work_dir, prefix, max_pages)

        if mime in OFFICE_MIMES or ext in OFFICE_EXTS:
            soffice = find_soffice()
            if not soffice:
                return None
            conv_dir = work_dir / f"{prefix}-conv"
            profile_dir = work_dir / f"{prefix}-lo"
            conv_dir.mkdir(parents=True, exist_ok=True)
            src_path = conv_dir / f"source{ext or '.bin'}"
            src_path.write_bytes(payload)
            subprocess.run(
                [
                    soffice,
                    "--headless",
                    "--nologo",
                    "--nodefault",
                    "--norestore",
                    "--nolockcheck",
                    f"-env:UserInstallation={profile_dir.as_uri()}",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(conv_dir),
                    str(src_path),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            shutil.rmtree(profile_dir, ignore_errors=True)
            pdf_path = conv_dir / "source.pdf"
            if not pdf_path.exists():
                return None
            return render_pdf_attachment(pdf_path, work_dir, prefix, max_pages)

        if (mime.startswith("image/") and mime != "image/svg+xml") or ext in IMAGE_EXTS:
            with Image.open(io.BytesIO(payload)) as raw_img:
                img = ImageOps.exif_transpose(raw_img)
                if img.mode in {"RGBA", "LA"} or (
                    img.mode == "P" and "transparency" in img.info
                ):
                    out_name = f"{prefix}.png"
                    fmt = "png"
                    img.convert("RGBA").save(work_dir / out_name, format="PNG")
                else:
                    out_name = f"{prefix}.jpg"
                    fmt = "jpg"
                    img.convert("RGB").save(
                        work_dir / out_name, format="JPEG", quality=88
                    )
                return {
                    "kind": "image",
                    "file": out_name,
                    "format": fmt,
                    "width_px": img.width,
                    "height_px": img.height,
                }

        if (mime.startswith("text/") and mime != "text/html") or ext in TEXT_EXTS:
            text = payload.decode("utf-8", errors="replace").replace("\r\n", "\n")
            truncated = len(text) > TEXT_PREVIEW_MAX_CHARS
            if truncated:
                text = text[:TEXT_PREVIEW_MAX_CHARS].rstrip()
            return {"kind": "text", "text": text, "truncated": truncated}
    except (subprocess.CalledProcessError, OSError):
        return None
    return None


def parse_bbox_xml(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    ns = ""
    if root.tag.startswith("{"):
        ns = root.tag.split("}")[0] + "}"
    pages: list[dict] = []
    for page in root.iter(f"{ns}page"):
        lines: list[dict] = []
        for line in page.iter(f"{ns}line"):
            words = [w.text for w in line.iter(f"{ns}word") if w.text]
            if not words:
                continue
            lines.append(
                {
                    "x1": round(float(line.attrib["xMin"]), 2),
                    "y1": round(float(line.attrib["yMin"]), 2),
                    "x2": round(float(line.attrib["xMax"]), 2),
                    "y2": round(float(line.attrib["yMax"]), 2),
                    "t": " ".join(words),
                }
            )
        pages.append(
            {
                "width_pt": round(float(page.attrib["width"]), 2),
                "height_pt": round(float(page.attrib["height"]), 2),
                "lines": lines,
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
        ["pdftotext", "-bbox-layout", str(pdf_path), "-"],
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
            page["lines"] = [ln for ln in page["lines"] if ln["y1"] <= cropped_h]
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


def parse_auth_headers(headers: list[str]) -> dict[str, str]:
    auth: dict[str, str] = {}
    for hdr in headers:
        for mech, result in AUTH_RESULT_RE.findall(hdr):
            key = mech.lower()
            val = result.lower()
            if auth.get(key) != "pass":
                auth[key] = val
    return auth


def extract_eml_details(eml_bytes: bytes) -> dict:
    msg: EmailMessage = message_from_bytes(eml_bytes, policy=policy.default)  # type: ignore[assignment]
    cid_map: dict[str, str] = {}
    body_text_parts: list[str] = []
    body_html_parts: list[str] = []
    attachments: list[dict] = []
    attachment_payloads: dict[str, bytes] = {}
    attachment_payloads_by_name: dict[str, bytes] = {}

    for part in msg.walk():
        if part.is_multipart():
            continue
        cid = part.get("Content-ID")
        ctype = part.get_content_type()
        disp = (part.get_content_disposition() or "").lower()
        raw_payload = part.get_payload(decode=True)
        payload = raw_payload if isinstance(raw_payload, bytes) else b""
        if cid and payload:
            clean_cid = cid.strip().strip("<>").lower()
            b64 = base64.b64encode(payload).decode("ascii")
            cid_map[clean_cid] = f"data:{ctype};base64,{b64}"
        filename = part.get_filename()
        if disp == "attachment" or (filename and not cid):
            digest = hashlib.sha256(payload).hexdigest()
            fname = filename or "attachment"
            attachments.append(
                {
                    "filename": fname,
                    "mime_type": ctype,
                    "size": len(payload),
                    "content_hash": digest,
                }
            )
            attachment_payloads[digest] = payload
            attachment_payloads_by_name[fname] = payload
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
        "rfc822_message_id": str(msg.get("Message-ID", "")).strip().strip("<>"),
        "sender_auth": parse_auth_headers(
            [str(h) for h in msg.get_all("Authentication-Results", [])]
        ),
        "body_text": "\n".join(body_text_parts).strip(),
        "body_html": "\n".join(body_html_parts).strip(),
        "attachments": attachments,
        "attachment_payloads": attachment_payloads,
        "attachment_payloads_by_name": attachment_payloads_by_name,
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
    if len(slug) > max_len:
        cut = slug[:max_len]
        if "-" in cut and cut.rfind("-") >= max_len // 2:
            cut = cut[: cut.rfind("-")]
        slug = cut.rstrip("-")
    return slug or "mail"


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
    return f"{date_part}_{slugify(sender_label, 32)}_{slugify(subject, 48)}{suffix}.pdf"


def normalize_sent_at(iso_str: str | None) -> str | None:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str)
    except ValueError:
        return iso_str
    if dt.tzinfo is not None:
        dt = dt.astimezone()
    return dt.isoformat(timespec="seconds")


def estimate_first_page_mm(entry: dict, *, is_thread: bool) -> int:
    rows = 1  # Date
    for key in ("from", "to", "cc", "bcc", "reply_to"):
        addrs = entry.get(key) or []
        if addrs:
            chars = sum(len(a["name"]) + len(a["email"]) + 5 for a in addrs)
            rows += max(1, (chars + 69) // 70)
    for key in ("rfc822_message_id", "id", "labels", "auth_summary"):
        if entry.get(key):
            rows += 1
    subject_lines = max(1, (len(entry.get("subject") or "") + 59) // 60)
    card_mm = 16 + subject_lines * 6 + rows * 5
    banner_mm = 30 if is_thread else 0
    return max(110, min(195, 240 - card_mm - banner_mm))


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
    inline_attachments: bool,
    max_attachment_pages: int,
    att_counter: list[int],
) -> tuple[dict, bool, list[str]]:
    eml_info = extract_eml_details(eml_bytes) if eml_bytes else {}
    cid_map: dict[str, str] = eml_info.get("cid_map", {})
    body_html = raw_msg.get("body_html") or eml_info.get("body_html") or ""
    body_text = raw_msg.get("body_text") or eml_info.get("body_text") or ""

    raw_atts = raw_msg.get("attachments") or eml_info.get("attachments", [])
    payloads_by_hash: dict[str, bytes] = eml_info.get("attachment_payloads", {})
    payloads_by_name: dict[str, bytes] = eml_info.get("attachment_payloads_by_name", {})
    attachments: list[dict] = []
    rendered_names: list[str] = []
    for raw_att in raw_atts:
        att = dict(raw_att)
        if inline_attachments:
            payload = payloads_by_hash.get(
                att.get("content_hash", "")
            ) or payloads_by_name.get(att.get("filename", ""))
            if payload:
                att_counter[0] += 1
                anchor = f"att-{att_counter[0]}"
                rendered = render_attachment(
                    payload,
                    att.get("filename", "attachment"),
                    att.get("mime_type", ""),
                    work_dir,
                    anchor,
                    max_pages=max_attachment_pages,
                )
                if rendered:
                    att["anchor"] = anchor
                    att["render"] = rendered
                    rendered_names.append(att.get("filename", anchor))
                else:
                    att_counter[0] -= 1
        attachments.append(att)

    rfc822_mid = (
        (raw_msg.get("rfc822_message_id") or eml_info.get("rfc822_message_id") or "")
        .strip()
        .strip("<>")
    )
    entry = {
        "id": raw_msg.get("id"),
        "subject": raw_msg.get("subject") or eml_info.get("subject") or "",
        "from": normalize_addresses(raw_msg.get("from")) or eml_info.get("from", []),
        "to": normalize_addresses(raw_msg.get("to")) or eml_info.get("to", []),
        "cc": normalize_addresses(raw_msg.get("cc")) or eml_info.get("cc", []),
        "bcc": normalize_addresses(raw_msg.get("bcc")) or eml_info.get("bcc", []),
        "reply_to": eml_info.get("reply_to", []),
        "sent_at": normalize_sent_at(raw_msg.get("sent_at") or eml_info.get("sent_at")),
        "rfc822_message_id": rfc822_mid or None,
        "labels": raw_msg.get("labels") or [],
        "auth_summary": format_auth_summary(
            raw_msg.get("sender_auth") or eml_info.get("sender_auth")
        ),
        "attachments": attachments,
        "html_pages": [],
        "text_blocks": [],
    }

    has_html = bool(body_html.strip())
    use_html = (body_mode == "html" and has_html) or (
        body_mode == "auto"
        and has_html
        and (not body_text.strip() or not is_simple_html(body_html))
    )
    trackers_blocked = False

    if use_html:
        entry["html_pages"], trackers_blocked = render_html_pages(
            body_html,
            cid_map,
            work_dir,
            f"msg-{idx}",
            first_page_mm=estimate_first_page_mm(entry, is_thread=is_thread),
        )
    else:
        entry["text_blocks"] = parse_plain_text(body_text)

    return entry, trackers_blocked, rendered_names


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
    "--inline-attachments/--no-inline-attachments",
    default=None,
    help="Append rendered attachment pages to the PDF (default: on unless --extract-attachments is set).",
)
@click.option(
    "--max-attachment-pages",
    type=int,
    default=10,
    show_default=True,
    help="Max pages to render per PDF/Office attachment (0 = unlimited).",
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
    inline_attachments: bool | None,
    max_attachment_pages: int,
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
    if inline_attachments is None:
        inline_attachments = extract_attachments is None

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
        rendered_attachments: list[str] = []
        att_counter = [0]

        for idx, (raw_msg, eml_bytes) in enumerate(raw_items, start=1):
            entry, blocked, rendered = build_message_entry(
                raw_msg,
                eml_bytes,
                work_dir,
                idx,
                body_mode=body_mode,
                is_thread=thread and len(raw_items) > 1,
                inline_attachments=inline_attachments,
                max_attachment_pages=max_attachment_pages,
                att_counter=att_counter,
            )
            messages.append(entry)
            rendered_attachments.extend(rendered)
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
        elif output.is_dir() or output.suffix.lower() != ".pdf":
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
        "rendered_attachments": rendered_attachments,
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
