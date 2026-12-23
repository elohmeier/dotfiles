"""Lossless Confluence Storage XHTML authoring, preview, diff, and push CLI."""

from __future__ import annotations

import argparse
import base64
import difflib
import html
import html.entities
import json
import mimetypes
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from collections import Counter
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import markdown as md_lib
from lxml import etree  # ty: ignore[missing-module-member]
from markdown.extensions import Extension
from markdown.preprocessors import Preprocessor

NS_AC = "http://atlassian.com/content"
NS_RI = "http://atlassian.com/resource/identifier"
NS_AT = "http://atlassian.com/template"
SYNTHETIC_ROOT = "__cf_root__"
SYNTHETIC_OPEN = (
    f'<{SYNTHETIC_ROOT} xmlns:ac="{NS_AC}" xmlns:ri="{NS_RI}" xmlns:at="{NS_AT}">'
)
SYNTHETIC_CLOSE = f"</{SYNTHETIC_ROOT}>"

HEADER_RE = re.compile(r"\A\s*<!--\s*confluence:\s*\n(.*?)\n-->\s*\n?", re.DOTALL)
ENTITY_RE = re.compile(r"&([A-Za-z][A-Za-z0-9]+);")
XML_BUILTIN_ENTITIES = {"amp", "lt", "gt", "quot", "apos"}
DEFAULT_PROTECTED_MARKER = "This page was generated. Do not Edit!"
PREVIEW_WIKI_PREFIXES = ("/rest/plantuml/", "/download/", "/s/", "/images/")

BLOCK_CONTAINER_TAGS = {
    "table",
    "colgroup",
    "thead",
    "tbody",
    "tfoot",
    "tr",
    "ul",
    "ol",
    "div",
    "blockquote",
    f"{{{NS_AC}}}structured-macro",
    f"{{{NS_AC}}}rich-text-body",
    f"{{{NS_AC}}}layout",
    f"{{{NS_AC}}}layout-section",
    f"{{{NS_AC}}}layout-cell",
    f"{{{NS_AC}}}task-list",
    f"{{{NS_AC}}}task",
    f"{{{NS_AC}}}task-body",
}
CONDITIONAL_BLOCK_TAGS = {"li", "td", "th"}
BLOCK_CHILD_TAGS = (
    BLOCK_CONTAINER_TAGS
    | CONDITIONAL_BLOCK_TAGS
    | {
        "p",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "pre",
        "col",
        f"{{{NS_AC}}}parameter",
        f"{{{NS_AC}}}plain-text-body",
        f"{{{NS_AC}}}task-id",
        f"{{{NS_AC}}}task-status",
    }
)


class ConfluenceDocError(RuntimeError):
    """Expected user-facing error."""


