"""Fetches bank emails from Gmail over IMAP. It opens the mailbox read-only, so nothing there is changed or marked as read."""
import email
import email.policy
import imaplib
import re
import time
from datetime import date, datetime, timedelta

import db

BATCH = 50  # emails per request, so a year of alerts takes a few dozen requests instead of thousands
REST = 1  # seconds between requests
LIMIT = re.compile(r"throttl|overquota|too many|bandwidth|limit|exceed", re.I)


def paused(conn):
    """When Gmail may be asked again, or None if it isn't limiting us."""
    until = db.get(conn, "gmail_pause")
    return datetime.fromisoformat(until) if until > db.now().isoformat() else None


def slow_down(conn):
    """Stop asking for an hour, and twice as long each time it happens again, up to a day."""
    hours = min(24, int(db.get(conn, "gmail_pause_hours", "0")) * 2 or 1)
    until = db.now() + timedelta(hours=hours)
    db.put(conn, "gmail_pause", until.isoformat())
    db.put(conn, "gmail_pause_hours", hours)
    return ValueError(f"Gmail asked for a break. Syncing can start again at {until:%H:%M on %d %b}, and carries on from there.")


def fetch(conn, days=None, report=lambda done, total: None):
    """Store new emails from the chosen senders, or with days=(first, last) any missing ones from those dates.
    Returns how many. Raises ValueError with a reason a person can read."""
    user, password = db.get(conn, "gmail_user"), db.get(conn, "gmail_password")
    senders = [s.strip() for s in db.get(conn, "senders").split(",") if s.strip()]
    if not senders:  # without one, Gmail would search the whole mailbox
        raise ValueError("Enter at least one sender in Settings.")
    query = f"from:({' OR '.join(senders)})"
    if days:  # Gmail may count days in another time zone, so ask for one more on each side; add_email drops the extras
        first, last = (date.fromisoformat(d) for d in days)
        query += f" after:{first - timedelta(days=1):%Y/%m/%d} before:{last + timedelta(days=2):%Y/%m/%d}"
    else:
        query += f" after:{db.get(conn, 'since').replace('-', '/')}"
    box = None
    try:
        box = imaplib.IMAP4_SSL("imap.gmail.com", timeout=60)

        def ask(*command):
            status, reply = box.uid(*command)
            if status != "OK":
                raise imaplib.IMAP4.error(str(reply))
            return reply

        try:
            box.login(user, password)
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error as problem:
            if LIMIT.search(str(problem)):
                raise
            raise ValueError("Gmail rejected the sign-in. Check the address and app password in Settings.")
        folder = "INBOX"
        for line in box.list()[1]:  # "All Mail" has a different name in each language, but always this flag
            if m := re.search(rb'\\All\b[^)]*\) (?:"[^"]*"|NIL) (.+)$', line or b""):
                folder = m[1].decode()
        status, reply = box.select(folder, readonly=True)
        if status != "OK":
            raise imaplib.IMAP4.error(str(reply))
        # Email numbers only ever go up, until Gmail renumbers the mailbox or the search changes.
        place = f"{box.response('UIDVALIDITY')[1][0].decode()} {user} {query}"
        last = int(db.get(conn, "last_uid", "0")) if not days and db.get(conn, "gmail_place") == place else 0
        box.literal = query.encode()
        found = ask("SEARCH", "UID", f"{last + 1}:*", "X-GM-RAW")
        uids = sorted(int(u) for u in (found[0] or b"").split() if int(u) > last)  # "n:*" always includes the newest email
        added = 0
        for start in range(0, len(uids), BATCH):
            report(start, len(uids))
            batch = uids[start:start + BATCH]
            wanted = set(batch)
            for part in ask("FETCH", ",".join(map(str, batch)), "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])"):
                if isinstance(part, tuple) and (uid := re.search(rb"UID (\d+)", part[0])):
                    key = str(email.message_from_bytes(part[1], policy=email.policy.default)["Message-ID"] or "").strip()
                    if db.has_email(conn, key):
                        wanted.discard(int(uid[1]))
            for _ in range(2):  # ask again for any that Gmail left out
                if wanted:
                    for part in ask("FETCH", ",".join(map(str, sorted(wanted))), "(BODY.PEEK[])"):
                        if isinstance(part, tuple):
                            added += db.add_email(conn, part[1], days)
                            if uid := re.search(rb"UID (\d+)", part[0]):
                                wanted.discard(int(uid[1]))
            if wanted:
                print("Gmail didn't send", len(wanted), "emails. They may have been deleted.", flush=True)
            if not days:
                db.put(conn, "last_uid", batch[-1])
                db.put(conn, "gmail_place", place)
            time.sleep(REST)
        report(len(uids), len(uids))
        db.put(conn, "gmail_pause_hours", 0)
        return added
    except (OSError, imaplib.IMAP4.error) as problem:
        if isinstance(problem, imaplib.IMAP4.error) and LIMIT.search(str(problem)):
            raise slow_down(conn)
        raise ValueError("Couldn't reach Gmail, or the connection dropped. The next sync carries on from there.")
    finally:
        if box:
            try:
                box.logout()
            except (OSError, imaplib.IMAP4.error):
                pass
