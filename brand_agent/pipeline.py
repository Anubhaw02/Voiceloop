from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .ai_research import DraftResult, ai_brief, ai_drafts, judge_items
from .config import Settings
from .db import Database
from .drafting import build_draft, choose_provider, create_draft
from .editorial import editorial_week, independent_candidates, original_link, review_story, same_story
from .fulltext import fetch_full_text
from .llm import LLMError, LLMRouter, build_router
from .x_client import x_include_link
from .models import ResearchItem
from .radar import scan
from .project_agent import refresh_projects
from .research import build_brief, build_mission, extract_claims
from .scoring import classify_industry, classify_topic, score_item
from .safety import scan_untrusted_text
from .sources import build_sources, discover_all


LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class PipelineReport:
    run_id: str
    status: str
    discovered: int = 0
    new_items: int = 0
    briefs: int = 0
    drafts: int = 0
    ai_providers: list[str] = field(default_factory=list)
    ai_calls: int = 0
    ai_judged: int = 0
    ai_briefs: int = 0
    ai_drafts: int = 0
    ai_skipped: int = 0
    errors: list[str] = field(default_factory=list)
    drafts_by_platform: dict[str, int] = field(default_factory=dict)
    full_queues_at_start: list[str] = field(default_factory=list)
    repeated_results: int = 0
    quarantined_results: int = 0
    already_covered: int = 0
    below_score_threshold: int = 0
    candidates_reviewed: int = 0
    topics_selected: int = 0
    editorial_outcome: str = ""
    editorial_reviews: list[dict] = field(default_factory=list)
    field_sources: dict[str, int] = field(default_factory=dict)
    project_review: dict[str, Any] = field(default_factory=dict)


JUDGE_SHORTLIST = 20


