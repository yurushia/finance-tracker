"""Run with: python -m pytest. Uses made-up payments in the banks' real layouts, and a stand-in for the AI."""
import io
import os
import re
import sys
import tempfile
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ["DB_PATH"] = str(Path(tempfile.mkdtemp()) / "test.db")
os.environ["DEMO"] = "1"  # no Gmail timer

import pytest
from fastapi.testclient import TestClient

import ai
import app
import db
import demo
import gmail
import parser
import rates

TZ = db.TZ


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "PATH", str(tmp_path / "t.db"))
    db.setup()
    conn = db.connect()
    yield conn
    conn.close()


@pytest.fixture
def web(conn):
    with TestClient(app.app, headers={"x-app": "1"}) as client:
        assert client.post("/api/login", json={"password": "long enough"}).status_code == 200
        yield client


def send(conn, *mails, ask=None):
    for mail in mails:
        db.add_email(conn, mail)
    db.process(conn, ask)
    db.refresh(conn)


def rows(conn):
    return [dict(r) for r in conn.execute("SELECT t.*, c.name AS category FROM transactions t LEFT JOIN categories c ON c.id = t.category_id ORDER BY at, t.id")]


# 21 December 2026 is a Monday.
MON = datetime(2026, 12, 21, 11, 45)


def test_built_in_layouts(conn):
    send(conn,
         demo.dbs_nets("ZZ STALL", 640, MON),
         demo.dbs_transfer("PAYNOW", "ZZ PTE. LTD. (UEN ending K12B)", 123456, MON.replace(day=1)),
         demo.mari_paynow("ZZ (ABC) PTE. LTD. (UEN ending ABCD)", 310, MON.replace(day=2)),
         demo.mari_nets("ZZ DRINK", 420, MON.replace(day=3)),
         demo.mari_card("ZZ MALL", 1230, MON.replace(day=4)),
         demo.dbs_own(100000, MON.replace(day=5)))
    got = [(r["type"], r["cents"], r["merchant"], r["ref"], r["account"], r["at"][:10]) for r in rows(conn)]
    assert got == [
        ("transfer_out", 123456, "ZZ PTE. LTD.", "K12B", "1234", "2026-12-01"),
        ("transfer_out", 310, "ZZ (ABC) PTE. LTD.", "ABCD", "5678", "2026-12-02"),
        ("transfer_out", 420, "ZZ DRINK", "", "5678", "2026-12-03"),
        ("card_spend", 1230, "ZZ MALL", "", "3456", "2026-12-04"),
        ("own_transfer", 100000, "Second Account", "9012", "1234", "2026-12-05"),
        ("transfer_out", 640, "ZZ STALL", "", "1234", "2026-12-21")]
    assert {r["how"] for r in conn.execute("SELECT how FROM emails")} == {"template"}


def test_foreign_currency(conn):
    send(conn,
         demo.wise_card("ZZ GAMES", "3,000", "JPY", 2398, MON),
         demo.wise_card("ZZ MARKET", "88.80", "CNY", 1680, MON.replace(day=20)),
         demo.wise_transfer("Zed Person", "2,000,000", "IDR", 14500, MON.replace(day=19)),
         demo.wise_transfer("Yan Person", "300", "MYR", 9500, MON.replace(day=16)).replace(b"13,800.00 MYR", b"3.18 MYR"),
         demo.mari_card("ZZ TOKYO", 150000, MON.replace(day=18)).replace(b"SGD 1500.00", b"JPY 1,500"),
         demo.dbs_transfer("PAYNOW", "WISE ASIA-PACIFIC PTE. LTD. (UEN ending W123)", 20000, MON.replace(day=17)))
    assert [(r["merchant"], r["cents"], r["currency"], r["sgd"], r["kind"], r["at"]) for r in rows(conn) if r["kind"] == "spend"] == [
        ("Yan Person", 30000, "MYR", 9500, "spend", "2026-12-16T11:45"),
        ("ZZ TOKYO", 150000, "JPY", None, "spend", "2026-12-18T11:45"),
        ("Zed Person", 200000000, "IDR", 14500, "spend", "2026-12-19T11:45"),
        ("ZZ MARKET", 8880, "CNY", 1680, "spend", "2026-12-20T11:45"),
        ("ZZ GAMES", 300000, "JPY", 2398, "spend", "2026-12-21T11:45")]
    assert rows(conn)[1]["kind"] == "transfer"  # topping up Wise


def test_estimated_rate(conn, web, monkeypatch):
    asked = []

    def rate(request, timeout):
        asked.append(request.full_url)
        if "TWD" in request.full_url:
            raise urllib.error.HTTPError(request.full_url, 404, "", {}, None)
        return io.BytesIO(b'{"rates": {"SGD": 0.008}}')

    monkeypatch.setattr(rates.urllib.request, "urlopen", rate)
    monkeypatch.setattr(app, "DEMO", False)
    body = {"merchant": "GAME", "cents": 300000, "currency": "JPY", "at": "2026-12-20T10:00", "kind": "spend"}
    id = web.post("/api/transactions", json=body).json()["id"]
    web.post("/api/transactions", json={**body, "currency": "TWD", "at": "2026-12-21T10:00"})
    assert [(r["sgd"], r["estimated"]) for r in rows(conn)] == [(2400, 1), (None, 0)]
    web.put(f"/api/transactions/{id}", json={**body, "cents": 100000, "sgd": 2400})  # a new amount gets a new estimate
    assert (rows(conn)[0]["sgd"], rows(conn)[0]["estimated"]) == (800, 1)
    web.put(f"/api/transactions/{id}", json={**body, "cents": 100000, "sgd": 815})  # yours is final
    assert (rows(conn)[0]["sgd"], rows(conn)[0]["estimated"]) == (815, 0)
    assert all("GAME" not in url for url in asked)


def test_connection_can_change_threads(conn):
    with ThreadPoolExecutor(1) as other:
        assert other.submit(lambda: conn.execute("SELECT 1").fetchone()[0]).result() == 1


def test_same_email_twice(conn):
    mail = demo.dbs_nets("ZZ", 640, MON)
    send(conn, mail)
    send(conn, mail)
    assert len(rows(conn)) == 1


def test_failed_payment_is_not_spending(conn):
    send(conn, demo.dbs_nets("ZZ", 640, MON).replace(b"was successful", b"was unsuccessful"))
    assert not rows(conn) and conn.execute("SELECT status FROM emails").fetchone()[0] == "review"


def test_dates():
    new_year = datetime(2027, 1, 1, 0, 5)
    assert parser.parse_date("31 Dec", new_year).isoformat() == "2026-12-31"
    assert parser.parse_date("01/02/26", new_year).isoformat() == "2026-02-01"
    assert parser.parse_time("5:07 pm").hour == 17


