import hashlib
import os
import uuid
from datetime import datetime, timezone
from typing import Optional

import httpx

from app.database import get_db


PLACEHOLDER_WEBHOOKS = {
    "",
    "your-discord-webhook-url",
    "https://discord.com/api/webhooks/...",
}


class DiscordNotifier:
    def __init__(self):
        self.webhook_url = ""
        self.enabled = True
        self.dedup_hours = 24
        self._initialized = False
        self._recent_keys: set = set()
        self.last_error: Optional[str] = None
        self.last_sent_at: Optional[str] = None
        self.last_title: Optional[str] = None
        self.last_status: Optional[int] = None
        self._load_config()

    def _load_config(self):
        self.webhook_url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
        self.enabled = os.getenv("DISCORD_ENABLED", "true").lower() in ("1", "true", "yes", "on")
        try:
            self.dedup_hours = max(1, int(os.getenv("DISCORD_DEDUP_HOURS", "24")))
        except ValueError:
            self.dedup_hours = 24

    def _is_configured(self) -> bool:
        return bool(self.webhook_url) and self.webhook_url not in PLACEHOLDER_WEBHOOKS

    async def initialize(self, settings=None):
        self._load_config()
        if settings is not None:
            self.enabled = bool(settings.discord_enabled) and self.enabled
        self._initialized = True
        try:
            with get_db() as conn:
                rows = conn.execute(
                    "SELECT dedup_key FROM notification_dedup WHERE sent_at > datetime('now', ?)",
                    (f"-{self.dedup_hours} hours",),
                ).fetchall()
                self._recent_keys = {row["dedup_key"] for row in rows}
        except Exception:
            self._recent_keys = set()

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "configured": self._is_configured(),
            "webhook_set": bool(self.webhook_url),
            "dedup_hours": self.dedup_hours,
            "dedup_keys": len(self._recent_keys),
            "last_error": self.last_error,
            "last_sent_at": self.last_sent_at,
            "last_title": self.last_title,
            "last_status": self.last_status,
        }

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

    def reset_dedup(self) -> int:
        self._recent_keys = set()
        try:
            with get_db() as conn:
                result = conn.execute("DELETE FROM notification_dedup")
            return result.rowcount
        except Exception:
            return 0

    async def send(self, title: str, message: str, color: int = 0x3498DB, dedup_key: Optional[str] = None) -> bool:
        self.last_title = title
        if not self.enabled:
            self.last_error = "Discord notifications are disabled"
            return False
        if not self._is_configured():
            self.last_error = "DISCORD_WEBHOOK_URL is not configured"
            return False
        if dedup_key and self._is_duplicate(dedup_key):
            self.last_error = "Duplicate alert suppressed"
            return False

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
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.post(self.webhook_url, json=payload)
                self.last_status = response.status_code
                response.raise_for_status()
        except Exception as exc:
            self.last_error = f"Discord webhook failed: {exc}"
            return False

        self.last_error = None
        self.last_sent_at = datetime.now(timezone.utc).isoformat()
        if dedup_key:
            self._record_dedup(dedup_key)
        self._store_notification(title, message)
        return True

    async def send_test(self) -> bool:
        return await self.send(
            "Test Alert",
            "Social Brand Engine Discord alerts are working.",
            color=0x3498DB,
        )

    def _store_notification(self, title: str, message: str):
        try:
            with get_db() as conn:
                conn.execute(
                    "INSERT INTO notifications (id, type, title, message, sent_at, read) VALUES (?, ?, ?, ?, ?, 0)",
                    (
                        str(uuid.uuid4()),
                        "alert",
                        title,
                        message,
                        datetime.now(timezone.utc).isoformat(),
                    ),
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
        message = (
            f"Brand: {brand}\nPlatform: {platform}\nReason: Authorization expired.\n"
            "Action: Open dashboard and reconnect account.\nRemaining brands continue processing."
        )
        if dashboard_url:
            message += f"\nDashboard: {dashboard_url}"
        return await self.send("Authentication Required", message, color=0xE74C3C, dedup_key=dedup_key)

    async def publishing_error(self, brand: str, platform: str, error: str, dashboard_url: str = "") -> bool:
        dedup_key = self._dedup_key("publishing_error", brand, platform)
        message = f"Brand: {brand}\nPlatform: {platform}\nError: {error}"
        if dashboard_url:
            message += f"\nDashboard: {dashboard_url}"
        return await self.send("Publishing Failed", message, color=0xE74C3C, dedup_key=dedup_key)

    async def manual_action_required(self, title: str, message: str, dedup_key: Optional[str] = None) -> bool:
        return await self.send(
            "Manual Action Required",
            f"{title}\n{message}",
            color=0xF39C12,
            dedup_key=dedup_key,
        )


discord_notifier = DiscordNotifier()
