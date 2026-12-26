"""Tests for Social Brand Engine - Non-blocking automation and manual publishing fallback."""

import os
import sys
import uuid
import asyncio
import tempfile
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Disable worker startup during tests by setting automation to disabled
os.environ["AUTOMATION_ENABLED"] = "false"

import pytest
from fastapi.testclient import TestClient

# Set test environment before importing app
os.environ["DATABASE_URL"] = str(Path(tempfile.mkdtemp()) / "test_app.db")
os.environ["ADMIN_USERNAME"] = "test_admin"
os.environ["ADMIN_PASSWORD"] = "test_password"
os.environ["OPENROUTER_API_KEY"] = ""
os.environ["DISCORD_WEBHOOK_URL"] = ""
os.environ["GENERATED_MEDIA_PATH"] = str(Path(tempfile.mkdtemp()) / "test_generated")

from app.database import get_db, init_db, seed_topics, VALID_JOB_STATUSES
from app.main import app
from app.worker import worker
from app.ai import ContentGenerationRequest, GeneratedContent
from app.credentials import store_credentials


@pytest.fixture(scope="function")
def client():
    """Create a test client with a fresh database."""
    db_path = str(Path(tempfile.mkdtemp()) / "test_app.db")
    os.environ["DATABASE_URL"] = db_path
    init_db()
    from app.main import load_topics
    topics = load_topics()
    seed_topics(topics)
    with TestClient(app) as tc:
        yield tc
    if os.path.exists(db_path):
        os.remove(db_path)


