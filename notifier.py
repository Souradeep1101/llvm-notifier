#!/usr/bin/env python3
"""LLVM Good First Issue Notifier.

Polls GitHub for newly labeled `good first issue` issues in `llvm/llvm-project`
and sends instant notifications via Email (SMTP) and/or iPhone push (ntfy.sh).
Uses only the Python standard library (no third-party dependencies).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from email.message import EmailMessage
import html
import json
import os
from pathlib import Path
import smtplib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

REPO = "llvm/llvm-project"
LABEL = "good first issue"
DEFAULT_STATE_FILE = Path(__file__).with_name("state.json")
DEFAULT_ENV_FILE = Path(__file__).with_name(".env")
DEFAULT_LABEL_MAX_AGE_HOURS = 48


def load_dotenv(env_path: Path = DEFAULT_ENV_FILE) -> None:
    """Load key=value pairs from a .env file into os.environ if not already set."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def load_state(state_path: Path) -> dict:
    """Load persisted state (seen issue numbers, ETag, and stale digest history)."""
    if not state_path.exists():
        return {"seen_issues": [], "stale_digested": [], "etag": None, "initialized": False}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return {
            "seen_issues": list(data.get("seen_issues", [])),
            "stale_digested": list(data.get("stale_digested", [])),
            "etag": data.get("etag"),
            "initialized": bool(data.get("initialized", False)),
        }
    except (json.JSONDecodeError, OSError):
        return {"seen_issues": [], "stale_digested": [], "etag": None, "initialized": False}


def save_state(state_path: Path, state: dict) -> None:
    """Persist state to disk."""
    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def parse_github_datetime(ts: str) -> datetime:
    """Parse an ISO-8601 GitHub timestamp into a UTC-aware datetime."""
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def github_headers(github_token: str | None = None, etag: str | None = None) -> dict[str, str]:
    """Build standard GitHub REST API request headers."""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "llvm-good-first-issue-notifier/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    if etag:
        headers["If-None-Match"] = etag
    return headers


def fetch_good_first_issues(
    etag: str | None = None,
    github_token: str | None = None,
    per_page: int = 50,
    page: int = 1,
    direction: str = "desc",
) -> tuple[list[dict] | None, str | None, dict[str, str]]:
    """Fetch open `good first issue` issues sorted by updated timestamp.

    Returns (issues_or_none_if_304, new_etag, rate_limit_info).
    """
    query = urllib.parse.urlencode(
        {
            "labels": LABEL,
            "state": "open",
            "sort": "updated",
            "direction": direction,
            "per_page": str(per_page),
            "page": str(page),
        }
    )
    url = f"https://api.github.com/repos/{REPO}/issues?{query}"
    headers = github_headers(github_token=github_token, etag=etag)

    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            new_etag = resp.headers.get("ETag")
            rate_info = {
                "remaining": resp.headers.get("X-RateLimit-Remaining", "?"),
                "limit": resp.headers.get("X-RateLimit-Limit", "?"),
            }
            payload = json.loads(resp.read().decode("utf-8"))
            # Filter out Pull Requests (GitHub's /issues endpoint includes PRs)
            issues = [item for item in payload if "pull_request" not in item]
            return issues, new_etag, rate_info
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            rate_info = {
                "remaining": exc.headers.get("X-RateLimit-Remaining", "?"),
                "limit": exc.headers.get("X-RateLimit-Limit", "?"),
            }
            return None, etag, rate_info
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub API HTTP {exc.code}: {body[:300]}") from exc


def format_issue_summary(issue: dict) -> dict[str, str]:
    """Extract readable fields from a GitHub issue object."""
    number = str(issue["number"])
    title = issue.get("title", "(no title)")
    url = issue.get("html_url", f"https://github.com/{REPO}/issues/{number}")
    author = (issue.get("user") or {}).get("login", "unknown")
    assignees = [a.get("login", "") for a in issue.get("assignees", []) if a.get("login")]
    assignee_text = ", ".join(assignees) if assignees else "Unassigned"
    labels = [lbl.get("name", "") for lbl in issue.get("labels", []) if lbl.get("name")]
    created_at = issue.get("created_at", "")
    updated_at = issue.get("updated_at", "")
    body_preview = (issue.get("body") or "").strip()
    if len(body_preview) > 600:
        body_preview = body_preview[:600].rstrip() + "\n..."

    return {
        "number": number,
        "title": title,
        "url": url,
        "author": author,
        "assignee_text": assignee_text,
        "labels": ", ".join(labels),
        "created_at": created_at,
        "updated_at": updated_at,
        "body_preview": body_preview,
    }


