#!/usr/bin/env python3
"""Scan posts and Reels from CREATORS (using a persistent resumable/incremental
catalog cache to avoid HTTP 429), deduplicate against the YouTubers collection,
and add the oldest missing posts first so Instagram displays the collection in
newest-to-oldest order.
"""
import argparse
import logging
import os
import sys
import time
from typing import Iterable, Mapping, Optional, Sequence

from config import (
    COLLECTION_NAME,
    CREATORS,
    DEFAULT_MAX_SCAN_PAGES,
    DEFAULT_SCHEDULED_LIMIT,
    MAX_SAVES_PER_RUN,
    RATE_LIMIT_COOLDOWN_HOURS,
)
from ig_client import (
    InstagramCollectionSync,
    Post,
    RateLimitStop,
    SafetyStop,
    ScanBudgetReached,
    SyncCache,
    login,
    parse_utc_timestamp,
    safe_exception,
)


def plan_missing_posts(
    creator_posts: Mapping[str, Iterable[Post]],
    existing_collection: Sequence[Post],
    expected_creators: Sequence[str] = CREATORS,
    ignored_ids: Iterable[str] = (),
) -> list[Post]:
    """Deduplicate across all watched creators and existing collection items,
    returning missing posts sorted oldest-first (so newest lands on top).
    """
    if set(creator_posts.keys()) != set(expected_creators):
        raise SafetyStop("Creator scan is incomplete; no posts were added.")

    existing_ids = {post.pk for post in existing_collection} | set(ignored_ids)
    unique_sources: dict[str, Post] = {}
    for username in expected_creators:
        for post in creator_posts[username]:
            prev = unique_sources.get(post.pk)
            if prev is not None and prev.taken_at != post.taken_at:
                raise SafetyStop(f"Conflicting timestamps for collab/shared post {post.pk}.")
            if prev is None:
                unique_sources[post.pk] = post

    missing = [post for post in unique_sources.values() if post.pk not in existing_ids]
    return sorted(missing, key=lambda post: (post.taken_at, int(post.pk)))


def apply_batch(
    pending: Sequence[Post],
    existing_collection: Sequence[Post],
    save_one,
    limit: int,
) -> int:
    """Save up to `limit` oldest missing posts first, preventing duplicates."""
    if not 1 <= limit <= MAX_SAVES_PER_RUN:
        raise SafetyStop(f"The per-run limit must be between 1 and {MAX_SAVES_PER_RUN} posts.")

    present_ids = {post.pk for post in existing_collection}
    added = 0
    for post in pending:
        if added >= limit:
            break
        if post.pk in present_ids:
            raise SafetyStop(f"Post {post.pk} is already present in '{COLLECTION_NAME}'; stopped.")
        outcome = save_one(post)
        if outcome == "skipped":
            continue
        if not outcome:
            raise SafetyStop(
                f"Instagram did not confirm saving post {post.pk} (@{post.username}). "
                "Inspect the collection before retrying."
            )
        present_ids.add(post.pk)
        added += 1
        print(f"Saved {added}: @{post.username} {post.pk} ({post.taken_at.isoformat()})", flush=True)
    return added


def print_cache_report(cache: SyncCache, expected_creators: Sequence[str] = CREATORS) -> None:
    """Read-only offline summary of cached creator catalogs sorted by oldest first post."""
    rows = []
    missing_creators = []
    for username in expected_creators:
        entry = cache.creator_entry(username)
        posts_map = entry.get("posts") or {}
        dts = [dt for iso in posts_map.values() if (dt := parse_utc_timestamp(iso)) is not None]
        if not dts:
            missing_creators.append(username)
            continue
        rows.append((min(dts), max(dts), len(dts), username))

    rows.sort(key=lambda item: (item[0], item[3]))
    print(f"Offline cache report ({len(rows)}/{len(expected_creators)} creators cached):", flush=True)
    for rank, (oldest, newest, count, username) in enumerate(rows, start=1):
        print(
            f"{rank:2d}. @{username}: first post {oldest.strftime('%Y-%m-%d')} "
            f"(latest {newest.strftime('%Y-%m-%d')}, {count} posts)",
            flush=True,
        )
    if missing_creators:
        print(f"Not yet cached: {', '.join('@' + u for u in missing_creators)}", flush=True)


