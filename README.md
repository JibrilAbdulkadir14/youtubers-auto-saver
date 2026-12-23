# YouTubers Auto-Saver

Automatically saves new posts and reels from a fixed list of creators into the
**YouTubers** saved collection on the configured account.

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
   Alberta time** (`America/Edmonton`, see `.github/workflows/auto-save.yml`).
2. The script logs in with your saved session (`IG_SESSION` secret) to sync the
   target collection, since official public APIs do not support saving posts
   into personal collections.
3. The job maintains a persistent resumable creator and collection catalog in
   GitHub Actions cache (`.cache/ig_sync_cache.json`) with endpoint-aware
   pacing and periodic breathers to avoid HTTP 429 limits (setting an automatic
   6-hour cooldown if a request is ever throttled). Once each creator's
   historical catalog is built, steady-state runs only fetch page 1 of each
   creator's feed and Reels, deduplicate against **YouTubers**, and plan the
   **oldest missing posts first** (60 per scheduled run; 120/day). Newly saved
   items appear at the top of a collection, so saving oldest-first produces
   newest-to-oldest order. If you manually remove items from **YouTubers**,
   trigger the workflow with `rescan_collection: true` to rescan only the
   collection without clearing the 24 cached creator catalogs.

## Setup (one time)

1. Push this repository to GitHub (all credentials stay in encrypted GitHub
   Actions Secrets — never in source code or `state.json`).
2. In the repo: **Settings → Secrets and variables → Actions → New
   repository secret**, add:
   - `IG_USERNAME` — your account username
   - `IG_PASSWORD` — your account password, entered directly on GitHub (phone
     or computer). Note: logins from cloud IP addresses may occasionally prompt
     for verification; if a run fails that way, switch to `IG_SESSION` below.
   - `IG_SESSION` — a session JSON or session ID exported from a logged-in
     session (preferred — avoids password + 2FA logins from cloud IP
     addresses).
     Paste the exported session as the secret value.
     **Never commit `session.json` to the repo.**
   - Optionally `IG_PASSWORD` as a fallback if the session expires.
3. Set `COLLECTION_NAME = "YouTubers"` in `config.py` (already set).
   The script resolves the collection by name on first run and caches
   its ID in `state.json`.
4. Enable Actions on the repo and run the workflow once manually
   (**Actions → Auto-save YouTubers posts → Run workflow**).

## Honest limitations

- Cloud IP logins can occasionally expire a session or trigger a verification
  checkpoint. If runs start failing with login/challenge errors, refresh
  `IG_SESSION` locally and update the secret.
- Upstream endpoints can change over time; updating client dependencies in
  `requirements.txt` usually resolves compatibility changes.
- Keep scheduled runs infrequent (twice daily at 3:11 AM and 3:11 PM Calgary
  time, staggered 6h from `wtj-collections`) to reduce rate-limit risk; trigger
  an occasional manual `workflow_dispatch` (60 saves) when you want a one-time
  boost.
- If you manually remove posts from **YouTubers**, run with
  `--rescan-collection` (or `rescan_collection: true` in GitHub Actions) to
  reconcile the collection snapshot while keeping cached creator catalogs.

## One-time backfill: YouTubers (ordered) → YouTubers

`backfill.py` + `backfill_ids.json` copy all **1,014 posts** from
**YouTubers (ordered)** into **YouTubers** (snapshot taken 2026-12-01). The 8
source posts already in YouTubers are removed first with `remove_overlap.py`
(Actions → Remove overlap from YouTubers; test with limit 1 first), so the
final order is clean. The list is sorted oldest first, because collections show
the most recently added post at the top — adding in that order leaves YouTubers
reading newest → oldest.

Run it from **Actions → Backfill YouTubers → Run workflow**. Progress is saved
in `backfill_state.json` after every batch of 10, so if a run stops (rate
limit, expired session), just run it again and it resumes. Default per-run
limit is 200 posts; expect several runs.

## Local test

```bash
pip install -r requirements.txt
IG_SESSION="$(cat session.json)" python main.py --dry-run
```