def send_email(subject: str, text_body: str, html_body: str | None = None) -> None:
    """Send an email via SMTP (defaults to Gmail STARTTLS on port 587)."""
    smtp_host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.environ.get("SMTP_PORT", "587"))
    smtp_user = os.environ.get("SMTP_USER", "").strip()
    smtp_password = os.environ.get("SMTP_PASSWORD", "").strip()
    notify_email = os.environ.get("NOTIFY_EMAIL", smtp_user).strip()

    if not smtp_user or not smtp_password or not notify_email:
        raise RuntimeError(
            "Email not configured: set SMTP_USER, SMTP_PASSWORD, and NOTIFY_EMAIL in .env or environment."
        )

    msg = EmailMessage()
    msg["From"] = smtp_user
    msg["To"] = notify_email
    msg["Subject"] = subject
    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as server:
        server.ehlo()
        if smtp_port != 25:
            server.starttls()
            server.ehlo()
        server.login(smtp_user, smtp_password)
        server.send_message(msg)


def send_ntfy(title: str, message: str, click_url: str | None = None) -> None:
    """Send a push notification via ntfy.sh (free iPhone/Android push app)."""
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return
    server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    url = f"{server}/{urllib.parse.quote(topic)}"

    headers = {
        "Title": title,
        "Priority": "high",
        "Tags": "loudspeaker,llvm",
    }
    if click_url:
        headers["Click"] = click_url

    req = urllib.request.Request(
        url,
        data=message.encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"ntfy.sh returned HTTP {resp.status}")
    except urllib.error.URLError as exc:
        raise RuntimeError(f"ntfy.sh request failed: {exc.reason}") from None


def notify_new_issues(issues: list[dict]) -> None:
    """Send notifications for newly detected `good first issue` issues."""
    email_configured = bool(
        os.environ.get("SMTP_USER", "").strip()
        and os.environ.get("SMTP_PASSWORD", "").strip()
    )
    ntfy_configured = bool(os.environ.get("NTFY_TOPIC", "").strip())

    for issue in issues:
        info = format_issue_summary(issue)
        status_tag = "Unassigned" if info["assignee_text"] == "Unassigned" else f"Assigned: {info['assignee_text']}"
        subject = f"[LLVM Good First Issue] #{info['number']}: {info['title']} ({status_tag})"

        text_body = (
            f"New LLVM 'good first issue' detected!\n\n"
            f"Issue: #{info['number']} - {info['title']}\n"
            f"URL: {info['url']}\n"
            f"Status: {info['assignee_text']}\n"
            f"Author: {info['author']}\n"
            f"Labels: {info['labels']}\n"
            f"Created: {info['created_at']}\n"
            f"Updated: {info['updated_at']}\n\n"
            f"Preview:\n{info['body_preview']}\n"
        )

        html_body = (
            f"<h2>New LLVM <code>good first issue</code></h2>"
            f"<p><strong><a href=\"{html.escape(info['url'], quote=True)}\">"
            f"#{info['number']}: {html.escape(info['title'])}</a></strong></p>"
            f"<ul>"
            f"<li><strong>Status:</strong> {html.escape(info['assignee_text'])}</li>"
            f"<li><strong>Author:</strong> {html.escape(info['author'])}</li>"
            f"<li><strong>Labels:</strong> {html.escape(info['labels'])}</li>"
            f"<li><strong>Updated:</strong> {html.escape(info['updated_at'])}</li>"
            f"</ul>"
            f"<pre style=\"white-space:pre-wrap;font-family:sans-serif;\">{html.escape(info['body_preview'])}</pre>"
        )

        if email_configured:
            send_email(subject, text_body, html_body)
            print(f"[email] Sent notification for #{info['number']}")
        else:
            print(f"[email] Skipped (SMTP_USER/SMTP_PASSWORD not set) for #{info['number']}")

        if ntfy_configured:
            ntfy_msg = f"#{info['number']}: {info['title']} ({status_tag})\n{info['url']}"
            send_ntfy("LLVM Good First Issue", ntfy_msg, click_url=info["url"])
            print(f"[ntfy] Sent push notification for #{info['number']}")


