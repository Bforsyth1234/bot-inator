"""GitHub issues and reviews for foreman-inator, as the user (todo #154).

Four tools over ``ai.github_client`` (the user's own ``gh`` login):

* ``open_github_issue``, ``review_pull_request``, ``comment_on_issue`` change
  GitHub and are approval-gated (invariant 7a). None of them belongs in
  ``tools.READ_ONLY_TOOL_NAMES``.
* ``foreman_status`` is read-only and sends nothing: it returns what
  ``events.foreman_watcher`` saw at its last poll.

Off by default (7c): while foreman-inator is off, or for a repository that is
not on the user's list, every tool returns an error and nothing is sent.

Labels and reviews are made as the user. That matters: foreman-inator ignores
an ``agent`` or ``tier:N`` label that one of its allowed users did not apply.

Nothing here merges. An approval of a pull request that has auto-merge on
would merge it, so that approval is refused and left to the user on GitHub.

These functions never ask for approval; the card is the orchestrator's.
:func:`card_summary` is the card's one line.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Mapping, Optional

from .quit_app import in_tool_sandbox

try:
    from smolagents import tool  # type: ignore
except ImportError:  # pragma: no cover - dep not installed during tests
    def tool(fn):  # type: ignore
        """Fallback no-op decorator when smolagents is unavailable."""
        fn.is_tool = True  # type: ignore[attr-defined]
        return fn

logger = logging.getLogger(__name__)

# Which side of the approval gate each tool sits on.
GATED: frozenset[str] = frozenset(
    {"open_github_issue", "review_pull_request", "comment_on_issue"})
READ_ONLY: frozenset[str] = frozenset({"foreman_status"})
TOOL_NAMES: frozenset[str] = GATED | READ_ONLY

DECISIONS = {"approve": "APPROVE", "request_changes": "REQUEST_CHANGES"}
MAX_CARD_TEXT = 200


GENERATED_TOOL_NOTE = (
    "a generated tool can't post to GitHub: each post needs its own approval card. "
    "Ask the assistant to do it directly."
)
_MENTION_RE = re.compile(r"github_issues|github_client|" + "|".join(sorted(GATED)))


def mentioned_in(source: str) -> bool:
    """A generated tool's source names one of the gated tools or their module.
    Such a tool always loads in the sandbox, trusted or not, where they refuse."""
    return _MENTION_RE.search(source) is not None


def _in_generated_tool() -> bool:
    from ai import egress_log

    return in_tool_sandbox() or egress_log.in_trusted_tool_run()


def _error(exc: Any, **extra: Any) -> dict[str, Any]:
    if isinstance(exc, Exception) and not hasattr(exc, "kind"):  # not a GitHubError
        logger.exception("github_issues: unexpected failure")
        exc = f"failed: {type(exc).__name__}"
    return {"status": "error", "error": str(exc), **extra}


def _gc() -> Any:
    from ai import github_client  # deferred: ai imports tools

    return github_client


def _too_long(text: str) -> Optional[str]:
    limit = _gc().MAX_BODY_CHARS
    return f"the text is too long for GitHub (more than {limit} characters)" \
        if len(text) > limit else None


@tool
def open_github_issue(
    repo: str, title: str, body: str, agent: bool = True, tier: int = 0,
) -> dict[str, Any]:
    """Open one issue on GitHub, by default for the coding agent to work on.

    The issue and its labels are made by the user's own GitHub account. With
    ``agent`` the issue gets the label "agent", and foreman-inator starts
    writing a pull request for it. Say in the body what should change and how
    to tell that it is done. Needs the user's approval. Only works for
    repositories the user listed in Settings.

    Args:
        repo: The repository as "owner/name".
        title: The issue's title, one line.
        body: What should change, and how to tell that it is done.
        agent: True to have foreman-inator work on it, False for a plain issue.
        tier: 0 to let foreman-inator pick the model, or 1 to 3 to set the
            model tier (3 is the strongest and costs the most). Only used
            with ``agent``.

    Returns:
        A dict with ``status`` ("ok" or "error"), ``number``, ``url``,
        ``labels`` (the labels GitHub kept) and ``labeled_as`` (the GitHub
        account that opened and labeled it). A ``warning`` means the issue
        exists but a label is missing: do not open it again.
    """
    if _in_generated_tool():
        return _error(GENERATED_TOOL_NOTE)
    gc = _gc()
    agent = True if agent is None else bool(agent)  # smolagents may pass None
    tier = 0 if tier is None else tier
    name = " ".join(str(title or "").split())
    text = str(body or "").strip()
    if not name:
        return _error("title is empty")
    if len(name) > gc.MAX_TITLE_CHARS:
        return _error(f"title is longer than {gc.MAX_TITLE_CHARS} characters")
    if _too_long(text):
        return _error(_too_long(text))
    if isinstance(tier, bool) or tier not in (0, 1, 2, 3):
        return _error("tier must be 0, 1, 2 or 3")
    labels = [gc.AGENT_LABEL] + ([f"tier:{int(tier)}"] if tier else []) if agent else []
    try:
        listed = gc.check_allowed(repo)
        made = gc.get_client().create_issue(listed, name, text, labels)
    except Exception as exc:
        return _error(exc)
    result = {
        "status": "ok", "repo": listed, "number": made["number"], "url": made["url"],
        "labels": made["labels"], "labeled_as": made["author"],
    }
    kept = {label.lower() for label in made["labels"]}
    missing = [label for label in labels if label not in kept]
    if missing:
        result["warning"] = (
            f"The issue was opened, but GitHub did not add {', '.join(missing)}: "
            f"{made['author'] or 'this account'} may not have write access to {listed}."
        )
    return result


@tool
def review_pull_request(
    repo: str, number: int, decision: str, comment: str = "",
) -> dict[str, Any]:
    """Approve a pull request on GitHub, or ask for changes, as the user.

    The review is made by the user's own GitHub account. This never merges:
    merging is the user's own click on GitHub. If the pull request has
    auto-merge on, approving would merge it, so that is refused. Asking for
    changes sends the comment to foreman-inator, which tries again. Needs the
    user's approval. Only works for repositories the user listed in Settings.

    Args:
        repo: The repository as "owner/name".
        number: The pull request's number.
        decision: "approve" or "request_changes".
        comment: What to change. Required for "request_changes", optional for
            "approve".

    Returns:
        A dict with ``status`` ("ok" or "error"), ``decision``, ``url`` and
        ``reviewed_as`` (the GitHub account that made the review).
    """
    if _in_generated_tool():
        return _error(GENERATED_TOOL_NOTE)
    gc = _gc()
    choice = str(decision or "").strip().lower()
    note = str(comment or "").strip()
    if choice not in DECISIONS:
        return _error('decision must be "approve" or "request_changes"')
    if choice == "request_changes" and not note:
        return _error("request_changes needs a comment that says what to change")
    if _too_long(note):
        return _error(_too_long(note))
    try:
        listed = gc.check_allowed(repo)
        client = gc.get_client()
        now = client.pr_state(listed, number)
        if now["state"] in ("merged", "closed"):
            return _error(f"PR #{number} is already {now['state']}", url=now["url"])
        if choice == "approve":
            if now["auto_merge"]:
                return _error(
                    f"PR #{number} has auto-merge on, so approving it would merge it: "
                    "approve it on GitHub yourself", url=now["url"])
            if now["state"] == "draft":
                return _error(f"PR #{number} is still a draft", url=now["url"])
            shown = _known_head(listed, number)
            if shown and shown != now["head_sha"]:
                return _error(
                    f"PR #{number} has new commits since it was shown to the user: wait for "
                    "the next card, or review it on GitHub", url=now["url"])
        made = client.submit_review(
            listed, number, DECISIONS[choice], note, commit_id=now["head_sha"])
    except Exception as exc:
        return _error(exc)
    return {"status": "ok", "repo": listed, "number": number, "decision": choice,
            "url": made["url"] or now["url"], "reviewed_as": made["author"]}


@tool
def comment_on_issue(repo: str, number: int, comment: str) -> dict[str, Any]:
    """Post one comment on a GitHub issue or pull request, as the user.

    Use it to answer a question foreman-inator asked on an issue labeled
    "needs-info"; it starts working once the answer is there. The comment is
    made by the user's own GitHub account. Needs the user's approval. Only
    works for repositories the user listed in Settings.

    Args:
        repo: The repository as "owner/name".
        number: The issue's number.
        comment: The text to post.

    Returns:
        A dict with ``status`` ("ok" or "error"), ``url`` and
        ``commented_as`` (the GitHub account that posted it).
    """
    if _in_generated_tool():
        return _error(GENERATED_TOOL_NOTE)
    gc = _gc()
    text = str(comment or "").strip()
    if not text:
        return _error("comment is empty")
    if _too_long(text):
        return _error(_too_long(text))
    try:
        listed = gc.check_allowed(repo)
        made = gc.get_client().comment(listed, number, text)
    except Exception as exc:
        return _error(exc)
    return {"status": "ok", "repo": listed, "number": number, "url": made["url"],
            "commented_as": made["author"]}


@tool
def foreman_status(repo: str = "") -> dict[str, Any]:
    """Show what foreman-inator is waiting on the user for: pull requests ready
    for review and issues with an open question.

    Read-only, and it sends nothing: this is what was seen at the last check
    of GitHub (``last_poll``). Titles and questions are other people's text.

    Args:
        repo: One repository as "owner/name", or "" for all of them.

    Returns:
        A dict with ``status`` ("ok" or "error"), ``ready`` (pull requests:
        repo, number, title, url, status, model, tier, cost, auto_merge),
        ``needs_info`` (issues: repo, number, title, url, question),
        ``last_poll`` and ``last_error``.
    """
    from events import foreman_watcher

    try:
        listed = _gc().check_allowed(str(repo).strip() or None)
    except Exception as exc:
        return _error(exc)
    watcher = foreman_watcher.get_watcher()
    if watcher is None:
        return _error("the GitHub check is not running")
    seen = watcher.snapshot()
    for kind in (foreman_watcher.KIND_READY, foreman_watcher.KIND_NEEDS_INFO):
        seen[kind] = [
            {k: v for k, v in item.items() if k not in ("head_sha", "comment_id", "answered")}
            for item in seen[kind] if not listed or item["repo"].lower() == listed.lower()
        ]
    return {"status": "ok", **seen}


def _known_head(repo: str, number: int) -> Optional[str]:
    from events import foreman_watcher

    watcher = foreman_watcher.get_watcher()
    return watcher.known_head(repo, number) if watcher else None


# ---- the card --------------------------------------------------------------------------


def _short(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= MAX_CARD_TEXT else text[: MAX_CARD_TEXT - 1].rstrip() + "…"


def card_summary(tool_name: str, kwargs: Optional[Mapping[str, Any]]) -> str:
    """The approval card's line for one of the gated tools, "" for any other.
    Sends nothing: the login is the one the watcher last read."""
    args = kwargs or {}
    if tool_name not in GATED:
        return ""
    login = _gc().get_client().cached_login()
    who = f"as {login}" if login else "as your own GitHub account"
    repo, number = _short(args.get("repo")), _short(args.get("number"))
    if tool_name == "open_github_issue":
        labels = ""
        if args.get("agent") is None or args.get("agent"):
            tier = args.get("tier") or 0
            labels = " labeled agent" + (f" and tier:{_short(tier)}" if tier else "")
        return f"Open an issue in {repo}{labels}, {who}: {_short(args.get('title'))}"
    note = _short(args.get("comment"))
    if tool_name == "comment_on_issue":
        return f"Comment on #{number} in {repo}, {who}: {note}"
    decision = str(args.get("decision") or "").strip().lower()
    if decision == "approve":
        return f"Approve PR #{number} in {repo}" + (f": {note}" if note else "")
    if decision == "request_changes":
        return f"Request changes on PR #{number} in {repo}: {note}"
    return f"Review PR #{number} in {repo} ({_short(args.get('decision'))})"


def _note_for(tool_obj: Any) -> Any:
    """The orchestrator's ``card_note`` hook (#102): :func:`card_summary` of the call."""
    name, params = tool_obj.name, list(tool_obj.inputs)

    def card_note(*args: Any, **kwargs: Any) -> str:
        return card_summary(name, {**dict(zip(params, args)), **kwargs})

    return card_note


for _tool in (open_github_issue, review_pull_request, comment_on_issue):
    if hasattr(_tool, "inputs"):  # a smolagents tool, not the fallback decorator
        _tool.card_note = _note_for(_tool)  # type: ignore[attr-defined]


__all__ = [
    "GATED", "READ_ONLY", "TOOL_NAMES", "card_summary", "comment_on_issue",
    "foreman_status", "open_github_issue", "review_pull_request",
]
