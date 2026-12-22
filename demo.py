"""Fills a separate database with made-up payments, sent through the same code as real emails. Nothing here is a real transaction."""
import random
import uuid
from datetime import datetime, timedelta
from email.message import EmailMessage


def build(sender, subject, text, at):
    msg = EmailMessage()
    msg["From"], msg["Subject"] = sender, subject
    msg["Date"] = at.strftime("%a, %d %b %Y %H:%M:%S +0800")
    msg["Message-ID"] = f"<{uuid.uuid5(uuid.NAMESPACE_URL, text + str(at))}@demo>"
    msg.set_content(text)
    return bytes(msg)


def money(cents):
    return f"{cents // 100}.{cents % 100:02}"


# The wording below follows real alerts from DBS and MariBank.
def dbs_nets(to, cents, at):
    when = f"{at:%d %b %H:%M} SGT"
    return build("ibanking.alert@dbs.com", "digibank Alert - Successful NETS Scan & Pay",
                 f"Transaction Ref: {at:%y%m%d%H%M}\nDear Customer,\nYour NETS Scan & Pay transaction on {when} was successful.\nDate & Time: {when}\nAmount: S${money(cents)}\n"
                 f"From: DBS/POSB Account ending 1234\nTo: {to}\nIf unauthorised, call DBS hotline.", at)


def dbs_transfer(how, to, cents, at):
    return build("ibanking.alert@dbs.com", "iBanking Alerts",
                 f"Dear Customer,\nWe refer to your {how} dated {at:%d %b}. We are pleased to confirm that the transaction was completed.\nDate & Time: {at:%d %b %H:%M} (SGT)\n"
                 f"Amount: SGD{money(cents)}\nFrom: My Account A/C ending 1234\nTo: {to}\nIf unauthorised, please call our DBS hotline.", at)


def dbs_own(cents, at):
    return build("ibanking.alert@dbs.com", "iBanking Alerts",
                 f"Dear Customer,\nYour Funds Transfer to own account dated {at:%d %b} has been completed.\nDate & Time: {at:%d %b%H:%M}(SGT)\nAmount: SGD {money(cents)}\n"
                 f"From: First Account A/C ending 1234\nTo: Second Account (A/C ending 9012)\nIf unauthorised, please call DBS hotline.", at)


def mari_paynow(to, cents, at):
    return build("notifications@maribank.sg", "You have an outgoing PayNow transfer",
                 f"You have made a PayNow transfer to {to}.\nTransaction Time:\n{at:%d %b %Y %H:%M}\nAmount:\nS${money(cents)}\nFrom:\nA/C ending 5678\nIf this was an unauthorised request, call our hotline.", at)


def mari_nets(to, cents, at):
    return build("notifications@maribank.sg", "You have an outgoing NETS QR transfer",
                 f"You have made a fund transfer to {to} via NETS QR.\nTransaction Time: {at:%d %b %Y %H:%M}\nAmount: S${money(cents)}\nFrom: A/C ending 5678\nTo: {to}\nIf this was an unauthorised request, call our hotline.", at)


def mari_card(to, cents, at):
    return build("notifications@maribank.sg", "Awesome! Your payment is successful",
                 f"You have made a payment to {to} on your credit card ending 3456.\nTransaction Time:\n{at:%d %b %Y %H:%M} SGT\nAmount:\nSGD {money(cents)}\nIf this was an unauthorised request, lock your card.", at)


def wise_card(to, amount, currency, sgd, at):
    return build("noreply@wise.com", f"Card payment: {amount} {currency} spent at {to}",
                 f"Hello,\nYou spent {amount} {currency} at {to}.\nCard payment\nThis used {money(sgd)} SGD from your Wise account at {at:%H:%M} (GMT+08:00) on {at.day} {at:%B %Y}.\nWe can't receive replies to this email address.", at)