def run(argv=None):
    parser = argparse.ArgumentParser(
        description="Scan creators' posts & Reels, deduplicate, and save oldest missing first to YouTubers"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="save up to --limit missing posts (default without --apply is read-only preview)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="explicit read-only preview alias",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_SCHEDULED_LIMIT,
        help=f"maximum additions per run (1-{MAX_SAVES_PER_RUN})",
    )
    parser.add_argument(
        "--cache-file",
        default="",
        help="path to persistent JSON catalog/collection cache across runs",
    )
    parser.add_argument(
        "--max-scan-pages",
        type=int,
        default=0,
        help="optional proactive page-request budget per run (0 = scan completely in one run)",
    )
    parser.add_argument(
        "--max-scan-minutes",
        type=int,
        default=0,
        help="optional wall-clock scan budget in minutes so large initial backfills checkpoint before overlapping staggered schedules",
    )
    parser.add_argument(
        "--rescan-collection",
        action="store_true",
        help="clear only the cached collection snapshot and re-paginate YouTubers from scratch (keeps creator catalogs)",
    )
    parser.add_argument(
        "--full-rescan",
        action="store_true",
        help="clear cached creator/collection catalogs and re-paginate from scratch",
    )
    parser.add_argument(
        "--cache-report",
        action="store_true",
        help="print offline creator timeline report from --cache-file without contacting Instagram",
    )
    parser.add_argument(
        "--ignore-cooldown",
        action="store_true",
        help="ignore active IG_COOLDOWN_UNTIL or cached 429 cooldown window",
    )
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= MAX_SAVES_PER_RUN:
        raise SafetyStop(f"The per-run limit must be between 1 and {MAX_SAVES_PER_RUN} posts.")
    if args.max_scan_pages < 0:
        raise SafetyStop("--max-scan-pages must be 0 or greater.")

    should_apply = args.apply and not args.dry_run
    cache: Optional[SyncCache] = SyncCache(args.cache_file) if args.cache_file else None
    if args.cache_report:
        if cache is None:
            raise SafetyStop("--cache-report requires --cache-file.")
        print_cache_report(cache, CREATORS)
        return
    max_pages: Optional[int] = args.max_scan_pages if args.max_scan_pages > 0 else None
    max_seconds: Optional[float] = (args.max_scan_minutes * 60.0) if args.max_scan_minutes > 0 else None

    if not args.ignore_cooldown:
        env_cd = os.environ.get("IG_COOLDOWN_UNTIL")
        active_cd = (
            cache.active_cooldown(env_cooldown=env_cd)
            if cache is not None
            else parse_utc_timestamp(env_cd)
        )
        if active_cd is not None:
            from datetime import datetime, timezone

            if active_cd > datetime.now(timezone.utc):
                print(
                    f"Cooldown active until {active_cd.isoformat()}; skipping run without "
                    "contacting Instagram so rate limits recover cleanly.",
                    flush=True,
                )
                return

    if cache is not None and args.full_rescan:
        print("Clearing cached catalogs (--full-rescan requested).", flush=True)
        cache.reset_for_full_rescan()
    elif cache is not None and args.rescan_collection:
        print(
            f"Clearing cached '{COLLECTION_NAME}' collection snapshot (--rescan-collection requested).",
            flush=True,
        )
        cache.reset_collection()

    try:
        cl = login()
        sync = InstagramCollectionSync(cl, cache=cache, max_scan_pages=max_pages, max_scan_seconds=max_seconds)
        meta = sync.find_collection_meta(COLLECTION_NAME)
        meta_fetched_at = time.monotonic()
        collection_id = str(meta["collection_id"])
        reported_count = meta.get("collection_media_count")

        if cache is not None:
            ordered_creators = sorted(
                CREATORS,
                key=lambda u: bool(
                    cache.creator_entry(u).get("feed_complete")
                    and cache.creator_entry(u).get("reels_complete")
                ),
            )
        else:
            ordered_creators = list(CREATORS)
        creator_posts = {username: sync.user_posts_and_reels(username) for username in ordered_creators}
        if (time.monotonic() - meta_fetched_at) >= 60.0:
            meta = sync.find_collection_meta(COLLECTION_NAME)
            reported_count = meta.get("collection_media_count")
        existing = sync.collection_posts(
            collection_id,
            COLLECTION_NAME,
            reported_count=reported_count if isinstance(reported_count, int) else None,
        )
        unsaveable = cache.unsaveable_ids() if cache is not None else set()
        pending = plan_missing_posts(creator_posts, existing, CREATORS, ignored_ids=unsaveable)

        total_unique = len({p.pk for posts in creator_posts.values() for p in posts})
        print(
            f"{COLLECTION_NAME} ({collection_id}): {len(existing)} existing in collection, "
            f"{total_unique} unique across {len(CREATORS)} creators, {len(pending)} missing/pending.",
            flush=True,
        )

        if not should_apply:
            for post in pending[:10]:
                print(f"[preview] oldest missing: @{post.username} {post.pk} ({post.taken_at.isoformat()})", flush=True)
            print("Read-only preview: no posts were added.", flush=True)
            return

        if not pending:
            print("Already up to date: no missing posts to add.", flush=True)
            return

        added = apply_batch(
            pending,
            existing,
            lambda post: sync.save_to_collection(collection_id, post),
            args.limit,
        )
        print(
            f"Done: added {added} oldest missing post(s) to '{COLLECTION_NAME}', "
            f"{len(pending) - added} remaining.",
            flush=True,
        )
    except ScanBudgetReached as exc:
        done_creators = cache.completed_creator_count(CREATORS) if cache is not None else 0
        print(
            f"Paused large initial catalog scan cleanly ({exc}; "
            f"{done_creators}/{len(CREATORS)} creators complete) so runs never overlap schedules. "
            "Progress is saved in cache; next run will resume automatically.",
            flush=True,
        )
        return
    except RateLimitStop:
        if cache is not None:
            until = cache.set_cooldown(RATE_LIMIT_COOLDOWN_HOURS)
            print(
                f"Saved scan progress and set automatic {RATE_LIMIT_COOLDOWN_HOURS}h cooldown "
                f"until {until.isoformat()} to let the account recover.",
                file=sys.stderr,
                flush=True,
            )
        raise


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        run()
    except SafetyStop as exc:
        print(f"STOPPED: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(
            f"STOPPED: Instagram access failed ({safe_exception(exc)}); no automatic retry.",
            file=sys.stderr,
        )
        sys.exit(1)