def test_time_and_merchant_rules(conn):
    at = lambda day, h, m: datetime(2026, 12, day, h, m)
    send(conn, *(demo.dbs_nets(name, 500, when) for name, when in [
        ("QQ", at(21, 11, 30)), ("QQ", at(21, 12, 30)), ("QQ", at(21, 12, 31)), ("QQ", at(21, 18, 0)), ("QQ", at(21, 19, 31)),
        ("GOJEK", at(22, 18, 30)),   # a ride at dinner time is still transport
        ("QQ", at(26, 12, 0))]))     # Saturday
    assert [r["category"] for r in rows(conn)] == ["Food", "Food", None, "Food", None, "Transport", None]
    assert not db.has_word("bus", "BUSINESS CENTRE")


def test_transfers_to_myself(conn):
    mine = demo.dbs_transfer("FAST Interbank Funds Transfer transaction", "Someone A/C ending 5678", 50000, MON)
    send(conn, mine)
    assert rows(conn)[0]["kind"] == "spend"  # nothing says 5678 is mine yet
    send(conn, demo.mari_nets("ZZ", 420, MON))  # now MariBank emails me about money leaving 5678
    assert rows(conn)[0]["kind"] == "transfer"


def test_transfer_matched_by_amount_and_time(conn):
    with db.write(conn):
        for type, account, minute in (("transfer_out", "1111", 0), ("transfer_in", "2222", 4), ("transfer_in", "2222", 5)):
            db.add_transaction(conn, {"type": type, "cents": 5000, "currency": "SGD", "merchant": "X", "account": account, "at": MON.replace(minute=minute)})
        db.refresh(conn)
    assert [r["kind"] for r in rows(conn)] == ["transfer", "transfer", "income"]


def test_ai_teaches_a_template(conn):
    calls = []

    def ask(mail, names):
        calls.append(mail)
        name = mail["text"].split(" at ")[1].split(". If")[0]
        cents = parser.parse_cents(mail["text"].split("SGD ")[1].split(" ")[0])
        return {"type": "card_spend", "cents": cents, "currency": "SGD", "merchant": name, "account": "1234", "at": MON}, "games"

    mails = [demo.build("a@uobgroup.com", "UOB alert", f"A transaction of SGD {n}.40 was made with your UOB Card ending 1234 on 21/12/26 at {name}. If unauthorised, call now.", MON)
             for n, name in ((5, "ALPHA"), (1200, "BETA & CO."), (7, "GAMMA"), (8, "DELTA"))]
    send(conn, *mails, ask=ask)
    assert len(calls) == 2  # two that agree, then the template takes over
    assert [(r["merchant"], r["cents"]) for r in rows(conn)] == [("ALPHA", 540), ("BETA & CO.", 120040), ("GAMMA", 740), ("DELTA", 840)]


def test_ai_answers_must_be_in_the_email():
    mail = {"subject": "", "text": "You paid SGD 5.40 to ALPHA (UEN ending X123) on 21 Dec 2026 09:15", "received": MON}
    answer = dict(kind="transfer_out", amount_text="5.40", currency="S$", sgd_text="", merchant_text="ALPHA", date_text="21 Dec 2026", time_text="09:15", account="", category="")
    found = ai.check(ai.Payment(**answer), mail)
    assert (found["cents"], found["ref"], found["at"].hour) == (540, "X123", 9)
    for wrong in ({"amount_text": "9.99"}, {"merchant_text": "EVIL"}):
        with pytest.raises(ValueError):
            ai.check(ai.Payment(**{**answer, **wrong}), mail)


def test_new_layouts_wait_for_you(conn, web, monkeypatch):
    calls = []

    def extract(key, mail, names, record):
        calls.append(mail["subject"])
        record(10, 5)
        return ai.check(ai.Payment(kind="card_spend", amount_text="5.40", currency="SGD", sgd_text="", merchant_text="ALPHA (UEN ending X123)", date_text="21 Dec 2026", time_text="09:15", account="4321", category="Games"), mail), "Games"

    monkeypatch.setattr(ai, "extract", extract)
    db.put(conn, "ai_key", "k")
    text = "Card 4321 paid SGD {} to {} (UEN ending {}) on 21 Dec 2026 09:15. Thank you."
    files = [("files", (f"{n}.eml", demo.build("x@bank.sg", "Paid", text.format(a, n, u), MON))) for n, a, u in (("ALPHA", "5.40", "X123"), ("BETA", "6.10", "K12B"))]
    assert web.post("/api/import", files=files).json()["review"] == 2
    assert calls == [] and rows(conn) == []  # flagged, and nothing sent to AI
    waiting = web.get("/api/emails").json()["review"]
    assert len({e["layout"] for e in waiting}) == 1
    first = next(e for e in waiting if "ALPHA" in e["text"])
    guess = web.post(f"/api/emails/{first['id']}/suggest").json()
    assert guess["merchant"] == "ALPHA (UEN ending X123)" and rows(conn) == []  # only a suggestion so far
    assert web.post(f"/api/emails/{first['id']}/answer", json=guess).json() == {"learned": True, "others": 1}
    assert [(r["merchant"], r["ref"], r["account"], r["category"]) for r in rows(conn)] == [("ALPHA", "X123", "4321", "Games"), ("BETA", "K12B", "4321", None)]
    assert len(calls) == 1
    db.put(conn, "ai_auto", "1")
    web.post("/api/import", files=[("files", ("c.eml", demo.build("y@other.sg", "Hi", text.format("5.40", "ALPHA", "X123") + " Bye.", MON)))])
    assert len(calls) == 2  # unless you chose this in Settings


def test_teaching_by_hand_clears_the_rest(conn, web):
    text = "Hi! {} received your {} dollars, being ${}. Paid 21 Dec 2026 09:15"
    send(conn, *(demo.build("x@bank.sg", "Paid", text.format(n, "Singapore", a), MON) for n, a in (("ALPHA", "5.40"), ("BETA", "6.10"))))
    waiting = web.get("/api/emails").json()["review"]
    assert len(waiting) == 2
    first = next(e for e in waiting if "ALPHA" in e["text"])
    reply = web.post(f"/api/emails/{first['id']}/answer", json={"type": "card_spend", "merchant": "ALPHA", "cents": 540, "at": "2026-12-21T09:15"}).json()
    assert reply == {"learned": True, "others": 1}
    assert [(r["merchant"], r["cents"]) for r in rows(conn)] == [("ALPHA", 540), ("BETA", 610)]


