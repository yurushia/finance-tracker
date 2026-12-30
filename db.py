"""The SQLite database: reading emails into transactions, and deciding what each one counts as."""
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import parser

HERE = Path(__file__).parent
PATH = os.environ.get("DB_PATH", str(HERE / "finance.db"))
TZ = ZoneInfo(os.environ.get("TZ_NAME", "Asia/Singapore"))

SCHEMA = """
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, icon TEXT NOT NULL);
CREATE TABLE rules (
    id INTEGER PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES categories ON DELETE CASCADE,
    words TEXT NOT NULL DEFAULT '',      -- comma separated; empty means a time rule
    days TEXT NOT NULL DEFAULT '',       -- digits, 0 = Monday
    start TEXT NOT NULL DEFAULT '', stop TEXT NOT NULL DEFAULT ''
);
CREATE TABLE templates (
    id INTEGER PRIMARY KEY, sender TEXT NOT NULL, subject TEXT NOT NULL, meaning TEXT NOT NULL,
    type TEXT NOT NULL, pattern TEXT NOT NULL,
    active INTEGER NOT NULL, seen INTEGER NOT NULL DEFAULT 0,
    UNIQUE (sender, subject, meaning, pattern)
);
CREATE TABLE emails (
    id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, sender TEXT NOT NULL, subject TEXT NOT NULL,
    received TEXT NOT NULL, text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',  -- new, done, ignored or review
    how TEXT NOT NULL DEFAULT '',        -- template, ai or you
    reason TEXT NOT NULL DEFAULT ''
);
CREATE TABLE transactions (
    id INTEGER PRIMARY KEY, email_id INTEGER UNIQUE REFERENCES emails,
    type TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'spend',  -- kind: spend, refund, income or transfer
    cents INTEGER NOT NULL, currency TEXT NOT NULL, sgd INTEGER,  -- sgd is empty until a foreign amount is converted
    estimated INTEGER NOT NULL DEFAULT 0,  -- 1 when sgd came from a published rate, not from the bank
    merchant TEXT NOT NULL, refkind TEXT NOT NULL DEFAULT '', ref TEXT NOT NULL DEFAULT '',
    account TEXT NOT NULL DEFAULT '', at TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
    category_id INTEGER REFERENCES categories ON DELETE SET NULL,
    ai_category_id INTEGER REFERENCES categories ON DELETE SET NULL,
    my_kind INTEGER NOT NULL DEFAULT 0, my_category INTEGER NOT NULL DEFAULT 0  -- 1 when set by hand
);
CREATE INDEX transactions_at ON transactions (at);
CREATE TABLE ai_calls (at TEXT NOT NULL, model TEXT NOT NULL, input INTEGER NOT NULL, output INTEGER NOT NULL);
"""

CATEGORIES = {  # name: (icon, words that put a payment here)
    "Food": ("food", "restaurant, cafe, coffee, kopitiam, koufu, food, noodle, noodles, rice, chicken, thai, sushi, tori-q, toast, bakery, tuckshop, drink, drinks, tea, mcdonald, mcdonalds, kfc, burger king, subway, starbucks, grabfood, foodpanda, deliveroo"),
    "Groceries": ("cart", "fairprice, ntuc, sheng siong, cold storage, giant, redmart, 7-eleven, cheers"),
    "Transport": ("bus", "bus/mrt, simplygo, transitlink, ez-link, grab, gojek, tada, ryde, comfortdelgro, cdg, taxi, esso, shell, caltex, parking"),
    "Shopping": ("bag", "shopee, lazada, amazon, uniqlo, ikea, decathlon, courts, challenger, taobao, daiso, don don donki"),
    "Entertainment": ("film", "netflix, spotify, disney, youtube, golden village, shaw, cathay, cinema, ktv"),
    "Games": ("game", "steam, steamgames, nintendo, playstation, xbox, epic games, riot games, hoyoverse, razer gold"),
    "Bills": ("bill", "singtel, starhub, m1, simba, circles.life, sp group, sp services, insurance, prudential, aia, iras, town council"),
    "Health": ("heart", "guardian, watsons, unity, clinic, dental, hospital, polyclinic, pharmacy, gym"),
    "Friends & family": ("gift", ""),
    "Transfer": ("out", ""),
    "Other": ("dots", ""),
}
OWN = "Wise, MariBank, Mari Credit Card"  # moving money there isn't spending: each sends its own email when the money is spent
MEAL = (500, 2000)  # what a meal costs, in cents: the time alone would make a S$2,000 transfer at noon food
TIME_RULES = [("Food", "01234", "11:30", "12:30"), ("Food", "01234", "18:00", "19:30")]


