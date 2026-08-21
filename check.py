#!/usr/bin/env python3
"""Clash Royale Freebie Notifier.

Checks official Supercell news, RoyaleAPI news, and r/ClashRoyale for major
free rewards (free heroes, evolutions, Pass Royale, Slash Royale, ...) and
sends a Discord webhook message when something looks worth reinstalling for.

Runs once per day from GitHub Actions. No database, no state, no AI.
Intentionally biased toward false positives over missed giveaways.
"""

import os
import re
import sys
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree

import requests
from bs4 import BeautifulSoup


MAX_AGE_HOURS = 36
REQUEST_TIMEOUT_SECS = 20
MAX_NOTIFICATIONS = 10
MAX_ITEMS_PER_SOURCE = 50

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 cr-freebie-notifier/1.0"
)

REDDIT_JSON_URL = "https://www.reddit.com/r/ClashRoyale/new.json?limit=50"
REDDIT_RSS_URL = "https://www.reddit.com/r/ClashRoyale/new/.rss?limit=50"
SUPERCELL_BLOG_URL = "https://supercell.com/en/games/clashroyale/blog/"
ROYALEAPI_NEWS_URL = "https://royaleapi.com/news"
ROYALEAPI_BLOG_URL = "https://royaleapi.com/blog"

DISCORD_WEBHOOK_ENV_VAR = "DISCORD_WEBHOOK_URL"


PHRASE_RULES = [
    (r"\bfree\s+heroe?s?\b", "free hero"),
    (r"\bfree\s+evolutions?\b", "free evolution"),
    (r"\bfree\s+evos?\b", "free evo"),
    (r"\bfull\s+evolutions?\b", "full evolution"),
    (r"\bfull\s+evos?\b", "full evo"),
    (r"\bevolutions?\s+shards?\b", "evolution shards"),
    (r"\bevos?\s+shards?\b", "evo shards"),
    (r"\bhero\s+coins?\b", "hero coins"),
    (r"\bfree\s+pass\b", "free pass"),
    (r"\bpass\s+royale\b", "pass royale"),
    (r"\bslash\s+royale\b", "slash royale"),
]

COMBO_RULES = [
    (r"\bfree\b", r"\bheroe?s?\b", "free + hero"),
    (r"\bfree\b", r"\bevos?\b|\bevolutions?\b", "free + evo"),
    (r"\bevents?\b", r"\bhero\s+coins?\b", "event + hero coins"),
    (r"\bevents?\b", r"\b(?:evos?|evolutions?)\s+shards?\b", "event + evo shards"),
]

PHRASE_RULES = [(re.compile(pattern), label) for pattern, label in PHRASE_RULES]
COMBO_RULES = [(re.compile(a), re.compile(b), label) for a, b, label in COMBO_RULES]


def make_item(source, title, description, url, published_at):
    return {
        "source": source,
        "title": (title or "").strip(),
        "description": (description or "").strip(),
        "url": (url or "").strip(),
        "published_at": published_at,
    }


def http_get(url):
    try:
        response = requests.get(
            url, timeout=REQUEST_TIMEOUT_SECS, headers={"User-Agent": USER_AGENT}
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"request failed: {exc}") from exc
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code} from {url}")
    return response


def html_to_text(html):
    if not html:
        return ""
    try:
        return BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    except Exception:
        return ""


def parse_iso_datetime(text):
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_rfc822_datetime(text):
    if not text:
        return None
    try:
        parsed = parsedate_to_datetime(text)
        return parsed if parsed else None
    except (TypeError, ValueError):
        return None


def fetch_supercell():
    response = http_get(SUPERCELL_BLOG_URL)
    soup = BeautifulSoup(response.text, "html.parser")
    links = soup.find_all("a", href=re.compile(r"^/en/games/clashroyale/blog/.+"))
    links = [
        a for a in links
        if a.get("href") and not re.search(r"/page/\d+", a["href"])
    ]
    if not links:
        raise RuntimeError("no blog article links found (layout changed?)")

    items = []
    seen = set()
    for link in links:
        href = link["href"]
        if href in seen:
            continue
        seen.add(href)
        title = link.get_text(" ", strip=True)
        published = None
        container = link.find_parent(attrs={"data-test-class": "archived-article"})
        if container:
            date_el = container.find(attrs={"data-test-id": "publish-date-text"})
            if date_el:
                published = parse_supercell_date(date_el.get_text(" ", strip=True))
        items.append(make_item(
            "supercell", title, "", "https://supercell.com" + href, published
        ))
    return items[:MAX_ITEMS_PER_SOURCE]


