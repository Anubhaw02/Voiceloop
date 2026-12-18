from __future__ import annotations

import hashlib
import re
import uuid
from datetime import date, datetime, timedelta

from fastapi import Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse

from .analytics import summarize
from .fieldwork import ROLES, STAGES, TRACKS, field_board, identity
from .models import ContentDraft, ResearchBrief, ResearchItem
from .project_agent import project_preview, saved_ideas
from .safety import scan_untrusted_text


def register_fieldwork(app, db, settings, zone, require_user, require_csrf, render, research_running):
    config = settings.raw["research"].get("fieldwork", {})

    def board():
        return field_board(db, config, datetime.now(zone))

    @app.get("/projects")
    def projects(request: Request):
        if redirect := require_user(request):
            return redirect
        return render(request, "projects.html", "projects", **board(), planner=project_preview(db),
                      running=research_running(),
                      notice=request.query_params.get("notice"))

    @app.post("/projects/{idea_id}/dismiss")
    def dismiss(request: Request, idea_id: str, csrf_token: str = Form("")):
        if redirect := require_user(request):
            return redirect
        require_csrf(request, csrf_token)
        if not any(p["id"] == idea_id for p in saved_ideas(db)):
            raise HTTPException(409, "Suggestion no longer available. Reload Projects.")
        db.log_event("project_dismissed", "idea", idea_id, {})
        return RedirectResponse("/projects?notice=dismissed", 303)

    @app.get("/fieldwork")
    def workspace(request: Request):
        if redirect := require_user(request):
            return redirect
        metrics = db.field_records("field_analytics", latest_only=True)
        return render(request, "fieldwork.html", "fieldwork", **board(),
                      analytics=metrics[0] if metrics else None, notice=request.query_params.get("notice"))

    @app.post("/fieldwork/people")
    def contact(request: Request, stage: str = Form(...), key: str = Form(""),
                name: str = Form("", max_length=90), role: str = Form(""), topic: str = Form(""),
                url: str = Form("", max_length=400), due: str = Form(""), note: str = Form("", max_length=1200),
                promise: str = Form("", max_length=300), csrf_token: str = Form("")):
        if redirect := require_user(request):
            return redirect
        require_csrf(request, csrf_token)
        if stage not in STAGES:
            raise HTTPException(400, "Unknown stage")
        if due:
            try:
                due = date.fromisoformat(due).isoformat()
            except ValueError:
                raise HTTPException(400, "Invalid follow-up date")
        shortlisted = False
        if key:
            state = board()
            person = next((p for p in state["contacts"] + state["archived"] + state["leads"]
                           if p["id"] == key), None)
            if not person:
                raise HTTPException(409, "Shortlist changed. Reload the page or add this person manually.")
            shortlisted = person["stage"] == "discovered"
            person = {k: person[k] for k in ("name", "role", "topic", "url", "context", "title")}
        else:
            name, url = name.strip(), url.strip()
            if role not in ROLES or topic not in TRACKS or not name:
                raise HTTPException(400, "Name, role and workflow required")
            if url and not re.fullmatch(r"https://[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(?:/[^\s]*)?", url):
                raise HTTPException(400, "Use a public HTTPS link")
            key = identity(name, url)
            person = dict(name=name, role=role, topic=topic, url=url, context="Added by you", title="Reference")
        db.log_event("field_contact", "person", key, dict(person, stage=stage, due=due,
                                                         shortlisted=shortlisted,
                                                         note=note.strip(), promise=promise.strip()))
        return RedirectResponse("/fieldwork?notice=person#contacts", 303)

    @app.post("/fieldwork/projects")
    def project(request: Request, topic: str = Form(""), key: str = Form(""), status: str = Form(...),
                idea_id: str = Form(""),
                result: str = Form("", max_length=1800), csrf_token: str = Form("")):
        if redirect := require_user(request):
            return redirect
        require_csrf(request, csrf_token)
        state = board()
        if status == "active":
            if idea_id:
                plan = next((p for p in saved_ideas(db) if p["id"] == idea_id), None)
                if not plan:
                    raise HTTPException(409, "Suggestion no longer available. Reload Projects.")
                topic, source = plan["topic"], plan["source"]
            else:
                opportunity = next((o for o in state["opportunities"] if o["topic"] == topic), None)
                if not opportunity:
                    raise HTTPException(400, "Choose a problem with a source")
                source = opportunity["sources"][0]["url"]
                plan = None
            start = datetime.now(zone).date()
            key = uuid.uuid4().hex
            record = dict(topic=topic, start=start.isoformat(), due=(start + timedelta(days=28)).isoformat(),
                          status=status, source=source, idea_id=idea_id, plan=plan)
        else:
            active = state["active"]
            if not active or key != active["id"] or status not in {"completed", "stopped"}:
                raise HTTPException(409, "Project is not active")
            if len(result.strip()) < 20:
                raise HTTPException(400, "Record the comparison and outcome or explain why you stopped")
            record = {k: active.get(k) for k in ("topic", "start", "due", "source", "plan", "idea_id")}
            record.update(result=result.strip(), status=status)
        if not db.record_project(key, record):
            raise HTTPException(409, "Another project update was saved. Refresh first.")
        return RedirectResponse("/projects?notice=project#lab", 303)

    @app.post("/fieldwork/projects/{key}/draft")
    def public_result(request: Request, key: str, finding: str = Form(..., min_length=40, max_length=1100),
                      comparison: str = Form(..., min_length=12, max_length=300),
                      limitation: str = Form(..., min_length=12, max_length=300),
                      url: str = Form(..., max_length=350), confirmed: bool = Form(False),
                      csrf_token: str = Form("")):
        if redirect := require_user(request):
            return redirect
        require_csrf(request, csrf_token)
        project = next((p for p in db.field_records("field_project", latest_only=True)
                        if p["id"] == key and p["status"] == "completed"), None)
        if not project:
            raise HTTPException(409, "Finish the project first")
        if (not confirmed or not re.fullmatch(r"https://github\.com/[\w-]+/[\w.-]+(?:/[\w./-]+)?", url)
                or not all(v.strip() for v in (finding, comparison, limitation))
                or scan_untrusted_text(finding, comparison, limitation)):
            raise HTTPException(400, "Confirm a public GitHub artifact, comparison, result and limitation")
        # Explicit public inputs only. Never read the private result, contacts or notes into a draft.
        spec = project.get("plan") or TRACKS[project["topic"]]
        title = spec["build"] + " · Personal experiment"
        body = f"My experiment: {spec['build']}\n\n{comparison.strip()}\n\n{finding.strip()}\n\nLimit: {limitation.strip()}\n\n{url}"
        drafting = settings.raw["drafting"]
        if "linkedin" not in drafting.get("platforms", []) or len(body) > drafting.get("linkedin_max_characters", 2600):
            raise HTTPException(400, "LinkedIn is unavailable or the note is too long")
        item = ResearchItem("lab_" + key, title, finding, url, "Personal experiment", "project",
                            topic="ai_in_industry", content_hash=hashlib.sha256(("lab_" + key).encode()).hexdigest())
        brief = ResearchBrief("brief_" + key, item.id, title, spec.get("title") or spec["problem"], finding, comparison, limitation,
                              "No deployment implied.", "Single experiment only.", [], 0.0)
        draft = ContentDraft("draft_" + key, brief.id, "linkedin", title, body,
                             "Owner-written experiment. Verify the public artifact and remove private details.")
        story = dict(scope="personal_experiment", source_url=url, comparison=comparison, finding=finding,
                     why_now="Completed personal test, not an industry claim.", reader="operators",
                     decision=spec["question"], limitation=limitation)
        queued = db.queue_editorial_story(item, story, [draft], zone=str(zone), project_brief=brief,
            weekly_limit=min(2, settings.raw["research"].get("editorial", {}).get("weekly_story_limit", 2)),
            pending_limit=drafting.get("max_pending_drafts", 10))
        if not queued:
            raise HTTPException(409, "No draft created. Check duplicate coverage, weekly limit and inbox capacity.")
        return RedirectResponse("/drafts/" + draft.id, 303)

    @app.post("/fieldwork/analytics")
    def analytics(request: Request, export: UploadFile, csrf_token: str = Form("")):
        if redirect := require_user(request):
            return redirect
        require_csrf(request, csrf_token)
        try:
            stats = summarize(export.file.read(2_000_001), export.filename or "")
        except Exception:
            return RedirectResponse("/fieldwork?notice=invalid#outcomes", 303)
        db.log_event("field_analytics", "platform", "linkedin", stats)
        return RedirectResponse("/fieldwork?notice=import#outcomes", 303)

    return board
