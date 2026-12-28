"""#154: the read-only GitHub watcher, over a fake ``gh``."""

from __future__ import annotations

import json
import time

import pytest

import ai  # noqa: F401
import user_settings
from ai import github_client as gc
from events import foreman_watcher as fw
from events.event_bus import ContextEvent
from tests.test_github_client import (  # noqa: F401  (gh: fixture)
    OTHER, PR_BODY, QUESTION, REPO, STATUS, gh, issue, note, pr)

DOWN = (1, '{"message": "Server Error"}', "gh: Server Error (HTTP 500)")


class Bus:
    def __init__(self):
        self.events = []
        self.fail = False

    def push_threadsafe(self, event):
        if self.fail:
            raise RuntimeError("not ready")
        self.events.append(event)


class Rig:
    def __init__(self, tmp_path):
        self.path = tmp_path / "foreman_state.json"
        self.bus, self.cleared, self.now = Bus(), [], 1000.0
        self.new()

    def new(self):  # a daemon restart
        self.w = fw.ForemanWatcher(
            self.bus, clock=lambda: self.now,
            on_cleared=lambda *a: self.cleared.append(a))
        return self.w

    def poll(self):
        return [(e.event_type, e.metadata["repo"], e.metadata["number"]) for e in self.w.poll()]


@pytest.fixture
def rig(gh, tmp_path):
    gh.repo(OTHER)
    gh.comments(11, note(1, STATUS))
    yield Rig(tmp_path)
    fw.set_watcher(None)


READY = (fw.EVENT_PR_READY, REPO, 12)
ASKED = (fw.EVENT_NEEDS_INFO, REPO, 21)


def test_off_or_no_repos_sends_nothing(gh, rig):
    user_settings.write({gc.ENABLED_KEY: "0"})
    assert rig.poll() == [] and rig.w.check_once() == []
    user_settings.write({gc.ENABLED_KEY: "1", gc.REPOS_KEY: "[]"})
    assert rig.poll() == [] and gh.calls == []


def test_a_ready_pr_is_one_event_until_its_head_changes(gh, rig):
    gh.repo(REPO, prs=[pr(auto_merge={})])
    assert rig.poll() == [READY]
    assert rig.bus.events[0].metadata == {
        "repo": REPO, "number": 12, "title": "Fix 12",
        "url": f"https://github.com/{REPO}/pull/12", "head_sha": "aaa1",
        "status": "foreman-inator opened PR #12.", "model": "glm-5", "tier": 2,
        "cost": "$0.31", "auto_merge": False}
    assert rig.poll() == []
    assert len(rig.bus.events) == 1 and rig.cleared == []
    gh.repo(REPO, prs=[pr(sha="bbb2")])
    assert rig.poll() == [READY]
    # the card about the old commit is withdrawn first
    assert rig.cleared == [("ready", REPO, 12)]
    assert rig.w.known_head(REPO, 12) == "bbb2"
    assert gh.made("POST") == []  # read-only


def test_a_restart_does_not_announce_again(gh, rig):
    gh.repo(REPO, prs=[pr()], issues=[issue()])
    gh.comments(21, note(4, QUESTION))
    assert rig.poll() == [READY, ASKED]
    rig.new()
    assert [p["number"] for p in rig.w.snapshot()["ready"]] == [12]
    assert rig.poll() == []
    assert rig.path.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in rig.path.parent.glob(".foreman-*")] == []


def test_a_question_is_one_event_per_comment(gh, rig):
    gh.repo(REPO, issues=[issue()])
    gh.comments(21, note(4, QUESTION))
    assert rig.poll() == [ASKED]
    assert rig.bus.events[0].metadata == {
        "repo": REPO, "number": 21, "title": "Vague 21",
        "url": f"https://github.com/{REPO}/issues/21", "comment_id": 4,
        "question": "1. Which page should change?\n2. What does done look like?"}
    assert rig.poll() == []
    gh.comments(21, note(4, QUESTION), note(8, QUESTION))
    assert rig.poll() == [ASKED] and rig.poll() == []


