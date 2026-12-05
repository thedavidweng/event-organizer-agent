# Event Organizer Agent

Turn a city, a theme, and a few desired collaborators into an evidence-backed event plan. The agent researches comparable events, learns from partner calendars, ranks venue leads, maps hosts and ecosystem partners, gathers web and X resources, then prepares an operating runbook and outreach drafts.

**The human stays in control:** partner outreach is never sent automatically, and the app never books venues. Approval changes a draft to “approved — ready to send” and writes an audit entry; a person still has to send it outside this app. A verified Keiki turn may send its plan link to the organizer.

## Why it matters

Organizers often start from a blank page and scattered tabs. This app turns public event history and local research into a practical starting point for a community or startup event, while making confidence and source failures visible. Its local event graph connects past formats, venues, calendars, hosts, and potential collaborators.

## Architecture

- **Starlette API** in `app.py` handles planning, plan retrieval, approval decisions, and the Keiki/Eve message webhook.
- **Luma connector** looks up public city discovery events, enriches event details, resolves requested partner calendars, and reads their past entries.
- **Web and X connectors** search DuckDuckGo HTML by default; when `X_BEARER_TOKEN` is configured, the X API recent-search endpoint is used instead.
- **Planning layer** scores comparable events, deduplicates partner-calendar evidence, ranks venues, builds a partner graph, and drafts outreach, a runbook, and a failure playbook.
- **Static showroom UI** in `static/` is plain HTML, CSS, and JavaScript with no build step.
- **Plan storage** writes each plan and its audit log to private Vercel Blob at `plans/<id>.json` when `BLOB_READ_WRITE_TOKEN` is configured. The app also keeps an atomic local `plans.json` copy under `EVENT_AGENT_DATA` (default: `../event-organizer-agent-data/`) and reads it before falling back to Blob. Without a Blob token, plans use the local file only.
- **Research cache** uses `../event-organizer-agent-data/cache/` by default. Set `EVENT_AGENT_DATA` to change the local plan and cache directory.

## Known limitation

On Vercel, `/tmp` is instance-local. If `BLOB_READ_WRITE_TOKEN` is not configured, or a Blob write fails, the current instance can continue using its local plan copy, but a later instance cannot recover an update that never reached Blob. Configure the token for production and preview to make plan and audit history durable across instance recycling.

## Fallback ladder

1. **Luma city discovery:** keyless discovery API, then the public city page's embedded event data. Each successful JSON response is cached.
2. **Luma event details and partner calendars:** use the public URL/calendar endpoints; cached JSON is replayed when a request fails. Partner event history is merged with city events by event ID.
3. **Web research:** DuckDuckGo HTML results, then the disk cache for that exact query.
4. **X research:** use the X recent-search API when a bearer token is configured. If it is unavailable or no token is configured, show `site:x.com` web results as **exploratory** leads. Known Luma host accounts are listed separately.
5. **No usable source:** keep the plan structure, surface failed health chips and the failure playbook, and avoid inventing evidence. Curated venue suggestions are labeled as starting points, not verified availability.

`source_health` reports `live`, `cache`, `fallback`, or `failed` for Luma city, Luma detail, partner calendars, web, and X. Individual steps and fallback rungs are also visible in the agent trace.

## Human approval and safety boundaries

- Partner, venue, and speaker outreach begins as a draft in the pending queue.
- A human can approve, edit, or reject each outreach draft. An approval means **ready for a person to send**; the app never sends partner outreach or books venues.
- Every decision is appended to the plan's audit log, and the decision API rejects a `sent` status. A verified Keiki turn may send only its planning reply to the originating conversation.
- Capacity, price, availability, identities, and X leads must be verified before organizers make commitments.

## Run locally

Python 3.10 or newer is recommended.

```bash
python3 -m pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8000
```

Open <http://localhost:8000>. Submit a city, theme, collaborators, and attendee estimate to build a plan. The app needs outbound network access for live public-source research; cached responses and curated venue hints allow it to degrade safely.

### Optional environment variables

- `X_BEARER_TOKEN`: enables live X API recent search. Without it, X resources are exploratory web-search results.
- `EVENT_AGENT_DATA`: override the persistent data/cache directory.
- `BLOB_READ_WRITE_TOKEN`: enables private Vercel Blob storage for durable plan and audit records.
- `KEIKI_API_KEY`: Keiki developer API key with `messaging:write` scope and access to the connected line, used only for replies to verified inbound turns.

### Keiki/Eve message webhook

`POST /api/message` accepts signed Keiki `keiki.turn` requests, verifies the Ed25519 signature against Keiki's published key set, creates a plan from the inbound text, and sends a concise reply to that turn's conversation with an idempotency key. It then completes the Keiki turn. Register the production endpoint as `https://<your-vercel-domain>/api/message`.

For local use, the route also accepts free text in the form `city / theme / companies` and returns a short reply plus its plan link without sending a message:

```json
{
  "text": "Vancouver / AI agents hackathon / Cognition, Devin"
}
```

The response includes `reply`, `plan_id`, and `plan_url`.

## Tests

The tests use `unittest` and stub all external network calls, including Blob persistence:

```bash
python3 -m unittest discover -s tests -v
```

They cover cached API replay, offline plan assembly with partner-calendar history, approval/audit behavior including the no-send guard, and Keiki signature-gating and idempotent reply behavior.