def connect():
    # Every statement commits unless inside "with write()". FastAPI may move a request between threads, but only one uses it at a time.
    conn = sqlite3.connect(PATH, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


class write:
    """All or nothing for the statements inside."""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")

    def __exit__(self, kind, *_):
        self.conn.execute("ROLLBACK" if kind else "COMMIT")


def setup():
    conn = connect()
    conn.execute("PRAGMA journal_mode = WAL")
    if not conn.execute("PRAGMA user_version").fetchone()[0]:
        conn.executescript("BEGIN;" + SCHEMA + "PRAGMA user_version = 1; COMMIT;")
        with write(conn):
            for name, (icon, words) in CATEGORIES.items():
                category = conn.execute("INSERT INTO categories (name, icon) VALUES (?, ?)", (name, icon)).lastrowid
                if words:
                    conn.execute("INSERT INTO rules (category_id, words) VALUES (?, ?)", (category, words))
            for name, days, start, stop in TIME_RULES:
                conn.execute("INSERT INTO rules (category_id, days, start, stop) SELECT id, ?, ?, ? FROM categories WHERE name = ?", (days, start, stop, name))
            for template in json.loads((HERE / "templates.json").read_text("utf-8")):
                save_template(conn, template, active=1)
    # sure: 0 = AI's guess, 1 = AI is sure, 2 = picked by you. No category means AI couldn't tell.
    conn.execute("CREATE TABLE IF NOT EXISTS payees (store TEXT PRIMARY KEY, category_id INTEGER REFERENCES categories ON DELETE SET NULL, sure INTEGER NOT NULL)")
    # Added later: AI's best guesses, most likely first, as category ids with commas between.
    if "guesses" not in {c["name"] for c in conn.execute("PRAGMA table_info(payees)")}:
        with write(conn):
            conn.execute("ALTER TABLE payees ADD COLUMN guesses TEXT NOT NULL DEFAULT ''")
            for name in ("Friends & family", "Transfer"):  # only this once, so that deleting them sticks
                conn.execute("INSERT OR IGNORE INTO categories (name, icon) VALUES (?, ?)", (name, CATEGORIES[name][0]))
    # Added after the first release. low and high are cents in SGD, 0 for no limit.
    if "low" not in {c["name"] for c in conn.execute("PRAGMA table_info(rules)")}:
        with write(conn):
            conn.execute("ALTER TABLE rules ADD COLUMN low INTEGER NOT NULL DEFAULT 0")
            conn.execute("ALTER TABLE rules ADD COLUMN high INTEGER NOT NULL DEFAULT 0")
            conn.execute("UPDATE rules SET low = ?, high = ? WHERE words = '' AND category_id = (SELECT id FROM categories WHERE name = 'Food')", MEAL)
            for r in conn.execute("SELECT id, merchant FROM transactions WHERE ref = '' AND merchant LIKE '%(Mobile No. ending %'").fetchall():
                conn.execute("UPDATE transactions SET merchant = ?, refkind = ?, ref = ? WHERE id = ?", (*parser.split_ref(r["merchant"]), r["id"]))
            for r in conn.execute("SELECT id, words FROM rules WHERE words LIKE '%(Mobile No. ending %'").fetchall():
                conn.execute("UPDATE rules SET words = ? WHERE id = ?", (", ".join(parser.split_ref(w)[0] for w in r["words"].split(",")), r["id"]))
    # Added later: how many months a payment is split over, 1 when it isn't.
    if "months" not in {c["name"] for c in conn.execute("PRAGMA table_info(transactions)")}:
        conn.execute("ALTER TABLE transactions ADD COLUMN months INTEGER NOT NULL DEFAULT 1")
    with write(conn):
        refresh(conn)  # an update may have changed how payments are sorted
    conn.close()


def now():
    return datetime.now(TZ).replace(tzinfo=None, microsecond=0)


def get(conn, key, default=""):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def put(conn, key, value):
    conn.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, str(value)))


def save_template(conn, template, active):
    conn.execute(
        "INSERT INTO templates (sender, subject, meaning, type, pattern, active) VALUES (:sender, :subject, :meaning, :type, :pattern, :active)"
        " ON CONFLICT DO UPDATE SET type = excluded.type, active = max(active, excluded.active)", {**template, "active": active})


# --- Split payments ---

# Used in place of the transactions table. Each has its own at and sgd, and the payment's in whole_at and whole_sgd.
WHOLE = """(SELECT id, email_id, type, kind, cents, currency, sgd, estimated, merchant, refkind, ref, account, at, note, category_id, months,
    NULL AS part, at AS whole_at, sgd AS whole_sgd FROM transactions)"""


