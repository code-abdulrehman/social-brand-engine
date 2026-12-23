import hashlib
import os
import uuid
from typing import Any, Dict, List, Optional

import httpx

from app.database import get_db


class DiscordNotifier:
    def __init__(self):
        self.webhook_url = os.getenv("DISCORD_WEBHOOK_URL", "")
        self.enabled = os.getenv("DISCORD_ENABLED", "true").lower() == "true"
        self._initialized = False
        self._recent_keys: set = set()

    async def initialize(self):
        self._initialized = True
        # Load recent dedup keys from database
        try:
            with get_db() as conn:
                rows = conn.execute(
                    "SELECT dedup_key FROM notification_dedup WHERE sent_at > datetime('now', '-24 hours')"
                ).fetchall()
                self._recent_keys = {row["dedup_key"] for row in rows}
        except Exception:
            pass

    def _dedup_key(self, title: str, brand: str, platform: str) -> str:
        raw = f"{title}|{brand}|{platform}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def _is_duplicate(self, dedup_key: str) -> bool:
        return dedup_key in self._recent_keys

    def _record_dedup(self, dedup_key: str):
        self._recent_keys.add(dedup_key)
        try:
            with get_db() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO notification_dedup (id, dedup_key, sent_at) VALUES (?, ?, datetime('now'))",
                    (str(uuid.uuid4()), dedup_key),
                )
        except Exception:
            pass

    async def send(self, title: str, message: str, color: int = 0x3498DB, dedup_key: Optional[str] = None) -> bool:
        if not self.enabled or not self.webhook_url:
            return False

        if dedup_key and self._is_duplicate(dedup_key):
            return False

        try:
            payload = {
                "embeds": [
                    {
                        "title": title,
                        "description": message,
                        "color": color,
                        "footer": {"text": "Social Brand Engine"},
                    }
                ]
            }
            async with httpx.AsyncClient(timeout=10) as client:
                await client.post(self.webhook_url, json=payload)

            if dedup_key:
                self._record_dedup(dedup_key)
            self._store_notification(title, message)
            return True
        except Exception:
            return False

    def _store_notification(self, title: str, message: str):
        try:
            import uuid as uuid_mod
            from datetime import datetime, timezone
            with get_db() as conn:
                conn.execute(
                    "INSERT INTO notifications (id, type, title, message, sent_at, read) VALUES (?, ?, ?, ?, ?, 0)",
                    (str(uuid_mod.uuid4()), "alert", title, message, datetime.now(timezone.utc).isoformat()),
                )
        except Exception:
            pass

    async def daily_summary(self, stats: dict) -> bool:
        return await self.send(
            "Daily Summary",
            f"Active brands: {stats.get('active_brands', 0)}\n"
            f"Posts published: {stats.get('published_today', 0)}\n"
            f"Pending jobs: {stats.get('pending_jobs', 0)}\n"
            f"AI cost today: ${stats.get('ai_cost_today', 0):.2f}",
            color=0x2ECC71,
        )

    async def auth_error(self, brand: str, platform: str, dashboard_url: str = "") -> bool:
        dedup_key = self._dedup_key("auth_error", brand, platform)
        message = f"Brand: {brand}\nPlatform: {platform}\nReason: Authorization expired.\nAction: Open dashboard and reconnect account.\nRemaining brands continue processing."
        if dashboard_url:
            message += f"\nDashboard: {dashboard_url}"
        return await self.send(
            "Authentication Required",
            message,
            color=0xE74C3C,
            dedup_key=dedup_key,
        )

    async def publishing_error(self, brand: str, platform: str, error: str, dashboard_url: str = "") -> bool:
        dedup_key = self._dedup_key("publishing_error", brand, platform)
        message = f"Brand: {brand}\nPlatform: {platform}\nError: {error}"
        if dashboard_url:
            message += f"\nDashboard: {dashboard_url}"
        return await self.send(
            "Publishing Failed",
            message,
            color=0xE74C3C,
            dedup_key=dedup_key,
        )

    async def manual_action_required(self, title: str, message: str, dedup_key: Optional[str] = None) -> bool:
        return await self.send(
            "Manual Action Required",
            f"{title}\n{message}",
            color=0xF39C12,
            dedup_key=dedup_key,
        )


discord_notifier = DiscordNotifier()