def test_what_is_gone_is_dropped_and_cleared(gh, rig):
    gh.repo(REPO, prs=[pr(), pr(13)], issues=[issue()])
    gh.comments(21, note(4, QUESTION))
    rig.poll()
    gh.repo(REPO, prs=[pr(13, draft=True)])  # 12 merged, 13 a draft again, 21 answered
    assert rig.poll() == []
    assert sorted(rig.cleared) == [
        ("needs_info", REPO, 21), ("ready", REPO, 12), ("ready", REPO, 13)]
    snap = rig.w.snapshot()
    assert snap["ready"] == snap["needs_info"] == []
    assert json.loads(rig.path.read_text()) == {"ready": [], "needs_info": []}
    gh.repo(REPO, prs=[pr(13)])  # ready again: a new event
    assert rig.poll() == [(fw.EVENT_PR_READY, REPO, 13)]


def test_a_failing_callback_does_not_stop_the_poll(gh, rig):
    gh.repo(REPO, prs=[pr()])
    rig.poll()
    rig.w.on_cleared = lambda *a: 1 / 0
    gh.repo(REPO)
    gh.repo(OTHER, prs=[pr(3)])
    assert rig.poll() == [(fw.EVENT_PR_READY, OTHER, 3)]
    assert rig.w.snapshot()["last_error"] is None


def test_one_failing_repo_does_not_stop_the_other(gh, rig):
    gh.repo(REPO, prs=[pr()])
    rig.poll()
    gh.routes[("GET", f"repos/{REPO}/pulls")] = DOWN
    gh.repo(OTHER, prs=[pr(3)])
    assert rig.poll() == [(fw.EVENT_PR_READY, OTHER, 3)]
    snap = rig.w.snapshot()
    assert snap["last_error"] == f"{REPO}: GitHub answered HTTP 500: Server Error"
    # what could not be read is kept, not taken for merged
    assert [p["number"] for p in snap["ready"]] == [12, 3] and rig.cleared == []
    gh.repo(REPO, prs=[pr()])
    assert rig.poll() == [] and rig.w.snapshot()["last_error"] is None


def test_an_odd_reply_does_not_raise(gh, rig):
    gh.repo(REPO, prs=[pr(head="odd")])
    gh.repo(OTHER, prs=[pr(3)])
    assert rig.poll() == [(fw.EVENT_PR_READY, OTHER, 3)]
    assert REPO in rig.w.snapshot()["last_error"]


def test_not_signed_in_is_said_once_and_keeps_the_entries(gh, rig):
    gh.repo(REPO, prs=[pr()])
    rig.poll()
    gc.configure(gc.GitHubClient(gh, find_gh=lambda: "gh"))
    gh.routes[("GET", "user")] = (4, "", "")
    gh.calls.clear()
    assert rig.poll() == [] and len(gh.calls) == 1
    snap = rig.w.snapshot()
    assert "gh auth login" in snap["last_error"] and len(snap["ready"]) == 1


def test_an_unreadable_status_line_still_announces(gh, rig):
    gh.routes[("GET", f"repos/{REPO}/issues/11/comments")] = DOWN
    gh.repo(REPO, prs=[pr()])
    assert rig.poll() == [READY] and rig.bus.events[0].metadata["status"] == ""


def test_an_event_the_bus_refused_is_tried_again(gh, rig):
    gh.repo(REPO, prs=[pr()])
    rig.bus.fail = True
    assert rig.poll() == []
    rig.bus.fail = False
    assert rig.poll() == [READY]