def _parse_bool(value: str | None, *, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def cache_dir() -> Path:
    raw = os.environ.get("CONFLUENCE_CACHE_DIR")
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".cache" / "confluence-doc"


def user_cache_path() -> Path:
    return cache_dir() / "users.json"


@dataclass(frozen=True)
class ConfluenceConfig:
    url: str
    host: str
    username: str | None = None
    password: str | None = None
    password_command: str | None = None
    token: str | None = None
    token_command: str | None = None
    verify: bool = True
    protected_spaces: frozenset[str] = frozenset()
    protected_marker: str = DEFAULT_PROTECTED_MARKER

    @property
    def web_base(self) -> str:
        parsed = urllib.parse.urlsplit(self.url)
        scheme = parsed.scheme or "https"
        return f"{scheme}://{self.host}"

    @classmethod
    def from_env(cls) -> ConfluenceConfig:
        url = (os.environ.get("CONFLUENCE_URL") or "").strip().rstrip("/")
        if not url:
            raise ConfluenceDocError(
                "CONFLUENCE_URL is not set (e.g. https://wiki.example.com or a local tunnel URL)."
            )
        parsed = urllib.parse.urlsplit(url)
        host = (os.environ.get("CONFLUENCE_HOST") or parsed.netloc).strip()
        if not host:
            raise ConfluenceDocError(
                f"Cannot determine host from CONFLUENCE_URL={url!r}."
            )
        spaces = frozenset(
            s.strip().upper()
            for s in (os.environ.get("CONFLUENCE_PROTECTED_SPACES") or "").split(",")
            if s.strip()
        )
        marker = os.environ.get("CONFLUENCE_PROTECTED_MARKER", DEFAULT_PROTECTED_MARKER)
        return cls(
            url=url,
            host=host,
            username=(os.environ.get("CONFLUENCE_USERNAME") or "").strip() or None,
            password=os.environ.get("CONFLUENCE_PASSWORD") or None,
            password_command=os.environ.get("CONFLUENCE_PASSWORD_COMMAND") or None,
            token=os.environ.get("CONFLUENCE_TOKEN") or None,
            token_command=os.environ.get("CONFLUENCE_TOKEN_COMMAND") or None,
            verify=_parse_bool(os.environ.get("CONFLUENCE_VERIFY"), default=True),
            protected_spaces=spaces,
            protected_marker=marker,
        )


def protected_spaces_from_env() -> frozenset[str]:
    return frozenset(
        s.strip().upper()
        for s in (os.environ.get("CONFLUENCE_PROTECTED_SPACES") or "").split(",")
        if s.strip()
    )


def protected_marker_from_env() -> str:
    return os.environ.get("CONFLUENCE_PROTECTED_MARKER", DEFAULT_PROTECTED_MARKER)


@dataclass
class DocMeta:
    id: str | None = None
    status: str | None = None
    space: str | None = None
    parent_id: str | None = None
    title: str | None = None
    version: int | None = None
    labels: list[str] = field(default_factory=list)
    edit_url: str | None = None

    def to_header(self) -> str:
        lines = ["<!-- confluence:"]
        ordered: list[tuple[str, Any]] = [
            ("id", self.id),
            ("status", self.status),
            ("space", self.space),
            ("parent_id", self.parent_id),
            ("title", self.title),
            ("version", self.version),
            ("labels", self.labels if self.labels else None),
            ("edit_url", self.edit_url),
        ]
        for key, value in ordered:
            if value is None:
                continue
            lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
        lines.append("-->")
        return "\n".join(lines) + "\n"


def parse_doc(text: str) -> tuple[DocMeta, str]:
    """Split optional leading `<!-- confluence: ... -->` metadata from XHTML body."""
    match = HEADER_RE.match(text)
    meta = DocMeta()
    if not match:
        return meta, text
    raw_meta = match.group(1)
    body = text[match.end() :]
    for raw_line in raw_meta.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" not in line:
            raise ConfluenceDocError(f"Invalid header line: {raw_line!r}")
        key, raw_val = line.split(":", 1)
        key = key.strip()
        raw_val = raw_val.strip()
        try:
            val = json.loads(raw_val)
        except json.JSONDecodeError:
            val = raw_val
        if key == "id":
            meta.id = str(val) if val is not None else None
        elif key == "status":
            meta.status = str(val) if val is not None else None
        elif key == "space":
            meta.space = str(val) if val is not None else None
        elif key == "parent_id":
            meta.parent_id = str(val) if val is not None else None
        elif key == "title":
            meta.title = str(val) if val is not None else None
        elif key == "version":
            meta.version = int(val) if val is not None else None
        elif key == "labels":
            if not isinstance(val, list):
                raise ConfluenceDocError("Header `labels` must be a JSON array.")
            meta.labels = [str(item) for item in val]
        elif key == "edit_url":
            meta.edit_url = str(val) if val is not None else None
        else:
            raise ConfluenceDocError(f"Unknown header field: {key!r}")
    return meta, body


def serialize_doc(meta: DocMeta, formatted_body: str) -> str:
    has_meta = any(
        [
            meta.id,
            meta.status,
            meta.space,
            meta.parent_id,
            meta.title,
            meta.version is not None,
            meta.labels,
            meta.edit_url,
        ]
    )
    body = formatted_body.strip("\n")
    if body:
        body += "\n"
    if has_meta:
        return meta.to_header() + body
    return body


# ---------------------------------------------------------------------------
# Confluence Storage XHTML parsing, canonical formatting, and macro guards
# ---------------------------------------------------------------------------


def _replace_html_entities_outside_cdata(xml_text: str) -> str:
    parts = re.split(r"(<!\[CDATA\[.*?\]\]>)", xml_text, flags=re.DOTALL)

    def _sub_entity(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in XML_BUILTIN_ENTITIES:
            return match.group(0)
        codepoint = html.entities.name2codepoint.get(name)
        if codepoint is not None:
            return f"&#{codepoint};"
        return match.group(0)

    for idx in range(0, len(parts), 2):
        parts[idx] = ENTITY_RE.sub(_sub_entity, parts[idx])
    return "".join(parts)


def parse_storage_xhtml(storage_xml: str) -> etree._Element:
    normalized = _replace_html_entities_outside_cdata(storage_xml)
    wrapped = f"{SYNTHETIC_OPEN}{normalized}{SYNTHETIC_CLOSE}"
    parser = etree.XMLParser(
        strip_cdata=False,
        resolve_entities=False,
        remove_blank_text=False,
    )
    try:
        return etree.fromstring(wrapped.encode(), parser=parser)
    except etree.XMLSyntaxError as err:
        raise ConfluenceDocError(f"Invalid Confluence Storage XHTML: {err}") from err


def _is_block_container(elem: etree._Element) -> bool:
    if elem.tag == SYNTHETIC_ROOT or elem.tag in BLOCK_CONTAINER_TAGS:
        return True
    if elem.tag in CONDITIONAL_BLOCK_TAGS:
        if (elem.text or "").strip():
            return False
        children = list(elem)
        if not children:
            return False
        for child in children:
            if (child.tail or "").strip():
                return False
            if isinstance(child.tag, str) and child.tag not in BLOCK_CHILD_TAGS:
                return False
        return True
    return False


def _indent_tree(elem: etree._Element, level: int = 0) -> None:
    if not _is_block_container(elem):
        return
    children = list(elem)
    if not children:
        if elem.text and not elem.text.strip():
            elem.text = None
        return

    has_non_ws_text = bool((elem.text or "").strip()) or any(
        bool((child.tail or "").strip()) for child in children
    )
    if has_non_ws_text:
        return

    child_indent = "  " * level
    parent_indent = "  " * max(level - 1, 0)
    elem.text = None if elem.tag == SYNTHETIC_ROOT else "\n" + child_indent

    for idx, child in enumerate(children):
        _indent_tree(child, level + 1)
        is_last = idx == len(children) - 1
        if elem.tag == SYNTHETIC_ROOT:
            child.tail = "\n" if not is_last else ""
        else:
            child.tail = "\n" + parent_indent if is_last else "\n" + child_indent


def _strip_synthetic_ns_attrs(serialized: str) -> str:
    for uri, prefix in ((NS_AC, "ac"), (NS_RI, "ri"), (NS_AT, "at")):
        serialized = serialized.replace(f' xmlns:{prefix}="{uri}"', "")
    return serialized


def format_storage_xhtml(storage_xml: str) -> str:
    root = parse_storage_xhtml(storage_xml)
    _indent_tree(root, level=0)
    chunks: list[str] = []
    if root.text and root.text.strip():
        chunks.append(root.text.strip())
    for child in root:
        raw = etree.tostring(child, encoding="unicode", method="xml")
        chunks.append(_strip_synthetic_ns_attrs(raw))
    result = "".join(chunks).strip("\n")
    return (result + "\n") if result else ""


def extract_signatures(storage_xml: str) -> Counter[str]:
    root = parse_storage_xhtml(storage_xml)
    counts: Counter[str] = Counter()
    for elem in root.iter():
        if not isinstance(elem.tag, str):
            continue
        if elem.tag == f"{{{NS_AC}}}structured-macro":
            name = elem.get(f"{{{NS_AC}}}name", "<unnamed>")
            counts[f"macro:{name}"] += 1
        elif elem.tag == f"{{{NS_RI}}}user":
            key = (
                elem.get(f"{{{NS_RI}}}userkey")
                or elem.get(f"{{{NS_RI}}}username")
                or "?"
            )
            counts[f"user:{key}"] += 1
        elif elem.tag == f"{{{NS_RI}}}attachment":
            filename = elem.get(f"{{{NS_RI}}}filename", "?")
            counts[f"attachment:{filename}"] += 1
        elif elem.tag == f"{{{NS_AC}}}inline-comment-marker":
            counts["inline-comment-marker"] += 1
        elif elem.tag == "span" and elem.get("data-ref"):
            counts["inline-comment-span"] += 1
    return counts


def extract_attachment_filenames(storage_xml: str) -> list[str]:
    root = parse_storage_xhtml(storage_xml)
    seen: list[str] = []
    for elem in root.iter(f"{{{NS_RI}}}attachment"):
        name = elem.get(f"{{{NS_RI}}}filename")
        if name and name not in seen:
            seen.append(name)
    return seen


def extract_userkeys(storage_xml: str) -> list[str]:
    root = parse_storage_xhtml(storage_xml)
    seen: list[str] = []
    for elem in root.iter(f"{{{NS_RI}}}user"):
        key = elem.get(f"{{{NS_RI}}}userkey")
        if key and key not in seen:
            seen.append(key)
    return seen


def check_macro_preservation(
    live_xml: str, proposed_xml: str
) -> list[tuple[str, int, int]]:
    live = extract_signatures(live_xml)
    proposed = extract_signatures(proposed_xml)
    return [
        (key, live_count, proposed.get(key, 0))
        for key, live_count in sorted(live.items())
        if proposed.get(key, 0) < live_count
    ]


def is_protected_page(
    space: str | None,
    storage_xml: str,
    *,
    protected_spaces: frozenset[str] | None = None,
    protected_marker: str | None = None,
) -> bool:
    spaces = (
        protected_spaces
        if protected_spaces is not None
        else protected_spaces_from_env()
    )
    marker = (
        protected_marker
        if protected_marker is not None
        else protected_marker_from_env()
    )
    if space and space.upper() in spaces:
        return True
    return bool(marker and marker in storage_xml)


def parse_page_id(source: str, *, expected_host: str | None = None) -> str:
    source = source.strip()
    if re.fullmatch(r"[0-9]+", source):
        return source
    parsed = urllib.parse.urlsplit(source)
    if expected_host and parsed.netloc and parsed.netloc != expected_host:
        raise ConfluenceDocError(
            f"Expected {expected_host} URL or numeric page ID: {source}"
        )
    query = urllib.parse.parse_qs(parsed.query)
    for param in ("pageId", "draftId"):
        vals = query.get(param, [])
        if len(vals) == 1 and re.fullmatch(r"[0-9]+", vals[0]):
            return vals[0]
    match = re.search(r"/pages/([0-9]+)(?:/|$)", parsed.path)
    if match:
        return match.group(1)
    raise ConfluenceDocError(f"Cannot extract Confluence page/draft ID from: {source}")


# ---------------------------------------------------------------------------
# Confluence REST client (direct or tunnel via CONFLUENCE_URL + CONFLUENCE_HOST)
# ---------------------------------------------------------------------------


def _run_secret_command(command: str) -> str:
    try:
        lines = subprocess.run(
            shlex.split(command),
            check=True,
            capture_output=True,
            text=True,
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError) as err:
        raise ConfluenceDocError(f"Credential command failed: {err}") from err
    if not lines or not lines[0]:
        raise ConfluenceDocError("Credential command returned an empty secret.")
    return lines[0]


class ConfluenceClient:
    def __init__(self, config: ConfluenceConfig | None = None) -> None:
        self.config = config or ConfluenceConfig.from_env()
        self._auth_value: str | None = None
        self._http = httpx.Client(verify=self.config.verify, timeout=30.0)

    def _auth_header(self) -> str:
        if self._auth_value is not None:
            return self._auth_value
        cfg = self.config
        if cfg.token or cfg.token_command:
            tok = cfg.token or _run_secret_command(cfg.token_command or "")
            self._auth_value = f"Bearer {tok.strip()}"
            return self._auth_value
        if cfg.username:
            pw = cfg.password or (
                _run_secret_command(cfg.password_command)
                if cfg.password_command
                else None
            )
            if not pw:
                raise ConfluenceDocError(
                    "Set CONFLUENCE_PASSWORD or CONFLUENCE_PASSWORD_COMMAND for basic auth."
                )
            raw = f"{cfg.username}:{pw}".encode()
            self._auth_value = "Basic " + base64.b64encode(raw).decode("ascii")
            return self._auth_value
        raise ConfluenceDocError(
            "Configure CONFLUENCE_TOKEN(_COMMAND) or CONFLUENCE_USERNAME + CONFLUENCE_PASSWORD(_COMMAND)."
        )

    def _request_raw(
        self,
        method: str,
        path: str,
        *,
        accept: str = "application/json",
        json_body: Any = None,
        data: dict[str, Any] | None = None,
        files: Any = None,
        extra_headers: dict[str, str] | None = None,
        retries: int = 4,
    ) -> httpx.Response:
        url = f"{self.config.url}{path}"
        headers = {
            "Host": self.config.host,
            "Authorization": self._auth_header(),
            "Accept": accept,
        }
        if extra_headers:
            headers.update(extra_headers)
        extensions = (
            {"sni_hostname": self.config.host} if url.startswith("https://") else None
        )

        last_err: Exception | None = None
        for attempt in range(retries):
            try:
                resp = self._http.request(
                    method,
                    url,
                    headers=headers,
                    json=json_body,
                    data=data,
                    files=files,
                    extensions=extensions,
                )
            except httpx.HTTPError as err:
                if attempt + 1 < retries:
                    time.sleep(min(2**attempt, 8))
                    last_err = err
                    continue
                raise ConfluenceDocError(f"Confluence request failed: {err}") from err

            if resp.status_code < 400:
                return resp

            msg = ""
            if resp.text.strip().startswith("{"):
                try:
                    msg = str(resp.json().get("message", ""))
                except ValueError:
                    pass
            retryable = (
                resp.status_code == 503
                or "Unable to save changes to unreconciled page" in msg
            )
            if retryable and attempt + 1 < retries:
                time.sleep(min(2**attempt, 8))
                continue
            raise ConfluenceDocError(
                f"Confluence API {method} {path} failed (HTTP {resp.status_code}): "
                f"{msg or resp.text[:300]}"
            )
        raise ConfluenceDocError(f"Confluence request failed after retries: {last_err}")

    def request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        data: dict[str, Any] | None = None,
        files: Any = None,
        extra_headers: dict[str, str] | None = None,
        retries: int = 4,
    ) -> Any:
        resp = self._request_raw(
            method,
            path,
            json_body=json_body,
            data=data,
            files=files,
            extra_headers=extra_headers,
            retries=retries,
        )
        if not resp.text.strip():
            return {}
        if resp.text.strip().startswith(("{", "[")):
            return resp.json()
        return resp.text

    def fetch_binary(self, path: str, *, retries: int = 3) -> tuple[str, bytes]:
        if not is_allowed_preview_wiki_path(path):
            raise ConfluenceDocError(f"Blocked non-media preview proxy path: {path}")
        resp = self._request_raw("GET", path, accept="image/*,*/*", retries=retries)
        ctype = resp.headers.get("Content-Type", "application/octet-stream")
        return ctype, resp.content

    def get_content(self, content_id: str, status: str | None = None) -> dict[str, Any]:
        params = ["expand=body.storage,version,space,ancestors,metadata.labels"]
        if status:
            params.append(f"status={urllib.parse.quote(status)}")
        return self.request_json(
            "GET", f"/rest/api/content/{content_id}?" + "&".join(params)
        )

    def create_page(
        self,
        *,
        title: str,
        space: str,
        storage_body: str,
        parent_id: str | None = None,
        status: str = "draft",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": "page",
            "title": title,
            "space": {"key": space},
            "status": status,
            "body": {
                "storage": {
                    "value": storage_body,
                    "representation": "storage",
                }
            },
        }
        if parent_id:
            payload["ancestors"] = [{"id": str(parent_id)}]
        return self.request_json("POST", "/rest/api/content", json_body=payload)

    def update_page(
        self,
        *,
        page_id: str,
        title: str,
        space: str,
        storage_body: str,
        new_version: int,
        minor_edit: bool = True,
        message: str = "",
        from_draft: bool = False,
        parent_id: str | None = None,
    ) -> dict[str, Any]:
        version_obj: dict[str, Any] = {
            "number": new_version,
            "minorEdit": minor_edit,
        }
        if message:
            version_obj["message"] = message
        payload: dict[str, Any] = {
            "id": str(page_id),
            "type": "page",
            "status": "current",
            "title": title,
            "space": {"key": space},
            "body": {
                "storage": {
                    "value": storage_body,
                    "representation": "storage",
                }
            },
            "version": version_obj,
        }
        if parent_id:
            payload["ancestors"] = [{"id": str(parent_id)}]
        qs = "?status=draft" if from_draft else ""
        return self.request_json(
            "PUT", f"/rest/api/content/{page_id}{qs}", json_body=payload
        )

    def delete_draft(self, draft_id: str) -> None:
        self.request_json("DELETE", f"/rest/api/content/{draft_id}?status=draft")

    def set_labels(
        self,
        page_id: str,
        desired_labels: list[str],
        existing: list[str] | None = None,
    ) -> None:
        existing_set = set(existing or [])
        desired_set = set(desired_labels)
        to_add = sorted(desired_set - existing_set)
        to_remove = sorted(existing_set - desired_set)
        if to_add:
            body = [{"prefix": "global", "name": name} for name in to_add]
            self.request_json(
                "POST", f"/rest/api/content/{page_id}/label", json_body=body
            )
        for name in to_remove:
            self.request_json(
                "DELETE",
                f"/rest/api/content/{page_id}/label?name={urllib.parse.quote(name)}",
            )

    def upload_attachment(
        self,
        page_id: str,
        file_path: Path,
        *,
        is_draft: bool = False,
        minor_edit: bool = True,
    ) -> dict[str, Any]:
        ctype = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        qs = "?status=draft" if is_draft else ""
        existing = self.request_json(
            "GET",
            f"/rest/api/content/{page_id}/child/attachment?filename={urllib.parse.quote(file_path.name)}"
            + ("&status=draft" if is_draft else ""),
        )
        results = existing.get("results", []) if isinstance(existing, dict) else []
        if results:
            att_id = results[0]["id"]
            path = f"/rest/api/content/{page_id}/child/attachment/{att_id}/data{qs}"
        else:
            path = f"/rest/api/content/{page_id}/child/attachment{qs}"
        return self.request_json(
            "POST",
            path,
            data={"minorEdit": "true" if minor_edit else "false"},
            files={"file": (file_path.name, file_path.read_bytes(), ctype)},
            extra_headers={"X-Atlassian-Token": "nocheck"},
        )

    def convert_export_view(
        self, storage_xml: str, content_id: str | None = None
    ) -> str:
        payload: dict[str, Any] = {
            "value": storage_xml,
            "representation": "storage",
        }
        if content_id:
            payload["content"] = {"id": str(content_id)}
        data = self.request_json(
            "POST", "/rest/api/contentbody/convert/export_view", json_body=payload
        )
        return data.get("value", "") if isinstance(data, dict) else ""

    def lookup_user(
        self, *, username: str | None = None, userkey: str | None = None
    ) -> dict[str, Any] | None:
        if username:
            qs = f"username={urllib.parse.quote(username)}"
        elif userkey:
            qs = f"key={urllib.parse.quote(userkey)}"
        else:
            return None
        try:
            data = self.request_json("GET", f"/rest/api/user?{qs}", retries=2)
            return data if isinstance(data, dict) else None
        except ConfluenceDocError:
            return None

    def search_users(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        cql = f'user.fullname ~ "{query}" OR user.username ~ "{query}"'
        qs = urllib.parse.urlencode({"cql": cql, "limit": str(limit)})
        data = self.request_json("GET", f"/rest/api/search/user?{qs}")
        results = data.get("results", []) if isinstance(data, dict) else []
        return [item.get("user", item) for item in results]


# ---------------------------------------------------------------------------
# User cache (powers editor virtual-text mentions + offline preview)
# ---------------------------------------------------------------------------


def load_user_cache() -> dict[str, dict[str, str]]:
    p = user_cache_path()
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_user_cache(cache: dict[str, dict[str, str]]) -> None:
    p = user_cache_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    tmp.replace(p)


def warm_user_cache(
    client: ConfluenceClient, userkeys: list[str]
) -> dict[str, dict[str, str]]:
    cache = load_user_cache()
    changed = False
    for key in userkeys:
        if key in cache:
            continue
        info = client.lookup_user(userkey=key)
        if info and info.get("userKey"):
            cache[key] = {
                "username": info.get("username", ""),
                "displayName": info.get("displayName", key),
            }
            changed = True
    if changed:
        save_user_cache(cache)
    return cache


# ---------------------------------------------------------------------------
# One-way Markdown -> Confluence Storage XHTML seeding (`new --from-md`)
# ---------------------------------------------------------------------------


class _ConfluenceFencePreprocessor(Preprocessor):
    def __init__(
        self,
        md: md_lib.Markdown,
        assets_dir: Path | None,
        stash_out: list[str],
    ) -> None:
        super().__init__(md)
        self.assets_dir = assets_dir
        self.stash_out = stash_out
        self.mermaid_index = 0
        self.warnings: list[str] = []

    def run(self, lines: list[str]) -> list[str]:
        assert self.md is not None
        out: list[str] = []
        in_fence = False
        fence_marker = ""
        fence_indent = ""
        lang = ""
        buf: list[str] = []

        for line in lines:
            if not in_fence:
                m = re.match(r"^(\s*)(`{3,}|~{3,})\s*([^\s`~]*)\s*$", line)
                if m:
                    in_fence = True
                    fence_indent = m.group(1)
                    fence_marker = m.group(2)
                    lang = m.group(3).strip().lower()
                    buf = []
                else:
                    out.append(line)
            else:
                if re.match(
                    rf"^{re.escape(fence_indent)}{re.escape(fence_marker[0])}{{{len(fence_marker)},}}\s*$",
                    line,
                ):
                    idx = len(self.stash_out)
                    self.stash_out.append(self._render_fence(lang, "\n".join(buf)))
                    out.append(
                        self.md.htmlStash.store(f'<div data-cf-stash="{idx}"></div>')
                    )
                    in_fence = False
                    buf = []
                else:
                    buf.append(
                        line[len(fence_indent) :]
                        if fence_indent and line.startswith(fence_indent)
                        else line
                    )
        if in_fence:
            idx = len(self.stash_out)
            self.stash_out.append(self._render_fence(lang, "\n".join(buf)))
            out.append(self.md.htmlStash.store(f'<div data-cf-stash="{idx}"></div>'))
        return out

    def _render_fence(self, lang: str, code: str) -> str:
        safe_cdata = code.replace("]]>", "]]]]><![CDATA[>")
        if lang == "plantuml":
            return (
                '<ac:structured-macro ac:name="plantuml" ac:schema-version="1">'
                f"<ac:plain-text-body><![CDATA[{safe_cdata}]]></ac:plain-text-body>"
                "</ac:structured-macro>"
            )
        if lang == "mermaid":
            rendered = self._try_render_mermaid(code)
            if rendered is not None:
                return f'<p><ac:image><ri:attachment ri:filename="{html.escape(rendered)}" /></ac:image></p>'
            self.warnings.append(
                "mmdc not found or failed; kept mermaid block as code macro."
            )
        lang_param = lang or "none"
        return (
            '<ac:structured-macro ac:name="code" ac:schema-version="1">'
            f'<ac:parameter ac:name="language">{html.escape(lang_param)}</ac:parameter>'
            '<ac:parameter ac:name="linenumbers">true</ac:parameter>'
            f"<ac:plain-text-body><![CDATA[{safe_cdata}]]></ac:plain-text-body>"
            "</ac:structured-macro>"
        )

    def _try_render_mermaid(self, code: str) -> str | None:
        mmdc = shutil.which("mmdc")
        if not mmdc or self.assets_dir is None:
            return None
        self.mermaid_index += 1
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        filename = f"mermaid-{self.mermaid_index}.png"
        out_png = self.assets_dir / filename
        with tempfile.NamedTemporaryFile(
            "w", suffix=".mmd", delete=False, encoding="utf-8"
        ) as tmp:
            tmp.write(code)
            tmp_path = Path(tmp.name)
        try:
            res = subprocess.run(
                [mmdc, "-i", str(tmp_path), "-o", str(out_png)],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode == 0 and out_png.is_file():
                return filename
        finally:
            tmp_path.unlink(missing_ok=True)
        return None


class _ConfluenceFenceExtension(Extension):
    def __init__(self, assets_dir: Path | None, stash_out: list[str]) -> None:
        super().__init__()
        self.preprocessor: _ConfluenceFencePreprocessor | None = None
        self.assets_dir = assets_dir
        self.stash_out = stash_out

    def extendMarkdown(self, md: md_lib.Markdown) -> None:
        self.preprocessor = _ConfluenceFencePreprocessor(
            md, self.assets_dir, self.stash_out
        )
        md.preprocessors.register(self.preprocessor, "confluence_fenced_code", 26)


def _strip_markdown_frontmatter(md_text: str) -> tuple[dict[str, Any], str]:
    m = re.match(r"\A---\s*\n(.*?)\n---\s*\n?", md_text, re.DOTALL)
    if not m:
        return {}, md_text
    meta: dict[str, Any] = {}
    for line in m.group(1).splitlines():
        if ":" not in line or line.strip().startswith("#"):
            continue
        k, v = line.split(":", 1)
        k = k.strip()
        v = v.strip()
        try:
            meta[k] = json.loads(v)
        except json.JSONDecodeError:
            meta[k] = v.strip("\"'")
    return meta, md_text[m.end() :]


def markdown_to_storage(
    md_text: str,
    *,
    source_dir: Path | None = None,
    assets_dir: Path | None = None,
    strip_leading_h1: bool = False,
    resolve_users: ConfluenceClient | None = None,
) -> tuple[dict[str, Any], str, list[str]]:
    """One-way conversion from Markdown to canonically formatted Confluence Storage XHTML."""
    fm, body = _strip_markdown_frontmatter(md_text)
    warnings: list[str] = []
    macro_stash: list[str] = []

    first_h1 = re.match(r"\A\s*#\s+(.+?)\s*\n+", body)
    if first_h1:
        fm.setdefault("title", first_h1.group(1).strip())
        if strip_leading_h1:
            body = body[first_h1.end() :]

    def _stash_toc(_: re.Match[str]) -> str:
        idx = len(macro_stash)
        macro_stash.append(
            '<ac:structured-macro ac:name="toc" ac:schema-version="1" />'
        )
        return f'<div data-cf-stash="{idx}"></div>'

    body = re.sub(r"(?m)^[ \t]*\[\[_TOC_\]\][ \t]*$", _stash_toc, body)

    fence_ext = _ConfluenceFenceExtension(assets_dir, macro_stash)
    md = md_lib.Markdown(extensions=["tables", "sane_lists", "md_in_html", fence_ext])
    rendered_html = md.convert(body)
    if fence_ext.preprocessor:
        warnings.extend(fence_ext.preprocessor.warnings)

    parser = etree.HTMLParser(encoding="utf-8")
    doc = etree.fromstring(
        f"<html><body>{rendered_html}</body></html>".encode(), parser=parser
    )
    html_body = doc.find("body")
    if html_body is None:
        return fm, "", warnings

    for bq in list(html_body.xpath(".//blockquote")):
        if not isinstance(bq, etree._Element):
            continue
        first_p = bq.find("p")
        if first_p is None:
            continue
        macro_name = None
        first_text = (first_p.text or "").lstrip()
        m_alert = re.match(
            r"^\[!(INFO|NOTE|WARNING|TIP)\]\s*", first_text, re.IGNORECASE
        )
        if m_alert:
            macro_name = m_alert.group(1).lower()
            first_p.text = first_text[m_alert.end() :]
        else:
            children = list(first_p)
            if (
                not first_text
                and children
                and children[0].tag == "strong"
                and (children[0].text or "").strip().upper()
                in ("INFO", "NOTE", "WARNING", "TIP")
            ):
                macro_name = (children[0].text or "").strip().lower()
                tail = (children[0].tail or "").lstrip(": \n")
                first_p.remove(children[0])
                first_p.text = tail
        if macro_name:
            if not (first_p.text or "").strip() and len(first_p) == 0:
                bq.remove(first_p)
            macro = etree.Element(
                f"{{{NS_AC}}}structured-macro",
                {f"{{{NS_AC}}}name": macro_name, f"{{{NS_AC}}}schema-version": "1"},
                nsmap={"ac": NS_AC, "ri": NS_RI},
            )
            rtb = etree.SubElement(macro, f"{{{NS_AC}}}rich-text-body")
            for child in list(bq):
                bq.remove(child)
                rtb.append(child)
            parent = bq.getparent()
            if parent is not None:
                parent.replace(bq, macro)

    for details in list(html_body.xpath(".//details")):
        if not isinstance(details, etree._Element):
            continue
        summary = details.find("summary")
        if summary is None:
            continue
        title_text = "".join(summary.itertext()).strip()
        details.remove(summary)
        macro = etree.Element(
            f"{{{NS_AC}}}structured-macro",
            {f"{{{NS_AC}}}name": "expand", f"{{{NS_AC}}}schema-version": "1"},
            nsmap={"ac": NS_AC, "ri": NS_RI},
        )
        param = etree.SubElement(
            macro, f"{{{NS_AC}}}parameter", {f"{{{NS_AC}}}name": "title"}
        )
        param.text = title_text
        rtb = etree.SubElement(macro, f"{{{NS_AC}}}rich-text-body")
        for child in list(details):
            details.remove(child)
            rtb.append(child)
        parent = details.getparent()
        if parent is not None:
            parent.replace(details, macro)

    for img in list(html_body.xpath(".//img")):
        if not isinstance(img, etree._Element):
            continue
        src = img.get("src", "")
        if not src or src.startswith(("http://", "https://", "data:")):
            continue
        alt = img.get("alt", "")
        filename = Path(src).name
        if source_dir and assets_dir:
            src_file = (source_dir / src).resolve()
            if src_file.is_file():
                assets_dir.mkdir(parents=True, exist_ok=True)
                dest = assets_dir / filename
                if src_file != dest.resolve():
                    shutil.copy2(src_file, dest)
            else:
                warnings.append(f"Referenced local image not found: {src}")
        ac_img = etree.Element(f"{{{NS_AC}}}image", nsmap={"ac": NS_AC, "ri": NS_RI})
        if alt:
            ac_img.set(f"{{{NS_AC}}}alt", alt)
        etree.SubElement(
            ac_img, f"{{{NS_RI}}}attachment", {f"{{{NS_RI}}}filename": filename}
        )
        parent = img.getparent()
        if parent is not None:
            parent.replace(img, ac_img)

    raw_chunks = [
        etree.tostring(child, encoding="unicode", method="xml") for child in html_body
    ]
    storage_xml = _strip_synthetic_ns_attrs("".join(raw_chunks))

    def _restore_stash(match: re.Match[str]) -> str:
        return macro_stash[int(match.group(1))]

    storage_xml = re.sub(
        r'<div data-cf-stash="(\d+)"(?:\s*/>|>\s*</div>)',
        _restore_stash,
        storage_xml,
    )

    if resolve_users is not None:

        def _replace_mention(match: re.Match[str]) -> str:
            uname = match.group(1)
            info = resolve_users.lookup_user(username=uname)
            if info and info.get("userKey"):
                warm_user_cache(resolve_users, [info["userKey"]])
                return f'<ac:link><ri:user ri:userkey="{info["userKey"]}" /></ac:link>'
            return match.group(0)

        storage_xml = re.sub(
            r"(?<!\S)@([A-Za-z][A-Za-z0-9._-]{2,31})\b", _replace_mention, storage_xml
        )

    return fm, format_storage_xhtml(storage_xml), warnings


ADR_TEMPLATE_XHTML = """\
<h1>Status</h1>
<table class="wrapped">
  <colgroup>
    <col />
    <col />
  </colgroup>
  <tbody>
    <tr>
      <th>Status</th>
      <td><p>Draft</p></td>
    </tr>
    <tr>
      <th>Date</th>
      <td><p><time datetime="{today}" /></p></td>
    </tr>
    <tr>
      <th>Owner</th>
      <td><p>{author}</p></td>
    </tr>
  </tbody>
</table>
<h1>Context</h1>
<p>Describe the context and problem statement.</p>
<h1>Options</h1>
<h2>Option 1</h2>
<p>...</p>
<h1>Decision</h1>
<p>...</p>
<h1>Consequences</h1>
<p>...</p>
"""


# ---------------------------------------------------------------------------
# Local HTML preview server (stateless export_view + media proxy + offline fallback)
# ---------------------------------------------------------------------------

PREVIEW_CSS = """\
:root { color-scheme: light dark; }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  line-height: 1.6;
  max-width: 980px;
  margin: 0 auto;
  padding: 24px 32px 64px;
  color: #172b4d;
  background: #ffffff;
}
@media (prefers-color-scheme: dark) {
  body { color: #e2e8f0; background: #0f172a; }
  table, th, td { border-color: #334155 !important; }
  th { background: #1e293b !important; }
  pre, code { background: #1e293b !important; color: #e2e8f0; }
  .cf-banner { background: #1e293b; border-color: #334155; color: #cbd5e1; }
  .confluence-information-macro { background: #1e293b !important; }
  img.confluence-embedded-image { background: #ffffff; border-radius: 4px; padding: 4px; }
}
img { max-width: 100%; height: auto; }
.cf-banner {
  font-size: 12px;
  padding: 8px 12px;
  margin-bottom: 20px;
  border: 1px solid #dfe1e6;
  border-radius: 6px;
  background: #f4f5f7;
  color: #42526e;
  display: flex;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
h1.cf-page-title { border-bottom: 2px solid #0052cc; padding-bottom: 8px; margin-top: 0; }
table { border-collapse: collapse; width: 100%; margin: 16px 0; }
th, td { border: 1px solid #c1c7d0; padding: 8px 10px; text-align: left; vertical-align: top; }
th { background: #f4f5f7; font-weight: 600; }
code { background: #f4f5f7; padding: 1px 4px; border-radius: 3px; font-size: 0.92em; }
pre { background: #f4f5f7; padding: 12px 14px; border-radius: 6px; overflow-x: auto; }
pre code { background: none; padding: 0; }
.confluence-information-macro {
  border-left: 4px solid #0052cc;
  background: #deebff;
  padding: 10px 14px;
  margin: 14px 0;
  border-radius: 4px;
}
.confluence-information-macro-warning { border-left-color: #de350b; background: #ffebe6; }
.confluence-information-macro-note { border-left-color: #ff991f; background: #fffae6; }
.confluence-userlink {
  display: inline-block;
  padding: 0 6px;
  border-radius: 10px;
  background: #ebecf0;
  color: #0052cc;
  text-decoration: none;
  font-weight: 500;
}
time {
  display: inline-block;
  padding: 0 6px;
  border-radius: 4px;
  background: #ebecf0;
  color: #172b4d;
  font-size: 0.92em;
}
.cf-offline-macro {
  border: 1px dashed #6b778c;
  padding: 8px 12px;
  margin: 12px 0;
  border-radius: 4px;
}
.cf-offline-macro-label { font-size: 11px; font-weight: 600; text-transform: uppercase; color: #6b778c; }
.cf-error { background: #ffebe6; border: 1px solid #de350b; color: #bf2600; padding: 12px; border-radius: 6px; }
"""


def is_allowed_preview_wiki_path(path: str) -> bool:
    if not path.startswith("/") or path.startswith("//") or ".." in path:
        return False
    return path.startswith(PREVIEW_WIKI_PREFIXES)


def rewrite_preview_wiki_urls(rendered_html: str, web_base: str) -> str:
    base = web_base.rstrip("/")

    def _sub(match: re.Match[str]) -> str:
        attr, quote, url = match.group(1), match.group(2), match.group(3)
        if url.startswith(base):
            path = url[len(base) :]
        elif url.startswith("/"):
            path = url
        else:
            return match.group(0)
        if is_allowed_preview_wiki_path(path):
            return f"{attr}={quote}/_wiki{path}{quote}"
        return match.group(0)

    return re.sub(
        r"""\b(src|data-image-src)\s*=\s*(['"])(.*?)\2""", _sub, rendered_html
    )


def render_offline_html(storage_xml: str, user_cache: dict[str, dict[str, str]]) -> str:
    root = parse_storage_xhtml(storage_xml)

    for elem in list(root.iter(f"{{{NS_AC}}}structured-macro")):
        name = elem.get(f"{{{NS_AC}}}name", "macro")
        wrapper = etree.Element("div")
        if name in ("info", "note", "warning", "tip"):
            wrapper.set(
                "class",
                f"confluence-information-macro confluence-information-macro-{name}",
            )
            rtb = elem.find(f"{{{NS_AC}}}rich-text-body")
            if rtb is not None:
                for child in list(rtb):
                    rtb.remove(child)
                    wrapper.append(child)
        elif name == "code":
            pre = etree.SubElement(wrapper, "pre")
            code = etree.SubElement(pre, "code")
            ptb = elem.find(f"{{{NS_AC}}}plain-text-body")
            code.text = ptb.text if ptb is not None else ""
        else:
            wrapper.set("class", "cf-offline-macro")
            lbl = etree.SubElement(wrapper, "div", {"class": "cf-offline-macro-label"})
            params = {
                p.get(f"{{{NS_AC}}}name", ""): (p.text or "")
                for p in elem.findall(f"{{{NS_AC}}}parameter")
            }
            summary = ", ".join(f"{k}={v}" for k, v in params.items() if v)
            lbl.text = f"Macro: {name}" + (f" ({summary})" if summary else "")
            rtb = elem.find(f"{{{NS_AC}}}rich-text-body")
            if rtb is not None:
                for child in list(rtb):
                    rtb.remove(child)
                    wrapper.append(child)
        parent = elem.getparent()
        if parent is not None:
            parent.replace(elem, wrapper)

    for link in list(root.iter(f"{{{NS_AC}}}link")):
        user = link.find(f"{{{NS_RI}}}user")
        if user is not None:
            key = user.get(f"{{{NS_RI}}}userkey", "")
            label = user_cache.get(key, {}).get("displayName", key or "user")
            span = etree.Element("span", {"class": "confluence-userlink"})
            span.text = f"@{label}"
            parent = link.getparent()
            if parent is not None:
                parent.replace(link, span)

    for img in list(root.iter(f"{{{NS_AC}}}image")):
        att = img.find(f"{{{NS_RI}}}attachment")
        if att is not None:
            fname = att.get(f"{{{NS_RI}}}filename", "")
            el = etree.Element(
                "img",
                {"src": f"/_assets/{urllib.parse.quote(fname)}", "alt": fname},
            )
            parent = img.getparent()
            if parent is not None:
                parent.replace(img, el)

    return "".join(
        etree.tostring(child, encoding="unicode", method="html") for child in root
    )


def build_preview_page(
    file_path: Path,
    *,
    client: ConfluenceClient | None,
    watch: bool,
) -> str:
    raw = file_path.read_text(encoding="utf-8")
    try:
        meta, body = parse_doc(raw)
        parse_storage_xhtml(body)
        mode = "offline"
        if client is not None:
            try:
                rendered = rewrite_preview_wiki_urls(
                    client.convert_export_view(body, content_id=meta.id),
                    client.config.web_base,
                )
                mode = "confluence export_view (live)"
            except ConfluenceDocError as err:
                rendered = (
                    f'<div class="cf-error">Live Confluence preview failed ({html.escape(str(err))}); '
                    "showing offline fallback.</div>"
                    + render_offline_html(body, load_user_cache())
                )
        else:
            rendered = render_offline_html(body, load_user_cache())
    except ConfluenceDocError as err:
        meta = DocMeta(title=file_path.name)
        mode = "error"
        rendered = f'<div class="cf-error">{html.escape(str(err))}</div>'

    title = meta.title or file_path.name
    meta_bits = [
        f"Mode: <strong>{html.escape(mode)}</strong>",
        f"Space: <strong>{html.escape(meta.space or '—')}</strong>",
        f"ID: <strong>{html.escape(meta.id or 'new')}</strong>",
        f"Status: <strong>{html.escape(meta.status or 'unsaved')}</strong>",
    ]
    if meta.version is not None:
        meta_bits.append(f"v{meta.version}")
    reload_js = ""
    if watch:
        reload_js = """\
<script>
let lastMtime = null;
setInterval(async () => {
  try {
    const r = await fetch('/_mtime');
    const t = await r.text();
    if (lastMtime !== null && t !== lastMtime) location.reload();
    lastMtime = t;
  } catch {}
}, 800);
</script>"""
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{html.escape(title)} — Confluence Preview</title>"
        f"<style>{PREVIEW_CSS}</style></head><body>"
        f"<div class='cf-banner'><span>{' · '.join(meta_bits)}</span>"
        f"<span>{html.escape(file_path.name)}</span></div>"
        f"<h1 class='cf-page-title'>{html.escape(title)}</h1>"
        f"{rendered}{reload_js}</body></html>"
    )


def find_local_asset(doc_path: Path, filename: str) -> Path | None:
    candidates = [
        doc_path.parent / f"{doc_path.stem}.assets" / filename,
        doc_path.parent
        / f"{doc_path.name.removesuffix('.confluence.xhtml')}.assets"
        / filename,
        doc_path.parent / "assets" / filename,
        doc_path.parent / filename,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------


def cmd_fmt(args: argparse.Namespace) -> int:
    if args.stdin:
        raw = sys.stdin.read()
        meta, body = parse_doc(raw)
        sys.stdout.write(serialize_doc(meta, format_storage_xhtml(body)))
        return 0
    if not args.file:
        raise ConfluenceDocError("Provide a file path or pass --stdin.")
    path = Path(args.file)
    raw = path.read_text(encoding="utf-8")
    meta, body = parse_doc(raw)
    formatted = serialize_doc(meta, format_storage_xhtml(body))
    if args.in_place:
        if formatted != raw:
            path.write_text(formatted, encoding="utf-8")
            print(f"Formatted: {path}", file=sys.stderr)
        return 0
    sys.stdout.write(formatted)
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    path = Path(args.file)
    meta, body = parse_doc(path.read_text(encoding="utf-8"))
    formatted = format_storage_xhtml(body)
    sigs = extract_signatures(formatted)
    print(f"XML OK: {path}")
    if is_protected_page(meta.space, formatted):
        print(
            "WARNING: Document appears to be generated/protected (skip direct wiki push)."
        )
    if sigs:
        print("Signatures:")
        for key, count in sorted(sigs.items()):
            print(f"  {key}: {count}")
    if args.against_live:
        client = ConfluenceClient()
        client.convert_export_view(formatted, content_id=meta.id)
        print("Confluence export_view validation: OK")
        if meta.id and meta.status != "draft":
            live = client.get_content(meta.id)
            live_body = live["body"]["storage"]["value"]
            dropped = check_macro_preservation(live_body, formatted)
            if dropped:
                print(
                    "ERROR: Macros/mentions/comments would be dropped vs live page:",
                    file=sys.stderr,
                )
                for key, old_c, new_c in dropped:
                    print(f"  {key}: {old_c} -> {new_c}", file=sys.stderr)
                return 2
            print("Macro preservation vs live page: OK")
    return 0


def _slugify(title: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9äöüÄÖÜß._-]+", "-", title).strip("-").lower()
    return cleaned[:80] or "page"


def cmd_checkout(args: argparse.Namespace) -> int:
    client = ConfluenceClient()
    page_id = parse_page_id(args.page, expected_host=client.config.host)
    status = "draft" if args.draft else None
    data = client.get_content(page_id, status=status)
    space_key = data["space"]["key"]
    title = data["title"]
    storage_body = data["body"]["storage"]["value"]
    ancestors = data.get("ancestors") or []
    parent_id = str(ancestors[-1]["id"]) if ancestors else None
    labels = [
        item["name"]
        for item in data.get("metadata", {}).get("labels", {}).get("results", [])
    ]
    edit_link = data.get("_links", {}).get("edit")
    meta = DocMeta(
        id=str(data["id"]),
        status=data.get("status", "current"),
        space=space_key,
        parent_id=parent_id,
        title=title,
        version=int(data["version"]["number"]),
        labels=labels,
        edit_url=(
            f"{client.config.web_base}{edit_link}"
            if data.get("status") == "draft" and edit_link
            else None
        ),
    )

    formatted = format_storage_xhtml(storage_body)
    userkeys = extract_userkeys(formatted)
    if userkeys:
        warm_user_cache(client, userkeys)

    out_path = (
        Path(args.output)
        if args.output
        else Path(f"{page_id}-{_slugify(title)}.confluence.xhtml")
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(serialize_doc(meta, formatted), encoding="utf-8")
    print(f"Checked out {page_id} ({space_key}, v{meta.version}) -> {out_path}")
    if is_protected_page(
        space_key,
        formatted,
        protected_spaces=client.config.protected_spaces,
        protected_marker=client.config.protected_marker,
    ):
        print(
            "NOTE: This page is generated/protected. Edit its upstream source instead of pushing here.",
            file=sys.stderr,
        )
    return 0


def cmd_new(args: argparse.Namespace) -> int:
    labels = [x.strip() for x in (args.labels or "").split(",") if x.strip()]
    out_path = Path(args.output)
    assets_dir = (
        out_path.parent / f"{out_path.name.removesuffix('.confluence.xhtml')}.assets"
    )
    client = ConfluenceClient() if args.resolve_users else None

    if args.from_md:
        md_path = Path(args.from_md)
        fm, body, warnings = markdown_to_storage(
            md_path.read_text(encoding="utf-8"),
            source_dir=md_path.parent,
            assets_dir=assets_dir,
            strip_leading_h1=not args.keep_h1,
            resolve_users=client,
        )
        for warning in warnings:
            print(f"WARNING: {warning}", file=sys.stderr)
        title = args.title or str(fm.get("title") or md_path.stem)
        if not labels and isinstance(fm.get("labels"), list):
            labels = [str(item) for item in fm["labels"]]
    elif args.template_file:
        tmpl_text = Path(args.template_file).read_text(encoding="utf-8")
        _, tmpl_body = parse_doc(tmpl_text)
        title = args.title or out_path.name.removesuffix(".confluence.xhtml")
        body = format_storage_xhtml(tmpl_body)
    elif args.template == "adr":
        title = args.title or "ADR-XXX: Title"
        today = time.strftime("%Y-%m-%d")
        author = os.environ.get("CONFLUENCE_USERNAME") or "TBD"
        if client is not None and client.config.username:
            me = client.lookup_user(username=client.config.username)
            if me and me.get("userKey"):
                author = f'<ac:link><ri:user ri:userkey="{me["userKey"]}" /></ac:link>'
        body = format_storage_xhtml(
            ADR_TEMPLATE_XHTML.format(today=today, author=author)
        )
    else:
        title = args.title or out_path.name.removesuffix(".confluence.xhtml")
        body = "<p>Content goes here.</p>\n"

    meta = DocMeta(
        space=args.space,
        parent_id=parse_page_id(args.parent) if args.parent else None,
        title=title,
        labels=labels,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(serialize_doc(meta, body), encoding="utf-8")
    print(f"Created {out_path}")
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    path = Path(args.file)
    meta, local_body = parse_doc(path.read_text(encoding="utf-8"))
    if not meta.id:
        raise ConfluenceDocError(
            "File has no `id` in header (new local page, nothing to diff on Confluence)."
        )
    client = ConfluenceClient()
    live = client.get_content(
        meta.id, status="draft" if meta.status == "draft" else None
    )
    live_version = int(live["version"]["number"])
    live_body = format_storage_xhtml(live["body"]["storage"]["value"])
    local_formatted = format_storage_xhtml(local_body)

    if meta.version is not None and live_version != meta.version:
        print(
            f"WARNING: Live Confluence version is v{live_version}, local header is v{meta.version}.",
            file=sys.stderr,
        )

    diff_lines = list(
        difflib.unified_diff(
            live_body.splitlines(keepends=True),
            local_formatted.splitlines(keepends=True),
            fromfile=f"confluence:{meta.id}@v{live_version}",
            tofile=str(path),
        )
    )
    if not diff_lines and live["title"] == (meta.title or live["title"]):
        print("No differences vs live Confluence.")
        return 0
    if meta.title and meta.title != live["title"]:
        print(f"Title change: {live['title']!r} -> {meta.title!r}")
    sys.stdout.writelines(diff_lines)

    dropped = check_macro_preservation(live_body, local_formatted)
    if dropped:
        print("\nWARNING: Macros/mentions/comments reduced vs live:", file=sys.stderr)
        for key, old_c, new_c in dropped:
            print(f"  {key}: {old_c} -> {new_c}", file=sys.stderr)
    return 0


def cmd_preview(args: argparse.Namespace) -> int:
    path = Path(args.file).resolve()
    if not path.is_file():
        raise ConfluenceDocError(f"File not found: {path}")
    if args.offline:
        client = None
    else:
        try:
            client = ConfluenceClient()
        except ConfluenceDocError as err:
            print(f"NOTE: {err} Falling back to offline preview.", file=sys.stderr)
            client = None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/_mtime":
                mtime = str(path.stat().st_mtime_ns) if path.exists() else "0"
                data = mtime.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if self.path.startswith("/_wiki/"):
                if client is None:
                    self.send_error(503, "Offline preview cannot proxy wiki assets")
                    return
                wiki_path = self.path.removeprefix("/_wiki")
                if not is_allowed_preview_wiki_path(wiki_path):
                    self.send_error(403)
                    return
                try:
                    ctype, data = client.fetch_binary(wiki_path)
                except ConfluenceDocError:
                    self.send_error(502)
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if self.path.startswith("/_assets/"):
                fname = urllib.parse.unquote(self.path.removeprefix("/_assets/"))
                asset = find_local_asset(path, Path(fname).name)
                if asset is None:
                    self.send_error(404)
                    return
                ctype = (
                    mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                )
                data = asset.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            page_html = build_preview_page(
                path, client=client, watch=args.watch
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page_html)))
            self.end_headers()
            self.wfile.write(page_html)

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    print(f"Previewing {path.name} at {url} (Ctrl+C to stop)", flush=True)
    if not args.no_open:
        threading.Timer(0.2, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _upload_referenced_attachments(
    client: ConfluenceClient,
    page_id: str,
    doc_path: Path,
    storage_xml: str,
    *,
    is_draft: bool,
    dry_run: bool,
) -> list[str]:
    uploaded: list[str] = []
    for fname in extract_attachment_filenames(storage_xml):
        asset = find_local_asset(doc_path, fname)
        if asset is None:
            continue
        if dry_run:
            uploaded.append(f"{fname} (would upload from {asset})")
        else:
            client.upload_attachment(page_id, asset, is_draft=is_draft, minor_edit=True)
            uploaded.append(fname)
    return uploaded


def cmd_push(args: argparse.Namespace) -> int:
    path = Path(args.file)
    meta, raw_body = parse_doc(path.read_text(encoding="utf-8"))
    formatted = format_storage_xhtml(raw_body)

    if args.space:
        meta.space = args.space
    if args.parent:
        meta.parent_id = parse_page_id(args.parent)
    if args.title:
        meta.title = args.title

    if not meta.space or not meta.title:
        raise ConfluenceDocError(
            "Both `space` and `title` are required (in header or CLI flags)."
        )

    client = ConfluenceClient()
    if (
        is_protected_page(
            meta.space,
            formatted,
            protected_spaces=client.config.protected_spaces,
            protected_marker=client.config.protected_marker,
        )
        and not args.force_protected
    ):
        raise ConfluenceDocError(
            "Refusing to push to a generated/protected page. Edit the upstream source instead."
        )

    client.convert_export_view(formatted, content_id=meta.id)

    # New page or unpublished draft
    if not meta.id or meta.status == "draft":
        if args.publish and meta.id and meta.status == "draft":
            if args.dry_run:
                print(
                    f"[dry-run] Would publish draft {meta.id} as current page in {meta.space} "
                    f"(minorEdit={not args.notify})."
                )
                return 0
            res = client.update_page(
                page_id=meta.id,
                title=meta.title,
                space=meta.space,
                storage_body=formatted,
                new_version=1,
                minor_edit=not args.notify,
                message=args.message or "",
                from_draft=True,
                parent_id=meta.parent_id,
            )
            meta.status = "current"
            meta.version = int(res["version"]["number"])
            meta.edit_url = None
            if meta.labels:
                client.set_labels(meta.id, meta.labels)
            _upload_referenced_attachments(
                client, meta.id, path, formatted, is_draft=False, dry_run=False
            )
            path.write_text(serialize_doc(meta, formatted), encoding="utf-8")
            webui = res.get("_links", {}).get("webui", "")
            print(
                f"Published page {meta.id} (v{meta.version}): {client.config.web_base}{webui}"
            )
            return 0

        if args.publish and not meta.id:
            if args.dry_run:
                print(
                    f"[dry-run] Would create PUBLISHED page {meta.title!r} in {meta.space} "
                    f"(parent={meta.parent_id}). Note: initial publish notifies space watchers!"
                )
                return 0
            res = client.create_page(
                title=meta.title,
                space=meta.space,
                storage_body=formatted,
                parent_id=meta.parent_id,
                status="current",
            )
            meta.id = str(res["id"])
            meta.status = "current"
            meta.version = int(res["version"]["number"])
            meta.edit_url = None
            if meta.labels:
                client.set_labels(meta.id, meta.labels)
            _upload_referenced_attachments(
                client, meta.id, path, formatted, is_draft=False, dry_run=False
            )
            path.write_text(serialize_doc(meta, formatted), encoding="utf-8")
            webui = res.get("_links", {}).get("webui", "")
            print(f"Created published page {meta.id}: {client.config.web_base}{webui}")
            return 0

        old_draft_id = meta.id if meta.status == "draft" else None
        if args.dry_run:
            action = (
                f"replace unpublished draft {old_draft_id} with a fresh draft"
                if old_draft_id
                else "create new unpublished draft"
            )
            print(
                f"[dry-run] Would {action} {meta.title!r} in {meta.space} (parent={meta.parent_id})."
            )
            atts = _upload_referenced_attachments(
                client,
                old_draft_id or "new",
                path,
                formatted,
                is_draft=True,
                dry_run=True,
            )
            if atts:
                print(f"[dry-run] Attachments: {', '.join(atts)}")
            return 0

        if old_draft_id:
            try:
                client.delete_draft(old_draft_id)
            except ConfluenceDocError as err:
                if "HTTP 404" not in str(err):
                    raise
        res = client.create_page(
            title=meta.title,
            space=meta.space,
            storage_body=formatted,
            parent_id=meta.parent_id,
            status="draft",
        )
        new_id = str(res["id"])
        edit_path = (
            res.get("_links", {}).get("edit")
            or f"/pages/resumedraft.action?draftId={new_id}"
        )
        edit_url = f"{client.config.web_base}{edit_path}"
        meta.id = new_id
        meta.status = "draft"
        meta.version = int(res.get("version", {}).get("number", 1))
        meta.edit_url = edit_url
        uploaded = _upload_referenced_attachments(
            client, new_id, path, formatted, is_draft=True, dry_run=False
        )
        if meta.labels:
            try:
                client.set_labels(new_id, meta.labels)
            except ConfluenceDocError as err:
                print(f"NOTE: Labels deferred until publish ({err})", file=sys.stderr)
        path.write_text(serialize_doc(meta, formatted), encoding="utf-8")
        print(f"Saved unpublished draft {new_id} (no notifications sent).")
        if uploaded:
            print(f"Uploaded attachments: {', '.join(uploaded)}")
        print(f"Review / Publish in Confluence: {edit_url}")
        return 0

    # Updating an existing published (`current`) page
    live = client.get_content(meta.id)
    live_space = live["space"]["key"]
    live_version = int(live["version"]["number"])
    live_body = live["body"]["storage"]["value"]
    live_labels = [
        item["name"]
        for item in live.get("metadata", {}).get("labels", {}).get("results", [])
    ]

    if (
        is_protected_page(
            live_space,
            live_body,
            protected_spaces=client.config.protected_spaces,
            protected_marker=client.config.protected_marker,
        )
        and not args.force_protected
    ):
        raise ConfluenceDocError(
            f"Live page {meta.id} is generated/protected. Edit the upstream source instead."
        )
    if meta.version is None:
        raise ConfluenceDocError(
            "Local header is missing `version`. Run `diff` or re-checkout before pushing."
        )
    if live_version != meta.version:
        raise ConfluenceDocError(
            f"Version conflict on page {meta.id}: live is v{live_version}, local base is v{meta.version}. "
            "Run `diff` and reconcile before pushing."
        )
    dropped = check_macro_preservation(live_body, formatted)
    if dropped and not args.allow_macro_removal:
        details = ", ".join(f"{k} ({old}->{new})" for k, old, new in dropped)
        raise ConfluenceDocError(
            f"Refusing update because existing macros/mentions/comments would be removed: {details}. "
            "Pass --allow-macro-removal if intentional."
        )

    minor_edit = not args.notify
    if args.dry_run:
        print(
            f"[dry-run] Would update page {meta.id} ({live_space}) "
            f"v{live_version} -> v{live_version + 1} (minorEdit={minor_edit})."
        )
        atts = _upload_referenced_attachments(
            client, meta.id, path, formatted, is_draft=False, dry_run=True
        )
        if atts:
            print(f"[dry-run] Attachments: {', '.join(atts)}")
        return 0

    uploaded = _upload_referenced_attachments(
        client, meta.id, path, formatted, is_draft=False, dry_run=False
    )
    res = client.update_page(
        page_id=meta.id,
        title=meta.title,
        space=live_space,
        storage_body=formatted,
        new_version=live_version + 1,
        minor_edit=minor_edit,
        message=args.message or "",
        parent_id=meta.parent_id,
    )
    new_version = int(res["version"]["number"])
    if meta.labels and set(meta.labels) != set(live_labels):
        client.set_labels(meta.id, meta.labels, existing=live_labels)
    meta.version = new_version
    meta.status = "current"
    path.write_text(serialize_doc(meta, formatted), encoding="utf-8")

    diff_url = (
        f"{client.config.web_base}/pages/diffpagesbyversion.action"
        f"?pageId={meta.id}&selectedPageVersions={live_version}&selectedPageVersions={new_version}"
    )
    print(
        f"Updated page {meta.id}: v{live_version} -> v{new_version} "
        f"({'notifications suppressed' if minor_edit else 'watchers notified'})."
    )
    if uploaded:
        print(f"Uploaded attachments: {', '.join(uploaded)}")
    print(f"Review diff in Confluence: {diff_url}")
    return 0


def cmd_delete_draft(args: argparse.Namespace) -> int:
    target = args.target
    path = Path(target)
    client = ConfluenceClient()
    if path.is_file():
        meta, body = parse_doc(path.read_text(encoding="utf-8"))
        if not meta.id or meta.status != "draft":
            raise ConfluenceDocError(f"{path} is not linked to an unpublished draft.")
        draft_id = meta.id
    else:
        draft_id = parse_page_id(target, expected_host=client.config.host)

    client.delete_draft(draft_id)
    print(f"Deleted unpublished draft {draft_id}.")
    if path.is_file():
        meta.id = None
        meta.status = None
        meta.version = None
        meta.edit_url = None
        path.write_text(serialize_doc(meta, body), encoding="utf-8")
    return 0


def cmd_users(args: argparse.Namespace) -> int:
    client = ConfluenceClient()
    cache = load_user_cache()
    info = (
        client.lookup_user(username=args.query)
        if re.fullmatch(r"[A-Za-z0-9._-]+", args.query)
        else None
    )
    users = [info] if info else client.search_users(args.query, limit=args.limit)
    if not users:
        print("No matching users found.")
        return 0
    changed = False
    for user in users:
        key = user.get("userKey", "")
        uname = user.get("username", "")
        name = user.get("displayName", "")
        if key:
            cache[key] = {"username": uname, "displayName": name}
            changed = True
        print(
            f'{uname:14s}  {name:35s}  <ac:link><ri:user ri:userkey="{key}" /></ac:link>'
        )
    if changed:
        save_user_cache(cache)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="confluence-doc",
        description="Lossless Confluence Storage XHTML authoring, preview, diff, and push tool.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_fmt = sub.add_parser("fmt", help="Canonically format a .confluence.xhtml file")
    p_fmt.add_argument("file", nargs="?", help="Input file")
    p_fmt.add_argument("-i", "--in-place", action="store_true", help="Rewrite in place")
    p_fmt.add_argument("--stdin", action="store_true", help="Read stdin -> stdout")
    p_fmt.set_defaults(func=cmd_fmt)

    p_val = sub.add_parser(
        "validate", help="Validate Storage XHTML (optionally against live Confluence)"
    )
    p_val.add_argument("file", help="Path to .confluence.xhtml file")
    p_val.add_argument(
        "--against-live",
        action="store_true",
        help="Validate via Confluence export_view and macro-preservation diff",
    )
    p_val.set_defaults(func=cmd_validate)

    p_co = sub.add_parser(
        "checkout", help="Pull a Confluence page as canonical .confluence.xhtml"
    )
    p_co.add_argument("page", help="Confluence page URL or numeric ID")
    p_co.add_argument("-o", "--output", help="Output file path")
    p_co.add_argument("--draft", action="store_true", help="Fetch an unpublished draft")
    p_co.set_defaults(func=cmd_checkout)

    p_new = sub.add_parser(
        "new",
        help="Create a new .confluence.xhtml (blank, ADR template, template file, or from Markdown)",
    )
    p_new.add_argument("output", help="Output .confluence.xhtml path")
    p_new.add_argument(
        "--from-md", help="Seed from an existing Markdown file (one-way)"
    )
    p_new.add_argument("--template", choices=("standard", "adr"), default="standard")
    p_new.add_argument(
        "--template-file", help="Seed body from a local XHTML template file"
    )
    p_new.add_argument("--space", help="Confluence space key")
    p_new.add_argument("--parent", help="Parent page URL or numeric ID")
    p_new.add_argument("--title", help="Page title")
    p_new.add_argument("--labels", help="Comma-separated labels")
    p_new.add_argument(
        "--keep-h1", action="store_true", help="Keep leading Markdown H1"
    )
    p_new.add_argument(
        "--resolve-users",
        action="store_true",
        help="Resolve @username mentions via Confluence API",
    )
    p_new.set_defaults(func=cmd_new)

    p_diff = sub.add_parser(
        "diff", help="Diff local .confluence.xhtml vs live Confluence"
    )
    p_diff.add_argument("file", help="Path to .confluence.xhtml file")
    p_diff.set_defaults(func=cmd_diff)

    p_prev = sub.add_parser(
        "preview", help="Preview .confluence.xhtml in browser (stateless export_view)"
    )
    p_prev.add_argument("file", help="Path to .confluence.xhtml file")
    p_prev.add_argument(
        "--port", type=int, default=0, help="Local port (default: free)"
    )
    p_prev.add_argument("--watch", action="store_true", help="Auto-reload on file save")
    p_prev.add_argument(
        "--no-open", action="store_true", help="Do not open browser tab"
    )
    p_prev.add_argument("--offline", action="store_true", help="Render locally offline")
    p_prev.set_defaults(func=cmd_preview)

    p_push = sub.add_parser(
        "push", help="Push .confluence.xhtml (new=draft, existing=minorEdit by default)"
    )
    p_push.add_argument("file", help="Path to .confluence.xhtml file")
    p_push.add_argument("--space", help="Override space key")
    p_push.add_argument("--parent", help="Override parent page URL or ID")
    p_push.add_argument("--title", help="Override page title")
    p_push.add_argument("--message", help="Version comment (for updates)")
    p_push.add_argument(
        "--publish",
        action="store_true",
        help="Publish immediately as status=current (default creates/refreshes draft)",
    )
    p_push.add_argument(
        "--notify",
        action="store_true",
        help="Notify watchers on update (default suppresses via minorEdit=true)",
    )
    p_push.add_argument(
        "--allow-macro-removal",
        action="store_true",
        help="Allow reducing existing macros/mentions/comments on update",
    )
    p_push.add_argument(
        "--force-protected",
        action="store_true",
        help="Override generated/protected page safety refusal",
    )
    p_push.add_argument(
        "--dry-run", action="store_true", help="Validate without writing"
    )
    p_push.set_defaults(func=cmd_push)

    p_del = sub.add_parser(
        "delete-draft", help="Delete an unpublished draft by file path or draft ID"
    )
    p_del.add_argument(
        "target", help="Local .confluence.xhtml linked to draft, or ID/URL"
    )
    p_del.set_defaults(func=cmd_delete_draft)

    p_usr = sub.add_parser("users", help="Look up Confluence userKey snippets")
    p_usr.add_argument("query", help="Username or display name fragment")
    p_usr.add_argument("--limit", type=int, default=10)
    p_usr.set_defaults(func=cmd_users)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ConfluenceDocError as err:
        print(f"confluence-doc: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
