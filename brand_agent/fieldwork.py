"""Relationship-first workspace. Discovery is a hypothesis, not permission to publish."""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from .editorial import original_link, source_key
from .radar import current, work
from .workspace import week_start


ROLES = {"owner": "Business owner", "leader": "Investor / industry leader",
         "founder": "AI founder", "builder": "Engineer / researcher"}
STAGES = {"observed": "Observed", "interaction": "Meaningful interaction",
          "conversation": "Two-way conversation", "meeting": "Meeting held",
          "ongoing": "Ongoing relationship", "collaboration": "Collaboration", "dismissed": "Set aside"}

# Bounded project designs. No claim of an unsolved problem until an operator confirms it.
TRACKS = {
    "collections": dict(
        terms=r"reconcil\w*|receivables?|payment (?:tracking|reminders?|matching)|unpaid invoices?|overdue invoice\w*|bank statements?|cfo stack",
        title="Which payments still need matching by hand?",
        question="After your current software matches payments, what was the last exception someone had to resolve?",
        build="Payment exception inbox",
        experiment="Match partial and combined payments to synthetic invoices. Flag ambiguous cases with reasons. Never move money.",
        baseline="Exact reference and amount match",
        measure="Minutes to review, incorrect matches and unresolved payments",
        offer="A small test file with split payments and duplicate references."),
    "procurement": dict(
        terms=r"rfqs?|tenders?|procurement|purchase orders?|vendor onboarding|supplier quotes?|quote-to-cash",
        title="Where do supplier quotes go wrong?",
        question="Which missing detail on the last quote forced a call back to the supplier?",
        build="Supplier quote comparison sheet",
        experiment="Compare three synthetic RFQs and responses. Highlight missing units, freight and exclusions, citing the page. Keep award decisions manual.",
        baseline="Manual spreadsheet comparison",
        measure="Missed exclusions, false alarms and minutes per quote",
        offer="An RFQ checklist with examples of mismatched units and missing freight."),
    "invoices": dict(
        terms=r"invoices?|invoicing|billing|table extraction|multi.page tables?|document (?:parsing|extraction)|ocr|line items?",
        title="When does invoice entry need a second check?",
        question="Which vendor format last forced your team to retype a line item, and what did it cost to check?",
        build="Invoice discrepancy checker",
        experiment="Extract quantities and totals from synthetic PDFs. Recompute totals and flag unreadable lines for review. Do not write to a ledger.",
        baseline="Rule-based PDF extraction and arithmetic checks",
        measure="Wrong totals accepted, review time and processing cost per invoice",
        offer="A synthetic invoice pack with page breaks and inconsistent totals."),
    "support": dict(
        terms=r"customer (?:support|service)|contact cent(?:er|re)s?|support tickets?|ticket routing|support escalation",
        title="Which customer requests get handed off twice?",
        question="What was missing from the last ticket a teammate sent back?",
        build="Support handoff checker",
        experiment="Test whether a missing-context checklist reduces rerouting on synthetic tickets. Do not send customer replies.",
        baseline="Keyword routing",
        measure="Wrong routes, repeat handoffs and minutes until acceptance",
        offer="A handoff checklist and a handful of ambiguous example tickets."),
    "retrieval": dict(
        terms=r"document (?:retrieval|search)|pdfs? for scalable search|retrieval.augmented generation|rag pipelines?|multi.hop retrieval",
        title="When do people have to reopen the source PDF?",
        question="Which answer did you last have to check against a table, appendix or footnote?",
        build="Page-level evidence finder",
        experiment="Index public manuals. Return the page and matching lines, or abstain when the evidence is missing.",
        baseline="Keyword search in the same PDFs",
        measure="Time to verify an answer, wrong pages and unanswered questions",
        offer="A small set of questions with verified page references and missing answers."),
    "agent_checks": dict(
        terms=r"agent evaluation|evaluating (?:ai |llm |data )?agents?|testing (?:ai |llm |data )?agents?|data agents?",
        title="How do you catch a plausible but wrong business report?",
        question="What mistake did a reviewer catch in the last generated report, and how did they check it?",
        build="Report regression checker",
        experiment="Use a synthetic sales table to test a reporting agent on duplicate orders, refunds and missing dates. Compare answers with reference SQL.",
        baseline="Manual review of the same reports",
        measure="Wrong totals caught, false alarms and review time",
        offer="A synthetic sales table and expected totals for a few tricky cases."),
}
STEPS = ["Ask two operators for a recent example. Stop if the issue no longer exists.",
         "Define the manual baseline and label a small synthetic test set.",
         "Build one Python prototype. Log failures, time and cost against the baseline.",
         "Show a side-by-side result to an operator. Record objections and decide whether to continue."]

