"""#154: GitHub through the user's ``gh``. ``FakeGh`` stands in for the
process, so no test here (or in the other #154 files) reaches GitHub."""

from __future__ import annotations

import json
import subprocess
from typing import Any, Optional
from urllib.parse import parse_qs, urlsplit

import pytest

import ai  # noqa: F401  - must precede ``tools`` (circular import)
import user_settings
from ai import egress_log, github_client as gc
from ai.egress_log import EgressLog

BOT = "foreman-inator[bot]"
REPO = "me/app"
OTHER = "me/site"

# Rendered by foreman-inator's own ``pr/publisher.py`` ``render_body``.
PR_BODY = """<!-- foreman-inator:pr ticket=7 -->
Closes #11

<!-- foreman-inator:handover:start -->
<!-- foreman-inator:handover:end -->

## What changed

2 files changed, 9 lines

## This attempt

| Attempt | Model | Tier | Trigger | Cost |
| --- | --- | --- | --- | --- |
| 2 of 2 | `glm-5` | 2 | escalation | $0.11 |

Total spend on this ticket: $0.31 over 2 attempts.

## Verify

**Passed** (counts not recorded)

## Attempt history

| # | Model | Tier | Trigger | Outcome | Cost |
| --- | --- | --- | --- | --- | --- |
| 1 | `inkling-2-mini` | 1 | first | escalated | $0.20 |
| 2 | `glm-5` | 2 | escalation | this attempt | $0.11 |
"""
# ``tickets/clarify.py`` ``question_comment`` and ``worker_status_comment.py``.
QUESTION = """<!-- foreman-inator:needs-info ticket=7 -->
Before I start on this issue, I need a little more to go on:

1. Which page should change?
2. What does done look like?

Reply in a comment on this issue and I will start, using your answer. I ask only once per ticket."""
STATUS = "<!-- foreman-inator:status ticket=7 -->\nforeman-inator opened PR #12."


def pr(number: int = 12, sha: str = "aaa1", **over: Any) -> dict[str, Any]:
    return {"number": number, "title": f"Fix {number}", "state": "open", "draft": False,
            "html_url": f"https://github.com/{REPO}/pull/{number}", "head": {"sha": sha},
            "user": {"login": BOT}, "body": PR_BODY, "auto_merge": None, **over}


def issue(number: int = 21, **over: Any) -> dict[str, Any]:
    return {"number": number, "title": f"Vague {number}", "state": "open",
            "html_url": f"https://github.com/{REPO}/issues/{number}", **over}


def note(cid: int, body: str, who: str = BOT) -> dict[str, Any]:
    return {"id": cid, "body": body, "user": {"login": who},
            "html_url": f"https://github.com/{REPO}/issues/1#issuecomment-{cid}"}