def parse_supercell_date(text):
    text = (text or "").strip()
    for fmt in ("%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def fetch_royaleapi():
    items = []
    errors = []
    for url in (ROYALEAPI_NEWS_URL, ROYALEAPI_BLOG_URL):
        try:
            items.extend(fetch_royaleapi_page(url))
        except Exception as exc:
            errors.append(f"{url}: {exc}")
    if not items and errors:
        raise RuntimeError("; ".join(errors))
    return items[:MAX_ITEMS_PER_SOURCE]


def fetch_royaleapi_page(url):
    response = http_get(url)
    soup = BeautifulSoup(response.text, "html.parser")
    links = soup.find_all(
        "a", href=re.compile(r"^/(blog|news)/[^/]+/?$")
    )
    if not links:
        raise RuntimeError("no article links found (blocked or layout changed?)")

    items = []
    seen = set()
    for link in links:
        href = link["href"]
        if href in seen:
            continue
        seen.add(href)
        title = link.get_text(" ", strip=True)
        published = None
        container = (
            link.find_parent("article")
            or link.find_parent("li")
            or link.find_parent("div")
        )
        if container:
            published = parse_royaleapi_date(container.get_text(" ", strip=True))
        items.append(make_item(
            "royaleapi", title, "", "https://royaleapi.com" + href, published
        ))
    return items


ROYALEAPI_DATE_RE = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October"
    r"|November|December)\s+\d{1,2},\s+\d{4}\b"
)


def parse_royaleapi_date(text):
    match = ROYALEAPI_DATE_RE.search(text or "")
    if not match:
        return None
    try:
        return datetime.strptime(
            match.group(0), "%B %d, %Y"
        ).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def fetch_reddit():
    try:
        items = fetch_reddit_json()
    except Exception as exc:
        print(f"[reddit] JSON endpoint failed ({exc}); trying RSS fallback")
        items = fetch_reddit_rss()
    return items[:MAX_ITEMS_PER_SOURCE]


def fetch_reddit_json():
    response = http_get(REDDIT_JSON_URL)
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError(f"invalid JSON: {exc}") from exc
    children = data.get("data", {}).get("children", [])
    if not children:
        raise RuntimeError("empty JSON response")

    items = []
    for child in children:
        post = child.get("data", {})
        published = None
        created = post.get("created_utc")
        try:
            if created:
                published = datetime.fromtimestamp(created, tz=timezone.utc)
        except (TypeError, ValueError, OSError):
            published = None
        permalink = post.get("permalink", "")
        items.append(make_item(
            "reddit",
            post.get("title", ""),
            post.get("selftext", ""),
            "https://www.reddit.com" + permalink if permalink else "",
            published,
        ))
    return items


ATOM_NS = "{http://www.w3.org/2005/Atom}"


def fetch_reddit_rss():
    response = http_get(REDDIT_RSS_URL)
    try:
        root = ElementTree.fromstring(response.content)
    except ElementTree.ParseError as exc:
        raise RuntimeError(f"invalid XML feed: {exc}") from exc
    entries = root.findall(f"{ATOM_NS}entry")
    if not entries:
        raise RuntimeError("no entries in RSS feed")

    items = []
    for entry in entries:
        title = entry.findtext(f"{ATOM_NS}title") or ""
        link_el = entry.find(f"{ATOM_NS}link")
        url = link_el.get("href", "") if link_el is not None else ""
        published = parse_iso_datetime(
            entry.findtext(f"{ATOM_NS}published")
            or entry.findtext(f"{ATOM_NS}updated")
        )
        content_html = entry.findtext(f"{ATOM_NS}content") or ""
        description = html_to_text(content_html)[:500]
        items.append(make_item("reddit", title, description, url, published))
    return items


def fetch_sources():
    sources = [
        ("Supercell", fetch_supercell),
        ("RoyaleAPI", fetch_royaleapi),
        ("Reddit", fetch_reddit),
    ]
    all_items = []
    failed = []
    for name, fetch in sources:
        try:
            items = fetch()
            print(f"[source] {name}: OK ({len(items)} items fetched)")
            all_items.extend(items)
        except Exception as exc:
            failed.append(name)
            print(f"SOURCE ERROR: {name}")
            print(f"Reason: {exc}")
    return all_items, failed


def normalize_items(raw_items):
    items = []
    seen = set()
    for raw in raw_items:
        item = make_item(
            raw.get("source"),
            raw.get("title"),
            raw.get("description"),
            raw.get("url"),
            raw.get("published_at"),
        )
        if not item["title"] or not item["url"]:
            continue
        key = (item["source"], item["url"])
        if key in seen:
            continue
        seen.add(key)
        items.append(item)
    return items


def filter_recent(items, now=None):
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=MAX_AGE_HOURS)
    recent = []
    for item in items:
        published = item["published_at"]
        if published is None:
            recent.append(item)
        elif published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
            item["published_at"] = published
            if published >= cutoff:
                recent.append(item)
        elif published >= cutoff:
            recent.append(item)
    return recent