def test_learns_a_stores_usual_category(conn):
    sat = MON.replace(day=19, hour=15)
    visit = lambda name, at: demo.dbs_nets(name, 500, at)
    send(conn, visit("ZED 12", MON), visit("ZED 12", sat))
    category = lambda: {(r["merchant"], r["at"][8:10]): r["category"] for r in rows(conn)}
    assert category()[("ZED 12", "19")] is None  # one lunch isn't a habit
    send(conn, visit("ZED 12", MON.replace(day=18)), visit("ZZ", MON), visit("ZZ", sat), visit("ZZ", sat.replace(day=20)))
    assert category()[("ZED 12", "19")] == "Food"
    assert category()[("ZZ", "19")] is None  # mostly not lunch
    pick = "UPDATE transactions SET my_category = 1, category_id = (SELECT id FROM categories WHERE name = 'Games') WHERE merchant = 'ZED 12' AND at LIKE ?"
    conn.execute(pick, ("2026-12-21%",))
    conn.execute(pick, ("2026-12-19%",))
    db.refresh(conn)
    assert category()[("ZED 12", "18")] == "Games"  # your picks beat the lunch rule
    before = category()
    db.refresh(conn)
    assert category() == before


def test_editing_and_always(conn, web):
    send(conn, demo.dbs_nets("ZED 12", 640, MON.replace(hour=15)), demo.dbs_nets("ZED 12", 600, MON.replace(hour=16)))
    games = conn.execute("SELECT id FROM categories WHERE name = 'Games'").fetchone()[0]
    t = rows(conn)[0]
    body = {"merchant": "ZED 12", "cents": 640, "currency": "SGD", "at": t["at"], "kind": "spend", "category_id": games}
    web.put(f"/api/transactions/{t['id']}", json=body)
    assert [r["category"] for r in rows(conn)] == ["Games", None]
    web.put(f"/api/transactions/{t['id']}", json={**body, "always": True})
    assert [r["category"] for r in rows(conn)] == ["Games", "Games"]
    web.delete(f"/api/transactions/{t['id']}")
    send(conn, demo.dbs_nets("ZED 12", 640, MON.replace(hour=15)))
    assert len(rows(conn)) == 1  # deleted stays deleted


def test_dashboard_adds_up(conn, web):
    add = lambda **k: web.post("/api/transactions", json={"merchant": "X", "currency": "SGD", "kind": "spend", **k}).raise_for_status()
    add(cents=1000, at="2026-11-10T10:00")
    add(cents=300, at="2026-11-12T10:00", kind="refund")
    add(cents=99999, at="2026-11-12T10:00", kind="transfer")
    add(cents=5000, at="2026-11-12T10:00", kind="income")
    add(cents=2000, at="2026-11-13T10:00", currency="USD")  # no SGD amount yet, so left out and flagged
    d = web.get("/api/dashboard?month=2026-11").json()
    assert (d["spent"], d["moved"], d["income"], d["no_rate"], d["per_day"]) == (700, 99999, 5000, 1, 0)
    assert sum(x["cents"] for x in d["days"]) == sum(x["cents"] for x in d["categories"]) == d["months"][-1]["cents"] == 700


def test_median_per_day(conn, web, monkeypatch):
    monkeypatch.setattr(db, "now", lambda: datetime(2026, 12, 4, 12))
    for d, cents in ((1, 1000), (2, 200000), (3, 2000)):  # nothing yet on the 4th, which counts as 0
        web.post("/api/transactions", json={"merchant": "X", "currency": "SGD", "kind": "spend", "cents": cents, "at": f"2026-12-0{d}T10:00"}).raise_for_status()
    assert web.get("/api/dashboard?month=2026-12").json()["per_day"] == 1500  # one big day barely moves it
    assert web.get("/api/dashboard?month=2026-11").json()["per_day"] == 0


def test_split_payments(conn, web, monkeypatch):
    monkeypatch.setattr(db, "now", lambda: MON)  # 21 December 2026
    body = {"merchant": "LAPTOP", "currency": "SGD", "kind": "spend", "cents": 10000, "at": "2026-08-31T10:00", "months": 6}
    id = web.post("/api/transactions", json=body).json()["id"]
    month = lambda m: web.get(f"/api/transactions?month={m}").json()
    months = ["2026-08", "2026-09", "2026-10", "2026-11"]
    got = [month(m)[0] for m in months]
    assert [(r["at"][:10], r["sgd"], r["part"]) for r in got] == [("2026-08-31", 1666, 1), ("2026-09-30", 1667, 2), ("2026-10-31", 1667, 3), ("2026-11-30", 1666, 4)]
    assert {(r["id"], r["whole_at"], r["whole_sgd"], r["cents"]) for r in got} == {(id, "2026-08-31T10:00", 10000, 10000)}
    for m, r in zip(months, got):
        d = web.get(f"/api/dashboard?month={m}").json()
        assert d["spent"] == d["categories"][0]["cents"] == d["merchants"][0]["cents"] == d["recent"][0]["sgd"] == sum(x["cents"] for x in d["days"]) == r["sgd"]
    assert month("2026-12") == []  # not until the 31st
    monkeypatch.setattr(db, "now", lambda: datetime(2027, 6, 1))
    assert sum(r["sgd"] for m in [*months, "2026-12", "2027-01"] for r in month(m)) == 10000  # nothing lost to rounding
    assert month("2027-02") == []
    assert [(r["sgd"], r["months"], r["part"]) for r in web.get("/api/transactions").json()] == [(10000, 6, None)]
    assert web.get("/api/export.csv").text.strip().endswith(",6")
    web.put(f"/api/transactions/{id}", json={**body, "months": 1})
    assert (month("2026-08")[0]["sgd"], month("2026-09")) == (10000, [])
    web.put(f"/api/transactions/{id}", json={**body, "kind": "transfer"})  # only spending is split
    assert rows(conn)[0]["months"] == 1
    assert web.put(f"/api/transactions/{id}", json={**body, "months": 0}).status_code == 422


def test_locked_without_signing_in(web):
    assert web.get("/api/export.csv").status_code == 200
    assert web.post("/api/logout", headers={"x-app": "0"}).status_code == 403
    web.post("/api/logout")
    for path in ("/api/dashboard?month=2026-12", "/api/transactions", "/api/emails", "/api/settings", "/api/export.csv"):
        assert web.get(path).status_code == 401
    assert web.post("/api/login", json={"password": "wrong password"}).status_code == 403


def test_settings_never_return_secrets(web):
    body = {"gmail_user": "a@gmail.com", "gmail_password": "abcd efgh", "senders": "dbs.com", "since": "2026-01-01", "ai_key": "sk-secret", "own": ""}
    assert web.put("/api/settings", json=body).status_code == 200
    text = web.get("/api/settings").text
    assert "abcd" not in text and "sk-secret" not in text