def was_label_added_recently(
    issue_number: int,
    github_token: str | None = None,
    max_age_hours: int = DEFAULT_LABEL_MAX_AGE_HOURS,
    now_utc: datetime | None = None,
) -> bool:
    """Return True if `good first issue` was labeled on this issue within max_age_hours."""
    now_utc = now_utc or datetime.now(timezone.utc)
    latest_labeled_at: datetime | None = None

    for page in range(1, 4):
        url = f"https://api.github.com/repos/{REPO}/issues/{issue_number}/events?per_page=100&page={page}"
        req = urllib.request.Request(url, headers=github_headers(github_token=github_token), method="GET")
        with urllib.request.urlopen(req, timeout=20) as resp:
            events = json.loads(resp.read().decode("utf-8"))
        for ev in events:
            if ev.get("event") == "labeled":
                label_name = (ev.get("label") or {}).get("name", "")
                if label_name.lower() == LABEL.lower() and ev.get("created_at"):
                    latest_labeled_at = parse_github_datetime(ev["created_at"])
        if len(events) < 100:
            break

    if latest_labeled_at is None:
        return False
    age_hours = (now_utc - latest_labeled_at).total_seconds() / 3600.0
    return age_hours <= max_age_hours


def fetch_stale_assigned_issues(
    stale_days: int = 14,
    max_pages: int = 4,
    github_token: str | None = None,
    now_utc: datetime | None = None,
) -> list[dict]:
    """Fetch open `good first issue` issues that are assigned but inactive for >= stale_days."""
    now_utc = now_utc or datetime.now(timezone.utc)
    stale_issues: list[dict] = []

    for page in range(1, max_pages + 1):
        issues, _, _ = fetch_good_first_issues(
            github_token=github_token,
            per_page=100,
            page=page,
            direction="asc",
        )
        if not issues:
            break
        reached_recent = False
        for issue in issues:
            updated_at = issue.get("updated_at")
            if not updated_at:
                continue
            age_days = (now_utc - parse_github_datetime(updated_at)).total_seconds() / 86400.0
            if age_days < stale_days:
                reached_recent = True
                continue
            if issue.get("assignees"):
                stale_issues.append(issue)
        if reached_recent or len(issues) < 100:
            break

    return stale_issues