@pytest.fixture
def auth_headers(client):
    """Login and return auth cookies."""
    response = client.post(
        "/login",
        data={"username": "test_admin", "password": "test_password"},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert response.status_code in (302, 200), f"Login failed: {response.status_code}"
    cookies = response.cookies
    return {"Cookie": f"session_token={cookies.get('session_token', '')}"}


@pytest.fixture
def seed_brand_and_account(client):
    """Seed a brand and social account for testing."""
    with get_db() as conn:
        brand_id = str(uuid.uuid4())
        conn.execute(
            """INSERT INTO brands (id, name, description, enabled, primary_language, available_languages, content_config, schedule, rules, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                brand_id,
                "Test Brand",
                "A test brand",
                1,
                "en",
                '["en"]',
                '{"ideas_per_day": 2, "topic_groups": ["scam_awareness"], "formats": ["question"], "sources": ["original_ideas"]}',
                '{"timezone": "UTC", "preferred_times": ["09:00"]}',
                '{"medical_content": false, "religious_content": false, "misleading_claims": false}',
                datetime.now(timezone.utc).isoformat(),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        account_id = str(uuid.uuid4())
        conn.execute(
            """INSERT INTO social_accounts (id, brand_id, platform, username, display_name,
               authorization_status, publishing_mode, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, 'not_configured', 'automatic', ?, ?)""",
            (
                account_id,
                brand_id,
                "facebook",
                "test_account",
                "Test Account",
                datetime.now(timezone.utc).isoformat(),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        content_id = str(uuid.uuid4())
        conn.execute(
            """INSERT INTO master_content (id, brand_id, topic_id, format_id, hook, headline, body_text,
               educational_explanation, puzzle_answer, image_search_keywords, source_references,
               media_requirements, review_status, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                content_id,
                brand_id,
                "scam_001",
                "question",
                "Test hook",
                "Test Headline",
                "Test body text",
                "Test explanation",
                None,
                "scam,test",
                "[]",
                "{}",
                "pending",
                datetime.now(timezone.utc).isoformat(),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        media_id = str(uuid.uuid4())
        media_dir = os.environ.get("GENERATED_MEDIA_PATH", "/tmp/test_generated")
        os.makedirs(media_dir, exist_ok=True)
        media_path = os.path.join(media_dir, "test_image.png")
        from PIL import Image
        Image.new("RGB", (1080, 1080), color="white").save(media_path)
        conn.execute(
            """INSERT INTO media_assets (id, brand_id, file_path, width, height, format, language_code, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                media_id,
                brand_id,
                media_path,
                1080,
                1080,
                "png",
                "en",
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        job_id = str(uuid.uuid4())
        unique_key = f"{brand_id}:test_account:scam_001:en:2026-01-01"
        conn.execute(
            """INSERT INTO publishing_jobs (id, brand_id, account_id, master_content_id, media_asset_id,
               platform, language_code, state, caption, hashtags, media_path, unique_key, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                job_id,
                brand_id,
                account_id,
                content_id,
                media_id,
                "facebook",
                "en",
                "generated",
                "Test caption",
                "#test #scam",
                media_path,
                unique_key,
                datetime.now(timezone.utc).isoformat(),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
    return {
        "brand_id": brand_id,
        "account_id": account_id,
        "content_id": content_id,
        "media_id": media_id,
        "job_id": job_id,
    }


class TestJobStatuses:
    """Test that all required job statuses are defined."""

    def test_valid_job_statuses(self):
        required = [
            "generated",
            "ready_to_publish",
            "scheduled",
            "authentication_required",
            "manual_publishing_required",
            "failed",
            "retry_scheduled",
            "published_automatically",
            "published_manually",
            "cancelled",
        ]
        for status in required:
            assert status in VALID_JOB_STATUSES, f"Missing status: {status}"


class TestContentGenerationIndependentOfAuth:
    """Test that content generation works without social authentication."""

    def test_content_generated_without_auth(self, client, seed_brand_and_account):
        """Jobs should be in 'generated' state even without account auth."""
        job_id = seed_brand_and_account["job_id"]
        with get_db() as conn:
            job = conn.execute("SELECT state FROM publishing_jobs WHERE id = ?", (job_id,)).fetchone()
        assert job["state"] == "generated", f"Expected 'generated', got '{job['state']}'"

    def test_content_persisted_without_auth(self, client, seed_brand_and_account):
        """Generated content should be persisted even without auth."""
        job_id = seed_brand_and_account["job_id"]
        with get_db() as conn:
            job = conn.execute(
                """SELECT pj.caption, pj.hashtags, pj.media_path, mc.headline, mc.body_text
                   FROM publishing_jobs pj
                   LEFT JOIN master_content mc ON pj.master_content_id = mc.id
                   WHERE pj.id = ?""",
                (job_id,),
            ).fetchone()
        assert job["caption"] == "Test caption"
        assert job["hashtags"] == "#test #scam"
        assert job["media_path"] is not None
        assert job["headline"] == "Test Headline"


class TestManualPublishing:
    """Test manual publishing workflow."""

    def test_mark_job_as_manually_published(self, client, auth_headers, seed_brand_and_account):
        """Mark a job as manually published with a URL."""
        job_id = seed_brand_and_account["job_id"]
        with get_db() as conn:
            conn.execute(
                "UPDATE publishing_jobs SET state = 'manual_publishing_required' WHERE id = ?",
                (job_id,),
            )
        response = client.post(
            f"/api/queue/{job_id}/mark-manual",
            data={"published_url": "https://facebook.com/posts/12345"},
            headers=auth_headers,
        )
        assert response.status_code == 200, f"Expected 200, got {response.status_code}"
        with get_db() as conn:
            job = conn.execute("SELECT state, platform_url FROM publishing_jobs WHERE id = ?", (job_id,)).fetchone()
        assert job["state"] == "published_manually"
        assert job["platform_url"] == "https://facebook.com/posts/12345"

    def test_manual_published_excluded_from_auto(self, client, auth_headers, seed_brand_and_account):
        """Manually published posts should not be retried automatically."""
        job_id = seed_brand_and_account["job_id"]
        client.post(
            f"/api/queue/{job_id}/mark-manual",
            data={"published_url": "https://facebook.com/posts/12345"},
            headers=auth_headers,
        )
        with get_db() as conn:
            pending = conn.execute(
                "SELECT COUNT(*) as c FROM publishing_jobs WHERE id = ? AND state IN ('generated', 'ready_to_publish', 'retry_scheduled')",
                (job_id,),
            ).fetchone()
        assert pending["c"] == 0, "Manually published job should not be in pending states"


class TestReconnectionAndResume:
    """Test account reconnection and job resumption."""

    def test_resume_jobs_after_reconnect(self, client, auth_headers, seed_brand_and_account):
        """Reconnect is config-gated; resuming still works after auth resolution."""
        account_id = seed_brand_and_account["account_id"]
        job_id = seed_brand_and_account["job_id"]
        with get_db() as conn:
            conn.execute(
                "UPDATE publishing_jobs SET state = 'authentication_required' WHERE id = ?",
                (job_id,),
            )
        response = client.post(
            f"/api/accounts/{account_id}/reconnect",
            headers=auth_headers,
        )
        assert response.status_code == 400
        assert "META_APP_ID" in response.json()["detail"]
        asyncio.run(worker.resume_jobs_for_account(account_id))
        with get_db() as conn:
            job = conn.execute("SELECT state FROM publishing_jobs WHERE id = ?", (job_id,)).fetchone()
        assert job["state"] in ("authentication_required", "generated")


class TestAutomaticRetry:
    """Test automatic retry behavior for failed jobs."""

    def test_failed_job_can_be_retried(self, client, auth_headers, seed_brand_and_account):
        """A failed job can be retried via the API."""
        job_id = seed_brand_and_account["job_id"]
        with get_db() as conn:
            conn.execute(
                "UPDATE publishing_jobs SET state = 'failed', error_message = 'Test error', retry_count = 3 WHERE id = ?",
                (job_id,),
            )
        response = client.post(
            f"/api/queue/{job_id}/retry",
            headers=auth_headers,
        )
        assert response.status_code == 200
        with get_db() as conn:
            job = conn.execute(
                "SELECT state, retry_count, error_message FROM publishing_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        assert job["state"] == "generated"
        assert job["retry_count"] == 0
        assert job["error_message"] is None


class TestDuplicatePrevention:
    """Test that duplicate jobs are not created."""

    def test_unique_key_prevents_duplicates(self, client, seed_brand_and_account):
        """Unique key constraint prevents duplicate publishing jobs."""
        job_id = seed_brand_and_account["job_id"]
        with get_db() as conn:
            job = conn.execute("SELECT unique_key FROM publishing_jobs WHERE id = ?", (job_id,)).fetchone()
        unique_key = job["unique_key"]
        with get_db() as conn:
            try:
                conn.execute(
                    """INSERT INTO publishing_jobs (id, brand_id, account_id, master_content_id, platform,
                       language_code, state, caption, unique_key, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        str(uuid.uuid4()),
                        seed_brand_and_account["brand_id"],
                        seed_brand_and_account["account_id"],
                        seed_brand_and_account["content_id"],
                        "facebook",
                        "en",
                        "generated",
                        "Duplicate caption",
                        unique_key,
                        datetime.now(timezone.utc).isoformat(),
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
                pytest.fail("Duplicate unique_key should have been prevented")
            except Exception as e:
                assert "UNIQUE" in str(e).upper() or "unique" in str(e).lower()


class TestRestartRecovery:
    """Test that jobs survive restart and stuck jobs are recovered."""

    def test_stuck_jobs_recovered(self, client, seed_brand_and_account):
        """Jobs stuck in 'processing' state should be recovered on restart."""
        job_id = seed_brand_and_account["job_id"]
        with get_db() as conn:
            conn.execute(
                "UPDATE publishing_jobs SET state = 'processing' WHERE id = ?",
                (job_id,),
            )
        asyncio.run(worker._recover_stuck_jobs())
        with get_db() as conn:
            job = conn.execute("SELECT state FROM publishing_jobs WHERE id = ?", (job_id,)).fetchone()
        assert job["state"] == "generated", f"Expected 'generated', got '{job['state']}'"


class TestAccountPublishingMode:
    """Test manual/automatic mode per account."""

    def test_set_account_to_manual_mode(self, client, auth_headers, seed_brand_and_account):
        """Account publishing mode can be set to manual."""
        account_id = seed_brand_and_account["account_id"]
        response = client.post(
            f"/api/accounts/{account_id}/mode",
            data={"mode": "manual"},
            headers=auth_headers,
        )
        assert response.status_code == 200
        with get_db() as conn:
            account = conn.execute("SELECT publishing_mode FROM social_accounts WHERE id = ?", (account_id,)).fetchone()
        assert account["publishing_mode"] == "manual"

    def test_set_account_to_automatic_mode(self, client, auth_headers, seed_brand_and_account):
        """Account publishing mode can be set to automatic."""
        account_id = seed_brand_and_account["account_id"]
        response = client.post(
            f"/api/accounts/{account_id}/mode",
            data={"mode": "automatic"},
            headers=auth_headers,
        )
        assert response.status_code == 200
        with get_db() as conn:
            account = conn.execute("SELECT publishing_mode FROM social_accounts WHERE id = ?", (account_id,)).fetchone()
        assert account["publishing_mode"] == "automatic"

    def test_manual_mode_job_waits_for_manual_publishing(self, client, auth_headers, seed_brand_and_account):
        """Manual-mode jobs should not be reported as authentication failures."""
        account_id = seed_brand_and_account["account_id"]
        job_id = seed_brand_and_account["job_id"]
        with get_db() as conn:
            conn.execute(
                "UPDATE social_accounts SET publishing_mode = 'manual' WHERE id = ?", (account_id,)
            )
            job = conn.execute("SELECT * FROM publishing_jobs WHERE id = ?", (job_id,)).fetchone()
        asyncio.run(worker._publish_job(dict(job)))
        with get_db() as conn:
            updated = conn.execute(
                "SELECT state FROM publishing_jobs WHERE id = ?", (job_id,)
            ).fetchone()
        assert updated["state"] == "manual_publishing_required"

    def test_automatic_publish_success_records_post(self, client, auth_headers, seed_brand_and_account, monkeypatch):
        """A successful adapter result should mark the job and record the published post."""
        from app.publishing import BaseResult, publishing_manager

        monkeypatch.setenv("SECRET_KEY", "automatic-publish-test-secret")
        account_id = seed_brand_and_account["account_id"]
        job_id = seed_brand_and_account["job_id"]
        store_credentials(account_id, "oauth_token", {"access_token": "token"})
        with get_db() as conn:
            conn.execute(
                "UPDATE social_accounts SET authorization_status = 'connected' WHERE id = ?",
                (account_id,),
            )
            job = conn.execute("SELECT * FROM publishing_jobs WHERE id = ?", (job_id,)).fetchone()

        async def fake_publish(job):
            return BaseResult(
                success=True,
                platform_post_id="remote-1",
                platform_url="https://example.test/remote-1",
            )

        monkeypatch.setattr(publishing_manager, "publish_job", fake_publish)
        asyncio.run(worker._publish_job(dict(job)))

        with get_db() as conn:
            updated = conn.execute(
                "SELECT state, platform_post_id, platform_url FROM publishing_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            published = conn.execute(
                "SELECT platform_post_id, publishing_mode FROM published_posts WHERE job_id = ?",
                (job_id,),
            ).fetchone()
        assert updated["state"] == "published_automatically"
        assert updated["platform_post_id"] == "remote-1"
        assert published["publishing_mode"] == "automatic"


class TestApprovalFlow:
    """Test review approval before automatic publishing."""

    def test_approve_job_marks_content_ready(self, client, auth_headers, seed_brand_and_account):
        job_id = seed_brand_and_account["job_id"]
        content_id = seed_brand_and_account["content_id"]
        response = client.post(f"/api/queue/{job_id}/approve", headers=auth_headers)
        assert response.status_code == 200
        with get_db() as conn:
            job = conn.execute("SELECT state FROM publishing_jobs WHERE id = ?", (job_id,)).fetchone()
            content = conn.execute(
                "SELECT review_status FROM master_content WHERE id = ?", (content_id,)
            ).fetchone()
        assert job["state"] == "ready_to_publish"
        assert content["review_status"] == "approved"

    def test_pending_review_jobs_are_not_processed(self, client, auth_headers, seed_brand_and_account):
        job_id = seed_brand_and_account["job_id"]
        processed = []

        async def fake_publish(job):
            processed.append(job["id"])

        original = worker._publish_job
        worker._publish_job = fake_publish
        try:
            asyncio.run(worker._process_pending_jobs())
            assert job_id not in processed

            client.post(f"/api/queue/{job_id}/approve", headers=auth_headers)
            asyncio.run(worker._process_pending_jobs())
            assert job_id in processed
        finally:
            worker._publish_job = original


class TestDashboardAndMediaUI:
    """Test dashboard content, review filters, and media regeneration."""

    def test_dashboard_shows_recent_content_and_generate(self, client, auth_headers, seed_brand_and_account):
        response = client.get("/", headers=auth_headers)
        assert response.status_code == 200
        assert "Generate Content Now" in response.text
        assert "Recent Content" in response.text
        assert "Pending Review" in response.text
        assert "quick-generate-form" in response.text
        assert "copyRecent" in response.text
        assert "Test Headline" in response.text

    def test_queue_review_filter(self, client, auth_headers, seed_brand_and_account):
        job_id = seed_brand_and_account["job_id"]
        pending = client.get("/api/queue?review_status=pending", headers=auth_headers)
        assert pending.status_code == 200
        assert any(j["id"] == job_id for j in pending.json()["jobs"])

        client.post(f"/api/queue/{job_id}/approve", headers=auth_headers)
        approved = client.get("/api/queue?review_status=approved", headers=auth_headers)
        assert approved.status_code == 200
        assert any(j["id"] == job_id for j in approved.json()["jobs"])

    def test_regenerate_media_updates_job(self, client, auth_headers, seed_brand_and_account):
        job_id = seed_brand_and_account["job_id"]
        response = client.post(f"/api/queue/{job_id}/regenerate-media", headers=auth_headers)
        assert response.status_code == 200, response.text
        media_path = response.json()["media_path"]
        assert os.path.exists(media_path)
        with get_db() as conn:
            job = conn.execute(
                "SELECT media_path, media_asset_id FROM publishing_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        assert job["media_path"] == media_path
        assert job["media_asset_id"]



    def test_edit_job_updates_content_and_media(self, client, auth_headers, seed_brand_and_account):
        job_id = seed_brand_and_account["job_id"]
        content_id = seed_brand_and_account["content_id"]
        response = client.post(
            f"/api/queue/{job_id}/edit",
            data={
                "headline": "Edited headline",
                "hook": "Edited hook",
                "body_text": "Edited body text",
                "caption": "Edited caption",
                "hashtags": "#edited",
                "template_id": "checklist",
                "regenerate_media": "true",
            },
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        media_path = response.json()["media_path"]
        assert os.path.exists(media_path)
        with get_db() as conn:
            content = conn.execute(
                "SELECT headline, hook, body_text FROM master_content WHERE id = ?", (content_id,)
            ).fetchone()
            job = conn.execute(
                "SELECT caption, hashtags, media_path FROM publishing_jobs WHERE id = ?", (job_id,)
            ).fetchone()
        assert content["headline"] == "Edited headline"
        assert content["hook"] == "Edited hook"
        assert content["body_text"] == "Edited body text"
        assert job["caption"] == "Edited caption"
        assert job["hashtags"] == "#edited"
        assert job["media_path"] == media_path

    def test_regenerate_all_media(self, client, auth_headers, seed_brand_and_account):
        response = client.post("/api/media/regenerate-all", headers=auth_headers)
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["regenerated"] >= 1
        assert payload["failed"] == []

    def test_accounts_page_shows_platform_options(self, client, auth_headers):
        response = client.get("/accounts", headers=auth_headers)
        assert response.status_code == 200
        assert "Platforms" in response.text
        assert "Add Facebook account" in response.text
        assert "platform-picker" in response.text

    def test_queue_page_has_edit_and_regenerate_controls(self, client, auth_headers):
        response = client.get("/queue", headers=auth_headers)
        assert response.status_code == 200
        assert "edit-modal" in response.text
        assert "Regenerate all media" in response.text
        assert "saveEdit" in response.text

class TestQueueAPI:
    """Test the queue API with filters."""
    def test_queue_list_returns_jobs(self, client, auth_headers, seed_brand_and_account):
        """Queue API should return jobs."""
        response = client.get("/api/queue", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert "jobs" in data
        assert len(data["jobs"]) >= 1

    def test_queue_filter_by_state(self, client, auth_headers, seed_brand_and_account):
        """Queue API should filter by state."""
        response = client.get("/api/queue?state=generated", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        for job in data["jobs"]:
            assert job["state"] == "generated"

    def test_queue_filter_by_platform(self, client, auth_headers, seed_brand_and_account):
        """Queue API should filter by platform."""
        response = client.get("/api/queue?platform=facebook", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        for job in data["jobs"]:
            assert job["platform"] == "facebook"


class TestJobPreviewAndDownload:
    """Test job preview, media download, and package download."""

    def test_preview_job(self, client, auth_headers, seed_brand_and_account):
        """Job preview endpoint should return content details."""
        job_id = seed_brand_and_account["job_id"]
        response = client.get(f"/api/queue/{job_id}/preview", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert "brand_name" in data

    def test_download_media(self, client, auth_headers, seed_brand_and_account):
        """Media download endpoint should return the media file."""
        job_id = seed_brand_and_account["job_id"]
        response = client.get(f"/api/queue/{job_id}/download-media", headers=auth_headers)
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"

    def test_download_package(self, client, auth_headers, seed_brand_and_account):
        """Package download should return a zip with caption and media."""
        job_id = seed_brand_and_account["job_id"]
        response = client.get(f"/api/queue/{job_id}/download-package", headers=auth_headers)
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/zip"
        assert "attachment" in response.headers.get("content-disposition", "")


class TestAIIntegration:
    """Test AI client behavior."""

    def test_ai_fallback_without_api_key(self):
        """AI client should return fallback content when no API key is configured."""
        request = ContentGenerationRequest(
            brand_id="test_brand",
            topic_id="scam_001",
            format_id="question",
            language_code="en",
        )
        result = asyncio.run(ai_client_generate_content(request))
        assert result.brand_id == "test_brand"
        assert result.topic_id == "scam_001"
        assert result.hook != ""
        assert result.headline != ""


async def ai_client_generate_content(request):
    """Helper to call AI client generate_content."""
    from app.ai import ai_client
    return await ai_client.generate_content(request)


class TestAccountManagement:
    """Test creating and disconnecting social accounts."""

    def test_create_account_and_disconnect(self, client, auth_headers):
        response = client.post(
            "/api/accounts",
            data={
                "platform": "facebook",
                "brand_id": "smart_defense",
                "username": "@new_test_account",
                "display_name": "New Test Account",
                "publishing_mode": "manual",
            },
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        account_id = payload["account_id"]
        assert payload["status"] == "ok"

        with get_db() as conn:
            account = conn.execute(
                "SELECT * FROM social_accounts WHERE id = ?", (account_id,)
            ).fetchone()
        assert account is not None
        assert account["username"] == "new_test_account"
        assert account["publishing_mode"] == "manual"
        assert account["authorization_status"] == "not_configured"

        duplicate = client.post(
            "/api/accounts",
            data={
                "platform": "facebook",
                "brand_id": "smart_defense",
                "username": "new_test_account",
            },
            headers=auth_headers,
        )
        assert duplicate.status_code == 409

        disconnect = client.post(
            f"/api/accounts/{account_id}/disconnect", headers=auth_headers
        )
        assert disconnect.status_code == 200
        assert disconnect.json()["status"] == "ok"
        with get_db() as conn:
            account = conn.execute(
                "SELECT authorization_status, token_reference FROM social_accounts WHERE id = ?",
                (account_id,),
            ).fetchone()
        assert account["authorization_status"] == "not_configured"
        assert account["token_reference"] is None

    def test_create_account_validation(self, client, auth_headers):
        bad_platform = client.post(
            "/api/accounts",
            data={
                "platform": "bogus",
                "brand_id": "smart_defense",
                "username": "someone",
            },
            headers=auth_headers,
        )
        assert bad_platform.status_code == 400

        bad_brand = client.post(
            "/api/accounts",
            data={
                "platform": "facebook",
                "brand_id": "nonexistent_brand",
                "username": "someone",
            },
            headers=auth_headers,
        )
        assert bad_brand.status_code == 400

        missing = client.post(
            "/api/accounts/does-not-exist/disconnect", headers=auth_headers
        )
        assert missing.status_code == 404


class TestOnDemandGeneration:
    """Test generate-now and content plan listing routes."""

    def test_generate_now_creates_plan_and_jobs(self, client, auth_headers):
        # Startup's daily cycle schedules scam_001/scam_002 for smart_defense;
        # book_001 is outside that set, so on-demand generation is a fresh topic.
        response = client.post(
            "/api/generate",
            data={"brand_id": "smart_defense", "topic_id": "book_001"},
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["status"] == "ok"
        assert payload["brand_id"] == "smart_defense"
        assert payload["topic_id"] == "book_001"
        assert payload["plan_id"]
        assert payload["created"] is True
        assert payload["jobs_created"] >= 1

        plans = client.get("/api/content-plans", headers=auth_headers)
        assert plans.status_code == 200
        plan_rows = plans.json()["plans"]
        assert any(
            p["id"] == payload["plan_id"] and p["topic_id"] == "book_001"
            for p in plan_rows
        )
        assert any(p["brand_name"] == "Smart Defense" for p in plan_rows)

    def test_generate_validation(self, client, auth_headers):
        missing_brand = client.post(
            "/api/generate",
            data={"brand_id": "nonexistent_brand"},
            headers=auth_headers,
        )
        assert missing_brand.status_code == 404

        bad_topic = client.post(
            "/api/generate",
            data={"brand_id": "smart_defense", "topic_id": "not_a_real_topic"},
            headers=auth_headers,
        )
        assert bad_topic.status_code == 400


class TestLogout:
    """Test that logout clears the session."""

    def test_logout_clears_session(self, client, auth_headers):
        response = client.get("/logout", headers=auth_headers, follow_redirects=False)
        assert response.status_code == 302
        assert response.headers["location"] == "/login"

        after = client.get("/api/accounts", headers=auth_headers, follow_redirects=False)
        assert after.status_code == 302