def fake_gmail(conn, monkeypatch, mails):
    """A stand-in mailbox. Set box.fail to an error to raise it at the next full download."""
    class Box:
        fail, bodies, searches = None, [], []

        def __init__(self, *_, **__): pass
        def login(self, user, password): assert password == "secret"
        def list(self): return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All \\HasNoChildren) "/" "[Gmail]/All Mail"']
        def select(self, folder, readonly): return ("OK" if folder == '"[Gmail]/All Mail"' and readonly else "NO"), []
        def response(self, _): return "UIDVALIDITY", [b"1"]
        def logout(self): pass

        def uid(self, command, *args):
            if command == "SEARCH":
                Box.searches.append(self.literal.decode())
                first = int(args[1].split(":")[0])
                return "OK", [" ".join(str(n) for n in mails if n >= first or n == max(mails)).encode()]
            uids = [int(u) for u in args[0].split(",")]
            if "MESSAGE-ID" in args[1]:
                return "OK", [x for n in uids for x in ((b"1 (UID %d BODY[]" % n, b"Message-ID: " + re.search(rb"(?im)^message-id: *(.*)$", mails[n])[1] + b"\r\n\r\n"), b")")]
            if Box.fail and Box.bodies:
                raise Box.fail
            Box.bodies.append(uids)
            return "OK", [x for n in uids for x in ((b"1 (UID %d BODY[]" % n, mails[n]), b")")]

    monkeypatch.setattr(gmail.imaplib, "IMAP4_SSL", Box)
    monkeypatch.setattr(gmail, "BATCH", 2)
    monkeypatch.setattr(gmail, "REST", 0)
    for key, value in {"gmail_user": "a@gmail.com", "gmail_password": "secret", "senders": "dbs.com, wise.com", "since": "2026-01-01"}.items():
        db.put(conn, key, value)
    return Box


def test_gmail_resumes_where_it_stopped(conn, monkeypatch):
    box = fake_gmail(conn, monkeypatch, {n: demo.dbs_nets("ZZ", n * 100, MON.replace(minute=n)) for n in (3, 7, 9)})
    box.fail = OSError("dropped")
    with pytest.raises(ValueError):
        gmail.fetch(conn)
    box.fail = None
    assert gmail.paused(conn) is None  # a dropped connection isn't a limit
    assert gmail.fetch(conn) == 1 and gmail.fetch(conn) == 0
    assert box.bodies == [[3, 7], [9]]
    assert box.searches[0] == "from:(dbs.com OR wise.com) after:2026/01/01"


def test_scan_past_dates(conn, monkeypatch):
    box = fake_gmail(conn, monkeypatch, {n: demo.dbs_nets("ZZ", n * 100, MON.replace(day=n)) for n in (3, 7, 9, 12)})
    db.add_email(conn, demo.dbs_nets("ZZ", 700, MON.replace(day=7)))
    db.put(conn, "last_uid", 99)
    assert gmail.fetch(conn, ("2026-12-07", "2026-12-09")) == 1  # the 7th is already here, the others are outside
    assert box.searches == ["from:(dbs.com OR wise.com) after:2026/12/06 before:2026/12/11"]
    assert 7 not in sum(box.bodies, []) and db.get(conn, "last_uid") == "99"


def test_gmail_limit_pauses_then_the_scan_carries_on(conn, web, monkeypatch):
    monkeypatch.setattr(app, "DEMO", False)
    box = fake_gmail(conn, monkeypatch, {n: demo.dbs_nets("ZZ", n * 100, MON.replace(day=n)) for n in (3, 7, 9, 12)})

    def sync(**body):
        reply = web.post("/api/sync", **body)
        with app.syncing:  # wait for it to finish
            return reply.status_code

    box.fail = gmail.imaplib.IMAP4.error("[OVERQUOTA] Account exceeded command or bandwidth limits.")
    assert sync(json={"first": "2026-12-01", "last": "2026-12-20"}) == 200
    assert "break" in web.get("/api/sync").json()["error"] and len(rows(conn)) == 2  # what did arrive is kept
    assert sync() == 429 and len(box.searches) == 1  # Gmail is left alone
    db.put(conn, "gmail_pause", "2026-01-01T00:00:00")
    with pytest.raises(ValueError):
        gmail.fetch(conn)
    assert db.get(conn, "gmail_pause_hours") == "2"
    db.put(conn, "gmail_pause", "")
    box.fail = None
    assert sync() == 200
    assert len(rows(conn)) == 4 and db.get(conn, "scan") == "" and "before:" in box.searches[-1]
    assert sync(json={"first": "2026-12-20", "last": "2026-12-01"}) == 400


@pytest.mark.parametrize("now, every, start, stop, latest, following", [
    ("21T10:00", 60, "10:00", "23:00", "21T10:00", "21T11:00"),
    ("21T15:59", 60, "10:00", "23:00", "21T15:00", "21T16:00"),
    ("21T23:30", 60, "10:00", "23:00", "21T23:00", "22T10:00"),
    ("21T09:59", 60, "10:00", "23:00", "20T23:00", "21T10:00"),
    ("21T01:10", 30, "22:00", "02:00", "21T01:00", "21T01:30"),
    ("21T12:00", 1440, "20:00", "23:00", "20T20:00", "21T20:00"),
])
def test_schedule(now, every, start, stop, latest, following):
    assert app.slots(datetime.fromisoformat("2026-12-" + now), every, start, stop) == tuple(datetime.fromisoformat("2026-12-" + d) for d in (latest, following))


def test_stays_signed_in(conn, web):
    assert web.get("/api/settings").status_code == 200  # the session is in the database, so a restart keeps it
    assert web.cookies["session"] not in str([tuple(r) for r in conn.execute("SELECT * FROM settings")])
    conn.execute("UPDATE settings SET value = 1 WHERE key LIKE 'session:%'")
    assert web.get("/api/settings").status_code == 401


# --- Found by the audits ---

def by_hand(conn, *rows):
    conn.executemany("INSERT INTO transactions (type, cents, currency, sgd, merchant, account, at) VALUES (?, ?, 'SGD', ?, ?, ?, ?)", [(t, c, c, m, a, at) for t, c, m, a, at in rows])
    db.refresh(conn)


def teach(conn, web, **answer):
    waiting = web.get("/api/emails").json()["review"]
    return web.post(f"/api/emails/{waiting[0]['id']}/answer", json=answer).json()


def test_skipping_never_hides_a_payment(conn, web):
    alert = lambda text: demo.build("a@bank.sg", "Card alert", text, MON)
    send(conn, alert("Your card is now active."))
    assert teach(conn, web, type="ignore", every=True)["learned"]
    send(conn, alert("Your new card is on its way."), alert("You paid SGD 900.00 at BIG SHOP."), alert("You paid 900 at BIG SHOP, or $900."))
    assert [r[0] for r in conn.execute("SELECT status FROM emails ORDER BY id")] == ["ignored", "ignored", "review", "review"]
    send(conn, demo.build("a@bank.sg", "Your bill", "S$50.00 is due.", MON))
    waiting = next(e for e in web.get("/api/emails").json()["review"] if e["subject"] == "Your bill")
    web.post(f"/api/emails/{waiting['id']}/answer", json={"type": "ignore", "every": True})
    send(conn, demo.build("a@bank.sg", "Your bill", "S$61.00 is due.", MON))  # you skipped one with an amount, so these stay skipped
    assert conn.execute("SELECT status FROM emails ORDER BY id DESC").fetchone()[0] == "ignored"


