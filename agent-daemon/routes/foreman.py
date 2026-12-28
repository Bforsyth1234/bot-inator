"""foreman-inator settings and what it is waiting for (#154).

- ``GET  /api/foreman``       ``{enabled, locked, repos, bot_login,
  poll_seconds, gh: {available, login, error}, last_poll, last_error,
  ready: [...], needs_info: [...]}``
- ``PUT  /api/foreman``       any of ``enabled``, ``repos``, ``bot_login``,
  ``poll_seconds``; answers the GET shape
- ``POST /api/foreman/poll``  look at GitHub now (only while on); GET shape

While foreman-inator is off no route calls GitHub: ``gh.available`` then only
says that the ``gh`` program was found. A switch exported in the daemon's
shell (``locked``) is not changed. Settings are saved through
``user_settings`` and read live, so no restart is needed. The app-wide
``AuthMiddleware`` (#27) guards every route.

Wiring (main.py): ``app.include_router(foreman_routes.router)``. The running
``ForemanWatcher`` is found through ``events.foreman_watcher.get_watcher()``.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import user_settings
from ai import github_client as gc
from events import foreman_watcher

router = APIRouter(prefix="/api/foreman", tags=["foreman"])

MAX_REPOS = 50
_READY_FIELDS = ("repo", "number", "title", "url", "status", "model", "tier", "cost",
                 "auto_merge")
_NEEDS_INFO_FIELDS = ("repo", "number", "title", "url", "question")


class ForemanUpdate(BaseModel):
    """Omitted fields are left unchanged."""

    enabled: Optional[bool] = None
    repos: Optional[list[str]] = None
    bot_login: Optional[str] = None
    poll_seconds: Optional[int] = None


def _gh_view(enabled: bool) -> dict[str, Any]:
    client = gc.get_client()
    view: dict[str, Any] = {"available": client.available(), "login": None, "error": None}
    if enabled:
        try:
            view["login"] = client.login()
        except gc.GitHubError as exc:
            view["error"] = str(exc)
    return view


def _view() -> dict[str, Any]:
    enabled = gc.foreman_enabled()
    watcher = foreman_watcher.get_watcher()
    seen = watcher.snapshot() if watcher else {}
    # Entries from before a switch-off or a list change are dropped by the
    # watcher's next tick; do not show them until then.
    listed = {r.lower() for r in gc.foreman_repos()} if enabled else set()

    def rows(kind: str, fields: tuple[str, ...]) -> list[dict[str, Any]]:
        return [{f: item.get(f) for f in fields} for item in seen.get(kind, [])
                if item["repo"].lower() in listed]

    return {
        "enabled": enabled,
        "locked": gc.foreman_locked(),
        "repos": gc.foreman_repos(),
        "bot_login": gc.foreman_bot_login(),
        "poll_seconds": gc.foreman_poll_seconds(),
        "gh": _gh_view(enabled),
        "last_poll": seen.get("last_poll"),
        "last_error": seen.get("last_error"),
        "ready": rows(foreman_watcher.KIND_READY, _READY_FIELDS),
        "needs_info": rows(foreman_watcher.KIND_NEEDS_INFO, _NEEDS_INFO_FIELDS),
    }


# Sync defs: FastAPI runs them in a worker thread (they may start ``gh``).


@router.get("")
def get_foreman() -> dict[str, Any]:
    return _view()


def _clean_repos(repos: list[str]) -> list[str]:
    out: list[str] = []
    for raw in repos:
        repo = raw.strip()
        if not gc.valid_repo(repo):
            raise HTTPException(
                status_code=422, detail=f'"{repo[:100]}" is not a repository: use "owner/name"')
        if repo.lower() not in {r.lower() for r in out}:
            out.append(repo)
    if len(out) > MAX_REPOS:
        raise HTTPException(status_code=422, detail=f"at most {MAX_REPOS} repositories")
    return out


@router.put("")
def put_foreman(body: ForemanUpdate) -> dict[str, Any]:
    updates: dict[str, str] = {}
    if body.enabled is not None and not gc.foreman_locked():
        # Stored as "1"/"0" (never removed) so an explicit "off" sticks.
        updates[gc.ENABLED_KEY] = "1" if body.enabled else "0"
    if body.repos is not None:
        # "[]" and not "": an empty value would bring an older list back.
        updates[gc.REPOS_KEY] = json.dumps(_clean_repos(body.repos))
    if body.bot_login is not None:
        login = body.bot_login.strip() or gc.DEFAULT_BOT_LOGIN
        if not gc.valid_bot_login(login):
            raise HTTPException(
                status_code=422,
                detail='bot_login must be a GitHub login such as "foreman-inator[bot]"')
        updates[gc.BOT_LOGIN_KEY] = login
    if body.poll_seconds is not None:
        if not gc.MIN_POLL_SECONDS <= body.poll_seconds <= gc.MAX_POLL_SECONDS:
            raise HTTPException(
                status_code=422,
                detail=f"poll_seconds must be {gc.MIN_POLL_SECONDS} to {gc.MAX_POLL_SECONDS}")
        updates[gc.POLL_SECONDS_KEY] = str(body.poll_seconds)
    locked = sorted(k for k in updates if k in user_settings.shell_exported)
    if locked:
        raise HTTPException(
            status_code=409,
            detail=f"{', '.join(locked)} is set in the daemon's shell; unset it there first")
    if updates:
        try:
            user_settings.write(updates)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
    return _view()


@router.post("/poll")
def poll_foreman() -> dict[str, Any]:
    if gc.foreman_enabled():
        watcher = foreman_watcher.get_watcher()
        if watcher is None:
            raise HTTPException(status_code=503, detail="the GitHub check is not running")
        watcher.poll()
    return _view()
