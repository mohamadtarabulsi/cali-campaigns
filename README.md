# Cali Campaigns

An offline SMS campaign planner drawn from the Cali Campaigns project. Draft a message, preview it, estimate GSM-7 or Unicode segments and total cost, and save drafts to a local SQLite database.

## Quick start

Python 3.11 or newer. There are no external dependencies.

```sh
python3 app.py
```

Open <http://127.0.0.1:8768>. Enter the size of a sample audience and a per-segment estimate. The form uses fictional examples and requires no recipient information or messaging provider. Drafts are saved to `drafts.sqlite3` in the project directory.

MIT licensed.
