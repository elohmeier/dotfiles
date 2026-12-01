"""Rebuildable metadata and FTS5 index over native agent transcripts."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
import time
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Self

from rich.console import Console

from scripts import agent_session as app


@lru_cache(maxsize=1024)
def repository(cwd: Path) -> str:
    if not cwd.is_dir():
        return ""
    result = subprocess.run(
        [
            "git",
            "-C",
            str(cwd),
            "rev-parse",
            "--path-format=absolute",
            "--git-common-dir",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def current_branch(cwd: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), "symbolic-ref", "--quiet", "--short", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
    ).stdout.strip()


def scoped(
    sessions: list[app.Session],
    scope: str,
    agent: str = "",
    store: str = "",
    query: str = "",
) -> tuple[list[app.Session], str]:
    filters = {}
    terms = []
    for token in re.findall(r'"[^"]*"|\S+', query):
        key, _, value = token.partition(":")
        if key in {"agent", "store", "b", "m"}:
            filters[key] = value
        else:
            terms.append(token)
    cwd = Path.cwd().resolve()
    repo = repository(cwd) if scope in {"repo", "branch"} else ""
    branch = current_branch(cwd) if scope == "branch" and repo else ""
    selected = [
        s
        for s in sessions
        if (scope != "directory" or s.cwd.resolve() == cwd)
        and (scope not in {"repo", "branch"} or not repo or s.repo == repo)
        and (not branch or s.branch == branch)
        and (
            not (filters.get("agent") or agent)
            or s.store.agent == (filters.get("agent") or agent)
        )
        and (
            not (filters.get("store") or store)
            or s.store.name == (filters.get("store") or store)
        )
        and (not filters.get("b") or s.branch == filters["b"])
        and (not filters.get("m") or filters["m"].lower() in s.model.lower())
    ]
    return selected, " ".join(terms)


# bm25 column weights for (source, position, title, prompt, reply, tools).
WEIGHTS = (0, 0, 10, 4, 2, 0.3)
TEXT_COLUMNS = "title, prompt, reply, tools"


def search_parts(query: str) -> dict[str, str]:
    tokens = [(a, b) for a, b in re.findall(r'"([^"]*)"|(\S+)', query) if a or b]
    parts: dict[str, str] = {}
    for i, (quoted, word) in enumerate(tokens):
        part = '"' + (quoted or word).replace('"', '""') + '"'
        if quoted:
            parts[part] = quoted
        else:
            if i == len(tokens) - 1 and len(word) >= 2:
                part += "*"
            parts.setdefault(part, "")
    return parts


def literal_match(
    pattern: re.Pattern[str], columns: tuple[str, ...]
) -> re.Match[str] | None:
    return next((match for text in columns if (match := pattern.search(text))), None)


def literal_snippet(match: re.Match[str], marks: tuple[str, str]) -> str:
    text = match.string
    start, end = match.span()
    before, after = max(0, start - 100), min(len(text), end + 100)
    return (
        ("… " if before else "")
        + text[before:start]
        + marks[0]
        + text[start:end]
        + marks[1]
        + text[end:after]
        + (" …" if after < len(text) else "")
    )


def strings(value: object) -> str:
    """Join the string leaves of a tool input so JSON escapes don't merge tokens."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return "\n".join(strings(v) for v in value)
    return str(value)


def searchable(msg: app.Message) -> tuple[str, str, str]:
    """Split a message into prompt, reply and tool-input text."""
    blocks = [
        b for b in msg.content if b["type"] not in {"image", "tool_result", "opaque"}
    ]
    text = app.render([b for b in blocks if b["type"] != "tool_call"])
    tools = "\n".join(
        f"{b['name']}\n{strings(b['input'])}"
        for b in blocks
        if b["type"] == "tool_call"
    )
    return (text, "", tools) if msg.role == "user" else ("", text, tools)


