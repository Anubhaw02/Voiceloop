"""Offline editorial acceptance tests. No personal accounts, models or production data."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
import os

import pytest
from fastapi.testclient import TestClient

from brand_agent import pipeline
from brand_agent.db import Database
from brand_agent.ai_research import ai_drafts
from brand_agent.editorial import editorial_week, independent_candidates, review_story, same_story
from brand_agent.llm import LLMRouter
from brand_agent.models import ContentDraft, ResearchItem, utc_now
from brand_agent.research import build_brief
from brand_agent.sources import DiscoveryResult
from brand_agent.web import create_app
from tests.test_ai_research import FakeClient, _settings


METHOD = "The claims team measured review time and missed clauses in real tenders before and after rollout."
QUOTE = "Review time fell by 18% against manual review while missed clauses remained unchanged."
DOC = METHOD + " " + QUOTE
FIELD = dict(verdict="recommend", scope="field_result", quote=QUOTE, measurement="field_deployment",
             method_quote=METHOD, why_now="A field evaluation now includes missed clauses.",
             finding="Review time fell by 18%.", comparison="Manual review in the same team.",
             reader="procurement leads", decision="Test assisted review against human-only review.",
             limitation="One team; no evidence about other buyers.")


def paper(key="tender", title="Reviewing tenders with assistance", **kwargs):
    return ResearchItem(id=key, title=title, url="https://example.org/studies/" + key, abstract=DOC,
                        source_name="Field research", source_type="journal", content_hash=key,
                        published_at=utc_now(), **kwargs)


def assess(data, peers=(), label="full_text"):
    return review_story(LLMRouter([FakeClient([data])]), paper(), DOC, label, peers, [])


@pytest.mark.parametrize(("patch", "label"), [
    ({"quote": "This was never measured in the published study."}, "full_text"),
    ({"measurement": "lab_benchmark"}, "full_text"), ({"reader": ""}, "full_text"),
    ({"scope": "industry_trend"}, "full_text"), ({}, "abstract_only"),
    ({"finding": "It was 83% faster."}, "full_text"), ({"method_quote": QUOTE}, "full_text"),
])
def test_weak_or_unverifiable_story_is_held(patch, label):
    assert assess({**FIELD, **patch}, label=label)["verdict"] == "watch"


def test_original_studies_not_republication_and_independent_data():
    item = paper(authors=["First Author"])
    peer_quote = "Surveyed firms report less time spent reviewing tenders than in the prior wave."
    peer = replace(paper("survey", "Survey of tender review time"), authors=["Other Author"], abstract=peer_quote)
    duplicate = replace(peer, id="reprint", url=item.url)
    same_team = replace(peer, id="same_team", authors=item.authors)
    candidates = independent_candidates(item, [peer, duplicate, same_team])
    assert candidates == [peer]
    result = {**FIELD, "scope": "industry_trend", "peer_id": peer.id, "peer_quote": peer_quote,
              "independent_data": True, "independence": "Independent firm panel versus the original procurement pilot."}
    assert assess(result, candidates)["peer_url"] == peer.url
    assert assess({**result, "independent_data": False}, candidates)["verdict"] == "watch"
    assert assess({**result, "peer_quote": QUOTE}, candidates)["verdict"] == "watch"
    assert same_story("New title", "https://arxiv.org/html/2611.00001v2", "Other title", "https://doi.org/10.48550/arXiv.2611.00001")


def setup_run(tmp_path, monkeypatch, answers):
    settings = _settings(tmp_path)
    settings.raw["research"].update(editorial={"enabled": True, "weekly_story_limit": 2})
    item = paper()
    monkeypatch.setattr(pipeline, "build_sources", lambda *a: [])
    monkeypatch.setattr(pipeline, "discover_all", lambda sources: DiscoveryResult(items=[item]))
    monkeypatch.setattr(pipeline, "score_item", lambda *a: (80, {}))
    monkeypatch.setattr(pipeline, "fetch_full_text", lambda *a, **k: (DOC, "full_text"))
    monkeypatch.setattr(pipeline, "build_router", lambda *a: LLMRouter([FakeClient(answers)]) if answers else None)
    return settings, pipeline.ResearchPipeline(settings, Database(settings.database_path))


@pytest.mark.parametrize("answers", [[], [{"ratings": []}, {"verdict": "watch", "reason": "Lab benchmark only."}],
                                    [{"ratings": []}, {"verdict": "skip", "reason": "Undated press release."}]])
def test_daily_research_without_filler(tmp_path, monkeypatch, answers):
    settings, runner = setup_run(tmp_path, monkeypatch, answers)
    report = runner.run()
    assert report.status == "completed" and report.new_items == 1 and report.drafts == report.briefs == 0
    assert runner.database.editorial_stories() == []
    page = TestClient(create_app(settings)).get("/").text
    assert report.editorial_outcome in page and "No recommendation yet this week" in page
    if answers:
        assert answers[1]["reason"] in page


def test_two_platforms_one_recommendation_and_exact_approval(tmp_path, monkeypatch):
    brief = dict.fromkeys(("problem", "contribution", "evidence", "limitations", "cloud_implications",
                           "industry_implications"), "Real tender review pilot with a measured baseline.")
    brief["claims"] = [{"claim": "Measurement design", "quote": METHOD}, {"claim": "Measured change", "quote": QUOTE}]
    draft = {"linkedin": "Tender reviewers may benefit from assistance.\n\n" + DOC + " "
             "This is a field result from one team, not an industry trend. "
             "For a procurement lead, a small pilot could compare human review with assisted review. "
             "I would measure both review time and missed clauses, since a faster review is of little use "
             "if it lets a costly omission through.",
             "x": "One tender review team measured faster reviews without more missed clauses. Test both in a pilot."}
    settings, runner = setup_run(tmp_path, monkeypatch, [{"ratings": []}, FIELD, brief, draft,
                                                         {"linkedin": True, "x": True}])
    report = runner.run()
    assert report.status == "completed" and report.drafts_by_platform == {"linkedin": 1, "x": 1}
    story, = runner.database.editorial_stories()
    assert len(story["drafts"]) == 2
    client = TestClient(create_app(settings))
    assert FIELD["why_now"] in client.get("/").text
    review = client.get("/drafts/" + story["drafts"]["linkedin"]).text
    assert FIELD["limitation"] in review and METHOD in review and "Approve exact text" in review
    assert all(d.status == "pending_approval" for d in runner.database.list_drafts())
    assert runner.run().drafts == 0


def test_final_copy_check_can_veto_draft_even_after_source_passed():
    item = paper()
    router = LLMRouter([FakeClient([{"x": "Every procurement team now uses AI to review all its tenders with no quality concerns."},
                                    {"x": False}])])
    drafts = ai_drafts(router, item, build_brief(item), [], {}, DOC, platforms=["x"], editorial=FIELD)
    assert router.calls == 2 and not drafts.bodies


def test_demo_preview_stays_read_only(tmp_path, monkeypatch):
    settings, runner = setup_run(tmp_path, monkeypatch, [{"ratings": []}, {"verdict": "watch", "reason": "Only a demo."}])
    runner.database.upsert_item(replace(paper(), score=87))
    out = runner.ai_preview()
    assert out["ok"] and out["drafts"] == {} and out["editorial"]["verdict"] == "watch"
    assert not runner.database.list_drafts() and not runner.database.recent_runs()


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_concurrent_writers_cannot_overspend_week(tmp_path, backend):
    if backend == "postgres":
        port = os.getenv("EDITORIAL_TEST_PG_PORT")
        if not port:
            pytest.skip("Optional disposable loopback Postgres is not configured")
        db = Database(f"postgresql://postgres:local-qa-only@127.0.0.1:{int(port)}/editorial_test")
    else:
        db = Database(tmp_path / "quota.db")
    db.initialize()
    assert not db.recent_coverage(), "Use a fresh disposable test database"
    entries = []
    for key in ("Reading insurance forms", "Retention in contact centers", "Tenders and missed clauses"):
        item = paper(key.split()[0], key)
        db.upsert_item(item)
        brief = build_brief(item)
        db.save_brief(brief)
        versions = [ContentDraft(id=item.id + p, brief_id=brief.id, platform=p, title=key,
                                 body="Exact text", rationale="Evidence") for p in ("linkedin", "x")]
        entries.append((item, FIELD, versions))
    def queue(args):
        return db.queue_editorial_story(*args, zone="Asia/Kolkata", weekly_limit=2, pending_limit=10)
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert sorted(len(v) for v in pool.map(queue, entries)) == [0, 2, 2]
    assert len(db.editorial_stories(limit=10)) == 2
    for draft in db.list_drafts():
        db.set_draft_status(draft.id, "rejected")
    assert all(queue(args) == [] for args in entries)
    # 18:30 UTC Sunday is already a new editorial week in India.
    assert editorial_week("Asia/Kolkata", datetime(2026, 12, 6, 18, 30, tzinfo=timezone.utc)).startswith("2026-12-06T18:30")
    assert editorial_week("Asia/Kolkata", datetime(2026, 12, 6, 18, 29, tzinfo=timezone.utc)).startswith("2026-11-29T18:30")
