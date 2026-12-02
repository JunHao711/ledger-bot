# Ledger Bot

[![Tests](https://github.com/JunHao711/ledger-bot/actions/workflows/tests.yml/badge.svg)](https://github.com/JunHao711/ledger-bot/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/python-3.12-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

A Telegram bot with a web dashboard that logs your daily expenses from plain sentences and sends you reminders on Telegram or WhatsApp.

## Features

- **Log expenses by chatting.** Send `lunch nasi lemak 8, dinner mamak 15` (or in Chinese). An AI model turns the sentence into amounts, the bot shows a preview, and you press Save. `/undo` reverses the last save.
- **Daily and monthly summaries.** Each day gets a Low / Medium / High status from its total in RM, and each month is compared with the last one.
- **Recurring expenses.** Monthly bills such as subscriptions are logged automatically.
- **Reminders that do not get lost.** One-off, weekly, monthly (a fixed day of the month) and Chinese lunar-calendar days, with "days before" alerts. Create them with a command, a plain sentence, or the website. Failed sends are retried, and reminders missed during downtime are sent when the bot comes back.
- **WhatsApp reminders.** Send to a contact or a group through a self-hosted [WAHA](https://waha.devlike.pro/) gateway (admin only).
- **Website.** Sign in with a one-time link from the bot. Charts, day-by-day editing, reminders, contacts, WhatsApp connection by QR code, CSV import and export, and an admin page. English and Chinese.

## Tech stack

| Area | Tools |
|---|---|
| Language | Python 3.12 |
| Bot | python-telegram-bot (with its job queue) |
| AI | OpenRouter API through the OpenAI SDK |
| Database | PostgreSQL 18, plain SQL migrations |
| Website | FastAPI, Jinja2, HTMX, Tailwind CSS, Chart.js |
| WhatsApp | WAHA (self-hosted) |
| Run and deploy | Docker Compose, Tailscale for private access |
| Tests and CI | unittest (400+ tests, real PostgreSQL), GitHub Actions |

## How it works

```mermaid
flowchart LR
    You([You]) -- "lunch 8" --> TG[Telegram]
    TG --> Bot["Bot<br/>python-telegram-bot"]
    Bot -- "read the sentence" --> LLM["AI model<br/>OpenRouter"]
    Bot --> Core["core/<br/>business logic"]
    Web["Website<br/>FastAPI + HTMX"] --> Core
    Core --> DB[("PostgreSQL")]
    Engine["Reminder engine<br/>runs every minute"] --> DB
    Engine -- "send" --> TG
    Engine -- "send" --> WA["WAHA gateway<br/>WhatsApp"]
```

The website never calls the bot directly. Both use the same functions in `core/` and the same database, so a rule (for example "a reminder in the past is refused") is written once.

More detailed flow diagrams:
[record an expense](docs/flows/1-record-expense.png) ·
[website sign-in](docs/flows/2-website-login.png) ·
[reminder delivery](docs/flows/3-reminder-delivery.png) ·
[WhatsApp health check](docs/flows/4-whatsapp-health-check.png) ·
[backups](docs/flows/5-backup.png)

## Project structure

```
bot/          Telegram handlers: commands, buttons, scheduled jobs
core/         Business logic with no Telegram code: expenses, reminder engine, users, WhatsApp, AI
web/          The website: FastAPI routes, Jinja templates, static files
migrations/   Numbered SQL files, applied automatically when the bot starts
tests/        Unit tests (real PostgreSQL, fake Telegram and WhatsApp)
scripts/      Database backup and restore check
docs/         Deployment guide and flow diagrams
```

## Setup (development)

You need Python 3.12, Docker, a **test** Telegram bot token from [@BotFather](https://t.me/BotFather), an [OpenRouter](https://openrouter.ai/) API key, and your numeric Telegram ID.

```bash
python -m venv .venv
source .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt

docker compose -f docker-compose.test.yml up -d db    # a local test database on port 5433
cp .env.test.example .env.test                        # then fill in the values below
```

| Variable in `.env.test` | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | The token of a **test** bot (never your real bot: two programs cannot share one token) |
| `OPENROUTER_API_KEY` | Your OpenRouter key |
| `ADMIN_TELEGRAM_ID` | Your numeric Telegram ID |
| `DATABASE_URL` | Already points to the test database. Test mode refuses any database that is not on your own computer |

**Run the bot**

```bash
ENV_FILE=.env.test python main.py      # PowerShell: $env:ENV_FILE=".env.test"; python main.py
```

Send `/start` to your test bot. Without `ENV_FILE` the program reads `.env`, which is meant for production.

**Run the website** (in a second terminal, same settings)

```bash
ENV_FILE=.env.test python -m uvicorn web.app:app --port 8000
```

To sign in on `http://localhost:8000`, add `WEB_BASE_URL=http://localhost:8000` and `WEB_COOKIE_SECURE=0` to `.env.test`, restart the bot, then send `/weblogin` to it. Changing the website's styles needs the [Tailwind standalone CLI](https://github.com/tailwindlabs/tailwindcss/releases) (v3) in `tools/`; the rebuild command is at the top of `tailwind.config.js`.

**Run the tests**

```bash
python -m unittest discover -s tests -t .
```

The tests need the test database from above. They use a fake Telegram and a fake WhatsApp gateway, so any numbers work for the bot token and the Telegram ID. On Windows set `PYTHONUTF8=1` first.

## Everyday use

| You send | What happens |
|---|---|
| `lunch nasi lemak 8, dinner mamak 15` | Logs both meals after you press Save |
| `how much did I spend today?` | Answers from your records |
| `/remind 2026-12-20 renew insurance` | Previews a one-off reminder |
| `/addweekly 09:00 mon team meeting` | Repeats every Monday |
| `/addmonthly 5 09:00 before=3,0 pay rent` | Every month on the 5th, 3 days before and on the day |
| `/addrecurring gym 108 1` | Logs 108 for "gym" on the 1st of every month |
| `/weblogin` | Sends a one-time link to the website |
| `/guide` | Shows the full guide |

## Deployment

The production setup (Docker Compose, backups, the website over Tailscale, optional WhatsApp) is in [docs/deployment.md](docs/deployment.md).

## License

MIT. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
