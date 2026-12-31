"""The web server: sign-in, the API behind the pages, and the timer that checks Gmail."""
import calendar
import csv
import hashlib
import hmac
import io
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import Counter
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from statistics import median
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import ai
import db
import gmail
import parser
import rates

NO_LOGIN = os.environ.get("NO_LOGIN") == "1"  # only for the debug scripts, which listen on this PC alone
DEMO = os.environ.get("DEMO") == "1"
STAY = 60 * 60 * 24 * 90  # seconds you stay signed in after your last visit
ICONS = {"food", "cart", "bus", "bag", "film", "game", "bill", "heart", "home", "plane", "gift", "book", "out", "dots"}
SPENT = "CASE kind WHEN 'spend' THEN coalesce(sgd, 0) WHEN 'refund' THEN -coalesce(sgd, 0) ELSE 0 END"

syncing = threading.Lock()  # one Gmail sync at a time
progress = {"running": False, "done": 0, "total": 0, "added": 0, "error": ""}
working = threading.Lock()  # one import at a time
sorting = threading.Lock()  # one AI sort at a time, apart from "working" so that a slow AI holds up nothing else
sorter = {"running": False, "done": 0, "total": 0}
signing_in = threading.Lock()


# --- Reading emails ---

def ask_ai(conn, mail, names):
    return ai.extract(db.get(conn, "ai_key"), mail, names, tokens(conn))


def tokens(conn):
    return lambda i, o: conn.execute("INSERT INTO ai_calls VALUES (?, ?, ?, ?)", (db.now().isoformat(), ai.MODEL, i, o))


def describe(payments):
    """What AI gets to see of a payee: no account numbers, phone digits or notes."""
    first = payments[0]
    how = "card" if first["type"] in ("card_spend", "refund") else {"mobile": "PayNow to a mobile number", "uen": "PayNow to a business"}.get(first["refkind"].lower().split(" ")[0], "QR code or transfer")
    return {"payee": first["merchant"], "how": how, "payments": len(payments),
            "amounts": [f"{r['currency']} {r['cents'] / 100:.2f}" for r in payments[:5]],
            "times": [f"{datetime.fromisoformat(r['at']):%a %H:%M}" for r in payments[:5]]}


def sort_payees(conn, again=False):
    """Ask AI which category each payee belongs to. Each is asked about once, unless you ask again. The caller holds the sorting lock, and this releases it."""
    error = ""
    try:
        sorter.update(running=True, done=0, total=0)
        payments = db.unsorted(conn)
        asked = {r["store"] for r in conn.execute("SELECT store FROM payees")}
        known = {store for store, p in db.sorted_payees(conn, [])[1].items() if p["sure"] == 2 and p["category_id"]} if again else asked
        # New ones first, so that after a problem the next try carries on instead of starting over.
        todo = sorted(((store, some) for store, some in payments.items() if store not in known), key=lambda x: x[0] in asked)
        sorter["total"], failed = len(todo), 0
        for i in range(0, len(todo), 20):
            some, began, problem = todo[i:i + 20], time.time(), ""
            try:
                sort_batch(conn, some)
                failed = 0
            except ValueError as e:  # skip these, but two in a row means the AI isn't working
                problem = error = str(e)
                failed += 1
            sorter["done"] = i + len(some)
            print(f"AI sort: {sorter['done']} of {len(todo)} payees, {time.time() - began:.0f} s. {problem}", flush=True)
            if failed == 2:
                break
    except Exception as problem:
        print("AI sort failed:", repr(problem), flush=True)
        error = "Something went wrong. The server's log has the details."
    finally:
        try:
            db.put(conn, "sort_error", error)
        finally:
            sorter["running"] = False
            sorting.release()


def sort_in_background():
    conn = db.connect()
    try:
        sort_payees(conn, again=True)
    finally:
        conn.close()


def sort_batch(conn, some):
    ids = {r["name"]: r["id"] for r in conn.execute("SELECT * FROM categories")}
    asked = []
    for _, payments in some:
        mine = {name for name, id in ids.items() if any(r["my_category"] and r["category_id"] == id for r in payments)}
        asked.append(describe(payments) | ({"customer_says": sorted(mine)} if mine else {}))
    answers = ai.sort(db.get(conn, "ai_key"), asked, list(ids), tokens(conn))
    with db.write(conn):
        for (store, _), (name, sure, guesses) in zip(some, answers):
            conn.execute("INSERT INTO payees (store, category_id, sure, guesses) SELECT ?, (SELECT id FROM categories WHERE name = ?), ?, ? WHERE 1"  # you may have picked one while AI was busy
                         " ON CONFLICT (store) DO UPDATE SET category_id = excluded.category_id, sure = excluded.sure, guesses = excluded.guesses WHERE sure != 2 OR category_id IS NULL",
                         (store, name, int(sure and name != ""), ",".join(str(ids[g]) for g in guesses[:3])))
        db.refresh(conn)