@pytest.mark.parametrize("payee", ["JOHN TAN", "JOHN TAN A/C ending 5555"])
def test_a_payees_account_is_not_mine(conn, web, payee):
    send(conn, demo.build("a@bank.sg", "Transfer", "You sent SGD 50.00 to JOHN TAN A/C ending 5555 from your account ending 8888 on 21 Dec 2026 11:45.", MON))
    teach(conn, web, type="transfer_out", merchant=payee, cents=5000, at="2026-12-21T11:45")
    send(conn, demo.dbs_transfer("PAYNOW", "JOHN TAN A/C ending 5555", 7000, MON.replace(hour=12)))
    assert [(r["account"], r["kind"]) for r in rows(conn)] == [("8888", "spend"), ("1234", "spend")]


def test_gmail_always_needs_a_sender(conn, web):
    body = {"gmail_user": "a@gmail.com", "gmail_password": "x", "senders": "dbs.com", "since": "2026-01-01", "own": ""}
    assert web.put("/api/settings", json=body).status_code == 200
    assert web.put("/api/settings", json={**body, "gmail_password": "", "senders": " , "}).status_code == 400
    db.put(conn, "senders", "")
    with pytest.raises(ValueError, match="sender"):
        gmail.fetch(conn)


def test_months_are_compared_and_averaged_whole(conn, web, monkeypatch):
    monkeypatch.setattr(db, "now", lambda: MON)
    by_hand(conn, *(("card_spend", 10000, "X", "1", at) for at in ("2026-07-05T10:00", "2026-08-05T10:00", "2026-10-31T10:00", "2026-11-22T10:00")))
    past, now = web.get("/api/dashboard?month=2026-11").json(), web.get("/api/dashboard?month=2026-12").json()
    assert past["before"] == 10000  # 31 October counts, though November has 30 days
    assert now["before"] == 0  # 21 days in, so 22 November doesn't count yet
    assert (now["per_month"], now["full_months"]) == (7500, 4)  # August to November, with nothing in September


def test_always_works_with_a_comma(conn, web):
    send(conn, demo.dbs_nets("KEN & CO., LTD", 500, MON), demo.dbs_nets("KEN & CO., LTD", 600, MON.replace(day=19)))
    games = conn.execute("SELECT id FROM categories WHERE name = 'Games'").fetchone()[0]
    t = rows(conn)[0]
    web.put(f"/api/transactions/{t['id']}", json={"merchant": t["merchant"], "cents": 600, "currency": "SGD", "at": t["at"], "kind": "spend", "category_id": games, "always": True})
    assert [r["category"] for r in rows(conn)] == ["Games", "Games"]


def test_what_counts_as_moving_my_own_money(conn, web, monkeypatch):
    monkeypatch.setattr(db, "now", lambda: MON)
    by_hand(conn,
            ("transfer_out", 4200, "PENNY WISE MART", "1234", "2026-12-01T10:00"),
            ("transfer_out", 2000, "HAWKER", "1234", "2026-12-02T10:00"), ("transfer_in", 2000, "FRIEND", "1234", "2026-12-02T10:05"),  # same account: two people
            ("transfer_out", 10000, "ME", "1234", "2026-12-03T10:00"), ("transfer_in", 10000, "ME", "5678", "2026-12-03T10:10"),
            ("transfer_in", 5000, "WISE ASIA-PACIFIC", "1234", "2026-12-04T10:00"))
    assert [r["kind"] for r in rows(conn)] == ["spend", "spend", "income", "transfer", "transfer", "transfer"]
    assert web.get("/api/dashboard?month=2026-12").json()["moved"] == 15000  # the pair once, plus the one from Wise


def test_reads_html_emails(conn):
    msg = demo.EmailMessage()
    msg["From"], msg["Subject"], msg["Date"], msg["Message-ID"] = "notifications@maribank.sg", "Awesome! Your payment is successful", "Fri, 04 Dec 2026 11:46:00 +0800", "<html@demo>"
    msg.set_content("""<html><head><title>MariBank</title><style>p { color: red }</style></head><body><p>You have made a payment to
        TOM &amp; CO on your credit card ending 3456.</p><table><tr><td>Transaction&nbsp;Time:</td></tr><tr><td>04 Dec 2026 11:45 SGT</td></tr>
        <tr><td>Amount:</td></tr><tr><td><b>SGD</b> 12.30</td></tr></table><p>If this was an unauthorised request, lock your card.</p></body></html>""", subtype="html")
    send(conn, bytes(msg))
    assert [(r["merchant"], r["cents"], r["account"], r["at"]) for r in rows(conn)] == [("TOM & CO", 1230, "3456", "2026-12-04T11:45")]


def test_a_bad_file_imports_nothing(conn, web):
    good, bad = ("files", ("a.eml", demo.dbs_nets("ZZ", 500, MON))), ("files", ("b.txt", b"not an email"))
    assert web.post("/api/import", files=[good, bad]).status_code == 400
    assert conn.execute("SELECT count(*) FROM emails").fetchone()[0] == 0
    assert web.post("/api/import", files=[good]).json()["added"] == 1


def test_a_wrong_date_does_not_stop_a_currency(conn, monkeypatch):
    def rate(request, timeout):
        if "2030" in request.full_url:
            raise urllib.error.HTTPError(request.full_url, 404, "", {}, None)
        return io.BytesIO(b'{"rates": {"SGD": 0.008}}')

    monkeypatch.setattr(rates.urllib.request, "urlopen", rate)
    conn.executemany("INSERT INTO transactions (type, cents, currency, merchant, at) VALUES ('card_spend', 100000, 'JPY', 'ZZ', ?)", [("2030-01-01T10:00",), ("2026-12-20T10:00",)])
    rates.fill(conn)
    assert [r["sgd"] for r in rows(conn)] == [800, None]


def test_gmail_is_asked_again_for_missing_emails(conn, monkeypatch):
    mails = {n: demo.dbs_nets("ZZ", n * 100, MON.replace(minute=n)) for n in (3, 7)}
    box = fake_gmail(conn, monkeypatch, mails)
    whole, short = box.uid, []

    def uid(self, command, *args):
        status, parts = whole(self, command, *args)
        if command == "FETCH" and "MESSAGE-ID" not in args[1] and not short:
            short.append(parts)
            parts = parts[:2]  # leaves out the second email
        return status, parts

    monkeypatch.setattr(box, "uid", uid)
    assert gmail.fetch(conn) == 2
    assert box.bodies == [[3, 7], [7]]


