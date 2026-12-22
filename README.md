# Sprinto Outbound Backend

A test-driven backend for the Sprinto outbound workflow from the four sessions:

1. **Find leads** from Tavily, Google News RSS, Inc42 and TechCrunch.
2. **Qualify and deduplicate** them with a transparent fit score.
3. **Find the contact with Apollo** (People API search + enrichment) and fill the work email.
4. **Draft a personalized first email** from the lead's public funding evidence.
5. **Hold every draft for a human** in a simple review dashboard, to approve, edit, or reject.
6. **Send only approved mail** through Gmail OAuth (or a safe local outbox).
7. **Track sent messages** and log them to HubSpot CRM as a company, contact and email activity.
8. **Answer prospect replies automatically** and move each conversation toward a booked call.

> **Every outbound email goes to `info@dayoneconsulting.in`.** This recipient is hard-coded in `app/config.py` (`FIXED_RECIPIENT`) and used for drafts and autonomous replies. Lead contact emails are kept only for personalization and CRM records.

The API is FastAPI + SQLite. External services use plain HTTP, so the whole flow is easy to test with fakes.

> **"Inc. 24" is implemented as Inc42** (`INC42_RSS_URL`, default `https://inc42.com/feed/`). If you meant a different publication, set that URL in `.env`.

## The flow

```text
POST /api/leads/discover
        |
        v
  leads (qualified / needs_review / dropped)
        |
POST /api/leads/{id}/enrich-apollo  <-- fill contact name, title and email from Apollo
PATCH /api/leads/{id}              <-- or edit the contact by hand
        |
POST /api/leads/shortlist   --> keep at least 3 qualified leads and draft each
        |
POST /api/leads/{id}/draft  -->  draft: pending_approval
        |
GET  /dashboard  --> edit, approve or reject each pending draft
        |
        +--> POST /api/drafts/{id}/reject        (nothing sends)
        |
        +--> POST /api/drafts/{id}/approve       (optional edits, then send)
                    |
                    v
              messages: provider id, sent time, HubSpot sync status
                    |
                    +--> GET /api/messages
                                        +--> POST /api/messages/{id}/sync-crm  (manual retry if CRM failed)

Prospect reply  -->  POST /api/replies  (webhook)  or  POST /api/replies/poll  (Gmail inbox)
                          |
                          v
                  agent answers on its own --> booked-call link / proposed times
```

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
uvicorn app.main:app --reload
```

Open <http://127.0.0.1:8000/dashboard> for the draft review dashboard, or <http://127.0.0.1:8000/docs> for the generated API docs.

Default settings are safe:

- `EMAIL_TRANSPORT=outbox` writes `.eml` files to `data/outbox/` and sends **no real email**.
- SQLite is stored at `data/app.db`.
- HubSpot logging only works after `HUBSPOT_TOKEN` is set. If it is missing or the API fails, the message is still recorded locally with `crm_status: "failed"` and can be synced later. **The email is never sent twice because CRM logging failed.**

## Deploy on Render

The project includes a `Dockerfile` and a `render.yaml` blueprint for [Render](https://render.com).

1. Put the project in a Git repository (GitHub, GitLab, or Bitbucket) and push it.
2. In Render, choose **New -> Blueprint** and pick the repository. Render reads `render.yaml`.
3. Fill in the secret values Render asks for (`TAVILY_API_KEY`, `APOLLO_API_KEY`, `HUBSPOT_TOKEN`, `GMAIL_*`). You can leave any of them empty.
4. Click **Apply**. Render builds the Docker image and gives you a public URL such as `https://sprinto-outbound-backend.onrender.com`.

Notes:

- The blueprint uses the **Starter** plan because the app stores SQLite and the email outbox on a persistent disk mounted at `/var/data`. Render free web services do not support persistent disks.
- `EMAIL_TRANSPORT=outbox` is the default, so the deployed app sends no real email until you switch it to `gmail` and add the Gmail values.
- The API has no user authentication. Add your own auth or a reverse proxy before sharing the URL widely.

## External setup

### Tavily

Create a key at <https://app.tavily.com> and set `TAVILY_API_KEY`. If it is missing, discovery still runs the other three sources and reports a Tavily error in the response.

### Apollo (lead contact generation)

