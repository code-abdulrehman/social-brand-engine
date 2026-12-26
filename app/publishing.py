from abc import ABC
import mimetypes
import os
from pathlib import Path
from typing import Any, Dict, Optional

import httpx

from app.credentials import CredentialError, has_credentials, load_credentials, store_credentials
from app.database import get_db


GRAPH_URL = "https://graph.facebook.com/v21.0"
THREADS_URL = "https://graph.threads.net/v1.0"
LINKEDIN_URL = "https://api.linkedin.com/v2"
PINTEREST_URL = "https://api.pinterest.com/v5"
YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


class PublishError(RuntimeError):
    """Raised when a publisher cannot complete a publish request."""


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


def _manual(error: str) -> BaseResult:
    return BaseResult(success=False, manual_required=True, error=error)


def _failure(error: str) -> BaseResult:
    return BaseResult(success=False, error=error)


def _error_text(response: httpx.Response) -> str:
    try:
        body = response.text[:300]
    except Exception:
        body = ""
    return f"HTTP {response.status_code}: {body}".strip()


async def _http(method: str, url: str, **kwargs) -> httpx.Response:
    """Single HTTP boundary so tests can replace network calls."""
    async with httpx.AsyncClient(timeout=60) as client:
        return await client.request(method, url, **kwargs)


def _public_media_url(media_path: Optional[str]) -> Optional[str]:
    """Return a publicly reachable URL for media, when configured."""
    base = os.getenv("PUBLIC_MEDIA_BASE_URL", "").strip().rstrip("/")
    if not base or not media_path:
        return None
    return f"{base}/{Path(media_path).name}"


def _media_kind(media_path: Optional[str]) -> str:
    if not media_path:
        return "none"
    suffix = Path(media_path).suffix.lower()
    if suffix in VIDEO_EXTENSIONS:
        return "video"
    if suffix in IMAGE_EXTENSIONS:
        return "image"
    return "unknown"


def _account_row(account_id: str) -> Optional[dict]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM social_accounts WHERE id = ?", (account_id,)
        ).fetchone()
    return dict(row) if row else None


def _credentials(account_id: str) -> tuple:
    try:
        credentials = load_credentials(account_id)
    except CredentialError as exc:
        return None, str(exc)
    if not credentials or not credentials.get("access_token"):
        return None, "Account is not connected. Reconnect the account before publishing."
    return credentials, None


def _save_credentials(account_id: str, credentials: dict) -> None:
    try:
        store_credentials(account_id, "oauth_token", credentials)
    except CredentialError:
        pass


def _match_page(pages: list, account: Optional[dict]) -> Optional[dict]:
    if not pages:
        return None
    if account:
        for key in ("remote_account_id", "username", "display_name"):
            value = account.get(key)
            if not value:
                continue
            for page in pages:
                if str(page.get("id")) == str(value) or page.get("name") == value or page.get("username") == value:
                    return page
    return pages[0]


class BasePublisher(ABC):
    def __init__(self, platform_id: str):
        self.platform_id = platform_id

    async def connect_authorization(self, account_id: str, redirect_uri: str) -> str:
        return ""

    async def refresh_authorization(self, account_id: str) -> bool:
        return True

    async def verify_account(self, account_id: str) -> dict:
        credentials, error = _credentials(account_id)
        if error:
            return {"status": "not_configured", "platform": self.platform_id, "error": error}
        return {"status": "connected", "platform": self.platform_id}

    async def validate_media(self, file_path: str) -> bool:
        return bool(file_path) and os.path.exists(file_path)

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        return _manual("Publishing is not implemented for this platform")

    async def check_status(self, account_id: str, platform_post_id: str) -> dict:
        return {"status": "unknown"}


class ManualPublisher(BasePublisher):
    def __init__(self):
        super().__init__("manual")

    async def verify_account(self, account_id: str) -> dict:
        return {"status": "manual", "platform": "manual"}

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        return _manual("Manual publishing required")


