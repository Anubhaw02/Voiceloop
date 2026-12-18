from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Mapping

from sqlalchemy import (
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    and_,
    case,
    create_engine,
    desc,
    event,
    func,
    inspect,
    select,
    update,
)
from sqlalchemy.engine import Engine

from .models import Claim, ContentDraft, ResearchBrief, ResearchItem, ResearchMission, utc_now


metadata = MetaData()

research_items = Table(
    "research_items",
    metadata,
    Column("id", String, primary_key=True),
    Column("title", Text, nullable=False),
    Column("abstract", Text, nullable=False),
    Column("url", Text, nullable=False),
    Column("source_name", Text, nullable=False),
    Column("source_type", String, nullable=False),
    Column("publication_status", String, nullable=False),
    Column("published_at", String),
    Column("authors_json", Text, nullable=False),
    Column("raw_json", Text, nullable=False),
    Column("content_hash", String, nullable=False, unique=True),
    Column("score", Float, nullable=False, default=0),
    Column("score_json", Text, nullable=False, default="{}"),
    Column("topic", String, nullable=False, default="unclassified"),
    Column("industry", String, nullable=False, default="cross-industry"),
    Column("status", String, nullable=False, default="discovered"),
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
)
Index("idx_research_score", research_items.c.score)
Index("idx_research_published", research_items.c.published_at)

research_briefs = Table(
    "research_briefs",
    metadata,
    Column("id", String, primary_key=True),
    Column("item_id", String, ForeignKey("research_items.id", ondelete="CASCADE"), nullable=False, unique=True),
    Column("headline", Text, nullable=False),
    Column("problem", Text, nullable=False),
    Column("contribution", Text, nullable=False),
    Column("evidence", Text, nullable=False),
    Column("limitations", Text, nullable=False),
    Column("cloud_implications", Text, nullable=False),
    Column("industry_implications", Text, nullable=False),
    Column("founder_questions_json", Text, nullable=False),
    Column("confidence", Float, nullable=False),
    Column("created_at", String, nullable=False),
)

claims = Table(
    "claims",
    metadata,
    Column("id", String, primary_key=True),
    Column("item_id", String, ForeignKey("research_items.id", ondelete="CASCADE"), nullable=False),
    Column("claim_text", Text, nullable=False),
    Column("source_url", Text, nullable=False),
    Column("confidence", Float, nullable=False),
    Column("verification_status", String, nullable=False),
    Column("created_at", String, nullable=False),
)

drafts = Table(
    "drafts",
    metadata,
    Column("id", String, primary_key=True),
    Column("brief_id", String, ForeignKey("research_briefs.id", ondelete="CASCADE"), nullable=False),
    Column("platform", String, nullable=False),
    Column("title", Text, nullable=False),
    Column("body", Text, nullable=False),
    Column("rationale", Text, nullable=False),
    Column("risk_level", String, nullable=False),
    Column("status", String, nullable=False),
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
    Column("approved_at", String),
    Column("rejected_reason", Text),
    Column("published_at", String),
    Column("external_post_id", Text),
    Column("publish_error", Text),
    Column("card_json", Text),
    UniqueConstraint("brief_id", "platform", name="uq_draft_brief_platform"),
)
Index("idx_drafts_status", drafts.c.status, drafts.c.created_at)

pipeline_runs = Table(
    "pipeline_runs",
    metadata,
    Column("id", String, primary_key=True),
    Column("started_at", String, nullable=False),
    Column("finished_at", String),
    Column("status", String, nullable=False),
    Column("discovered_count", Integer, nullable=False, default=0),
    Column("new_item_count", Integer, nullable=False, default=0),
    Column("brief_count", Integer, nullable=False, default=0),
    Column("draft_count", Integer, nullable=False, default=0),
    Column("errors_json", Text, nullable=False, default="[]"),
)

audit_log = Table(
    "audit_log",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("event_type", String, nullable=False),
    Column("entity_type", String, nullable=False),
    Column("entity_id", String, nullable=False),
    Column("detail_json", Text, nullable=False),
    Column("created_at", String, nullable=False),
)

missions = Table(
    "missions",
    metadata,
    Column("id", String, primary_key=True),
    Column("item_id", String, ForeignKey("research_items.id", ondelete="CASCADE"), nullable=False, unique=True),
    Column("title", Text, nullable=False),
    Column("objective", Text, nullable=False),
    Column("evidence_required", Text, nullable=False),
    Column("status", String, nullable=False),
    Column("reflection", Text, nullable=False, default=""),
    Column("due_at", String),
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
)
Index("idx_missions_status", missions.c.status, missions.c.due_at)