class ResearchPipeline:
    def __init__(self, settings: Settings, database: Database | None = None):
        self.settings = settings
        self.database = database or Database(settings.database_url)
        self.database.initialize()

    def run(self) -> PipelineReport:
        run_id = f"run_{uuid.uuid4().hex[:20]}"
        report = PipelineReport(run_id=run_id, status="running")
        self.database.start_run(run_id)
        try:
            fieldwork = self.settings.raw["research"].get("fieldwork", {})
            if fieldwork.get("enabled"):
                local_now = datetime.now(ZoneInfo(self.settings.raw["app"].get("timezone", "Asia/Kolkata")))
                report.field_sources = scan(self.database, fieldwork, local_now, report.errors)
            sources = build_sources(self.settings.raw["research"], self.settings.project_root)
            discovery = discover_all(sources)
            report.discovered = len(discovery.items)
            report.errors.extend(discovery.errors)

            for item in discovery.items:
                score, breakdown = score_item(item, self.settings.raw["scoring"])
                safety_findings = scan_untrusted_text(item.title, item.abstract)
                if safety_findings:
                    report.quarantined_results += 1
                    score = 0
                    breakdown["safety_quarantine"] = 100.0
                    item.raw["safety_findings"] = [finding.rule for finding in safety_findings]
                    item.status = "quarantined"
                item.score = score
                item.score_breakdown = breakdown
                combined_text = f"{item.title} {item.abstract}".lower()
                item.topic = classify_topic(combined_text)
                item.industry = classify_industry(combined_text)
                is_new = self.database.upsert_item(item)
                if is_new:
                    report.new_items += 1
                else:
                    report.repeated_results += 1
                self.database.update_item_analysis(
                    item.id,
                    score=score,
                    breakdown=breakdown,
                    topic=item.topic,
                    industry=item.industry,
                    status=item.status if safety_findings else "scored",
                )

            # Re-score retained items when ranking rules evolve. This also prevents
            # an old aggregator entry from staying permanently over-ranked.
            for stored_item in self.database.list_items(limit=10_000):
                if stored_item.source_type == "project":
                    continue
                score, breakdown = score_item(stored_item, self.settings.raw["scoring"])
                combined_text = f"{stored_item.title} {stored_item.abstract}".lower()
                safety_findings = scan_untrusted_text(stored_item.title, stored_item.abstract)
                if safety_findings:
                    score = 0
                    breakdown["safety_quarantine"] = 100.0
                elif score < 25:
                    report.below_score_threshold += 1
                if (score == stored_item.score and breakdown == stored_item.score_breakdown
                        and stored_item.topic == classify_topic(combined_text)
                        and stored_item.industry == classify_industry(combined_text)
                        and not safety_findings):
                    continue
                self.database.update_item_analysis(
                    stored_item.id,
                    score=score,
                    breakdown=breakdown,
                    topic=classify_topic(combined_text),
                    industry=classify_industry(combined_text),
                    status="quarantined" if safety_findings else "scored",
                )

            top_limit = int(self.settings.raw["research"].get("top_items_per_run", 5))
            policy = self.settings.raw["research"].get("editorial", {})
            selective = bool(policy.get("enabled"))
            zone = self.settings.raw["app"].get("timezone", "Asia/Kolkata")
            weekly_limit = min(2, max(0, int(policy.get("weekly_story_limit", 2))))
            drafting = self.settings.raw["drafting"]
            platforms = list(dict.fromkeys(drafting.get("platforms", ["linkedin"])))
            pending_limit = int(drafting.get("max_pending_drafts", 10))
            available_platform_slots = {
                platform: max(0, pending_limit - self.database.pending_draft_count(platform))
                for platform in platforms
            }
            report.drafts_by_platform = dict.fromkeys(platforms, 0)
            report.full_queues_at_start = [platform for platform, slots in available_platform_slots.items() if not slots]
            drafted_platforms = self.database.drafted_platforms_by_item()
            candidates = []
            history = self.database.recent_coverage() if selective else []
            cutoff = (datetime.now(timezone.utc) - timedelta(days=int(
                self.settings.raw["research"].get("lookback_days", 45)))).date().isoformat() if selective else ""
            pool = self.database.list_items(limit=250 if selective else 100, minimum_score=0 if selective else 25,
                                            published_since=cutoff)
            comparisons = pool + self.database.list_items(source_type="comparison_report", limit=8) if selective else []
            for item in pool:
                if selective and (
                    item.score < 25 or not original_link(item) or item.id in drafted_platforms or
                    any(same_story(item.title, item.url, row["title"], row["url"]) for row in history)
                ):
                    continue
                uncovered = set(platforms) - drafted_platforms.get(item.id, set())
                if not uncovered:
                    report.already_covered += 1
                elif selective or any(available_platform_slots[platform] > 0 for platform in uncovered):
                    candidates.append(item)
            report.candidates_reviewed = len(candidates)
            # Research has its own budget. A posting pause must not stop evidence review.
            remaining = weekly_limit
            if selective:
                remaining -= len(self.database.editorial_stories(since=editorial_week(zone)))
                # Rotate recently held items behind unassessed leads rather than reading the same
                # four papers twice a day. Later runs can reconsider them with new corroboration.
                seen = set()
                for run in self.database.recent_runs(limit=8):
                    summary = json.loads(run["summary_json"] or "{}")
                    seen.update(r["id"] for r in summary.get("editorial_reviews", [])
                                if r["verdict"] != "ready" or remaining <= 0 or not any(available_platform_slots.values()))
                candidates = [i for i in candidates if i.id not in seen] or candidates
            router = build_router(self.settings.raw) if selective or any(available_platform_slots.values()) else None
            judge_reasons: dict[str, str] = {}
            if router and candidates:
                report.ai_providers = router.names
                candidates, judge_reasons = self._ai_rank(router, candidates, report)

            if selective:
                top_items = candidates[:int(policy.get("review_per_run", 4))] if router else []
                report.editorial_outcome = (
                    "Weekly recommendation limit reached; research continues." if remaining <= 0 else
                    "Approval queues are full." if not any(available_platform_slots.values()) else
                    "No eligible new stories in the research window." if not candidates else
                    "Editorial reviewer unavailable; no fallback drafts." if not router else
                    "Nothing cleared the evidence and drafting checks this run.")
            else:
                top_items = self._select_diverse_items(candidates, top_limit)
            provider = None if selective else choose_provider(self.settings.raw["drafting"])
            ai_only = bool(drafting.get("ai_only", True))
            for item in top_items:
                target_platforms = [
                    platform
                    for platform in platforms
                    if available_platform_slots[platform] > 0
                    and platform not in drafted_platforms.get(item.id, set())
                ]
                if not selective and not target_platforms:
                    continue
                decision = None
                is_new_brief = self.database.get_brief_for_item(item.id) is None
                document, text_source, ai_result = "", "abstract_only", None
                if router:
                    document, text_source = fetch_full_text(
                        item, user_agent=str(self.settings.raw["research"].get("user_agent", "FrontierBrandAgent/0.2"))
                    )
                    if selective:
                        decision = review_story(router, item, document, text_source,
                                                independent_candidates(item, comparisons), history)
                        review = {"id": item.id, "title": item.title, "verdict": decision["verdict"],
                                  "reason": decision.get("reason") or decision["why_now"]}
                        report.editorial_reviews.append(review)
                        if decision["verdict"] != "recommend":
                            continue
                    ai_result = ai_brief(router, item, document, text_source)
                if selective and not ai_result:
                    review.update(verdict="watch", reason="The source brief did not pass quote verification.")
                    continue
                report.topics_selected += 1
                if ai_result:
                    brief, claims = ai_result
                    report.ai_briefs += 1
                else:
                    brief, claims = build_brief(item), extract_claims(item)
                self.database.save_brief(brief)
                for claim in claims:
                    self.database.save_claim(claim)
                self.database.save_mission(build_mission(item, brief))
                if is_new_brief:
                    report.briefs += 1
                if selective and (remaining <= 0 or not target_platforms):
                    review.update(verdict="ready", reason="Evidence brief saved; " + (
                        "weekly limit reached." if remaining <= 0 else "no free draft slots."))
                    continue

                drafted = DraftResult()
                if router and ai_result:
                    drafted = ai_drafts(
                        router,
                        item,
                        brief,
                        claims,
                        self.settings.profile,
                        document,
                        platforms=target_platforms,
                        linkedin_max=int(drafting.get("linkedin_max_characters", 2600)),
                        x_max=int(drafting.get("x_max_characters", 270)),
                        x_include_link=x_include_link(self.settings),
                        editorial=decision,
                    )
                versions = []
                for platform in target_platforms:
                    if platform in drafted.bodies:
                        note = f"Brief from {text_source.replace('_', ' ')}; claims quote-verified; numbers checked against source."
                        if judge_reasons.get(item.id):
                            note += f" AI judge: {judge_reasons[item.id]}"
                        draft = build_draft(
                            item=item,
                            brief=brief,
                            platform=platform,
                            body=drafted.bodies[platform],
                            provider_name=router.last_client_name if router else "ai",
                            note=note,
                        )
                        if drafted.image:  # same doodle/card on LinkedIn and X
                            draft.card_json = json.dumps(drafted.image, ensure_ascii=False)
                        report.ai_drafts += 1
                    elif selective or (router and ai_only):
                        # AI is configured but could not write this one (e.g. Gemini overloaded).
                        # Skip instead of saving a weak template: the topic stays undrafted
                        # and is retried by the next run.
                        report.ai_skipped += 1
                        continue
                    else:
                        draft = create_draft(
                            item=item,
                            brief=brief,
                            platform=platform,
                            provider=provider,
                            profile=self.settings.profile,
                        )
                    if selective:
                        draft.rationale = f'{decision["why_now"]} Reader decision: {decision["decision"]}'
                        versions.append(draft)
                        continue
                    self.database.save_draft(draft)
                    report.drafts += 1
                    report.drafts_by_platform[platform] += 1
                    available_platform_slots[platform] -= 1
                    drafted_platforms.setdefault(item.id, set()).add(platform)
                if selective:
                    queued = self.database.queue_editorial_story(item, decision, versions, zone=zone,
                        weekly_limit=weekly_limit, pending_limit=pending_limit)
                    if not queued:
                        review.update(verdict="watch", reason="No validated draft or no remaining queue slot.")
                        continue
                    remaining -= 1
                    history.insert(0, {"title": item.title, "url": item.url})
                    report.editorial_outcome = "New evidence-backed recommendations are ready for review."
                    report.drafts += len(queued)
                    for platform in queued:
                        report.drafts_by_platform[platform] += 1
                        available_platform_slots[platform] -= 1

            projects = self.settings.raw["research"].get("project_agent", {})
            if projects.get("enabled"):
                try:
                    report.project_review = refresh_projects(self.database, router, projects, report.editorial_reviews)
                except Exception as exc:
                    report.errors.append(f"Project planner unavailable ({type(exc).__name__}); previous ideas retained.")
            if router:
                report.ai_calls = router.calls
                if router.failures:
                    report.errors.append("AI fallback used: " + " | ".join(router.failures[:3])[:600])

            # Older pending drafts created before the mission feature are backfilled.
            for draft in self.database.list_drafts(status="pending_approval", limit=100):
                brief = self.database.get_brief(draft.brief_id)
                if brief:
                    item = self.database.get_item(brief.item_id)
                    if item and item.source_type != "project":
                        self.database.save_mission(build_mission(item, brief))

            report.status = "completed_with_warnings" if report.errors else "completed"
        except Exception as exc:
            LOGGER.exception("Pipeline failed")
            report.errors.append(f"pipeline: {type(exc).__name__}: {exc}")
            report.status = "failed"
        finally:
            self.database.finish_run(
                run_id,
                status=report.status,
                discovered_count=report.discovered,
                new_item_count=report.new_items,
                brief_count=report.briefs,
                draft_count=report.drafts,
                errors=report.errors,
                summary={
                    "drafts_by_platform": report.drafts_by_platform,
                    "full_queues_at_start": report.full_queues_at_start,
                    "repeated_results": report.repeated_results,
                    "quarantined_results": report.quarantined_results,
                    "already_covered": report.already_covered,
                    "below_score_threshold": report.below_score_threshold,
                    "candidates_reviewed": report.candidates_reviewed,
                    "topics_selected": report.topics_selected,
                    "ai_skipped": report.ai_skipped,
                    "editorial_outcome": report.editorial_outcome,
                    "editorial_reviews": report.editorial_reviews,
                    "field_sources": report.field_sources,
                    "project_review": report.project_review,
                },
            )
        return report

    def _ai_rank(
        self,
        router: LLMRouter,
        candidates: list[ResearchItem],
        report: PipelineReport,
    ) -> tuple[list[ResearchItem], dict[str, str]]:
        """Re-ranks the keyword shortlist with the AI judge (35% keywords, 65% AI)."""
        shortlist = candidates[:JUDGE_SHORTLIST]
        try:
            ratings = judge_items(router, shortlist, self.settings.profile)
        except LLMError as exc:
            report.errors.append(f"AI judge unavailable, keyword ranking used: {str(exc)[:300]}")
            return candidates, {}
        reasons: dict[str, str] = {}
        for item in shortlist:
            rating = ratings.get(item.id)
            if not rating:
                continue
            item.score_breakdown["ai_judge"] = rating["score"]
            item.score = round(0.35 * item.score + 0.65 * rating["score"], 1)
            reasons[item.id] = rating["reason"]
            self.database.update_item_analysis(
                item.id,
                score=item.score,
                breakdown=item.score_breakdown,
                topic=item.topic,
                industry=item.industry,
                status="scored",
            )
        report.ai_judged = len(ratings)
        ranked = sorted(shortlist, key=lambda item: item.score, reverse=True)
        return ranked + candidates[JUDGE_SHORTLIST:], reasons

    def ai_preview(self) -> dict[str, Any]:
        """Runs judge -> full-text brief -> drafts on one candidate WITHOUT
        writing anything to the database. Used to verify the AI setup."""
        router = build_router(self.settings.raw)
        if not router:
            return {"ok": False, "error": "No AI provider configured. Set GEMINI_API_KEY."}
        drafted = self.database.drafted_item_ids()
        research = self.settings.raw["research"]
        selective = research.get("editorial", {}).get("enabled", False)
        cutoff = (datetime.now(timezone.utc) - timedelta(days=int(research.get("lookback_days", 45)))).date().isoformat()
        stored = self.database.list_items(limit=250, minimum_score=25, published_since=cutoff if selective else "")
        history = self.database.recent_coverage() if selective else []
        candidates = [item for item in stored if item.id not in drafted and (not selective or (
            original_link(item) and not any(same_story(item.title, item.url, r["title"], r["url"]) for r in history)
        ))][:JUDGE_SHORTLIST]
        if not candidates and selective:
            return {"ok": True, "verdict": "watch", "reason": "No eligible fresh, unrepresented story.", "drafts": {}}
        candidates = candidates or stored[:JUDGE_SHORTLIST]
        if not candidates:
            return {"ok": False, "error": "No research items in the database yet. Run the pipeline first."}
        output: dict[str, Any] = {"providers": router.names}
        try:
            ratings = judge_items(router, candidates, self.settings.profile)
        except LLMError as exc:
            return {"ok": False, **output, "error": f"AI judge failed: {exc}"}
        best = max(candidates, key=lambda item: ratings.get(item.id, {}).get("score", -1))
        document, text_source = fetch_full_text(best)
        output.update(
            judged=len(ratings),
            item={"title": best.title, "url": best.url, "keyword_score": best.score},
            judge=ratings.get(best.id),
            text_source=text_source,
            text_chars=len(document),
        )
        decision = None
        if selective:
            comparisons = stored + self.database.list_items(source_type="comparison_report", limit=8)
            decision = review_story(router, best, document, text_source, independent_candidates(best, comparisons), history)
            output["editorial"] = decision
            if decision["verdict"] != "recommend":
                return {**output, "ok": True, "drafts": {}}
        result = ai_brief(router, best, document, text_source)
        if result:
            brief, claims = result
            output["brief"] = {
                "problem": brief.problem,
                "contribution": brief.contribution,
                "evidence": brief.evidence,
                "limitations": brief.limitations,
            }
            output["verified_claims"] = [claim.claim_text for claim in claims]
            drafted = ai_drafts(
                router,
                best,
                brief,
                claims,
                self.settings.profile,
                document,
                platforms=self.settings.raw["drafting"].get("platforms", ["linkedin"]),
                editorial=decision,
                x_include_link=x_include_link(self.settings),
            )
            output["drafts"] = drafted.bodies
            output["card"] = drafted.card
            output["doodle"] = drafted.doodle
        else:
            output["brief"] = None
        output.update(
            ok=bool(result) and bool(output.get("drafts")),
            model_used=router.last_client_name,
            calls=router.calls,
            failures=router.failures,
        )
        return output

    @staticmethod
    def _select_diverse_items(items, limit: int):
        scholarly_types = {"conference", "journal", "peer_reviewed", "curated_peer_reviewed", "preprint", "scholarly_index"}
        selected = []
        selected_ids: set[str] = set()
        source_counts: dict[str, int] = {}
        topic_counts: dict[str, int] = {}

        def can_add(item) -> bool:
            normalized_title = item.title.lower().replace("�", "'").replace("’", "'")
            if any(
                phrase in normalized_title
                for phrase in ("what's new", "weekly roundup", "monthly roundup", "year in review")
            ):
                return False
            return (
                item.id not in selected_ids
                and source_counts.get(item.source_name, 0) < 2
                and topic_counts.get(item.topic, 0) < 2
            )

        def add(item) -> None:
            selected.append(item)
            selected_ids.add(item.id)
            source_counts[item.source_name] = source_counts.get(item.source_name, 0) + 1
            topic_counts[item.topic] = topic_counts.get(item.topic, 0) + 1

        # A research-led brand needs a scholarly core, not five vendor posts.
        for item in items:
            if len(selected) >= min(4, limit):
                break
            if item.source_type in scholarly_types and can_add(item):
                add(item)

        for item in items:
            if len(selected) >= limit:
                break
            if can_add(item):
                add(item)

        return selected

