"""#154: ``/api/foreman``, over a fake ``gh``."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import ai  # noqa: F401
import user_settings
from ai import github_client as gc
from events import foreman_watcher as fw
from events.event_bus import EventBus
from routes import foreman as routes_foreman
from tests.test_github_client import (  # noqa: F401  (gh: fixture)
    BOT, OTHER, QUESTION, REPO, gh, issue, note, pr)


@pytest.fixture
def api(gh, monkeypatch):
    bus = EventBus()
    monkeypatch.setattr(bus, "push_threadsafe", lambda event: None)
    fw.set_watcher(fw.ForemanWatcher(bus))
    app = FastAPI()
    app.include_router(routes_foreman.router)
    with TestClient(app) as client:
        yield client
    fw.set_watcher(None)


def test_off_reports_without_calling_github(gh, api):
    user_settings.write({gc.ENABLED_KEY: "", gc.REPOS_KEY: ""})
    want = {
        "enabled": False, "locked": False, "repos": [], "bot_login": BOT, "poll_seconds": 120,
        "gh": {"available": True, "login": None, "error": None},
        "last_poll": None, "last_error": None, "ready": [], "needs_info": []}
    assert api.get("/api/foreman").json() == want
    assert api.post("/api/foreman/poll").json() == want
    assert gh.calls == []


def test_poll_fills_the_lists(gh, api):
    gh.repo(REPO, prs=[pr()], issues=[issue()])
    gh.repo(OTHER)
    gh.comments(21, note(4, QUESTION))
    got = api.post("/api/foreman/poll").json()
    assert got["gh"] == {"available": True, "login": "brooks", "error": None}
    assert got["ready"] == [{
        "repo": REPO, "number": 12, "title": "Fix 12", "status": "",
        "url": f"https://github.com/{REPO}/pull/12", "model": "glm-5", "tier": 2,
        "cost": "$0.31", "auto_merge": False}]
    assert got["needs_info"] == [{
        "repo": REPO, "number": 21, "title": "Vague 21",
        "url": f"https://github.com/{REPO}/issues/21",
        "question": "1. Which page should change?\n2. What does done look like?"}]
    assert got["last_poll"] and got["last_error"] is None
    # switched off: the lists are empty at once, before the watcher's next tick
    off = api.put("/api/foreman", json={"enabled": False}).json()
    assert off["enabled"] is False and off["ready"] == off["needs_info"] == []


def test_gh_problems_are_shown(gh, api):
    gh.routes[("GET", "user")] = (4, "", "")
    got = api.get("/api/foreman").json()["gh"]
    assert got["available"] is True and got["login"] is None and "gh auth login" in got["error"]
    gc.configure(gc.GitHubClient(gh, find_gh=lambda: None))
    got = api.get("/api/foreman").json()["gh"]
    assert got["available"] is False and "not found" in got["error"]


def test_put_saves_and_answers_the_get_shape(gh, api):
    body = {"enabled": True, "repos": [" me/app ", "ME/app", "a/b.c"],
            "bot_login": "foreman-inator-me[bot]", "poll_seconds": 300}
    got = api.put("/api/foreman", json=body).json()
    assert got["repos"] == ["me/app", "a/b.c"] and got["poll_seconds"] == 300
    assert got["bot_login"] == "foreman-inator-me[bot]" and got == api.get("/api/foreman").json()
    assert user_settings.read() == {
        "AGENT_FOREMAN": "1", "AGENT_FOREMAN_REPOS": '["me/app", "a/b.c"]',
        "AGENT_FOREMAN_BOT_LOGIN": "foreman-inator-me[bot]", "AGENT_FOREMAN_POLL_SECONDS": "300"}
    assert api.put("/api/foreman", json={"bot_login": ""}).json()["bot_login"] == BOT


def test_an_emptied_list_stays_empty(gh, api, monkeypatch):
    # startup copied the older list into the environment
    monkeypatch.setenv(gc.REPOS_KEY, json.dumps([REPO]))
    assert api.put("/api/foreman", json={"repos": []}).json()["repos"] == []


@pytest.mark.parametrize("body, word", [
    ({"repos": ["me/app", "https://github.com/me/app"]}, "owner/name"),
    ({"repos": ["me/.."]}, "owner/name"),
    ({"bot_login": "two words"}, "bot_login"),
    ({"poll_seconds": 59}, "poll_seconds"),
    ({"repos": [f"me/r{n}" for n in range(51)]}, "at most"),
])
def test_bad_values_are_422_and_nothing_is_saved(gh, api, body, word):
    before = user_settings.read()
    reply = api.put("/api/foreman", json={"enabled": False, **body})
    assert reply.status_code == 422 and word in reply.json()["detail"]
    assert user_settings.read() == before and gh.calls == []


def test_a_locked_switch_is_not_written(gh, api, monkeypatch):
    monkeypatch.setattr(user_settings, "shell_exported", frozenset({gc.ENABLED_KEY}))
    monkeypatch.setenv(gc.ENABLED_KEY, "1")
    user_settings.write({gc.ENABLED_KEY: "0"})
    got = api.put("/api/foreman", json={"enabled": False, "poll_seconds": 60}).json()
    assert got["enabled"] is True and got["locked"] is True and got["poll_seconds"] == 60
    assert user_settings.read()[gc.ENABLED_KEY] == "0"  # as it was
    monkeypatch.setattr(user_settings, "shell_exported", frozenset({gc.REPOS_KEY}))
    assert api.put("/api/foreman", json={"repos": []}).status_code == 409


def test_poll_without_a_watcher(gh, api):
    fw.set_watcher(None)
    assert api.post("/api/foreman/poll").status_code == 503
    assert api.get("/api/foreman").json()["ready"] == []