def read_waiting(conn, status="new", use_ai=None):
    """Read waiting emails. Unless told otherwise, new layouts wait for you to teach them; AI only reads them unasked if you chose that in Settings."""
    if use_ai is None:
        use_ai = db.get(conn, "ai_auto") == "1"
    db.process(conn, (lambda mail, names: ask_ai(conn, mail, names)) if use_ai and db.get(conn, "ai_key") else None, status)
    convert(conn)


def convert(conn):
    """Fill in missing S$ amounts, then categories, because the time rules look at the S$ amount."""
    if not DEMO:
        rates.fill(conn)
    with db.write(conn):
        db.refresh(conn)


def check_gmail():
    """Fetch new emails, then any date range that was asked for. The caller holds the syncing lock, and this releases it."""
    try:
        conn = db.connect()
        try:
            db.put(conn, "last_try", db.now().isoformat())
            progress.update(running=True, done=0, total=0, added=0, error="")

            def report(done, total):
                progress.update(done=done, total=total)

            try:
                progress["added"] += gmail.fetch(conn, report=report)
                if scan := db.get(conn, "scan"):  # kept until it finishes, so an interrupted one carries on at the next sync
                    progress["added"] += gmail.fetch(conn, scan.split(), report)
                    db.put(conn, "scan", "")
            except ValueError as problem:
                progress["error"] = str(problem)
            with working:
                read_waiting(conn)  # even after an error, for the emails that did arrive
            if db.get(conn, "ai_sort") == "1" and db.get(conn, "ai_key") and sorting.acquire(blocking=False):
                sort_payees(conn)
            db.put(conn, "sync_error", progress["error"])
            if not progress["error"]:
                db.put(conn, "last_sync", db.now().isoformat())
        finally:
            conn.close()
    except Exception as problem:  # the timer has to outlive any single failure
        print("Gmail check failed:", repr(problem), flush=True)
        progress["error"] = "The sync hit a problem. The server's log has the details."
    finally:
        progress["running"] = False
        syncing.release()


