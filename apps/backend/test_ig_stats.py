"""
Test IG API endpoints for statistics — run on VPS:
  cd /root/scale-lab && python3 apps/backend/test_ig_stats.py
"""
import asyncio
import json
import sys
sys.path.insert(0, "apps/backend")

from app.db import AsyncSessionLocal
from app.models.compte import Compte
from app.services.ig_api import IGApiClient
from sqlalchemy import select

HANDLE = "garcia.cass28"


async def main():
    async with AsyncSessionLocal() as db:
        q = select(Compte).where(Compte.handle == HANDLE)
        r = await db.execute(q)
        compte = r.scalar_one_or_none()
        if not compte:
            print(f"❌ Compte @{HANDLE} non trouvé")
            return

        sd = compte.session_data or {}
        ds_user_id = sd.get("ds_user_id", "")
        print(f"✅ Compte: @{HANDLE}")
        print(f"   ds_user_id: {ds_user_id}")
        print(f"   authorization: {(sd.get('authorization') or '')[:40]}...")
        print(f"   sessionid: {(sd.get('sessionid') or '')[:20]}...")
        print()

        client = IGApiClient._from_session(sd)

        # ── Test 1: get_user_info ──────────────────────────────────
        print("=" * 60)
        print("TEST 1: /api/v1/users/{pk}/info/")
        print("=" * 60)
        try:
            info = await client.get_user_info(ds_user_id)
            print(json.dumps(info, indent=2, default=str)[:2000])
        except Exception as e:
            print(f"❌ Error: {e}")
        print()

        # ── Test 2: account_organic_insights ───────────────────────
        print("=" * 60)
        print("TEST 2: /api/v1/insights/account_organic_insights/")
        print("=" * 60)
        try:
            raw = await client._get("/api/v1/insights/account_organic_insights/", {
                "ig_user_id": str(ds_user_id),
                "interval": "week",
            })
            print(json.dumps(raw, indent=2, default=str)[:3000])
        except Exception as e:
            print(f"❌ Error: {type(e).__name__}: {e}")
        print()

        # ── Test 3: user feed (get recent posts) ──────────────────
        print("=" * 60)
        print("TEST 3: /api/v1/feed/user/{pk}/ (3 posts)")
        print("=" * 60)
        media_pks = []
        try:
            feed = await client._get(f"/api/v1/feed/user/{ds_user_id}/", {"count": 3})
            items = feed.get("items", [])
            print(f"Got {len(items)} items")
            for item in items[:3]:
                pk = item.get("pk", item.get("id", ""))
                media_pks.append(str(pk))
                code = item.get("code", "")
                mt = item.get("media_type", 0)
                likes = item.get("like_count", 0)
                comments = item.get("comment_count", 0)
                views = item.get("play_count", item.get("video_view_count", 0))
                caption_text = (item.get("caption") or {}).get("text", "")[:60]
                print(f"  - pk={pk} code={code} type={mt} likes={likes} comments={comments} views={views}")
                print(f"    caption: {caption_text}")
        except Exception as e:
            print(f"❌ Error: {type(e).__name__}: {e}")
        print()

        # ── Test 4: media info (details of one post) ──────────────
        if media_pks:
            print("=" * 60)
            print(f"TEST 4: /api/v1/media/{media_pks[0]}/info/")
            print("=" * 60)
            try:
                media_info = await client._get(f"/api/v1/media/{media_pks[0]}/info/")
                items = media_info.get("items", [])
                if items:
                    item = items[0]
                    print(f"  like_count: {item.get('like_count')}")
                    print(f"  comment_count: {item.get('comment_count')}")
                    print(f"  play_count: {item.get('play_count')}")
                    print(f"  video_view_count: {item.get('video_view_count')}")
                    print(f"  reshare_count: {item.get('reshare_count')}")
                    print(f"  view_count: {item.get('view_count')}")
                    print(f"  impression_count: {item.get('impression_count')}")
                    print(f"  media_type: {item.get('media_type')}")
                    print(f"  has_liked: {item.get('has_liked')}")
                    # Print all top-level keys
                    print(f"  all keys: {sorted(item.keys())[:30]}")
                else:
                    print("  No items returned")
            except Exception as e:
                print(f"❌ Error: {type(e).__name__}: {e}")
            print()

        # ── Test 5: media_organic_insights (per-post insights) ────
        if media_pks:
            print("=" * 60)
            print(f"TEST 5: /api/v1/insights/media_organic_insights/{media_pks[0]}/")
            print("=" * 60)
            try:
                raw = await client._get(f"/api/v1/insights/media_organic_insights/{media_pks[0]}/", {
                    "ig_sig_key_version": "4",
                })
                print(json.dumps(raw, indent=2, default=str)[:3000])
            except Exception as e:
                print(f"❌ Error: {type(e).__name__}: {e}")
            print()

        # ── Test 6: account_insights alternative endpoints ────────
        print("=" * 60)
        print("TEST 6: /api/v1/users/{pk}/info/ — full raw response")
        print("=" * 60)
        try:
            raw = await client._get(f"/api/v1/users/{ds_user_id}/info/")
            user = raw.get("user", {})
            # Print interesting stats fields
            stat_keys = [k for k in user.keys() if any(x in k.lower() for x in
                         ["count", "follower", "following", "media", "view", "reach",
                          "impression", "engagement", "profile", "click", "visit"])]
            print(f"  Stats-related keys: {stat_keys}")
            for k in stat_keys:
                print(f"    {k}: {user[k]}")
        except Exception as e:
            print(f"❌ Error: {type(e).__name__}: {e}")
        print()

        # ── Test 7: profile insights endpoint ─────────────────────
        print("=" * 60)
        print("TEST 7: /api/v1/users/{pk}/insights/ (alternative)")
        print("=" * 60)
        try:
            raw = await client._get(f"/api/v1/users/{ds_user_id}/insights/")
            print(json.dumps(raw, indent=2, default=str)[:2000])
        except Exception as e:
            print(f"❌ Error: {type(e).__name__}: {e}")
        print()

        # ── Test 8: graph QL approach ─────────────────────────────
        print("=" * 60)
        print("TEST 8: /api/v1/feed/reels_tray/ (story tray)")
        print("=" * 60)
        try:
            raw = await client._get("/api/v1/feed/reels_tray/")
            tray = raw.get("tray", [])
            print(f"  Got {len(tray)} stories in tray")
            # Find our user's stories
            for s in tray:
                if str(s.get("user", {}).get("pk", "")) == str(ds_user_id):
                    print(f"  Own stories: {len(s.get('items', []))} items")
                    break
        except Exception as e:
            print(f"❌ Error: {type(e).__name__}: {e}")


asyncio.run(main())
