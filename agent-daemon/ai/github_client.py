"""GitHub through the user's own ``gh`` CLI, for foreman-inator (todo #154).

foreman-inator turns a GitHub issue labeled ``agent`` into a pull request.
bot-inator is an optional client of it and talks only to GitHub, never to the
foreman worker.

Rules (#154 decisions, binding):

* NO TOKEN HERE. Every call is ``gh api ...``, run as an argv list (never a
  shell string) with the login the user already gave ``gh``. So every write
  (issue, label, review, comment) is made as the user, not as a bot.
* USER TEXT IS NEVER IN ARGV. Request bodies go to ``--input -`` on stdin as
  JSON. argv holds fixed words, a checked ``owner/name`` and whole numbers.
* OFF BY DEFAULT (invariant 7c). :func:`check_allowed` runs before every
  call: foreman must be on (``AGENT_FOREMAN``) and the repo must be on the
  user's list. Otherwise ``gh`` is not started at all.
* LEDGER (#82): one ``github`` row per call, read or write
  (``egress_log.record_github``).
* NOTHING HERE MERGES. There is no merge method and no auto-merge method.

Every failure is a :class:`GitHubError` with a message that is safe to show.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

# ---- settings (read live) -------------------------------------------------------

ENABLED_KEY = "AGENT_FOREMAN"                    # "1" on, anything else off
REPOS_KEY = "AGENT_FOREMAN_REPOS"                # JSON list (or comma list) of owner/name
BOT_LOGIN_KEY = "AGENT_FOREMAN_BOT_LOGIN"
POLL_SECONDS_KEY = "AGENT_FOREMAN_POLL_SECONDS"

# foreman-inator worker_run.py: ``<app_slug>[bot]``, this when no slug is set.
DEFAULT_BOT_LOGIN = "foreman-inator[bot]"
DEFAULT_POLL_SECONDS = 120
MIN_POLL_SECONDS = 60
MAX_POLL_SECONDS = 86_400

# ---- names from foreman-inator's source ------------------------------------------

AGENT_LABEL = "agent"                # github/poller.py AGENT_LABEL
NEEDS_INFO_LABEL = "needs-info"      # tickets/clarify.py NEEDS_INFO_LABEL
QUESTION_MARKER = "<!-- foreman-inator:needs-info ticket="  # tickets/clarify.py
STATUS_MARKER = "<!-- foreman-inator:status ticket="        # worker_status_comment.py

# ---- limits ----------------------------------------------------------------------

API_HOST = "api.github.com"
API_VERSION = "2022-11-28"
TIMEOUT_S = 30.0
PER_PAGE = 100
MAX_PAGES = 10
LOGIN_TTL_S = 600.0
MAX_TITLE_CHARS = 256      # GitHub's own limits
MAX_BODY_CHARS = 65_536

REVIEW_EVENTS = ("APPROVE", "REQUEST_CHANGES")

OFF_MESSAGE = "foreman-inator is off: turn it on in Settings and add the repository there"

_REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_BOT_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,98})(?:\[bot\])?")
_HTML_COMMENT_RE = re.compile(r"<!--.*?(?:-->|$)", re.DOTALL)
_HTTP_STATUS_RE = re.compile(r"\(HTTP (\d{3})\)")
# The daemon started by the app has a short PATH without Homebrew.
_GH_FALLBACKS = ("/opt/homebrew/bin/gh", "/usr/local/bin/gh")

Runner = Callable[[list[str], Optional[str]], tuple[int, str, str]]


class GitHubError(Exception):
    """A failure with a message that is safe to show. ``kind`` is one of
    ``disabled``, ``repo_not_listed``, ``invalid``, ``gh_missing``,
    ``not_signed_in``, ``timeout``, ``not_found``, ``http``, ``failed``,
    ``bad_reply``."""

    def __init__(self, message: str, kind: str = "failed", status: Optional[int] = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status


# ---- settings accessors ------------------------------------------------------------


def _setting(key: str, default: str) -> str:
    """Shell export, then the settings file (read live), then .env, then default."""
    import user_settings  # noqa: WPS433 (top-level daemon module)

    if key not in user_settings.shell_exported:
        saved = user_settings.read().get(key)
        if saved:
            return saved
    return os.environ.get(key) or default


def valid_repo(repo: Any) -> bool:
    """``owner/name`` and nothing else (``.`` and ``..`` would walk the API path)."""
    if not isinstance(repo, str) or not _REPO_RE.fullmatch(repo):
        return False
    return not any(part in (".", "..") for part in repo.split("/"))


def valid_bot_login(login: Any) -> bool:
    return isinstance(login, str) and _BOT_RE.fullmatch(login) is not None


def foreman_enabled() -> bool:
    """Live read of the switch (default off)."""
    return _setting(ENABLED_KEY, "0").strip() == "1"


def foreman_locked() -> bool:
    """True when the switch is exported in the daemon's shell."""
    import user_settings  # noqa: WPS433

    return ENABLED_KEY in user_settings.shell_exported