def notify_stale_digest(issues: list[dict], stale_days: int) -> None:
    """Send a single batched digest email (and optional summary push) for stale assigned issues."""
    now_utc = datetime.now(timezone.utc)
    date_str = now_utc.strftime("%Y-%m-%d")
    subject = f"[LLVM Backup Digest - {date_str}] {len(issues)} Stale Assigned Good First Issues"

    text_lines = [
        f"Here are {len(issues)} open LLVM 'good first issue' issues that are assigned but have had no activity for >= {stale_days} days.",
        "LLVM guidelines suggest pinging the assignee and waiting a week before asking to take over.",
        "",
    ]
    html_items: list[str] = []

    for idx, issue in enumerate(issues, start=1):
        info = format_issue_summary(issue)
        age_days = int((now_utc - parse_github_datetime(info["updated_at"])).total_seconds() / 86400.0)
        text_lines.append(
            f"{idx}. #{info['number']}: {info['title']}\n"
            f"   Assignee: {info['assignee_text']} | Inactive: {age_days}d | Updated: {info['updated_at'][:10]}\n"
            f"   {info['url']}\n"
        )
        html_items.append(
            f"<li>"
            f"<strong><a href=\"{html.escape(info['url'], quote=True)}\">#{info['number']}: {html.escape(info['title'])}</a></strong><br>"
            f"Assignee: <code>{html.escape(info['assignee_text'])}</code> &bull; "
            f"Inactive: <strong>{age_days} days</strong> (last updated {html.escape(info['updated_at'][:10])})"
            f"</li>"
        )

    html_body = (
        f"<h2>LLVM Backup Bucket: {len(issues)} Stale Assigned <code>good first issue</code>s</h2>"
        f"<p>No activity for &ge; {stale_days} days. Tip: ping the assignee and wait ~1 week per LLVM guidelines.</p>"
        f"<ol>{''.join(html_items)}</ol>"
    )

    email_configured = bool(
        os.environ.get("SMTP_USER", "").strip()
        and os.environ.get("SMTP_PASSWORD", "").strip()
    )
    if email_configured:
        send_email(subject, "\n".join(text_lines), html_body)
        print(f"[email] Sent stale digest with {len(issues)} issues.")
    else:
        print(f"[email] Skipped stale digest (SMTP_USER/SMTP_PASSWORD not set).")

    if os.environ.get("NTFY_TOPIC", "").strip():
        send_ntfy(
            title=f"LLVM Backup Digest ({len(issues)} issues)",
            message=f"Sent {len(issues)} stale assigned good first issues (inactive >= {stale_days}d) to your email.",
            click_url=f"https://github.com/{REPO}/issues?q=is%3Aopen+is%3Aissue+label%3A%22good+first+issue%22+sort%3Aupdated-asc",
        )
        print("[ntfy] Sent stale digest summary push.")


def run_check(state_path: Path, seed_only: bool = False) -> int:
    """Perform one check cycle. Returns count of newly notified issues."""
    state = load_state(state_path)
    seen = set(state["seen_issues"])
    github_token = os.environ.get("GITHUB_TOKEN", "").strip() or None

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    if not state["initialized"] or seed_only:
        seeded_numbers: list[int] = []
        first_etag: str | None = None
        last_rate = {"remaining": "?", "limit": "?"}
        for page in (1, 2):
            issues, page_etag, rate_info = fetch_good_first_issues(
                etag=None,
                github_token=github_token,
                per_page=100,
                page=page,
            )
            last_rate = rate_info
            if page == 1:
                first_etag = page_etag
            if not issues:
                break
            seeded_numbers.extend(issue["number"] for issue in issues)
            if len(issues) < 100:
                break
        seen.update(seeded_numbers)
        state["seen_issues"] = sorted(seen)[-1000:]
        state["etag"] = first_etag
        state["initialized"] = True
        save_state(state_path, state)
        print(
            f"[{now}] Seeded {len(seeded_numbers)} existing open 'good first issue' issues "
            f"(rate remaining: {last_rate['remaining']}/{last_rate['limit']})."
        )
        return 0

    issues, new_etag, rate_info = fetch_good_first_issues(
        etag=state.get("etag"),
        github_token=github_token,
    )

    if issues is None:
        print(f"[{now}] 304 Not Modified (rate remaining: {rate_info['remaining']}/{rate_info['limit']})")
        return 0

    candidates = [issue for issue in issues if issue["number"] not in seen]
    new_issues: list[dict] = []
    skipped_old: list[int] = []
    for issue in candidates:
        if was_label_added_recently(issue["number"], github_token=github_token):
            new_issues.append(issue)
        else:
            skipped_old.append(issue["number"])

    if skipped_old:
        print(f"[{now}] Ignored {len(skipped_old)} older bumped issue(s): {skipped_old}")
        seen.update(skipped_old)

    if new_issues:
        # Notify oldest-first among the new batch so they arrive in chronological order
        new_issues.reverse()
        print(f"[{now}] Found {len(new_issues)} newly labeled 'good first issue'(s)!")
        notify_new_issues(new_issues)
        seen.update(issue["number"] for issue in new_issues)
    else:
        print(f"[{now}] Checked {len(issues)} issues, no new ones (rate remaining: {rate_info['remaining']}/{rate_info['limit']}).")

    state["seen_issues"] = sorted(seen)[-1000:]
    state["etag"] = new_etag
    state["initialized"] = True
    save_state(state_path, state)
    return len(new_issues)


