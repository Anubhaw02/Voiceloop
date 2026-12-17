"""Public, read-only discovery. Leads never enter the drafting or LLM inputs."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from html import unescape

import feedparser
import httpx

from .safety import scan_untrusted_text


def clean(value):
    return " ".join(unescape(str(value or "")).split())


def work(url, title, *, role="", name="", context="", date="", event=False):
    return {"url": url, "title": clean(title)[:220], "role": role, "name": clean(name)[:90],
            "context": clean(context)[:140], "date": date, "event": event}


def business_cases(get):
    rows = get("https://www.zoho.com/books/customers/json/customertestimonial.json").json()["customerTestimonials"]
    for row in rows:
        path = row.get("caseStudyUrl") or ""
        if "in" not in (row.get("edition") or []) or not re.fullmatch(r"/(?:in/)?books/case-study/[\w-]+\.html", path):
            continue
        title = clean(row.get("customerDesignation"))
        if re.search(r"founder|owner|proprietor|managing partner", title, re.I):
            role = "owner"
        elif re.search(r"director|president|chief|CEO|CFO", title, re.I):
            role = "leader"
        else:
            continue
        name = clean(row.get("owner")).split(" and ")[0]
        if len(name.split()) < 2:
            continue
        yield work("https://www.zoho.com" + path, row["description"], name=name, role=role,
                   context=f"{title}, {row['companyName']} · Vendor case study")


def venture(get):
    feed = feedparser.parse(get("https://blume.vc/commentaries/feed.xml").content)
    if not feed.entries:
        raise ValueError("Missing venture feed")
    for entry in feed.entries[:24]:
        if not entry.link.startswith("https://blume.vc/commentaries/") or not entry.get("published_parsed"):
            continue
        author = entry.get("author", "")
        if "editorial team" in author.lower():
            author = ""
        day = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc).isoformat()
        yield work(entry.link, entry.title, name=author, role="leader", date=day,
                   context="Blume commentary · Author, verify current role")


def launches(get):
    hits = get("https://hn.algolia.com/api/v1/search_by_date?tags=show_hn&query=invoice"
               "&restrictSearchableAttributes=title&hitsPerPage=20").json()["hits"]
    for hit in hits:
        key = str(hit.get("objectID"))
        title = hit.get("title") or ""
        if key.isdigit() and re.search(r"\b(invoic\w*|billing)\b", title, re.I):
            # A launch by itself does not verify company ownership.
            text = hit.get("story_text") or ""
            role = "founder" if (re.search(r"\bi(?:'m| am) (?:the |a )?(?:co-?)?founder\b", text, re.I)
                                 and re.search(r"\b(ai|llm)\b", title + " " + text, re.I)) else "builder"
            yield work("https://news.ycombinator.com/item?id=" + key, title, role=role, name=hit["author"],
                       context="Show HN · Launch author, verify role", date=hit["created_at"])


def issues(get):
    rows = get("https://api.github.com/repos/docling-project/docling/issues?state=open&per_page=40").json()
    for row in rows:
        if "pull_request" in row or (row.get("user") or {}).get("type") != "User":
            continue
        yield work(f"https://github.com/docling-project/docling/issues/{int(row['number'])}", row["title"],
                   name=row["user"]["login"], role="builder", context="Docling · Issue reporter",
                   date=row["created_at"])


def chamber(get):
    page = get("https://www.phdcci.in/upcoming-events/").text
    cards = re.findall(r'href="(https://www\.phdcci\.in/events/[\w/-]+)">([^<]+)</a>.{0,600}?'
                       r'fa-map-marker[^>]*></i>([^<]*)</p>.{0,120}?fa-calendar[^>]*></i>[^<]*?'
                       r'(\d\d-\d\d-\d{4})', page, re.S)
    if not cards:
        raise ValueError("Could not read chamber listings")
    for link, title, place, date in cards:
        if re.search("delhi|noida|gurgaon|gurugram|faridabad|ghaziabad|online|virtual", place, re.I):
            yield work(link, title, context="PHDCCI · " + clean(place), event=True,
                       date=datetime.strptime(date, "%d-%m-%Y").date().isoformat())


def gdg(get):
    page = get("https://gdg.community.dev/gdg-cloud-new-delhi/").text
    script = re.search(r'<script [^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not script:
        raise ValueError("Missing GDG listings")
    data = json.loads(script[1])["props"]["pageProps"]["prerenderData"]
    for event in data["upcomingEvents"]["results"]:
        if event["url"].startswith("https://gdg.community.dev/events/"):
            yield work(event["url"], event["title"], context="GDG Cloud New Delhi", event=True,
                       date=event["start_date"])


FEEDS = {fn.__name__: fn for fn in (business_cases, venture, launches, issues, chamber, gdg)}


def current(row, now):
    if not row["date"]:
        return not row["event"]
    try:
        date = datetime.fromisoformat(row["date"])
        if date.tzinfo is None:
            # Date-only listings are not advertised once their day has begun.
            date = date.replace(tzinfo=now.tzinfo)
        if row["event"]:
            return now < date <= now + timedelta(days=90)
        return now - timedelta(days=120) <= date <= now
    except (ValueError, TypeError):
        return False


def scan(db, config, now, errors):
    counts = {}
    with httpx.Client(timeout=12, headers={"User-Agent": "FrontierBrandAgent/1.0"}) as client:
        def get(url):
            return client.get(url).raise_for_status()

        for key in config["sources"]:
            try:
                rows = [row for row in FEEDS[key](get) if row["title"] and current(row, now)
                        and not scan_untrusted_text(row["title"], row["name"], row["context"])]
            except (ValueError, AttributeError, KeyError, TypeError, httpx.HTTPError) as exc:
                errors.append(f"Discovery: {key} unavailable ({type(exc).__name__}); check last successful scan.")
                continue
            db.log_event("field_scan", "source", key, {"rows": rows[:60]})
            counts[key] = min(len(rows), 60)
    return counts