oauth_credentials = Table(
    "oauth_credentials",
    metadata,
    Column("provider", String, primary_key=True),
    Column("subject", String, nullable=False),
    Column("email", String, nullable=False),
    Column("display_name", Text, nullable=False),
    Column("access_token_encrypted", Text, nullable=False),
    Column("expires_at", String, nullable=False),
    Column("scope", Text, nullable=False),
    Column("updated_at", String, nullable=False),
)


class Database:
    """Database boundary supporting local SQLite and hosted PostgreSQL."""

    def __init__(self, path_or_url: Path | str):
        value = str(path_or_url)
        if "://" not in value:
            path = Path(value)
            path.parent.mkdir(parents=True, exist_ok=True)
            self.path: Path | None = path
            self.url = f"sqlite+pysqlite:///{path.as_posix()}"
        else:
            self.path = None
            self.url = value
            if self.url.startswith("postgres://"):
                self.url = "postgresql+psycopg://" + self.url[len("postgres://"):]
            elif self.url.startswith("postgresql://"):
                self.url = "postgresql+psycopg://" + self.url[len("postgresql://"):]
            if self.url.startswith("sqlite") and "///" in self.url:
                sqlite_path = Path(self.url.split("///", 1)[1])
                sqlite_path.parent.mkdir(parents=True, exist_ok=True)
                self.path = sqlite_path

        connect_args = {"check_same_thread": False, "timeout": 30} if self.url.startswith("sqlite") else {}
        self.engine: Engine = create_engine(
            self.url,
            future=True,
            pool_pre_ping=True,
            connect_args=connect_args,
        )
        if self.url.startswith("sqlite"):
            @event.listens_for(self.engine, "connect")
            def configure_sqlite(dbapi_connection, _connection_record):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

    @property
    def backend(self) -> str:
        return self.engine.dialect.name

    def initialize(self) -> None:
        metadata.create_all(self.engine)
        # create_all does not add new columns to an existing laptop-era DB.
        existing = {column["name"] for column in inspect(self.engine).get_columns("drafts")}
        additions = {
            "published_at": "TEXT",
            "external_post_id": "TEXT",
            "publish_error": "TEXT",
            "card_json": "TEXT",
        }
        run_columns = {column["name"] for column in inspect(self.engine).get_columns("pipeline_runs")}
        with self.engine.begin() as connection:
            if self.backend == "sqlite":
                connection.exec_driver_sql("PRAGMA foreign_keys=ON")
                connection.exec_driver_sql("PRAGMA journal_mode=WAL")
            for name, sql_type in additions.items():
                if name not in existing:
                    connection.exec_driver_sql(f"ALTER TABLE drafts ADD COLUMN {name} {sql_type}")

            if "new_item_count" not in run_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE pipeline_runs ADD COLUMN new_item_count INTEGER NOT NULL DEFAULT 0"
                )

    def start_run(self, run_id: str) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                pipeline_runs.insert().values(
                    id=run_id,
                    started_at=utc_now(),
                    status="running",
                    discovered_count=0,
                    new_item_count=0,
                    brief_count=0,
                    draft_count=0,
                    errors_json="[]",
                )
            )

    def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        discovered_count: int,
        new_item_count: int,
        brief_count: int,
        draft_count: int,
        errors: list[str],
        summary: dict[str, Any] | None = None,
    ) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                update(pipeline_runs)
                .where(pipeline_runs.c.id == run_id)
                .values(
                    finished_at=utc_now(),
                    status=status,
                    discovered_count=discovered_count,
                    new_item_count=new_item_count,
                    brief_count=brief_count,
                    draft_count=draft_count,
                    errors_json=json.dumps(errors),
                )
            )
            if summary is not None:
                connection.execute(audit_log.insert().values(
                    event_type="research_run_summary", entity_type="run", entity_id=run_id,
                    detail_json=json.dumps(summary), created_at=utc_now(),
                ))

    def upsert_item(self, item: ResearchItem) -> bool:
        now = utc_now()
        with self.engine.begin() as connection:
            existing = connection.execute(
                select(research_items.c.id).where(research_items.c.content_hash == item.content_hash)
            ).first()
            if existing:
                connection.execute(
                    update(research_items)
                    .where(research_items.c.content_hash == item.content_hash)
                    .values(
                        abstract=item.abstract,
                        url=item.url,
                        source_name=item.source_name,
                        source_type=item.source_type,
                        publication_status=item.publication_status,
                        published_at=item.published_at,
                        authors_json=json.dumps(item.authors),
                        raw_json=json.dumps(item.raw),
                        updated_at=now,
                    )
                )
                return False
            connection.execute(
                research_items.insert().values(
                    id=item.id,
                    title=item.title,
                    abstract=item.abstract,
                    url=item.url,
                    source_name=item.source_name,
                    source_type=item.source_type,
                    publication_status=item.publication_status,
                    published_at=item.published_at,
                    authors_json=json.dumps(item.authors),
                    raw_json=json.dumps(item.raw),
                    content_hash=item.content_hash,
                    score=item.score,
                    score_json=json.dumps(item.score_breakdown),
                    topic=item.topic,
                    industry=item.industry,
                    status=item.status,
                    created_at=now,
                    updated_at=now,
                )
            )
            return True

    def update_item_analysis(
        self,
        item_id: str,
        *,
        score: float,
        breakdown: dict[str, float],
        topic: str,
        industry: str,
        status: str = "scored",
    ) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                update(research_items)
                .where(research_items.c.id == item_id)
                .values(
                    score=score,
                    score_json=json.dumps(breakdown),
                    topic=topic,
                    industry=industry,
                    status=status,
                    updated_at=utc_now(),
                )
            )

    @staticmethod
    def _item_from_row(row: Mapping[str, Any]) -> ResearchItem:
        return ResearchItem(
            id=row["id"],
            title=row["title"],
            abstract=row["abstract"],
            url=row["url"],
            source_name=row["source_name"],
            source_type=row["source_type"],
            publication_status=row["publication_status"],
            published_at=row["published_at"],
            authors=json.loads(row["authors_json"]),
            raw=json.loads(row["raw_json"]),
            content_hash=row["content_hash"],
            score=row["score"],
            score_breakdown=json.loads(row["score_json"]),
            topic=row["topic"],
            industry=row["industry"],
            status=row["status"],
        )

    def get_item(self, item_id: str) -> ResearchItem | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(research_items).where(research_items.c.id == item_id)
            ).mappings().first()
        return self._item_from_row(row) if row else None

    def list_items(
        self,
        *,
        limit: int = 50,
        minimum_score: float = 0,
        include_quarantined: bool = False,
        query: str = "",
        topic: str = "",
        source_type: str = "",
        newest: bool = False,
        offset: int = 0,
        published_since: str = "",
        item_ids: list[str] | None = None,
    ) -> list[ResearchItem]:
        conditions = [research_items.c.score >= minimum_score]
        if item_ids is not None:
            conditions.append(research_items.c.id.in_(item_ids))
        if not include_quarantined:
            conditions.append(research_items.c.status != "quarantined")
        if topic:
            conditions.append(research_items.c.topic == topic)
        if published_since:
            conditions.append(research_items.c.published_at >= published_since)
        if source_type:
            conditions.append(research_items.c.source_type == source_type)
        if query:
            conditions.append(
                func.lower(research_items.c.title).contains(query.lower(), autoescape=True)
                | func.lower(research_items.c.abstract).contains(query.lower(), autoescape=True)
            )
        date_order = desc(research_items.c.published_at).nulls_last()
        order = (date_order, desc(research_items.c.score)) if newest else (desc(research_items.c.score), date_order)
        statement = (
            select(research_items)
            .where(and_(*conditions))
            .order_by(*order, research_items.c.id)
            .limit(limit)
            .offset(offset)
        )
        with self.engine.connect() as connection:
            rows = connection.execute(statement).mappings().all()
        return [self._item_from_row(row) for row in rows]

    def research_filters(self) -> tuple[list[str], list[str]]:
        def options(connection, column):
            return list(connection.scalars(select(column).where(
                research_items.c.status != "quarantined"
            ).distinct().order_by(column)))

        with self.engine.connect() as connection:
            return options(connection, research_items.c.topic), options(connection, research_items.c.source_type)

    def save_brief(self, brief: ResearchBrief) -> None:
        values = {
            "headline": brief.headline,
            "problem": brief.problem,
            "contribution": brief.contribution,
            "evidence": brief.evidence,
            "limitations": brief.limitations,
            "cloud_implications": brief.cloud_implications,
            "industry_implications": brief.industry_implications,
            "founder_questions_json": json.dumps(brief.founder_questions),
            "confidence": brief.confidence,
        }
        with self.engine.begin() as connection:
            existing = connection.execute(
                select(research_briefs.c.id).where(research_briefs.c.item_id == brief.item_id)
            ).first()
            if existing:
                connection.execute(
                    update(research_briefs)
                    .where(research_briefs.c.item_id == brief.item_id)
                    .values(**values)
                )
            else:
                connection.execute(
                    research_briefs.insert().values(
                        id=brief.id,
                        item_id=brief.item_id,
                        created_at=brief.created_at,
                        **values,
                    )
                )

    @staticmethod
    def _brief_from_row(row: Mapping[str, Any]) -> ResearchBrief:
        return ResearchBrief(
            id=row["id"],
            item_id=row["item_id"],
            headline=row["headline"],
            problem=row["problem"],
            contribution=row["contribution"],
            evidence=row["evidence"],
            limitations=row["limitations"],
            cloud_implications=row["cloud_implications"],
            industry_implications=row["industry_implications"],
            founder_questions=json.loads(row["founder_questions_json"]),
            confidence=row["confidence"],
            created_at=row["created_at"],
        )

    def get_brief(self, brief_id: str) -> ResearchBrief | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(research_briefs).where(research_briefs.c.id == brief_id)
            ).mappings().first()
        return self._brief_from_row(row) if row else None

    def get_brief_for_item(self, item_id: str) -> ResearchBrief | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(research_briefs).where(research_briefs.c.item_id == item_id)
            ).mappings().first()
        return self._brief_from_row(row) if row else None

    def list_briefs(self, *, limit: int = 50) -> list[ResearchBrief]:
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(research_briefs).order_by(desc(research_briefs.c.created_at)).limit(limit)
            ).mappings().all()
        return [self._brief_from_row(row) for row in rows]

    def save_claim(self, claim: Claim) -> None:
        values = {
            "item_id": claim.item_id,
            "claim_text": claim.claim_text,
            "source_url": claim.source_url,
            "confidence": claim.confidence,
            "verification_status": claim.verification_status,
            "created_at": claim.created_at,
        }
        with self.engine.begin() as connection:
            existing = connection.execute(select(claims.c.id).where(claims.c.id == claim.id)).first()
            if existing:
                connection.execute(update(claims).where(claims.c.id == claim.id).values(**values))
            else:
                connection.execute(claims.insert().values(id=claim.id, **values))

    def list_claims(self, item_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(claims)
                .where(claims.c.item_id == item_id)
                .order_by(desc(claims.c.confidence))
            ).mappings().all()
        return [dict(row) for row in rows]

    def save_draft(self, draft: ContentDraft) -> None:
        values = {
            "title": draft.title,
            "body": draft.body,
            "rationale": draft.rationale,
            "risk_level": draft.risk_level,
            "updated_at": draft.updated_at,
            "card_json": draft.card_json,
        }
        with self.engine.begin() as connection:
            existing = connection.execute(
                select(drafts.c.id, drafts.c.status).where(
                    and_(drafts.c.brief_id == draft.brief_id, drafts.c.platform == draft.platform)
                )
            ).mappings().first()
            if existing:
                if existing["status"] not in {"approved", "exported", "publishing", "published"}:
                    connection.execute(
                        update(drafts)
                        .where(drafts.c.id == existing["id"])
                        .values(status="pending_approval", publish_error=None, **values)
                    )
                return
            connection.execute(
                drafts.insert().values(
                    id=draft.id,
                    brief_id=draft.brief_id,
                    platform=draft.platform,
                    status=draft.status,
                    created_at=draft.created_at,
                    approved_at=draft.approved_at,
                    published_at=draft.published_at,
                    external_post_id=draft.external_post_id,
                    publish_error=draft.publish_error,
                    **values,
                )
            )

    def get_draft_for_brief(self, brief_id: str, platform: str) -> ContentDraft | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(drafts).where(and_(drafts.c.brief_id == brief_id, drafts.c.platform == platform))
            ).mappings().first()
        return self._draft_from_row(row) if row else None

    @staticmethod
    def _coverage_query():
        return (select(research_items.c.title, research_items.c.url, func.max(drafts.c.created_at).label("last_at"))
                .select_from(drafts.join(research_briefs).join(research_items))
                .group_by(research_items.c.id, research_items.c.title, research_items.c.url)
                .order_by(desc("last_at")))

    def recent_coverage(self) -> list[dict]:
        with self.engine.connect() as connection:
            return [dict(row) for row in connection.execute(self._coverage_query().limit(100)).mappings()]

    def editorial_stories(self, *, since: str = "", item_id: str = "", limit: int = 2) -> list[dict]:
        query = select(audit_log.c.detail_json).where(audit_log.c.event_type == "editorial_recommendation")
        if since:
            query = query.where(audit_log.c.created_at >= since)
        if item_id:
            query = query.where(audit_log.c.entity_id == item_id)
        with self.engine.connect() as connection:
            return [json.loads(row) for row in connection.scalars(query.order_by(desc(audit_log.c.id)).limit(limit))]

    def queue_editorial_story(self, item, decision, versions, *, zone, weekly_limit, pending_limit,
                              project_brief=None):
        """Commit the reviewed versions and one weekly receipt together; never rewrite old drafts."""
        from .editorial import editorial_week, same_story

        if not versions:
            return []
        with self.engine.begin() as connection:
            if self.backend == "postgresql":
                connection.exec_driver_sql("SELECT pg_advisory_xact_lock(831447019)")
            else:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            since = editorial_week(zone)
            used = connection.scalar(select(func.count()).select_from(audit_log).where(
                audit_log.c.event_type == "editorial_recommendation", audit_log.c.created_at >= since))
            if used >= weekly_limit or any(same_story(item.title, item.url, r.title, r.url)
                                            for r in connection.execute(self._coverage_query().limit(100))):
                return []
            links = {}
            for draft in versions:
                pending = connection.scalar(select(func.count()).select_from(drafts).where(
                    drafts.c.platform == draft.platform, drafts.c.status == "pending_approval"))
                if pending >= pending_limit:
                    continue
                if project_brief and not links:
                    if connection.scalar(select(research_items.c.id).where(research_items.c.id == item.id)):
                        return []
                    now = utc_now()
                    connection.execute(research_items.insert().values(
                        id=item.id, title=item.title, abstract=item.abstract, url=item.url,
                        source_name=item.source_name, source_type="project", publication_status="self_reported",
                        authors_json="[]", raw_json="{}", content_hash=item.content_hash, score=0,
                        score_json="{}", topic=item.topic, industry=item.industry, status="scored",
                        created_at=now, updated_at=now))
                    data = asdict(project_brief)
                    data["founder_questions_json"] = json.dumps(data.pop("founder_questions"))
                    connection.execute(research_briefs.insert().values(**data))
                connection.execute(drafts.insert().values(**asdict(draft)))
                links[draft.platform] = draft.id
            if links:
                connection.execute(audit_log.insert().values(
                    event_type="editorial_recommendation", entity_type="item", entity_id=item.id,
                    created_at=utc_now(), detail_json=json.dumps({**decision, "title": item.title, "drafts": links}),
                ))
            return list(links)

    def set_draft_card_json(self, draft_id: str, card_json: str) -> bool:
        """Updates image data unless the draft is already (being) published."""
        with self.engine.begin() as connection:
            result = connection.execute(
                update(drafts)
                .where(and_(drafts.c.id == draft_id, drafts.c.status.notin_(["publishing", "published"])))
                .values(card_json=card_json, updated_at=utc_now())
            )
        return bool(result.rowcount)

    def supersede_pending_drafts(self) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                update(drafts)
                .where(drafts.c.status.in_(["pending_approval", "rejected"]))
                .values(status="superseded", updated_at=utc_now())
            )

    @staticmethod
    def _draft_from_row(row: Mapping[str, Any]) -> ContentDraft:
        return ContentDraft(
            id=row["id"],
            brief_id=row["brief_id"],
            platform=row["platform"],
            title=row["title"],
            body=row["body"],
            rationale=row["rationale"],
            risk_level=row["risk_level"],
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            approved_at=row.get("approved_at"),
            published_at=row.get("published_at"),
            external_post_id=row.get("external_post_id"),
            publish_error=row.get("publish_error"),
            card_json=row.get("card_json"),
        )

    def get_draft(self, draft_id: str) -> ContentDraft | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(drafts).where(drafts.c.id == draft_id)).mappings().first()
        return self._draft_from_row(row) if row else None

    def list_drafts(
        self,
        *,
        status: str | None = None,
        statuses: list[str] | None = None,
        limit: int = 100,
        platform: str = "",
        offset: int = 0,
    ) -> list[ContentDraft]:
        if status and statuses:
            raise ValueError("Use either status or statuses, not both")
        statement = select(drafts)
        if status:
            statement = statement.where(drafts.c.status == status)
        elif statuses:
            statement = statement.where(drafts.c.status.in_(statuses))
        if platform:
            statement = statement.where(drafts.c.platform == platform)
        order = func.coalesce(drafts.c.published_at, drafts.c.updated_at) if status == "published" else drafts.c.created_at
        statement = statement.order_by(desc(order), drafts.c.id).limit(limit).offset(offset)
        with self.engine.connect() as connection:
            rows = connection.execute(statement).mappings().all()
        return [self._draft_from_row(row) for row in rows]

    def draft_counts_by_platform(self, statuses: list[str]) -> dict[str, int]:
        statement = select(drafts.c.platform, func.count()).where(
            drafts.c.status.in_(statuses)
        ).group_by(drafts.c.platform)
        with self.engine.connect() as connection:
            return dict(connection.execute(statement).all())

    def draft_sources(self, draft_ids: list[str]) -> dict[str, dict[str, str]]:
        if not draft_ids:
            return {}
        statement = select(
            drafts.c.id, research_items.c.source_name, research_items.c.publication_status
        ).select_from(drafts.join(research_briefs).join(research_items)).where(drafts.c.id.in_(draft_ids))
        with self.engine.connect() as connection:
            return {row["id"]: dict(row) for row in connection.execute(statement).mappings()}

    def drafted_platforms_by_item(self) -> dict[str, set[str]]:
        statement = select(research_briefs.c.item_id, drafts.c.platform).select_from(
            drafts.join(research_briefs, research_briefs.c.id == drafts.c.brief_id)
        ).distinct()
        with self.engine.connect() as connection:
            rows = connection.execute(statement).all()
        result: dict[str, set[str]] = {}
        for item_id, platform in rows:
            result.setdefault(item_id, set()).add(platform)
        return result

    def drafted_item_ids(self) -> set[str]:
        return set(self.drafted_platforms_by_item())

    def pending_draft_count(self, platform: str | None = None) -> int:
        statement = select(func.count()).select_from(drafts).where(drafts.c.status == "pending_approval")
        if platform:
            statement = statement.where(drafts.c.platform == platform)
        with self.engine.connect() as connection:
            return int(connection.scalar(statement) or 0)

    def update_draft_body(self, draft_id: str, body: str) -> bool:
        with self.engine.begin() as connection:
            result = connection.execute(
                update(drafts)
                .where(
                    and_(
                        drafts.c.id == draft_id,
                        drafts.c.status.in_(["pending_approval", "rejected"]),
                    )
                )
                .values(body=body, updated_at=utc_now())
            )
        if result.rowcount:
            self.log_event("draft_edited", "draft", draft_id, {})
        return bool(result.rowcount)

    def approve_draft_exact(self, draft_id: str, body: str) -> bool:
        now = utc_now()
        with self.engine.begin() as connection:
            result = connection.execute(
                update(drafts)
                .where(
                    and_(
                        drafts.c.id == draft_id,
                        drafts.c.status.in_(["pending_approval", "rejected"]),
                    )
                )
                .values(
                    body=body,
                    status="approved",
                    approved_at=now,
                    rejected_reason=None,
                    publish_error=None,
                    updated_at=now,
                )
            )
        if result.rowcount:
            self.log_event("draft_approved", "draft", draft_id, {})
        return bool(result.rowcount)

    def reject_pending_draft(self, draft_id: str, reason: str) -> bool:
        with self.engine.begin() as connection:
            result = connection.execute(
                update(drafts)
                .where(
                    and_(
                        drafts.c.id == draft_id,
                        drafts.c.status.in_(["pending_approval", "rejected"]),
                    )
                )
                .values(
                    status="rejected",
                    rejected_reason=reason,
                    updated_at=utc_now(),
                )
            )
        if result.rowcount:
            self.log_event("draft_rejected", "draft", draft_id, {"reason": reason})
        return bool(result.rowcount)

    def set_draft_status(self, draft_id: str, status: str, reason: str | None = None) -> None:
        values: dict[str, Any] = {"status": status, "updated_at": utc_now()}
        if status == "approved":
            values["approved_at"] = utc_now()
        if status == "rejected":
            values["rejected_reason"] = reason
        with self.engine.begin() as connection:
            connection.execute(update(drafts).where(drafts.c.id == draft_id).values(**values))
        self.log_event(f"draft_{status}", "draft", draft_id, {"reason": reason} if reason else {})

    def begin_publishing(self, draft_id: str) -> bool:
        with self.engine.begin() as connection:
            result = connection.execute(
                update(drafts)
                .where(
                    and_(
                        drafts.c.id == draft_id,
                        drafts.c.status.in_(["approved", "publish_failed"]),
                    )
                )
                .values(status="publishing", updated_at=utc_now(), publish_error=None)
            )
        return bool(result.rowcount)

    def mark_publish_succeeded(self, draft_id: str, external_post_id: str) -> None:
        now = utc_now()
        with self.engine.begin() as connection:
            connection.execute(
                update(drafts)
                .where(and_(drafts.c.id == draft_id, drafts.c.status == "publishing"))
                .values(
                    status="published",
                    published_at=now,
                    external_post_id=external_post_id,
                    publish_error=None,
                    updated_at=now,
                )
            )
        self.log_event("draft_published", "draft", draft_id, {"external_post_id": external_post_id})

    def mark_publish_failed(self, draft_id: str, error: str) -> None:
        safe_error = error[:2000]
        with self.engine.begin() as connection:
            connection.execute(
                update(drafts)
                .where(drafts.c.id == draft_id)
                .values(status="publish_failed", publish_error=safe_error, updated_at=utc_now())
            )
        self.log_event("draft_publish_failed", "draft", draft_id, {"error": safe_error})

    def save_mission(self, mission: ResearchMission) -> None:
        values = {
            "title": mission.title,
            "objective": mission.objective,
            "evidence_required": mission.evidence_required,
            "updated_at": mission.updated_at,
        }
        with self.engine.begin() as connection:
            existing = connection.execute(
                select(missions.c.id, missions.c.due_at).where(missions.c.item_id == mission.item_id)
            ).mappings().first()
            if existing:
                connection.execute(
                    update(missions)
                    .where(missions.c.item_id == mission.item_id)
                    .values(due_at=existing["due_at"] or mission.due_at, **values)
                )
            else:
                connection.execute(
                    missions.insert().values(
                        id=mission.id,
                        item_id=mission.item_id,
                        status=mission.status,
                        reflection=mission.reflection,
                        due_at=mission.due_at,
                        created_at=mission.created_at,
                        **values,
                    )
                )

    @staticmethod
    def _mission_from_row(row: Mapping[str, Any]) -> ResearchMission:
        return ResearchMission(
            id=row["id"],
            item_id=row["item_id"],
            title=row["title"],
            objective=row["objective"],
            evidence_required=row["evidence_required"],
            status=row["status"],
            reflection=row["reflection"],
            due_at=row["due_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def list_missions(self, *, status: str | None = None, limit: int = 20, offset: int = 0) -> list[ResearchMission]:
        statement = select(missions)
        if status:
            statement = statement.where(missions.c.status == status)
        priority = case((missions.c.status == "active", 0), (missions.c.status == "proposed", 1), else_=2)
        statement = statement.order_by(priority, missions.c.due_at, desc(missions.c.created_at), missions.c.id).limit(limit).offset(offset)
        with self.engine.connect() as connection:
            rows = connection.execute(statement).mappings().all()
        return [self._mission_from_row(row) for row in rows]

    def set_mission_status(self, mission_id: str, status: str, reflection: str = "") -> None:
        values: dict[str, Any] = {"status": status, "updated_at": utc_now()}
        if reflection:
            values["reflection"] = reflection
        with self.engine.begin() as connection:
            connection.execute(update(missions).where(missions.c.id == mission_id).values(**values))
        self.log_event(
            f"mission_{status}",
            "mission",
            mission_id,
            {"reflection": reflection} if reflection else {},
        )

    def save_oauth_credential(
        self,
        *,
        provider: str,
        subject: str,
        email: str,
        display_name: str,
        access_token_encrypted: str,
        expires_at: str,
        scope: str,
    ) -> None:
        values = {
            "subject": subject,
            "email": email,
            "display_name": display_name,
            "access_token_encrypted": access_token_encrypted,
            "expires_at": expires_at,
            "scope": scope,
            "updated_at": utc_now(),
        }
        with self.engine.begin() as connection:
            exists = connection.execute(
                select(oauth_credentials.c.provider).where(oauth_credentials.c.provider == provider)
            ).first()
            if exists:
                connection.execute(
                    update(oauth_credentials)
                    .where(oauth_credentials.c.provider == provider)
                    .values(**values)
                )
            else:
                connection.execute(oauth_credentials.insert().values(provider=provider, **values))

    def get_oauth_credential(self, provider: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(oauth_credentials).where(oauth_credentials.c.provider == provider)
            ).mappings().first()
        return dict(row) if row else None

    def delete_oauth_credential(self, provider: str) -> None:
        with self.engine.begin() as connection:
            connection.execute(oauth_credentials.delete().where(oauth_credentials.c.provider == provider))

    def log_event(
        self,
        event_type: str,
        entity_type: str,
        entity_id: str,
        detail: dict[str, Any],
    ) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                audit_log.insert().values(
                    event_type=event_type,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    detail_json=json.dumps(detail),
                    created_at=utc_now(),
                )
            )

    def field_records(self, kind: str, *, latest_only: bool = False) -> list[dict]:
        query = select(audit_log.c.entity_id, audit_log.c.detail_json, audit_log.c.created_at).where(
            audit_log.c.event_type == kind)
        if latest_only:
            newest = select(func.max(audit_log.c.id)).where(audit_log.c.event_type == kind).group_by(
                audit_log.c.entity_id)
            query = query.where(audit_log.c.id.in_(newest))
        with self.engine.connect() as conn:
            return [{**json.loads(row.detail_json), "id": row.entity_id, "at": row.created_at}
                    for row in conn.execute(query.order_by(desc(audit_log.c.id)))]

    def record_project(self, project_id: str, detail: dict) -> bool:
        """A single personal workspace can have only one ongoing experiment."""
        with self.engine.begin() as conn:
            if self.backend == "postgresql":
                conn.exec_driver_sql("SELECT pg_advisory_xact_lock(831447020)")
            else:
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            last = conn.execute(select(audit_log.c.entity_id, audit_log.c.detail_json)
                                .where(audit_log.c.event_type == "field_project")
                                .order_by(desc(audit_log.c.id)).limit(1)).first()
            active = last and json.loads(last.detail_json)["status"] == "active"
            if detail["status"] == "active":
                if active:
                    return False
            elif not active or last.entity_id != project_id:
                return False
            conn.execute(audit_log.insert().values(
                event_type="field_project", entity_type="project", entity_id=project_id,
                created_at=utc_now(), detail_json=json.dumps(detail)))
            return True

    def last_event_at(self, event_type: str) -> str | None:
        with self.engine.connect() as connection:
            return connection.scalar(
                select(audit_log.c.created_at)
                .where(audit_log.c.event_type == event_type)
                .order_by(desc(audit_log.c.created_at))
                .limit(1)
            )

    def dashboard_counts(self) -> dict[str, int]:
        def count(connection, table, condition=None) -> int:
            statement = select(func.count()).select_from(table)
            if condition is not None:
                statement = statement.where(condition)
            return int(connection.scalar(statement) or 0)

        with self.engine.connect() as connection:
            return {
                "items": count(connection, research_items),
                "briefs": count(connection, research_briefs),
                "pending": count(connection, drafts, drafts.c.status == "pending_approval"),
                "approved": count(
                    connection,
                    drafts,
                    drafts.c.status.in_(["approved", "exported", "publishing", "published"]),
                ),
                "published": count(connection, drafts, drafts.c.status == "published"),
                "missions": count(connection, missions, missions.c.status.in_(["proposed", "active"])),
            }

    def published_draft_count_since(self, since: str) -> int:
        """Count posts published on or after an ISO-8601 timestamp."""
        with self.engine.connect() as connection:
            return int(
                connection.scalar(
                    select(func.count())
                    .select_from(drafts)
                    .where(
                        drafts.c.status == "published",
                        drafts.c.published_at.is_not(None),
                        drafts.c.published_at >= since,
                    )
                )
                or 0
            )

    def published_breakdown_since(self, since: str) -> list[tuple[str, str, int]]:
        statement = (
            select(drafts.c.platform, research_items.c.topic, func.count())
            .select_from(drafts.join(research_briefs).join(research_items))
            .where(drafts.c.status == "published", drafts.c.published_at >= since)
            .group_by(drafts.c.platform, research_items.c.topic)
        )
        with self.engine.connect() as connection:
            return [(platform, topic, count) for platform, topic, count in connection.execute(statement)]

    def post_feedback(self, draft_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(audit_log.c.detail_json, audit_log.c.created_at)
                .where(audit_log.c.event_type == "post_feedback", audit_log.c.entity_id == draft_id)
                .order_by(desc(audit_log.c.id)).limit(1)
            ).first()
        return {**json.loads(row.detail_json), "recorded_at": row.created_at} if row else None

    def recent_runs(self, *, limit: int = 10) -> list[dict[str, Any]]:
        summary = (
            select(audit_log.c.detail_json)
            .where(audit_log.c.event_type == "research_run_summary", audit_log.c.entity_id == pipeline_runs.c.id)
            .order_by(desc(audit_log.c.id)).limit(1)
            .scalar_subquery()
        )
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(pipeline_runs, summary.label("summary_json"))
                .order_by(desc(pipeline_runs.c.started_at)).limit(limit)
            ).mappings().all()
        return [dict(row) for row in rows]
