"""Check signals: Claude looks up the AI watch's three hand-entered signals.

Optional, and only when the owner presses the button on a device with their own Anthropic
API key (the same key as the big picture). Claude searches the web and suggests a figure for
each signal, with where it came from. Nothing here saves a signal: the suggestions are kept
in memory for the page to show, and the owner accepts or edits each one, which goes through
the same route as typing it in by hand.

What is sent: today's date and the questions below. Nothing about the portfolio.
"""
from __future__ import annotations

import datetime as dt
import json
import threading

from .. import db, security
from . import briefing

SEARCHES = 10
KEEP_FOR = 3600                   # seconds: pressing the button again shows the same answer
TIMEOUT = 600                     # seconds: a long search takes a few minutes
COMPANIES = ["Amazon", "Alphabet", "Meta", "Microsoft"]
KEYS = ("hyperscalers", "nvda_dc", "mag7")
LIMITS = {"nvda_dc": (-100, 1000), "mag7": (1, 100)}

_lock = threading.Lock()
_state: dict = {"running": False, "result": None, "checked_at": None, "problem": ""}

SYSTEM = """You look up three published figures for a UK investor's own checklist. Search the \
web, and prefer company results, earnings releases and call transcripts, then major news outlets \
and index providers.

1. hyperscalers: for each of Amazon, Alphabet, Meta and Microsoft, what its latest quarterly \
results said about capital spending for the coming quarter or year. "flat_or_down" only if \
management guided it to be flat on or below the current level; "up" if they guided it higher; \
"unclear" if they gave no guidance or you could not find it.
2. nvda_dc: Nvidia's data-centre revenue growth, year on year, in its latest reported quarter, \
in per cent. Not the quarter-on-quarter figure, and not a forecast.
3. mag7: the combined weight of the Magnificent Seven (Apple, Microsoft, Nvidia, Amazon, \
Alphabet with both share classes, Meta, Tesla) in the S&P 500, in per cent, as recent as you \
can find.

Rules:
- Only report what you found in your searches. If you cannot find a figure, give null. Never \
estimate or work from memory.
- "detail" is one or two short sentences in plain English and British spelling: what was said \
or measured, by whom, and the date or quarter. Plain text, no citation tags.
- "sources" are the full web addresses of the pages from your search results that support it.
- Describe only. No advice and no predictions.
- When you have finished, call the suggest_signals tool once with all three."""

_DETAIL = {"type": "string", "description": "One or two short sentences, with the date or quarter."}
_SOURCES = {"type": "array", "items": {"type": "string"}, "description": "Web addresses from your searches."}


def _object(**props) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _figure(what: str) -> dict:
    return _object(value={"type": ["number", "null"], "description": what}, detail=_DETAIL, sources=_SOURCES)


SUGGEST_TOOL = {
    "name": "suggest_signals",
    "description": "Hand over the three suggested signals.",
    "input_schema": _object(
        hyperscalers={"type": "array", "description": "One entry for each of the four companies.",
                      "items": _object(company={"type": "string", "enum": COMPANIES},
                                       guidance={"type": "string", "enum": ["up", "flat_or_down", "unclear"]},
                                       detail=_DETAIL, sources=_SOURCES)},
        nvda_dc=_figure("Per cent, for example 45.2. Null if not found."),
        mag7=_figure("Per cent, for example 33.5. Null if not found.")),
}


# ---------------------------------------------------------------------------- reading the answer

def _found(content: list) -> dict:
    """Every page the searches really returned: address to title."""
    out = {}
    for b in content:
        if b.get("type") != "web_search_tool_result" or not isinstance(b.get("content"), list):
            continue                       # a failed search has an error here in place of a list
        for r in b["content"]:
            url = str(r.get("url") or "")
            if url.startswith("https://"):
                out[url] = str(r.get("title") or url)[:120]
    return out


def _words(text) -> str:
    return " ".join(briefing._uncite(text).split())[:400]


def _sources(given, found: dict) -> list:
    """Only addresses the searches returned, so a made-up link is never shown."""
    given = given if isinstance(given, list) else []
    return [{"url": u, "title": found[u]} for u in dict.fromkeys(str(x) for x in given) if u in found][:4]


def _number(value, low: float, high: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        return None
    return round(float(value), 1)


def parse(content: list) -> dict:
    got = next((b.get("input") for b in reversed(content) if b.get("type") == "tool_use"
                and b.get("name") == SUGGEST_TOOL["name"]), None)
    if not isinstance(got, dict):
        raise RuntimeError("its answer wasn't in the expected shape.")
    found = _found(content)
    rows = got.get("hyperscalers")
    said = {r.get("company"): r for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)}
    companies = []
    for c in COMPANIES:
        r = said.get(c) or {}
        src = _sources(r.get("sources"), found)
        guidance = r.get("guidance") if r.get("guidance") in ("up", "flat_or_down") else "unclear"
        companies.append({"company": c, "guidance": guidance, "detail": _words(r.get("detail")), "sources": src})
    out = {"hyperscalers": {"companies": companies,
                            "sure": all(c["guidance"] != "unclear" and c["sources"] for c in companies)}}
    for key, (low, high) in LIMITS.items():
        r = got.get(key) if isinstance(got.get(key), dict) else {}
        value, src = _number(r.get("value"), low, high), _sources(r.get("sources"), found)
        out[key] = {"value": value, "detail": _words(r.get("detail")), "sources": src,
                    "sure": value is not None and bool(src)}
    return out


# ---------------------------------------------------------------------------- asking

def _ask(key: str) -> dict:
    messages = [{"role": "user", "content": f"Today is {dt.date.today().isoformat()}. "
                                            "Look up the three figures and hand them over."}]
    body = {"model": briefing.MODEL, "max_tokens": 16000, "system": SYSTEM, "messages": messages,
            "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": SEARCHES}, SUGGEST_TOOL]}
    content: list = []
    reminded = False
    for _ in range(6):                     # a long search can pause part-way: let it carry on
        resp = briefing._post(body, key, timeout=TIMEOUT)
        content += resp.get("content", [])
        stop = resp.get("stop_reason")
        if stop == "refusal":
            raise RuntimeError("it declined to answer.")
        if stop == "max_tokens":
            raise RuntimeError("it ran out of room.")
        if stop != "pause_turn":
            if reminded or any(b.get("type") == "tool_use" for b in resp.get("content", [])):
                return parse(content)
            reminded = True
        # What Claude said goes back unchanged: its thinking is tied to the conversation.
        messages.append({"role": "assistant", "content": resp.get("content", [])})
        if stop != "pause_turn":
            messages.append({"role": "user", "content": "Now hand over what you found with the "
                                                        "suggest_signals tool."})
    raise RuntimeError("it took too long. Try again.")


def _work(key: str) -> None:
    try:
        result = _ask(key)
        _state.update(result=result, checked_at=db.now(), problem="")
    except Exception as e:
        _state["problem"] = str(e)[:300]
        db.log("signalcheck.error", str(e)[:300])
    finally:
        _state["running"] = False


def start(again: bool = False) -> bool:
    """Look the figures up in the background. True if started."""
    key = (security.get(briefing.KEY_REF) or {}).get("key")
    if not key:
        return False
    with _lock:
        age = briefing._age(_state["checked_at"])
        if _state["running"] or (not again and _state["result"] and age is not None and age < KEEP_FOR):
            return False
        _state.update(running=True, problem="")
    threading.Thread(target=_work, args=(key,), daemon=True, name="signalcheck").start()
    return True


def state() -> dict:
    return {"enabled": briefing.has_key(), **json.loads(json.dumps(_state))}
