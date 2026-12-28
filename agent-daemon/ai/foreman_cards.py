"""The cards for what foreman-inator is waiting on the user for (todo #154).

``events.foreman_watcher`` announces a pull request that is ready for review
or a question on an issue; ``Orchestrator._handle_foreman_event`` shows one
approval card for it, built here. Pure: nothing is sent and no model is asked.

* Pull request ready: ``review_pull_request`` with ``{repo, number,
  decision, comment}``. When auto-merge is on, an approval would merge, so the
  card starts on ``request_changes`` and carries one extra argument,
  ``auto_merge: true``, for the app's card (``ForemanReviewSection``). It is
  never passed to the tool (:func:`call_kwargs`).
* Question: ``comment_on_issue`` with ``{repo, number, comment: ""}``; the
  user types the answer on the card.

The user's edit may change ``decision`` and ``comment`` only. ``repo`` and
``number`` come from the event, whatever an answer says.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional

from events import foreman_watcher as fw
from events.event_bus import ContextEvent

EDITABLE = ("decision", "comment")
AUTO_MERGE_ARG = "auto_merge"
AUTO_MERGE_LINE = (
    "Auto-merge is on, so approving would merge it: approve it on GitHub "
    "yourself, or request changes here."
)
KIND_OF = {fw.EVENT_PR_READY: fw.KIND_READY, fw.EVENT_NEEDS_INFO: fw.KIND_NEEDS_INFO}
EVENT_OF = {kind: name for name, kind in KIND_OF.items()}


def key_of(kind: str, repo: Any, number: Any) -> tuple[str, str, int]:
    return kind, str(repo).lower(), int(number)


def build(event: ContextEvent, *, login: Optional[str] = None) -> dict[str, Any]:
    """Keyword arguments for ``Orchestrator._request_approval``. The Mac card
    shows ``reasoning``; the phone text leads with ``summary`` (it adds the link)."""
    meta = event.metadata or {}
    repo, number = meta["repo"], meta["number"]
    title = meta.get("title") or "(no title)"
    if event.event_type == fw.EVENT_NEEDS_INFO:
        who = f"as {login}" if login else "from your own GitHub account"
        lines = [f"foreman-inator has a question on #{number} in {repo}: {title}", "",
                 str(meta.get("question") or ""), "",
                 f"Your answer is posted as a comment on the issue, {who}."]
        tool, kwargs = "comment_on_issue", {"repo": repo, "number": number, "comment": ""}
    else:
        auto = bool(meta.get("auto_merge"))
        facts = [f"{label}: {meta[key]}" for key, label in
                 (("status", "Status"), ("model", "Model"), ("tier", "Tier"), ("cost", "Cost"))
                 if meta.get(key) not in (None, "")]
        lines = [f"PR #{number} in {repo} is ready for your review: {title}", *facts]
        if auto:
            lines.append(AUTO_MERGE_LINE)
        tool = "review_pull_request"
        kwargs = {"repo": repo, "number": number,
                  "decision": "request_changes" if auto else "approve", "comment": ""}
        if auto:
            kwargs[AUTO_MERGE_ARG] = True
    text = "\n".join(lines).strip()
    url = str(meta.get("url") or "")
    return {"tool_name": tool, "tool_args": {"args": [], "kwargs": kwargs},
            "reasoning": text, "summary": f"{text}\n{url}" if url else text}


def call_kwargs(card: Mapping[str, Any], edited: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """What the approved call runs with: the card's own arguments, with the
    user's ``decision`` and ``comment``."""
    kwargs = {k: v for k, v in card["tool_args"]["kwargs"].items() if k != AUTO_MERGE_ARG}
    changes = (edited or {}).get("kwargs")
    if isinstance(changes, Mapping):
        kwargs.update({k: changes[k] for k in EDITABLE
                       if k in kwargs and isinstance(changes.get(k), str)})
    return kwargs


def outdated(event: ContextEvent) -> str:
    """Why the card is about something that is gone, "" when it is current.
    Checked after the answer: the watcher may have looked in between."""
    watcher = fw.get_watcher()
    if watcher is None or event.event_type != fw.EVENT_PR_READY:
        return ""
    meta = event.metadata or {}
    head = watcher.known_head(meta["repo"], meta["number"])
    if head is None:
        return f"PR #{meta['number']} is no longer waiting for your review"
    if head != meta.get("head_sha"):
        return f"PR #{meta['number']} has new commits since this card: use the next card"
    return ""
