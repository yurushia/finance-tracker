# Finance Tracker

Reads the payment emails your banks send to Gmail and shows where the money went.

![Dashboard with totals and spending per day](screenshots/dashboard.png)

| Transactions | Categories and rules |
|---|---|
| ![List of payments](screenshots/transactions.png) | ![Categories, payee words and meal times](screenshots/categories.png) |
| **Teach it a new email layout** | **Dark mode** |
| ![Form for a new email layout](screenshots/teach.png) | ![Dashboard in dark mode](screenshots/dark.png) |

<img src="screenshots/phone.png" width="300" alt="Dashboard on a phone">

The screenshots use made-up data.

- Knows the DBS, MariBank and Wise layouts in `templates.json`. An email with any other layout is flagged on the Emails page, whether it came from Gmail or an imported file. Fill it in yourself, or let a cheap AI model (Claude Haiku) fill it in for you to check. The app saves the layout, so the next one needs neither. A setting lets AI do this without asking.
- Sorts payments by payee, then by what that store's payments usually are, then by time: weekdays 11:30 to 12:30 and 18:00 to 19:30 count as Food if they cost S$5 to S$20. Change this under Categories.
- Tells Grab food orders from rides by the code in the payee name. Grab payments with another kind of code count as Food at mealtimes, and as Transport otherwise.
- AI can sort the payees it recognises, if you press the button or turn it on in Settings. The rest wait in a short list with the three likeliest categories as buttons, where one tap sorts all of a payee's payments.
- Links names that PayNow now masks, such as TAX XIXX MEX, to the full name from earlier payments.
- Transfers between your own accounts, including Wise top-ups, don't count as spending.
- Checks Gmail every hour from 10:00 to 23:00. Change the times in Settings, press Sync now at any time, or scan any past dates from the Emails page.
- Asks Gmail for emails in batches with a pause in between. If Gmail still says it's too much, the app stops for an hour (longer if it happens again) and then carries on where it stopped.
- Split payments: click a payment, tick Split payment and enter the number of months. Each month then counts an equal share, starting with the month you paid in.
- Foreign payments use the S$ amount in the email. If there isn't one, the app estimates it from that day's rate and marks it with ≈.

## Try it on this PC

```powershell
.\run-local.ps1 -Demo   # made-up data, http://localhost:28419
.\run-local.ps1         # your own data, http://localhost:28418
```

Tests: `.venv\Scripts\python -m pip install pytest httpx`, then `.venv\Scripts\python -m pytest`.

## Install on Unraid

Run this in the Unraid terminal. Run it again to update; your data is kept.

```sh
curl -fsSL https://raw.githubusercontent.com/yurushia/finance-tracker/main/install.sh | bash
```

Then:

1. Open `http://<server>:28418` straight away and choose a password. Until you do, anyone on your network could.
2. In Settings, enter your Gmail address, an [app password](https://myaccount.google.com/apppasswords) and, if you want AI, an Anthropic API key.

It builds the app with plain Docker, so you don't need a Compose plugin. Data goes in `appdata/finance-tracker/data`. To put it somewhere else, use `| DIR=/path/to/folder bash` at the end instead.

### With Docker Compose

```sh
git clone https://github.com/yurushia/finance-tracker && cd finance-tracker
mkdir -p data && chown 10001:10001 data && chmod 700 data
docker compose up -d --build
```

The app password doesn't expire. It only stops working if you delete it or change your Google password, and then you create a new one. The tracker keeps you signed in for 90 days after your last visit.

Keep it on your home network or behind a VPN such as Tailscale. It uses plain HTTP, so don't open the port to the internet.

## Your data

Everything is in `data/`. Back it up with the container stopped, and keep it private: it holds your payment history, email text, Gmail app password and AI key, unencrypted.

Three services are contacted: Gmail, Anthropic (the text of emails no layout fits, only if you add a key, and only when you press the button or turn on the setting; and, to sort payees, their names with a few amounts and times) and frankfurter.dev (a currency code and a date, for estimates).

Forgot the password? Run this, then open the app and choose a new one:

```sh
docker exec finance-tracker python -c "import db; db.connect().execute(\"DELETE FROM settings WHERE key = 'password' OR key LIKE 'session:%'\")"
```
