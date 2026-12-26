"""Config-gated OAuth helpers for social platform account connections."""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import httpx


class OAuthConfigError(RuntimeError):
    """Raised when provider OAuth configuration is incomplete."""


class OAuthError(RuntimeError):
    """Raised when a provider rejects an authorization or token request."""


PROVIDERS: Dict[str, Dict[str, Any]] = {
    "meta": {
        "name": "Meta",
        "client_env": ("META_APP_ID", "META_APP_SECRET"),
        "auth_url": "https://www.facebook.com/v21.0/dialog/oauth",
        "token_url": "https://graph.facebook.com/v21.0/oauth/access_token",
        "token_method": "GET",
        "platform_scopes": {
            "facebook": ["pages_show_list", "pages_read_engagement", "pages_manage_posts"],
            "instagram": [
                "instagram_basic",
                "instagram_content_publish",
                "pages_show_list",
                "pages_read_engagement",
            ],
            "threads": ["threads_basic", "threads_content_publish"],
        },
        "auth_params": {},
    },
    "google": {
        "name": "Google",
        "client_env": ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
        "auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "token_method": "POST",
        "platform_scopes": {
            "youtube": ["https://www.googleapis.com/auth/youtube.upload"],
        },
        "auth_params": {"access_type": "offline", "prompt": "consent"},
    },
    "linkedin": {
        "name": "LinkedIn",
        "client_env": ("LINKEDIN_CLIENT_ID", "LINKEDIN_CLIENT_SECRET"),
        "auth_url": "https://www.linkedin.com/oauth/v2/authorization",
        "token_url": "https://www.linkedin.com/oauth/v2/accessToken",
        "token_method": "POST",
        "platform_scopes": {
            "linkedin": ["w_member_social", "r_liteprofile"],
        },
        "auth_params": {},
    },
    "pinterest": {
        "name": "Pinterest",
        "client_env": ("PINTEREST_APP_ID", "PINTEREST_APP_SECRET"),
        "auth_url": "https://www.pinterest.com/oauth/",
        "token_url": "https://api.pinterest.com/v5/oauth/token",
        "token_method": "POST_BASIC",
        "platform_scopes": {
            "pinterest": ["boards:read", "pins:read", "pins:write"],
        },
        "auth_params": {},
    },
    "tiktok": {
        "name": "TikTok",
        "client_env": ("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET"),
        "auth_url": "https://www.tiktok.com/v2/auth/authorize/",
        "token_url": "https://open.tiktokapis.com/v2/oauth/token/",
        "token_method": "POST_TIKTOK",
        "platform_scopes": {
            "tiktok": ["user.info.basic", "video.publish", "video.upload"],
        },
        "auth_params": {},
    },
}


def provider_for_platform(platform_id: str, platforms_config: Optional[dict] = None) -> Optional[str]:
    """Resolve the OAuth provider declared by a platform configuration entry."""
    platforms = (platforms_config or {}).get("platforms", []) or []
    for platform in platforms:
        if platform.get("id") == platform_id:
            provider = platform.get("oauth_provider")
            return None if provider in (None, "", "none") else str(provider)
    return None


def missing_configuration(provider: str) -> List[str]:
    """Return the environment variables required by a provider that are unset."""
    config = PROVIDERS.get(provider)
    if not config:
        return []
    return [name for name in config["client_env"] if not os.getenv(name)]


def client_credentials(provider: str) -> tuple:
    config = PROVIDERS.get(provider)
    if not config:
        raise OAuthConfigError(f"Unsupported OAuth provider: {provider}")
    client_id_env, client_secret_env = config["client_env"]
    client_id = os.getenv(client_id_env, "")
    client_secret = os.getenv(client_secret_env, "")
    missing = [name for name, value in ((client_id_env, client_id), (client_secret_env, client_secret)) if not value]
    if missing:
        raise OAuthConfigError(
            f"{config['name']} OAuth is not configured. Set {', '.join(missing)}."
        )
    return client_id, client_secret


def redirect_uri_for(provider: str, request) -> str:
    """Resolve the provider-specific redirect URI, falling back to the request host."""
    configured = os.getenv(f"{provider.upper()}_REDIRECT_URI") or os.getenv("OAUTH_REDIRECT_URI")
    if configured:
        return configured
    base = str(request.base_url).rstrip("/")
    return f"{base}/api/oauth/callback"


