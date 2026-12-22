"""Turns bank emails into fields, and turns a solved email into a template that solves the next one.

A template is a regular expression built from one email whose fields are known. The words around the
fields stay as they are, the fields become groups, and anything else with a digit in it (reference
numbers, times) is allowed to change.
"""
import hashlib
import itertools
import re
from datetime import datetime, time
from email import message_from_bytes, policy
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser

HOME = "SGD"

_MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
DATE = (
    r"(?i:\d{4}-\d{1,2}-\d{1,2}"
    r"|\d{1,2}[/-]\d{1,2}[/-](?:\d{4}|\d{2})"
    rf"|\d{{1,2}}[ -]?{_MONTH}(?:,?[ -]?\d{{4}}|[ -]\d{{2}}(?![\d:.]))?(?![A-Za-z])"
    rf"|{_MONTH} \d{{1,2}},? \d{{4}})"
)
TIME = r"(?:\d{1,2}:\d{2}(?::\d{2})?(?: ?[AaPp][Mm])?|\d{1,2}\.\d{2} ?[AaPp][Mm])"
AMOUNT = r"\d[\d,]*(?:\.\d{1,2})?"
CURRENCY = r"(?:S\$|US\$|\$|¥|€|£|[A-Z]{3})"
FIELDS = {"amount": AMOUNT, "currency": CURRENCY, "date": DATE, "time": TIME, "account": r"[\dXx*-]*\d{3,}", "merchant": r"[^\n]+?", "home": AMOUNT}  # home: what a foreign payment cost in SGD
# "(UEN ending X123)" or "A/C ending 5678" after a name: who it is, not part of the name.
REF = r"\s*\(?(?P<refkind>Mobile No\.|[A-Za-z/]+) ending (?P<ref>\w+)\)?"

# Words that change what an email means. A template only fits emails that have the same ones.
_MEANING = re.compile(r"\b(declin\w*|unsuccessful\w*|fail\w*|reject\w*|revers\w*|refund\w*|receiv\w*|cancel\w*|pending)\b", re.I)

# An amount of money, as opposed to any other number.
MONEY = re.compile(r"(?:[$¥€£]|\bSGD) ?\d|\b[A-Z]{3} ?\d[\d,]*\.\d\d\b|\d\.\d\d ?[A-Z]{3}\b")


class _Text(HTMLParser):
    BREAKS = {"br", "p", "div", "tr", "table", "li", "h1", "h2", "h3", "h4", "ul", "ol", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "title"):
            self.skip += 1
        elif tag in self.BREAKS:
            self.out.append("\n")
        elif tag in ("td", "th"):
            self.out.append(" ")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "title"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BREAKS:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(re.sub(r"\s+", " ", data))  # line breaks in HTML source mean nothing


def tidy(text):
    text = re.sub(r"[\u200b-\u200f\u2060\ufeff\u00ad\u034f]", "", text)
    lines = (re.sub(r"[^\S\n]+", " ", line).strip() for line in text.replace("\r", "").split("\n"))
    return "\n".join(line for line in lines if line)


def read_email(raw, tz):
    """The parts of a raw email this app uses. Times are local, without a zone."""
    msg = message_from_bytes(raw, policy=policy.default)
    plain, html = [], []
    for part in msg.walk():
        if part.get_content_type() in ("text/plain", "text/html") and part.get_content_disposition() != "attachment":
            try:
                body = part.get_content()
            except (LookupError, ValueError):  # unknown or wrong charset
                body = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
            (plain if part.get_content_type() == "text/plain" else html).append(body)
    text = tidy("\n".join(plain))
    if html and not re.search(CURRENCY + " ?" + AMOUNT, text):  # some banks leave the plain part almost empty
        reader = _Text()
        reader.feed("\n".join(html))
        reader.close()
        text = tidy("".join(reader.out))
    try:
        received = parsedate_to_datetime(str(msg["Date"]))
        received = received.astimezone(tz).replace(tzinfo=None) if received.tzinfo else received
    except (TypeError, ValueError):
        received = datetime.now(tz).replace(tzinfo=None)
    return {
        "key": str(msg["Message-ID"] or "").strip() or hashlib.sha256(raw).hexdigest(),
        "sender": parseaddr(str(msg["From"] or ""))[1].lower(),
        "subject": tidy(str(msg["Subject"] or "")).replace("\n", " "),
        "received": received.replace(microsecond=0),
        "text": text,
    }


