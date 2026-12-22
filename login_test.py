#!/usr/bin/env python3
"""Login-only check: proves the configured auth (IG_SESSION
preferred, else IG_USERNAME + IG_PASSWORD) can sign in and read
the account's collections. Touches nothing on Instagram.
"""
from ig_client import find_collection_pk, login

cl = login()
pk = find_collection_pk(cl, "YouTubers")
print(f"Found 'YouTubers' collection (pk={pk}). Auth is working.")
