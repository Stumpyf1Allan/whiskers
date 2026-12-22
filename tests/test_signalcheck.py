"""Check signals: Claude suggests the hand-entered AI signals, and never saves them."""
import pytest

from folio.engine import playbook
from folio.market import briefing, signalcheck

A, B = "https://example.com/results", "https://example.com/index"


@pytest.fixture(autouse=True)
def fresh():
    signalcheck._state.update(running=False, result=None, checked_at=None, problem="")


def _search(*urls):
    return {"type": "web_search_tool_result", "content": [
        {"type": "web_search_result", "url": u, "title": "Page"} for u in urls]}


def _answer(**change):
    got = {"hyperscalers": [{"company": c, "guidance": "up", "detail": "Raised.", "sources": [A]}
                            for c in signalcheck.COMPANIES],
           "nvda_dc": {"value": 55.04, "detail": "Third quarter.", "sources": [A]},
           "mag7": {"value": 34.5, "detail": "End of month.", "sources": [B]}}
    got.update(change)
    return {"type": "tool_use", "id": "t1", "name": "suggest_signals", "input": got}


def test_a_full_answer_is_read_with_its_sources():
    out = signalcheck.parse([_search(A, B), _answer()])
    assert out["nvda_dc"]["value"] == 55.0 and out["mag7"]["sources"] == [{"url": B, "title": "Page"}]
    assert out["hyperscalers"]["sure"] and out["nvda_dc"]["sure"] and out["mag7"]["sure"]


def test_a_link_the_search_never_returned_is_dropped():
    out = signalcheck.parse([_search(A), _answer()])
    assert out["mag7"]["sources"] == [] and not out["mag7"]["sure"]


@pytest.mark.parametrize("value", [None, True, "34", 0.34, 340, float("nan")])
def test_a_figure_that_makes_no_sense_is_left_blank(value):
    out = signalcheck.parse([_search(A, B), _answer(mag7={"value": value, "detail": "", "sources": [B]})])
    assert out["mag7"]["value"] is None and not out["mag7"]["sure"]


def test_a_missing_company_is_unclear_and_not_presented_as_sure():
    rows = [{"company": "Meta", "guidance": "flat_or_down", "detail": "Flat.", "sources": [A]}]
    out = signalcheck.parse([_search(A, B), _answer(hyperscalers=rows)])["hyperscalers"]
    assert [c["guidance"] for c in out["companies"]] == ["unclear", "unclear", "flat_or_down", "unclear"]
    assert not out["sure"]


def test_a_failed_search_does_not_break_reading():
    err = {"type": "web_search_tool_result", "content": {"error_code": "max_uses_exceeded"}}
    assert signalcheck.parse([err, _search(A, B), _answer()])["mag7"]["value"] == 34.5


def _replies(monkeypatch, *replies):
    calls = []

    def fake(body, key, timeout=120):
        calls.append([dict(m) for m in body["messages"]])
        assert "tool_choice" not in body          # forcing a tool is refused by the model
        return replies[len(calls) - 1]

    monkeypatch.setattr(briefing, "_post", fake)
    return calls


def test_pauses_and_a_forgotten_tool_are_carried_on(monkeypatch):
    first, second = [_search(A, B)], [{"type": "text", "text": "Done."}]
    calls = _replies(monkeypatch, {"stop_reason": "pause_turn", "content": first},
                     {"stop_reason": "end_turn", "content": second},
                     {"stop_reason": "tool_use", "content": [_answer()]})
    assert signalcheck._ask("k")["mag7"]["sure"]
    assert calls[1][1] == {"role": "assistant", "content": first}
    assert calls[2][2] == {"role": "assistant", "content": second} and calls[2][3]["role"] == "user"


def test_checking_never_saves_a_signal(monkeypatch):
    playbook.set_manual("mag7", 30)
    _replies(monkeypatch, {"stop_reason": "tool_use", "content": [_search(A, B), _answer()]})
    signalcheck._work("k")
    assert signalcheck.state()["result"]["mag7"]["value"] == 34.5
    assert playbook.manual_values()["mag7"]["value"] == 30
    assert "nvda_dc" not in playbook.manual_values()


def test_a_problem_is_kept_for_the_page(monkeypatch):
    _replies(monkeypatch, {"stop_reason": "refusal", "content": []})
    signalcheck._state["running"] = True
    signalcheck._work("k")
    s = signalcheck.state()
    assert not s["running"] and "declined" in s["problem"] and s["result"] is None


def test_nothing_starts_without_a_key():
    assert signalcheck.start() is False and signalcheck.state()["enabled"] is False