def parts():
    """A split payment as one row a month, with cents left over by rounding shared out so the rows add up to the whole.

    Months still to come are left out until their day arrives. The 31st becomes the last day of a shorter month.
    """
    return f"""(WITH RECURSIVE n(part) AS (SELECT 1 UNION ALL SELECT part + 1 FROM n WHERE part < (SELECT max(months) FROM transactions)),
        spread AS (SELECT id, email_id, type, kind, cents, currency, estimated, merchant, refkind, ref, account, note, category_id, months, part, at AS whole_at, sgd AS whole_sgd,
            sgd * part / months - sgd * (part - 1) / months AS sgd,
            min(date(at, '+' || (part - 1) || ' months'), date(at, 'start of month', '+' || part || ' months', '-1 day')) || substr(at, 11) AS at
            FROM transactions JOIN n ON part <= CASE kind WHEN 'spend' THEN months ELSE 1 END)
        SELECT * FROM spread WHERE part = 1 OR substr(at, 1, 10) <= '{now().date().isoformat()}')"""


# --- What a transaction counts as ---

# Grab bills everything as "Grab*". Judging by real payments, a number like "6-C8ABC" is a food order and "A-9ABC" is a ride. Others could be either.
GRAB_FOOD = re.compile(r"\bgrab\W+(?=\d+-C)", re.I)
GRAB_UNCLEAR = re.compile(r"\bgrab\b(?!\W+A-)", re.I)


def has_word(words, text):
    """Whole words only, so that "bus" doesn't match "business"."""
    if "grab" in text.lower():
        words, text = GRAB_FOOD.sub("GrabFood ", words), GRAB_FOOD.sub("GrabFood ", text)
    # Commas separate the words, so a name's own comma is saved as a space, and a space matches either.
    return any(re.search(r"(?<!\w)" + r"[\s,]+".join(map(re.escape, w.split())) + r"(?!\w)", text, re.I) for w in words.split(",") if w.strip())


def is_mine(own, merchant, ref):
    """From the start of the name only, so that "Wise" doesn't match "Penny Wise Mart"."""
    return any(w == ref or re.match(re.escape(w) + r"(?!\w)", merchant, re.I) for w in map(str.strip, own.split(",")) if w)


def rule_fits(rule, merchant, at, sgd):
    if rule["words"]:
        return has_word(rule["words"], merchant)
    if (rule["low"] or rule["high"]) and not (sgd and rule["low"] <= sgd <= (rule["high"] or float("inf"))):
        return False
    clock, start, stop = at[11:16], rule["start"], rule["stop"]
    inside = start <= clock <= stop if start <= stop else clock >= start or clock <= stop
    return inside and str(datetime.fromisoformat(at).weekday()) in rule["days"]


def stores(merchants):
    """{merchant: store}. Different spellings of one payee share a store."""
    found = {m: m.casefold() for m in merchants}
    masked = {s for s in found.values() if " " in s and all(w.endswith("x") for w in s.split())}
    known = defaultdict(set)
    for s in set(found.values()) - masked:
        known[tuple(map(len, s.split()))].add(s)
    real = {}
    for s in masked:  # PayNow now hides letters, so "TAX XIXX MEX" is the "TAN XIAO MEI" from before, if only one name fits
        shape = re.compile(" ".join(re.escape(w.rstrip("x")) + "." * (len(w) - len(w.rstrip("x"))) for w in s.split()))
        fits = [k for k in known[tuple(map(len, s.split()))] if shape.fullmatch(k)]
        if len(fits) == 1:
            real[s] = fits[0]
    return {m: real.get(s, s) for m, s in found.items()}


def sorted_payees(conn, merchants):
    """({merchant: store}, {store: its row in payees}). An answer saved under a masked name follows it to the full name."""
    saved = conn.execute("SELECT * FROM payees").fetchall()
    names = stores([*merchants, *(p["store"] for p in saved)])
    return names, {names[p["store"]]: p for p in sorted(saved, key=lambda p: (p["category_id"] is not None, p["sure"], names[p["store"]] == p["store"]))}  # the surest wins


def unsorted(conn):
    """{store: its payments} for each payee that no rule, and no habit of yours, puts in a category."""
    rows = conn.execute("SELECT * FROM transactions WHERE kind IN ('spend', 'refund') ORDER BY at DESC, id").fetchall()
    rules = conn.execute("SELECT * FROM rules WHERE words != ''").fetchall()
    merchants, found = {r["merchant"] for r in rows}, defaultdict(list)
    names, _ = sorted_payees(conn, merchants)
    ruled = {names[m] for m in merchants if any(has_word(x["words"], m) for x in rules)}
    for r in rows:
        if names[r["merchant"]] not in ruled:
            found[names[r["merchant"]]].append(r)
    return {s: some for s, some in found.items() if not usual([r["category_id"] for r in some if r["my_category"]])}


