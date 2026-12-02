"""1.4.6: balances from bank and card statements in the statements folder, files Whiskers has
no use for left alone quietly, and Trading 212 files kept out of an account with a key.

The statement text here is invented, laid out the way each bank's PDF reads."""
from __future__ import annotations

from folio import config, db, inbox, security
from folio.brokers import trading212
from folio.importers import balances

from .test_whiskers import add_platform

HSBC = """Your HSBC Premier Statement
www.hsbc.co.uk
Account Summary
OpeningBalance £1,000.00
Clos ing Balance £2,345.6 7
2 October to 1 November 2026 Bank Identifier Code
"""
BARCLAYCARD = """Your Mastercard statement
barclaycard.co.uk/login
16 November 2026
At a glance
Your new balance: £638.40 o We'll collect your Direct Debit
Page 1 of 4 // issued on 16 November 2026
"""
SPRING = """Accelerate Saver
Monthly Statement October 2026
Opening balance at 01 October 2026 Closing balance at 31 October 2026
£5,000.00 £5,014.07
31 Oct Closing balance £5,014.07
spring-savings.co.uk
"""


def _pdfs(monkeypatch, texts: dict):
    """Pretend each fake PDF's first pages read as the given text (keyed by file contents)."""
    monkeypatch.setattr(balances, "first_page_text", lambda raw: texts[raw])


def test_each_bank_reader_finds_the_closing_balance_and_its_day(monkeypatch):
    _pdfs(monkeypatch, {b"h": HSBC, b"b": BARCLAYCARD, b"s": SPRING, b"x": "Some letter"})
    assert balances.read(b"h", "a.pdf") == {"bank": "hsbc", "card": False, "balance": 2345.67, "as_of": "2026-11-01"}
    assert balances.read(b"b", "b.pdf") == {"bank": "barclaycard", "card": True, "balance": -638.40, "as_of": "2026-11-16"}
    assert balances.read(b"s", "s.pdf") == {"bank": "spring", "card": False, "balance": 5014.07, "as_of": "2026-10-31"}
    assert balances.read(b"x", "x.pdf") is None
    assert balances.read(b"h", "h.csv") is None               # only PDFs


def _bank(name, provider="bank", cash=None, as_of=None, source=None):
    pid = add_platform(name, provider)
    db.execute("UPDATE platforms SET wrapper='cash', cash=?, cash_as_of=?, cash_source=? WHERE id=?",
               (cash, as_of, source, pid))
    return pid


def test_a_newer_statement_sets_the_balance_and_stays_in_the_folder(tmp_path, monkeypatch):
    folder = tmp_path / "statements"
    config.settings.update({"statements_folder": str(folder)})
    hsbc = _bank("HSBC current", cash=100.0, as_of="2026-10-15 09:00:00", source="manual")
    card = _bank("Barclaycard Avios", provider="card")
    spring = _bank("Spring saver", cash=9.0, as_of="2026-11-20 10:00:00", source="manual")  # typed later
    monzo = _bank("Monzo", cash=50.0, as_of="2026-10-01 10:00:00", source="api")
    inbox.folder()
    (folder / "HSBC statements").mkdir()
    (folder / "HSBC statements" / "2026-11-01_Statement.pdf").write_bytes(b"h")
    (folder / "card.pdf").write_bytes(b"b")
    (folder / "spring.pdf").write_bytes(b"s")
    (folder / "Amex.csv").write_text("Date,Description,Amount\n27/11/2026,SHOP,1.00\n", encoding="utf-8")
    _pdfs(monkeypatch, {b"h": HSBC, b"b": BARCLAYCARD, b"s": SPRING})
    out = inbox.import_waiting()
    cash = {r["id"]: r for r in db.rows("SELECT id, cash, cash_as_of, cash_source FROM platforms")}
    assert cash[hsbc]["cash"] == 2345.67 and cash[hsbc]["cash_source"] == "statement"
    assert cash[hsbc]["cash_as_of"].startswith("2026-11-01")
    assert cash[card]["cash"] == -638.40                      # a card owes: kept as a negative
    assert cash[spring]["cash"] == 9.0                         # what was typed is newer: kept
    assert cash[monzo]["cash"] == 50.0                         # untouched
    assert out["left"] == [] and out["done"] == [] and out["skipped"] == ["Amex.csv"]
    assert sorted(b["platform"] for b in out["balances"] if b["used"]) == ["Barclaycard Avios", "HSBC current"]
    # everything stays where it was, and nothing is waiting or read again
    assert (folder / "card.pdf").exists() and (folder / "Amex.csv").exists()
    assert inbox.status()["waiting"] == []
    monkeypatch.setattr(balances, "first_page_text", lambda raw: (_ for _ in ()).throw(AssertionError("re-read")))
    again = inbox.import_waiting()
    assert again["balances"] == [] and again["skipped"] == []