def foreman_repos() -> list[str]:
    """The user's ``owner/name`` list; anything malformed is dropped."""
    raw = _setting(REPOS_KEY, "").strip()
    try:
        items = json.loads(raw) if raw.startswith("[") else raw.split(",")
    except ValueError:
        items = []
    out: list[str] = []
    for item in items:
        repo = item.strip() if isinstance(item, str) else ""
        if valid_repo(repo) and repo.lower() not in {r.lower() for r in out}:
            out.append(repo)
    return out


def foreman_bot_login() -> str:
    login = _setting(BOT_LOGIN_KEY, DEFAULT_BOT_LOGIN).strip()
    return login if valid_bot_login(login) else DEFAULT_BOT_LOGIN


def foreman_poll_seconds() -> int:
    try:
        seconds = int(_setting(POLL_SECONDS_KEY, str(DEFAULT_POLL_SECONDS)))
    except ValueError:
        return DEFAULT_POLL_SECONDS
    return max(MIN_POLL_SECONDS, min(MAX_POLL_SECONDS, seconds))


def check_allowed(repo: Any = None) -> str:
    """The listed spelling of ``repo`` (``""`` for a call with no repo), or
    :class:`GitHubError` when this call must not be made. Sends nothing."""
    if repo is not None and not valid_repo(repo):
        raise GitHubError('repo must be "owner/name"', "invalid")
    if not foreman_enabled():
        raise GitHubError(OFF_MESSAGE, "disabled")
    if repo is None:
        return ""
    for listed in foreman_repos():
        if listed.lower() == repo.lower():
            return listed
    raise GitHubError(
        f"{repo} is not on the foreman-inator repository list: add it in Settings",
        "repo_not_listed",
    )


# ---- small helpers -----------------------------------------------------------------


