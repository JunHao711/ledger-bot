# Deployment

Ledger Bot runs as four Docker containers on one small Linux server:

| Service | What it does | Reachable from |
|---|---|---|
| `db` | PostgreSQL 18 | the other containers only |
| `bot` | Telegram bot, reminder engine (runs migrations on start) | outgoing connections only |
| `web` | The website (FastAPI) | `127.0.0.1:8000` on the server |
| `waha` | WhatsApp gateway ([WAHA](https://waha.devlike.pro/)), optional | the bot and web only |

Nothing is published to the internet. The website is exposed to your own devices through [Tailscale](https://tailscale.com/).

## 1. What you need

- A Linux server with Docker and the Compose plugin (`docker compose version` works without `sudo`).
- A Telegram bot token from [@BotFather](https://t.me/BotFather).
- An [OpenRouter](https://openrouter.ai/) API key (reads "lunch 8, dinner 15" into expenses).
- Your numeric Telegram ID (send any message to a bot such as @userinfobot). This user is the admin.

## 2. Put the code on the server

Pack only what is committed, so no local `.env` file can travel with it:

```bash
git archive --format=tar -o ledger-bot.tar HEAD          # on your computer
scp ledger-bot.tar your-server:~/                        # "your-server" is an ssh host
```
```bash
mkdir -p ~/ledger-bot && tar -xf ~/ledger-bot.tar -C ~/ledger-bot && rm ~/ledger-bot.tar   # on the server
cd ~/ledger-bot && mkdir -p logs backups
```

## 3. Configure

```bash
cp .env.prod.example .env.prod
nano .env.prod            # fill in every value; no spaces around "="
chmod 600 .env.prod       # only you can read it
```

| Variable | Meaning |
|---|---|
| `POSTGRES_PASSWORD` | Any password, letters and digits only (`openssl rand -hex 16`) |
| `TELEGRAM_BOT_TOKEN`, `OPENROUTER_API_KEY` | From the services above |
| `ADMIN_TELEGRAM_ID` | Your numeric Telegram ID |
| `WAHA_API_KEY` | Any long random string (shared by the bot and the gateway) |
| `WEB_BASE_URL` | Address of the website, e.g. `https://ledger.your-tailnet.ts.net` (see section 6) |

## 4. Start

```bash
DC="docker compose --env-file .env.prod -f docker-compose.prod.yml"   # set this in every new shell
$DC up -d --build
$DC ps                    # db: healthy, bot: Up, web: healthy
$DC logs bot | tail       # should end with "Bot is running..."
```

Database migrations (`migrations/*.sql`) are applied by the bot on start. Then send `/start` to your bot as the admin;
you are approved automatically. Other people send `/start` and wait for you to `/approve` them.

## 5. WhatsApp reminders (optional, admin only)

Use a dedicated WhatsApp number, not your personal one. In Telegram send `/linkwhatsapp` to the bot and scan the QR
code with the phone that owns that number (WhatsApp → Linked devices). The login survives restarts.

## 6. The website (optional)

1. In the Tailscale admin console enable MagicDNS and HTTPS certificates.
2. On the server: `tailscale serve --bg 8000` (may need `sudo`).
3. Put the resulting `https://<machine>.<tailnet>.ts.net` address in `WEB_BASE_URL`, then `$DC up -d bot web`.
4. In Telegram send `/weblogin`; the bot replies with a one-time sign-in link.

## 7. Backups

```bash
bash scripts/backup.sh          # writes backups/expense_<date>.sql.gz, keeps 14 days
bash scripts/restore_drill.sh   # proves the newest backup restores, in a throw-away database
(crontab -l 2>/dev/null; echo '0 3 * * * cd ~/ledger-bot && bash scripts/backup.sh >> logs/backup.log 2>&1') | crontab -
```

Run the restore drill now and then: a backup that was never restored is only a hope. The backups live on the same
server, so also copy them somewhere else.

## 8. Updating

```bash
# on your computer: pack the new version and the old one (to roll back)
git archive --format=tar -o new.tar HEAD
git archive --format=tar -o old.tar <commit-now-running>
scp new.tar old.tar your-server:~/

# on the server
bash scripts/backup.sh
tar -xf ~/new.tar -C ~/ledger-bot          # overwrites files; delete by hand any file the new version removed
$DC up -d --build bot web
$DC ps && $DC logs bot web | grep -c ERROR     # expect "healthy" and 0
```

Migrations only add things, so going back is `tar -xf ~/old.tar -C ~/ledger-bot && $DC up -d --build bot web`.
One caution: a reminder type the old code does not know makes its reminder engine fail, so delete such reminders first.

## 9. Everyday commands

| Task | Command |
|---|---|
| Status | `$DC ps` |
| Live bot log | `$DC logs -f bot` |
| After editing `.env.prod` | `$DC up -d bot web` (`restart` does not re-read it) |
| Open the database | `$DC exec db psql -U expense -d expense` |
| Stop everything, keep data | `$DC stop` |
| Delete all data (careful) | `$DC down -v` |

## 10. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Database container restarts forever | PostgreSQL 18 needs the volume at `/var/lib/postgresql` (already set in the compose file) |
| `.env.prod` change has no effect | Use `up -d`, not `restart` |
| `SSL` error connecting to the database | The compose file sets `DB_SSLMODE=disable` for the same-machine database |
| A few `TimedOut` lines in the bot log | Telegram was briefly unreachable; the bot recovers by itself |
| Bot and a second copy fight over the token | Only one process may use a bot token. Use a separate test bot for local runs |
| `scp` asks for a password | Use an ssh host alias with your key and end the target with `:~/` |
