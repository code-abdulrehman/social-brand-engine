"""Tests for real publishing adapters using a mocked HTTP boundary."""

import asyncio
import os
import sys
import uuid
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("SECRET_KEY", "publishing-test-secret")
os.environ.setdefault("DATABASE_URL", str(Path("/tmp") / "publishing-default.db"))

from app import publishing
from app.credentials import store_credentials
from app.database import get_db, init_db
from app.publishing import (
    FacebookPublisher,
    InstagramPublisher,
    LinkedInPublisher,
    PinterestPublisher,
    ThreadsPublisher,
    YouTubePublisher,
    publishing_manager,
)


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None, text=""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self._payload


@pytest.fixture
def account_factory(monkeypatch, tmp_path):
    import app.database as database

    monkeypatch.setattr(database, "DATABASE_URL", str(tmp_path / "publishing.db"))
    init_db()

    def create(platform="facebook", status="connected"):
        account_id = str(uuid.uuid4())
        with get_db() as conn:
            conn.execute("INSERT OR IGNORE INTO workspaces (id, name) VALUES ('default', 'Default')")
            conn.execute(
                """INSERT INTO social_accounts (id, platform, username, display_name,
                   authorization_status, publishing_mode)
                   VALUES (?, ?, 'tester', 'Tester', ?, 'automatic')""",
                (account_id, platform, status),
            )
        return account_id

    return create


def connect(account_id, **values):
    store_credentials(account_id, "oauth_token", {"access_token": "token", **values})


def install_http(monkeypatch, responses):
    calls = []

    async def fake_http(method, url, **kwargs):
        calls.append({"method": method, "url": url, "kwargs": kwargs})
        if callable(responses):
            return responses(method, url, kwargs)
        response = responses.pop(0)
        return response

    monkeypatch.setattr(publishing, "_http", fake_http)
    return calls


def test_facebook_feed_publish(account_factory, monkeypatch):
    account_id = account_factory("facebook")
    connect(account_id, page_id="page-1", page_access_token="page-token")
    calls = install_http(monkeypatch, [FakeResponse(payload={"id": "123_456"})])

    result = asyncio.run(FacebookPublisher().publish(account_id, "Hello world", None, "en"))

    assert result.success is True
    assert result.platform_post_id == "123_456"
    assert result.platform_url == "https://www.facebook.com/123_456"
    assert calls[0]["url"].endswith("/page-1/feed")
    assert calls[0]["kwargs"]["data"]["message"] == "Hello world"
    assert calls[0]["kwargs"]["data"]["access_token"] == "page-token"


def test_facebook_photo_upload(account_factory, monkeypatch, tmp_path):
    account_id = account_factory("facebook")
    connect(account_id, page_id="page-1", page_access_token="page-token")
    image = tmp_path / "post.png"
    image.write_bytes(b"fake-png")
    calls = install_http(monkeypatch, [FakeResponse(payload={"id": "photo-1"})])

    result = asyncio.run(FacebookPublisher().publish(account_id, "Caption", str(image), "en"))

    assert result.success is True
    assert calls[0]["url"].endswith("/page-1/photos")
    assert "source" in calls[0]["kwargs"]["files"]


def test_linkedin_text_publish(account_factory, monkeypatch):
    account_id = account_factory("linkedin")
    connect(account_id)
    calls = install_http(
        monkeypatch,
        [
            FakeResponse(payload={"id": "member-1"}),
            FakeResponse(payload={"id": "urn:li:share:1"}),
        ],
    )

    result = asyncio.run(LinkedInPublisher().publish(account_id, "LinkedIn caption", None, "en"))

    assert result.success is True
    assert result.platform_post_id == "urn:li:share:1"
    assert calls[0]["url"].endswith("/me")
    assert calls[1]["kwargs"]["json"]["author"] == "urn:li:person:member-1"


def test_threads_text_publish(account_factory, monkeypatch):
    account_id = account_factory("threads")
    connect(account_id)
    calls = install_http(
        monkeypatch,
        [
            FakeResponse(payload={"id": "threads-user", "username": "tester"}),
            FakeResponse(payload={"id": "container-1"}),
            FakeResponse(payload={"id": "post-1"}),
        ],
    )

    result = asyncio.run(ThreadsPublisher().publish(account_id, "Threads caption", None, "en"))

    assert result.success is True
    assert result.platform_post_id == "post-1"
    assert result.platform_url == "https://www.threads.net/@tester/post/post-1"
    assert calls[1]["kwargs"]["data"]["media_type"] == "TEXT"


