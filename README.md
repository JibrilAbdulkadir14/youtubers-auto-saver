# YouTubers Auto-Saver

Automatically saves new posts and reels from a fixed list of Instagram
creators into the **YouTubers** saved collection on the configured Instagram
account.

## Creators watched

- @elenataber
- @sage_taber
- @mylenesmind
- @helgiijons
- @birtahlin
- @nataliebarbu
- @bigbooklady
- @nilsani
- @vanessatiiu
- @katarinakrebs
- @iris.wellen
- @haileysani
- @juanmarcelandrhylan
- @claudiabhimra
- @copatkakat
- @graymatsen
- @wasselpa
- @sarahlysander
- @kristinervb
- @sarahli.mp3
- @julia.fei
- @oksarahpan
- @gabbbyle
- @juliageezy

Edit `config.py` (`CREATORS`) to change the list.

## How it works

1. GitHub Actions runs `main.py` twice daily at **3:11 AM and 3:11 PM Calgary,
   Alberta time** (`America/Edmonton`, see `.github/workflows/auto-save.yml`) —
   no Muse / agent tokens are used.
2. The script logs in with *your* Instagram session (`IG_SESSION` secret),
   using the unofficial `instagrapi` client, because Instagram's official
   Graph API does not offer "save someone else's post to a collection".
3. The job maintains a persistent resumable creator/collection catalog in
   GitHub Actions cache (`.cache/ig_sync_cache.json`) with endpoint-aware
   pacing and periodic breathers to avoid HTTP 429 (setting an automatic
   6-hour cooldown if Instagram ever throttles a request). Once each creator's
   historical catalog is built, steady-state runs only fetch page 1 of each
   creator's feed and Reels, deduplicate against **YouTubers**, and plan the
   **oldest missing posts first** (60 per scheduled run; 120/day). Instagram
   displays newly saved items at the top, so this produces newest-to-oldest
   order. If you manually remove items from **YouTubers**, trigger the workflow
   with `rescan_collection: true` to rescan only the collection without clearing
   the 24 cached creator catalogs.

## Setup (one time)

1. Push this repository to GitHub (all Instagram credentials stay in encrypted
   GitHub Actions Secrets — never in source code or `state.json`).
2. In the repo: **Settings → Secrets and variables → Actions → New
   repository secret**, add:
   - `IG_USERNAME` — your Instagram account username
   - `IG_PASSWORD` — your Instagram password, entered directly on
     GitHub (phone or computer). With only this secret, each run logs
     in with username + password. This is the no-computer option.
     Note: Instagram sometimes challenges logins from GitHub's IP
     addresses with an email code; if a run fails that way, switch
     to `IG_SESSION` below.
   - `IG_SESSION` — a session JSON exported from a logged-in
     `instagrapi` session (preferred — avoids password + 2FA logins
     from GitHub's IP addresses, which Instagram often flags).
     Generate it locally once:
     ```bash
     pip install instagrapi
     python -c "from instagrapi import Client; c=Client(); c.login('YOUR_USERNAME','YOUR_PASSWORD'); c.dump_settings('session.json')"
     ```
     Paste the contents of `session.json` as the secret value.
     **Never commit `session.json` to the repo.**
   - Optionally `IG_PASSWORD` as a fallback if the session expires.
3. Set `COLLECTION_NAME = "YouTubers"` in `config.py` (already set).
   The script resolves the collection by name on first run and caches
   its ID in `state.json`.
4. Enable Actions on the repo and run the workflow once manually
   (**Actions → Auto-save YouTubers posts → Run workflow**) to seed
   `state.json`. On that first run it records current posts without
   saving anything (`SEED_ONLY_FIRST_RUN = True` in `config.py`), so
   you don't get a flood of old posts. Set it to `False` afterwards
   if you want a full backfill instead.

## Honest limitations

- This uses an unofficial Instagram client. Instagram may flag logins
  from GitHub Actions IP ranges, expire the session, or present a
  checkpoint. If runs start failing with login/challenge errors,
  regenerate `IG_SESSION` locally and update the secret.
- Instagram can change its private API at any time; `instagrapi`
  updates usually fix breakage — bump the version in
  `requirements.txt`.
- Keep scheduled runs infrequent (twice daily at 3:11 AM and 3:11 PM Calgary time, staggered 6h from `wtj-collections`) to reduce rate-limit / account-flag risk; trigger an occasional manual `workflow_dispatch` (60 saves) when you want a one-time boost.
- If you manually remove posts from **YouTubers**, run with `--rescan-collection` (or `rescan_collection: true` in GitHub Actions) to reconcile the collection snapshot while keeping cached creator catalogs.

## One-time backfill: YouTubers (ordered) → YouTubers

`backfill.py` + `backfill_ids.json` copy all **1,014 posts** from
**YouTubers (ordered)** into **YouTubers** (snapshot taken
2026-12-01). The 8 source posts already in YouTubers are removed
first with `remove_overlap.py` (Actions → Remove overlap from
YouTubers; test with limit 1 first), so the final order is clean. The list is sorted oldest first, because Instagram shows
the most recently added post at the top of a collection — adding in
that order leaves YouTubers reading newest → oldest.

Run it from **Actions → Backfill YouTubers → Run workflow**. Progress
is saved in `backfill_state.json` after every batch of 10, so if a
run stops (rate limit, expired session), just run it again and it
resumes. Default per-run limit is 200 posts; expect several runs.

Caveat: the ~25 posts already in YouTubers that are NOT from the
ordered list stay below the newly added block — there is no clean
way around that without clearing the whole collection.

## Local test

```bash
pip install -r requirements.txt
IG_SESSION="$(cat session.json)" python main.py --dry-run
```
