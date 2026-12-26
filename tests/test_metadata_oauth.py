"""Tests for metadata resolution, OAuth configuration gating, and credentials."""

import os
import sys
import tempfile
import uuid
from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("AUTOMATION_ENABLED", "false")
os.environ.setdefault("ADMIN_USERNAME", "test_admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password")
os.environ.setdefault("OPENROUTER_API_KEY", "")
os.environ.setdefault("DISCORD_WEBHOOK_URL", "")
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-metadata-tests")

from fastapi.testclient import TestClient

from app import oauth
from app.ai import ContentGenerationRequest, ai_client
from app.credentials import delete_credentials, encrypt_secret, decrypt_secret, load_credentials, store_credentials
from app.database import get_db, init_db
from app.main import app
from app.worker import Worker


def load_config(name: str) -> dict:
    with open(PROJECT_ROOT / "config" / name, "r", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


@pytest.fixture
def worker_state():
    worker = Worker()
    worker.set_app_state({
        "topics": load_config("topics.yaml"),
        "content_formats": load_config("content_formats.yaml"),
        "languages": load_config("languages.yaml"),
        "platforms": load_config("platforms.yaml"),
    })
    return worker


@pytest.fixture
def smart_defense_brand() -> dict:
    with open(PROJECT_ROOT / "config" / "brands" / "smart_defense.yaml", "r", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def test_format_candidates_use_brand_group_intersection(worker_state, smart_defense_brand):
    context = worker_state._find_topic_context("scam_001")
    assert context["group_name"] == "scam_awareness"
    candidates = worker_state._candidate_formats(smart_defense_brand, context)
    assert candidates == ["scam_warning", "checklist"]


def test_format_selection_is_deterministic(worker_state, smart_defense_brand):
    context = worker_state._find_topic_context("scam_001")
    candidates = worker_state._candidate_formats(smart_defense_brand, context)
    first = worker_state._select_format("smart_defense", "scam_001", "2026-01-01", candidates)
    second = worker_state._select_format("smart_defense", "scam_001", "2026-01-01", candidates)
    assert first == second
    assert first in candidates


def test_language_resolution_and_fallback(worker_state):
    code, meta = worker_state._resolve_language({"languages": {"primary": "ar"}})
    assert code == "ar"
    assert meta["name"] == "Arabic"
    code, meta = worker_state._resolve_language({"languages": {"primary": "zz"}})
    assert code == "en"
    assert meta["name"] == "English"


def test_generation_request_contains_resolved_metadata(worker_state, smart_defense_brand):
    request, format_id, format_meta, context, language_code = worker_state._build_generation_request(
        smart_defense_brand, "scam_001", "2026-01-01"
    )
    assert format_id in ("scam_warning", "checklist")
    assert format_meta["id"] in ("scam_warning", "checklist")
    assert language_code == "en"
    assert request.topic_title == "Fake job offers asking for upfront payment"
    assert request.topic_category == "scam_awareness"
    assert request.brand_name == "Smart Defense"
    assert request.call_to_action == "Follow for practical tips"
    assert request.language_name == "English"
    assert request.audience_age_min == 20
    assert request.audience_age_max == 65
    assert "scam_awareness" in request.interests


def test_fallback_content_uses_topic_title_and_selected_format(worker_state, smart_defense_brand):
    request, format_id, _, _, _ = worker_state._build_generation_request(
        smart_defense_brand, "scam_001", "2026-01-01"
    )
    content = ai_client._fallback_content(request)
    assert content.headline == request.topic_title
    assert content.format_id == format_id
    assert content.content_format == format_id
    assert "scam_001" not in content.headline
    assert content.hook
    assert content.body_text


def test_platform_inferred_from_account_ref(worker_state):
    assert worker_state._platform_for_destination({"account_ref": "sd_facebook_01"}) == "facebook"
    assert worker_state._platform_for_destination({"account_ref": "cw_pinterest_01"}) == "pinterest"
    assert worker_state._platform_for_destination({"account_ref": "x", "platform": "linkedin"}) == "linkedin"
    assert worker_state._platform_for_destination({"account_ref": "unknown"}) == "facebook"


def test_platform_default_publishing_mode(worker_state):
    assert worker_state._default_mode_for_platform("facebook") == "automatic"
    assert worker_state._default_mode_for_platform("tiktok") == "manual"
    assert worker_state._default_mode_for_platform("unknown") == "automatic"


def test_oauth_state_roundtrip_and_tamper_detection(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "state-test-secret")
    state = oauth.sign_state("account-1", "facebook", "meta")
    payload = oauth.verify_state(state)
    assert payload["account_id"] == "account-1"
    assert payload["platform"] == "facebook"
    assert payload["provider"] == "meta"

    with pytest.raises(ValueError):
        oauth.verify_state(state + "tampered")
    with pytest.raises(ValueError):
        oauth.verify_state(oauth.sign_state("account-1", "facebook", "meta", ttl_seconds=-1))


def test_oauth_missing_configuration_is_explicit(monkeypatch):
    monkeypatch.delenv("META_APP_ID", raising=False)
    monkeypatch.delenv("META_APP_SECRET", raising=False)
    assert oauth.missing_configuration("meta") == ["META_APP_ID", "META_APP_SECRET"]
    with pytest.raises(oauth.OAuthConfigError) as excinfo:
        oauth.client_credentials("meta")
    assert "META_APP_ID" in str(excinfo.value)


def test_authorization_url_contains_provider_parameters(monkeypatch):
    monkeypatch.setenv("META_APP_ID", "app-id")
    monkeypatch.setenv("META_APP_SECRET", "app-secret")
    url = oauth.authorization_url(
        "meta", "facebook", "signed-state", "https://example.test/api/oauth/callback"
    )
    assert url.startswith("https://www.facebook.com/v21.0/dialog/oauth?")
    assert "client_id=app-id" in url
    assert "state=signed-state" in url
    assert "pages_manage_posts" in url


def test_credentials_are_encrypted_at_rest(monkeypatch, tmp_path):
    import app.database as database

    monkeypatch.setattr(database, "DATABASE_URL", str(tmp_path / "creds.db"))
    init_db()
    account_id = str(uuid.uuid4())
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO workspaces (id, name) VALUES ('default', 'Default')")
        conn.execute(
            """INSERT INTO social_accounts (id, platform, username, authorization_status, publishing_mode)
               VALUES (?, 'facebook', 'tester', 'not_configured', 'automatic')""",
            (account_id,),
        )

    token = "super-secret-access-token"
    assert encrypt_secret(token) != token
    assert decrypt_secret(encrypt_secret(token)) == token

    store_credentials(account_id, "oauth_token", {"access_token": token, "scope": "pages"})
    loaded = load_credentials(account_id, "oauth_token")
    assert loaded == {"access_token": token, "scope": "pages"}

    with get_db() as conn:
        stored = conn.execute(
            "SELECT encrypted_value FROM encrypted_credentials WHERE account_id = ?", (account_id,)
        ).fetchone()["encrypted_value"]
    assert token not in stored

    assert delete_credentials(account_id) == 1
    assert load_credentials(account_id, "oauth_token") is None


@pytest.fixture
def client(monkeypatch, tmp_path):
    import app.database as database

    db_path = tmp_path / "api.db"
    monkeypatch.setattr(database, "DATABASE_URL", str(db_path))
    monkeypatch.setenv("DATABASE_URL", str(db_path))
    monkeypatch.setenv("GENERATED_MEDIA_PATH", str(tmp_path / "generated"))
    init_db()
    from app.main import load_topics

    database.seed_topics(load_topics())
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def auth_headers(client):
    response = client.post(
        "/login",
        data={"username": "test_admin", "password": "test_password"},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert response.status_code in (302, 200)
    return {"Cookie": f"session_token={response.cookies.get('session_token', '')}"}


def _create_account(platform: str) -> str:
    account_id = str(uuid.uuid4())
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO workspaces (id, name) VALUES ('default', 'Default')")
        conn.execute(
            """INSERT INTO social_accounts (id, platform, username, authorization_status, publishing_mode)
               VALUES (?, ?, 'tester', 'not_configured', 'automatic')""",
            (account_id, platform),
        )
    return account_id


def test_connect_reports_missing_provider_configuration(client, auth_headers, monkeypatch):
    monkeypatch.delenv("META_APP_ID", raising=False)
    monkeypatch.delenv("META_APP_SECRET", raising=False)
    account_id = _create_account("facebook")
    response = client.post(f"/api/accounts/{account_id}/connect", headers=auth_headers)
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "META_APP_ID" in detail
    assert "META_APP_SECRET" in detail


def test_connect_manual_platform_does_not_fake_oauth(client, auth_headers):
    account_id = _create_account("manual")
    response = client.post(f"/api/accounts/{account_id}/connect", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "manual"
    assert data["manual"] is True


def test_connect_returns_redirect_when_provider_configured(client, auth_headers, monkeypatch):
    monkeypatch.setenv("META_APP_ID", "app-id")
    monkeypatch.setenv("META_APP_SECRET", "app-secret")
    account_id = _create_account("facebook")
    response = client.post(f"/api/accounts/{account_id}/connect", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "redirect"
    assert data["authorization_url"].startswith("https://www.facebook.com/")


def test_oauth_callback_stores_encrypted_credentials(client, monkeypatch):
    async def fake_exchange(provider, platform, code, redirect_uri):
        return {
            "access_token": "token-abc",
            "expires_in": 3600,
            "scope": "pages_manage_posts",
            "requested_scopes": ["pages_manage_posts"],
        }

    monkeypatch.setattr(oauth, "exchange_code", fake_exchange)
    monkeypatch.setenv("SECRET_KEY", "callback-test-secret")
    account_id = _create_account("facebook")
    state = oauth.sign_state(account_id, "facebook", "meta")
    response = client.get(
        f"/api/oauth/callback?code=abc&state={state}", follow_redirects=False
    )
    assert response.status_code == 302
    assert response.headers["location"].startswith("/accounts?oauth=connected")

    with get_db() as conn:
        account = conn.execute(
            "SELECT authorization_status, granted_scopes, token_reference FROM social_accounts WHERE id = ?",
            (account_id,),
        ).fetchone()
    assert account["authorization_status"] == "connected"
    assert account["granted_scopes"] == "pages_manage_posts"
    assert account["token_reference"].startswith("meta:facebook:")

    stored = load_credentials(account_id)
    assert stored["access_token"] == "token-abc"


def test_oauth_callback_rejects_invalid_state(client):
    response = client.get(
        "/api/oauth/callback?code=abc&state=not-a-valid-state", follow_redirects=False
    )
    assert response.status_code == 302
    assert response.headers["location"].startswith("/accounts?oauth=error")


def test_queue_page_has_language_filter(client, auth_headers):
    response = client.get("/queue", headers=auth_headers)
    assert response.status_code == 200
    assert 'id="filter-lang"' in response.text


def test_settings_page_shows_ai_and_oauth_diagnostics(client, auth_headers):
    response = client.get("/settings", headers=auth_headers)
    assert response.status_code == 200
    assert "AI &amp; Budget" in response.text
    assert "Social OAuth Configuration" in response.text
