"""A folder to drop downloaded statements into, emptied whenever Refresh is pressed.

Brought from Mittens & Pence with both of its gates. A file goes in unattended only when
the app recognises its layout (Freetrade's export, Trading 212's, a holdings file it can
read) **and** it can tell, without guessing, which platform the file belongs to: the
filename names one platform distinctively, or the layout belongs to a provider of which
there is exactly one. Anything that fails a gate stays exactly where it is and is listed
on the Import screen for a person to deal with. Imported files move into "Filed", so it
is plain what has already gone in. Nothing is ever deleted.

The content decides what is new, not the filename: a renamed copy of a file already
imported is recognised and filed without importing it twice (and the per-row
fingerprints would make a second import harmless anyway).

Files may also sit one folder down, in a folder per account. A folder named exactly like a
platform in the app (letter case aside) says which platform its files belong to; any other
folder's name is read along with the filename. Those files are filed in that folder's own
"Filed".
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import shutil
import sys

from . import config, db
from .importers import balances

FOLDER_NAME = "Statements to import"
FILED = "Filed"
SUFFIXES = {".csv", ".tsv", ".txt", ".xlsx", ".xlsm", ".xls", ".ofx", ".qfx", ".qif", ".pdf"}

README = """Drop your statements in here
============================

This folder is where {app} looks for anything new.

Every month, download the file from each platform that can't update itself
(Freetrade's activity export, or the holdings file from Hargreaves Lansdown,
AJ Bell, interactive investor or Vanguard) and put it in here.

Then open {app} and press Refresh. Whatever it recognises goes in, and the
file moves into the "{filed}" folder so you can see what has already been
read. Anything it can't place is left here and listed on the Import screen.
Nothing is ever deleted.

Leave the platform's own filename alone if you can: it usually names the
platform, which is how {app} knows where the file belongs.

You can also keep a folder for each account in here. Name each folder exactly
as the platform is named in {app} (for example "Freetrade") and its files go
to that platform, whatever they are called.
"""


#: Windows' own name for the Documents folder (KNOWNFOLDERID FOLDERID_Documents).
_FOLDERID_DOCUMENTS = "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}"


def _windows_documents() -> pathlib.Path | None:
    """The Documents folder File Explorer shows. On many Windows PCs OneDrive has moved it
    to OneDrive\\Documents and left an empty C:\\Users\\name\\Documents behind, so the path
    is asked of Windows rather than guessed: a folder made in the empty one is one nobody
    would find."""
    if not sys.platform.startswith("win"):
        return None
    try:
        import ctypes
        import uuid
        guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(_FOLDERID_DOCUMENTS).bytes_le)
        out = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) != 0:
            return None
        try:
            return pathlib.Path(out.value) if out.value else None
        finally:
            ctypes.windll.ole32.CoTaskMemFree(out)
    except Exception:
        return None


def _documents() -> pathlib.Path | None:
    home = pathlib.Path.home()
    for cand in (_windows_documents(), home / "Documents", home / "OneDrive" / "Documents", home):
        if cand is not None and cand.is_dir():
            return cand
    return None


def default_folder() -> pathlib.Path:
    if config.android():
        return config.data_dir() / FOLDER_NAME
    base = _documents() or config.data_dir()
    return base / f"{config.APP_NAME} - {FOLDER_NAME}"


def folder(create: bool = True) -> pathlib.Path:
    chosen = str(config.settings.get("statements_folder") or "").strip()
    p = pathlib.Path(chosen).expanduser() if chosen else default_folder()
    if create:
        try:
            p.mkdir(parents=True, exist_ok=True)
            readme = p / README_NAME
            if not readme.exists():
                readme.write_text(README.format(app=config.APP_NAME, filed=FILED), encoding="utf-8")
        except OSError:
            pass
    return p


def _seen() -> dict:
    return db.get_meta("inbox_seen", {}) or {}


def digest_of(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()[:32]


README_NAME = "Read me.txt"


MAX_FILE_BYTES = 25 * 1024 * 1024    # the same limit as the Import screen's upload


def _readable(p: pathlib.Path) -> bool:
    return (p.is_file() and p.suffix.lower() in SUFFIXES and p.name != README_NAME
            and not p.name.startswith((".", "~$")))


def waiting() -> list[pathlib.Path]:
    """Files to read, in the folder and one folder down (a folder per account, never "Filed"):
    never the folder's own Read me, nor the hidden and half-written files other programs
    leave about (Excel's "~$" lock files, a download's ".part")."""
    root = folder()
    found = []
    try:
        for p in root.iterdir():
            if p.is_dir() and p.name != FILED and not p.name.startswith("."):
                try:
                    found += [q for q in p.iterdir() if _readable(q)]
                except OSError:
                    pass
            elif _readable(p):
                found.append(p)
    except OSError:
        return []
    return sorted(found, key=lambda p: (p.parent != root, str(p).lower()))


def shown(path: pathlib.Path) -> str:
    """The name a person sees: "Freetrade/activity.csv" for a file in an account's folder."""
    return path.name if path.parent == folder(create=False) else f"{path.parent.name}/{path.name}"


