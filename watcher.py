#!/usr/bin/env python3
"""VTU Internyet Watcher: alerts via Telegram and/or Gmail when Free/Stipend internships open.

Uses the full URL slug as the unique ID (because multiple internships share the same
company ID prefix like 332- or 506-) and walks up to the full card container.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import smtplib
import sys
import time
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv()

BASE_URL = "https://vtu.internyet.in"
DEFAULT_LIST_URL = f"{BASE_URL}/internships"

STATE_FILE = Path(os.getenv("STATE_FILE", "seen.json"))
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS", "").strip()
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
ALERT_EMAIL_TO = os.getenv("ALERT_EMAIL_TO", "").strip() or GMAIL_ADDRESS

CHECK_INTERVAL_SECONDS = int(os.getenv("CHECK_INTERVAL_SECONDS", "180"))
MAX_PAGES = int(os.getenv("MAX_PAGES", "10"))
REQUEST_TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "30"))
USE_PLAYWRIGHT = os.getenv("USE_PLAYWRIGHT", "auto").strip().lower()  # auto | true | false

ALLOWED_TYPES = {
    x.strip().lower()
    for x in os.getenv("ALLOWED_TYPES", "free,stipend").split(",")
    if x.strip()
}
LOCATION_KEYWORDS = [
    x.strip().lower()
    for x in os.getenv("LOCATION_KEYWORDS", "bengaluru,bangalore,remote,hybrid").split(",")
    if x.strip()
]
DOMAIN_KEYWORDS = [
    x.strip().lower()
    for x in os.getenv("DOMAIN_KEYWORDS", "").split(",")
    if x.strip()
]
NOTIFY_ON_SCRUTINY = os.getenv("NOTIFY_ON_SCRUTINY", "false").lower() in ("1", "true", "yes")
INCLUDE_UNSPECIFIED_LOCATION = os.getenv("INCLUDE_UNSPECIFIED_LOCATION", "true").lower() in (
    "1",
    "true",
    "yes",
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("internyet-watcher")


def escape_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def strip_html(html_text: str) -> str:
    soup = BeautifulSoup(html_text, "html.parser")
    for a in soup.find_all("a", href=True):
        a.replace_with(f"{a.get_text(strip=True)}: {a['href']}")
    return soup.get_text("\n")


def send_telegram(message_html: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        log.info("Telegram not configured; skipping Telegram alert.")
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message_html,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    try:
        resp = requests.post(url, json=payload, timeout=15)
        if resp.status_code != 200:
            log.error("Telegram API error %s: %s", resp.status_code, resp.text)
            return False
        log.info("Telegram alert sent.")
        return True
    except requests.RequestException as exc:
        log.error("Telegram request failed: %s", exc)
        return False


def send_gmail(subject: str, message_html: str) -> bool:
    if not GMAIL_ADDRESS or not GMAIL_APP_PASSWORD or not ALERT_EMAIL_TO:
        log.info("Gmail not configured; skipping email alert.")
        return False

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = GMAIL_ADDRESS
    msg["To"] = ALERT_EMAIL_TO

    plain_body = strip_html(message_html)
    html_body = (
        '<div style="font-family:Arial,sans-serif;line-height:1.5;color:#222;">'
        + message_html.replace("\n", "<br>")
        + "</div>"
    )
    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    recipients = [addr.strip() for addr in ALERT_EMAIL_TO.split(",") if addr.strip()]
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as server:
            server.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
            server.sendmail(GMAIL_ADDRESS, recipients, msg.as_string())
        log.info("Gmail alert sent to %s.", ", ".join(recipients))
        return True
    except (smtplib.SMTPException, OSError) as exc:
        log.error("Gmail send failed: %s", exc)
        return False


def send_notifications(subject: str, message_html: str) -> None:
    tg_ok = send_telegram(message_html)
    em_ok = send_gmail(subject, message_html)
    if not tg_ok and not em_ok:
        log.warning("No notification channel succeeded. Message was:\n%s", strip_html(message_html))


def load_state() -> Dict[str, dict]:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        log.warning("Could not read %s (%s). Starting fresh.", STATE_FILE, exc)
        return {}


def save_state(state: Dict[str, dict]) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def extract_field(text: str, label: str) -> str:
    pattern = rf"{re.escape(label)}\s*:?\s*([^\n]+)"
    match = re.search(pattern, text, flags=re.IGNORECASE)
    return match.group(1).strip() if match else ""


def title_from_slug(slug: str) -> str:
    cleaned = re.sub(r"^\d+-", "", slug)
    cleaned = cleaned.replace("-+-", " + ").replace("-", " ")
    return re.sub(r"\s+", " ", cleaned).strip().title()


def detect_status(text: str) -> str:
    lower = text.lower()
    if any(
        phrase in lower
        for phrase in ("under scrutiny", "scrutiny", "pending approval", "awaiting approval")
    ):
        return "scrutiny"
    if any(
        phrase in lower
        for phrase in (
            "closed or removed",
            "not available",
            "maximum application",
            "max application",
            "applications closed",
            "application closed",
            "applications full",
            "no longer accepting",
        )
    ):
        return "closed"
    if "apply now" in lower:
        return "open"
    return "unknown"


def detect_type(lines: List[str], full_text: str) -> str:
    for ln in lines[:6]:
        tok = ln.strip().lower()
        if tok == "stipend":
            return "Stipend"
        if tok == "free":
            return "Free"
        if tok == "paid":
            return "Paid"

    lower = full_text.lower()
    if re.search(r"\bfees?\s*:?\s*₹?\s*[1-9]", lower) or "internship type: paid" in lower:
        return "Paid"
    if re.search(r"\bstipend\s*:?\s*₹?\s*[1-9]", lower) or "internship type: stipend" in lower:
        return "Stipend"
    if "internship type: free" in lower:
        return "Free"
    if re.search(r"\bstipend\b", lower) and not re.search(r"\bno stipend\b", lower):
        return "Stipend"
    if re.search(r"\bfree\b", lower):
        return "Free"
    if re.search(r"\bpaid\b", lower):
        return "Paid"
    return "Unknown"


def unique_internship_slugs(node) -> set:
    slugs = set()
    for a in node.select('a[href*="/internships/"]'):
        h = (a.get("href") or "").split("?")[0].split("#")[0].rstrip("/")
        m = re.search(r"/internships/([^/]+)$", h)
        if m:
            slugs.add(m.group(1))
    return slugs


def find_card_container(anchor):
    best = anchor
    current_slugs = unique_internship_slugs(anchor)
    node = anchor
    for _ in range(7):
        parent = getattr(node, "parent", None)
        if parent is None:
            break
        parent_slugs = unique_internship_slugs(parent)
        if len(parent_slugs) > max(1, len(current_slugs)):
            break
        text_len = len(parent.get_text(" ", strip=True))
        if text_len > 3500:
            break
        best = parent
        node = parent
    return best


def parse_listing_page(html: str) -> Dict[str, dict]:
    soup = BeautifulSoup(html, "html.parser")
    items: Dict[str, dict] = {}

    for link in soup.select('a[href*="/internships/"]'):
        href = (link.get("href") or "").strip()
        if not href or href.rstrip("/").endswith("/internships"):
            continue
        clean_href = href.split("?")[0].split("#")[0].rstrip("/")
        match = re.search(r"/internships/(\d+-[^/]+|\d+)$", clean_href)
        if not match:
            continue

        item_id = match.group(1)
        full_url = urljoin(BASE_URL, clean_href)
        card = find_card_container(link)
        raw_lines = [ln.strip() for ln in card.get_text("\n", strip=True).splitlines() if ln.strip()]
        card_text = "\n".join(raw_lines)

        title = ""
        heading = card.select_one("h1, h2, h3, h4, h5")
        if heading:
            title = heading.get_text(" ", strip=True)
        if not title:
            link_text = link.get_text(" ", strip=True)
            bad_prefix = (
                "internship location:",
                "work mode:",
                "duration:",
                "apply now",
                "view details",
                "read more",
            )
            if link_text and len(link_text) <= 140 and not link_text.lower().startswith(bad_prefix):
                title = link_text
        if not title:
            for ln in raw_lines[:6]:
                low = ln.lower()
                if low not in ("free", "paid", "stipend", "under scrutiny") and not low.startswith(("at ", "internship location:")):
                    title = ln
                    break
        if not title:
            title = title_from_slug(item_id)

        company = ""
        comp_match = re.search(r"^at\s+([^\n]+)", card_text, flags=re.IGNORECASE | re.MULTILINE)
        if comp_match:
            company = comp_match.group(1).strip()

        deadline = ""
        dl_match = re.search(r"Apply by\s+(\d{4}-\d{2}-\d{2})", card_text, flags=re.IGNORECASE)
        if dl_match:
            deadline = dl_match.group(1)

        stipend_or_fee = extract_field(card_text, "Stipend") or extract_field(card_text, "Fees")
        location = extract_field(card_text, "Internship Location")
        mode = extract_field(card_text, "Work mode")
        duration = extract_field(card_text, "Duration")
        item_type = detect_type(raw_lines, card_text)
        status = detect_status(card_text)

        existing = items.get(item_id)
        if existing and existing.get("status") == "open" and status != "open":
            continue

        items[item_id] = {
            "id": item_id,
            "title": title[:140],
            "company": company[:100],
            "type": item_type,
            "status": status,
            "location": location,
            "mode": mode,
            "duration": duration,
            "stipend_or_fee": stipend_or_fee,
            "deadline": deadline,
            "url": full_url,
            "raw_snippet": " ".join(raw_lines)[:500],
        }

    return items


def fetch_with_requests(session: requests.Session) -> Dict[str, dict]:
    all_items: Dict[str, dict] = {}
    for page in range(1, MAX_PAGES + 1):
        url = DEFAULT_LIST_URL if page == 1 else f"{DEFAULT_LIST_URL}?page={page}"
        try:
            resp = session.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
            log.info("requests GET %s -> HTTP %s (%d bytes)", url, resp.status_code, len(resp.text))
            if resp.status_code != 200:
                break
        except requests.RequestException as exc:
            log.warning("requests failed for %s: %s", url, exc)
            break

        page_items = parse_listing_page(resp.text)
        if page == 1 and not page_items:
            soup = BeautifulSoup(resp.text, "html.parser")
            title_text = soup.title.get_text(strip=True) if soup.title else "(no title)"
            sample_text = soup.get_text(" ", strip=True)[:240]
            log.warning("requests found 0 cards. Title=%r | Sample=%r", title_text, sample_text)
            break

        new_on_page = {k: v for k, v in page_items.items() if k not in all_items}
        all_items.update(page_items)
        log.info("requests page %d: %d cards (%d new)", page, len(page_items), len(new_on_page))
        if page > 1 and not new_on_page:
            break
        time.sleep(0.8)

    return all_items


def scroll_to_load_all(page, max_scrolls: int = 8) -> None:
    prev_count = 0
    for _ in range(max_scrolls):
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(1200)
        count = page.locator('a[href*="/internships/"]').count()
        if count <= prev_count:
            break
        prev_count = count


def fetch_with_playwright() -> Dict[str, dict]:
    try:
        from playwright.sync_api import sync_playwright, TimeoutError as PwTimeout
    except ImportError:
        log.error("Playwright is not installed. Run: pip install playwright && playwright install chromium")
        return {}

    all_items: Dict[str, dict] = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=HEADERS["User-Agent"],
            locale="en-US",
            viewport={"width": 1366, "height": 900},
        )
        page = context.new_page()

        try:
            log.info("Playwright opening %s ...", DEFAULT_LIST_URL)
            page.goto(DEFAULT_LIST_URL, wait_until="networkidle", timeout=REQUEST_TIMEOUT * 1000)
        except PwTimeout:
            log.warning("networkidle timed out; continuing with rendered DOM...")
        except Exception as exc:
            log.error("Playwright navigation failed: %s", exc)
            browser.close()
            return {}

        try:
            page.wait_for_selector('a[href*="/internships/"]', timeout=12000)
        except PwTimeout:
            pass

        for page_num in range(1, MAX_PAGES + 1):
            scroll_to_load_all(page)
            html = page.content()
            page_items = parse_listing_page(html)

            if page_num == 1 and not page_items:
                title = page.title()
                body_sample = page.inner_text("body")[:300].replace("\n", " ")
                link_count = page.locator("a").count()
                log.warning(
                    "Playwright found 0 /internships/ links. Title=%r | total_links=%d | Body=%r",
                    title,
                    link_count,
                    body_sample,
                )
                break

            new_on_page = {k: v for k, v in page_items.items() if k not in all_items}
            all_items.update(page_items)
            log.info("Playwright page %d: %d cards (%d new)", page_num, len(page_items), len(new_on_page))

            if page_num > 1 and not new_on_page:
                break

            next_btn = page.locator('a[rel="next"], button:has-text("Next"), a:has-text("Next")').first
            try:
                if next_btn.count() > 0 and next_btn.is_visible() and next_btn.is_enabled():
                    next_btn.click(timeout=5000)
                    page.wait_for_timeout(2000)
                else:
                    break
            except Exception:
                break

        browser.close()

    return all_items


def fetch_all_listings(session: requests.Session) -> Dict[str, dict]:
    if USE_PLAYWRIGHT == "true":
        return fetch_with_playwright()
    if USE_PLAYWRIGHT == "false":
        return fetch_with_requests(session)

    items = fetch_with_requests(session)
    if items:
        return items
    log.info("Falling back to Playwright Chromium...")
    return fetch_with_playwright()


def matches_filters(item: dict) -> bool:
    item_type = item.get("type", "Unknown").lower()
    if ALLOWED_TYPES and item_type not in ALLOWED_TYPES:
        return False

    haystack = " ".join(
        [
            item.get("title", ""),
            item.get("company", ""),
            item.get("location", ""),
            item.get("mode", ""),
            item.get("raw_snippet", ""),
        ]
    ).lower()

    if LOCATION_KEYWORDS:
        loc_text = f"{item.get('location', '')} {item.get('mode', '')}".lower()
        unspecified = "not specified" in loc_text or not loc_text.strip()
        if not any(kw in loc_text or kw in haystack for kw in LOCATION_KEYWORDS):
            if not (INCLUDE_UNSPECIFIED_LOCATION and unspecified):
                return False

    if DOMAIN_KEYWORDS and not any(kw in haystack for kw in DOMAIN_KEYWORDS):
        return False

    return True


def format_alert(item: dict, reason: str) -> tuple[str, str]:
    tag = escape_html(item.get("type", "Unknown"))
    raw_title = item.get("title", "Untitled Role")
    title = escape_html(raw_title)
    company = escape_html(item.get("company") or "Unknown Company")
    location = escape_html(item.get("location") or "Not specified")
    mode = escape_html(item.get("mode") or "Not specified")
    duration = escape_html(item.get("duration") or "N/A")
    deadline = escape_html(item.get("deadline") or "N/A")
    amount = escape_html(item.get("stipend_or_fee") or "None")
    url = item.get("url", DEFAULT_LIST_URL)

    subject = f"[VTU Internyet] {reason}: {raw_title} ({item.get('type', 'Unknown')})"
    body = (
        f"<b>{escape_html(reason)}</b>\n"
        f"<b>{title}</b>\n"
        f"Company: {company}\n"
        f"Type: <b>{tag}</b>"
        + (f" ({amount})" if amount and amount != "None" else "")
        + f"\nMode: {mode} | Location: {location}\n"
        f"Duration: {duration} | Deadline: {deadline}\n"
        f'<a href="{url}">Apply Now on VTU Internyet</a>'
    )
    return subject, body


def run_check(session: requests.Session, notify_initial: bool = False) -> None:
    state = load_state()
    first_run = len(state) == 0

    current = fetch_all_listings(session)
    if not current:
        log.warning("Fetched 0 listings; keeping previous state untouched.")
        return

    alerts: List[tuple[str, str]] = []
    for item_id, item in current.items():
        prev = state.get(item_id)
        if not matches_filters(item):
            state[item_id] = item
            continue

        if first_run:
            state[item_id] = item
            continue

        if prev is None:
            if item["status"] == "open":
                alerts.append(format_alert(item, "NEW INTERNSHIP OPEN"))
            elif item["status"] == "scrutiny" and NOTIFY_ON_SCRUTINY:
                alerts.append(format_alert(item, "NEW UNDER SCRUTINY"))
        else:
            prev_status = prev.get("status", "unknown")
            curr_status = item["status"]
            if prev_status in ("scrutiny", "closed", "unknown") and curr_status == "open":
                alerts.append(format_alert(item, "NOW OPEN (WAS UNDER SCRUTINY / CLOSED)"))

        state[item_id] = item

    save_state(state)

    if first_run:
        open_matches = sum(1 for v in current.values() if matches_filters(v) and v["status"] == "open")
        scrutiny_matches = sum(1 for v in current.values() if matches_filters(v) and v["status"] == "scrutiny")
        msg = (
            f"<b>VTU Internyet Watcher Started</b>\n"
            f"Tracking {len(current)} listings ({open_matches} matching open, "
            f"{scrutiny_matches} under scrutiny).\n"
            f"Filters: types={', '.join(sorted(ALLOWED_TYPES)) or 'all'} | "
            f"locations={', '.join(LOCATION_KEYWORDS) or 'all'}"
        )
        log.info(strip_html(msg))
        if notify_initial:
            send_notifications("[VTU Internyet] Watcher Started", msg)
        return

    if alerts:
        log.info("Sending %d alert(s)...", len(alerts))
        for subject, body in alerts:
            send_notifications(subject, body)
            time.sleep(0.5)
    else:
        log.info("No new matching internships or scrutiny->open changes.")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Monitor VTU Internyet for Free/Stipend openings.")
    parser.add_argument("--once", action="store_true", help="Run a single check and exit.")
    parser.add_argument("--test-telegram", action="store_true", help="Send a test Telegram message.")
    parser.add_argument("--test-email", action="store_true", help="Send a test Gmail alert.")
    parser.add_argument("--test-all", action="store_true", help="Test all configured channels.")
    args = parser.parse_args(argv)

    if args.test_telegram:
        return 0 if send_telegram("<b>VTU Internyet Watcher</b> test alert is working!") else 1
    if args.test_email:
        return 0 if send_gmail("[VTU Internyet] Test Alert", "<b>VTU Internyet Watcher</b> Gmail alert is working!") else 1
    if args.test_all:
        tg_ok = send_telegram("<b>VTU Internyet Watcher</b> test alert is working!")
        em_ok = send_gmail("[VTU Internyet] Test Alert", "<b>VTU Internyet Watcher</b> Gmail alert is working!")
        return 0 if (tg_ok or em_ok) else 1

    session = requests.Session()
    if args.once:
        run_check(session, notify_initial=True)
        return 0

    log.info("Starting continuous watcher (every %ds)...", CHECK_INTERVAL_SECONDS)
    run_check(session, notify_initial=True)
    while True:
        time.sleep(CHECK_INTERVAL_SECONDS)
        try:
            run_check(session, notify_initial=False)
        except Exception as exc:
            log.exception("Unexpected error during check: %s", exc)


if __name__ == "__main__":
    sys.exit(main())