def slots(now, every, start, stop):
    """The latest scheduled check up to now, and the next one. They run every so many minutes from start to stop, which may be past midnight."""
    first = now.replace(hour=int(start[:2]), minute=int(start[3:]), second=0, microsecond=0)
    if first > now:
        first -= timedelta(days=1)
    final = (int(stop[:2]) * 60 + int(stop[3:]) - int(start[:2]) * 60 - int(start[3:])) % 1440 // every
    step = min(int((now - first).total_seconds() // 60) // every, final)
    return first + timedelta(minutes=step * every), first + (timedelta(minutes=(step + 1) * every) if step < final else timedelta(days=1))


def schedule(conn):
    return slots(db.now(), int(db.get(conn, "sync_every", "60")), db.get(conn, "sync_from", "10:00"), db.get(conn, "sync_to", "23:00"))


def keep_checking():
    while True:
        try:
            conn = db.connect()
            try:
                due = db.get(conn, "gmail_password") and not gmail.paused(conn) and db.get(conn, "last_try") < schedule(conn)[0].isoformat()
            finally:
                conn.close()
            if due and syncing.acquire(blocking=False):
                check_gmail()
        except Exception as problem:
            print("Gmail timer failed:", repr(problem), flush=True)
        time.sleep(30)


@asynccontextmanager
async def lifespan(_):
    db.setup()
    if not DEMO:
        threading.Thread(target=keep_checking, daemon=True).start()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if NO_LOGIN and request.url.hostname not in ("localhost", "127.0.0.1"):
        return JSONResponse({"detail": "Open this at localhost."}, 403)
    if path.startswith("/api/"):
        # Other sites can't send this header, so they can't act through your signed-in browser.
        if request.method != "GET" and request.headers.get("x-app") != "1":
            return JSONResponse({"detail": "Reload the page and try again."}, 403)
        if path not in ("/api/me", "/api/login") and not signed_in(request):
            return JSONResponse({"detail": "Sign in first."}, 401)
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store" if path.startswith("/api/") else "no-cache"
    return response


def open_db():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


DB = Annotated[sqlite3.Connection, Depends(open_db)]


# --- Sign-in ---

def session_key(token):
    return "session:" + hashlib.sha256(token.encode()).hexdigest()  # hashed, so a copy of the database can't be used to sign in


def signed_in(request):
    if NO_LOGIN:
        return True
    token = request.cookies.get("session")
    if not token:
        return False
    conn = db.connect()
    try:
        return float(db.get(conn, session_key(token), "0")) > time.time()
    finally:
        conn.close()


def stay_signed_in(conn, response, token):
    db.put(conn, session_key(token), time.time() + STAY)
    response.set_cookie("session", token, max_age=STAY, httponly=True, samesite="strict")


def scramble(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=2**26).hex()


class Login(BaseModel):
    password: str = Field(max_length=200)


@app.get("/api/me")
def me(request: Request, response: Response, conn: DB):
    ok = signed_in(request)
    if ok and not NO_LOGIN:
        stay_signed_in(conn, response, request.cookies["session"])  # each visit starts the 90 days again
    return {"signed_in": ok, "new": not db.get(conn, "password"), "demo": DEMO, "login": not NO_LOGIN}


@app.post("/api/login")
def login(body: Login, response: Response, conn: DB):
    with signing_in:  # one at a time, and slow when wrong, so guessing gets nowhere
        saved = db.get(conn, "password")
        if not saved:
            if len(body.password) < 8:
                raise HTTPException(400, "Use at least 8 characters.")
            salt = secrets.token_bytes(16)
            db.put(conn, "password", salt.hex() + ":" + scramble(body.password, salt))
        else:
            salt, expected = saved.split(":")
            if not hmac.compare_digest(scramble(body.password, bytes.fromhex(salt)), expected):
                time.sleep(1)
                raise HTTPException(403, "That password isn't right.")
    conn.execute("DELETE FROM settings WHERE key LIKE 'session:%' AND CAST(value AS REAL) < ?", (time.time(),))
    stay_signed_in(conn, response, secrets.token_urlsafe(32))
    return {}


@app.post("/api/logout")
def logout(request: Request, response: Response, conn: DB):
    conn.execute("DELETE FROM settings WHERE key = ?", (session_key(request.cookies.get("session", "")),))
    response.delete_cookie("session")
    return {}


# --- Dashboard ---

Month = Annotated[str, Field(pattern=r"^20\d\d-(0[1-9]|1[0-2])$")]


def total(conn, start, stop):
    return conn.execute(f"SELECT coalesce(sum({SPENT}), 0) FROM {db.parts()} WHERE at >= ? AND at < ?", (start, stop)).fetchone()[0]


def month_before(month, n=1):
    y, m = map(int, month.split("-"))
    y, m = divmod(y * 12 + m - 1 - n, 12)
    return f"{y}-{m + 1:02}"


def listed(source):
    return f"""SELECT t.*, c.name AS category, c.icon, e.how FROM {source} t
        LEFT JOIN categories c ON c.id = t.category_id LEFT JOIN emails e ON e.id = t.email_id"""


@app.get("/api/dashboard")
def dashboard(month: Month, conn: DB):
    today = db.now().date()
    this_month = today.isoformat()[:7]
    first, after = month + "-01", month_before(month, -1) + "-01"
    y, m = map(int, month.split("-"))
    length = calendar.monthrange(y, m)[1]
    elapsed = today.day if month == this_month else length
    spent = total(conn, first, after)
    earlier = month_before(month)
    same_point = first  # a finished month is compared with the whole month before it
    if month == this_month:
        same_point = min(first, (date.fromisoformat(earlier + "-01") + timedelta(days=elapsed)).isoformat())
    by_day = dict(conn.execute(f"SELECT substr(at, 1, 10), sum({SPENT}) FROM {db.parts()} WHERE at >= ? AND at < ? GROUP BY 1", (first, after)).fetchall())
    by_month = dict(conn.execute(f"SELECT substr(at, 1, 7), sum({SPENT}) FROM {db.parts()} GROUP BY 1").fetchall())
    # A month still in progress would drag the average down. So would the first one, which usually starts partway through.
    full = [by_month.get(k, 0) for k in (month_before(this_month, n) for n in range(1, 13)) if k > min(by_month, default=k)]
    moved, income = conn.execute(
        # Money moved can send two emails, one leaving and one arriving, so an arrival only counts if nothing matching left.
        "SELECT coalesce(sum(CASE WHEN kind = 'transfer' AND NOT (type = 'transfer_in' AND EXISTS (SELECT 1 FROM transactions o WHERE o.kind = 'transfer' AND o.type != 'transfer_in'"
        " AND o.cents = t.cents AND o.currency = t.currency AND o.account != t.account AND abs(julianday(o.at) - julianday(t.at)) * 1440 < 10.5)) THEN sgd END), 0),"
        " coalesce(sum(CASE WHEN kind = 'income' THEN sgd END), 0) FROM transactions t WHERE at >= ? AND at < ?", (first, after)).fetchone()
    return {
        "today": today.isoformat(), "spent": spent, "before": total(conn, earlier + "-01", same_point),
        "spent_today": total(conn, today.isoformat(), (today + timedelta(1)).isoformat()),
        "per_day": round(median(by_day.get(f"{month}-{d:02}", 0) for d in range(1, elapsed + 1))),  # days with no spending count as 0
        "per_month": round(sum(full) / len(full)) if full else None, "full_months": len(full),
        "moved": moved, "income": income,
        "days": [{"date": f"{month}-{d:02}", "cents": by_day.get(f"{month}-{d:02}", 0)} for d in range(1, length + 1)],
        "months": [{"month": k, "cents": by_month.get(k, 0)} for k in (month_before(month, n) for n in range(11, -1, -1))],
        "categories": [dict(r) for r in conn.execute(
            f"SELECT c.id, c.name, c.icon, sum({SPENT}) AS cents, count(*) AS payments FROM {db.parts()} t LEFT JOIN categories c ON c.id = t.category_id"
            " WHERE at >= ? AND at < ? AND kind IN ('spend', 'refund') AND sgd IS NOT NULL GROUP BY c.id ORDER BY cents DESC", (first, after))],
        "merchants": [dict(r) for r in conn.execute(
            f"SELECT merchant, sum({SPENT}) AS cents, count(*) AS payments FROM {db.parts()} WHERE at >= ? AND at < ? AND kind IN ('spend', 'refund') AND sgd IS NOT NULL"
            " GROUP BY merchant COLLATE NOCASE ORDER BY cents DESC LIMIT 6", (first, after))],
        "recent": [dict(r) for r in conn.execute(listed(db.parts()) + " WHERE at >= ? AND at < ? ORDER BY at DESC, t.id DESC LIMIT 7", (first, after))],
        **counts(conn),
    }


def counts(conn):
    return {
        "review": conn.execute("SELECT count(*) FROM emails WHERE status = 'review'").fetchone()[0],
        "no_rate": conn.execute("SELECT count(*) FROM transactions WHERE sgd IS NULL AND kind != 'transfer'").fetchone()[0],
    }


# --- Transactions ---

@app.get("/api/transactions")
def transactions(conn: DB, month: Month | None = None, q: str = "", category: str = "", kind: str = ""):
    where, values = ["1"], []
    if month:
        where.append("substr(at, 1, 7) = ?")
        values.append(month)
    if q:
        where.append("instr(lower(merchant || ' ' || note), lower(?))")
        values.append(q)
    if category == "none":
        where.append("t.category_id IS NULL AND kind IN ('spend', 'refund')")
    elif category:
        where.append("t.category_id = ?")
        values.append(category)
    if kind:
        where.append("kind = ?")
        values.append(kind)
    return [dict(r) for r in conn.execute(f"{listed(db.parts() if month else db.WHOLE)} WHERE {' AND '.join(where)} ORDER BY at DESC, t.id DESC", values)]


Cents = Annotated[int, Field(gt=0, lt=10**13)]  # room for rupiah and dong
Kind = Literal["spend", "refund", "income", "transfer"]


class Edit(BaseModel):
    merchant: str = Field(min_length=1, max_length=200)
    cents: Cents
    currency: str = Field(pattern="^[A-Z]{3}$")
    sgd: Cents | None = None
    at: datetime
    kind: Kind
    category_id: int | None = None
    note: str = Field(default="", max_length=500)
    months: int = Field(default=1, ge=1, le=60)  # split over this many, counting the month it was paid
    always: bool = False  # file this merchant under the category from now on


def save(conn, body, old):
    sgd = body.cents if body.currency == parser.HOME else body.sgd
    at = body.at.replace(tzinfo=None).isoformat(timespec="minutes")
    months = body.months if body.kind == "spend" else 1
    estimated = bool(old and old["estimated"] and sgd == old["sgd"] and body.currency != parser.HOME)
    if estimated and (body.cents, body.currency, at[:10]) != (old["cents"], old["currency"], old["at"][:10]):
        sgd, estimated = None, False  # what it was worked out from has changed, so do it again
    with db.write(conn):
        if old is None:
            id = conn.execute(
                "INSERT INTO transactions (type, kind, cents, currency, sgd, merchant, at, note, months, category_id, my_kind, my_category) VALUES ('card_spend', ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
                (body.kind, body.cents, body.currency, sgd, body.merchant.strip(), at, body.note, months, body.category_id, body.category_id is not None)).lastrowid
        else:
            id = old["id"]
            mine = (body.category_id is not None and (old["my_category"] or body.category_id != old["category_id"])) and not body.always
            conn.execute(
                "UPDATE transactions SET kind = ?, cents = ?, currency = ?, sgd = ?, estimated = ?, merchant = ?, at = ?, note = ?, months = ?, category_id = ?, my_kind = ?, my_category = ? WHERE id = ?",
                (body.kind, body.cents, body.currency, sgd, estimated, body.merchant.strip(), at, body.note, months, body.category_id,
                 old["my_kind"] or body.kind != old["kind"], mine, id))
        word = " ".join(body.merchant.replace(",", " ").split())
        if body.always and body.category_id and word:
            conn.execute("DELETE FROM rules WHERE words = ? COLLATE NOCASE", (word,))
            conn.execute("INSERT INTO rules (category_id, words) VALUES (?, ?)", (body.category_id, word))
        db.refresh(conn)
    if sgd is None:
        convert(conn)
    return {"id": id}


@app.post("/api/transactions")
def add(body: Edit, conn: DB):
    return save(conn, body, None)


@app.put("/api/transactions/{id}")
def edit(id: int, body: Edit, conn: DB):
    old = conn.execute("SELECT * FROM transactions WHERE id = ?", (id,)).fetchone()
    if not old:
        raise HTTPException(404, "That transaction is gone.")
    return save(conn, body, old)


@app.delete("/api/transactions/{id}")
def remove(id: int, conn: DB):
    with db.write(conn):
        conn.execute("DELETE FROM transactions WHERE id = ?", (id,))  # its email stays, so it won't be imported again
        db.refresh(conn)
    return {}


@app.get("/api/export.csv")
def export(conn: DB):
    out = io.StringIO()
    sheet = csv.writer(out)
    sheet.writerow(["Date", "Time", "Payee", "Kind", "Category", "Amount", "Currency", "Amount in SGD", "SGD is an estimate", "Account", "Note", "Split over months"])
    safe = lambda text: "'" + text if text[:1] in tuple("=+-@\t") else text  # stops a spreadsheet running a payee as a formula
    money = lambda cents: "" if cents is None else f"{cents / 100:.2f}"
    for r in conn.execute(listed(db.WHOLE) + " ORDER BY at"):
        sheet.writerow([r["at"][:10], r["at"][11:], safe(r["merchant"]), r["kind"], safe(r["category"] or ""), money(r["cents"]), r["currency"], money(r["sgd"]), "yes" if r["estimated"] else "", r["account"], safe(r["note"]), r["months"] if r["months"] > 1 and r["kind"] == "spend" else ""])
    return Response("\ufeff" + out.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=transactions.csv"})


# --- Categories and rules ---

class Category(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    icon: str


class Rule(BaseModel):
    category_id: int
    words: str = Field(default="", max_length=1000)
    days: str = Field(default="", pattern="^[0-6]{0,7}$")
    start: str = Field(default="", pattern=r"^(([01]\d|2[0-3]):[0-5]\d)?$")
    stop: str = Field(default="", pattern=r"^(([01]\d|2[0-3]):[0-5]\d)?$")
    low: Annotated[int, Field(ge=0, lt=10**13)] = 0  # cents in SGD, 0 for no limit
    high: Annotated[int, Field(ge=0, lt=10**13)] = 0


@app.get("/api/categories")
def categories(conn: DB):
    return {"categories": [dict(r) for r in conn.execute("SELECT * FROM categories ORDER BY id")],
            "rules": [dict(r) for r in conn.execute("SELECT * FROM rules ORDER BY words = '', id DESC")]}


@app.put("/api/categories/{id}")  # 0 adds a new one
def save_category(id: int, body: Category, conn: DB):
    if body.icon not in ICONS:
        raise HTTPException(400, "Pick an icon.")
    try:
        if id:
            conn.execute("UPDATE categories SET name = ?, icon = ? WHERE id = ?", (body.name.strip(), body.icon, id))
        else:
            conn.execute("INSERT INTO categories (name, icon) VALUES (?, ?)", (body.name.strip(), body.icon))
    except sqlite3.IntegrityError:
        raise HTTPException(400, "You already have a category with that name.")
    return {}


@app.delete("/api/categories/{id}")
def remove_category(id: int, conn: DB):
    with db.write(conn):
        conn.execute("UPDATE transactions SET my_category = 0 WHERE category_id = ?", (id,))
        conn.execute("DELETE FROM categories WHERE id = ?", (id,))
        db.refresh(conn)
    return {}


@app.put("/api/rules/{id}")  # 0 adds a new one
def save_rule(id: int, body: Rule, conn: DB):
    words = ", ".join(w.strip() for w in body.words.split(",") if w.strip())
    if not words and not (body.days and body.start and body.stop):
        raise HTTPException(400, "Enter some payee words, or pick days and times.")
    if not words and body.high and body.low > body.high:
        raise HTTPException(400, "The lowest amount is above the highest.")
    values = (body.category_id, words) + (("", "", "", 0, 0) if words else (body.days, body.start, body.stop, body.low, body.high))
    with db.write(conn):
        if id:
            conn.execute("UPDATE rules SET category_id = ?, words = ?, days = ?, start = ?, stop = ?, low = ?, high = ? WHERE id = ?", (*values, id))
        else:
            conn.execute("INSERT INTO rules (category_id, words, days, start, stop, low, high) VALUES (?, ?, ?, ?, ?, ?, ?)", values)
        db.refresh(conn)
    return {}


@app.delete("/api/rules/{id}")
def remove_rule(id: int, conn: DB):
    with db.write(conn):
        conn.execute("DELETE FROM rules WHERE id = ?", (id,))
        db.refresh(conn)
    return {}


@app.get("/api/payees")
def payees(conn: DB):
    """Payees to check: some payment has no category, or AI only guessed. Each comes with its three likeliest categories."""
    waiting, found = db.unsorted(conn), []
    _, said = db.sorted_payees(conn, {r["merchant"] for payments in waiting.values() for r in payments})
    timed = conn.execute("SELECT * FROM rules WHERE words = '' ORDER BY id DESC").fetchall()
    common = [r["id"] for r in conn.execute("SELECT c.id FROM categories c LEFT JOIN transactions t ON t.category_id = c.id GROUP BY c.id ORDER BY count(t.id) DESC, c.id")]
    for store, payments in waiting.items():
        answer = said.get(store)
        guess = answer and answer["category_id"]
        if answer["sure"] if guess else all(r["category_id"] for r in payments):
            continue
        fits = [next((x["category_id"] for x in timed if db.rule_fits(x, r["merchant"], r["at"], r["sgd"])), None) for r in payments]
        usual, count = Counter(fits).most_common(1)[0]
        ai_says = [int(g) for g in answer["guesses"].split(",") if g] if answer else []
        # Most payments at mealtimes comes first, then AI, and your most used categories fill what's left.
        ranked = dict.fromkeys([usual if count * 2 > len(fits) else None, guess, *ai_says, *common])
        found.append({
            "store": store, "name": payments[0]["merchant"], "count": len(payments), "guess": guess, "asked": bool(guess or ai_says),
            "guesses": [id for id in ranked if id in common][:3], "how": describe(payments)["how"],
            "sgd": sum((r["sgd"] or 0) * (-1 if r["kind"] == "refund" else 1) for r in payments),
            "payments": [{k: r[k] for k in ("merchant", "at", "cents", "currency", "sgd", "kind", "note")} for r in payments[:6]]})
    return {"payees": sorted(found, key=lambda p: -p["sgd"]), "has_ai": bool(db.get(conn, "ai_key")), "error": db.get(conn, "sort_error")}


class Payee(BaseModel):
    store: str = Field(min_length=1, max_length=300)
    category_id: int | None = None
    undo: bool = False  # back to AI's guess, which is category_id then


@app.put("/api/payees")
def save_payee(body: Payee, conn: DB):
    if not body.category_id and not body.undo:
        raise HTTPException(400, "Pick a category.")
    try:
        with db.write(conn):
            conn.execute("INSERT INTO payees (store, category_id, sure) VALUES (?, ?, ?) ON CONFLICT (store) DO UPDATE SET category_id = excluded.category_id, sure = excluded.sure",
                         (body.store, body.category_id, 0 if body.undo else 2))
            conn.execute("DELETE FROM payees WHERE store = ? AND category_id IS NULL AND guesses = ''", (body.store,))  # nothing left to remember
            db.refresh(conn)
    except sqlite3.IntegrityError:
        raise HTTPException(400, "Pick a category.")
    return {}


@app.post("/api/payees/sort")
def sort_now(conn: DB):
    if not db.get(conn, "ai_key"):
        raise HTTPException(400, "Add an AI key in Settings first.")
    if not sorting.acquire(blocking=False):
        raise HTTPException(409, "AI is already sorting.")
    try:
        sorter.update(running=True, done=0, total=0)
        threading.Thread(target=sort_in_background, daemon=True).start()
    except BaseException:
        sorter["running"] = False
        sorting.release()
        raise
    return {}


@app.get("/api/payees/sort")
def sort_progress(conn: DB):
    return {**sorter, "error": db.get(conn, "sort_error")}


# --- Emails and templates ---

@app.get("/api/emails")
def emails(conn: DB):
    return {
        "review": [{**dict(r), "layout": f"{r['sender']} {parser.subject_shape(r['subject'])} {parser.meaning(db.as_mail(r))}"} for r in conn.execute("SELECT * FROM emails WHERE status = 'review' ORDER BY received DESC, id DESC")],
        "templates": [dict(r) for r in conn.execute("SELECT id, sender, subject, type, active, seen FROM templates ORDER BY active DESC, seen DESC, id")],
        "how": dict(conn.execute("SELECT how, count(*) FROM emails WHERE how != '' GROUP BY how").fetchall()),
        "has_ai": bool(db.get(conn, "ai_key")),
    }


@app.get("/api/emails/{id}")
def email(id: int, conn: DB):
    row = conn.execute("SELECT * FROM emails WHERE id = ?", (id,)).fetchone()
    if not row:
        raise HTTPException(404, "That email is gone.")
    return dict(row)


@app.post("/api/emails/{id}/suggest")
def suggest(id: int, conn: DB):
    """What AI makes of a review email. Nothing is saved until you confirm it with an answer."""
    if not db.get(conn, "ai_key"):
        raise HTTPException(400, "Add an AI key in Settings first.")
    row = conn.execute("SELECT * FROM emails WHERE id = ? AND status = 'review'", (id,)).fetchone()
    if not row:
        raise HTTPException(404, "That email has already been dealt with.")
    try:
        found, category = ask_ai(conn, db.as_mail(row), [r["name"] for r in conn.execute("SELECT name FROM categories")])
    except ValueError as problem:
        raise HTTPException(502, str(problem))
    if found.get("ref"):
        found["merchant"] += f" ({found['refkind']} ending {found['ref']})"
    return {**found, "category": category}


class Answer(BaseModel):
    type: Literal["card_spend", "transfer_out", "transfer_in", "refund", "card_payment", "own_transfer", "ignore"]
    merchant: str = Field(default="", max_length=200)
    cents: Annotated[int, Field(ge=0, lt=10**13)] = 0
    sgd: Cents | None = None
    currency: str = Field(default="SGD", pattern="^[A-Z]{3}$")
    at: datetime | None = None
    account: str = Field(default="", max_length=30)  # these two only come from an AI suggestion
    category: str = Field(default="", max_length=60)
    every: bool = False  # for ignore: skip every email like this one


@app.post("/api/emails/{id}/answer")
def answer(id: int, body: Answer, conn: DB):
    """What a review email really says, from you. The app learns its layout, then retries the others that were waiting."""
    with working:
        row = conn.execute("SELECT * FROM emails WHERE id = ? AND status = 'review'", (id,)).fetchone()
        if not row:
            raise HTTPException(404, "That email has already been dealt with.")
        mail = db.as_mail(row)
        if body.type == "ignore":
            found, learn = {"type": "ignore"}, body.every
        else:
            if not body.merchant.strip() or not body.cents or not body.at:
                raise HTTPException(400, "Fill in the payee, amount and date.")
            merchant, refkind, ref = parser.split_ref(body.merchant)
            # Your account, not the one printed beside the payee.
            digits = re.search(r"ending (\d{3,})", re.sub(re.escape(merchant) + r"(?!\s*\n)" + parser.REF, "", mail["text"], flags=re.I))
            found = {"type": body.type, "cents": body.cents, "currency": body.currency, "sgd": body.sgd if body.currency != parser.HOME else None, "merchant": merchant, "refkind": refkind, "ref": ref,
                     "account": body.account or (digits[1] if digits else ""), "at": body.at.replace(tzinfo=None, second=0, microsecond=0)}
            learn = True
        category = conn.execute("SELECT id FROM categories WHERE name = ?", (body.category,)).fetchone()
        with db.write(conn):
            db.finish(conn, row, found, "you", category and category[0])
            learned = learn and db.remember(conn, mail, found, active=1)
        waiting = "SELECT count(*) FROM emails WHERE status = 'review'"
        before = conn.execute(waiting).fetchone()[0]
        read_waiting(conn, "review", use_ai=False)
        return {"learned": bool(learned), "others": before - conn.execute(waiting).fetchone()[0]}


class Dismiss(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=10000)


@app.post("/api/emails/dismiss")
def dismiss(body: Dismiss, conn: DB):
    """These review emails aren't payments. Later ones like them are skipped too, unless they show an amount."""
    with working, db.write(conn):
        rows = [row for id in body.ids if (row := conn.execute("SELECT * FROM emails WHERE id = ? AND status = 'review'", (id,)).fetchone())]
        if not rows:
            raise HTTPException(404, "That email has already been dealt with.")
        for row in rows:
            db.finish(conn, row, {"type": "ignore"}, "you")
            if not parser.MONEY.search(row["text"]):
                db.remember(conn, db.as_mail(row), {"type": "ignore"}, active=1)
    return {}


@app.post("/api/emails/retry")
def retry(conn: DB):
    with working:
        read_waiting(conn, "review", use_ai=True)
    return counts(conn)


@app.delete("/api/templates/{id}")
def remove_template(id: int, conn: DB):
    conn.execute("DELETE FROM templates WHERE id = ?", (id,))
    return {}


@app.post("/api/import")
def import_files(files: list[UploadFile], conn: DB):
    with working:
        mails = []
        for file in files:  # check them all before saving any
            raw = file.file.read(5_000_001)
            if len(raw) > 5_000_000 or not re.search(rb"^from:", raw[:200_000], re.I | re.M):
                raise HTTPException(400, f"{file.filename} isn't an .eml email file.")
            mails.append(raw)
        added = sum(db.add_email(conn, raw) for raw in mails)
        read_waiting(conn)
    return {"added": added, "known": len(files) - added, **counts(conn)}


# --- Settings ---

Clock = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]


class Settings(BaseModel):
    gmail_user: str = Field(max_length=200)
    gmail_password: str = Field(default="", max_length=200)  # empty keeps the saved one
    senders: str = Field(max_length=1000, pattern=r"^[\w.@+, -]*$")
    since: date
    ai_key: str = Field(default="", max_length=300)
    ai_auto: bool = False
    ai_sort: bool = False
    sync_every: int = Field(default=60, ge=15, le=1440)  # minutes
    sync_from: Clock = "10:00"
    sync_to: Clock = "23:00"


@app.get("/api/settings")
def settings(conn: DB):
    calls, tokens_in, tokens_out = conn.execute("SELECT count(*), coalesce(sum(input), 0), coalesce(sum(output), 0) FROM ai_calls WHERE at >= ?", (db.now().isoformat()[:7],)).fetchone()
    return {
        "gmail_user": db.get(conn, "gmail_user"), "has_gmail": bool(db.get(conn, "gmail_password")), "has_ai": bool(db.get(conn, "ai_key")), "ai_auto": db.get(conn, "ai_auto") == "1", "ai_sort": db.get(conn, "ai_sort") == "1",
        "senders": db.get(conn, "senders", "dbs.com, maribank.sg, wise.com"), "since": db.get(conn, "since", f"{db.now().year}-01-01"), "own": db.get(conn, "own", db.OWN),
        "sync_every": int(db.get(conn, "sync_every", "60")), "sync_from": db.get(conn, "sync_from", "10:00"), "sync_to": db.get(conn, "sync_to", "23:00"),
        "next_sync": max(schedule(conn)[1], gmail.paused(conn) or datetime.min).isoformat(), "scan": db.get(conn, "scan"),
        "last_sync": db.get(conn, "last_sync"), "sync_error": db.get(conn, "sync_error"), "ai_model": ai.MODEL,
        "ai_calls": calls, "ai_cost": (tokens_in * ai.PRICE[0] + tokens_out * ai.PRICE[1]) / 1e6,
    }


@app.put("/api/settings")
def save_settings(body: Settings, conn: DB):
    if (body.gmail_password or db.get(conn, "gmail_password")) and not (body.gmail_user and body.senders.strip(" ,")):
        raise HTTPException(400, "Enter the Gmail address and at least one sender.")
    with db.write(conn):
        for key in ("gmail_user", "senders", "since", "sync_every", "sync_from", "sync_to"):
            db.put(conn, key, str(getattr(body, key)).strip())
        if body.gmail_password:
            db.put(conn, "last_try", "")  # check within 30 seconds, whatever the schedule says
            db.put(conn, "gmail_password", body.gmail_password.replace(" ", ""))  # Google shows app passwords in groups of four
        if body.ai_key:
            db.put(conn, "ai_key", body.ai_key.strip())
        db.put(conn, "ai_auto", int(body.ai_auto))
        db.put(conn, "ai_sort", int(body.ai_sort))
        db.refresh(conn)
    return {}


class Own(BaseModel):
    own: list[Annotated[str, Field(min_length=1, max_length=100, pattern="^[^,]+$")]] = Field(max_length=50)


@app.put("/api/settings/own")
def save_own(body: Own, conn: DB):
    with db.write(conn):
        db.put(conn, "own", ", ".join(body.own))
        db.refresh(conn)
    return {}


@app.delete("/api/settings/{key}")
def forget(key: Literal["gmail_password", "ai_key"], conn: DB):
    db.put(conn, key, "")
    return {}


class Days(BaseModel):
    first: date
    last: date


@app.post("/api/sync")
def sync(conn: DB, days: Days | None = None):
    """Start a sync in the background: new emails, plus everything missing from a range of dates if one is given."""
    if DEMO:
        raise HTTPException(400, "This is sample data, so there's no Gmail to sync.")
    if not db.get(conn, "gmail_password"):
        raise HTTPException(400, "Connect Gmail in Settings first.")
    if days and not date(2004, 1, 1) <= days.first <= days.last <= date(2100, 1, 1):
        raise HTTPException(400, "The first date has to be before the last.")
    if until := gmail.paused(conn):
        raise HTTPException(429, f"Gmail asked for a break. You can sync again at {until:%H:%M on %d %b}.")
    if not syncing.acquire(blocking=False):
        raise HTTPException(409, "A sync is already running.")
    try:
        if days:
            db.put(conn, "scan", f"{days.first} {days.last}")
        progress["running"] = True
        threading.Thread(target=check_gmail, daemon=True).start()
    except BaseException:
        progress["running"] = False
        syncing.release()
        raise
    return {}


@app.get("/api/sync")
def sync_progress(conn: DB):
    return {**progress, **counts(conn)}


app.mount("/", StaticFiles(directory=db.HERE / "web", html=True))