def metadata(meta: app.Record, row: app.Record, store: app.Store) -> None:
    data = row.get("payload", row)
    kind = row.get("type")
    # Agents resume from the directory a session started in, not where it later cd'd.
    if data.get("cwd") and not meta.get("cwd"):
        meta["cwd"] = data["cwd"]
    if kind in {"session", "session_meta"}:
        meta["id"] = data.get("id", meta.get("id", ""))
    elif row.get("sessionId"):
        meta["id"] = row["sessionId"]
    link = data.get("agentSession", row.get("agentSession", {}))
    if link:
        meta.update(parent=link["parent"], kind=link["kind"], _linked=True)
    elif not meta.get("_linked") and row.get("forkedFrom"):
        meta.update(
            parent=f"{store.name}:{row['forkedFrom']['sessionId']}", kind="fork"
        )
    elif not meta.get("_linked") and data.get("forked_from_id"):
        meta.update(parent=f"{store.name}:{data['forked_from_id']}", kind="fork")
    elif not meta.get("_linked") and kind == "session" and row.get("parentSession"):
        meta.update(parent_path=row["parentSession"], kind="fork")
    branch = row.get("gitBranch") or (data.get("git") or {}).get("branch")
    model = (
        row.get("message", {}).get("model") or data.get("model") or row.get("modelId")
    )
    if branch:
        meta["branch"] = branch
    if model and model != "imported":
        meta["model"] = model
    titles = meta.setdefault("_titles", {})
    for source, field in [(1, "aiTitle"), (2, "customTitle"), (3, "agentName")]:
        if field in row:
            titles[str(source)] = row[field]
    if kind == "session_info":
        titles["2"] = row.get("name", "")
    named = next((titles[k] for k in sorted(titles, reverse=True) if titles[k]), "")
    meta["title"] = named or meta.get("first_prompt", "")


