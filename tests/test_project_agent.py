"""Use the real graph with scripted model calls and disposable storage."""
from threading import Event

import pytest
from fastapi.testclient import TestClient

from brand_agent import web
from brand_agent.db import Database
from brand_agent.llm import LLMError
from brand_agent.project_agent import refresh_projects, saved_ideas
from tests.test_editorial import METHOD, paper
from tests.test_web import _minimal_settings


PLAN = dict(
    source_id="tender", build="Bid clause checker", audience="Procurement lead",
    problem="Can a reviewer spot missing clauses before submission?", quote=METHOD,
    question="What happened the last time a clause was missed?",
    experiment="Flag missing clauses in public tender samples.",
    baseline="Manual checklist", measure="Missed clauses and review time",
    stop="Stop if a manual checklist catches more omissions.",
    steps=["Validate the last issue.", "Label sample clauses.", "Build a checker.", "Compare both in a demo."],
)
ACCEPT = {"accept": ["tender"]}


class Script:
    def __init__(self, *answers):
        self.answers = iter(answers)
        self.prompts = []

    def generate_json(self, **kwargs):
        self.prompts.append(kwargs["prompt"])
        answer = next(self.answers)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def workspace(tmp_path):
    settings = _minimal_settings(tmp_path)
    client = TestClient(web.create_app(settings))
    db = Database(settings.database_url)
    db.upsert_item(paper(score=80))
    return client, db


def generate(db):
    router = Script({"projects": [PLAN, PLAN]}, ACCEPT)
    assert refresh_projects(db, router, {})["added"] == 1
    idea, = saved_ideas(db)
    return idea


def test_start_from_library_and_keep_the_reviewed_plan(workspace):
    client, db = workspace
    idea = generate(db)
    for path in ["/", "/research", "/projects"]:
        page = client.get(path)
        assert 'href="/projects' in page.text and page.status_code == 200
        if path != "/":
            assert PLAN["build"] in page.text
    assert METHOD in page.text and paper().url in page.text
    assert refresh_projects(db, Script(), {"shortlist": 1})["status"] == "full"
    start = dict(status="active", idea_id=idea["id"], topic="support")
    page = client.post("/fieldwork/projects", data=start)
    assert "Week 1 of 4" in page.text and PLAN["steps"][2] in page.text
    assert not saved_ideas(db)
    assert client.post("/fieldwork/projects", data=start).status_code == 409
    active, = db.field_records("field_project")
    assert active["plan"] == idea and active["source"] == paper().url
    finish = dict(key=active["id"], status="completed", result="Private comparison results only.")
    assert PLAN["build"] in client.post("/fieldwork/projects", data=finish).text
    assert refresh_projects(db, Script(), {})["status"] == "no_sources"
    assert not db.list_drafts()


@pytest.mark.parametrize("patch", [
    {"quote": "This result was not in the source paper."}, {"source_id": "another"},
    {"steps": ["Repeat the same thing"] * 4}, {"question": "Visit https://example.com"},
])
def test_unverifiable_proposal_is_revised_before_review(workspace, patch):
    client, db = workspace
    client.post("/fieldwork/people", data=dict(name="Hidden Operator", topic="support", role="owner",
                                             stage="observed", note="Private client data"))
    router = Script({"projects": [{**PLAN, **patch}]}, {"projects": [PLAN]}, ACCEPT)
    assert refresh_projects(db, router, {}) == dict(checked=1, attempts=2, added=1, status="ready")
    assert "Use a real source_id" in router.prompts[1]
    assert all("Hidden Operator" not in s and "Private client data" not in s for s in router.prompts)


def test_critic_can_reject_and_retries_are_bounded(workspace):
    client, db = workspace
    rejection = {"feedback": "Choose a clearer baseline.", "accept": []}
    router = Script({"projects": [PLAN]}, rejection, {"projects": [PLAN]}, rejection)
    assert refresh_projects(db, router, {})["status"] == "held"
    assert "clearer baseline" in router.prompts[2] and len(router.prompts) == 4
    assert not saved_ideas(db)
    assert "No new idea passed" in client.get("/projects").text
    page = client.get("/research").text
    assert "starter templates" in page and "Related research: " + paper().title in page
    assert 'href="/projects#starter-procurement"' in page
    assert 'id="starter-procurement"' in client.get("/projects").text


def test_outage_preserves_old_suggestions_and_dismissal_sticks(workspace):
    client, db = workspace
    idea = generate(db)
    db.upsert_item(paper("another", score=70))
    for router in (None, Script(LLMError("rate limit"))):
        assert refresh_projects(db, router, {})["status"] == "offline"
        assert saved_ideas(db) == [idea]
    url = "/projects/" + idea["id"] + "/dismiss"
    assert client.post(url).status_code == 200 and not saved_ideas(db)
    assert client.post(url).status_code == 409
    assert refresh_projects(db, Script(), {}, [{"id": "another", "verdict": "skip"}])["checked"] == 0


def test_quarantined_source_cannot_be_started(workspace):
    client, db = workspace
    idea = generate(db)
    db.update_item_analysis("tender", score=80, breakdown={}, topic="", industry="", status="quarantined")
    assert not saved_ideas(db)
    start = dict(status="active", idea_id=idea["id"])
    assert client.post("/fieldwork/projects", data=start).status_code == 409


def test_refresh_is_project_only_and_cannot_overlap(workspace, monkeypatch):
    client, db = workspace
    started, release = Event(), Event()

    def refresh(*args):
        started.set()
        release.wait(5)

    monkeypatch.setattr(web, "refresh_projects", refresh)
    try:
        response = client.post("/projects/refresh", follow_redirects=False)
        assert response.headers["location"] == "/projects?notice=started" and started.wait(2)
        assert "Review in progress" in client.get("/projects").text
        for endpoint in ("/pipeline/run", "/projects/refresh"):
            assert "already_running" in client.post(endpoint, follow_redirects=False).headers["location"]
        assert not db.list_drafts() and not db.recent_runs(limit=1)
    finally:
        release.set()


def test_project_routes_are_private(workspace, monkeypatch):
    client, db = workspace
    idea = generate(db)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    for method, path in [("GET", "/projects"), ("POST", "/projects/refresh"),
                         ("POST", f"/projects/{idea['id']}/dismiss")]:
        response = client.request(method, path, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"] == "/auth/linkedin/login"
    assert saved_ideas(db) == [idea]
