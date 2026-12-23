"""Tests for scripts/confluence_doc.py."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest

from scripts import confluence_doc as cd


def test_header_roundtrip() -> None:
    meta = cd.DocMeta(
        id="100200",
        status="current",
        space="ARCH",
        parent_id="100100",
        title='ADR-042: "Logs" & Metrics',
        version=5,
        labels=["adr", "architecture"],
    )
    raw = cd.serialize_doc(meta, "<p>Hello</p>\n")
    parsed_meta, body = cd.parse_doc(raw)
    assert parsed_meta == meta
    assert body == "<p>Hello</p>\n"


def test_format_preserves_cdata_entities_and_is_idempotent() -> None:
    raw = (
        "<p>Text&nbsp;with <strong>bold</strong> &amp; "
        '<ac:link><ri:user ri:userkey="abc123" /></ac:link></p>'
        "<table><tbody><tr><th>K</th><td><p>V</p></td></tr></tbody></table>"
        '<ac:structured-macro ac:name="code" ac:schema-version="1">'
        '<ac:parameter ac:name="language">python</ac:parameter>'
        '<ac:plain-text-body><![CDATA[if a < b:\n    print("x & y")\n]]></ac:plain-text-body>'
        "</ac:structured-macro>"
    )
    once = cd.format_storage_xhtml(raw)
    twice = cd.format_storage_xhtml(once)
    assert once == twice
    assert '<![CDATA[if a < b:\n    print("x & y")\n]]>' in once
    assert "xmlns:ac=" not in once
    assert "xmlns:ri=" not in once
    assert "<strong>bold</strong>" in once


def test_invalid_xml_rejected() -> None:
    with pytest.raises(cd.ConfluenceDocError):
        cd.format_storage_xhtml("<p>unclosed")


def test_macro_preservation_detects_dropped_macros_and_comments() -> None:
    live = (
        '<p><span data-ref="r1">Commented</span> '
        '<ac:link><ri:user ri:userkey="u1" /></ac:link></p>'
        '<ac:structured-macro ac:name="pagestatus" />'
        '<ac:structured-macro ac:name="jira" />'
    )
    assert cd.check_macro_preservation(live, live + "<p>Added</p>") == []

    edited_bad = '<p>Plain text</p><ac:structured-macro ac:name="pagestatus" />'
    dropped = {k: (o, n) for k, o, n in cd.check_macro_preservation(live, edited_bad)}
    assert "macro:jira" in dropped
    assert "user:u1" in dropped
    assert "inline-comment-span" in dropped


def test_protected_page_detection() -> None:
    spaces = frozenset({"AUTODOCS"})
    assert cd.is_protected_page("AUTODOCS", "<p>hi</p>", protected_spaces=spaces)
    assert cd.is_protected_page(
        "DOCS",
        '<ac:structured-macro ac:name="info"><ac:parameter ac:name="title">'
        "This page was generated. Do not Edit!</ac:parameter></ac:structured-macro>",
        protected_spaces=spaces,
    )
    assert not cd.is_protected_page("DOCS", "<p>normal</p>", protected_spaces=spaces)


def test_markdown_to_storage_features(tmp_path: Path) -> None:
    md = """\
---
title: "Demo Page"
labels: ["adr"]
---

# Demo Page

[[_TOC_]]

> [!WARNING]
> Careful here

```python
x = 1 < 2
```

```plantuml
Alice -> Bob: Hi
```

<details>
<summary>Details</summary>
<p>Hidden</p>
</details>