class Index:
    def __init__(self) -> None:
        cache = (
            Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
            / "agent-session"
        )
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = cache / "index.sqlite"
        path.touch(mode=0o600, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        if self.db.execute("PRAGMA user_version").fetchone()[0] != 3:
            self.db.executescript(
                "DROP TABLE IF EXISTS search_fts; DROP TABLE IF EXISTS documents; DROP TABLE IF EXISTS sources; PRAGMA user_version=3; VACUUM;"
            )
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sources (
                key TEXT PRIMARY KEY, store TEXT, root TEXT, path TEXT,
                stamp TEXT, offset INTEGER, digest TEXT, meta TEXT
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
                source UNINDEXED, position UNINDEXED, title, prompt, reply, tools,
                tokenize='porter unicode61 remove_diacritics 2'
            );
            CREATE TABLE IF NOT EXISTS documents (
                id INTEGER PRIMARY KEY, source TEXT, position INTEGER
            );
            CREATE INDEX IF NOT EXISTS documents_source ON documents(source, position);
        """)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.db.close()

    def remove(self, source: str, position: int | None = None) -> None:
        clause = "source=?" + (" AND position=?" if position is not None else "")
        params = (source, position) if position is not None else (source,)
        ids = self.db.execute(
            f"SELECT id FROM documents WHERE {clause}", params
        ).fetchall()
        self.db.executemany(
            "DELETE FROM search_fts WHERE rowid=?", [(r[0],) for r in ids]
        )
        self.db.execute(f"DELETE FROM documents WHERE {clause}", params)

    def insert(self, source: str, position: int, *columns: str) -> None:
        cursor = self.db.execute(
            "INSERT INTO documents(source, position) VALUES (?, ?)", (source, position)
        )
        self.db.execute(
            "INSERT INTO search_fts(rowid, source, position, title, prompt, reply, tools) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cursor.lastrowid, source, position, *columns),
        )

    def refresh(self, *, rebuild: bool = False) -> None:
        with Console(stderr=True).status("Refreshing agent sessions…"), self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if rebuild:
                self.db.execute("DELETE FROM sources")
                self.db.execute("DELETE FROM search_fts")
                self.db.execute("DELETE FROM documents")
            seen = set()
            for store, path, overrides in app.candidates():
                key = f"{store.name}:{path}"
                seen.add(key)
                self.update(key, store, path, overrides)
            for row in self.db.execute("SELECT key FROM sources").fetchall():
                if row["key"] not in seen:
                    self.db.execute("DELETE FROM sources WHERE key=?", (row["key"],))
                    self.remove(row["key"])

    def update(
        self, key: str, store: app.Store, path: Path, overrides: app.Record
    ) -> None:
        old = self.db.execute("SELECT * FROM sources WHERE key=?", (key,)).fetchone()
        source = app.transcript_path(path)
        compressed = source.suffix == ".zst"
        stat = source.stat() if source.exists() else None
        stamp = (
            json.dumps([stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size])
            if stat
            else ""
        )
        meta = json.loads(old["meta"]) if old else {}
        if old and old["stamp"] == stamp and meta.get("_overrides", {}) == overrides:
            return
        # Changed compressed files are snapshots, not appendable byte streams.
        offset = old["offset"] if old and not compressed else 0
        digest = ""
        rows = []
        if stat:
            with app.open_transcript(source) as file:
                if old and offset:
                    previous = json.loads(old["stamp"]) if old["stamp"] else []
                    file.seek(max(0, offset - 4096))
                    boundary = hashlib.sha256(file.read(min(4096, offset))).hexdigest()
                    if (
                        previous[:2] != [stat.st_dev, stat.st_ino]
                        or stat.st_size <= previous[3]
                        or boundary != old["digest"]
                    ):
                        offset = 0
                if not offset:
                    meta = {}
                    self.remove(key)
                if not compressed:
                    file.seek(offset)
                while line := file.readline():
                    if not line.endswith(b"\n"):
                        break
                    offset = file.tell()
                    try:
                        rows.append(json.loads(line))
                    except (ValueError, UnicodeDecodeError):
                        continue
                if not compressed:
                    file.seek(max(0, offset - 4096))
                    digest = hashlib.sha256(file.read(min(4096, offset))).hexdigest()
        elif old:
            self.remove(key)
            meta = {}
        meta.setdefault("id", path.stem)
        meta.setdefault("updated", stat.st_mtime if stat else 0)
        if stat:
            meta["updated"] = stat.st_mtime
        has_events = meta.get("_user_events", False) or any(
            r.get("type") == "event_msg"
            and (
                r.get("payload", {}).get("type") == "user_message"
                or r.get("payload", {}).get("item", {}).get("type") == "UserMessage"
            )
            for r in rows
        )
        # New canonical user events supersede response-item copies, including older pages.
        if has_events and not meta.get("_user_events") and meta.get("_lines") and rows:
            self.db.execute("DELETE FROM sources WHERE key=?", (key,))
            self.remove(key)
            self.update(key, store, path, overrides)
            return
        reader = {
            "pi": app.read_pi,
            "claude": app.read_claude,
            "codex": app.read_codex,
            "agy": app.read_agy,
        }[store.agent]
        for row in rows:
            position = meta.get("_lines", 0)
            meta["_lines"] = position + 1
            metadata(meta, row, store)
            messages = reader(
                [row],
                context=False,
                **({"user_events": has_events} if store.agent == "codex" else {}),
            )
            for msg in messages:
                self.insert(key, position, "", *searchable(msg))
                meta["message_count"] = meta.get("message_count", 0) + 1
                text = "\n".join(b["text"] for b in msg.content if b["type"] == "text")
                if msg.role == "user" and text and not meta.get("first_prompt"):
                    meta["first_prompt"] = text[:1000]
                elif msg.role == "assistant" and text:
                    meta["last_reply"] = text[:1000]
        meta["_user_events"] = has_events
        meta["_overrides"] = overrides
        meta.update(overrides)
        meta["title"] = " ".join(
            (meta.get("title") or meta.get("first_prompt", "")).split()
        )[:120]
        if meta.get("cwd"):
            meta["repo"] = repository(Path(meta["cwd"]).resolve())
        self.remove(key, -1)
        self.insert(
            key,
            -1,
            meta["title"],
            "",
            " ".join(str(meta.get(k, "")) for k in ["cwd", "branch", "model"]),
            "",
        )
        self.db.execute(
            "INSERT OR REPLACE INTO sources VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                key,
                store.name,
                str(store.root),
                str(path),
                stamp,
                offset,
                digest,
                json.dumps(meta),
            ),
        )

    def sessions(self) -> list[app.Session]:
        sessions = []
        parents = {}
        for row in self.db.execute("SELECT * FROM sources"):
            meta = json.loads(row["meta"])
            if not meta.get("cwd"):
                continue
            session = app.Session(
                app.Store(row["store"], Path(row["root"])),
                meta["id"],
                Path(row["path"]),
                Path(meta["cwd"]),
                meta["title"],
                meta["updated"],
                **{
                    k: meta[k]
                    for k in [
                        "branch",
                        "model",
                        "repo",
                        "parent",
                        "kind",
                        "message_count",
                        "first_prompt",
                        "last_reply",
                    ]
                    if k in meta
                },
            )
            sessions.append(session)
            if meta.get("parent_path"):
                parents[session.ref] = meta["parent_path"]
        by_path = {str(s.path): s.ref for s in sessions}
        for session in sessions:
            if not session.parent:
                session.parent = by_path.get(parents.get(session.ref, ""), "")
        return sorted(sessions, key=lambda s: s.updated, reverse=True)

    def highlight_terms(self, query: str, session: app.Session) -> dict[str, list[str]]:
        parts = search_parts(query)
        literal = [term for term in parts.values() if term]
        expression = " OR ".join(part for part, term in parts.items() if not term)
        indexed: set[str] = set()
        if expression:
            columns = ", ".join(
                f"highlight(search_fts, {column}, char(2), char(3))"
                for column in range(2, len(WEIGHTS))
            )
            for row in self.db.execute(
                f"""SELECT {columns} FROM search_fts WHERE search_fts MATCH ?
                    AND rowid IN (SELECT id FROM documents WHERE source=?)""",
                (expression, f"{session.store.name}:{session.path}"),
            ):
                for text in row:
                    indexed.update(re.findall(r"\x02([^\x03]+)\x03", text))
        return {"literal": literal, "indexed": sorted(indexed)}

    def search(
        self,
        query: str,
        sessions: list[app.Session],
        limit: int = 50,
        marks: tuple[str, str] = ("[", "]"),
    ) -> list[app.Record]:
        by_path = {f"{s.store.name}:{s.path}": s for s in sessions}
        terms = search_parts(query)
        if not terms:
            return [
                {
                    **s.data(),
                    "match_line": None,
                    "snippet": s.last_reply or s.first_prompt,
                }
                for s in sessions[:limit]
            ]
        parts: dict[str, re.Pattern[str] | None] = {}
        for part, quoted in terms.items():
            if quoted:
                # FTS supplies candidates, but drops punctuation and stems words.
                start = r"(?<!\w)" if re.match(r"\w", quoted[0]) else ""
                end = r"(?!\w)" if re.match(r"\w", quoted[-1]) else ""
                parts[part] = re.compile(start + re.escape(quoted) + end, re.IGNORECASE)
            else:
                parts[part] = None
        # Terms may spread across a session; same-message and nearby hits rank higher.
        queries: dict[str, tuple[float, tuple[re.Pattern[str], ...]]] = {
            part: (1.0, (pattern,) if pattern else ())
            for part, pattern in parts.items()
        }
        if len(parts) > 1:
            literals = tuple(pattern for pattern in parts.values() if pattern)
            queries[" AND ".join(parts)] = (2.0, literals)
            queries[f"NEAR({' '.join(parts)}, 8)"] = (4.0, literals)
        scores: dict[str, float] = defaultdict(float)
        covered: dict[str, int] = defaultdict(int)
        best: dict[str, tuple[bool, float, float, str, int]] = {}
        exact_snippets: dict[str, tuple[int, str]] = {}
        for expression, (weight, literals) in queries.items():
            hits: dict[str, int] = defaultdict(int)
            top_scores: dict[str, float] = defaultdict(float)
            columns = f", position, {TEXT_COLUMNS}" if literals else ""
            for row in self.db.execute(
                f"SELECT source, rowid, -bm25(search_fts, {', '.join(map(str, WEIGHTS))}){columns} FROM search_fts WHERE search_fts MATCH ?",
                (expression,),
            ):
                source, rowid, score = row[:3]
                if source not in by_path:
                    continue
                matches = [literal_match(pattern, row[4:]) for pattern in literals]
                if not all(matches):
                    continue
                hits[source] += 1
                top_scores[source] = max(top_scores[source], score)
                candidate = (bool(literals), weight, score, expression, rowid)
                if candidate > best.get(source, (False, 0, 0, "", 0)):
                    best[source] = candidate
                    if matches and (match := matches[0]):
                        exact_snippets[source] = (row[3], literal_snippet(match, marks))
            for source, count in hits.items():
                scores[source] += weight * (top_scores[source] + math.log1p(count))
                covered[source] += expression in parts
        now = time.time()
        ranked = sorted(
            (s for s in scores if covered[s] == len(parts)),
            key=lambda s: scores[s] / (1 + (now - by_path[s].updated) / 86400 / 180),
            reverse=True,
        )
        result = []
        for source in ranked[:limit]:
            session = by_path[source]
            if source in exact_snippets:
                position, snippet = exact_snippets[source]
            else:
                _, _, _, expression, rowid = best[source]
                position, snippet = self.db.execute(
                    "SELECT position, snippet(search_fts, -1, ?, ?, ' … ', 28) FROM search_fts WHERE search_fts MATCH ? AND rowid=?",
                    (*marks, expression, rowid),
                ).fetchone()
            result.append(
                {
                    **session.data(),
                    "match_line": position if position >= 0 else None,
                    "snippet": snippet or session.title,
                }
            )
        return result