def test_own_accounts_update_past_payments(conn, web):
    send(conn, demo.dbs_transfer("PAYNOW", "ZED A/C ending 9876", 7000, MON))
    save = lambda own: web.put("/api/settings/own", json={"own": own}).status_code
    kinds = []
    for own in (["Wise", "9876"], ["Wise"], ["zed"], []):
        assert save(own) == 200
        kinds.append(rows(conn)[0]["kind"])
    assert kinds == ["transfer", "spend", "transfer", "spend"]
    assert web.get("/api/settings").json()["own"] == ""
    assert save(["a,b"]) == 422
    save(["9876"])
    web.put("/api/settings", json={"gmail_user": "", "senders": "dbs.com", "since": "2026-01-01"})
    assert web.get("/api/settings").json()["own"] == "9876"  # the other settings leave it alone


def test_dismiss(conn, web):
    news = lambda n: demo.build("n@bank.sg", "Reward has arrived", f"Hello {n}, a reward is waiting.", MON)
    deposit = lambda n: demo.build("n@bank.sg", "Deposit placed", f"Hello, S${n}.00 is in your fixed deposit.", MON)
    send(conn, news("A"), news("B"), deposit(500), deposit(700), demo.dbs_nets("ZZ", 640, MON))
    waiting = [e["id"] for e in web.get("/api/emails").json()["review"]]
    assert len(waiting) == 4
    assert web.post("/api/emails/dismiss", json={"ids": [*waiting, 5]}).status_code == 200
    assert web.post("/api/emails/dismiss", json={"ids": waiting}).status_code == 404
    assert web.get("/api/emails").json()["review"] == [] and len(rows(conn)) == 1  # the payment isn't touched
    send(conn, news("C"), deposit(900))  # news is skipped from now on, but an amount is always shown to you
    assert [e["subject"] for e in web.get("/api/emails").json()["review"]] == ["Deposit placed"]


@pytest.mark.parametrize("kind, payee, result", [("own_transfer", "", "ignore"), ("own_transfer", "Invented", "ignore"), ("transfer_out", "", None), ("card_spend", "Invented", None)])
def test_ai_answer_without_a_payee(kind, payee, result):
    mail = {"subject": "", "text": "S$500.00 is in your fixed deposit.", "received": MON}
    said = ai.Payment(kind=kind, amount_text="500.00", currency="SGD", sgd_text="", merchant_text=payee, date_text="", time_text="", account="", category="")
    if result:
        assert ai.check(said, mail) == {"type": result}
    else:  # money may have left, so you decide
        with pytest.raises(ValueError):
            ai.check(said, mail)


def test_masked_names_find_the_full_one():
    names = ["TAN XIAO MEI", "TAX XIXX MEX", "LIM AH KOW", "LIN AH KEE", "LIX AX KXX", "FOX"]
    found = db.stores(names)
    assert {found[n] for n in names[:2]} == {"tan xiao mei"}
    assert found["LIX AX KXX"] == "lix ax kxx"  # two people fit, so neither is chosen
    assert found["FOX"] == "fox"


def test_meal_times_need_a_meal_price(conn, web):
    lunch = lambda name, cents: demo.dbs_nets(name, cents, MON)
    send(conn, lunch("ZZ A", 499), lunch("ZZ B", 500), lunch("ZZ C", 2000), lunch("ZZ D", 2001))
    assert [r["category"] for r in rows(conn)] == [None, "Food", "Food", None]
    rule = next(r for r in web.get("/api/categories").json()["rules"] if r["start"] == "11:30")
    assert (rule["low"], rule["high"]) == (500, 2000)
    assert web.put(f"/api/rules/{rule['id']}", json={**rule, "low": 0, "high": 0}).status_code == 200
    assert [r["category"] for r in rows(conn)] == ["Food"] * 4
    assert web.put(f"/api/rules/{rule['id']}", json={**rule, "low": 900, "high": 100}).status_code == 400


def test_upgrading_an_older_database(conn):
    send(conn, demo.dbs_nets("ZZ", 200000, MON))
    conn.executescript("ALTER TABLE rules DROP COLUMN low; ALTER TABLE rules DROP COLUMN high; DROP TABLE payees; ALTER TABLE transactions DROP COLUMN months;"
                       "UPDATE transactions SET category_id = (SELECT id FROM categories WHERE name = 'Food')")
    db.setup()
    db.setup()  # a second start changes nothing
    assert rows(conn)[0]["category"] is None
    assert conn.execute("SELECT count(*) FROM rules WHERE low = 500 AND high = 2000 AND words = ''").fetchone()[0] == 2


def ai_sort(web):
    assert web.post("/api/payees/sort").status_code == 200
    for _ in range(500):
        if not (state := web.get("/api/payees/sort").json())["running"]:
            return state
        time.sleep(0.01)
    raise AssertionError("still sorting")


def test_ai_sorts_payees(conn, web, monkeypatch):
    said, calls = {"ZZ BARBER": ("Health", True, []), "ZZ STALL": ("Food", False, []), "ZZ LUNCH": ("Games", False, []), "ZZ PERSON": ("", False, [])}, []

    def sort(key, payees, categories, record):
        calls.append(payees)
        return [said[p["payee"]] for p in payees]

    monkeypatch.setattr(ai, "sort", sort)
    night = MON.replace(hour=22)
    send(conn, demo.dbs_nets("ZZ BARBER", 1500, MON), demo.dbs_nets("ZZ STALL", 300, night), demo.dbs_nets("ZZ LUNCH", 700, MON),
         demo.dbs_nets("ZZ KOPITIAM", 700, night), demo.dbs_transfer("PAYNOW", "ZZ PERSON (MOBILE ending 9876)", 3500, night))
    assert web.post("/api/payees/sort").status_code == 400  # no key
    db.put(conn, "ai_key", "k")
    conn.execute("UPDATE transactions SET note = 'private'")
    ai_sort(web)
    category = lambda: {r["merchant"]: r["category"] for r in rows(conn)}
    # Sure beats the lunch rule, a guess only fills a gap, and a payee rule is never sent to AI at all.
    assert category() == {"ZZ BARBER": "Health", "ZZ STALL": "Food", "ZZ LUNCH": "Food", "ZZ KOPITIAM": "Food", "ZZ PERSON": None}
    assert len(calls[0]) == 4 and not any(x in str(calls) for x in ("9876", "1234", "private"))
    waiting = web.get("/api/payees").json()["payees"]
    assert len(waiting) == 3 and "zz barber" not in {p["store"] for p in waiting}

    other = next(c["id"] for c in web.get("/api/categories").json()["categories"] if c["name"] == "Other")
    assert web.put("/api/payees", json={"store": "zz person", "category_id": other}).status_code == 200
    assert web.put("/api/payees", json={"store": "zz person", "category_id": 999}).status_code == 400
    ai_sort(web)
    assert category()["ZZ PERSON"] == "Other" and len(calls[1]) == 3  # your answer is kept, and not asked about again

    said["ZZ NEW"] = ("Games", True, [])
    send(conn, demo.dbs_nets("ZZ NEW", 300, night))
    monkeypatch.setattr(gmail, "fetch", lambda *a, **k: 0)

    def sync():
        app.syncing.acquire()
        app.check_gmail()

    sync()
    assert len(calls) == 2  # not without asking
    db.put(conn, "ai_sort", 1)
    sync()
    sync()
    assert [p["payee"] for p in calls[2]] == ["ZZ NEW"] and len(calls) == 3 and category()["ZZ NEW"] == "Games"