def test_a_statement_read_before_its_account_existed_is_used_once_the_account_is_added(tmp_path, monkeypatch):
    folder = tmp_path / "statements"
    config.settings.update({"statements_folder": str(folder)})
    inbox.folder()
    (folder / "s.pdf").write_bytes(b"s")
    _pdfs(monkeypatch, {b"s": SPRING})
    first = inbox.import_waiting()
    assert first["balances"][0]["platform"] is None
    pid = _bank("Spring")
    second = inbox.import_waiting()
    assert second["balances"][0]["used"] and db.scalar("SELECT cash FROM platforms WHERE id=?", (pid,)) == 5014.07


def test_two_accounts_at_one_bank_ask_for_a_named_folder(tmp_path, monkeypatch):
    folder = tmp_path / "statements"
    config.settings.update({"statements_folder": str(folder)})
    _bank("HSBC current")
    saver = _bank("HSBC saver")
    inbox.folder()
    (folder / "h.pdf").write_bytes(b"h")
    (folder / "HSBC saver").mkdir()
    (folder / "HSBC saver" / "h2.pdf").write_bytes(b"h2")
    _pdfs(monkeypatch, {b"h": HSBC, b"h2": HSBC.replace("2,345.6 7", "77.00")})
    out = inbox.import_waiting()
    assert [x["file"] for x in out["left"]] == ["h.pdf"]
    assert db.scalar("SELECT cash FROM platforms WHERE id=?", (saver,)) == 77.0


def test_a_trading_212_file_never_goes_into_an_account_with_a_key(tmp_path, monkeypatch):
    pid = add_platform("Trading 212 ISA", "trading212")
    db.execute("INSERT INTO vault(ref, blob) VALUES(?, ?)", (f"t212:{pid}", b"not unlockable"))
    assert trading212.credentials(pid) is None and trading212.key_stored(pid)   # a key that won't open
    # rows a file let in before 1.4.6 go on the next Refresh; the key's own rows stay
    with db.tx() as c:
        iid = c.execute("INSERT INTO instruments(symbol, exchange, name) VALUES('VUAG', 'L', 'S&P 500')").lastrowid
        for src in ("csv", "api"):
            c.execute("INSERT INTO trades(platform_id,instrument_id,traded_on,side,quantity,value_gbp,source,fp) "
                      "VALUES(?,?,?,?,?,?,?,?)", (pid, iid, "2026-01-02", "BUY", 1, 10, src, src))
    assert trading212.drop_file_rows() == 1
    assert db.scalar("SELECT source FROM trades WHERE platform_id=?", (pid,)) == "api"
    assert security.get(f"t212:{pid}") is None


def test_a_holdings_list_left_in_a_keyed_trading_212_account_is_cleared(tmp_path):
    # 1.4.5 and earlier read a Trading 212 export as a plain list of holdings ('import' rows),
    # which neither the key's refresh nor "No longer held" removed.
    from folio.importers import investments as inv
    pid = add_platform("Trading 212 ISA", "trading212")
    db.execute("INSERT INTO vault(ref, blob) VALUES(?, ?)", (f"t212:{pid}", b"x"))
    with db.tx() as c:
        iid = c.execute("INSERT INTO instruments(symbol, exchange, name) VALUES('PTEC', 'L', 'Playtech')").lastrowid
        c.execute("INSERT INTO positions(platform_id,instrument_id,quantity,source,updated_at) "
                  "VALUES(?,?,36.5,'import','2026-12-01')", (pid, iid))
        c.execute("INSERT INTO trades(platform_id,instrument_id,traded_on,side,quantity,source,fp) "
                  "VALUES(?,?,'2026-12-02','SET',0,'manual','s')", (pid, iid))
    assert trading212.drop_file_rows() == 2
    assert not db.scalar("SELECT COUNT(*) FROM positions WHERE platform_id=?", (pid,))
    # and a holdings list is never taken into that account again
    rep = inv.analyse(inv.sample_holdings_csv(), "trading 212 holdings.csv")
    import pytest
    with pytest.raises(Exception, match="updates itself"):
        inv.commit(rep["token"], pid)


def test_no_longer_held_removes_a_holding_from_a_holdings_list():
    from folio.web import server
    pid = add_platform("Some ISA", "other")
    with db.tx() as c:
        iid = c.execute("INSERT INTO instruments(symbol, exchange, name) VALUES('NG', 'L', 'National Grid')").lastrowid
        c.execute("INSERT INTO positions(platform_id,instrument_id,quantity,source,updated_at) "
                  "VALUES(?,?,46,'import','2026-12-01')", (pid, iid))
    server.api_adjust(None, None, None, {"platform_id": pid, "instrument_id": iid, "quantity": 0})
    assert not db.scalar("SELECT COUNT(*) FROM positions WHERE platform_id=?", (pid,))
