import pytest
import rich_click as click

from scripts import tc_deploy

PR = "https://scm.example/projects/P/repos/r/pull-requests/117"
BTS = {
    "Render": {
        "name": "Render",
        "vcs-root-entries": {"vcs-root-entry": [{"id": "git"}]},
        "snapshot-dependencies": {},
    },
    "Int": {
        "name": "Int",
        "vcs-root-entries": {},
        "snapshot-dependencies": {
            "snapshot-dependency": [{"source-buildType": {"id": "Render"}}]
        },
    },
    "PR": {
        "name": "PR",
        "vcs-root-entries": {},
        "snapshot-dependencies": {
            "snapshot-dependency": [{"source-buildType": {"id": "Int"}}]
        },
    },
}


def build(id, bt, state="finished", status="SUCCESS", **extra):
    return {
        "id": id,
        "buildTypeId": bt,
        "buildType": {"name": bt},
        "state": state,
        "status": status,
        "webUrl": f"https://ci.example/{id}",
        **extra,
    }


def test_chain_orders_dependencies_first():
    assert tc_deploy.chain(BTS, "PR") == ["Render", "Int", "PR"]


@pytest.mark.parametrize("deploy_status", ["SUCCESS", "FAILURE"])
def test_watch_follows_chain_pull_request_and_merge(monkeypatch, deploy_status):
    target = build(3, "PR", "running")
    merge = build(
        9,
        "Prod",
        lastChanges={"change": [{"comment": "Pull request #117: promote"}]},
    )
    unrelated = build(
        8, "Prod", lastChanges={"change": [{"comment": "Pull request #11: x"}]}
    )
    later = [
        [unrelated],
        [unrelated],
        [{**merge, "state": "running"}],
        [{**merge, "status": deploy_status}],
    ]

    def builds(locator):
        if locator.startswith("snapshotDependency"):
            chain = [build(1, "Render"), build(2, "Int"), dict(target)]
            target.update(state="finished", statusText=f"Pull-Request created at {PR}")
            return chain
        return later.pop(0)

    monkeypatch.setattr(tc_deploy, "builds", builds)
    monkeypatch.setattr(tc_deploy, "bitbucket", lambda url: None)
    monkeypatch.setattr(tc_deploy.time, "sleep", lambda _: None)
    monkeypatch.setattr(tc_deploy, "show", lambda *a: None)
    if deploy_status == "SUCCESS":
        tc_deploy.watch("Proj", BTS, 3, tc_deploy.MERGED)
    else:
        with pytest.raises(click.ClickException, match="failed: Prod"):
            tc_deploy.watch("Proj", BTS, 3, tc_deploy.MERGED)
    assert not later


def test_declined_pull_request_fails(monkeypatch):
    done = build(3, "PR", statusText=f"Pull-Request created at {PR}")
    monkeypatch.setattr(
        tc_deploy, "builds", lambda loc: [done] if "snapshot" in loc else []
    )
    monkeypatch.setattr(tc_deploy, "bitbucket", lambda url: {"state": "DECLINED"})
    with pytest.raises(click.ClickException, match="declined"):
        tc_deploy.watch("Proj", BTS, 3, tc_deploy.MERGED)


def test_existing_skips_failed_builds_of_the_revision(monkeypatch):
    calls = []

    def builds(locator):
        calls.append(locator)
        if locator.startswith("buildType:(id:Render)"):
            return [build(1, "Render")]
        return [build(4, "PR", status="FAILURE"), build(3, "PR", "queued")]

    monkeypatch.setattr(tc_deploy, "builds", builds)
    assert tc_deploy.existing(BTS, "PR", "abc") == 3
    assert calls == [
        "buildType:(id:Render),revision:(version:abc)",
        "buildType:(id:PR),snapshotDependency:(from:(id:1))",
    ]


@pytest.mark.parametrize(
    ("statuses", "approved", "can_merge", "note", "write"),
    [
        (["INPROGRESS"], False, True, "waiting for builds", None),
        (["SUCCESSFUL", "FAILED"], False, True, "builds failed", None),
        (["SUCCESSFUL"], False, True, "approved", ("PUT", "/participants/me-slug")),
        (["SUCCESSFUL"], True, False, "Not all required reviewers", None),
        (["SUCCESSFUL"], True, True, "merging", ("POST", "/merge?version=7")),
    ],
)
def test_review_approves_then_merges_after_green_builds(
    monkeypatch, statuses, approved, can_merge, note, write
):
    monkeypatch.setenv("BITBUCKET_USERNAME", "me")
    writes = []

    def bb(method, path, body=None):
        if method != "GET":
            writes.append(
                (
                    method,
                    path.removeprefix(
                        "/rest/api/1.0/projects/P/repos/r/pull-requests/117"
                    ),
                )
            )
            return {}
        if path.startswith("/rest/build-status/1.0/commits/abc"):
            return {"values": [{"state": s} for s in statuses]}
        assert path == "/rest/api/1.0/projects/P/repos/r/pull-requests/117/merge"
        vetoes = [] if can_merge else [{"summaryMessage": "Not all required reviewers"}]
        return {"canMerge": can_merge, "vetoes": vetoes}

    pr = {
        "version": 7,
        "fromRef": {"latestCommit": "abc"},
        "reviewers": [
            {"user": {"name": "me", "slug": "me-slug"}, "approved": approved}
        ],
    }
    monkeypatch.setattr(tc_deploy, "bb", bb)
    assert tc_deploy.review(PR, pr, approve=True, merge=True).startswith(note)
    assert writes == ([write] if write else [])