![Diagram](diagram.png)
"""
    (tmp_path / "diagram.png").write_bytes(b"PNG")
    assets = tmp_path / "out.assets"
    fm, xhtml, warnings = cd.markdown_to_storage(
        md, source_dir=tmp_path, assets_dir=assets, strip_leading_h1=True
    )
    assert fm["title"] == "Demo Page"
    assert warnings == []
    assert 'ac:name="toc"' in xhtml
    assert 'ac:name="warning"' in xhtml
    assert 'ac:name="code"' in xhtml
    assert 'ac:name="plantuml"' in xhtml
    assert 'ac:name="expand"' in xhtml
    assert 'ri:filename="diagram.png"' in xhtml
    assert (assets / "diagram.png").is_file()
    assert "<h1>Demo Page</h1>" not in xhtml


def test_parse_page_id_variants() -> None:
    assert cd.parse_page_id("2500404061") == "2500404061"
    assert (
        cd.parse_page_id(
            "https://wiki.example.com/spaces/ARCH/pages/2500404061/Title",
            expected_host="wiki.example.com",
        )
        == "2500404061"
    )
    assert (
        cd.parse_page_id(
            "https://wiki.example.com/pages/viewpage.action?pageId=2139698870&spaceKey=ENG"
        )
        == "2139698870"
    )
    assert (
        cd.parse_page_id(
            "https://wiki.example.com/pages/resumedraft.action?draftId=2574096179&draftShareId=abc"
        )
        == "2574096179"
    )


def test_push_new_defaults_to_draft_and_update_defaults_to_minor_edit(
    tmp_path: Path,
) -> None:
    doc = tmp_path / "demo.confluence.xhtml"
    doc.write_text(
        cd.serialize_doc(
            cd.DocMeta(space="ENG", parent_id="100", title="Test Draft"),
            "<p>Hello</p>\n",
        ),
        encoding="utf-8",
    )
    fake_client = mock.MagicMock()
    fake_client.config = cd.ConfluenceConfig(
        url="https://127.0.0.1:9992", host="wiki.example.com"
    )
    fake_client.convert_export_view.return_value = "<p>Hello</p>"
    fake_client.create_page.return_value = {
        "id": "999999",
        "status": "draft",
        "version": {"number": 1},
        "_links": {"edit": "/pages/resumedraft.action?draftId=999999&draftShareId=xyz"},
    }
    with mock.patch.object(cd, "ConfluenceClient", return_value=fake_client):
        assert cd.main(["push", str(doc)]) == 0
    assert fake_client.create_page.call_args.kwargs["status"] == "draft"
    meta_after, _ = cd.parse_doc(doc.read_text(encoding="utf-8"))
    assert meta_after.id == "999999"
    assert meta_after.status == "draft"
    assert (
        meta_after.edit_url
        == "https://wiki.example.com/pages/resumedraft.action?draftId=999999&draftShareId=xyz"
    )

    doc.write_text(
        cd.serialize_doc(
            cd.DocMeta(
                id="12345",
                status="current",
                space="ENG",
                title="Live Page",
                version=4,
            ),
            "<p>Updated</p>\n",
        ),
        encoding="utf-8",
    )
    fake_client.get_content.return_value = {
        "id": "12345",
        "title": "Live Page",
        "space": {"key": "ENG"},
        "version": {"number": 4},
        "body": {"storage": {"value": "<p>Old</p>"}},
        "metadata": {"labels": {"results": []}},
    }
    fake_client.update_page.return_value = {"id": "12345", "version": {"number": 5}}
    with mock.patch.object(cd, "ConfluenceClient", return_value=fake_client):
        assert cd.main(["push", str(doc)]) == 0
    kwargs = fake_client.update_page.call_args.kwargs
    assert kwargs["new_version"] == 5
    assert kwargs["minor_edit"] is True


def test_push_rejects_version_conflict(tmp_path: Path) -> None:
    doc = tmp_path / "conflict.confluence.xhtml"
    doc.write_text(
        cd.serialize_doc(
            cd.DocMeta(
                id="12345",
                status="current",
                space="ENG",
                title="Live Page",
                version=4,
            ),
            "<p>Updated</p>\n",
        ),
        encoding="utf-8",
    )
    fake_client = mock.MagicMock()
    fake_client.config = cd.ConfluenceConfig(
        url="https://wiki.example.com", host="wiki.example.com"
    )
    fake_client.convert_export_view.return_value = "<p>Updated</p>"
    fake_client.get_content.return_value = {
        "id": "12345",
        "title": "Live Page",
        "space": {"key": "ENG"},
        "version": {"number": 5},
        "body": {"storage": {"value": "<p>Someone else edited</p>"}},
        "metadata": {"labels": {"results": []}},
    }
    with mock.patch.object(cd, "ConfluenceClient", return_value=fake_client):
        assert cd.main(["push", str(doc)]) == 1
    fake_client.update_page.assert_not_called()


def test_offline_preview_renders_mentions_and_macros() -> None:
    xhtml = (
        '<p><ac:link><ri:user ri:userkey="k1" /></ac:link></p>'
        '<ac:structured-macro ac:name="info"><ac:rich-text-body><p>Hi</p></ac:rich-text-body></ac:structured-macro>'
    )
    out = cd.render_offline_html(xhtml, {"k1": {"displayName": "Ada Lovelace"}})
    assert "@Ada Lovelace" in out
    assert "confluence-information-macro-info" in out


def test_preview_rewrites_and_restricts_wiki_asset_urls() -> None:
    raw = (
        "<img src='https://wiki.example.com/rest/plantuml/1.0/abc?type=image%2Fpng' />"
        '<img src="https://wiki.example.com/download/attachments/1/a.png" />'
        '<img src="https://wiki.example.com/rest/api/content/1" />'
    )
    rewritten = cd.rewrite_preview_wiki_urls(raw, "https://wiki.example.com")
    assert "src='/_wiki/rest/plantuml/1.0/abc?type=image%2Fpng'" in rewritten
    assert 'src="/_wiki/download/attachments/1/a.png"' in rewritten
    assert "/_wiki/rest/api/content/1" not in rewritten
    assert not cd.is_allowed_preview_wiki_path("/rest/api/content/1")
    assert not cd.is_allowed_preview_wiki_path("/rest/plantuml/../api/user")


def test_config_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONFLUENCE_URL", "https://127.0.0.1:9999/")
    monkeypatch.setenv("CONFLUENCE_HOST", "wiki.example.com")
    monkeypatch.setenv("CONFLUENCE_USERNAME", "alice")
    monkeypatch.setenv("CONFLUENCE_VERIFY", "false")
    monkeypatch.setenv("CONFLUENCE_PROTECTED_SPACES", "AUTODOCS, gen")
    cfg = cd.ConfluenceConfig.from_env()
    assert cfg.url == "https://127.0.0.1:9999"
    assert cfg.host == "wiki.example.com"
    assert cfg.web_base == "https://wiki.example.com"
    assert cfg.verify is False
    assert cfg.protected_spaces == frozenset({"AUTODOCS", "GEN"})
