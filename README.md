# Cali Campaigns

Cali is a browser-based SMS campaign dashboard. Compose and save drafts, review imported audiences, check Bird suppression and consent flags, approve a release, and track a scheduled pilot through delivery. The worker reserves budget by segment, submits idempotent batches, pauses after the pilot for review, and records delivery and costs. The dashboard includes pause, resume, cancel, and reconciliation controls.

## Run locally

The campaign worker uses a filesystem lock. Use Python 3.11 or newer on macOS or Linux.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
chmod 600 .env
python app.py
```

Open <http://127.0.0.1:8768>. The default mode loads fictional audiences. You can prepare a draft, run the audience review, and build a launch review. Sending is disabled in this mode.

## Connect your own Bird account

1. Start with `CAMPAIGN_SEND_ENABLED=false`. In `.env`, set `CAMPAIGN_BRAND`, `BIRD_SENDER` to your registered two-way sender in E.164, and `BIRD_API_KEY` to your regional Bird key. Set the workspace and organization IDs if your key needs those routing headers.
2. Set `CAMPAIGN_IMPORTS_DIR` to a private folder outside the repository. Configure at least one Bird audience and provide the matching CSV with a `phone_number` column. `BIRD_CANDIDATE_AUDIENCE_ID` uses `candidates.csv`, `BIRD_REVIEW_AUDIENCE_ID` uses `consent-review.csv`, `BIRD_HISTORY_AUDIENCE_ID` uses `history-review.csv`, and `BIRD_FORMAT_AUDIENCE_ID` uses `format-review.csv`. Only configured groups appear.
3. Include a `source-audit.csv` with `phone_number,category` to document source consent. Use `subscribed_candidate` for affirmative marketing consent. The preflight flags other or unknown categories for review and filters provider suppressions and ineligible numbers. Keep the export current and honor opt-outs.
4. Use **Check connection** and **Check audience** in the dashboard to confirm the setup. When ready for paid sending, set `CAMPAIGN_SEND_ENABLED=true` and restart. A release still requires an explicit approval of the message, audience, timing, and cost allowance in the dashboard.

The customer workflow keeps the original Central Time release window and pilot review. The budget reserves your per-segment allowance and checks observed charges before sending more. Bird acceptance is an intermediate status. Check the delivery report for final status and charges.

For hosted operation, `hosted.py` and `render.yaml` provide a single worker behind an HTTPS proxy. Mount persistent storage at `CAMPAIGN_DISK_ROOT`, supply your own `CAMPAIGN_PUBLIC_HOST` or Render hostname, and set a generated `CAMPAIGN_PASSWORD`. The hosted username is `operator`. The default hosted import folder is `audience-imports` on that disk. Set secrets in the hosting environment.

[Bird SMS guide](https://bird.com/docs/guides/sms/sending-sms) · [Bird suppressions](https://bird.com/docs/api/reference/list-sms-suppressions)

MIT licensed.