def test_ai_sort_answers_are_checked(monkeypatch):
    reply = ai.SortedList(payees=[{"id": 1, "category": "food", "sure": True, "guesses": ["FOOD", "Made up"]}, {"id": 0, "category": "Made up", "sure": True, "guesses": []}, {"id": 9, "category": "Food", "sure": True, "guesses": []}])
    monkeypatch.setattr(ai, "call", lambda *a, **k: reply)
    assert [(name, guesses) for name, _, guesses in ai.sort("k", [{}, {}, {}], ["Food"], None)] == [("", []), ("Food", ["Food"]), ("", [])]


def payee(web, conn, store, name):
    id = conn.execute("SELECT id FROM categories WHERE name = ?", (name,)).fetchone()[0]
    return web.put("/api/payees", json={"store": store, "category_id": id}).status_code


def by_payee(conn):
    return {r["merchant"]: r["category"] for r in rows(conn)}


NIGHT = MON.replace(hour=22)


def test_a_rule_reaches_the_masked_name(conn, web):
    send(conn, demo.dbs_nets("TAN XIAO MEI", 3500, NIGHT), demo.dbs_nets("TAX XIXX MEX", 3600, NIGHT))
    t, food = rows(conn)[0], conn.execute("SELECT id FROM categories WHERE name = 'Food'").fetchone()[0]
    web.put(f"/api/transactions/{t['id']}", json={"merchant": "TAN XIAO MEI", "cents": 3500, "currency": "SGD", "at": t["at"], "kind": "spend", "category_id": food, "always": True})
    assert by_payee(conn) == {"TAN XIAO MEI": "Food", "TAX XIXX MEX": "Food"}


def test_a_pick_follows_a_masked_name_to_the_full_one(conn, web):
    send(conn, demo.dbs_nets("LIX AX KXX", 3500, NIGHT))
    assert payee(web, conn, "lix ax kxx", "Health") == 200
    send(conn, demo.dbs_nets("LIM AH KOW", 900, NIGHT))
    assert by_payee(conn) == {"LIX AX KXX": "Health", "LIM AH KOW": "Health"}
    assert web.get("/api/payees").json()["payees"] == []
    payee(web, conn, "lim ah kow", "Games")  # a newer pick on the full name wins
    assert set(by_payee(conn).values()) == {"Games"}


def test_ai_never_replaces_your_pick(conn, web, monkeypatch):
    send(conn, demo.dbs_nets("ZZ", 3500, NIGHT))
    db.put(conn, "ai_key", "k")
    asked = []

    def sort(key, payees, categories, record):
        asked.append(len(payees))
        if len(asked) == 1:
            assert payee(web, conn, "zz", "Health") == 200  # while AI is still working
        return [("Food", True, [])] * len(payees)

    monkeypatch.setattr(ai, "sort", sort)
    app.sorting.acquire()
    app.sort_payees(db.connect(), again=True)
    assert by_payee(conn) == {"ZZ": "Health"}
    web.delete(f"/api/categories/{conn.execute('SELECT category_id FROM payees').fetchone()[0]}")
    ai_sort(web)  # that pick is gone, so AI may answer again
    assert asked == [1, 1] and by_payee(conn) == {"ZZ": "Food"}


def test_price_range_waits_for_the_sgd_amount(conn, web, monkeypatch):
    monkeypatch.setattr(app, "DEMO", False)
    monkeypatch.setattr(app.rates, "fill", lambda c: c.execute("UPDATE transactions SET sgd = 1300, estimated = 1 WHERE sgd IS NULL AND currency = 'USD'"))
    conn.execute("UPDATE rules SET low = 0 WHERE words = ''")  # only a highest amount
    for name, currency in (("LUNCH", "USD"), ("TV", "TWD")):
        web.post("/api/transactions", json={"merchant": name, "cents": 1000, "currency": currency, "at": MON.isoformat(), "kind": "spend"})
    assert by_payee(conn) == {"LUNCH": "Food", "TV": None}


def test_mobile_number_beside_a_payee(conn, web):
    send(conn, demo.dbs_transfer("PAYNOW", "ZED (Mobile No. ending 8890)", 5000, NIGHT))
    assert [(r["merchant"], r["ref"], r["kind"]) for r in rows(conn)] == [("ZED", "8890", "spend")]
    web.put("/api/settings/own", json={"own": ["8890"]})
    assert rows(conn)[0]["kind"] == "transfer"
    # A database from before this was understood
    conn.executescript("ALTER TABLE rules DROP COLUMN low; ALTER TABLE rules DROP COLUMN high; UPDATE transactions SET merchant = 'ZED (Mobile No. ending 8890)', ref = '', kind = 'spend';"
                       "UPDATE settings SET value = '' WHERE key = 'own'; INSERT INTO rules (category_id, words) VALUES (1, 'other, ZED (Mobile No. ending 8890)')")
    db.setup()
    assert [(r["merchant"], r["ref"], r["category"]) for r in rows(conn)] == [("ZED", "8890", "Food")]


def test_a_failed_sort_is_shown_and_holds_up_nothing(conn, web, monkeypatch):
    def sort(*a):
        assert app.working.acquire(blocking=False)  # teaching and importing can go on
        app.working.release()
        raise ValueError("The AI key was rejected.")

    monkeypatch.setattr(ai, "sort", sort)
    monkeypatch.setattr(gmail, "fetch", lambda *a, **k: 0)
    db.put(conn, "ai_key", "k")
    db.put(conn, "ai_sort", 1)
    send(conn, demo.dbs_nets("ZZ", 3500, NIGHT))
    app.syncing.acquire()
    app.check_gmail()
    assert web.get("/api/payees").json()["error"] == "The AI key was rejected."
    assert db.get(conn, "sync_error") == ""  # the sync itself worked
    monkeypatch.setattr(ai, "sort", lambda key, payees, *a: [("", False, [])] * len(payees))
    ai_sort(web)
    assert web.get("/api/payees").json()["error"] == ""


