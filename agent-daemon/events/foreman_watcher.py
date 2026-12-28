"""Watches GitHub for foreman-inator's results, read-only (todo #154).

Every ``AGENT_FOREMAN_POLL_SECONDS`` while foreman-inator is on, for each
repository on the user's list:

* an open pull request by the foreman bot that is out of draft gives one
  ``foreman_pr_ready`` event per (repo, number, head commit), with
  ``metadata = {repo, number, title, url, head_sha, status, model, tier,
  cost, auto_merge}``;
* an open issue labeled ``needs-info`` with a question from the bot gives one
  ``foreman_needs_info`` event per (repo, number, question comment), with
  ``metadata = {repo, number, title, url, question, comment_id}``.

What was announced is kept in ``~/.bot-inator/foreman_state.json`` (0600,
``AGENT_FOREMAN_STATE_PATH`` overrides), so a restart does not announce it
again; :meth:`ForemanWatcher.reannounce_unanswered` (main.py, at start) is the
one exception: a card the user never answered comes back. When a pull request is merged, closed or back in draft, an issue lost
the label or closed, the repository left the list, or foreman-inator was
switched off, the entry is dropped and ``on_cleared(kind, repo, number)`` is
called so an open card can be withdrawn. It is also called just before a new
event for a pull request whose head commit changed (or an issue with a new
question): the older card is about something that is no longer there.

A repository that fails keeps its entries and does not stop the others; the
failure is in ``last_error``. Off, or with an empty list, nothing is sent.

Titles, descriptions, questions and status lines are outside text (#81):
they are cut to a length and shown, never interpreted. Model, tier and cost
come out of the pull request's description by a fixed pattern.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from .event_bus import ContextEvent, EventBus

logger = logging.getLogger(__name__)

EVENT_PR_READY = "foreman_pr_ready"
EVENT_NEEDS_INFO = "foreman_needs_info"
EVENT_TYPES = frozenset({EVENT_PR_READY, EVENT_NEEDS_INFO})

# ``kind`` in ``on_cleared``, and the two lists of a snapshot.
KIND_READY = "ready"
KIND_NEEDS_INFO = "needs_info"
_EVENT_OF = {KIND_READY: EVENT_PR_READY, KIND_NEEDS_INFO: EVENT_NEEDS_INFO}
# The field that makes an entry "the same one as before".
_VERSION_OF = {KIND_READY: "head_sha", KIND_NEEDS_INFO: "comment_id"}

STATE_PATH_ENV = "AGENT_FOREMAN_STATE_PATH"
DEFAULT_TICK = 5.0  # seconds between looks at the settings; no request is sent

MAX_TITLE = 200
MAX_QUESTION = 1500
MAX_STATUS = 300
MAX_FIELD = 80
NOTIFICATION_CHARS = 240

OnCleared = Callable[[str, str, int], None]

# foreman-inator pr/publisher.py ``render_body`` / ``_this_attempt``.
_ATTEMPT_RE = re.compile(
    r"^## This attempt\s*\n+\| Attempt \| Model \| Tier \| Trigger \| Cost \|[ ]*\n"
    r"\|[ \-|]+\|[ ]*\n"
    r"\| [^|\n]+ \| `(?P<model>(?:\\\||[^|`\n])+)` \| (?P<tier>\d) \| [^|\n]+ \| (?P<cost>[^|\n]+) \|",
    re.MULTILINE,
)
_TOTAL_RE = re.compile(
    r"^Total spend on this ticket: (?P<cost>.{1,200}?) over \d+ attempts?\.", re.MULTILINE)
_CLOSES_RE = re.compile(r"^Closes #(\d{1,9})\s*$", re.MULTILINE)
_QUESTION_LINE_RE = re.compile(r"^\d{1,2}\. .+$", re.MULTILINE)


def state_path() -> Path:
    override = os.environ.get(STATE_PATH_ENV, "").strip()
    return Path(override).expanduser() if override else (
        Path.home() / ".bot-inator" / "foreman_state.json")


# ---- outside text ------------------------------------------------------------------


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _line(text: Any, limit: int) -> str:
    """One line of printable text, at most ``limit`` characters."""
    flat = " ".join(str(text or "").split())
    return _cut("".join(ch for ch in flat if ch.isprintable()), limit)


def _block(text: Any, limit: int) -> str:
    kept = "".join(ch for ch in str(text or "") if ch == "\n" or ch.isprintable())
    return _cut(kept.strip(), limit)


def parse_pr_body(body: Any) -> dict[str, Any]:
    """``{model, tier, cost, issue}`` from a foreman-inator description, each
    None when it is not there. ``cost`` is the ticket's total as written
    ("$0.42", or plan credits), else this attempt's."""
    text = str(body or "").replace("\r\n", "\n")
    attempt = _ATTEMPT_RE.search(text)
    total = _TOTAL_RE.search(text)
    closes = _CLOSES_RE.search(text)
    cost = total["cost"] if total else attempt["cost"] if attempt else None
    return {
        "model": _line(attempt["model"].replace("\\|", "|"), MAX_FIELD) if attempt else None,
        "tier": int(attempt["tier"]) if attempt else None,
        "cost": _line(cost, MAX_FIELD) if cost else None,
        "issue": int(closes.group(1)) if closes else None,
    }


