# LLVM Good First Issue Notifier

Get notified immediately (within ~30–60 seconds locally, or ~5 minutes via free GitHub Actions) whenever an issue in [`llvm/llvm-project`](https://github.com/llvm/llvm-project) is assigned the **`good first issue`** label—with **$0 cloud costs**.

## Why it's fast and free
- **Sorts by `updated`**, not `created`, so it catches both brand-new issues and older issues that just received the `good first issue` label.
- **Uses GitHub `ETag` (`If-None-Match`)**, so `304 Not Modified` responses do not burn through rate limits.
- **Zero dependencies**: uses only Python's built-in standard library.
- **Email + optional iPhone push**: sends email via free Gmail SMTP (App Password) and optionally sends instant iPhone push notifications via [ntfy.sh](https://ntfy.sh) (free, no account needed).

---

## Option 1: Run Locally on Windows (Fastest: ~30–60s)

1. **Create `.env`** by copying `.env.example`:
   ```powershell
   Copy-Item .env.example .env
   ```
2. **Set up free Gmail SMTP**:
   - Enable 2-Step Verification on your Google account.
   - Go to **Google Account → Security → App passwords** and generate a 16-character App Password.
   - Put your Gmail address in `SMTP_USER` and `NOTIFY_EMAIL`, and the 16-character App Password in `SMTP_PASSWORD` inside `.env`.
3. **(Optional) Add iPhone push notifications**:
   - Install the free **ntfy** app on your iPhone.
   - Subscribe to a unique, secret topic name (e.g., `llvm-gfi-yourname-9f3a`).
   - Set `NTFY_TOPIC=llvm-gfi-yourname-9f3a` in `.env`.
4. **(Optional) Add a free `GITHUB_TOKEN`**:
   - A Personal Access Token (no scopes needed for public repos) raises your GitHub API limit from 60/hr to 5,000/hr, letting you set `POLL_INTERVAL_SECONDS=20` or `30`.
5. **Test your notification setup**:
   ```powershell
   python notifier.py --test
   ```
6. **Start watching**:
   ```powershell
   .\start_notifier.ps1
   ```
   *(On the first run, it seeds `state.json` with existing open `good first issue` issues so you don't get spammed with old issues, and then notifies you on every newly labeled one.)*

---

## Option 2: Run 24/7 in the Cloud for $0 (GitHub Actions)

If you want notifications even when your PC is turned off:

1. Push this folder to a **public** GitHub repository (public repos get unlimited free GitHub Actions minutes).
2. In your GitHub repo, go to **Settings → Secrets and variables → Actions** and add these **Repository secrets**:
   - `SMTP_USER`: your Gmail address
   - `SMTP_PASSWORD`: your 16-character Gmail App Password
   - `NOTIFY_EMAIL`: email address to receive alerts
   - `NTFY_TOPIC` *(optional)*: your secret ntfy.sh topic for iPhone push
3. Enable the workflow under the **Actions** tab. It runs automatically every 5 minutes via [`.github/workflows/notify.yml`](.github/workflows/notify.yml).
