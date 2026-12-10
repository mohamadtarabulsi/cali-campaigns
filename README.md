# Cali Campaigns

Draft an SMS, estimate its segment count and cost, and send a saved draft to your subscribed audience using your own Bird account.

## Draft a message

Use Python 3.11 or newer. Run `python3 app.py`, open <http://127.0.0.1:8768>, and save a draft. The planner runs locally without a Bird key.

## Preview the campaign

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python send_campaign.py --list-drafts
python send_campaign.py --draft-id YOUR_DRAFT_ID --audience /path/to/audience.csv
```

Provide a current CSV export with `phone,status` columns. Phone numbers must be in E.164 format. Use `subscribed` only where the recipient explicitly opted in to this sender’s marketing texts. All other statuses are excluded, including contradictory duplicates. Include STOP opt-out instructions in the draft and keep the audience list current. The preview uses the saved per-segment rate and makes no API calls.

## Send through Bird

Use a [Bird](https://bird.com/docs/guides/sms/sending-sms) regional key that can send SMS and read sender suppressions, and a registered two-way SMS sender that handles STOP replies. Store the key in your shell environment.

```sh
export BIRD_API_KEY='your-regional-key'
export BIRD_SMS_FROM='your-registered-number-in-E.164'
python send_campaign.py --draft-id YOUR_DRAFT_ID --audience /path/to/audience.csv \
  --campaign-id YOUR_STABLE_CAMPAIGN_ID --max-recipients YOUR_APPROVED_COUNT --send
```

The CLI checks Bird’s sender suppressions before submitting and reports how many messages Bird accepted. Confirm delivery in the Bird dashboard. Charges depend on the carrier and number of segments, so the local estimate can differ from the final bill.

Keep the same campaign ID for a retry of the same audience and draft. The local dispatch ledger skips confirmed batches. A batch with an uncertain submission outcome blocks another send under that ID. Check Bird before sending to any recipients whose delivery status is unclear.

The app stores drafts and dispatch history in local SQLite files. Keep those files and audience exports on your machine.

[Bird SMS guide](https://bird.com/docs/guides/sms/sending-sms) · [Sender suppressions](https://bird.com/docs/api/reference/list-sms-suppressions)

MIT licensed.