def usual(categories):
    """The category that at least two payments, and more than half of them, share. None if there isn't one."""
    category, count = Counter(categories).most_common(1)[0] if categories else (None, 0)
    return category if count >= 2 and count * 2 > len(categories) else None


def refresh(conn):
    """Work out kind and category again for everything not set by hand. Call it after any change to transactions or rules."""
    rows = [dict(r) for r in conn.execute("SELECT * FROM transactions ORDER BY at, id")]
    # Rules that name a merchant are more certain than rules that go by the time. Later rules win, so your own beat the built-in ones.
    rules = conn.execute("SELECT * FROM rules ORDER BY words = '', id DESC").fetchall()
    # An account is mine if a bank ever emailed me about money leaving it, or called it my own account.
    accounts = {r["account"] for r in rows if r["account"]} | {r["ref"] for r in rows if r["type"] == "own_transfer" and r["ref"]}
    mine = get(conn, "own", OWN)
    incoming = defaultdict(list)
    for r in rows:
        if r["type"] == "transfer_in":
            incoming[r["cents"], r["currency"]].append(r)
    matched = set()
    for r in rows:
        if r["type"] != "transfer_out":
            continue
        for other in incoming[r["cents"], r["currency"]]:
            gap = abs((datetime.fromisoformat(r["at"]) - datetime.fromisoformat(other["at"])).total_seconds())
            if other["id"] not in matched and gap <= 600 and r["account"] != other["account"]:
                matched |= {r["id"], other["id"]}  # out of one account and into another: the money never left
                break
    named, timed = [x for x in rules if x["words"]], [x for x in rules if not x["words"]]

    def first(some, r):
        return next((x["category_id"] for x in some if rule_fits(x, r["merchant"], r["at"], r["sgd"])), None)

    by_name = {r["merchant"]: r for r in rows}
    by_name = {name: first(named, r) for name, r in by_name.items()}  # once per payee, however many payments it has
    names, answers = sorted_payees(conn, by_name)
    by_store = {names[name]: category for name, category in by_name.items() if category}  # a rule for one spelling covers them all
    results, picked, seen = [], defaultdict(list), defaultdict(list)
    for r in rows:
        kind, category, store = r["kind"], r["category_id"], names[r["merchant"]]
        if not r["my_kind"]:
            to_me = (r["refkind"].lower() in ("a/c", "account") and r["ref"] in accounts) or is_mine(mine, r["merchant"], r["ref"])
            if r["type"] in ("own_transfer", "card_payment"):
                kind = "transfer"
            elif r["type"] in ("transfer_out", "transfer_in") and (to_me or r["id"] in matched):
                kind = "transfer"
            else:
                kind = {"transfer_in": "income", "refund": "refund"}.get(r["type"], "spend")
        if kind not in ("spend", "refund"):
            category = None
        elif not r["my_category"]:
            category = first(timed, r) or r["ai_category_id"]
        else:
            picked[store].append(category)
        if kind in ("spend", "refund"):
            seen[store].append(category)
        results.append((r, store, kind, category))
    # What you usually file a store under beats the time of day. Your own picks count first. Learned categories never count as evidence.
    # Then a payee sorted for sure, because a barber paid at lunchtime isn't food. AI's guesses only fill gaps.
    def habit(store):
        p = answers.get(store)
        sure, guess = (p["category_id"], None) if p and p["sure"] else (None, p and p["category_id"])
        return (p and p["sure"] == 2 and sure) or usual(picked[store]) or sure or usual(seen[store]), guess

    habits = {store: habit(store) for store in seen}
    changes = []
    for r, store, kind, category in results:
        if kind in ("spend", "refund") and not r["my_category"]:
            by_time = first(timed, r) if GRAB_UNCLEAR.search(GRAB_FOOD.sub("", r["merchant"])) else None
            category = by_time or by_name[r["merchant"]] or by_store.get(store) or habits[store][0] or category or habits[store][1]
        if (kind, category) != (r["kind"], r["category_id"]):
            changes.append((kind, category, r["id"]))
    conn.executemany("UPDATE transactions SET kind = ?, category_id = ? WHERE id = ?", changes)


# --- Emails ---