class FacebookPublisher(BasePublisher):
    def __init__(self):
        super().__init__("facebook")

    async def _resolve_page(self, account_id: str, credentials: dict) -> tuple:
        token = credentials.get("access_token")
        page_id = credentials.get("page_id")
        page_token = credentials.get("page_access_token") or token
        if page_id:
            return str(page_id), page_token

        response = await _http(
            "GET",
            f"{GRAPH_URL}/me/accounts",
            params={"access_token": token, "fields": "id,name,username,access_token"},
        )
        if response.status_code >= 400:
            raise PublishError(f"Could not load Facebook Pages: {_error_text(response)}")
        pages = response.json().get("data", [])
        page = _match_page(pages, _account_row(account_id))
        if not page:
            raise PublishError("No Facebook Page is available for this account.")
        page_id = str(page.get("id"))
        page_token = page.get("access_token") or token
        credentials.update({"page_id": page_id, "page_access_token": page_token})
        _save_credentials(account_id, credentials)
        return page_id, page_token

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        credentials, error = _credentials(account_id)
        if error:
            return _manual(error)
        try:
            page_id, page_token = await self._resolve_page(account_id, credentials)
        except PublishError as exc:
            return _failure(str(exc))

        kind = _media_kind(media_path)
        if media_path and kind in ("image", "video") and os.path.exists(media_path):
            endpoint = f"{GRAPH_URL}/{page_id}/{'videos' if kind == 'video' else 'photos'}"
            mime = mimetypes.guess_type(media_path)[0] or "application/octet-stream"
            with open(media_path, "rb") as handle:
                response = await _http(
                    "POST",
                    endpoint,
                    data={"message": caption, "access_token": page_token},
                    files={"source": (Path(media_path).name, handle, mime)},
                )
        else:
            response = await _http(
                "POST",
                f"{GRAPH_URL}/{page_id}/feed",
                data={"message": caption, "access_token": page_token},
            )

        if response.status_code >= 400:
            return _failure(f"Facebook publish failed: {_error_text(response)}")
        payload = response.json()
        post_id = payload.get("id") or payload.get("post_id")
        if not post_id:
            return _failure("Facebook did not return a post id.")
        if kind == "video":
            url = f"https://www.facebook.com/{page_id}/videos/{post_id}"
        else:
            url = f"https://www.facebook.com/{post_id}"
        return BaseResult(success=True, platform_post_id=str(post_id), platform_url=url)


class InstagramPublisher(BasePublisher):
    def __init__(self):
        super().__init__("instagram")

    async def _resolve_ig_user(self, account_id: str, credentials: dict) -> tuple:
        token = credentials.get("access_token")
        ig_user_id = credentials.get("instagram_business_account_id")
        if ig_user_id:
            return str(ig_user_id), token

        response = await _http(
            "GET",
            f"{GRAPH_URL}/me/accounts",
            params={
                "access_token": token,
                "fields": "id,name,username,access_token,instagram_business_account{id,username}",
            },
        )
        if response.status_code >= 400:
            raise PublishError(f"Could not load Instagram accounts: {_error_text(response)}")
        pages = response.json().get("data", [])
        page = _match_page(pages, _account_row(account_id)) or (pages[0] if pages else None)
        ig_account = (page or {}).get("instagram_business_account") or {}
        if not ig_account.get("id"):
            raise PublishError("No Instagram business account is linked to the Facebook Page.")
        credentials.update({
            "instagram_business_account_id": str(ig_account["id"]),
            "instagram_username": ig_account.get("username"),
        })
        _save_credentials(account_id, credentials)
        return str(ig_account["id"]), token

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        credentials, error = _credentials(account_id)
        if error:
            return _manual(error)
        if not media_path or not os.path.exists(media_path):
            return _manual("Instagram requires an image or video. Generate media first.")
        public_url = _public_media_url(media_path)
        if not public_url:
            return _manual("Instagram requires PUBLIC_MEDIA_BASE_URL so the media is publicly reachable.")
        try:
            ig_user_id, token = await self._resolve_ig_user(account_id, credentials)
        except PublishError as exc:
            return _failure(str(exc))

        kind = _media_kind(media_path)
        data = {"caption": caption, "access_token": token}
        if kind == "video":
            data.update({"media_type": "VIDEO", "video_url": public_url})
        else:
            data["image_url"] = public_url
        response = await _http("POST", f"{GRAPH_URL}/{ig_user_id}/media", data=data)
        if response.status_code >= 400:
            return _failure(f"Instagram media creation failed: {_error_text(response)}")
        creation_id = response.json().get("id")
        if not creation_id:
            return _failure("Instagram did not return a media container id.")

        publish_response = await _http(
            "POST",
            f"{GRAPH_URL}/{ig_user_id}/media_publish",
            data={"creation_id": creation_id, "access_token": token},
        )
        if publish_response.status_code >= 400:
            return _failure(f"Instagram publish failed: {_error_text(publish_response)}")
        post_id = publish_response.json().get("id")
        if not post_id:
            return _failure("Instagram did not return a published media id.")
        return BaseResult(success=True, platform_post_id=str(post_id), platform_url="https://www.instagram.com/")


