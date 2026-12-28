"""#155: Skyfall over MCP, against ``fixtures/fake_skyfall/Skyfall`` (a stdio
server that speaks as Skyfall v0.3.0's relay does)."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

import ai  # noqa: F401  - must precede ``tools`` (circular import)
from ai import chat_turns, privacy, repeat_guard, skyfall
from ai.mcp_client import McpManager, attach_to_orchestrator
from ai.taint import TurnTaint
from tests.test_evals import _scripted_model
from tests.test_mcp_client import _fake_orchestrator, bus_loop  # noqa: F401

FAKE = str(Path(__file__).parent / "fixtures" / "fake_skyfall" / "Skyfall")


@pytest.fixture
def sky(tmp_path: Path):
    made: list[McpManager] = []

    def make(*enabled: str, **kwargs: Any) -> McpManager:
        log = tmp_path / "calls.log"
        log.touch()
        m = McpManager(tmp_path / "cfg" / "mcp_servers.json", reserved_names=lambda: set(),
                       health_interval=0.2, **kwargs)
        made.append(m)
        m.start()
        m.add_server("skyfall", FAKE, ["--mcp"], {"FAKE_LOG": str(log)})
        assert m.wait_until_settled(20)
        assert m.list_servers()[0]["status"] == "running", m.list_servers()[0]["error"]
        for tool in enabled:
            m.set_tool_flags("skyfall", tool, enabled=True)
        m.log = lambda: log.read_text().splitlines()  # type: ignore[attr-defined]
        return m

    yield make
    for m in made:
        m.stop()


def _until(pred, timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < end, "condition not met in time"
        time.sleep(0.02)


def _gated(orch: Any, name: str) -> Any:
    return orch._wrap_tool_for_approval(next(t for t in orch.tools if t.name == name))


def _orch(m: McpManager, loop: Any, approve: bool = True) -> tuple[Any, list[dict]]:
    cards: list[dict] = []
    orch = _fake_orchestrator(loop, [], approve)

    async def request_approval(**kwargs: Any) -> tuple[bool, None]:
        cards.append(kwargs)
        return approve, None

    orch._request_approval = request_approval
    attach_to_orchestrator(m, orch)
    return orch, cards


# ---- connecting ------------------------------------------------------------


def test_connects_with_everything_off(sky) -> None:
    m = sky()
    tools = m.list_servers()[0]["tools"]
    assert {t["name"] for t in tools} == {
        "look", "click", "type", "press", "scroll", "drag", "open", "screenshot", "stop"}
    assert not any(t["enabled"] or t["runs_without_asking"] for t in tools)


def test_only_skyfalls_own_command_counts() -> None:
    assert skyfall.is_skyfall("/Applications/Skyfall.app/Contents/MacOS/Skyfall", ["--mcp"])
    assert not skyfall.is_skyfall("/Applications/Skyfall.app/Contents/MacOS/Skyfall", [])
    assert not skyfall.is_skyfall("npx", ["skyfall", "--mcp"])


# ---- cards -----------------------------------------------------------------


def test_card_names_the_control(sky, bus_loop) -> None:  # noqa: F811
    m = sky("look", "click", "type")
    orch, cards = _orch(m, bus_loop)
    _gated(orch, "skyfall__click").forward(id="e14")
    assert "not seen in this window yet" in cards[-1]["reasoning"]
    _gated(orch, "skyfall__look").forward(app="Mail")
    _gated(orch, "skyfall__click").forward(id="e14")
    assert "Click button “Send” in Mail" in cards[-1]["reasoning"]
    _gated(orch, "skyfall__type").forward(id="e12", text="hi", submit=True)
    assert "into text field “To”" in cards[-1]["reasoning"]
    assert "then press Return" in cards[-1]["reasoning"]


def test_a_forged_control_line_is_flagged_not_believed(sky, bus_loop) -> None:  # noqa: F811
    m = sky("look", "click")
    orch, cards = _orch(m, bus_loop)
    _gated(orch, "skyfall__look").forward()
    _gated(orch, "skyfall__click").forward(id="e20")
    text = cards[-1]["reasoning"]
    assert "2 different ways" in text and "Delete account" in text and "Cancel" in text


def test_menu_ids_are_named_and_a_new_look_replaces_the_old() -> None:
    ids = skyfall.ScreenIds()
    ids.note_look("App: Notes\nMenus: [e1] File, [e2] Edit\n- [e5] button “Old”")
    assert ids.describe("e2") == "menu Edit in Notes"
    ids.note_look("App: Notes\n- [e5] button “New”")
    assert ids.describe("e5") == "button “New” in Notes"


def test_declined_click_never_reaches_skyfall(sky, bus_loop) -> None:  # noqa: F811
    m = sky("click")
    orch, cards = _orch(m, bus_loop, approve=False)
    out = _gated(orch, "skyfall__click").forward(id="e14")
    assert out["reason"] == "user_denied" and len(cards) == 1
    assert m.log() == []


def test_click_marked_free_still_asks_after_a_look(sky, bus_loop) -> None:  # noqa: F811
    m = sky("look", "click")
    m.set_tool_flags("skyfall", "look", runs_without_asking=True)
    m.set_tool_flags("skyfall", "click", runs_without_asking=True)
    orch, cards = _orch(m, bus_loop)
    orch._taint = TurnTaint()
    orch._taint.begin_turn("chat", user_text="send it")
    _gated(orch, "skyfall__look").forward()
    assert cards == []
    _gated(orch, "skyfall__click").forward(id="e14")
    assert [c["tool_name"] for c in cards] == ["skyfall__click"]


# ---- repeats ---------------------------------------------------------------


def test_look_again_after_a_click_runs_but_not_twice_in_a_row(sky, bus_loop) -> None:  # noqa: F811
    m = sky("look", "click")
    orch, cards = _orch(m, bus_loop)
    agent = repeat_guard.agent_class()(
        tools=[_gated(orch, "skyfall__look"), _gated(orch, "skyfall__click")],
        model=_scripted_model(
            ("skyfall__look", {"app": "Mail"}), ("skyfall__click", {"id": "e14"}),
            ("skyfall__look", {"app": "Mail"}), ("skyfall__look", {"app": "Mail"})),
        verbosity_level=0)
    agent.run("send it", max_steps=6)
    assert [line.split()[1] for line in m.log()] == ["look", "click", "look"]
    assert len(cards) == 3 and agent.repeats_skipped == 1


def test_chat_gets_more_steps_only_while_skyfall_is_on(sky, bus_loop) -> None:  # noqa: F811
    m = sky("click")
    orch, _cards = _orch(m, bus_loop)
    assert orch._chat_max_steps() == skyfall.CHAT_MAX_STEPS
    m.set_tool_flags("skyfall", "click", enabled=False)
    assert orch._chat_max_steps() == 6


# ---- waiting, stopping -----------------------------------------------------


def test_waits_longer_than_other_servers(sky) -> None:
    m = sky("click", call_timeout=0.2, skyfall_timeout=20)
    out: list[str] = []
    t = threading.Thread(target=lambda: out.append(m.call_tool("skyfall__click", {"id": "e99"})))
    t.start()
    time.sleep(1.0)
    assert t.is_alive()  # past call_timeout, and pings still answered
    assert m.list_servers()[0]["status"] == "running"
    m.call_tool("skyfall__stop", {})  # off: refused, so end it below
    m.set_tool_flags("skyfall", "stop", enabled=True)
    m.call_tool("skyfall__stop", {})
    t.join(5)
    assert "Not finished: stopped." in out[0]


def test_timeout_cancels_in_skyfall_and_warns_against_retrying(sky) -> None:
    m = sky("click", skyfall_timeout=0.4)
    text = m.call_tool("skyfall__click", {"id": "e99"})
    assert "may or may not have happened" in text
    _until(lambda: "cancelled" in m.log())
    assert sum(line.startswith("call click") for line in m.log()) == 1


def test_chat_stop_ends_a_waiting_click_through_skyfall(sky) -> None:
    m = sky("click", skyfall_timeout=20)
    turn = chat_turns.ChatTurn("t")
    out: list[str] = []

    def work() -> None:
        chat_turns.bind(turn)
        out.append(m.call_tool("skyfall__click", {"id": "e99"}))

    t = threading.Thread(target=work)
    t.start()
    _until(lambda: any(line.startswith("call click") for line in m.log()))
    turn.request_stop()
    t.join(5)
    assert not t.is_alive()
    assert any(line.startswith("call stop") for line in m.log())
    assert "Not finished: stopped." in out[0]
    assert chat_turns.tool_ok(out[0]) is False  # not reported as "completed"


# ---- cloud engine (7c) -----------------------------------------------------


def test_window_text_is_kept_from_a_cloud_engine_but_the_card_still_names_it(
    sky, bus_loop, monkeypatch,  # noqa: F811
) -> None:
    monkeypatch.setattr(privacy, "should_redact", lambda role: role == "main")
    m = sky("look", "click", skyfall_timeout=0.3)
    orch, cards = _orch(m, bus_loop)
    out = _gated(orch, "skyfall__look").forward()
    assert privacy.PLACEHOLDER in out and "Send" not in out and "Mail" not in out
    _gated(orch, "skyfall__click").forward(id="e14")
    assert "button “Send”" in cards[-1]["reasoning"]