def has_email(conn, key):
    return conn.execute("SELECT 1 FROM emails WHERE key = ?", (key,)).fetchone() is not None


def add_email(conn, raw, days=None):
    """Store a raw email. False if it's already here, or outside days=(first, last)."""
    mail = parser.read_email(raw, TZ)
    if days and not days[0] <= mail["received"].date().isoformat() <= days[1]:
        return False
    return conn.execute(
        "INSERT OR IGNORE INTO emails (key, sender, subject, received, text) VALUES (?, ?, ?, ?, ?)",
        (mail["key"], mail["sender"], mail["subject"], mail["received"].isoformat(), mail["text"])).rowcount == 1


def as_mail(row):
    return {**dict(row), "received": datetime.fromisoformat(row["received"])}


def add_transaction(conn, found, email_id=None, category=None):
    home = found["currency"] == parser.HOME
    return conn.execute(
        "INSERT INTO transactions (email_id, type, cents, currency, sgd, merchant, refkind, ref, account, at, ai_category_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (email_id, found["type"], found["cents"], found["currency"], found["cents"] if home else found.get("sgd"), found["merchant"],
         found.get("refkind", ""), found.get("ref", ""), found.get("account", ""), found["at"].isoformat(timespec="minutes"), category)).lastrowid


def finish(conn, row, found, how, category=None):
    """Record what an email turned out to be."""
    if found["type"] != "ignore":
        add_transaction(conn, found, row["id"], category)
    conn.execute("UPDATE emails SET status = ?, how = ?, reason = '' WHERE id = ?", ("ignored" if found["type"] == "ignore" else "done", how, row["id"]))


SAME = ("type", "cents", "currency", "sgd", "merchant", "at")


def process(conn, ask_ai=None, status="new"):
    """Read every waiting email: by template if one fits, then by AI, and otherwise leave it for review.

    ask_ai(mail, category names) returns (found, category name), or raises ValueError with a reason.
    A template learned from AI is only trusted once AI has agreed with it on another email.
    """
    for row in conn.execute("SELECT * FROM emails WHERE status = ? ORDER BY received, id", (status,)).fetchall():
        mail = as_mail(row)
        fits = [(t, found) for t in conn.execute("SELECT * FROM templates WHERE sender = ? ORDER BY active DESC, type = 'ignore', id", (mail["sender"],))
                if (found := parser.apply(t, mail))]
        if fits and fits[0][0]["active"]:
            with write(conn):
                finish(conn, row, fits[0][1], "template")
                conn.execute("UPDATE templates SET seen = seen + 1 WHERE id = ?", (fits[0][0]["id"],))
            continue
        if not ask_ai:
            conn.execute("UPDATE emails SET status = 'review', reason = CASE reason WHEN '' THEN 'New layout' ELSE reason END WHERE id = ?", (row["id"],))
            continue
        names = {r["name"].lower(): r["id"] for r in conn.execute("SELECT * FROM categories")}
        try:
            found, category = ask_ai(mail, list(names))
        except ValueError as problem:
            conn.execute("UPDATE emails SET status = 'review', reason = ? WHERE id = ?", (str(problem), row["id"]))
            continue
        with write(conn):
            finish(conn, row, found, "ai", names.get((category or "").lower()))
            agreed = False
            for template, guess in fits:
                if all(guess.get(k) == found.get(k) for k in SAME):
                    agreed = True
                    needed = 3 if found["type"] == "ignore" else 2
                    conn.execute("UPDATE templates SET seen = seen + 1, active = seen + 1 >= ? WHERE id = ?", (needed, template["id"]))
                else:
                    conn.execute("DELETE FROM templates WHERE id = ?", (template["id"],))
            if not agreed:
                remember(conn, mail, found, active=0)


def remember(conn, mail, found, active):
    """Learn a template from a solved email, if its layout allows."""
    if found["type"] == "ignore":
        shape = parser.subject_shape(mail["subject"])
        if conn.execute("SELECT 1 FROM templates WHERE sender = ? AND subject = ? AND type != 'ignore'", (mail["sender"], shape)).fetchone():
            return False  # real payments arrive under this subject too, so the subject alone can't decide
        template = {"sender": mail["sender"], "subject": shape, "meaning": parser.meaning(mail), "type": "ignore",
                    "pattern": "money" if parser.MONEY.search(mail["text"]) else ""}
    else:
        template = parser.learn(mail, found)
    if not template:
        return False
    save_template(conn, template, active)
    conn.execute("UPDATE templates SET seen = seen + 1 WHERE sender = :sender AND subject = :subject AND meaning = :meaning AND pattern = :pattern", template)
    return True