def test_instagram_requires_public_media_url(account_factory, monkeypatch, tmp_path):
    account_id = account_factory("instagram")
    connect(account_id, instagram_business_account_id="ig-1")
    image = tmp_path / "post.png"
    image.write_bytes(b"fake-png")
    monkeypatch.delenv("PUBLIC_MEDIA_BASE_URL", raising=False)
    calls = install_http(monkeypatch, [])

    result = asyncio.run(InstagramPublisher().publish(account_id, "Caption", str(image), "en"))

    assert result.success is False
    assert result.manual_required is True
    assert "PUBLIC_MEDIA_BASE_URL" in result.error
    assert calls == []


def test_instagram_publish_with_public_url(account_factory, monkeypatch, tmp_path):
    account_id = account_factory("instagram")
    connect(account_id, instagram_business_account_id="ig-1")
    image = tmp_path / "post.png"
    image.write_bytes(b"fake-png")
    monkeypatch.setenv("PUBLIC_MEDIA_BASE_URL", "https://cdn.example.test/media")
    calls = install_http(
        monkeypatch,
        [
            FakeResponse(payload={"id": "container-1"}),
            FakeResponse(payload={"id": "media-1"}),
        ],
    )

    result = asyncio.run(InstagramPublisher().publish(account_id, "Caption", str(image), "en"))

    assert result.success is True
    assert calls[0]["kwargs"]["data"]["image_url"] == "https://cdn.example.test/media/post.png"


def test_pinterest_requires_public_media_url(account_factory, monkeypatch, tmp_path):
    account_id = account_factory("pinterest")
    connect(account_id, board_id="board-1")
    image = tmp_path / "post.png"
    image.write_bytes(b"fake-png")
    monkeypatch.delenv("PUBLIC_MEDIA_BASE_URL", raising=False)
    calls = install_http(monkeypatch, [])

    result = asyncio.run(PinterestPublisher().publish(account_id, "Caption", str(image), "en"))

    assert result.success is False
    assert result.manual_required is True
    assert "PUBLIC_MEDIA_BASE_URL" in result.error
    assert calls == []


def test_pinterest_publish_with_public_url(account_factory, monkeypatch, tmp_path):
    account_id = account_factory("pinterest")
    connect(account_id, board_id="board-1")
    image = tmp_path / "post.png"
    image.write_bytes(b"fake-png")
    monkeypatch.setenv("PUBLIC_MEDIA_BASE_URL", "https://cdn.example.test/media")
    calls = install_http(monkeypatch, [FakeResponse(payload={"id": "pin-1"})])

    result = asyncio.run(PinterestPublisher().publish(account_id, "Caption", str(image), "en"))

    assert result.success is True
    assert result.platform_url == "https://www.pinterest.com/pin/pin-1/"
    assert calls[0]["kwargs"]["json"]["board_id"] == "board-1"


def test_youtube_requires_video(account_factory, monkeypatch, tmp_path):
    account_id = account_factory("youtube")
    connect(account_id)
    image = tmp_path / "post.png"
    image.write_bytes(b"fake-png")
    calls = install_http(monkeypatch, [])

    result = asyncio.run(YouTubePublisher().publish(account_id, "Caption", str(image), "en"))

    assert result.success is False
    assert result.manual_required is True
    assert "video" in result.error.lower()
    assert calls == []


def test_missing_credentials_falls_back_to_manual(account_factory, monkeypatch):
    account_id = account_factory("facebook")
    calls = install_http(monkeypatch, [])

    result = asyncio.run(FacebookPublisher().publish(account_id, "Caption", None, "en"))

    assert result.success is False
    assert result.manual_required is True
    assert calls == []


def test_account_auth_requires_stored_credentials(account_factory):
    account_id = account_factory("facebook")

    assert asyncio.run(publishing_manager.check_account_auth(account_id, "facebook")) is False

    connect(account_id, page_id="page-1", page_access_token="page-token")
    assert asyncio.run(publishing_manager.check_account_auth(account_id, "facebook")) is True
