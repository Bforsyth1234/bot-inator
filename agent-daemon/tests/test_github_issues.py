"""#154: the four GitHub tools, over a fake ``gh``."""

from __future__ import annotations

import importlib
import json

import pytest

import ai  # noqa: F401  - must precede ``tools`` (circular import)
import user_settings
from ai import github_client as gc
from events import foreman_watcher as fw
from events.event_bus import EventBus
from tests.test_github_client import OTHER, REPO, gh, note, pr  # noqa: F401  (gh: fixture)

gi = importlib.import_module("tools.github_issues")

NEW = ("POST", f"repos/{REPO}/issues")
PR12 = ("GET", f"repos/{REPO}/pulls/12")
REVIEWS = ("POST", f"repos/{REPO}/pulls/12/reviews")


def _made(*labels):
    return {"number": 5, "html_url": f"https://github.com/{REPO}/issues/5",
            "labels": [{"name": n} for n in labels], "user": {"login": "brooks"}}


ALL = [
    lambda repo: gi.open_github_issue(repo=repo, title="t", body="b"),
    lambda repo: gi.review_pull_request(repo=repo, number=12, decision="approve"),
    lambda repo: gi.comment_on_issue(repo=repo, number=1, comment="x"),
    lambda repo: gi.foreman_status(repo=repo),
]


@pytest.mark.parametrize("call", ALL)
def test_off_is_an_error_and_no_call(gh, call):
    user_settings.write({gc.ENABLED_KEY: "0"})
    got = call(REPO)
    assert got == {"status": "error", "error": gc.OFF_MESSAGE} and gh.calls == []


@pytest.mark.parametrize("call", ALL)
@pytest.mark.parametrize("repo", ["me/private", "not a repo"])
def test_a_repo_off_the_list_is_an_error_and_no_call(gh, call, repo):
    got = call(repo)
    assert got["status"] == "error" and "repo" in got["error"] and gh.calls == []


def test_issue_gets_the_agent_and_tier_labels(gh):
    gh.routes[NEW] = _made("agent", "tier:2")
    got = gi.open_github_issue(repo="ME/App", title=" Fix\nthe page ", body="b", tier=2)
    assert gh.made() == [f"POST repos/{REPO}/issues"]
    assert gh.calls[0]["json"] == {
        "title": "Fix the page", "body": "b", "labels": ["agent", "tier:2"]}
    assert got == {"status": "ok", "repo": REPO, "number": 5,
                   "url": f"https://github.com/{REPO}/issues/5",
                   "labels": ["agent", "tier:2"], "labeled_as": "brooks"}


@pytest.mark.parametrize("kwargs, labels", [
    ({}, ["agent"]), ({"agent": None, "tier": None}, ["agent"]),
    ({"agent": False}, None), ({"agent": False, "tier": 3}, None)])
def test_labels_follow_agent(gh, kwargs, labels):
    gh.routes[NEW] = _made(*(labels or []))
    got = gi.open_github_issue(repo=REPO, title="t", body="b", **kwargs)
    assert got["status"] == "ok" and "warning" not in got
    assert gh.calls[0]["json"].get("labels") == labels


def test_a_dropped_label_is_said(gh):
    gh.routes[NEW] = _made()  # no write access: GitHub drops labels silently
    got = gi.open_github_issue(repo=REPO, title="t", body="b", tier=1)
    assert got["status"] == "ok" and got["labels"] == []
    assert "agent, tier:1" in got["warning"] and "write access" in got["warning"]


@pytest.mark.parametrize("kwargs", [
    {"title": " "}, {"title": "x" * 257}, {"tier": 4}, {"tier": -1}, {"body": "x" * 65_537}])
def test_a_bad_issue_is_not_sent(gh, kwargs):
    got = gi.open_github_issue(**{"repo": REPO, "title": "t", "body": "b", **kwargs})
    assert got["status"] == "error" and gh.calls == []


def test_approve(gh):
    gh.routes[PR12] = pr()
    gh.routes[REVIEWS] = {"id": 1, "state": "APPROVED", "html_url": "u",
                          "user": {"login": "brooks"}}
    got = gi.review_pull_request(repo=REPO, number=12, decision="approve")
    assert got == {"status": "ok", "repo": REPO, "number": 12, "decision": "approve",
                   "url": "u", "reviewed_as": "brooks"}
    assert gh.made() == [f"GET repos/{REPO}/pulls/12", f"POST repos/{REPO}/pulls/12/reviews"]
    assert gh.calls[1]["json"] == {"event": "APPROVE", "commit_id": "aaa1"}


def test_approve_is_refused_with_auto_merge_on(gh):
    gh.routes[PR12] = pr(auto_merge={"merge_method": "squash"})
    gh.routes[REVIEWS] = {"id": 1}
    got = gi.review_pull_request(repo=REPO, number=12, decision="approve")
    assert got["status"] == "error" and "auto-merge" in got["error"] and got["url"]
    assert gh.made("POST") == []
    # asking for changes does not merge anything, so it still goes through
    got = gi.review_pull_request(repo=REPO, number=12, decision="request_changes", comment="no")
    assert got["status"] == "ok"
    assert gh.calls[-1]["json"]["event"] == "REQUEST_CHANGES"