def run_stale_digest(state_path: Path, stale_days: int = 14, limit: int = 25) -> int:
    """Send a daily batched digest of stale assigned `good first issue`s."""
    state = load_state(state_path)
    digested = set(state.get("stale_digested", []))
    github_token = os.environ.get("GITHUB_TOKEN", "").strip() or None
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    stale_issues = fetch_stale_assigned_issues(stale_days=stale_days, github_token=github_token)
    if not stale_issues:
        print(f"[{now}] No stale assigned 'good first issue's (>= {stale_days}d) found.")
        return 0

    batch = [issue for issue in stale_issues if issue["number"] not in digested][:limit]
    if not batch:
        # All stale issues have been shown in prior digests; start a fresh cycle
        digested.clear()
        batch = stale_issues[:limit]

    notify_stale_digest(batch, stale_days=stale_days)
    digested.update(issue["number"] for issue in batch)
    state["stale_digested"] = sorted(digested)[-1000:]
    save_state(state_path, state)
    print(f"[{now}] Sent stale digest with {len(batch)} issues.")
    return len(batch)


def send_test_notification() -> None:
    """Send a test notification to verify Email and/or ntfy configuration."""
    sent_any = False
    if os.environ.get("SMTP_USER", "").strip() and os.environ.get("SMTP_PASSWORD", "").strip():
        send_email(
            subject="[LLVM Good First Issue] Test Notification",
            text_body="Your LLVM Good First Issue notifier is configured and working!",
        )
        print("[test] Email sent successfully.")
        sent_any = True
    if os.environ.get("NTFY_TOPIC", "").strip():
        send_ntfy(
            title="LLVM Notifier Test",
            message="Your LLVM Good First Issue iPhone push notifier is working!",
            click_url=f"https://github.com/{REPO}/issues?q=is%3Aopen+is%3Aissue+label%3A%22good+first+issue%22",
        )
        print("[test] ntfy push notification sent successfully.")
        sent_any = True
    if not sent_any:
        print("No notification channel configured. Set SMTP_USER/SMTP_PASSWORD or NTFY_TOPIC in .env.", file=sys.stderr)
        sys.exit(1)


def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(description="Notify on new LLVM 'good first issue' GitHub issues.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run a single check and exit.")
    mode.add_argument("--watch", action="store_true", help="Poll continuously (default).")
    mode.add_argument("--seed", action="store_true", help="Seed state.json with current issues without notifying.")
    mode.add_argument("--stale-digest", action="store_true", help="Send a batched digest of stale assigned issues.")
    mode.add_argument("--test", action="store_true", help="Send a test notification and exit.")
    parser.add_argument("--interval", type=int, default=int(os.environ.get("POLL_INTERVAL_SECONDS", "60")), help="Polling interval in seconds for --watch (default: 60).")
    parser.add_argument("--stale-days", type=int, default=14, help="Minimum days of inactivity for --stale-digest (default: 14).")
    parser.add_argument("--limit", type=int, default=25, help="Max issues per --stale-digest email (default: 25).")
    parser.add_argument("--state-file", type=Path, default=DEFAULT_STATE_FILE, help="Path to state.json.")
    args = parser.parse_args()

    if args.test:
        send_test_notification()
        return

    if args.seed:
        run_check(args.state_file, seed_only=True)
        return

    if args.stale_digest:
        run_stale_digest(args.state_file, stale_days=args.stale_days, limit=args.limit)
        return

    if args.once:
        run_check(args.state_file, seed_only=False)
        return

    # Default: --watch mode
    interval = max(15, args.interval)
    print(f"Watching {REPO} for '{LABEL}' every {interval}s (state: {args.state_file})...")
    while True:
        try:
            run_check(args.state_file, seed_only=False)
        except KeyboardInterrupt:
            print("\nStopped.")
            break
        except Exception as exc:
            print(f"[error] {exc}", file=sys.stderr)
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\nStopped.")
            break


if __name__ == "__main__":
    main()