def question_text(comment: Any) -> str:
    """The numbered questions of the bot's comment, without its fixed
    wording; the whole comment when there are none."""
    text = str(comment or "").replace("\r\n", "\n")
    asked = _QUESTION_LINE_RE.findall(text)
    return _block("\n".join(asked) if asked else text, MAX_QUESTION)


def _url(value: Any, repo: str, kind: str, number: int) -> str:
    text = str(value or "")
    if text.startswith("https://github.com/") and text.isprintable() and " " not in text:
        return text[:500]
    return f"https://github.com/{repo}/{kind}/{number}"


# ---- the watcher ---------------------------------------------------------------------


def _key(repo: str, number: int) -> str:
    return f"{repo.lower()}#{number}"


class ForemanWatcher:
    """See the module doc. ``on_cleared`` may be set after construction; it
    runs on the watcher's (or the route's) thread, not the event loop."""

    def __init__(
        self,
        bus: EventBus,
        *,
        client: Any = None,
        path: Path | str | None = None,
        on_cleared: Optional[OnCleared] = None,
        tick: float = DEFAULT_TICK,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
    ) -> None:
        self._bus = bus
        self._client = client  # None: ai.github_client.get_client()
        self._path = Path(path).expanduser() if path else state_path()
        self.on_cleared = on_cleared
        self._tick = tick
        self._clock = clock
        self._now = now
        self._poll_lock = threading.Lock()  # one poll at a time
        self._lock = threading.Lock()       # the fields below
        self._items: dict[str, dict[str, dict[str, Any]]] = self._load()
        self._last_poll: Optional[str] = None
        self._last_error: Optional[str] = None
        self._next_due = 0.0
        self._started_once = False
        # Entries from the state file (an earlier run); see reannounce_unanswered.
        self._restored = {(kind, key) for kind, items in self._items.items() for key in items}
        self._again: set[tuple[str, str]] = set()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

    # -- listener ------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop_event.clear()
        set_watcher(self)
        self._thread = threading.Thread(target=self._run, name="ForemanWatcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=5.0)
        if get_watcher() is self:
            set_watcher(None)

    def _run(self) -> None:
        while not self._stop_event.wait(self._tick):
            try:
                self.check_once()
            except Exception as exc:  # never out of the loop
                logger.exception("foreman watcher: check failed")
                self._set_error(f"check failed: {type(exc).__name__}")

    def check_once(self) -> list[ContextEvent]:
        """Poll if it is time to; the events published."""
        from ai import github_client as gc

        if gc.foreman_enabled() and self._started_once and self._clock() < self._next_due:
            return []
        return self.poll()

    # -- one poll --------------------------------------------------------------

    def poll(self) -> list[ContextEvent]:
        """Look at every listed repository now; the events published. Off:
        drops every entry and sends nothing. Never raises."""
        from ai import github_client as gc

        with self._poll_lock:
            if not gc.foreman_enabled():
                self._started_once = False  # switched on again: poll at once
                self._drop_repos_except(())
                self._set_error(None)
                return []
            self._started_once = True
            self._next_due = self._clock() + gc.foreman_poll_seconds()
            repos = gc.foreman_repos()
            self._drop_repos_except(repos)
            events: list[ContextEvent] = []
            errors: list[str] = []
            if repos:
                client = self._client or gc.get_client()
                try:
                    client.login()  # cached; the cards say whose account acts
                except gc.GitHubError as exc:
                    errors.append(str(exc))
                    if exc.kind in ("gh_missing", "not_signed_in"):
                        repos = []  # every other call would say the same
                except Exception as exc:
                    errors.append(f"GitHub login: {type(exc).__name__}")
                bot = gc.foreman_bot_login()
                for repo in repos:
                    for look in (self._look_at_prs, self._look_at_questions):
                        try:
                            look(client, repo, bot, events)
                        except gc.GitHubError as exc:
                            errors.append(f"{repo}: {exc}")
                        except Exception as exc:
                            logger.exception("foreman watcher: %s failed", repo)
                            errors.append(f"{repo}: {type(exc).__name__}")
            with self._lock:
                self._last_poll = self._now().isoformat(timespec="seconds")
            self._set_error("; ".join(dict.fromkeys(errors)) or None)
            return events

    def _look_at_prs(self, client: Any, repo: str, bot: str, events: list[ContextEvent]) -> None:
        found: dict[str, dict[str, Any]] = {}
        for pr in client.list_ready_prs(repo, bot):
            number, sha = pr["number"], str(pr.get("head_sha") or "")
            if not sha:
                continue
            facts = parse_pr_body(pr.get("body"))
            before = self._get(KIND_READY, repo, number)
            if before is not None and before.get("head_sha") == sha:
                status = str(before.get("status") or "")
            else:
                status = self._status_line(client, repo, facts["issue"], bot)
            found[_key(repo, number)] = {
                "repo": repo, "number": number,
                "title": _line(pr.get("title"), MAX_TITLE),
                "url": _url(pr.get("html_url"), repo, "pull", number),
                "head_sha": sha, "status": status,
                "model": facts["model"], "tier": facts["tier"], "cost": facts["cost"],
                "auto_merge": bool(pr.get("auto_merge")),
            }
        self._update(KIND_READY, repo, found, events)

    @staticmethod
    def _status_line(client: Any, repo: str, issue: Optional[int], bot: str) -> str:
        """foreman-inator's status line on the issue; "" when it can't be read
        (the pull request is announced either way)."""
        if not issue:
            return ""
        try:
            return _line(client.issue_status_comment(repo, issue, bot), MAX_STATUS)
        except Exception as exc:
            logger.info("foreman watcher: no status line for %s#%s (%s)", repo, issue,
                        type(exc).__name__)
            return ""

    def _look_at_questions(self, client: Any, repo: str, bot: str,
                           events: list[ContextEvent]) -> None:
        found = {
            _key(repo, row["number"]): {
                "repo": repo, "number": row["number"],
                "title": _line(row.get("title"), MAX_TITLE),
                "url": _url(row.get("html_url"), repo, "issues", row["number"]),
                "question": question_text(row.get("question")),
                "comment_id": row["comment_id"],
            }
            for row in client.list_needs_info(repo, bot)
        }
        self._update(KIND_NEEDS_INFO, repo, found, events)

    # -- entries -----------------------------------------------------------------

    def _get(self, kind: str, repo: str, number: int) -> Optional[dict[str, Any]]:
        with self._lock:
            return self._items[kind].get(_key(repo, number))

    def _update(self, kind: str, repo: str, found: dict[str, dict[str, Any]],
                events: list[ContextEvent]) -> None:
        """Make ``repo``'s entries equal ``found``: announce the new ones,
        clear the ones that are gone."""
        with self._lock:
            before = {k: v for k, v in self._items[kind].items()
                      if v["repo"].lower() == repo.lower()}
        version = _VERSION_OF[kind]
        try:
            for key, old in before.items():
                if key not in found:
                    self._forget(kind, key, old)
            for key, item in found.items():
                old = before.get(key)
                with self._lock:
                    again = (kind, key) in self._again
                if old is None or old.get(version) != item[version] or again:
                    if old is not None:
                        self._cleared(kind, old)
                    event = ContextEvent(event_type=_EVENT_OF[kind], metadata=dict(item))
                    # Push first: if the bus isn't ready it is retried, not lost.
                    self._bus.push_threadsafe(event)
                    events.append(event)
                    with self._lock:
                        self._restored.discard((kind, key))
                        self._again.discard((kind, key))
                with self._lock:
                    now = self._items[kind].get(key)
                    if now and now.get("answered") and now.get(version) == item[version]:
                        item["answered"] = True
                    self._items[kind][key] = item
        finally:
            self._save()

    # -- answers -----------------------------------------------------------------

    def reannounce_unanswered(self) -> None:
        """Announce once more, at the next poll, what an earlier run announced
        and the user never answered: its card was lost when the daemon stopped.
        Called once at start, after ``on_cleared`` is set (which drops a card
        still held for the same item)."""
        with self._lock:
            self._again = {(kind, key) for kind, key in self._restored
                           if not self._items[kind].get(key, {}).get("answered")}
            self._next_due = 0.0

    def mark_answered(self, event: ContextEvent) -> None:
        """The user approved or denied this event's card."""
        meta = event.metadata or {}
        kind = next(k for k, name in _EVENT_OF.items() if name == event.event_type)
        with self._lock:
            item = self._items[kind].get(_key(meta["repo"], meta["number"]))
            if item is None or item.get(_VERSION_OF[kind]) != meta.get(_VERSION_OF[kind]):
                return
            item["answered"] = True
        self._save()

    def _forget(self, kind: str, key: str, item: Mapping[str, Any]) -> None:
        with self._lock:
            self._items[kind].pop(key, None)
        self._cleared(kind, item)

    def _cleared(self, kind: str, item: Mapping[str, Any]) -> None:
        if self.on_cleared is None:
            return
        try:
            self.on_cleared(kind, item["repo"], item["number"])
        except Exception:
            logger.exception("foreman watcher: on_cleared failed")

    def _drop_repos_except(self, repos: Any) -> None:
        keep = {r.lower() for r in repos}
        with self._lock:
            gone = [(kind, key, item) for kind, items in self._items.items()
                    for key, item in items.items() if item["repo"].lower() not in keep]
        for kind, key, item in gone:
            self._forget(kind, key, item)
        if gone:
            self._save()

    def _set_error(self, text: Optional[str]) -> None:
        with self._lock:
            self._last_error = _cut(text, 1000) if text else None

    # -- the state file ------------------------------------------------------------

    def _load(self) -> dict[str, dict[str, dict[str, Any]]]:
        out: dict[str, dict[str, dict[str, Any]]] = {KIND_READY: {}, KIND_NEEDS_INFO: {}}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return out
        for kind, items in out.items():
            rows = data.get(kind) if isinstance(data, dict) else None
            for row in rows if isinstance(rows, list) else []:
                if (isinstance(row, dict) and isinstance(row.get("repo"), str)
                        and isinstance(row.get("number"), int) and row.get(_VERSION_OF[kind])):
                    items[_key(row["repo"], row["number"])] = row
        return out

    def _save(self) -> None:
        with self._lock:
            data = {kind: list(items.values()) for kind, items in self._items.items()}
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".foreman-")
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, indent=1)
                os.replace(tmp, self._path)
            except BaseException:
                os.unlink(tmp)
                raise
        except OSError:
            logger.exception("foreman watcher: saving %s failed", self._path)

    # -- reading -----------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """``{ready: [...], needs_info: [...], last_poll, last_error}`` as of
        the last poll (entries are the events' metadata). Sends nothing."""
        with self._lock:
            return {
                KIND_READY: [dict(i) for i in self._items[KIND_READY].values()],
                KIND_NEEDS_INFO: [dict(i) for i in self._items[KIND_NEEDS_INFO].values()],
                "last_poll": self._last_poll,
                "last_error": self._last_error,
            }

    def known_head(self, repo: str, number: int) -> Optional[str]:
        """The head commit last announced for a pull request, or None."""
        item = self._get(KIND_READY, repo, number)
        return str(item["head_sha"]) if item else None


# ---- the running watcher (set by start / stop) ------------------------------------------

_watcher: Optional[ForemanWatcher] = None


def set_watcher(watcher: Optional[ForemanWatcher]) -> None:
    global _watcher
    _watcher = watcher


def get_watcher() -> Optional[ForemanWatcher]:
    return _watcher


# ---- what the orchestrator says about the events -------------------------------------------


def _facts(meta: Mapping[str, Any]) -> str:
    parts = []
    if meta.get("model"):
        parts.append(str(meta["model"]))
    if meta.get("tier") is not None:
        parts.append(f"tier {meta['tier']}")
    if meta.get("cost"):
        parts.append(f"cost {meta['cost']}")
    return ", ".join(parts)


def describe(event: ContextEvent) -> str:
    """One line for the ``event_received`` thought."""
    meta = event.metadata or {}
    where = f"{meta.get('repo', '?')}#{meta.get('number', '?')}"
    title = meta.get("title") or "(no title)"
    if event.event_type == EVENT_NEEDS_INFO:
        return f"foreman-inator has a question on {where}: {title}"
    facts = _facts(meta)
    return f"Pull request ready for review: {where}: {title}" + (f" ({facts})" if facts else "")


def notification_text(event: ContextEvent) -> tuple[str, str]:
    """``(title, body)`` for the macOS notification."""
    meta = event.metadata or {}
    where = f"{meta.get('repo', '?')}#{meta.get('number', '?')}"
    if event.event_type == EVENT_NEEDS_INFO:
        head, rest = f"Question on {where}", str(meta.get("question") or "")
    else:
        head, rest = f"PR ready: {where}", _facts(meta)
    lines = [str(meta.get("title") or ""), rest]
    return head, _cut("\n".join(x for x in lines if x), NOTIFICATION_CHARS)
