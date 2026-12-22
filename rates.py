"""Estimates in SGD for foreign payments when the bank's email doesn't say what they cost."""
import json
import urllib.error
import urllib.request

import parser

missing = set()  # (currency, day) the service has no rate for, so they aren't asked for again until a restart


def fill(conn):
    """Only a currency code and a date are sent. The bank's own rate differs a little, so these are marked as estimates."""
    known = {}
    for row in conn.execute("SELECT id, cents, currency, substr(at, 1, 10) AS day FROM transactions WHERE sgd IS NULL").fetchall():
        currency, asked = row["currency"], (row["currency"], row["day"])
        if asked in missing:
            continue
        if asked not in known:
            url = f"https://api.frankfurter.dev/v1/{row['day']}?base={currency}&symbols={parser.HOME}"
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "finance-tracker"}), timeout=10) as reply:
                    known[asked] = float(json.load(reply)["rates"][parser.HOME])
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    missing.add(asked)
                    continue
                return
            except (OSError, ValueError, KeyError):
                return  # tried again at the next check
        conn.execute("UPDATE transactions SET sgd = max(1, ?), estimated = 1 WHERE id = ? AND sgd IS NULL", (round(row["cents"] * known[asked]), row["id"]))
