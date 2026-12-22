#!/usr/bin/env python3
"""Remove the 8 'YouTubers (ordered)' posts that are already in the
collaborative 'YouTubers' collection, so backfill.py can re-add all
1,014 posts in clean oldest -> newest order.

The 8 posts are listed in overlap_ids.json (7 that overlapped when
the collections were compared on 2026-12-01, plus the Apr 20, 2026
@elenataber reel added as a web test).

Removal uses instagrapi 3.x media_unsave(media_id, collection_pk).
Whether that removes a post ONLY from the named collection (leaving
it in Saved and in 'YouTubers (ordered)') on a collaborative
collection is UNPROVEN -- that is what the one-post test is for:

    python remove_overlap.py --limit 1 --confirm

then verify before removing the rest: the post must be gone from
'YouTubers' but still present in Saved / 'YouTubers (ordered)'.
If it disappeared from Saved entirely, STOP -- the route is wrong.

Without --confirm this script only prints what it would remove.
"""
import argparse, json, sys, time
from pathlib import Path

from ig_client import login, find_collection_pk

HERE = Path(__file__).parent
IDS_PATH = HERE / "overlap_ids.json"
COLLECTION_NAME = "YouTubers"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="Max posts to remove (0 = all)")
    ap.add_argument("--confirm", action="store_true", help="Actually remove (default is dry-run)")
    args = ap.parse_args()

    items = json.loads(IDS_PATH.read_text())
    todo = items[: args.limit] if args.limit else items
    print(f"{len(todo)} post(s) targeted for removal from {COLLECTION_NAME!r}:")
    for it in todo:
        print(" ", it["created_at"], f"@{it['username']}", it["permalink"])
    if not args.confirm:
        print("Dry run only -- pass --confirm to remove.")
        return

    cl = login()
    collection_pk = find_collection_pk(cl, COLLECTION_NAME)
    removed = 0
    for it in todo:
        try:
            ok = cl.media_unsave(it["media_id"], collection_pk)
        except Exception as e:
            print(f"FAILED {it['media_id']} ({it['permalink']}): {e}", file=sys.stderr)
            raise SystemExit(f"Stopped after {removed} removals.")
        print(f"removed {removed + 1}: {it['permalink']} (api ok={ok})", flush=True)
        removed += 1
        time.sleep(2)
    print(f"Done: {removed} removed.")


if __name__ == "__main__":
    main()
