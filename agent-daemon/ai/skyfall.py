"""What bot-inator knows about Skyfall's MCP server (#155).

Skyfall (https://github.com/PycKamil/skyfall) is another app on this Mac that
reads windows and clicks and types in them. It is an ordinary stdio MCP server
(#69), so the approval gate, the injection shield and the privacy rules are the
same as for any other; nothing here skips a card. Its calls differ in ways the
generic client has to know about:

- a call can wait for the user's click in Skyfall, so it gets longer
  (:data:`CALL_TIMEOUT`) and a chat Stop ends it through Skyfall's own ``stop``;
- the screen changes between calls, so the same ``look`` or ``press`` is
  allowed again later in a turn (``ai.repeat_guard``);
- a task takes several calls (:data:`CHAT_MAX_STEPS`);
- calls name a control by an id (``e12``), which says nothing on an approval
  card: :class:`ScreenIds` keeps what ``look`` said each id is.

Checked against the source of Skyfall v0.3.0.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any

CALL_TIMEOUT = 300.0
STOP_GRACE = 10.0
STOP_TOOL = "stop"
CHAT_MAX_STEPS = 14
# These change something, so one that timed out may still have happened.
ACTING_TOOLS = frozenset({"click", "type", "press", "scroll", "drag", "open"})
TIMED_OUT_NOTE = (
    " It may or may not have happened. Look at the window before you decide "
    "what to do; do not simply try again."
)
MAX_LABEL = 120

_ID = r"\[(e\d+)\]"
_CONTROL_RE = re.compile(r"^- " + _ID + r"\s*(.+)$")
_MENU_RE = re.compile(_ID + r"\s*([^\[]+)")


def is_skyfall(command: Any, args: Any) -> bool:
    return Path(str(command or "")).name == "Skyfall" and "--mcp" in list(args or [])


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_LABEL else text[: MAX_LABEL - 1] + "…"


class ScreenIds:
    """What ``look`` said each control id is, for approval cards.

    The words come from the screen. A page can print a line that looks like a
    control's, so an id with two different descriptions in one ``look`` is
    reported as unclear and neither is shown as the truth.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._labels: dict[str, set[str]] = {}

    def clear(self) -> None:
        with self._lock:
            self._labels = {}

    def note_look(self, text: str) -> None:
        app = ""
        seen: dict[str, set[str]] = {}
        for line in text.splitlines():
            if not app and line.startswith("App: "):
                app = _short(line[5:])
                continue
            control = _CONTROL_RE.match(line)
            if control:
                pairs = [(control.group(1), control.group(2))]
            elif line.startswith("Menus: "):
                pairs = [(i, "menu " + name.rstrip(", ")) for i, name in _MENU_RE.findall(line)]
            else:
                continue
            for ident, label in pairs:
                seen.setdefault(ident, set()).add(
                    _short(label) + (f" in {app}" if app else ""))
        with self._lock:
            self._labels.update(seen)

    def describe(self, ident: Any) -> str:
        ident = _short(str(ident))
        with self._lock:
            labels = sorted(self._labels.get(ident, ()))
        if not labels:
            return f"{ident} (not seen in this window yet, so check Skyfall before you approve)"
        if len(labels) > 1:
            return (f"{ident}, which the window describes in {len(labels)} different ways "
                    f"({'; '.join(labels[:3])}), so check the window before you approve")
        return labels[0]


def card_note(tool: str, args: dict[str, Any], ids: ScreenIds) -> str:
    """One plain line for the approval card: what this call would do."""
    target = ids.describe(args["id"]) if args.get("id") else ""
    if tool == "look":
        return f"Read the window of {_short(str(args.get('app') or 'the app in front'))}"
    if tool == "click":
        return f"Click {target}"
    if tool == "type":
        return f"Type the text below into {target}" + (
            ", then press Return" if args.get("submit") else "")
    if tool == "press":
        return f"Press {_short(str(args.get('keys') or ''))} in the app in front"
    if tool == "scroll":
        return f"Scroll {_short(str(args.get('direction') or ''))}" + (f" at {target}" if target else "")
    if tool == "drag":
        return f"Hold the mouse button and move inside {target}"
    if tool == "open":
        return f"Open {_short(str(args.get('app') or args.get('url') or ''))}"
    if tool == "screenshot":
        return f"Take a picture of {_short(str(args.get('app') or 'the app in front'))}"
    return ""
