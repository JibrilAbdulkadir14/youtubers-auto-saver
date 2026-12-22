#!/usr/bin/env python3
"""One-time bulk copy: YouTubers (ordered) -> YouTubers.

Uses backfill_ids.json: ALL 1,014 posts from 'YouTubers (ordered)'
(snapshot 2026-12-01), sorted OLDEST first. Instagram shows the most
recently added post at the top of a collection, so adding oldest
first leaves the finished collection reading newest -> oldest.
The 8 source posts that were already in 'YouTubers' are removed
first by remove_overlap.py, so nothing sits out of order.

Auth is identical to main.py: IG_SESSION preferred, IG_USERNAME +
IG_PASSWORD fallback. Credentials come from the environment /
GitHub Secrets only.

Progress is tracked in backfill_state.json (committed back by the
workflow), so a stopped or rate-limited run resumes where it left
off instead of starting over. Batches are small and spaced out to
reduce the chance of Instagram flagging the account; expect the
full 1,014-post backfill to take several runs / hours, not minutes.
"""
import argparse, json, os, sys, time
from pathlib import Path

HERE = Path(__file__).parent
IDS_PATH = HERE / "backfill_ids.json"
PROGRESS_PATH = HERE / "backfill_state.json"
COLLECTION_NAME = "YouTubers"
BATCH = 10
DELAY_BETWEEN_BATCHES_S = 20


from ig_client import login, find_collection_pk


def add_to_collection(cl, collection_pk, media_id):
    """instagrapi 3.x: media_save(media_id, collection_pk)."""
    return cl.media_save(media_id, collection_pk)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="Max posts this run (0 = all remaining)")
    args = ap.parse_args()

    items = json.loads(IDS_PATH.read_text())
    progress = {"done_ids": []}
    if PROGRESS_PATH.exists():
        progress = json.loads(PROGRESS_PATH.read_text())
    done = set(progress.get("done_ids", []))
    todo = [it for it in items if it["media_id"] not in done]
    if args.limit:
        todo = todo[: args.limit]
    print(f"{len(done)} already done, {len(todo)} to add this run, {len(items)} total.")

    if args.dry_run:
        for it in todo[:20]:
            print("would add", it["created_at"], it["username"], it["permalink"])
        return

    if not PROGRESS_PATH.exists():
        PROGRESS_PATH.write_text(json.dumps({"done_ids": []}, indent=1))
    cl = login()
    collection_id = find_collection_pk(cl, COLLECTION_NAME)

    added = 0
    for i in range(0, len(todo), BATCH):
        batch = todo[i : i + BATCH]
        for it in batch:
            try:
                add_to_collection(cl, collection_id, it["media_id"])
                done.add(it["media_id"])
                added += 1
                print(f"added {added}: {it['created_at']} @{it['username']} {it['permalink']}", flush=True)
            except Exception as e:
                print(f"FAILED {it['media_id']} ({it['permalink']}): {e}", file=sys.stderr)
                # Stop the run on the first failure -- likely a rate
                # limit or challenge. Progress so far is saved below.
                PROGRESS_PATH.write_text(json.dumps({"done_ids": sorted(done)}, indent=1))
                raise SystemExit(f"Stopped after {added} adds. Re-run to resume.")
            time.sleep(2)
        PROGRESS_PATH.write_text(json.dumps({"done_ids": sorted(done)}, indent=1))
        if i + BATCH < len(todo):
            time.sleep(DELAY_BETWEEN_BATCHES_S)

    PROGRESS_PATH.write_text(json.dumps({"done_ids": sorted(done)}, indent=1))
    print(f"Done this run: {added} added, {len(done)}/{len(items)} total complete.")


if __name__ == "__main__":
    main()