def _state_key() -> bytes:
    material = os.getenv("CREDENTIALS_KEY") or os.getenv("SECRET_KEY")
    if not material:
        raise OAuthConfigError("Set CREDENTIALS_KEY or SECRET_KEY before starting OAuth.")
    return hashlib.sha256(material.encode("utf-8")).digest()


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def sign_state(account_id: str, platform: str, provider: str, ttl_seconds: int = 600) -> str:
    """Create a signed, expiring OAuth state value without server-side storage."""
    now = int(time.time())
    payload = {
        "account_id": account_id,
        "platform": platform,
        "provider": provider,
        "iat": now,
        "exp": now + ttl_seconds,
        "nonce": secrets.token_urlsafe(16),
    }
    encoded = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(_state_key(), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_b64encode(signature)}"


def verify_state(state: str, max_age_seconds: int = 600) -> Dict[str, Any]:
    """Validate an OAuth state value and return its payload."""
    try:
        encoded, signature = state.split(".", 1)
        expected = hmac.new(_state_key(), encoded.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64decode(signature), expected):
            raise ValueError("Invalid OAuth state signature")
        payload = json.loads(_b64decode(encoded).decode("utf-8"))
    except Exception as exc:
        raise ValueError("Invalid OAuth state") from exc

    now = int(time.time())
    if int(payload.get("exp", 0)) < now:
        raise ValueError("OAuth state has expired")
    if int(payload.get("iat", now)) > now + 60:
        raise ValueError("OAuth state is not valid yet")
    if max_age_seconds and now - int(payload.get("iat", now)) > max_age_seconds:
        raise ValueError("OAuth state is too old")
    if not payload.get("account_id") or not payload.get("platform") or not payload.get("provider"):
        raise ValueError("OAuth state is missing required fields")
    return payload


def authorization_url(provider: str, platform: str, state: str, redirect_uri: str) -> str:
    """Build a provider authorization URL for one platform."""
    config = PROVIDERS.get(provider)
    if not config:
        raise OAuthConfigError(f"Unsupported OAuth provider: {provider}")
    client_id, _ = client_credentials(provider)
    scopes = config["platform_scopes"].get(platform)
    if not scopes:
        raise OAuthConfigError(f"{config['name']} does not support OAuth for platform '{platform}'.")

    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": ",".join(scopes),
        "state": state,
    }
    params.update(config.get("auth_params", {}))
    if provider == "tiktok":
        params["client_key"] = client_id
        params.pop("client_id", None)
    return f"{config['auth_url']}?{urlencode(params)}"


def requested_scopes(provider: str, platform: str) -> List[str]:
    config = PROVIDERS.get(provider)
    if not config:
        return []
    return list(config["platform_scopes"].get(platform, []))


async def exchange_code(
    provider: str, platform: str, code: str, redirect_uri: str
) -> Dict[str, Any]:
    """Exchange an authorization code for tokens using the provider's endpoint."""
    config = PROVIDERS.get(provider)
    if not config:
        raise OAuthConfigError(f"Unsupported OAuth provider: {provider}")
    client_id, client_secret = client_credentials(provider)
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
    }
    method = config["token_method"]
    auth = None

    if method == "GET":
        params = {**data, "client_id": client_id, "client_secret": client_secret}
    elif method == "POST_BASIC":
        auth = (client_id, client_secret)
        params = data
    elif method == "POST_TIKTOK":
        params = {**data, "client_key": client_id, "client_secret": client_secret}
    else:
        params = {**data, "client_id": client_id, "client_secret": client_secret}

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            if method == "GET":
                response = await client.get(config["token_url"], params=params)
            else:
                response = await client.post(config["token_url"], data=params, auth=auth)
    except httpx.HTTPError as exc:
        raise OAuthError(f"Token exchange request failed: {exc}") from exc

    if response.status_code >= 400:
        raise OAuthError(
            f"Token exchange failed with HTTP {response.status_code}: {response.text[:300]}"
        )
    try:
        token_data = response.json()
    except ValueError as exc:
        raise OAuthError("Token endpoint returned a non-JSON response") from exc
    if not isinstance(token_data, dict) or not token_data.get("access_token"):
        raise OAuthError("Token endpoint response did not include an access token")

    token_data.setdefault("requested_scopes", requested_scopes(provider, platform))
    token_data.setdefault("platform", platform)
    token_data.setdefault("provider", provider)
    return token_data