class ThreadsPublisher(BasePublisher):
    def __init__(self):
        super().__init__("threads")

    async def _resolve_user(self, account_id: str, credentials: dict) -> tuple:
        token = credentials.get("access_token")
        user_id = credentials.get("threads_user_id")
        username = credentials.get("threads_username")
        if user_id:
            return str(user_id), username, token
        response = await _http(
            "GET",
            f"{THREADS_URL}/me",
            params={"access_token": token, "fields": "id,username"},
        )
        if response.status_code >= 400:
            raise PublishError(f"Could not load Threads profile: {_error_text(response)}")
        payload = response.json()
        user_id = payload.get("id")
        if not user_id:
            raise PublishError("Threads did not return a user id.")
        username = payload.get("username")
        credentials.update({"threads_user_id": str(user_id), "threads_username": username})
        _save_credentials(account_id, credentials)
        return str(user_id), username, token

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        credentials, error = _credentials(account_id)
        if error:
            return _manual(error)
        try:
            user_id, username, token = await self._resolve_user(account_id, credentials)
        except PublishError as exc:
            return _failure(str(exc))

        public_url = _public_media_url(media_path)
        kind = _media_kind(media_path)
        data = {"access_token": token, "text": caption}
        if public_url and kind == "video":
            data.update({"media_type": "VIDEO", "video_url": public_url})
        elif public_url and kind == "image":
            data.update({"media_type": "IMAGE", "image_url": public_url})
        else:
            data["media_type"] = "TEXT"

        response = await _http("POST", f"{THREADS_URL}/{user_id}/threads", data=data)
        if response.status_code >= 400:
            return _failure(f"Threads container creation failed: {_error_text(response)}")
        creation_id = response.json().get("id")
        if not creation_id:
            return _failure("Threads did not return a container id.")

        publish_response = await _http(
            "POST",
            f"{THREADS_URL}/{user_id}/threads_publish",
            data={"creation_id": creation_id, "access_token": token},
        )
        if publish_response.status_code >= 400:
            return _failure(f"Threads publish failed: {_error_text(publish_response)}")
        post_id = publish_response.json().get("id")
        if not post_id:
            return _failure("Threads did not return a published post id.")
        url = f"https://www.threads.net/@{username}/post/{post_id}" if username else None
        return BaseResult(success=True, platform_post_id=str(post_id), platform_url=url)


