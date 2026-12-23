from abc import ABC
from typing import Any, Dict, List, Optional

from app.database import get_db


class BaseResult:
    def __init__(self, success: bool, platform_post_id: Optional[str] = None, platform_url: Optional[str] = None, error: Optional[str] = None, manual_required: bool = False):
        self.success = success
        self.platform_post_id = platform_post_id
        self.platform_url = platform_url
        self.error = error
        self.manual_required = manual_required

    def to_dict(self) -> dict:
        return {
            "success": self.success,
            "platform_post_id": self.platform_post_id,
            "platform_url": self.platform_url,
            "error": self.error,
            "manual_required": self.manual_required,
        }


class BasePublisher(ABC):
    def __init__(self, platform_id: str):
        self.platform_id = platform_id

    async def connect_authorization(self, account_id: str, redirect_uri: str) -> str:
        return ""

    async def refresh_authorization(self, account_id: str) -> bool:
        return True

    async def verify_account(self, account_id: str) -> dict:
        return {"status": "configured", "platform": self.platform_id}

    async def validate_media(self, file_path: str) -> bool:
        return True

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        return BaseResult(success=False, manual_required=True, error="Publishing not implemented")

    async def check_status(self, account_id: str, platform_post_id: str) -> dict:
        return {"status": "unknown"}


class ManualPublisher(BasePublisher):
    def __init__(self):
        super().__init__("manual")

    async def verify_account(self, account_id: str) -> dict:
        return {"status": "manual", "platform": "manual"}

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        return BaseResult(success=False, manual_required=True, error="Manual publishing required")


class FacebookPublisher(BasePublisher):
    def __init__(self):
        super().__init__("facebook")

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        return BaseResult(success=False, manual_required=True, error="Facebook OAuth not yet configured")


class InstagramPublisher(BasePublisher):
    def __init__(self):
        super().__init__("instagram")

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        return BaseResult(success=False, manual_required=True, error="Instagram OAuth not yet configured")


class ThreadsPublisher(BasePublisher):
    def __init__(self):
        super().__init__("threads")

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        return BaseResult(success=False, manual_required=True, error="Threads OAuth not yet configured")


class YouTubePublisher(BasePublisher):
    def __init__(self):
        super().__init__("youtube")

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        return BaseResult(success=False, manual_required=True, error="YouTube OAuth not yet configured")


class LinkedInPublisher(BasePublisher):
    def __init__(self):
        super().__init__("linkedin")

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        return BaseResult(success=False, manual_required=True, error="LinkedIn OAuth not yet configured")


class PinterestPublisher(BasePublisher):
    def __init__(self):
        super().__init__("pinterest")

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        return BaseResult(success=False, manual_required=True, error="Pinterest OAuth not yet configured")


class TikTokPublisher(BasePublisher):
    def __init__(self):
        super().__init__("tiktok")

    async def verify_account(self, account_id: str) -> dict:
        return {"status": "manual_only", "platform": "tiktok"}

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        return BaseResult(success=False, manual_required=True, error="TikTok requires manual publishing until approval")


PUBLISHERS = {
    "facebook": FacebookPublisher(),
    "instagram": InstagramPublisher(),
    "threads": ThreadsPublisher(),
    "youtube": YouTubePublisher(),
    "linkedin": LinkedInPublisher(),
    "pinterest": PinterestPublisher(),
    "tiktok": TikTokPublisher(),
    "manual": ManualPublisher(),
}


def get_publisher(platform_id: str) -> BasePublisher:
    return PUBLISHERS.get(platform_id, ManualPublisher())


class PublishingManager:
    def __init__(self):
        self._initialized = False

    async def initialize(self):
        self._initialized = True

    async def publish_job(self, job: dict) -> BaseResult:
        platform = job["platform"]
        publisher = get_publisher(platform)
        return await publisher.publish(
            account_id=job["account_id"],
            caption=job.get("caption", ""),
            media_path=job.get("media_path"),
            language_code=job["language_code"],
        )

    async def check_account_auth(self, account_id: str, platform: str) -> bool:
        """Check if an account is authorized for publishing."""
        publisher = get_publisher(platform)
        try:
            result = await publisher.verify_account(account_id)
            status = result.get("status", "")
            return status in ("configured", "ready", "connected")
        except Exception:
            return False

    async def reconcile_publish_result(self, account_id: str, platform: str, platform_post_id: str) -> dict:
        """Reconcile uncertain publish results to prevent duplicates."""
        publisher = get_publisher(platform)
        try:
            return await publisher.check_status(account_id, platform_post_id)
        except Exception:
            return {"status": "unknown"}


publishing_manager = PublishingManager()
