"""#154 over the iPhone remote (#85): ``changes <code> <comment>``.

``env`` is test_remote_channel's own fixture (a fixture ``chat.db``, a fake
sender); the last tests run a real orchestrator behind the channel.
"""
from __future__ import annotations

import asyncio

import pytest

from ai.chat_turns import WITHDRAWN
from events import foreman_watcher as fw
from events import remote_channel as rc
from tests.test_foreman_cards import ANSWER, REVIEW, asked, ready, rig  # noqa: F401
from tests.test_github_client import REPO, gh  # noqa: F401
from tests.test_remote_channel import _code, env  # noqa: F401


@pytest.fixture
def on(gh, monkeypatch):  # after ``gh``, which replaces the settings file
    monkeypatch.setenv(rc.ENABLED_KEY, "1")
    monkeypatch.setenv(rc.HANDLE_KEY, "+14155550100")
    monkeypatch.setenv(rc.IDLE_MINUTES_KEY, "10")


def _review(**over):
    return {"args": [], "kwargs": {
        "repo": REPO, "number": 12, "decision": "approve", "comment": "", **over}}


@pytest.fixture
def ch(env, on):  # noqa: F811
    """The fixture's ``submit`` takes two arguments; this one records all."""
    env.calls = []

    def submit(*args):
        env.calls.append(args)
        return True

    env.ch._submit = submit
    return env


def _say(env, text):
    env.db.add(text)
    env.ch.poll_once()
    return env.sent[-1][1]


def test_yes_approves_with_no_edit(ch):
    code = ch.ch.mirror_approval("req_a", "review_pull_request", _review(), summary="PR #12")
    body = ch.sent[-1][1]
    assert (f'Reply "yes {code}" to approve the pull request, "changes {code} <your comment>" '
            f'to request changes, or "no {code}".') in body
    assert "Approving never merges." in body and _code(body) == code
    assert _say(ch, f"yes {code}") == f"{rc.PREFIX}Approved ({code})."
    assert ch.calls == [("req_a", True)]


@pytest.mark.parametrize("text", [
    "changes {c} fix the tests", "Changes {C}: fix the tests ", "changes {c}\nfix the tests"])
def test_changes_requests_changes_with_the_comment(ch, text):
    code = ch.ch.mirror_approval("req_a", "review_pull_request", _review())
    said = _say(ch, text.format(c=code, C=code.upper()))
    assert said == f"{rc.PREFIX}Changes requested ({code})."
    assert ch.calls == [("req_a", True, _review(
        decision="request_changes", comment="fix the tests"))]
    assert ch.ch.pending_codes() == {} and ch.bus.events == []


def test_changes_without_a_comment_resolves_nothing(ch):
    code = ch.ch.mirror_approval("req_a", "review_pull_request", _review())
    assert "Say what to change" in _say(ch, f"changes {code}")
    assert ch.calls == [] and ch.ch.pending_codes() == {code: "req_a"}
    assert ch.bus.events == []


def test_changes_on_another_card_resolves_nothing(ch):
    code = ch.ch.mirror_approval("req_b", "create_reminder", {"args": [], "kwargs": {"title": "x"}})
    assert "only works for a pull request" in _say(ch, f"changes {code} buy oat milk")
    assert ch.calls == [] and ch.ch.pending_codes() == {code: "req_b"}
    assert ch.bus.events == []


@pytest.mark.parametrize("text", [
    "changes are coming tomorrow", "changes", "changes b fix the tests",
    "changes a's title", "Changes to my calendar?"])
def test_other_messages_about_changes_are_chat(ch, text):
    assert ch.ch.mirror_approval("req_a", "review_pull_request", _review()) == "a"
    sent = len(ch.sent)
    ch.db.add(text)
    ch.ch.poll_once()
    assert [e.metadata["text"] for e in ch.bus.events] == [text]
    assert ch.calls == [] and len(ch.sent) == sent and ch.ch.pending_codes() == {"a": "req_a"}


def test_a_card_that_needs_a_comment_refuses_a_bare_yes(ch):
    args = _review(decision="request_changes", auto_merge=True)
    code = ch.ch.mirror_approval("req_a", "review_pull_request", args)
    assert f'"yes {code}"' not in ch.sent[-1][1]
    said = _say(ch, f"yes {code}")
    assert f"changes {code} <your comment>" in said and "Mac" in said
    assert ch.calls == [] and ch.ch.pending_codes() == {code: "req_a"}
    _say(ch, f"no {code}")
    assert ch.calls == [("req_a", False)]


def test_a_comment_card_with_no_text_is_not_mirrored(ch):
    args = {"args": [], "kwargs": {"repo": REPO, "number": 21, "comment": " "}}
    assert ch.ch.mirror_approval("req_a", "comment_on_issue", args) is None
    assert ch.sent == []
    args["kwargs"]["comment"] = "The home page"  # one a chat turn proposed
    assert ch.ch.mirror_approval("req_a", "comment_on_issue", args) == "a"


# ---- the whole way: event -> phone -> GitHub ------------------------------------


@pytest.mark.parametrize("reply, review", [
    ("yes a", {"event": "APPROVE", "commit_id": "aaa1"}),
    ("changes a fix the tests",
     {"event": "REQUEST_CHANGES", "body": "fix the tests", "commit_id": "aaa1"}),
    ("no a", None),
])
def test_the_phone_answers_the_card(gh, env, on, rig, reply, review):  # noqa: F811
    rig.orch.remote_channel = env.ch

    async def scenario():
        env.ch.attach_orchestrator(rig.orch, asyncio.get_running_loop())
        card = await rig.card(ready())
        assert card.timeout_seconds == int(rc.REMOTE_TIMEOUT_S)
        assert "PR #12" in env.sent[0][1] and "glm-5" in env.sent[0][1]
        env.db.add(reply)
        await asyncio.to_thread(env.ch.poll_once)
        await rig.done()

    rig.run(scenario)
    assert gh.made("POST") == ([REVIEW] if review else [])
    if review:
        assert gh.calls[-1]["json"] == review


def test_a_failed_review_is_said_on_the_phone(gh, env, on, rig):  # noqa: F811
    gh.routes[("POST", f"repos/{REPO}/pulls/12/reviews")] = (1, "", "gh: no (HTTP 422)")
    rig.orch.remote_channel = env.ch

    async def scenario():
        env.ch.attach_orchestrator(rig.orch, asyncio.get_running_loop())
        await rig.card(ready())
        env.db.add("yes a")
        await asyncio.to_thread(env.ch.poll_once)
        await rig.done()
        for _ in range(100):
            if "Nothing was posted" in env.sent[-1][1]:
                return
            await asyncio.sleep(0.01)
        raise AssertionError(env.sent)

    rig.run(scenario)


def test_a_question_stays_on_the_mac_and_a_merged_pr_kills_its_code(gh, env, on, rig):  # noqa: F811
    rig.orch.remote_channel = env.ch

    async def scenario():
        rig.answer(await rig.card(asked()), True, comment="The home page")
        await rig.done()
        assert env.sent == [] and gh.made("POST") == [ANSWER]
        await rig.card(ready(), 2)
        assert env.ch.pending_codes()
        rig.orch.withdraw_foreman_card(fw.KIND_READY, REPO, 12)
        await rig.done(2)
        assert env.ch.pending_codes() == {}

    rig.run(scenario)
    assert rig.outcomes()[-1][0] == WITHDRAWN and gh.made("POST") == [ANSWER]