Create an API key in Apollo (<https://app.apollo.io> -> Settings -> Integrations -> API) and set `APOLLO_API_KEY`. Enable the key for **People API Search** (`mixed_people/api_search`) and **People Enrichment** (`people/match`).

`POST /api/leads/{id}/enrich-apollo`:

1. Searches people at the lead's company domain. Titles come from `APOLLO_TITLES` (default: CTO, CISO, Head of Security, VP of Engineering, Head of Compliance, CEO, Founder). Search costs 0 Apollo credits and returns no email.
2. Picks the first match with an email on file, then enriches that one person to get their work email. Enrichment uses Apollo credits (1-9 per person, charged only when data is found).
3. Fills empty `contact_name`, `contact_title` and `contact_email` on the lead. Existing values are kept. Placeholder addresses (e.g. `email_not_unlocked@domain.com`) are rejected.
4. Returns 404 if Apollo finds no contact, and 422 if the lead has no company domain.

Apollo is called only when you ask for it, so credits are not spent during discovery.

### Gmail OAuth (real sending)

1. Enable the Gmail API in a Google Cloud project.
2. Create an OAuth client and complete consent with scopes `https://www.googleapis.com/auth/gmail.send` and `https://www.googleapis.com/auth/gmail.readonly` (or `gmail.modify`) so the agent can read replies and mark them as read.
3. Request offline access (`access_type=offline`, `prompt=consent`) and get a refresh token.
4. Set `EMAIL_TRANSPORT=gmail`, `GMAIL_SENDER`, `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET` and `GMAIL_REFRESH_TOKEN`.

Use the Growth Lead's own mailbox. The backend exchanges the refresh token for a short-lived access token at send time. It never stores a Google password.

### HubSpot CRM

Create a HubSpot private app token and set `HUBSPOT_TOKEN`. The token needs read/write access for companies and contacts, plus access to log one-to-one emails (`sales-email-read` for account-level/private-app access, or the email read/write scopes shown in your HubSpot account).

For each sent message the backend:

- finds a company by `domain` (or `name`), updates it, or creates it;
- finds a contact by email, updates it, or creates it and links it to the company;
- creates an Email activity with `hs_email_direction=EMAIL`, `hs_email_status=SENT`, subject, body, sender/recipient headers, timestamp, and links to both the company and contact.

The API version is configurable with `HUBSPOT_API_VERSION` (default `2026-09`).

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Health check |
| `POST` | `/api/leads/discover` | Scrape and qualify leads from the selected sources |
| `POST` | `/api/demo/run` | Run the demo flow once: discover leads, shortlist at least 3, draft emails and return `dashboard_url` |
| `POST` | `/api/leads/shortlist` | Keep at least 3 qualified ICP leads and draft an email for each |
| `GET` | `/api/leads?status=&limit=&offset=` | List leads |
| `GET` | `/api/leads/{id}` | Lead details and evidence |
| `PATCH` | `/api/leads/{id}` | Add or change `contact_name`, `contact_title`, `contact_email` |
| `POST` | `/api/leads/{id}/enrich-apollo` | Find a contact and work email from Apollo |
| `POST` | `/api/leads/{id}/draft` | Draft a personalized email (returns the existing pending draft if one exists) |
| `GET` | `/api/drafts?status=` | Review queue. Use `status=pending_approval` |
| `GET` | `/api/drafts/{id}` | Draft details, including original and edited copy |
| `POST` | `/api/drafts/{id}/approve` | Approve, optionally edit `subject`/`body`, then send |
| `POST` | `/api/drafts/{id}/reject` | Reject with an optional `reason`; nothing sends |
| `POST` | `/api/drafts/{id}/retry-send` | Retry only a draft in `send_failed` |
| `GET` | `/dashboard` | Review dashboard: pending drafts, edit, approve or reject |
| `POST` | `/dashboard/drafts/{id}/approve` | Dashboard form: approve with edits and send |
| `POST` | `/dashboard/drafts/{id}/reject` | Dashboard form: reject with an optional reason |
| `POST` | `/dashboard/drafts/{id}/retry-send` | Dashboard form: retry a failed send |
| `GET` | `/api/messages?crm_status=` | All sent messages and their CRM sync state |
| `GET` | `/api/messages/{id}` | One sent message |
| `POST` | `/api/messages/{id}/sync-crm` | Retry HubSpot logging without resending the email |
| `POST` | `/api/replies` | Receive a prospect reply and auto-respond (webhook) |
| `POST` | `/api/replies/poll` | Read unread Gmail replies and auto-respond |
| `GET` | `/api/replies?message_id=` | List inbound replies and outbound auto-responses |
| `GET` | `/api/messages/{id}/replies` | Replies and auto-responses for one sent message |

### Example with curl

Start a discovery run:

```bash
curl -X POST http://127.0.0.1:8000/api/leads/discover \
  -H "Content-Type: application/json" \
  -d '{
    "query": "SaaS startup raises \"Series A\" OR \"Series B\" OR \"Series C\" funding",
    "sources": ["techcrunch", "inc42", "google_news", "tavily"],
    "limit_per_source": 10,
    "fetch_articles": true
  }'
```

Add the contact found by human research. The scraper never guesses or invents an email address:

```bash
curl -X PATCH http://127.0.0.1:8000/api/leads/LEAD_ID \
  -H "Content-Type: application/json" \
  -d '{"contact_name":"Priya Sharma","contact_title":"Head of Security","contact_email":"priya@acme.com"}'
```

Create a draft, review it, then approve with edits:

```bash
curl -X POST http://127.0.0.1:8000/api/leads/LEAD_ID/draft

curl "http://127.0.0.1:8000/api/drafts?status=pending_approval"

curl -X POST http://127.0.0.1:8000/api/drafts/DRAFT_ID/approve \
  -H "Content-Type: application/json" \
  -d '{"subject":"A shorter subject","body":"Hi Priya,\n\nEdited by the reviewer.\n\nAsha"}'
```

Or reject it, and nothing is sent:

```bash
curl -X POST http://127.0.0.1:8000/api/drafts/DRAFT_ID/reject \
  -H "Content-Type: application/json" \
  -d '{"reason":"Too pushy for this account"}'
```

Check sent messages:

```bash
curl http://127.0.0.1:8000/api/messages
```

### Demo flow in one call

```bash
curl -X POST http://127.0.0.1:8000/api/demo/run \
  -H "Content-Type: application/json" \
  -d '{"sources": ["techcrunch", "inc42", "google_news", "tavily"], "limit_per_source": 10, "fetch_articles": true}'
```

This runs discovery, keeps at least 3 qualified leads (default), drafts one email for each, and returns the drafts plus `dashboard_url` (`/dashboard`). Open the dashboard to edit, approve and send. Nothing is sent by this call. If no leads are found, it returns 422.

## Shortlist and fixed recipient

- `POST /api/leads/shortlist` keeps at least 3 leads with `status="qualified"` when 3 leads exist. If fewer are qualified, it promotes the highest-scoring remaining leads and adds a shortlist note to `qualification_reason`. With `draft: true` (default) it creates one draft per shortlisted lead. Existing drafts are reused; leads with a sent message are reported in `skipped`.
- `FIXED_RECIPIENT = "info@dayoneconsulting.in"` is defined in `app/config.py`. `approve` and the reply agent always send to this address. A lead does not need a contact email to get a draft.

## Autonomous replies

Prospect replies are answered without human action:

- **Webhook:** `POST /api/replies` with `{from_email, subject, body, message_id?, provider_message_id?}`. If `message_id` is omitted, the latest sent message is used. A repeated `provider_message_id` is ignored so a retried webhook never sends twice.
- **Gmail inbox:** `POST /api/replies/poll` reads unread messages, matches them to the sent message by Gmail thread, answers, and marks them read. Set `GMAIL_REPLY_POLL_SECONDS` (for example `5`) to poll in the background.
- **Reply agent (`app/replies.py`):** deterministic and evidence-safe. It detects `scheduling`, `interested`, `general`, `not_interested` and `out_of_office`. Positive replies get a 15-minute call ask, the booking link (`CALENDAR_BOOKING_URL`) and a request for two or three times. Not-interested replies get a polite close. Out-of-office replies are stored and not answered. Auto-replies stop after `REPLY_MAX_TURNS` (default 6) inbound replies on one message.
- **Recipient:** every auto-response also goes to `info@dayoneconsulting.in`.
- **Visibility:** all replies appear in `GET /api/replies` and on `/dashboard` under "Replies and auto-responses".
- Gmail polling was tested with mocked HTTP responses; live Gmail sending and reading need real OAuth credentials.

## Lead scraper design

The scraper is built in this repository, not delegated to a scraping vendor.

- **Sources:** Tavily Search API (`POST https://api.tavily.com/search`, topic `news`), Google News RSS search, TechCrunch RSS and Inc42 RSS.
- **Filtering:** a candidate is kept only when its **headline** names a funding event (`raises`, `bags`, `closes`, `Series A-C`, etc.). Mentions of "funding" in unrelated article excerpts do not pass. `secures`/`gets` need explicit funding context, so a settlement headline such as "US states secure $59M" is not treated as a funding round.
- **Article fetch:** the backend fetches each candidate's public article, strips scripts, navigation, headers, footers, cookie/share/newsletter elements, short lines, boilerplate and duplicate paragraphs, then caps the evidence text (`MAX_ARTICLE_CHARS`, default 12,000).
- **Company extraction:** funding headlines are parsed into company name and stage/amount. Common descriptors are removed (`House Of Brands Kharesiya` -> `Kharesiya`, `UK defence AI startup Arondite` -> `Arondite`).
- **Domain extraction:** looks for a company site link in the article, then for a matching bare domain in the text. Social networks, news sites and wire services are ignored.
- **Fit score (0-100):**
  - Series A-C: 30 points; Seed/Pre-seed: 12; Series D or later: 5
  - B2B software/SaaS signal: 20 (+5 for multiple signals)
  - Funded within 18 months: 20 (unknown date: 8; 18-24 months: 10)
  - Funding amount found: 10; funding signal: 5
  - Compliance/security/enterprise signal: 10
- **Routing:** `>= 70` -> `qualified`; `40-69` -> `needs_review`; `< 40` -> `dropped`.
- **Deduplication:** by normalized company domain, or by company name when no domain is found.
- **Error handling:** a broken source, feed or article fetch is recorded and does not stop the remaining sources or candidates. The discovery response includes an `errors` list.

`fetch_articles: true` gives the qualifier the full cleaned article and usually produces the best scores. `fetch_articles: false` is faster and works from feed excerpts alone.

## Human gate and message tracking

- There is no endpoint that sends an unapproved draft.
- `approve` accepts optional edited `subject` and `body`. The original generated copy is kept in `original_subject` / `original_body`, so human edits can later feed a correction/learning loop.
- A rejected draft cannot be approved later. A draft in `send_failed` can only be retried with `retry-send`; a sent draft cannot be approved or rejected again.
- On approval, the draft moves to `sending` before the provider call. A provider error moves it to `send_failed` and stores `send_error`. A successful provider call records a `Message` and moves the draft to `sent`.
- HubSpot sync is separate from sending. `GET /api/messages` shows `crm_status` (`synced`, `failed`, or `pending`), `crm_error`, and the HubSpot company/contact/email ids.
- Retrying a failed send is manual. If a Gmail request timed out after Gmail accepted the mail, a retry could create a duplicate, so the backend never retries sending automatically.

## Drafting agent

`app/drafter.py` builds a short, grounded email from facts already on the lead: first name, company, funding stage and amount. It states the product's real capabilities (SOC 2, ISO 27001, GDPR readiness) and a 15-minute call ask. It does not invent customers, metrics, case studies, or recipient addresses. Every draft requires human approval before it leaves.

## Tests

```bash
pytest
```

The suite covers:

- RSS, Google News and Tavily source clients, auth headers, query parameters and source failures
- HTML cleaning, article fetching, email extraction and feed parsing
- funding-headline filtering, company/stage/amount/domain extraction and qualification thresholds
- discovery orchestration, deduplication and error isolation
- draft personalization and missing-data handling
- draft creation, idempotency, edits, approval, rejection, send failure/retry
- Gmail OAuth token refresh and MIME sending, plus local outbox delivery
- Apollo people search, enrichment, placeholder email handling and lead contact fill
- the review dashboard: list, edit, approve, reject, error handling and retry
- the fixed recipient, shortlist promotion and auto-drafting
- the one-call demo flow through discovery, shortlist, drafts and dashboard send
- autonomous replies: intent classification, booking link, webhook idempotency, loop limit, Gmail unread parsing and polling
- HubSpot company/contact upsert, associations and email activity logging
- CRM failure isolation and manual sync retry
- the full API flow through the human gate

## Project layout

```text
app/
  api.py          HTTP routes
  config.py       Environment settings
  db.py           SQLite engine/session
  models.py       Lead, Draft and Message tables
  schemas.py      Request/response models
  scraper.py      Feed parsing, article fetch, HTML cleaning
  sources.py      Tavily, Google News, Inc42, TechCrunch clients
  qualifier.py    Funding filter, extraction, fit score, dedupe key
  discovery.py    Scrape -> qualify -> store orchestration
  drafter.py      Evidence-based drafting agent
  senders.py      Gmail OAuth sender and local outbox
  hubspot.py      HubSpot CRM client
  apollo.py       Apollo people search and enrichment client
  shortlist.py    Minimum-size ICP shortlist selection
  replies.py      Reply agent, webhook handling and Gmail reply polling
  dashboard.py    Server-rendered draft review dashboard
  workflow.py     Human gate, send tracking and CRM sync
  main.py         App factory and error handlers
tests/
```

## Operational notes

- The API has no user authentication. Put it behind your own auth/reverse proxy before exposing it outside a trusted network.
- Contact emails are intentionally not guessed. Add a verified contact through `PATCH /api/leads/{id}` before drafting.
- This backend does not scrape LinkedIn or any login-protected source.
- Live network checks in this build covered the TechCrunch, Inc42 and Google News feeds and article fetching. Tavily, Gmail OAuth and HubSpot need your credentials and were verified against mocked HTTP responses in the test suite.