def is_big_freebie(item):
    text = f"{item['title']} {item['description']}".lower()
    reasons = []
    for pattern, label in PHRASE_RULES:
        if pattern.search(text) and label not in reasons:
            reasons.append(label)
    for pattern_a, pattern_b, label in COMBO_RULES:
        if (
            pattern_a.search(text)
            and pattern_b.search(text)
            and label not in reasons
        ):
            reasons.append(label)
    return bool(reasons), reasons


def format_age(published_at, now=None):
    if published_at is None:
        return "unknown"
    delta = (now or datetime.now(timezone.utc)) - published_at
    hours = max(0, round(delta.total_seconds() / 3600))
    return f"{hours}h"


def log_decision(item, reasons, notify):
    print("-" * 50)
    print(f"SOURCE: {item['source']}")
    print(f"TITLE: {item['title']}")
    if item["description"]:
        snippet = item["description"][:200]
        suffix = "..." if len(item["description"]) > 200 else ""
        print(f"DESCRIPTION: {snippet}{suffix}")
    print(f"AGE: {format_age(item['published_at'])}")
    print()
    print("MATCHES:")
    if reasons:
        for reason in reasons:
            print(f"- {reason}")
    else:
        print("- none")
    print()
    print(f"DECISION: {'NOTIFY' if notify else 'IGNORE'}")


def build_discord_message(item, reasons):
    lines = [
        "🚨 CLASH ROYALE — WORTH CHECKING",
        "",
        "Possible major free reward detected.",
        "",
        "Reward:",
        item["title"],
    ]
    if item["description"]:
        snippet = item["description"][:400]
        suffix = "..." if len(item["description"]) > 400 else ""
        lines += ["", f"{snippet}{suffix}"]
    lines += ["", "Triggered by:"]
    lines += [f"✓ {reason}" for reason in reasons]
    lines += ["", "Source:", item["source"], "", "Link:", item["url"]]
    return "\n".join(lines)


def notify_discord(matches):
    webhook_url = os.environ.get(DISCORD_WEBHOOK_ENV_VAR, "").strip()
    if not webhook_url:
        print(
            f"[discord] {DISCORD_WEBHOOK_ENV_VAR} is not set - skipping send. "
            f"Message(s) that would have been delivered:"
        )
        for item, reasons in matches:
            print(build_discord_message(item, reasons))
            print()
        return True

    all_sent = True
    for item, reasons in matches[:MAX_NOTIFICATIONS]:
        payload = {"content": build_discord_message(item, reasons)}
        try:
            response = requests.post(
                webhook_url, json=payload, timeout=REQUEST_TIMEOUT_SECS
            )
            if response.status_code // 100 != 2:
                all_sent = False
                print(
                    f"[discord] FAILED (HTTP {response.status_code}): "
                    f"{response.text[:200]}"
                )
            else:
                print(f"[discord] sent: {item['title']}")
        except requests.RequestException as exc:
            all_sent = False
            print(f"[discord] FAILED: {exc}")
    if len(matches) > MAX_NOTIFICATIONS:
        print(
            f"[discord] capped at {MAX_NOTIFICATIONS} messages; "
            f"{len(matches) - MAX_NOTIFICATIONS} match(es) not sent"
        )
    return all_sent


def run_test_notification():
    print("=== TEST MODE: sending a sample notification ===")
    item = make_item(
        "reddit",
        "[TEST] Free Evo available from new event",
        "Test message from the CR Freebie Notifier - if you see this, "
        "Discord delivery works.",
        "https://www.reddit.com/r/ClashRoyale/",
        datetime.now(timezone.utc),
    )
    _, reasons = is_big_freebie(item)
    if not notify_discord([(item, reasons)]):
        return 1
    return 0


def main():
    test_mode = "--test" in sys.argv or os.environ.get(
        "TEST_MODE", ""
    ).strip().lower() in ("1", "true", "yes")
    if test_mode:
        return run_test_notification()

    print(
        f"=== Clash Royale freebie check — "
        f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} ==="
    )
    raw_items, failed_sources = fetch_sources()
    if len(failed_sources) == 3:
        print("ALL sources failed - nothing to check.")
        return 1

    items = normalize_items(raw_items)
    recent = filter_recent(items)
    print(
        f"[main] {len(items)} unique item(s), "
        f"{len(recent)} within the last {MAX_AGE_HOURS}h"
    )

    matches = []
    for item in recent:
        notify, reasons = is_big_freebie(item)
        log_decision(item, reasons, notify)
        if notify:
            matches.append((item, reasons))

    print("-" * 50)
    if not matches:
        print("No major freebies detected. Exiting.")
        return 0

    print(f"{len(matches)} item(s) worth checking.")
    if not notify_discord(matches):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