def test_switching_off_or_unlisting_clears_without_a_call(gh, rig):
    gh.repo(REPO, prs=[pr()])
    gh.repo(OTHER, prs=[pr(3)])
    rig.poll()
    gh.calls.clear()
    user_settings.write({gc.REPOS_KEY: json.dumps([OTHER])})
    rig.w.poll()
    assert rig.cleared == [("ready", REPO, 12)]
    assert not [c for c in gh.calls if REPO in c["path"]]
    gh.calls.clear()
    user_settings.write({gc.ENABLED_KEY: "0"})
    rig.now += 1  # not due: switching off is noticed at the next tick anyway
    rig.w.check_once()
    assert rig.cleared[1:] == [("ready", OTHER, 3)] and gh.calls == []


def test_check_once_waits_for_the_interval(gh, rig):
    user_settings.write({gc.POLL_SECONDS_KEY: "90"})
    rig.w.check_once()
    first = len(gh.calls)
    assert first
    rig.now += 89
    rig.w.check_once()
    assert len(gh.calls) == first
    rig.now += 1
    rig.w.check_once()
    assert len(gh.calls) > first


def test_outside_text_is_cut_and_flat(gh, rig):
    gh.repo(REPO, prs=[pr(title="a\nb\x1b[31m " + "x" * 999, html_url="javascript:alert(1)")],
            issues=[issue(title="y" * 999)])
    gh.comments(11, note(1, STATUS + "z" * 999))
    gh.comments(21, note(4, QUESTION + "\n3. " + "q" * 9999))
    rig.poll()
    ready, asked = (e.metadata for e in rig.bus.events)
    assert len(ready["title"]) == 200 and ready["title"].startswith("a b[31m x")
    assert ready["url"] == f"https://github.com/{REPO}/pull/12"
    assert len(ready["status"]) == 300
    assert len(asked["title"]) == 200 and len(asked["question"]) == 1500


@pytest.mark.parametrize("body, want", [
    (PR_BODY, ("glm-5", 2, "$0.31", 11)),
    (PR_BODY.replace("$0.31 over", "165 credits (plan) · $0.31 at list price over"),
     ("glm-5", 2, "165 credits (plan) · $0.31 at list price", 11)),
    (PR_BODY.replace("Total spend", "Spend"), ("glm-5", 2, "$0.11", 11)),
    ("Closes #11\n\nwritten by hand", (None, None, None, 11)),
    (None, (None, None, None, None))])
def test_parse_pr_body(body, want):
    got = fw.parse_pr_body(body)
    assert (got["model"], got["tier"], got["cost"], got["issue"]) == want


def test_a_broken_state_file_is_an_empty_one(gh, rig):
    for text in ("{", "[]", '{"ready": 3, "needs_info": [1, {"repo": "a/b"}]}'):
        rig.path.write_text(text)
        assert rig.new().snapshot()["ready"] == []


def test_the_thread_polls_and_stops(gh, rig):
    gh.repo(REPO, prs=[pr()])
    w = fw.ForemanWatcher(rig.bus, tick=0.01)
    w.start()
    try:
        assert fw.get_watcher() is w
        deadline = time.monotonic() + 5
        while not rig.bus.events and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        w.stop()
    assert len(rig.bus.events) == 1 and fw.get_watcher() is None


def test_describe_and_notification(gh, rig):
    gh.repo(REPO, prs=[pr()], issues=[issue()])
    gh.comments(21, note(4, QUESTION))
    rig.poll()
    ready, asked = rig.bus.events
    assert fw.describe(ready) == (
        "Pull request ready for review: me/app#12: Fix 12 (glm-5, tier 2, cost $0.31)")
    assert fw.notification_text(ready) == (
        "PR ready: me/app#12", "Fix 12\nglm-5, tier 2, cost $0.31")
    assert fw.describe(asked) == "foreman-inator has a question on me/app#21: Vague 21"
    title, body = fw.notification_text(asked)
    assert title == "Question on me/app#21" and "Which page" in body
    assert fw.describe(ContextEvent(event_type=fw.EVENT_PR_READY))  # bare: no exception