def wise_transfer(to, amount, currency, sgd, at):
    return build("noreply@wise.com", "Transfer sent (#1000000001)",
                 f"Hello,\n{amount} {currency} is now in {to}'s account.\nYour money got there in just 9 seconds.\nTransfer details\nAmount: {money(sgd)} SGD Rate: 1 SGD = 13,800.00 {currency} Wise fee: 1.50 SGD "
                 f"Sent at: {at:%H:%M} (GMT+08:00) on {at.day} {at:%B %Y} Transfer Number: #1000000001\nWe can't receive replies to this email address.", at)


def fill():
    import db
    db.setup()
    conn = db.connect()
    if conn.execute("SELECT 1 FROM emails").fetchone():
        return
    pick = random.Random(7)
    now = db.now()
    day = (now - timedelta(days=300)).replace(day=1, hour=0, minute=0, second=0)
    while day <= now:
        at = lambda hour, minute, spread: day.replace(hour=hour, minute=minute) + timedelta(minutes=pick.randrange(spread))
        mails = []
        if day.weekday() < 5:
            lunch = pick.choice(["SAMPLE CHICKEN RICE", "MAPLE NOODLE HOUSE (UEN ending D123)", "CORNER TUCKSHOP", "STALL 12"])
            mails.append(pick.choice([mari_paynow, dbs_nets, mari_nets])(lunch, pick.randrange(380, 900, 10), at(11, 32, 55)))
            if pick.random() < .6:
                mails.append(mari_nets("BLK 88 DRINKS", pick.randrange(120, 260, 10), at(11, 50, 30)))
            if pick.random() < .7:
                mails.append(mari_card(pick.choice(["LANTERN SUSHI", "OAK STREET CAFE", "BLK 88 STALL"]), pick.randrange(550, 1900, 10), at(18, 5, 80)))
            if pick.random() < .5:
                mails.append(mari_card("BUS/MRT", pick.randrange(119, 247), at(8, 5, 40)))
        else:
            if pick.random() < .8:
                mails.append(mari_card("FAIRPRICE FINEST", pick.randrange(1800, 7600), at(15, 0, 120)))
            if pick.random() < .5:
                mails.append(mari_card(pick.choice(["GOLDEN VILLAGE", "STEAM GAMES", "UNIQLO", "SHOPEE", "WATSONS"]), pick.randrange(1200, 8900), at(16, 0, 200)))
            if pick.random() < .4:
                mails.append(mari_card("GOJEK", pick.randrange(900, 2600), at(20, 0, 150)))
            if pick.random() < .3:
                mails.append(dbs_nets("PASAR MALAM 7", pick.randrange(400, 1500, 50), at(20, 0, 60)))
        if day.day == 1:
            mails.append(dbs_transfer("FAST Interbank Funds Transfer transaction", "My Savings A/C ending 5678", 150000, at(9, 0, 30)))
        if day.day == 3:
            mails += [mari_card("SPOTIFY", 1198, at(7, 0, 9)), mari_card("STARHUB", 3200, at(7, 10, 9))]
        if day.day in (9, 21):
            yen = pick.choice([1200, 3000, 6100])
            mails.append(wise_card("STARFALL GAME STORE", f"{yen:,}", "JPY", round(yen * .8), at(21, 0, 60)))
        if day.day == 14:
            mails.append(wise_transfer("Sample Person", "1,250,000", "IDR", 9113, at(10, 0, 60)))
            mails.append(dbs_transfer("PAYNOW", "WISE ASIA-PACIFIC PTE. LTD. (UEN ending W123)", 20000, at(9, 0, 30)))
        if day.day == 5:
            mails.append(dbs_own(80000, at(9, 0, 30)))
        for mail in mails:
            db.add_email(conn, mail)
        day += timedelta(days=1)
    db.add_email(conn, build("alerts@example-bank.sg", "Card transaction alert",
                             f"Hello,\nYour card ending 5521 was charged $24.90 at PAPER LANE BOOKS on {now - timedelta(days=1):%d %b %Y} at 14:20.\nNot you? Call us right away.", now - timedelta(days=1)))
    # The clock is real, so drop anything it hasn't reached yet.
    conn.execute("DELETE FROM emails WHERE received > ?", (now.isoformat(),))
    db.process(conn)
    with db.write(conn):
        db.refresh(conn)


if __name__ == "__main__":
    fill()
