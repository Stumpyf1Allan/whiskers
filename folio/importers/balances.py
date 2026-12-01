"""The closing balance on a bank, savings or credit card statement (1.4.6).

Whiskers keeps a cash account's balance, not its transactions, so from a statement it only
needs two things: what the account held at the end, and on what day. Each reader below knows
one bank's PDF. Text is matched with the spaces taken out, because some banks' PDFs come
apart into "Clos ing Balance" or "£4,296.7 4".
"""
from __future__ import annotations

import datetime as dt
import re

_MONEY = r"£?(-?[\d,]+\.\d\d)(cr|d)?"
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def _day(text: str) -> str | None:
    """'1 November 2026' (spaces or not) as '2026-11-01'."""
    m = re.fullmatch(r"(\d{1,2})([a-z]{3})[a-z]*(\d{4})", _squash(text))
    if not m or m.group(2) not in _MONTHS:
        return None
    try:
        return dt.date(int(m.group(3)), _MONTHS[m.group(2)], int(m.group(1))).isoformat()
    except ValueError:
        return None


def _amount(num: str, flag: str | None) -> float:
    value = float(num.replace(",", ""))
    return -value if flag == "d" else value


def _hsbc(text: str, flat: str) -> dict | None:
    if "hsbc.co.uk" not in flat:
        return None
    m = re.search(r"closingbalance" + _MONEY, flat)
    end = re.search(r"\bto\s+(\d{1,2}\s*[A-Za-z][A-Za-z ]*?\d{4})", text)
    if not (m and end and _day(end.group(1))):
        return None
    return {"bank": "hsbc", "card": False, "balance": _amount(m.group(1), m.group(2)),
            "as_of": _day(end.group(1))}


def _barclaycard(text: str, flat: str) -> dict | None:
    if "barclaycard.co.uk" not in flat:
        return None
    m = re.search(r"yournewbalance:?" + _MONEY, flat)
    when = re.search(r"issued on (\d{1,2} [A-Za-z]+ \d{4})", text) or \
        re.search(r"^\s*(\d{1,2} [A-Za-z]+ \d{4})\s*$", text, re.M)
    if not (m and when and _day(when.group(1))):
        return None
    owed = float(m.group(1).replace(",", ""))
    # A card's balance is what is owed, so it is kept as a negative; "CR" means in credit.
    return {"bank": "barclaycard", "card": True, "balance": owed if m.group(2) == "cr" else -owed,
            "as_of": _day(when.group(1))}


def _spring(text: str, flat: str) -> dict | None:
    if "spring-savings.co.uk" not in flat:
        return None
    when = re.search(r"Closing balance at (\d{1,2} [A-Za-z]+ \d{4})", text)
    m = re.search(r"\d{1,2}[a-z]{3}closingbalance" + _MONEY, flat)
    if not (m and when and _day(when.group(1))):
        return None
    return {"bank": "spring", "card": False, "balance": _amount(m.group(1), m.group(2)),
            "as_of": _day(when.group(1))}


READERS = (_hsbc, _barclaycard, _spring)

#: The words that find each bank's account among the platforms (its name or catalogue id).
KEYWORDS = {"hsbc": ("hsbc",), "barclaycard": ("barclaycard", "barclay"), "spring": ("spring", "paragon")}


def first_page_text(raw: bytes) -> str:
    import io

    import pdfplumber
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        return "\n".join((pg.extract_text() or "") for pg in pdf.pages[:2])


def read(raw: bytes, filename: str) -> dict | None:
    """The statement's closing balance and date, or None when it isn't one Whiskers knows."""
    if not filename.lower().endswith(".pdf"):
        return None
    try:
        text = first_page_text(raw)
    except Exception:
        return None
    flat = _squash(text)
    for reader in READERS:
        got = reader(text, flat)
        if got:
            return got
    return None