def test_one_bad_batch_does_not_end_the_sort(conn, web, monkeypatch):
    names = [f"QQ{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(70)]
    send(conn, *(demo.dbs_nets(n, 3500, NIGHT) for n in names))
    db.put(conn, "ai_key", "k")
    bad, calls = {2}, []

    def sort(key, payees, categories, record):
        calls.append([p["payee"] for p in payees])
        assert web.post("/api/payees/sort").status_code == 409  # a second press doesn't queue another run
        assert web.get("/api/payees/sort").json()["total"] == 70
        if len(calls) in bad:
            raise ValueError("The AI took too long to answer.")
        return [("Games", True, [])] * len(payees)

    monkeypatch.setattr(ai, "sort", sort)
    state = ai_sort(web)
    assert (state["done"], state["error"], len(calls)) == (70, "The AI took too long to answer.", 4)
    skipped, bad = calls[1], set()
    assert {n for n, c in by_payee(conn).items() if not c} == set(skipped)
    calls.clear()
    assert ai_sort(web)["error"] == "" and set(calls[0]) == set(skipped)  # the missed ones go first
    assert set(by_payee(conn).values()) == {"Games"}

    calls.clear()
    monkeypatch.setattr(ai, "sort", lambda *a: calls.append(1) or (_ for _ in ()).throw(ValueError("No credit.")))
    assert ai_sort(web)["error"] == "No credit." and len(calls) == 2  # gives up when nothing works

    monkeypatch.setattr(ai, "sort", lambda *a: 1 / 0)
    assert "log" in ai_sort(web)["error"]  # and an unexpected failure doesn't leave it stuck
    assert not app.sorting.locked()


def test_three_guesses_pick_and_undo(conn, web, monkeypatch):
    id = lambda name: conn.execute("SELECT id FROM categories WHERE name = ?", (name,)).fetchone()[0]
    noon = MON.replace(hour=12, minute=0)
    send(conn, demo.dbs_nets("PAL", 900, noon), demo.dbs_nets("PAL", 800, noon.replace(minute=5)), demo.dbs_nets("PAL", 9000, NIGHT), demo.dbs_nets("PERSON", 7000, NIGHT))
    listed = lambda: {p["name"]: p for p in web.get("/api/payees").json()["payees"]}
    assert list(listed()) == ["PERSON"]  # PAL is mostly lunches, so it's Food already
    assert len(set(listed()["PERSON"]["guesses"])) == 3 and not listed()["PERSON"]["asked"]  # three buttons even without AI

    said = {"PAL": ("Friends & family", False, ["Friends & family", "Transfer", "Food"]), "PERSON": ("Transfer", False, ["Transfer", "Friends & family", "Health"])}
    monkeypatch.setattr(ai, "sort", lambda key, payees, *a: [said[p["payee"]] for p in payees])
    db.put(conn, "ai_key", "k")
    ai_sort(web)
    assert listed()["PAL"]["guesses"] == [id("Food"), id("Friends & family"), id("Transfer")]  # most of its payments are at lunch
    assert listed()["PERSON"]["guesses"] == [id("Transfer"), id("Friends & family"), id("Health")]
    assert [p["at"][11:] for p in listed()["PAL"]["payments"]] == ["22:45", "12:05", "12:00"]
    assert list(listed()) == ["PAL", "PERSON"]  # largest total first

    before = by_payee(conn)
    assert before["PERSON"] == "Transfer" and rows(conn)[-1]["kind"] == "spend"  # the category still counts as spending
    payee(web, conn, "person", "Health")
    assert by_payee(conn)["PERSON"] == "Health" and "PERSON" not in listed()
    assert web.put("/api/payees", json={"store": "person", "category_id": id("Transfer"), "undo": True}).status_code == 200
    assert by_payee(conn) == before and listed()["PERSON"]["guesses"][2] == id("Health")  # AI's guesses are still there
    assert web.put("/api/payees", json={"store": "person"}).status_code == 400

    web.delete(f"/api/categories/{id('Transfer')}")
    assert len(listed()["PERSON"]["guesses"]) == 3  # a deleted category isn't offered
    db.setup()
    assert not conn.execute("SELECT 1 FROM categories WHERE name = 'Transfer'").fetchone()  # and stays deleted


def test_new_categories_reach_an_older_database(conn):
    conn.executescript("ALTER TABLE payees DROP COLUMN guesses; DELETE FROM categories WHERE name IN ('Friends & family', 'Transfer'); INSERT INTO categories (name, icon) VALUES ('Friends & Family', 'heart');"
                       "INSERT INTO payees VALUES ('zz', 1, 2)")
    db.setup()
    assert conn.execute("SELECT count(*) FROM categories WHERE name IN ('friends & family', 'transfer')").fetchone()[0] == 2  # your own one isn't doubled
    assert tuple(conn.execute("SELECT * FROM payees").fetchone()) == ("zz", 1, 2, "")


def test_grab_food_and_rides(conn, web):
    evening, weekend = MON.replace(hour=18, minute=30), datetime(2026, 12, 19, 14, 0)
    for name, at in (("Grab* 6-C8SAMPLE1", evening), ("Grab* 0012345678-C8SAM", weekend), ("Grab* A-9SAMPLE1AV", evening), ("Grab* SAMPLE-G-1", evening), ("Grab* SAMPLE-G-2", weekend), ("GRAB", evening), ("GrabFood", weekend)):
        conn.execute("INSERT INTO transactions (type, cents, currency, sgd, merchant, at) VALUES ('card_spend', 1112, 'SGD', 1112, ?, ?)", (name, at.isoformat(timespec="minutes")))
    db.setup()  # an update sorts older payments again
    assert by_payee(conn) == {"Grab* 6-C8SAMPLE1": "Food", "Grab* 0012345678-C8SAM": "Food", "Grab* A-9SAMPLE1AV": "Transport", "Grab* SAMPLE-G-1": "Food", "Grab* SAMPLE-G-2": "Transport", "GRAB": "Food", "GrabFood": "Food"}
    t = next(r for r in rows(conn) if r["merchant"] == "Grab* 6-C8SAMPLE1")
    other = conn.execute("SELECT id FROM categories WHERE name = 'Other'").fetchone()[0]
    web.put(f"/api/transactions/{t['id']}", json={"merchant": t["merchant"], "cents": 1112, "currency": "SGD", "at": t["at"], "kind": "spend", "category_id": other, "always": True})
    assert by_payee(conn)["Grab* 6-C8SAMPLE1"] == "Other"  # your own rule for the full name still works