PROCOL = "https://blume.vc/commentaries/how-procol-took-procurement-from-whatsapp-to-ai-agents"
STARTERS = [
    work("https://www.zoho.com/in/books/case-study/whomely-case-study.html",
         "Keeping track of receivables on bulk food orders in Noida", role="owner", name="Nikhil Sinha",
         context="Co-founder, Whomely · Vendor case study"),
    work(PROCOL, "Backing a procurement platform after a first enterprise deployment",
         role="leader", name="Karthik Reddy", context="Blume Ventures · Investor interview"),
    work(PROCOL, "Moving supplier quotes out of WhatsApp", role="founder", name="Gaurav Baheti",
         context="Procol · Founder interview"),
    work("https://github.com/docling-project/docling/issues/2976", "Multi-page tables in Docling",
         context="Public issue · Verify current status"),
]


def match(text):
    return next((k for k, spec in TRACKS.items() if re.search(r"\b(?:" + spec["terms"] + r")\b", text, re.I)), "")


def identity(name, url):
    return hashlib.sha256((name.casefold() + "|" + source_key(url)).encode()).hexdigest()[:18]


def rank(topic, rows, contacts, projects, now):
    domains = {urlsplit(r["url"]).hostname for r in rows}
    owners = {r["name"] for r in rows if r["role"] == "owner"}
    engaged = [c for c in contacts if c["topic"] == topic and
               c["stage"] in {"conversation", "meeting", "ongoing", "collaboration"}]
    owner_feedback = any(c["role"] == "owner" for c in engaged)
    recent = (now - timedelta(days=30)).date().isoformat()
    scoped = any(r["source"] in {"issues", "research"} for r in rows)
    # Multiple launch pages do not independently validate a customer need.
    diversity = min(15, len(domains) * 5)
    if len(domains) > 1 and scoped and owner_feedback:
        diversity = 25
    points = {
        "Source diversity": diversity,
        "Operator signal": 20 if owner_feedback else 10 if owners else 0,
        "Engineering fit": 15 if scoped else 10,
        "Relationships": 15 if engaged else 10 if owners else 5 if any(r["name"] for r in rows) else 0,
        "Testability": 10 if scoped or owners else 5,
        "New to your lab": 0 if any(p["topic"] == topic for p in projects) else 10,
        "Recent": 5 if any(r["date"][:10] >= recent for r in rows) else 0,
    }
    score = sum(points.values())
    band = "Priority interview" if score >= 85 else "Investigate" if score >= 70 else "Monitor" if score >= 50 else "Archive"
    return dict(topic=topic, **TRACKS[topic], points=points, score=score, band=band,
                sources=rows, conversations=len(engaged))