def parse_date(text, received):
    text = re.sub(r"\bSept\b", "Sep", re.sub(r"[ ,-]+", " ", text.strip()), flags=re.I)
    text = re.sub(r"^(\d{1,2})([A-Za-z])", r"\1 \2", text)
    text = re.sub(r"([A-Za-z])(\d{4})$", r"\1 \2", text)
    for fmt in ("%Y %m %d", "%d/%m/%Y", "%d/%m/%y", "%d %m %Y", "%d %m %y", "%d %b %Y", "%d %B %Y", "%d %b %y", "%d %B %y", "%b %d %Y", "%B %d %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    for year in (received.year, received.year - 1):  # no year given, so take the latest one that isn't in the future
        for fmt in ("%d %b %Y", "%d %B %Y"):
            try:
                found = datetime.strptime(f"{text} {year}", fmt).date()
            except ValueError:
                continue
            if (found - received.date()).days <= 2:
                return found
    return None


def parse_time(text):
    text = text.strip().upper().replace(" ", "").replace(".", ":")
    for fmt in ("%I:%M%p", "%I:%M:%S%p", "%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            pass
    return None


def parse_cents(text):
    whole, _, part = text.replace(",", "").strip().partition(".")
    return int(whole) * 100 + int((part + "00")[:2])


def clean_currency(text):
    text = (text or HOME).upper()
    return {"S$": "SGD", "$": "SGD", "US$": "USD", "¥": "JPY", "€": "EUR", "£": "GBP"}.get(text, text)


def when(day, clock, received):
    """The email's own date and time, filled in from when it arrived."""
    if clock is None:
        clock = received.time() if day in (None, received.date()) else time(0, 0)
    return datetime.combine(day or received.date(), clock).replace(second=0, microsecond=0)


def meaning(mail):
    return " ".join(sorted({w.lower() for w in _MEANING.findall(mail["subject"] + "\n" + mail["text"])}))


def subject_shape(subject, merchant=""):
    """The subject without the parts that change from one payment to the next."""
    if merchant:
        subject = re.sub(re.escape(merchant), "#", subject, flags=re.I)
    return re.sub(r"(?:\b[A-Z]{3} )?\S*\d\S*(?: [A-Z]{3}\b)?", "#", subject).lower().strip()


def _literal(text):
    """Fixed wording as a regular expression, letting spacing, dates and anything with a digit vary."""
    out = []
    for piece in re.findall(rf"{DATE}|{TIME}|\s+|[\w*/-]*\d[\w*/-]*(?:[.,]\d+)*|[^\s\d]+?(?=[\w*/-]*\d)|[^\s\d]+", text):
        if piece.isspace():
            out.append(r"\s+")
        elif re.fullmatch(DATE, piece):
            out.append(DATE)
        elif any(c.isdigit() for c in piece):
            out.append(r"[\w*/:.,-]+")
        else:
            out.append(re.escape(piece))
    return "".join(out)


def split_ref(name):
    """('Alex Tan', 'A/C', '5678') from 'Alex Tan A/C ending 5678'."""
    m = re.fullmatch(rf"(.+?){REF}", name.strip())
    return (m[1], m["refkind"], m["ref"]) if m else (name.strip(), "", "")


def _places(mail, found):
    """Every place each known value could sit in the text, as (start, end)."""
    text, places = mail["text"], {}
    cents = found["cents"]
    places["amount"] = [m.span() for m in re.finditer(rf"(?<![\d.,*]){AMOUNT}(?![\d])", text) if parse_cents(m[0]) == cents]
    places["merchant"] = [m.span() for m in re.finditer(re.escape(found["merchant"]), text, re.I)]
    if found.get("sgd") and found["currency"] != HOME:
        home = rf"(?:{HOME}|S\$) ?({AMOUNT})(?!\d)|(?<![\d.,*])({AMOUNT}) ?{HOME}\b"
        spots = [m.span(m.lastindex) for m in re.finditer(home, text) if parse_cents(m[m.lastindex]) == found["sgd"]]
        if spots:
            places["home"] = spots
    at = found["at"]
    days = [m.span() for m in re.finditer(rf"(?<![\w/-]){DATE}", text, re.I) if parse_date(m[0], mail["received"]) == at.date()]
    clocks = []
    for m in re.finditer(rf"(?<![\d:]){TIME}", text):
        clock = parse_time(m[0])
        if clock and (clock.hour, clock.minute) == (at.hour, at.minute):
            clocks.append(m.span())
    if days:
        places["date"] = days
    if clocks:
        places["time"] = clocks
    if found.get("account"):
        spots = [m.span() for m in re.finditer(rf"(?<!\w){re.escape(found['account'])}(?!\w)", text)]
        if spots and re.fullmatch(FIELDS["account"], found["account"]):
            places["account"] = spots
    return places


def learn(mail, found):
    """A template from a solved email, or None if its fields can't be found again in the text.

    `found` needs type, cents, merchant, at (datetime), and may have currency and account.
    """
    text = mail["text"]
    if not found["merchant"]:
        return None
    places = _places(mail, found)
    if not places["amount"] or not places["merchant"]:
        return None
    # The same value can appear twice, so take the tightest group that doesn't overlap.
    best = None
    for combo in itertools.product(*(spots[:6] for spots in places.values())):
        order = sorted(zip(combo, places))
        if any(a[0][1] > b[0][0] for a, b in zip(order, order[1:])):
            continue
        size = order[-1][0][1] - order[0][0][0]
        if best is None or size < best[0]:
            best = (size, order)
    if best is None:
        return None
    order = best[1]

    spans = []
    for (start, end), name in order:
        if name == "amount":
            money = re.search(rf"(?<![A-Za-z])({CURRENCY}) ?$", text[max(0, start - 5):start])
            if money:
                offset = max(0, start - 5)
                spans.append((offset + money.start(1), offset + money.end(1), "currency"))
        spans.append((start, end, name))
        if name == "amount" and not money:  # "88.80 CNY"
            after = re.match(r" ?([A-Z]{3})\b", text[end:])
            if after:
                spans.append((end + after.start(1), end + after.end(1), "currency"))

    first = spans[0][0]
    begin = text.rfind("\n", 0, first) + 1
    if first - begin < 25 and begin:  # a bare label like "Amount:", so the line above says what kind of payment it is
        above = text.rfind("\n", 0, begin - 1) + 1
        if not re.match(r"(?:dear|hello|hi)\b", text[above:], re.I):  # a greeting only adds your name
            begin = above
    if first - begin > 200:
        begin = text.index(" ", first - 200) + 1
    pattern, at = [r"(?<!\S)"], begin
    for start, end, name in spans:
        gap = text[at:start]
        # Some banks print the payee twice, and the extra copy must not become fixed wording.
        fixed = r"[^\n]+?".join(_literal(part) for part in re.split(re.escape(found["merchant"]), gap, flags=re.I))
        pattern.append((fixed if gap.strip() else r"\s*") + f"(?P<{name}>{FIELDS[name]})")
        at = end
        if name == "merchant":
            pattern.append(f"(?:{REF})?")
            ref = re.match(REF, text[at:])
            at += ref.end() if ref else 0
    line_end = text.find("\n", at)
    tail = text[at:line_end if line_end >= 0 else len(text)]
    if len(tail) > 30:
        tail = tail[:30].rsplit(" ", 1)[0]
    pattern.append(_literal(tail) if tail.strip() else r"[ ]*(?=\n|\Z)")

    template = {
        "sender": mail["sender"],
        "type": found["type"],
        "pattern": "".join(pattern),
        "subject": subject_shape(mail["subject"], found["merchant"]),
        "meaning": meaning(mail),
    }
    again = apply(template, mail)
    same = again and again["currency"] == (found.get("currency") or HOME) and again["sgd"] == (found.get("sgd") if "home" in places else None) and again["cents"] == found["cents"] and again["merchant"].lower() == found["merchant"].lower() and again["at"] == found["at"]
    return template if same else None


def apply(template, mail):
    """The email's fields if this template fits it, otherwise None."""
    if template["sender"] != mail["sender"] or template["meaning"] != meaning(mail):
        return None
    if template["type"] == "ignore":
        # If the email you skipped had no amount in it, one that does could be a payment, so it isn't skipped.
        unlike = not template["pattern"] and MONEY.search(mail["text"])
        return {"type": "ignore"} if template["subject"] == subject_shape(mail["subject"]) and not unlike else None
    m = re.search(template["pattern"], mail["text"])
    if not m:
        return None
    got = m.groupdict()
    merchant = got["merchant"].strip()
    if template["subject"] != subject_shape(mail["subject"], merchant):
        return None
    day = clock = None
    if got.get("date"):
        day = parse_date(got["date"], mail["received"])
    if got.get("time"):
        clock = parse_time(got["time"])
    if (got.get("date") and not day) or (got.get("time") and not clock):
        return None
    refkind, ref = got["refkind"] or "", got["ref"] or ""
    if not ref:  # older templates don't know every wording
        merchant, refkind, ref = split_ref(merchant)
    return {
        "type": template["type"],
        "cents": parse_cents(got["amount"]),
        "currency": clean_currency(got.get("currency")),
        "sgd": parse_cents(got["home"]) if got.get("home") else None,
        "merchant": merchant,
        "refkind": refkind,
        "ref": ref,
        "account": got.get("account") or "",
        "at": when(day, clock, mail["received"]),
    }
