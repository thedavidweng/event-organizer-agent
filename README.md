# Event Organizer Agent

Turn a city, event theme, and potential partners into a researched plan with local venues, comparable events, and outreach drafts that stay under human control.

[![Live app](https://img.shields.io/badge/Live-app-2f684d)](https://event-organizer-agent.vercel.app)
[![Demo video](https://img.shields.io/badge/Demo-video-76553c)](https://event-organizer-agent.vercel.app/demo.mp4)

![Vancouver event plan](docs/screenshot.png)

The demo video walks through a San Francisco example; the product is tuned for Vancouver.

## What it does

1. **Describe the event.** Enter a city, theme, partner companies, and attendee estimate, or send a brief through the Keiki/Eve messaging integration.
2. **Research the local context.** Find comparable Luma events, public partner calendars, venues, hosts, and web or X resources.
3. **Build an actionable plan.** Rank evidence-backed venue leads, map partners, draft outreach, and create a runbook and source-health report.
4. **Review before action.** Edit, approve, or reject each draft. Approval means ready for a person to send; it does not send outreach or book a venue.

## Why Vancouver-first

Vancouver has curated venue starting points sized for different events, a short list of local ecosystem partners, and practical transit and rainy-season guidance. Curated capacity ranges are estimates and must be checked with each venue. Discovery uses Luma's `vancouver` city calendar. Other cities use the same research and planning pipeline, with locally discovered evidence and without Vancouver-specific curated recommendations.

## Architecture

```mermaid
flowchart LR
    A[Event brief or iMessage] --> B[Starlette POST /api/plan]
    B --> C[Luma, web, and X connectors]
    C --> D{Source response}
    D -->|Live| E[Research evidence]
    D -->|Unavailable| F[Cache and public fallbacks]
    F --> G[Source health and failure notes]
    E --> H[Planner and ranking]
    G --> H
    H --> I[(Vercel Blob plan and audit record)]
    I --> J[Plan page]
    I --> K[Approval queue]
    K --> L[Human decision]
    L --> I
```

### Research fallback and source health

The connectors try live sources first, then cached responses and public-page fallbacks where available. Luma discovery can fall back from its JSON endpoint to embedded city-page data; web search can replay an exact cached query; X uses the recent-search API when `X_BEARER_TOKEN` is configured and otherwise presents web results as exploratory leads. If a source has no usable response, the plan remains available and reports the failure rather than inventing evidence. Source-health indicators distinguish live, cached, fallback, and failed results.

### Human-in-the-loop safety

Partner and venue outreach is drafted, not sent. A person can edit, approve, or reject each item; approval marks it ready for a person to send. The app does not book venues. Capacity, price, availability, contacts, and exploratory social results should be verified before action. Each decision is recorded in the plan audit log.

## API

| Method and path | Purpose |
| --- | --- |
| `POST /api/plan` | Create a plan from a city, theme, company list, and attendee estimate. |
| `GET /api/plan/{id}` | Retrieve plan data without edit-token fields. |
| `POST /api/decision` | Edit, approve, or reject a draft using its edit token. |
| `POST /api/message` | Accept a verified Keiki turn or local text brief and return a plan link. |
| `GET /plan/{id}` | Open the plan, research trace, and approval queue in the web UI. |

## iMessage integration

Keiki delivers verified message turns to `POST /api/message`. For iMessage, the separate [Eve adapter](https://github.com/thedavidweng/event-organizer-eve-adapter) connects Eve to Keiki. A verified turn may receive a concise reply with its plan link; the organizer still reviews outreach and venue choices in the app.

## Storage

With `BLOB_READ_WRITE_TOKEN` configured, plans and audit updates are written to private Vercel Blob at `plans/<id>.json`. Reads check Blob first and compare revisions with the local copy; the highest revision is returned, and a Blob result refreshes the local copy. The local file is a fallback when Blob misses or fails, and it preserves a newer revision if a Blob write did not succeed. Without a Blob token, local file storage is used. Set `EVENT_AGENT_DATA` to change the local plans and research-cache directory.

## Run locally

Python 3.11 is used in CI. Install the dependencies and start the app:

```bash
python3 -m pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8000
```

Open <http://localhost:8000>. Live research requires outbound network access; cached data and curated venue hints allow the planner to degrade safely.

### Environment variables

| Variable | Use |
| --- | --- |
| `BLOB_READ_WRITE_TOKEN` | Optional locally; enables durable private plan and audit storage on Vercel. |
| `X_BEARER_TOKEN` | Optional; enables live X recent search instead of exploratory web results. |
| `KEIKI_API_KEY` | Optional; enables replies to verified Keiki turns. |
| `EVENT_AGENT_DATA` | Optional; overrides the local plans and research-cache directory. |

## Tests

The unittest suite mocks external services and storage:

```bash
python -m unittest discover -s tests -v
```

GitHub Actions runs the same suite on pushes and pull requests.

## Deploy on Vercel

Connect the repository to Vercel and configure the environment variables above for the environments you use. Blob persistence requires `BLOB_READ_WRITE_TOKEN`; messaging replies require `KEIKI_API_KEY`; live X API research requires `X_BEARER_TOKEN`. Static files in `public/` are served by Vercel, including the demo video at `/demo.mp4`. `vercel.json` routes application requests to the Starlette entry point.

## Project structure

```text
app.py                    Starlette routes, connectors, planner, and storage
api/index.py              Vercel serverless entry point
static/                   HTML, CSS, JavaScript, and sample plan
public/                   Vercel static assets, including demo.mp4
seed_cache/               Seed research responses for serverless instances
tests/                    unittest coverage
docs/screenshot.png       Vancouver plan screenshot
.github/workflows/tests.yml
                          CI test workflow
vercel.json               Vercel routing configuration
```
