# Clash Royale Freebie Notifier

A small Python script that checks once per day for major Clash Royale
freebies (free heroes, evolutions, Pass Royale, Slash Royale-style events,
huge progression giveaways) and sends a Discord message when something looks
worth reinstalling the game for.

It checks three sources:

1. Official Supercell/Clash Royale news (`supercell.com` blog)
2. RoyaleAPI news/blog
3. r/ClashRoyale

Classification is deterministic keyword matching — no AI, no database, no
server. It runs from GitHub Actions once per day and only looks at roughly
the last 36 hours of content.

> The notifier intentionally favors occasional false positives over missing a
> valuable giveaway. Duplicate alerts are acceptable; missed free Evolutions
> are not.

## Requirements

- Python 3.12+
- A Discord webhook URL
- A GitHub repository (for the daily scheduled run)

## Local setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Discord webhook setup

1. In Discord, open the target server → channel settings → **Integrations**.
2. Click **Webhooks** → **New Webhook**.
3. Copy the webhook URL (looks like `https://discord.com/api/webhooks/...`).

## Configuration

The webhook URL is read from the environment:

```bash
export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
```

If it is not set, the script still runs and prints the messages it *would*
have sent — useful for testing.

## Run

```bash
python check.py
```

Every inspected item is logged with its age, which rules matched (if any),
and the decision (NOTIFY / IGNORE), so runs are easy to audit.

### Test mode

Send a sample alert through the real webhook without checking sources:

```bash
python check.py --test
```

On GitHub Actions: **Run workflow** → tick `test_mode` → **Run workflow**.

Note: the in-game daily shop is not available from any public feed/API, so
the notifier only watches news sources — it cannot report shop contents.

## GitHub Actions

`.github/workflows/check.yml` runs `python check.py` automatically once per
day at 09:00 UTC.

To set the secret: repository → **Settings** → **Secrets and variables** →
**Actions** → **New repository secret**, name it `DISCORD_WEBHOOK_URL`.

To trigger manually: repository → **Actions** → **clash-royale-freebie-check**
→ **Run workflow**. Use this for debugging.

## Classification rules

Rules live in `check.py` in the `PHRASE_RULES` and `COMBO_RULES` lists near
the top. Phrases are regexes matched against lowercased `title + description`
with word boundaries (so plurals work). Combos fire when both keywords appear
anywhere in the text, e.g. `free + evo`.

Alert-worthy: free heroes, hero coins, free/full evolutions, evolution
shards, free Pass Royale, Slash Royale-style progression events.

Ignored: emotes, banners, cosmetics, small gold, normal cards, balance
changes, daily shop rewards.

## Known limitations

- RoyaleAPI sits behind aggressive Cloudflare bot protection and may return
  HTTP 403 depending on where the script runs. This is handled gracefully:
  the source is skipped with a logged error and the other sources still run.
- Reddit's JSON endpoint is blocked on some networks; the script falls back
  to Reddit's RSS feed.