class FakeGh:
    """``runner`` with canned replies. ``routes[(METHOD, path)]`` is a reply
    object, an ``(exit code, stdout, stderr)`` tuple or an exception."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.routes: dict[tuple[str, str], Any] = {("GET", "user"): {"login": "brooks"}}
        self.repo(REPO)

    def repo(self, repo: str, prs: Any = (), issues: Any = ()) -> None:
        self.routes[("GET", f"repos/{repo}/pulls")] = list(prs)
        self.routes[("GET", f"repos/{repo}/issues")] = list(issues)

    def comments(self, number: int, *rows: Any, repo: str = REPO) -> None:
        self.routes[("GET", f"repos/{repo}/issues/{number}/comments")] = list(rows)

    def __call__(self, argv: list[str], stdin: Optional[str]) -> tuple[int, str, str]:
        method = argv[argv.index("--method") + 1]
        endpoint = next(a for a in argv if a == "user" or a.startswith("repos/"))
        url = urlsplit(endpoint)
        self.calls.append({"argv": argv, "stdin": stdin, "method": method, "path": url.path,
                           "query": parse_qs(url.query),
                           "json": json.loads(stdin) if stdin else None})
        reply = self.routes.get((method, url.path),
                                (1, '{"message": "Not Found"}', "gh: Not Found (HTTP 404)"))
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, tuple):
            return reply
        if isinstance(reply, list):
            page = int(parse_qs(url.query).get("page", ["1"])[0])
            reply = reply[(page - 1) * 100: page * 100]
        return 0, json.dumps(reply), ""

    def made(self, method: str = "") -> list[str]:
        return [f"{c['method']} {c['path']}" for c in self.calls
                if not method or c["method"] == method]


def isolate(tmp_path: Any, monkeypatch: Any) -> tuple[FakeGh, EgressLog]:
    """Settings, ledger and client in ``tmp_path``; foreman ON for REPO, OTHER."""
    monkeypatch.setenv("AGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    monkeypatch.setenv("AGENT_FOREMAN_STATE_PATH", str(tmp_path / "foreman_state.json"))
    monkeypatch.setattr(user_settings, "shell_exported", frozenset())
    for key in (gc.ENABLED_KEY, gc.REPOS_KEY, gc.BOT_LOGIN_KEY, gc.POLL_SECONDS_KEY):
        monkeypatch.delenv(key, raising=False)
    user_settings.write({gc.ENABLED_KEY: "1", gc.REPOS_KEY: json.dumps([REPO, OTHER])})
    ledger = EgressLog(tmp_path / "egress.db", keep_text=True)
    egress_log.set_default_log(ledger)
    fake = FakeGh()
    gc.configure(gc.GitHubClient(fake, find_gh=lambda: "/fake/gh"))
    return fake, ledger


def release(ledger: EgressLog) -> None:
    gc.configure(None)
    egress_log.set_default_log(None)
    ledger.close()


@pytest.fixture
def gh(tmp_path, monkeypatch):
    fake, ledger = isolate(tmp_path, monkeypatch)
    fake.ledger = ledger
    yield fake
    release(ledger)


CALLS = [
    lambda c: c.create_issue(REPO, "t", "b", ["agent"]),
    lambda c: c.comment(REPO, 1, "x"),
    lambda c: c.list_ready_prs(REPO),
    lambda c: c.list_needs_info(REPO),
    lambda c: c.issue_status_comment(REPO, 1),
    lambda c: c.pr_state(REPO, 1),
    lambda c: c.submit_review(REPO, 1, "APPROVE"),
]


# ---- the switch and the list ----------------------------------------------------


def test_off_by_default(gh):
    user_settings.write({gc.ENABLED_KEY: "", gc.REPOS_KEY: ""})
    assert gc.foreman_enabled() is False and gc.foreman_repos() == []
    assert gc.foreman_bot_login() == BOT and gc.foreman_poll_seconds() == 120


@pytest.mark.parametrize("call", CALLS + [lambda c: c.login()])
def test_off_means_no_process(gh, call):
    user_settings.write({gc.ENABLED_KEY: "0"})
    with pytest.raises(gc.GitHubError) as err:
        call(gc.get_client())
    assert err.value.kind == "disabled" and "Settings" in str(err.value)
    assert gh.calls == [] and gh.ledger.rows() == []


@pytest.mark.parametrize("call", CALLS)
def test_unlisted_repo_means_no_process(gh, call):
    user_settings.write({gc.REPOS_KEY: json.dumps([OTHER])})
    with pytest.raises(gc.GitHubError) as err:
        call(gc.get_client())
    assert err.value.kind == "repo_not_listed" and gh.calls == []


@pytest.mark.parametrize("bad", [
    "app", "me/app/x", "me/..", "../app", "./app", "me/app\n", "me/a b", "me/app?x=1",
    "{owner}/{repo}", "", None, 5])
def test_malformed_repo_is_refused(gh, bad):
    with pytest.raises(gc.GitHubError) as err:
        gc.get_client().comment(bad, 1, "x")
    assert err.value.kind in ("invalid", "disabled", "repo_not_listed") and gh.calls == []
    assert gc.valid_repo(bad) is False


@pytest.mark.parametrize("bad", [0, -1, True, "7", 1.0, None, "1/merge"])
def test_malformed_number_is_refused(gh, bad):
    with pytest.raises(gc.GitHubError) as err:
        gc.get_client().comment(REPO, bad, "x")
    assert err.value.kind == "invalid" and gh.calls == []


def test_env_list_and_poll_floor(gh, monkeypatch):
    user_settings.write({gc.REPOS_KEY: "", gc.POLL_SECONDS_KEY: "5"})
    monkeypatch.setenv(gc.REPOS_KEY, "me/app, bad, ME/APP ,me/site")
    assert gc.foreman_repos() == ["me/app", "me/site"]
    assert gc.foreman_poll_seconds() == 60


# ---- what is sent ------------------------------------------------------------------


def test_user_text_is_only_in_the_stdin_json(gh):
    title, body = "--input=/etc/passwd TITLEWORD", "-F x=@/etc/passwd BODYWORD"
    gh.routes[("POST", f"repos/{REPO}/issues")] = {
        "number": 5, "html_url": "u", "labels": [{"name": "agent"}], "user": {"login": "brooks"}}
    gh.routes[("POST", f"repos/{REPO}/issues/5/comments")] = note(1, "", "brooks")
    gh.routes[("POST", f"repos/{REPO}/pulls/5/reviews")] = {"id": 1, "state": "CHANGES_REQUESTED"}
    client = gc.get_client()
    made = client.create_issue(REPO, title, body, ["agent"])
    client.comment(REPO, 5, body)
    client.submit_review(REPO, 5, "REQUEST_CHANGES", body, commit_id="aaa1")
    assert made == {"number": 5, "url": "u", "labels": ["agent"], "author": "brooks"}
    assert [c["json"] for c in gh.calls] == [
        {"title": title, "body": body, "labels": ["agent"]}, {"body": body},
        {"event": "REQUEST_CHANGES", "body": body, "commit_id": "aaa1"}]
    for call in gh.calls:
        assert call["argv"][:2] == ["/fake/gh", "api"] and call["argv"][-2:] == ["--input", "-"]
        assert not any("WORD" in a or "passwd" in a for a in call["argv"])


def test_every_call_leaves_a_ledger_row(gh):
    gh.comments(1, note(3, STATUS))
    client = gc.get_client()
    client.login()
    client.issue_status_comment(REPO, 1)
    with pytest.raises(gc.GitHubError):
        client.pr_state(REPO, 99)
    gh.routes[("POST", f"repos/{REPO}/issues/1/comments")] = subprocess.TimeoutExpired("gh", 30)
    with pytest.raises(gc.GitHubError):
        client.comment(REPO, 1, "héllo")
    rows = gh.ledger.rows()[::-1]
    assert len(rows) == len(gh.calls) == 4
    assert {(r["kind"], r["host"]) for r in rows} == {("github", "api.github.com")}
    assert egress_log.KIND_GITHUB in egress_log.KINDS
    assert [r["tool"] for r in rows] == [
        "github_login", "issue_status_comment", "pr_state", "github_comment"]
    assert [r["note"] for r in rows] == [None, None, "HTTP 404", "failed: timed out"]
    assert rows[0]["bytes_in"] > 0 and rows[3]["bytes_out"] > 0
    assert f"repos/{REPO}/issues/1/comments" in rows[3]["text"]


def test_ledger_keeps_no_text_by_default(gh):
    gh.ledger.keep_text = False
    gh.routes[("POST", f"repos/{REPO}/issues/1/comments")] = note(1, "", "brooks")
    gc.get_client().comment(REPO, 1, "SECRETWORD")
    assert "SECRETWORD" not in json.dumps(gh.ledger.rows())


def test_login_is_cached_then_read_again(gh):
    now = [0.0]
    client = gc.GitHubClient(gh, find_gh=lambda: "gh", clock=lambda: now[0])
    assert client.cached_login() is None and gh.calls == []
    assert client.login() == client.login() == client.cached_login() == "brooks"
    assert len(gh.calls) == 1
    now[0] = gc.LOGIN_TTL_S + 1
    assert client.cached_login() is None
    client.login()
    assert len(gh.calls) == 2


# ---- failures -----------------------------------------------------------------------


def test_gh_missing(gh):
    client = gc.GitHubClient(gh, find_gh=lambda: None)
    with pytest.raises(gc.GitHubError, match="not found") as err:
        client.login()
    assert err.value.kind == "gh_missing" and client.available() is False
    assert gh.calls == [] and gh.ledger.rows() == []


@pytest.mark.parametrize("reply, kind, words", [
    ((4, "", "To get started with GitHub CLI, please run:  gh auth login"),
     "not_signed_in", "gh auth login"),
    ((1, '{"message":"Bad credentials"}', "gh: Bad credentials (HTTP 401)"),
     "not_signed_in", "gh auth login"),
    ((1, '{"message":"Validation Failed","errors":[{"message":"no commits"}]}',
      "gh: Validation Failed (HTTP 422)"), "http", "Validation Failed: no commits"),
    ((1, "", "error connecting to api.github.com"), "failed", "could not reach"),
    ((0, "<html>", ""), "bad_reply", "could not be read"),
    ((0, "[]", ""), "bad_reply", "could not be read"),
    (subprocess.TimeoutExpired("gh", 30), "timeout", "before trying again"),
    (PermissionError("no"), "failed", "PermissionError"),
])
def test_failures_are_clear_errors(gh, reply, kind, words):
    gh.routes[("POST", f"repos/{REPO}/issues/1/comments")] = reply
    with pytest.raises(gc.GitHubError) as err:
        gc.get_client().comment(REPO, 1, "x")
    assert err.value.kind == kind and words in str(err.value)


def test_the_real_runner_has_a_timeout_and_no_shell(monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs, argv=argv)
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr(gc.subprocess, "run", fake_run)
    assert gc._run_gh(["gh", "api"], "body") == (0, "{}", "")
    assert seen["timeout"] == gc.TIMEOUT_S and seen["argv"] == ["gh", "api"]
    assert seen["input"] == "body" and not seen.get("shell")
    gc._run_gh(["gh", "api"], None)
    assert seen["stdin"] is subprocess.DEVNULL


# ---- reads ---------------------------------------------------------------------------


def test_ready_prs_are_the_bots_and_out_of_draft(gh):
    gh.repo(REPO, prs=[
        pr(1), pr(2, draft=True), pr(3, user={"login": "someone"}), pr(4, user=None),
        pr(5, auto_merge={"merge_method": "squash"})])
    got = gc.get_client().list_ready_prs(REPO, "Foreman-Inator[bot]")
    assert [(p["number"], p["auto_merge"]) for p in got] == [(1, False), (5, True)]
    assert got[0] == {"number": 1, "title": "Fix 1", "head_sha": "aaa1", "body": PR_BODY,
                      "html_url": f"https://github.com/{REPO}/pull/1", "auto_merge": False}


def test_lists_read_every_page(gh):
    gh.repo(REPO, prs=[pr(n) for n in range(1, 131)])
    assert len(gc.get_client().list_ready_prs(REPO, BOT)) == 130
    assert len(gh.calls) == 2


def test_needs_info_takes_the_bots_newest_question(gh):
    gh.repo(REPO, issues=[issue(21), issue(22), issue(23, pull_request={})])
    gh.comments(21, note(1, QUESTION), note(5, QUESTION.replace("Which", "What")),
                note(7, STATUS), note(9, QUESTION, who="mallory"))
    gh.comments(22, note(2, "no question here"))
    got = gc.get_client().list_needs_info(REPO)
    assert [(q["number"], q["comment_id"]) for q in got] == [(21, 5)]
    assert "1. What page should change?" in got[0]["question"] and "<!--" not in got[0]["question"]
    assert gh.calls[0]["query"]["labels"] == ["needs-info"]


def test_status_comment(gh):
    gh.comments(11, note(1, QUESTION), note(2, STATUS), note(3, STATUS + "FAKE", who="mallory"))
    gh.comments(12)
    client = gc.get_client()
    assert client.issue_status_comment(REPO, 11) == "foreman-inator opened PR #12."
    assert client.issue_status_comment(REPO, 12) is None


@pytest.mark.parametrize("over, state", [
    ({}, "open"), ({"draft": True}, "draft"), ({"state": "closed"}, "closed"),
    ({"state": "closed", "merged": True}, "merged")])
def test_pr_state(gh, over, state):
    gh.routes[("GET", f"repos/{REPO}/pulls/12")] = pr(**over)
    got = gc.get_client().pr_state(REPO, 12)
    assert (got["state"], got["auto_merge"], got["head_sha"]) == (state, False, "aaa1")


def test_review_events_are_only_the_two(gh):
    for event, body in (("MERGE", "x"), ("COMMENT", "x"), ("REQUEST_CHANGES", " ")):
        with pytest.raises(gc.GitHubError):
            gc.get_client().submit_review(REPO, 1, event, body)
    assert gh.calls == []
    assert not [n for n in dir(gc.GitHubClient) if "merge" in n.lower()]