class LinkedInPublisher(BasePublisher):
    def __init__(self):
        super().__init__("linkedin")

    async def _resolve_author(self, account_id: str, credentials: dict) -> str:
        author = credentials.get("author_urn")
        if author:
            return str(author)
        token = credentials.get("access_token")
        response = await _http(
            "GET",
            f"{LINKEDIN_URL}/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        if response.status_code >= 400:
            raise PublishError(f"Could not load LinkedIn profile: {_error_text(response)}")
        payload = response.json()
        subject = payload.get("id") or payload.get("sub")
        if not subject:
            raise PublishError("LinkedIn did not return a member id.")
        author = f"urn:li:person:{subject}"
        credentials["author_urn"] = author
        _save_credentials(account_id, credentials)
        return author

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        credentials, error = _credentials(account_id)
        if error:
            return _manual(error)
        try:
            author = await self._resolve_author(account_id, credentials)
        except PublishError as exc:
            return _failure(str(exc))

        payload = {
            "author": author,
            "lifecycleState": "PUBLISHED",
            "specificContent": {
                "com.linkedin.ugc.ShareContent": {
                    "shareCommentary": {"text": caption},
                    "shareMediaCategory": "NONE",
                }
            },
            "visibility": {"com.linkedin.ugc.MemberNetworkVisibility": "PUBLIC"},
        }
        response = await _http(
            "POST",
            f"{LINKEDIN_URL}/ugcPosts",
            headers={
                "Authorization": f"Bearer {credentials.get('access_token')}",
                "Content-Type": "application/json",
                "X-Restli-Protocol-Version": "2.0.0",
            },
            json=payload,
        )
        if response.status_code >= 400:
            return _failure(f"LinkedIn publish failed: {_error_text(response)}")
        post_id = response.headers.get("x-restli-id") or response.json().get("id")
        if not post_id:
            return _failure("LinkedIn did not return a post id.")
        return BaseResult(
            success=True,
            platform_post_id=str(post_id),
            platform_url=f"https://www.linkedin.com/feed/update/{post_id}",
        )


class PinterestPublisher(BasePublisher):
    def __init__(self):
        super().__init__("pinterest")

    async def _resolve_board(self, account_id: str, credentials: dict) -> str:
        board_id = credentials.get("board_id")
        if board_id:
            return str(board_id)
        token = credentials.get("access_token")
        response = await _http(
            "GET",
            f"{PINTEREST_URL}/boards",
            params={"page_size": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        if response.status_code >= 400:
            raise PublishError(f"Could not load Pinterest boards: {_error_text(response)}")
        boards = response.json().get("items", [])
        if not boards:
            raise PublishError("No Pinterest board is available for this account.")
        board_id = str(boards[0]["id"])
        credentials["board_id"] = board_id
        _save_credentials(account_id, credentials)
        return board_id

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        credentials, error = _credentials(account_id)
        if error:
            return _manual(error)
        if not media_path or not os.path.exists(media_path):
            return _manual("Pinterest requires an image. Generate media first.")
        public_url = _public_media_url(media_path)
        if not public_url:
            return _manual("Pinterest requires PUBLIC_MEDIA_BASE_URL so the image is publicly reachable.")
        try:
            board_id = await self._resolve_board(account_id, credentials)
        except PublishError as exc:
            return _failure(str(exc))

        response = await _http(
            "POST",
            f"{PINTEREST_URL}/pins",
            headers={
                "Authorization": f"Bearer {credentials.get('access_token')}",
                "Content-Type": "application/json",
            },
            json={
                "board_id": board_id,
                "title": caption[:100],
                "description": caption,
                "media_source": {"source_type": "image_url", "url": public_url},
            },
        )
        if response.status_code >= 400:
            return _failure(f"Pinterest publish failed: {_error_text(response)}")
        post_id = response.json().get("id")
        if not post_id:
            return _failure("Pinterest did not return a pin id.")
        return BaseResult(
            success=True,
            platform_post_id=str(post_id),
            platform_url=f"https://www.pinterest.com/pin/{post_id}/",
        )


class YouTubePublisher(BasePublisher):
    def __init__(self):
        super().__init__("youtube")

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        credentials, error = _credentials(account_id)
        if error:
            return _manual(error)
        if not media_path or not os.path.exists(media_path) or _media_kind(media_path) != "video":
            return _manual("YouTube requires a video file. Generate or attach a video first.")

        token = credentials.get("access_token")
        file_path = Path(media_path)
        metadata = {
            "snippet": {
                "title": (caption[:100] or file_path.stem)[:100],
                "description": caption,
                "categoryId": os.getenv("YOUTUBE_CATEGORY_ID", "22"),
            },
            "status": {"privacyStatus": os.getenv("YOUTUBE_PRIVACY_STATUS", "public")},
        }
        init_response = await _http(
            "POST",
            YOUTUBE_UPLOAD_URL,
            params={"uploadType": "resumable", "part": "snippet,status"},
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Type": mimetypes.guess_type(str(file_path))[0] or "video/*",
                "X-Upload-Content-Length": str(file_path.stat().st_size),
            },
            json=metadata,
        )
        if init_response.status_code >= 400:
            return _failure(f"YouTube upload initialization failed: {_error_text(init_response)}")
        upload_url = init_response.headers.get("location")
        if not upload_url:
            return _failure("YouTube did not return a resumable upload URL.")

        with open(file_path, "rb") as handle:
            upload_response = await _http(
                "PUT",
                upload_url,
                headers={
                    "Content-Type": mimetypes.guess_type(str(file_path))[0] or "video/*",
                    "Content-Length": str(file_path.stat().st_size),
                },
                content=handle.read(),
            )
        if upload_response.status_code >= 400:
            return _failure(f"YouTube upload failed: {_error_text(upload_response)}")
        video_id = upload_response.json().get("id")
        if not video_id:
            return _failure("YouTube did not return a video id.")
        return BaseResult(
            success=True,
            platform_post_id=str(video_id),
            platform_url=f"https://youtu.be/{video_id}",
        )


class TikTokPublisher(BasePublisher):
    def __init__(self):
        super().__init__("tiktok")

    async def verify_account(self, account_id: str) -> dict:
        return {"status": "manual_only", "platform": "tiktok"}

    async def publish(self, account_id: str, caption: str, media_path: Optional[str], language_code: str) -> BaseResult:
        return _manual("TikTok requires app approval and manual publishing until it is granted.")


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
        try:
            return await publisher.publish(
                account_id=job["account_id"],
                caption=job.get("caption", ""),
                media_path=job.get("media_path"),
                language_code=job["language_code"],
            )
        except Exception as exc:
            return _failure(str(exc))

    async def check_account_auth(self, account_id: str, platform: str) -> bool:
        """Check that an account is connected and has stored credentials."""
        with get_db() as conn:
            account = conn.execute(
                "SELECT authorization_status FROM social_accounts WHERE id = ?", (account_id,)
            ).fetchone()
        if not account:
            return False
        if account["authorization_status"] not in ("configured", "authorized", "connected"):
            return False
        return has_credentials(account_id)

    async def reconcile_publish_result(self, account_id: str, platform: str, platform_post_id: str) -> dict:
        publisher = get_publisher(platform)
        try:
            return await publisher.check_status(account_id, platform_post_id)
        except Exception:
            return {"status": "unknown"}


publishing_manager = PublishingManager()
