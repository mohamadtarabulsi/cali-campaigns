# Cali Campaigns

[![Tests](https://github.com/mohamadtarabulsi/cali-campaigns/actions/workflows/tests.yml/badge.svg)](https://github.com/mohamadtarabulsi/cali-campaigns/actions/workflows/tests.yml)

_Built November 2026. Published on GitHub in December 2026._

A browser-based SMS campaign dashboard that sends a text message through Bird only after the owner approves the exact message, audience, timing and cost.

![Cali Campaigns dashboard](docs/dashboard.png)

_The dashboard in offline demo mode. All contacts and messages shown are fictional._

## Results

Cali Campaigns runs in production at Cali Jewelers / Cali Grillz, a 14-person jewelry company with stores in Houston and Hayward, California. It is hosted on Render and sends through the Bird API.

| Per 19,000-contact campaign | Cali Campaigns on Bird | Podium (quote) |
|---|---|---|
| Cost | about $250 | about $2,000 |
| Billing | pay as you go | annual contract |

- Live campaigns have reached 19,000+ contacts.
- Each campaign costs about $1,750 less than Podium, the company's client messaging platform, quoted for the same send: roughly one-eighth of the cost, with no annual contract.
- I trained the owner and six store employees to use it.

_Costs are approximate. The Bird figure is what the company paid per send; the Podium figure is Podium's quote for the same send._

## What it does

- **Drafts:** compose a message with a live preview, character count, GSM-7 or Unicode encoding and SMS segment count. A draft must name the business, include the STOP opt-out instruction and fit in 12 segments.
- **Audience check:** read the selected Bird audiences, drop numbers with an active Bird suppression or revoked SMS preference, keep valid U.S. numbers of a mobile-capable type, and flag contacts whose source consent needs review. The result is saved as a private recipient snapshot.
- **Launch review and approval:** set a budget, recipient limit, pilot size, start time and per-segment cost allowance. Nothing is queued until the owner ticks each confirmation and types `SEND`.
- **Delivery worker:** sends the pilot group, then pauses for review. After the owner resumes, it sends batches of up to 100 recipients between 2 and 5 p.m. Central, re-checks opt-outs before every batch, and stops for review if observed charges exceed the reserved allowance or, once 20 messages have gone out, delivery failures pass 5%. Unsubmitted work expires after seven days.
- **Controls and reporting:** pause, resume, cancel and reconcile from the dashboard, and refresh delivery status and charges from Bird.

## Architecture

`app.py` serves the dashboard and a small JSON API on `127.0.0.1:8768`. Write requests need a per-run session token and a matching `Origin` header. `preflight.py` (started in the background by `jobs.py`) builds recipient snapshots, and `campaigns.py` stores launch reviews, approvals and per-recipient status in SQLite. In local and hosted mode a worker thread in `campaigns.py` picks up approved campaigns only. Each batch goes through `bird_api.DispatchLedger`, which records the batch before calling Bird and sends it with an idempotency key. An uncertain result stops the campaign for reconciliation instead of resending. `connection.py` runs read-only Bird checks, and `hosted.py` runs the same app behind an HTTPS proxy with a password.

```mermaid
flowchart LR
    CSV["Audience CSV exports"] --> App
    UI["Dashboard<br/>index.html + app.js"] <-->|JSON API| App["app.py<br/>local web server"]
    App -->|audience check| Pre["preflight.py"]
    Pre -->|members, suppressions,<br/>preferences| Bird["Bird API"]
    App -->|launch review, approval| Store[("campaigns.py<br/>SQLite store")]
    Store -->|approved campaigns| Worker["Delivery worker<br/>campaigns.py"]
    Worker -->|opt-outs, delivery reports| Bird
    Worker --> Ledger["bird_api.py<br/>DispatchLedger"]
    Ledger -->|SMS batch| Bird
```

## Tech stack

- Python 3.11+ standard library: `http.server`, `sqlite3`, `fcntl` file lock (macOS or Linux)
- requests, phonenumbers (U.S. number checks), python-dotenv
- Plain HTML, CSS and JavaScript front end with no build step
- Bird API for audiences, suppressions, SMS preferences, SMS batches and delivery reports
- Render hosting through [`render.yaml`](render.yaml) and [`hosted.py`](hosted.py)
- pytest and GitHub Actions

## Run it locally (offline demo)

The demo needs no Bird account and does not contact Bird. Use Python 3.11 or newer on macOS or Linux.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
chmod 600 .env
python app.py
```

Open <http://127.0.0.1:8768>. With `CAMPAIGN_IMPORTS_DIR` and `CAMPAIGN_DISK_ROOT` unset, the app loads the fictional audiences in [`demo/`](demo/). You can save drafts, review the sample audience and prepare a launch review. Sending is disabled in this mode. Demo drafts are stored in `demo-state/`, which git ignores.

### Connect your own Bird account

1. Start with `CAMPAIGN_SEND_ENABLED=false`. In `.env`, set `CAMPAIGN_BRAND`, `BIRD_SENDER` to your registered two-way sender in E.164, and `BIRD_API_KEY` to your regional Bird key. Set `BIRD_WORKSPACE_ID` and `BIRD_ORGANIZATION_ID` if your key needs those routing headers.
2. Set `CAMPAIGN_IMPORTS_DIR` to a private folder outside the repository. Configure at least one Bird audience and provide the matching CSV with a `phone_number` column: `BIRD_CANDIDATE_AUDIENCE_ID` uses `candidates.csv`, `BIRD_REVIEW_AUDIENCE_ID` uses `consent-review.csv`, `BIRD_HISTORY_AUDIENCE_ID` uses `history-review.csv`, and `BIRD_FORMAT_AUDIENCE_ID` uses `format-review.csv`. Only configured groups appear.
3. Add a `source-audit.csv` with `phone_number,category` to document source consent. Use `subscribed_candidate` for affirmative marketing consent. The audience check flags other or unknown categories for review and filters provider suppressions and ineligible numbers. Keep the export current and honor opt-outs.
4. Use **Check connection** and **Check selected audience** in the dashboard to confirm the setup. When ready for paid sending, set `CAMPAIGN_SEND_ENABLED=true` and restart. A release still requires explicit approval of the message, audience, timing and cost allowance in the dashboard.

Keep the app running for scheduled work. Each campaign keeps the 2 to 5 p.m. Central release window and the pilot review. The worker reserves your per-segment allowance and checks observed charges before sending more. Bird acceptance is an intermediate status: check the delivery report for final status and charges.

**Hosted:** [`hosted.py`](hosted.py) and [`render.yaml`](render.yaml) run a single worker behind an HTTPS proxy. Mount persistent storage at `CAMPAIGN_DISK_ROOT`, supply your own `CAMPAIGN_PUBLIC_HOST` or Render hostname, and set a generated `CAMPAIGN_PASSWORD` of at least 24 characters. The hosted username is `operator`. The default hosted import folder is `audience-imports` on that disk. Set secrets in the hosting environment.

[Bird SMS guide](https://bird.com/docs/guides/sms/sending-sms) · [Bird suppressions](https://bird.com/docs/api/reference/list-sms-suppressions)

## Run the tests

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

The tests in [`tests/`](tests/) cover message building, contact list handling, opt-out handling, the approval step, the delivery worker and the dashboard API. They replace the Bird API with an in-memory fake and use temporary folders, so they run offline and never send a message. [GitHub Actions](.github/workflows/tests.yml) runs them on every push and pull request.

## What I'd do next

- Let the send switch be turned off while the worker runs, without a restart.
- Add browser tests for the approval, pause and resume flow.
- Export delivery and opt-out results to CSV for the owner.

## License

MIT licensed. See [LICENSE](LICENSE).