def _number(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise GitHubError("number must be a positive whole number", "invalid")
    return value


def _same_login(a: Any, b: Any) -> bool:
    return isinstance(a, str) and isinstance(b, str) and a.lower() == b.lower()


def _login_of(row: Any) -> str:
    user = row.get("user") if isinstance(row, dict) else None
    return str(user.get("login") or "") if isinstance(user, dict) else ""


def strip_markers(text: Any) -> str:
    """``text`` without HTML comments (foreman-inator's hidden markers)."""
    return _HTML_COMMENT_RE.sub("", str(text or "")).strip()


def find_gh() -> Optional[str]:
    """Path of the ``gh`` binary, or None. Runs nothing."""
    found = shutil.which("gh")
    if found:
        return found
    return next((p for p in _GH_FALLBACKS if os.access(p, os.X_OK)), None)


def _run_gh(argv: list[str], stdin_text: Optional[str]) -> tuple[int, str, str]:
    """The real runner. Tests replace it; nothing else here starts a process."""
    env = {**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1",
           "NO_COLOR": "1"}
    feed: dict[str, Any] = (
        {"stdin": subprocess.DEVNULL} if stdin_text is None else {"input": stdin_text}
    )
    proc = subprocess.run(
        argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=TIMEOUT_S, env=env, check=False, **feed,
    )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _api_message(stdout: str) -> str:
    """GitHub's own error text from an error reply, on one line."""
    try:
        data = json.loads(stdout)
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    parts = [str(data.get("message") or "")]
    for err in data.get("errors") or []:
        text = err.get("message") or err.get("code") if isinstance(err, dict) else err
        if text:
            parts.append(str(text))
    return " ".join(": ".join(p for p in parts if p).split())[:300]


# ---- the client ----------------------------------------------------------------------


class GitHubClient:
    """The few GitHub calls the foreman-inator integration needs.

    ``runner(argv, stdin_text) -> (returncode, stdout, stderr)`` starts
    ``gh``; ``find_gh() -> path or None`` locates it. Tests pass fakes.
    """

    def __init__(
        self,
        runner: Optional[Runner] = None,
        *,
        find_gh: Callable[[], Optional[str]] = find_gh,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._runner = runner or _run_gh
        self._find_gh = find_gh
        self._clock = clock
        self._login: Optional[tuple[str, float]] = None

    # -- one call ------------------------------------------------------------

    def _call(self, op: str, method: str, endpoint: str, payload: Any = None,
              *, repo: Optional[str] = None) -> Any:
        """One ``gh api`` request and its ledger row; the parsed JSON reply."""
        check_allowed(repo)  # the last gate, whatever the caller checked
        gh = self._find_gh()
        if gh is None:
            raise GitHubError(
                "the GitHub CLI (gh) was not found: install it, then run `gh auth login`",
                "gh_missing",
            )
        argv = [gh, "api", "--hostname", "github.com", "--method", method,
                "-H", "Accept: application/vnd.github+json",
                "-H", f"X-GitHub-Api-Version: {API_VERSION}", endpoint]
        stdin_text = None
        if payload is not None:
            stdin_text = json.dumps(payload)
            argv += ["--input", "-"]
        try:
            code, out, err = self._runner(argv, stdin_text)
        except FileNotFoundError:
            raise GitHubError("the GitHub CLI (gh) could not be started", "gh_missing") from None
        except subprocess.TimeoutExpired:
            self._record(op, endpoint, stdin_text, "", "failed: timed out")
            hint = "" if method == "GET" else (
                "; it may have gone through, so look on GitHub before trying again")
            raise GitHubError(f"GitHub did not answer in time{hint}", "timeout") from None
        except Exception as exc:
            self._record(op, endpoint, stdin_text, "", f"failed: {type(exc).__name__}")
            raise GitHubError(f"gh failed: {type(exc).__name__}") from exc
        if code != 0:
            error = self._failure(code, out, err)
            self._record(op, endpoint, stdin_text, out,
                         f"HTTP {error.status}" if error.status else f"failed: {error.kind}")
            raise error
        self._record(op, endpoint, stdin_text, out, None)
        try:
            return json.loads(out)
        except ValueError:
            raise GitHubError("GitHub's reply could not be read", "bad_reply") from None

    @staticmethod
    def _failure(code: int, out: str, err: str) -> GitHubError:
        match = _HTTP_STATUS_RE.search(err)
        status = int(match.group(1)) if match else None
        if code == 4 or status == 401:  # `gh help exit-codes`: 4 = needs auth
            return GitHubError(
                "the GitHub CLI is not signed in: run `gh auth login` in a terminal",
                "not_signed_in", status,
            )
        if status is None:
            return GitHubError("gh could not reach GitHub", "failed")
        said = _api_message(out)
        text = f"GitHub answered HTTP {status}" + (f": {said}" if said else "")
        return GitHubError(text, "not_found" if status == 404 else "http", status)

    @staticmethod
    def _record(op: str, endpoint: str, sent: Optional[str], reply: str,
                note: Optional[str]) -> None:
        from ai import egress_log

        egress_log.record_github(
            tool=op, host=API_HOST, bytes_in=len(reply.encode("utf-8")),
            text=endpoint if sent is None else f"{endpoint}\n{sent}", note=note,
        )

    def _list(self, op: str, endpoint: str, *, repo: str) -> list[dict[str, Any]]:
        """Every row of a list endpoint (at most ``MAX_PAGES`` pages)."""
        rows: list[dict[str, Any]] = []
        joiner = "&" if "?" in endpoint else "?"
        for page in range(1, MAX_PAGES + 1):
            got = self._call(op, "GET", f"{endpoint}{joiner}per_page={PER_PAGE}&page={page}",
                             repo=repo)
            if not isinstance(got, list):
                raise GitHubError("GitHub's reply could not be read", "bad_reply")
            rows += [r for r in got if isinstance(r, dict)]
            if len(got) < PER_PAGE:
                break
        return rows

    def _object(self, op: str, method: str, endpoint: str, payload: Any = None,
                *, repo: Optional[str] = None) -> dict[str, Any]:
        got = self._call(op, method, endpoint, payload, repo=repo)
        if not isinstance(got, dict):
            raise GitHubError("GitHub's reply could not be read", "bad_reply")
        return got

    # -- who -----------------------------------------------------------------

    def available(self) -> bool:
        """The ``gh`` binary was found. Makes no call."""
        return self._find_gh() is not None

    def cached_login(self) -> Optional[str]:
        """The login from the last :meth:`login`, while fresh. Makes no call."""
        if self._login is None or self._clock() - self._login[1] > LOGIN_TTL_S:
            return None
        return self._login[0]

    def login(self) -> str:
        """The GitHub account ``gh`` is signed in to (cached for 10 minutes)."""
        cached = self.cached_login()
        if cached:
            check_allowed()
            return cached
        name = str(self._object("github_login", "GET", "user").get("login") or "")
        if not name:
            raise GitHubError("GitHub's reply could not be read", "bad_reply")
        self._login = (name, self._clock())
        return name

    # -- issues ----------------------------------------------------------------

    def create_issue(self, repo: str, title: str, body: str = "",
                     labels: Any = ()) -> dict[str, Any]:
        """One new issue: ``{number, url, labels, author}``. ``labels`` is what
        GitHub kept: it drops labels, without an error, when the user has no
        write access to the repo. ``author`` is the account that made it."""
        repo = check_allowed(repo)
        wanted = [str(label) for label in labels or ()]
        payload: dict[str, Any] = {"title": str(title), "body": str(body or "")}
        if wanted:
            payload["labels"] = wanted
        got = self._object("create_issue", "POST", f"repos/{repo}/issues", payload, repo=repo)
        kept = [label.get("name") if isinstance(label, dict) else label
                for label in got.get("labels") or []]
        return {
            "number": got.get("number"),
            "url": str(got.get("html_url") or ""),
            "labels": [str(name) for name in kept if name],
            "author": _login_of(got),
        }

    def comment(self, repo: str, number: int, body: str) -> dict[str, Any]:
        """One comment on an issue or pull request: ``{id, url, author}``."""
        repo, number = check_allowed(repo), _number(number)
        got = self._object("github_comment", "POST", f"repos/{repo}/issues/{number}/comments",
                           {"body": str(body)}, repo=repo)
        return {"id": got.get("id"), "url": str(got.get("html_url") or ""),
                "author": _login_of(got)}

    def _bot_comment(self, op: str, repo: str, number: int, bot_login: str,
                     marker: str) -> Optional[dict[str, Any]]:
        """The bot's newest comment with ``marker``. Someone else quoting the
        marker does not count."""
        rows = [
            c for c in self._list(op, f"repos/{repo}/issues/{number}/comments", repo=repo)
            if _same_login(_login_of(c), bot_login) and marker in str(c.get("body") or "")
            and isinstance(c.get("id"), int)
        ]
        if not rows:
            return None
        newest = max(rows, key=lambda c: c["id"])
        return {"id": newest["id"], "text": strip_markers(newest.get("body")),
                "url": str(newest.get("html_url") or "")}

    def list_needs_info(self, repo: str, bot_login: Optional[str] = None) -> list[dict[str, Any]]:
        """Open issues labeled ``needs-info`` with the bot's question:
        ``{number, title, html_url, comment_id, question}``. An issue without
        a question from the bot is left out."""
        repo = check_allowed(repo)
        bot = bot_login or foreman_bot_login()
        out = []
        for issue in self._list(
            "list_needs_info", f"repos/{repo}/issues?state=open&labels={NEEDS_INFO_LABEL}",
            repo=repo,
        ):
            number = issue.get("number")
            if "pull_request" in issue or not isinstance(number, int):
                continue
            asked = self._bot_comment("list_needs_info", repo, number, bot, QUESTION_MARKER)
            if asked is None:
                continue
            out.append({"number": number, "title": str(issue.get("title") or ""),
                        "html_url": str(issue.get("html_url") or ""),
                        "comment_id": asked["id"], "question": asked["text"]})
        return out

    def issue_status_comment(self, repo: str, number: int,
                             bot_login: Optional[str] = None) -> Optional[str]:
        """foreman-inator's one status line on an issue, or None."""
        repo, number = check_allowed(repo), _number(number)
        found = self._bot_comment("issue_status_comment", repo, number,
                                  bot_login or foreman_bot_login(), STATUS_MARKER)
        return found["text"] if found else None

    # -- pull requests -----------------------------------------------------------

    def list_ready_prs(self, repo: str, bot_login: Optional[str] = None) -> list[dict[str, Any]]:
        """Open pull requests by the bot that are out of draft: ``{number,
        title, html_url, head_sha, body, auto_merge}``."""
        repo = check_allowed(repo)
        bot = bot_login or foreman_bot_login()
        return [
            {"number": pr["number"], "title": str(pr.get("title") or ""),
             "html_url": str(pr.get("html_url") or ""),
             "head_sha": str((pr.get("head") or {}).get("sha") or ""),
             "body": str(pr.get("body") or ""), "auto_merge": bool(pr.get("auto_merge"))}
            for pr in self._list("list_ready_prs", f"repos/{repo}/pulls?state=open", repo=repo)
            if isinstance(pr.get("number"), int) and not pr.get("draft")
            and pr.get("state", "open") == "open" and _same_login(_login_of(pr), bot)
        ]

    def pr_state(self, repo: str, number: int) -> dict[str, Any]:
        """``{state, auto_merge, head_sha, url}``; ``state`` is ``open``,
        ``draft``, ``closed`` or ``merged``."""
        repo, number = check_allowed(repo), _number(number)
        pr = self._object("pr_state", "GET", f"repos/{repo}/pulls/{number}", repo=repo)
        if pr.get("merged") or pr.get("merged_at"):
            state = "merged"
        elif pr.get("state") != "open":
            state = "closed"
        else:
            state = "draft" if pr.get("draft") else "open"
        return {"state": state, "auto_merge": bool(pr.get("auto_merge")),
                "head_sha": str((pr.get("head") or {}).get("sha") or ""),
                "url": str(pr.get("html_url") or "")}

    def submit_review(self, repo: str, number: int, event: str, body: str = "",
                      *, commit_id: str = "") -> dict[str, Any]:
        """One review, ``APPROVE`` or ``REQUEST_CHANGES``: ``{id, state, url,
        author}``. ``commit_id`` ties it to the commit that was looked at."""
        repo, number = check_allowed(repo), _number(number)
        if event not in REVIEW_EVENTS:
            raise GitHubError("event must be APPROVE or REQUEST_CHANGES", "invalid")
        if event == "REQUEST_CHANGES" and not str(body or "").strip():
            raise GitHubError("requesting changes needs a comment", "invalid")
        payload = {"event": event}
        if str(body or "").strip():
            payload["body"] = str(body)
        if commit_id:
            payload["commit_id"] = commit_id
        got = self._object("submit_review", "POST", f"repos/{repo}/pulls/{number}/reviews",
                           payload, repo=repo)
        return {"id": got.get("id"), "state": str(got.get("state") or ""),
                "url": str(got.get("html_url") or ""), "author": _login_of(got)}


# ---- process-wide client ---------------------------------------------------------------

_client: Optional[GitHubClient] = None
_client_lock = threading.Lock()


def configure(client: Optional[GitHubClient]) -> None:
    """Replace the process-wide client; None goes back to the real ``gh``."""
    global _client
    with _client_lock:
        _client = client


def get_client() -> GitHubClient:
    global _client
    with _client_lock:
        if _client is None:
            _client = GitHubClient()
        return _client
