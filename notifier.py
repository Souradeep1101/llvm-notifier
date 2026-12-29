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
    """Load persisted state (seen issue numbers and last ETag)."""
    if not state_path.exists():
        return {"seen_issues": [], "etag": None, "initialized": False}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return {
            "seen_issues": list(data.get("seen_issues", [])),
            "etag": data.get("etag"),
            "initialized": bool(data.get("initialized", False)),
        }
    except (json.JSONDecodeError, OSError):
        return {"seen_issues": [], "etag": None, "initialized": False}


def save_state(state_path: Path, state: dict) -> None:
    """Persist state to disk."""
    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def fetch_good_first_issues(
    etag: str | None = None,
    github_token: str | None = None,
    per_page: int = 50,
) -> tuple[list[dict] | None, str | None, dict[str, str]]:
    """Fetch open `good first issue` issues sorted by most recently updated.

    Returns (issues_or_none_if_304, new_etag, rate_limit_info).
    """
    query = urllib.parse.urlencode(
        {
            "labels": LABEL,
            "state": "open",
            "sort": "updated",
            "direction": "desc",
            "per_page": str(per_page),
        }
    )
    url = f"https://api.github.com/repos/{REPO}/issues?{query}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "llvm-good-first-issue-notifier/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    if etag:
        headers["If-None-Match"] = etag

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


def run_check(state_path: Path, seed_only: bool = False) -> int:
    """Perform one check cycle. Returns count of newly notified issues."""
    state = load_state(state_path)
    seen = set(state["seen_issues"])
    github_token = os.environ.get("GITHUB_TOKEN", "").strip() or None

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    issues, new_etag, rate_info = fetch_good_first_issues(
        etag=None if seed_only else state.get("etag"),
        github_token=github_token,
    )

    if issues is None:
        print(f"[{now}] 304 Not Modified (rate remaining: {rate_info['remaining']}/{rate_info['limit']})")
        return 0

    current_numbers = [issue["number"] for issue in issues]
    if not state["initialized"] or seed_only:
        seen.update(current_numbers)
        state["seen_issues"] = sorted(seen)[-500:]
        state["etag"] = new_etag
        state["initialized"] = True
        save_state(state_path, state)
        print(
            f"[{now}] Seeded {len(current_numbers)} existing open 'good first issue' issues "
            f"(rate remaining: {rate_info['remaining']}/{rate_info['limit']})."
        )
        return 0

    new_issues = [issue for issue in issues if issue["number"] not in seen]
    if new_issues:
        # Notify oldest-first among the new batch so they arrive in chronological order
        new_issues.reverse()
        print(f"[{now}] Found {len(new_issues)} new 'good first issue'(s)!")
        notify_new_issues(new_issues)
        seen.update(issue["number"] for issue in new_issues)
    else:
        print(f"[{now}] Checked {len(issues)} issues, no new ones (rate remaining: {rate_info['remaining']}/{rate_info['limit']}).")

    state["seen_issues"] = sorted(seen)[-500:]
    state["etag"] = new_etag
    state["initialized"] = True
    save_state(state_path, state)
    return len(new_issues)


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
    mode.add_argument("--test", action="store_true", help="Send a test notification and exit.")
    parser.add_argument("--interval", type=int, default=int(os.environ.get("POLL_INTERVAL_SECONDS", "60")), help="Polling interval in seconds for --watch (default: 60).")
    parser.add_argument("--state-file", type=Path, default=DEFAULT_STATE_FILE, help="Path to state.json.")
    args = parser.parse_args()

    if args.test:
        send_test_notification()
        return

    if args.seed:
        run_check(args.state_file, seed_only=True)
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