def field_board(db, config, now):
    today = now.date()
    entries = db.field_records("field_contact")
    contacts = list({c["id"]: c for c in reversed(entries)}.values())
    projects = db.field_records("field_project", latest_only=True)
    active = next((p for p in projects if p["status"] == "active"), None)
    if active:
        active["week"] = min(4, 1 + (today - datetime.fromisoformat(active["start"]).date()).days // 7)
    scans = db.field_records("field_scan", latest_only=True)
    signals = [dict(s, source="starter") for s in STARTERS]
    for scan in scans:
        if now - datetime.fromisoformat(scan["at"]) <= timedelta(days=7):
            signals.extend(dict(r, source=scan["id"]) for r in scan["rows"] if current(r, now))
    cutoff = (today - timedelta(days=60)).isoformat()
    for item in db.list_items(limit=200, published_since=cutoff, minimum_score=25):
        if original_link(item):
            author = item.authors[0] if item.authors and item.source_type in {"preprint", "scholarly_index", "journal"} else ""
            signals.append(dict(work(item.url, item.title, name=author, role="builder", date=item.published_at,
                                     context=item.source_name + " · Research, verify results"), source="research"))

    by_topic = defaultdict(list)
    people, events, seen = {}, [], set()
    avoid = {c["name"].casefold() for c in contacts}
    for row in signals:
        topic = match(row["title"])
        if row["event"]:
            if topic or re.search(r"\b(ai|aimanthan|gemini|industry|msme|sme|manufactur\w*|finance|founder\w*)\b",
                                  row["title"], re.I):
                events.append(dict(row, topic=topic))
            continue
        if not topic:
            continue
        key = source_key(row["url"])
        if key not in seen:
            by_topic[topic].append(row)
            seen.add(key)
        name = row["name"].casefold()
        if name and name not in avoid and name not in people:
            people[name] = dict(row, topic=topic, id=identity(name, row["url"]), stage="discovered")

    opportunities = sorted([rank(k, rows, contacts, projects, now) for k, rows in by_topic.items()],
                           key=lambda o: -o["score"])
    order = [o["topic"] for o in opportunities]
    priority = config.get("priority", list(ROLES))
    def weight(person):
        return (priority.index(person["role"]) if person["role"] in priority else len(priority),
                person["topic"] != (active or {}).get("topic"), order.index(person["topic"]),
                person["source"] != "starter", identity(str(week_start(now).date()), person["url"]))
    handled = {c["id"] for c in entries if c.get("shortlisted")
               and datetime.fromisoformat(c["at"]) >= week_start(now)}
    slots = max(0, min(5, config.get("weekly_people", 5)) - len(handled))
    leads = sorted(people.values(), key=weight)[:slots]
    for person in leads:
        spec = TRACKS[person["topic"]]
        person["ask"] = {
            "owner": spec["question"],
            "leader": f"Which of these would you check before backing a wider rollout: {spec['measure'].lower()}?",
            "founder": f"For a tool like a {spec['build'].lower()}, which integration took longer than expected?",
            "builder": f"What example would you use to stress-test this baseline: {spec['baseline'].lower()}?",
        }[person["role"]]
    tracked = sorted([c for c in contacts if c["stage"] != "dismissed"], key=lambda c: c["due"] or "9999")
    due = [c for c in tracked if c["due"] and c["due"] <= today.isoformat()]
    events.sort(key=lambda r: (not r["topic"], r["source"] != "chamber", r["date"]))

    history = defaultdict(list)
    outcomes = defaultdict(set)
    for entry in entries:
        history[entry["id"]].append(entry)
        if (today - datetime.fromisoformat(entry["at"]).astimezone(now.tzinfo).date()).days < 30:
            outcomes[entry["stage"]].add(entry["id"])
    metrics = {STAGES[k]: len(outcomes[k]) for k in ("interaction", "conversation", "meeting", "collaboration")}
    metrics["Projects completed"] = sum(p["status"] == "completed" and
        (today - datetime.fromisoformat(p["at"]).astimezone(now.tzinfo).date()).days < 30 for p in projects)
    return dict(contacts=tracked, leads=leads, due=due, opportunities=opportunities, active=active,
                projects=projects, steps=STEPS, history=history, roles=ROLES, stages=STAGES,
                metrics=metrics, events=events[:6], scans=scans, tracks=TRACKS, today=today.isoformat(),
                archived=[c for c in contacts if c["stage"] == "dismissed"])
