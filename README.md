# VTU Internyet Watcher

Watches `https://vtu.internyet.in/internships` for **Free** and **Stipend** roles (skipping fee-based "Paid" programs) across **all companies and domains** in **Bengaluru, Hybrid, or Remote**.

Alerts via **Telegram**, **Gmail**, or **both** whenever:
- A **new** Free/Stipend listing goes live with **Apply Now**
- An existing listing previously **Under Scrutiny** or **Closed** flips to **Apply Now**

## 1. Set Up Alert Channels (add Telegram, Gmail, or both)

### Telegram (2 minutes)
1. Message **@BotFather** in Telegram -> send `/newbot` -> copy your **Bot Token**.
2. Open your new bot and send `hi`.
3. Open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in your browser and copy `chat.id`.

### Gmail (2 minutes)
1. Turn on **2-Step Verification** in your Google Account (if not already enabled).
2. Go to **Google Account -> Security -> App passwords** (`https://myaccount.google.com/apppasswords`).
3. Create an app password (e.g., `Internyet Watcher`) and copy the **16-character code**.
4. Set:
   - `GMAIL_ADDRESS` — your Gmail address
   - `GMAIL_APP_PASSWORD` — the 16-character App Password (spaces are stripped automatically)
   - `ALERT_EMAIL_TO` — optional; leave blank to email yourself (supports comma-separated addresses)

## 2. Option A — 24/7 Free Cloud with GitHub Actions (Laptop Can Stay Off)
1. Create a **private** GitHub repository and upload all files from this folder (including `.github/workflows/watch.yml`).
2. Go to **Settings -> Secrets and variables -> Actions -> New repository secret** and add whichever channel(s) you use:
   - `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
   - `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`, `ALERT_EMAIL_TO`
3. Open the **Actions** tab -> click **VTU Internyet Watcher** -> **Run workflow** once to send your startup confirmation and snapshot the baseline.
4. After that, it runs automatically every ~5 minutes (free-tier GitHub cron can occasionally drift by a few minutes).

## 3. Option B — Always-On Server with Docker (Exact 3-Minute Checks)
```bash
cp .env.example .env
# Edit .env with your Telegram and/or Gmail credentials
mkdir -p data
docker compose up -d --build
docker compose logs -f
```

## 4. Option C — PM2 (Server or WSL 2)
```bash
pip install -r requirements.txt
cp .env.example .env
python3 watcher.py --test-all
pm2 start watcher.py --name internyet-watcher --interpreter python3
pm2 save
```

## Quick Customization (`.env` or `watch.yml`)
- `ALLOWED_TYPES=free,stipend` — ignores fee-based `Paid` listings.
- `LOCATION_KEYWORDS=bengaluru,bangalore,remote,hybrid` — leave empty to alert on all Karnataka cities.
- `DOMAIN_KEYWORDS=` — leave empty to catch every company/domain, or set e.g. `ai,ml,data,python,react,devops`.
- `NOTIFY_ON_SCRUTINY=true` — also notify when a brand-new role first appears as Under Scrutiny.
- `CHECK_INTERVAL_SECONDS=180` — checks every 3 minutes in continuous mode.
