# Frontier Brand Agent

A private applied-AI research and relationship workspace. It asks what teams can now do that was too expensive, unreliable or slow before, starting with document-heavy work and customer operations.

## People & projects

Open **Projects** (`/projects`) or follow a suggestion at the top of **Research**. The shortlist holds up to three experiments. Each includes a source excerpt, a problem to validate with an operator, a prototype, baseline, measures, stop rule and four weekly tasks. Start one to keep its plan or set it aside to free a slot. Starter projects are labeled templates, not AI recommendations.

Scheduled research also fills open slots. **Review saved research**, `python -m brand_agent projects` and the **projects** mode of the Daily brand agent workflow run just this step: no new ingestion, reminders, outreach, drafts or publication. The planner uses the existing Gemini key on the machine running it. A missing key or provider outage leaves previously accepted ideas intact.

The planner considers up to 12 eligible sources from the last 60 days, prioritizing papers marked for watching and business workflow matches. A LangGraph workflow proposes ideas, verifies the exact excerpt against the saved abstract and asks the model to critique feasibility. It can revise once if none pass. These checks are not proof of commercial demand. Configure scheduled planning and shortlist size under `research.project_agent` in `config/agent.yaml`.

Open `/fieldwork` to review public leads in priority order: business owners, investors and industry leaders, AI founders, then engineers and researchers. The shortlist shows up to five people, reducing the remaining slots when you track or set aside suggestions that week. Add people you meet separately. Follow-up dates are local; only the number due goes into reminder emails. No contact requests, DMs, comments, scraping of social accounts or event registrations.

The scheduled worker and **Run research** refresh six read-only sources: Zoho Books public customer cases, Blume commentary, Show HN via Algolia, Docling GitHub issues, PHDCCI and GDG Cloud New Delhi. A failed source keeps its previous results for at most seven days; past events are hidden. Public roles and case studies are starting points, not confirmed current needs. A few curated examples are available before the first run.

Workflow matches group those sources and recent research by title. The interview score uses source diversity (25), operator signals (20), engineering fit (15), relationships (15), testability (10), novelty to your lab (10) and recency (5). It is a prioritization heuristic, not evidence of demand or independence. Confirm with operators before building. Start one 28-day project, compare against a simple baseline and record what happened, including a decision to stop.

Private relationship and project histories are retained in the app database, not sent to the model, published or included in worker output. Do not enter confidential information. Completing a project never drafts a post. A separate opt-in form asks for a public GitHub artifact, comparison, result and limitation. It creates a self-reported LinkedIn draft subject to the same limits and manual approval, not AI verification.

For analytics, import daily Date, Impressions and Engagements columns (UTF-8 CSV or XLSX Engagement sheet, max 2 MB). Only period totals and dates are stored. Each upload replaces the displayed period, not cumulative totals. Distinct contacts per logged stage and completed projects are counted separately over 30 days.

The dashboard separates **Worth your attention this week** from the existing approval inbox. Each story shows the finding, the reader's decision and the caveat. Open its draft for the original evidence. **Recent research runs** shows what was held or skipped and why. Older drafts remain available; nothing is published without explicit approval of each platform's exact text.

## Operating modes

- **Local:** SQLite, Windows Task Scheduler, no external writes by default.
- **Cloud:** Render dashboard, Neon PostgreSQL, GitHub Actions daily worker, Resend reminders, and LinkedIn OAuth publishing.

The same codebase supports both modes. Real credentials belong only in environment-variable secret stores and must never be committed.

## Cloud flow

```text
GitHub Actions (daily, 08:17 and 14:17 Asia/Kolkata)
        ↓
research → safety scan → keyword scoring → AI judge (top 20)
        → original full text → skip / watch / recommend
        → quote-checked brief → drafts → final scope check → weekly shortlist
        ↓
Neon PostgreSQL
        ↓
Resend reminder email → authenticated Render dashboard
        ↓
edit → verify claims → approve exact text
        ↓
LinkedIn or X through member OAuth, according to the reviewed draft
```

## Safety properties

- Internet sources are treated as untrusted and scanned before drafting.
- The dashboard is private in production and restricted to `ADMIN_EMAIL` through LinkedIn OAuth.
- Every state-changing form is protected by a session-bound CSRF token.
- LinkedIn tokens are encrypted before database storage.
- Publishing requires `PUBLISH_ENABLED=true`, `ALLOW_EXTERNAL_WRITES=true`, and an approved exact draft.
- Publishing uses an atomic status transition and records the LinkedIn post identifier to prevent duplicates.
- Email reminders use idempotency keys and run at most once in a 20-hour window.
- AI (free Gemini API) only returns text. Claims must quote the source verbatim, every number in a
  draft must appear in the source, and drafts may not claim personal experience or name the employer.
- No AI reviewer, missing original evidence, lab-only results or weak comparisons: no automatic editorial draft. Evidence review and public discovery can continue even with full queues or an exhausted weekly budget.
- A market trend needs additional original evidence from independently collected data. The agent compares related studies and historical Census / Anthropic reports; links, populations, exact excerpts and the independence rationale remain available to the reviewer. Historical reports are not presented as fresh news.
- At most two distinct new recommendations per Monday–Sunday week (Asia/Kolkata); LinkedIn and X versions are counted together. Rejection, retries and manual runs do not free extra slots. Automated outreach is not enabled.

## Local setup

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1
.venv\Scripts\python.exe -m brand_agent run
.venv\Scripts\python.exe -m brand_agent serve
```

Open <http://127.0.0.1:8765>.

Useful commands:

```powershell
.venv\Scripts\python.exe -m brand_agent doctor
.venv\Scripts\python.exe -m brand_agent status
.venv\Scripts\python.exe -m brand_agent daily
.venv\Scripts\python.exe -m brand_agent remind
.venv\Scripts\python.exe -m brand_agent ai-check     # Gemini model availability
.venv\Scripts\python.exe -m brand_agent ai-preview   # AI run on one item, no database writes
.venv\Scripts\python.exe -m pytest
```

## Configuration

- [`config/profile.yaml`](config/profile.yaml): identity, goals, audience, voice, and content pillars.
- [`config/agent.yaml`](config/agent.yaml): research sources, scoring, drafting, and safe defaults.
- [`.env.example`](.env.example): environment variable reference with no real secrets.
- [`render.yaml`](render.yaml): Render Blueprint.
- [`.github/workflows/daily-agent.yml`](.github/workflows/daily-agent.yml): daily cloud worker.

The complete account setup and deployment procedure is in [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

## Current limitations

- Free Render instances sleep when idle, so opening the dashboard can have a cold start.
- If the model is unavailable, the system holds the story. A shortlisting score, a matching quote or an AI scope check is not independent fact-checking: review the originals before approving.
- If original full text is unavailable, the lead can remain in the library but cannot become a recommendation.
- LinkedIn self-service access tokens expire, so periodic reconnection may be required.
- Free tiers are suitable for this personal pilot but do not provide production SLAs.