@pytest.mark.parametrize("over", [
    {"draft": True}, {"state": "closed"}, {"state": "closed", "merged": True}])
def test_approve_needs_an_open_pr(gh, over):
    gh.routes[PR12] = pr(**over)
    got = gi.review_pull_request(repo=REPO, number=12, decision="approve")
    assert got["status"] == "error" and gh.made("POST") == []


@pytest.mark.parametrize("comment", ["", "  \n"])
def test_request_changes_needs_a_comment(gh, comment):
    got = gi.review_pull_request(
        repo=REPO, number=12, decision="request_changes", comment=comment)
    assert got["status"] == "error" and "comment" in got["error"] and gh.calls == []


def test_an_unknown_decision_is_refused(gh):
    got = gi.review_pull_request(repo=REPO, number=12, decision="merge", comment="x")
    assert got["status"] == "error" and gh.calls == []


def test_comment(gh):
    gh.routes[("POST", f"repos/{REPO}/issues/21/comments")] = note(9, "", "brooks")
    got = gi.comment_on_issue(repo=REPO, number=21, comment=" The home page. ")
    assert got["status"] == "ok" and got["commented_as"] == "brooks"
    assert gh.calls[0]["json"] == {"body": "The home page."}


def test_an_empty_comment_is_not_sent(gh):
    assert gi.comment_on_issue(repo=REPO, number=21, comment=" ")["status"] == "error"
    assert gh.calls == []


def test_gh_failures_come_back_as_errors(gh):
    gh.routes[NEW] = (4, "", "gh auth login")
    got = gi.open_github_issue(repo=REPO, title="t", body="b")
    assert got["status"] == "error" and "gh auth login" in got["error"]
    gh.routes[NEW] = {"number": 1, "labels": 3}  # nonsense: still no exception
    assert gi.open_github_issue(repo=REPO, title="t", body="b")["status"] == "error"
    got = gi.comment_on_issue(repo=REPO, number=-1, comment="x")
    assert got["status"] == "error" and "positive" in got["error"]


@pytest.fixture
def watcher(gh, monkeypatch):
    bus = EventBus()
    monkeypatch.setattr(bus, "push_threadsafe", lambda event: None)
    w = fw.ForemanWatcher(bus)
    fw.set_watcher(w)
    yield w
    fw.set_watcher(None)


def test_status_is_the_last_snapshot_and_sends_nothing(gh, watcher):
    gh.repo(REPO, prs=[pr()])
    gh.repo(OTHER, prs=[pr(3)])
    watcher.poll()
    sent = len(gh.calls)
    got = gi.foreman_status()
    assert [p["number"] for p in got["ready"]] == [12, 3] and got["needs_info"] == []
    assert got["last_poll"] and got["last_error"] is None and "head_sha" not in got["ready"][0]
    assert [p["number"] for p in gi.foreman_status(repo=OTHER)["ready"]] == [3]
    assert len(gh.calls) == sent


def test_status_without_a_watcher(gh):
    fw.set_watcher(None)
    assert gi.foreman_status()["status"] == "error" and gh.calls == []


def test_approve_is_refused_after_new_commits(gh, watcher):
    gh.repo(REPO, prs=[pr(sha="aaa1")])
    watcher.poll()
    gh.routes[PR12] = pr(sha="bbb2")
    gh.routes[REVIEWS] = {"id": 1}
    got = gi.review_pull_request(repo=REPO, number=12, decision="approve")
    assert got["status"] == "error" and "new commits" in got["error"]
    assert gh.made("POST") == []


def test_card_summary(gh):
    card = gi.card_summary
    issue = {"repo": REPO, "title": "Fix it", "body": "b", "tier": 2}
    assert card("open_github_issue", issue) == (
        "Open an issue in me/app labeled agent and tier:2, as your own GitHub account: Fix it")
    assert gh.calls == []  # a card never starts gh
    gc.get_client().login()
    assert card("open_github_issue", {**issue, "tier": 0}) == (
        "Open an issue in me/app labeled agent, as brooks: Fix it")
    assert card("open_github_issue", {**issue, "agent": False}) == (
        "Open an issue in me/app, as brooks: Fix it")
    review = {"repo": REPO, "number": 12}
    assert card("review_pull_request", {**review, "decision": "approve"}) == (
        "Approve PR #12 in me/app")
    assert card("review_pull_request",
                {**review, "decision": "request_changes", "comment": "Add\na test"}) == (
        "Request changes on PR #12 in me/app: Add a test")
    assert card("comment_on_issue", {**review, "comment": "hi"}) == (
        "Comment on #12 in me/app, as brooks: hi")
    assert card("foreman_status", {}) == card("web_search", {}) == ""
    assert len(card("comment_on_issue", {"comment": "x" * 999})) < 300


def test_names_and_docs():
    assert gi.READ_ONLY == {"foreman_status"} and gi.GATED.isdisjoint(gi.READ_ONLY)
    for name in gi.TOOL_NAMES:
        assert getattr(gi, name).name == name
    text = json.dumps([getattr(gi, n).description for n in gi.GATED])
    assert text.count("user's own GitHub account") == 3 and "never merges" in text