def _file_away(path: pathlib.Path, when: dt.date) -> pathlib.Path:
    dest = path.parent / FILED / f"{when:%Y-%m}"
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / path.name
    n = 1
    while target.exists():
        target = dest / f"{path.stem} ({n}){path.suffix}"
        n += 1
    shutil.move(str(path), str(target))
    return target


def _bank_account(found: dict, sub: pathlib.Path | None, plats: list) -> tuple[int | None, str | None]:
    """Which cash account or card a statement belongs to: (platform id, or None with why)."""
    kind = "card" if found["card"] else "bank"
    mine = [p for p in plats if p["provider"] == kind]
    if sub:
        named = [p for p in mine if p["name"].strip().lower() == sub.name.strip().lower()]
        if named:
            return named[0]["id"], None
    words = balances.KEYWORDS[found["bank"]]
    hits = [p for p in mine if any(w in f"{p['name']} {p['institution'] or ''}".lower() for w in words)]
    if len(hits) == 1:
        return hits[0]["id"], None
    if not hits:
        return None, None                # no such account in Whiskers: nothing to update
    return None, ("More than one account could be this one. Put its statements in a folder "
                  "named exactly like the account in Whiskers.")


def _apply_balance(pid: int, found: dict) -> bool:
    """Use the statement's balance if it is newer than what Whiskers has (typed or read)."""
    row = db.one("SELECT cash_as_of, cash_source FROM platforms WHERE id=?", (pid,))
    if not row or row["cash_source"] == "api":      # a connected bank keeps itself up to date
        return False
    if row["cash_as_of"] and str(row["cash_as_of"])[:10] >= found["as_of"]:
        return False
    db.execute("UPDATE platforms SET cash=?, cash_as_of=?, cash_source='statement' WHERE id=?",
               (found["balance"], found["as_of"] + " 23:59:59", pid))
    return True


def _keyed_t212(pid) -> bool:
    from .brokers import trading212
    return bool(pid) and trading212.key_stored(pid)


