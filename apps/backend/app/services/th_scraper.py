"""Threads Private API scraper client — uses IG scraper sessions.

Threads shares the same auth as IG (same bearer IGT:2, same sessionid).
So we reuse IG scraper Compte sessions but hit Threads-specific endpoints.

Endpoints (from binary analysis):
  - text_feed/{uid}/profile/        → user posts
  - feed/text_post_app_timeline/    → home timeline
  - users/search/                   → search users (same as IG)
  - media/{id}/comments/            → comments on a thread
  - friendships/{uid}/following/    → following list (same as IG)

Usage:
    client = await ThreadsScraperClient.from_db(db)
    posts = await client.get_user_threads("12345678")
    users = await client.search_users("nike")
"""

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import httpx

logger = logging.getLogger("th_scraper")

TH_BASE = "https://i.instagram.com"
# Threads uses the SAME App ID as IG (confirmed from binary analysis)
TH_APP_ID = "124024574287414"


@dataclass
class ThreadsScraperClient:
    """API client for Threads private API using IG scraper sessions + Scrapigo proxy."""

    authorization: str
    mid: str
    ig_did: str
    ds_user_id: str
    user_agent: str
    www_claim: str = "0"
    extra_headers: dict = field(default_factory=dict)

    # Scraper account tracking
    account_id: UUID | None = None
    proxy_url: str | None = None

    # ── Factory ──────────────────────────────────────────────────────────

    @classmethod
    def from_compte(cls, compte) -> "ThreadsScraperClient | None":
        """Build Threads client from an IG scraper Compte.

        Since Threads inherits the IG session via SSO, we use the same
        session_data from IG scraper accounts.
        """
        session = compte.session_data
        if not session or not session.get("authorization"):
            return None

        www_claim = "0"
        claims_raw = session.get("logging_claims", "")
        if claims_raw:
            try:
                claims = json.loads(claims_raw) if isinstance(claims_raw, str) else claims_raw
                ds = session.get("ds_user_id", "")
                www_claim = claims.get(ds, "0")
            except (json.JSONDecodeError, AttributeError):
                pass

        # Barcelona user agent (Threads app) instead of Instagram
        ua = session.get("user_agent", "")
        # Convert IG UA to Threads (Barcelona) UA
        th_ua = ua.replace("Instagram ", "Barcelona ") if "Instagram" in ua else (
            "Barcelona 448.0.0.29.66 (iPhone12,1; iOS 16.5; fr_FR; fr; "
            "scale=3.00; 828x1792; 1071656538) AppleWebKit/420+"
        )

        return cls(
            authorization=session.get("authorization", ""),
            mid=session.get("mid", ""),
            ig_did=session.get("ig_did", session.get("unique_id", "")),
            ds_user_id=session.get("ds_user_id", ""),
            user_agent=th_ua,
            www_claim=www_claim,
            extra_headers=session.get("request_headers", {}),
            account_id=compte.id,
        )

    @classmethod
    async def from_db(
        cls,
        db,
        account_id: UUID | None = None,
        exclude_ids: list[UUID] | None = None,
    ) -> "ThreadsScraperClient | None":
        """Pick an IG scraper compte and build a Threads client.

        Threads uses the same session as IG, so we query IG scrapers.
        """
        from sqlalchemy import select
        from app.models.compte import Compte

        if account_id:
            compte = await db.get(Compte, account_id)
        else:
            stmt = (
                select(Compte)
                .where(
                    Compte.is_scraper.is_(True),
                    Compte.plateforme == "ig",  # IG session = Threads session
                    Compte.status == "ok",
                    Compte.session_data.isnot(None),
                )
                .order_by(Compte.updated_at.asc().nullsfirst())
                .limit(1)
            )
            if exclude_ids:
                stmt = stmt.where(Compte.id.notin_(exclude_ids))
            result = await db.execute(stmt)
            compte = result.scalar_one_or_none()

        if not compte:
            logger.warning("th_scraper: no active IG scraper for Threads")
            return None

        client = cls.from_compte(compte)
        if not client:
            logger.warning("th_scraper: invalid session for @%s", compte.handle)
            return None

        # Attach Scrapigo proxy
        from app.services.scrapigo import get_scrapigo_client
        scrapigo = await get_scrapigo_client()
        if scrapigo:
            env = compte.env or {}
            country = env.get("proxy_country", "FR")
            proxy = await scrapigo.get_proxy_for_account(
                account_id=str(compte.id),
                country=country,
            )
            if proxy:
                client.proxy_url = proxy.url
                logger.info("th_scraper: @%s → proxy %s:%d (%s)",
                            compte.handle, proxy.host, proxy.port, country)
        else:
            logger.warning("th_scraper: Scrapigo non configuré, requêtes sans proxy")

        return client

    # ── HTTP ─────────────────────────────────────────────────────────────

    def _headers(self) -> dict:
        """Build request headers matching a Threads (Barcelona) client."""
        h = {
            "User-Agent": self.user_agent,
            "Authorization": self.authorization,
            "X-IG-App-ID": TH_APP_ID,
            "X-IG-Device-ID": self.ig_did,
            "X-MID": self.mid,
            "X-IG-WWW-Claim": self.www_claim,
            "X-IG-Connection-Type": "WiFi",
            "X-IG-App-Locale": "fr_FR",
            "X-IG-Device-Locale": "fr_FR",
            "X-IG-Timezone-Offset": "3600",
            "Accept-Language": "fr-FR,fr;q=0.9",
            "X-IG-Capabilities": "36r/Bw==",
            "X-IG-Connection-Speed": "3700kbps",
            "X-Bloks-Version-Id": "85a53ac59f5ac1faab02cfbf1155266ef84037c7228ef176da7de1342b675612",
            "Accept-Encoding": "gzip, deflate",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        }
        for k, v in self.extra_headers.items():
            if k not in h:
                h[k] = v
        return h

    async def _get(self, path: str, params: dict | None = None, retries: int = 2) -> dict:
        """GET request through Scrapigo proxy with retry on 429."""
        proxy = self.proxy_url
        for attempt in range(retries + 1):
            async with httpx.AsyncClient(
                timeout=20,
                verify=False,
                proxy=proxy,
            ) as client:
                resp = await client.get(
                    f"{TH_BASE}{path}",
                    headers=self._headers(),
                    params=params,
                )
                if resp.status_code in (401, 403):
                    await self._mark_expired(f"session expired ({resp.status_code})")
                    resp.raise_for_status()
                elif resp.status_code == 429:
                    if attempt < retries:
                        wait = int(resp.headers.get("Retry-After", 3 + attempt * 2))
                        logger.info("th_scraper: 429 on %s, retry %d/%d in %ds",
                                    path, attempt + 1, retries, wait)
                        await asyncio.sleep(wait)
                        continue
                    await self._mark_rate_limited()
                resp.raise_for_status()
                return resp.json()

    async def _post(self, path: str, data: dict | None = None) -> dict:
        """POST request through proxy."""
        headers = self._headers()
        proxy = self.proxy_url
        body = "signed_body=NOSIG." + json.dumps(data or {}, separators=(",", ":"))
        async with httpx.AsyncClient(
            timeout=20,
            verify=False,
            proxy=proxy,
        ) as client:
            resp = await client.post(
                f"{TH_BASE}{path}",
                content=body,
                headers=headers,
            )
            if resp.status_code in (401, 403):
                await self._mark_expired(f"session expired ({resp.status_code})")
            elif resp.status_code == 429:
                await self._mark_rate_limited()
            resp.raise_for_status()
            return resp.json()

    # ── Status tracking ──────────────────────────────────────────────────

    async def _mark_expired(self, error: str):
        if not self.account_id:
            return
        try:
            from app.db import AsyncSessionLocal
            from app.models.compte import Compte
            async with AsyncSessionLocal() as db:
                compte = await db.get(Compte, self.account_id)
                if compte:
                    compte.status = "expired"
                    await db.commit()
                    logger.info("th_scraper: marked @%s as expired (%s)", compte.handle, error)
        except Exception as e:
            logger.warning("th_scraper: failed to mark %s expired: %s", self.account_id, e)

    async def _mark_rate_limited(self):
        if not self.account_id:
            return
        try:
            from app.db import AsyncSessionLocal
            from app.models.compte import Compte
            async with AsyncSessionLocal() as db:
                compte = await db.get(Compte, self.account_id)
                if compte:
                    compte.status = "rate_limited"
                    await db.commit()
                    logger.info("th_scraper: marked @%s as rate_limited", compte.handle)
        except Exception as e:
            logger.warning("th_scraper: failed to mark %s rate_limited: %s", self.account_id, e)

    # ── API: User info ───────────────────────────────────────────────────

    async def verify(self) -> dict:
        """Verify session is valid (uses IG endpoint, works for both)."""
        try:
            data = await self._get(f"/api/v1/users/{self.ds_user_id}/info/")
            user = data.get("user", {})
            return {
                "ok": True,
                "user": {
                    "pk": user.get("pk"),
                    "username": user.get("username"),
                    "full_name": user.get("full_name"),
                },
            }
        except httpx.HTTPStatusError as e:
            return {"ok": False, "error": f"HTTP {e.response.status_code}"}
        except Exception as e:
            return {"ok": False, "error": str(e)[:100]}

    async def get_user_info(self, user_pk: str) -> dict | None:
        """Get user profile info (same IG endpoint)."""
        data = await self._get(f"/api/v1/users/{user_pk}/info/")
        user = data.get("user")
        if not user:
            return None
        return {
            "pk": str(user.get("pk", "")),
            "username": user.get("username", ""),
            "full_name": user.get("full_name", ""),
            "biography": user.get("biography", ""),
            "profile_pic_url": user.get("profile_pic_url", ""),
            "is_verified": user.get("is_verified", False),
            "is_private": user.get("is_private", False),
            "follower_count": user.get("follower_count", 0),
            "following_count": user.get("following_count", 0),
        }

    async def search_users(self, query: str, count: int = 10) -> list[dict]:
        """Search users (same IG endpoint, works for Threads too)."""
        data = await self._get(
            "/api/v1/users/search/",
            params={"q": query, "count": count},
        )
        users = data.get("users", [])
        return [
            {
                "pk": str(u.get("pk", "")),
                "username": u.get("username", ""),
                "full_name": u.get("full_name", ""),
                "profile_pic_url": u.get("profile_pic_url", ""),
                "is_verified": u.get("is_verified", False),
                "is_private": u.get("is_private", False),
                "follower_count": u.get("follower_count"),
            }
            for u in users
        ]

    # ── API: Threads feed ────────────────────────────────────────────────

    async def get_user_threads(self, user_pk: str, max_id: str | None = None) -> dict:
        """Get user's Threads posts via text_feed/{uid}/profile/.

        Returns:
            {
                "threads": [...],
                "more_available": bool,
                "next_max_id": str | None,
            }
        """
        params = {}
        if max_id:
            params["max_id"] = max_id
        data = await self._get(f"/api/v1/text_feed/{user_pk}/profile/", params)
        return {
            "threads": data.get("threads", []),
            "more_available": data.get("more_available", False),
            "next_max_id": data.get("next_max_id"),
        }

    async def get_user_threads_all(self, user_pk: str, max_posts: int = 30) -> list[dict]:
        """Fetch up to max_posts threads, handling pagination.

        Returns flat list of thread_items (each containing a 'post' dict).
        """
        all_items = []
        max_id = None

        while len(all_items) < max_posts:
            result = await self.get_user_threads(user_pk, max_id=max_id)
            threads = result.get("threads", [])
            if not threads:
                break

            for thread in threads:
                for item in thread.get("thread_items", []):
                    post = item.get("post", {})
                    if post:
                        all_items.append(post)
                        if len(all_items) >= max_posts:
                            break
                if len(all_items) >= max_posts:
                    break

            if not result.get("more_available"):
                break
            max_id = result.get("next_max_id")
            await asyncio.sleep(1)

        return all_items

    async def get_timeline(self, max_id: str | None = None) -> dict:
        """Get home timeline (feed/text_post_app_timeline/)."""
        params = {}
        if max_id:
            params["max_id"] = max_id
        return await self._get("/api/v1/feed/text_post_app_timeline/", params)

    async def get_following_timeline(self, max_id: str | None = None) -> dict:
        """Get following-only timeline."""
        params = {}
        if max_id:
            params["max_id"] = max_id
        return await self._get("/api/v1/feed/text_post_app_timeline/following/", params)

    # ── API: Thread detail ───────────────────────────────────────────────

    async def get_thread(self, media_id: str) -> dict:
        """Get a single thread with all replies."""
        return await self._get(f"/api/v1/text_feed/{media_id}/single_thread/")

    # ── API: Following list (for discovery) ──────────────────────────────

    async def get_following(self, user_pk: str, count: int = 50, max_id: str | None = None) -> dict:
        """Get following list (same IG endpoint)."""
        params = {"count": count}
        if max_id:
            params["max_id"] = max_id
        data = await self._get(f"/api/v1/friendships/{user_pk}/following/", params)
        return {
            "users": data.get("users", []),
            "has_more": data.get("big_list", False) or data.get("has_more", False),
            "next_max_id": data.get("next_max_id"),
        }

    # ── Helpers for scan ─────────────────────────────────────────────────

    def extract_thread_post(self, post: dict) -> dict | None:
        """Extract relevant data from a Threads post for Inspiration storage.

        Threads posts are primarily text-based but can include images.
        Returns a normalized dict ready for Inspiration creation.
        """
        pk = str(post.get("pk", ""))
        if not pk:
            return None

        # Caption / text content
        caption_obj = post.get("caption") or {}
        text = caption_obj.get("text", "") if isinstance(caption_obj, dict) else ""

        # Thread-specific metadata
        tpai = post.get("text_post_app_info", {}) or {}

        # Media (optional on Threads — many posts are text-only)
        media_type = post.get("media_type", 0)  # 1=photo, 2=video, 8=carousel
        thumb = ""
        candidates = post.get("image_versions2", {}).get("candidates", [])
        if candidates:
            thumb = candidates[0].get("url", "")

        video_url = None
        if post.get("video_versions"):
            video_url = post["video_versions"][0].get("url")

        carousel = None
        if post.get("carousel_media"):
            carousel = [
                c.get("image_versions2", {}).get("candidates", [{}])[0].get("url", "")
                for c in post["carousel_media"]
                if c.get("image_versions2", {}).get("candidates")
            ]

        # Determine media type for Threads
        if media_type == 8:
            mt = "carousel"
        elif media_type == 2 or video_url:
            mt = "video"
        elif media_type == 1 and thumb:
            mt = "photo"
        else:
            mt = "text"  # Text-only thread

        # Shortcode
        code = post.get("code", "")

        # Build URL
        url = f"https://www.threads.net/t/{code}" if code else ""

        # User info
        user = post.get("user", {})

        return {
            "pk": pk,
            "code": code,
            "url": url,
            "media_type": mt,
            "text": text,
            "thumbnail_url": thumb,
            "video_url": video_url,
            "carousel_urls": carousel,
            "taken_at": post.get("taken_at", 0),
            "likes": post.get("like_count", 0) or 0,
            "comments": tpai.get("direct_reply_count", 0),
            "reposts": tpai.get("repost_count", 0),
            "quotes": tpai.get("quote_count", 0),
            "shares": tpai.get("share_count", 0) or 0,
            "is_reply": tpai.get("is_reply", False),
            "user_pk": str(user.get("pk", "")),
            "username": user.get("username", ""),
        }