def import_waiting() -> dict:
    """Run on Refresh. Returns what went in, what was already in, what was left for a person,
    the balances read from bank and card statements, and how many files weren't needed.

    Bank and card statements stay where they are (their balance is all Whiskers takes), and
    so do files Whiskers has no use for: both are remembered by their content, so they are
    read once, not on every Refresh. A file it couldn't use is looked at again after an
    update, in case the new version can."""
    from .importers import investments as inv
    done, already, left, read, skipped = [], [], [], [], []
    seen = _seen()
    today = dt.date.today()
    plats = db.rows("SELECT id, name, provider, institution FROM platforms")
    invest = [p for p in plats if p["provider"] not in ("card", "bank")]
    root = folder()

    def remember(digest, label, kind, **extra):
        seen[digest] = {"at": db.now(), "file": label, "kind": kind, "v": config.APP_VERSION, **extra}

    for path in waiting():
        sub = path.parent if path.parent != root else None
        label = shown(path)
        # A folder named exactly like a platform decides; any other folder's name is a hint.
        named = next((p["id"] for p in invest if sub and p["name"].strip().lower() == sub.name.strip().lower()), None)
        hint = f"{sub.name} - {path.name}" if sub else path.name
        try:
            too_big = path.stat().st_size > MAX_FILE_BYTES
        except OSError:
            too_big = False
        if too_big:
            # The Import screen refuses anything over 25 MB; a file dropped in the folder
            # gets the same limit, so one huge spreadsheet can't stall every Refresh.
            left.append({"file": label, "why": "Too big to read (over 25 MB). Is it the right file?"})
            continue
        try:
            digest = digest_of(path)
        except OSError as e:
            left.append({"file": label, "why": f"Couldn't be read: {e}"})
            continue
        before = seen.get(digest)
        if before and before.get("kind") in ("balance", "skipped"):
            if before.get("kind") == "balance" and not before.get("platform") and before.get("bank"):
                # Read before any account matched it: try again, from what was kept.
                pid, why = _bank_account(before, path.parent if path.parent != root else None, plats)
                if pid:
                    used = _apply_balance(pid, before)
                    before["platform"] = next(p["name"] for p in plats if p["id"] == pid)
                    read.append({"file": label, "platform": before["platform"], "balance": before["balance"],
                                 "as_of": before["as_of"], "used": used})
                continue
            if before.get("kind") == "balance" or before.get("v") == config.APP_VERSION:
                continue                 # read before and left in place on purpose
        elif before:
            try:
                _file_away(path, today)
            except OSError:
                pass
            already.append({"file": label, "when": before.get("at")})
            continue
        try:
            raw = path.read_bytes()
        except OSError as e:
            left.append({"file": label, "why": f"Couldn't be read: {e}"})
            continue
        found = balances.read(raw, path.name)
        if found:
            pid, why = _bank_account(found, sub, plats)
            if why:
                left.append({"file": label, "why": why})
                continue
            used = bool(pid) and _apply_balance(pid, found)
            name = next((p["name"] for p in plats if p["id"] == pid), None)
            remember(digest, label, "balance", platform=name, **found)
            read.append({"file": label, "platform": name, "balance": found["balance"],
                         "as_of": found["as_of"], "used": used})
            continue
        try:
            rep = inv.analyse(raw, hint)
        except Exception:
            rep = {"kind": None}
        if rep["kind"] not in ("freetrade", "trading212", "holdings"):
            remember(digest, label, "skipped")          # a bank export, a summary, a PDF letter
            skipped.append(label)
            continue
        pid = named or rep.get("suggested_platform")
        if rep["kind"] in ("trading212", "holdings") and _keyed_t212(pid):
            remember(digest, label, "skipped")          # that account updates itself by its key
            skipped.append(label)
            continue
        if not pid:
            left.append({"file": label, "why": f"{rep['label']}, but the filename doesn't say which platform "
                                                   "it belongs to. Import it from the Import screen, or put it in a "
                                                   "folder named like the platform."})
            continue
        try:
            out = inv.commit(rep["token"], pid)
        except Exception as e:
            left.append({"file": label, "why": str(e)})
            continue
        name = next((p["name"] for p in plats if p["id"] == pid), "a platform")
        seen[digest] = {"at": db.now(), "file": label, "platform": name}
        try:
            _file_away(path, today)
        except OSError:
            pass
        done.append({"file": label, "platform": name, "kind": rep["kind"],
                     "summary": out})
    db.set_meta("inbox_seen", seen)
    newest = {}
    for b in read:                       # several months at once: say only which one stands
        if b["used"] and b["as_of"] >= newest.get(b["platform"], ""):
            newest[b["platform"]] = b["as_of"]
    for b in read:
        b["used"] = b["used"] and b["as_of"] == newest.get(b["platform"])
    state = {"at": db.now(), "done": done, "already": already, "left": left, "balances": read,
             "skipped": skipped}
    db.set_meta("inbox_last", state)
    return state


def pending() -> list[pathlib.Path]:
    """The files in the folder Whiskers hasn't dealt with yet (statements it has read and files
    it has no use for stay in the folder, so `waiting()` alone would always list them)."""
    seen = _seen()
    out = []
    for p in waiting():
        try:
            e = seen.get(digest_of(p))
        except OSError:
            e = None
        if not e or (e.get("kind") == "skipped" and e.get("v") != config.APP_VERSION):
            out.append(p)
    return out


def status() -> dict:
    p = folder(create=False)
    return {"folder": str(p), "exists": p.exists(), "waiting": [shown(x) for x in pending()] if p.exists() else [],
            "last": db.get_meta("inbox_last"), "default": str(default_folder()),
            "chosen": bool(str(config.settings.get("statements_folder") or "").strip())}


def open_folder() -> dict:
    p = folder()
    if config.android():
        return {"opened": False, "folder": str(p)}
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(p))  # nosec B606  # our own folder, never a path from the page
        elif sys.platform == "darwin":
            import subprocess  # nosec B404
            subprocess.Popen(["open", str(p)])  # nosec B603 B607
        else:
            import subprocess  # nosec B404
            subprocess.Popen(["xdg-open", str(p)])  # nosec B603 B607
        return {"opened": True, "folder": str(p)}
    except Exception as e:
        return {"opened": False, "folder": str(p), "why": str(e)}


def _json(v) -> str:
    return json.dumps(v, default=str)
