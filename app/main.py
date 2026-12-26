import asyncio
import hashlib
import json
import os
import secrets
import sys
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

# Load .env file when running locally (Docker Compose loads it automatically)
load_dotenv()

# Allow running as: python app/main.py
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yaml
from fastapi import (
    Depends,
    FastAPI,
    Form,
    HTTPException,
    Request,
    Response,
    status,
)
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app.database import get_db, init_db, seed_topics, seed_brands
from app.worker import worker, WorkerState
from app import oauth
from app.credentials import CredentialError, store_credentials

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"

app_state: Dict[str, Any] = {}


def load_yaml(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


class Settings(BaseModel):
    app_name: str = "Social Brand Engine"
    timezone: str = "UTC"
    mode: str = "review"
    automation_enabled: bool = True
    worker_concurrency: int = 1
    queue_interval_seconds: int = 30
    content_buffer_days: int = 7
    max_retries: int = 3
    pause_on_auth_error: bool = True
    prevent_duplicates: bool = True
    ai_provider: str = "openrouter"
    monthly_budget_usd: float = 4.0
    free_first: bool = True
    paid_fallback_enabled: bool = False
    daily_request_budget: int = 35
    publishing_enabled: bool = True
    require_initial_approval: bool = True
    manual_fallback: bool = True
    database: str = "/data/app.db"
    generated_media: str = "/data/generated"
    published_media_retention_days: int = 30
    backup_enabled: bool = True
    discord_enabled: bool = True
    daily_summary: bool = True
    authentication_errors: bool = True
    publishing_errors: bool = True
    budget_alerts: bool = True
    manual_action_required: bool = True


def load_settings() -> Settings:
    data = load_yaml(CONFIG_DIR / "settings.yaml")
    automation_enabled = data.get("automation", {}).get("enabled", True)
    env_automation = os.getenv("AUTOMATION_ENABLED")
    if env_automation is not None:
        automation_enabled = env_automation.strip().lower() in ("1", "true", "yes", "on")
    return Settings(
        app_name=data.get("app", {}).get("name", "Social Brand Engine"),
        timezone=data.get("app", {}).get("timezone", "UTC"),
        mode=data.get("app", {}).get("mode", "review"),
        automation_enabled=automation_enabled,
        worker_concurrency=data.get("automation", {}).get("worker_concurrency", 1),
        queue_interval_seconds=data.get("automation", {}).get("queue_interval_seconds", 30),
        content_buffer_days=data.get("automation", {}).get("content_buffer_days", 7),
        max_retries=data.get("automation", {}).get("max_retries", 3),
        pause_on_auth_error=data.get("automation", {}).get("pause_on_auth_error", True),
        prevent_duplicates=data.get("automation", {}).get("prevent_duplicates", True),
        ai_provider=data.get("ai", {}).get("provider", "openrouter"),
        monthly_budget_usd=data.get("ai", {}).get("monthly_budget_usd", 4.0),
        free_first=data.get("ai", {}).get("free_first", True),
        paid_fallback_enabled=data.get("ai", {}).get("paid_fallback_enabled", False),
        daily_request_budget=data.get("ai", {}).get("daily_request_budget", 35),
        publishing_enabled=data.get("publishing", {}).get("enabled", True),
        require_initial_approval=data.get("publishing", {}).get("require_initial_approval", True),
        manual_fallback=data.get("publishing", {}).get("manual_fallback", True),
        database=data.get("storage", {}).get("database", "/data/app.db"),
        generated_media=data.get("storage", {}).get("generated_media", "/data/generated"),
        published_media_retention_days=data.get("storage", {}).get("published_media_retention_days", 30),
        backup_enabled=data.get("storage", {}).get("backup_enabled", True),
        discord_enabled=data.get("notifications", {}).get("discord_enabled", True),
        daily_summary=data.get("notifications", {}).get("daily_summary", True),
        authentication_errors=data.get("notifications", {}).get("authentication_errors", True),
        publishing_errors=data.get("notifications", {}).get("publishing_errors", True),
        budget_alerts=data.get("notifications", {}).get("budget_alerts", True),
        manual_action_required=data.get("notifications", {}).get("manual_action_required", True),
    )


def load_brands() -> List[dict]:
    brands = []
    brands_dir = CONFIG_DIR / "brands"
    if brands_dir.exists():
        for f in sorted(brands_dir.glob("*.yaml")):
            brands.append(load_yaml(f))
    return brands


def load_topics() -> dict:
    return load_yaml(CONFIG_DIR / "topics.yaml")


def load_content_formats() -> dict:
    return load_yaml(CONFIG_DIR / "content_formats.yaml")


def load_platforms() -> dict:
    return load_yaml(CONFIG_DIR / "platforms.yaml")


def load_languages() -> dict:
    return load_yaml(CONFIG_DIR / "languages.yaml")


def load_ai_models() -> dict:
    return load_yaml(CONFIG_DIR / "ai_models.yaml")


def load_sources() -> dict:
    return load_yaml(CONFIG_DIR / "sources.yaml")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    if hashed_password.startswith("sha256$"):
        return hashlib.sha256(plain_password.encode()).hexdigest() == hashed_password[7:]
    return hashlib.sha256(plain_password.encode()).hexdigest() == hashed_password


def get_password_hash(password: str) -> str:
    return "sha256$" + hashlib.sha256(password.encode()).hexdigest()


def create_session_token() -> str:
    return secrets.token_urlsafe(32)


SESSIONS: Dict[str, dict] = {}


async def get_current_user(request: Request) -> Optional[dict]:
    token = request.cookies.get("session_token")
    if not token or token not in SESSIONS:
        return None
    session = SESSIONS[token]
    expires = session.get("expires_at")
    if expires and datetime.fromisoformat(expires) < datetime.now(timezone.utc):
        SESSIONS.pop(token, None)
        return None
    return session


async def require_auth(request: Request) -> dict:
    user = await get_current_user(request)
    if not user:
        raise HTTPException(status_code=status.HTTP_302_FOUND, headers={"location": "/login"})
    return user


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    settings = load_settings()
    app_state["settings"] = settings
    app_state["brands"] = load_brands()
    seed_brands(app_state["brands"])
    app_state["topics"] = load_topics()
    seed_topics(app_state["topics"])
    app_state["content_formats"] = load_content_formats()
    app_state["platforms"] = load_platforms()
    app_state["languages"] = load_languages()
    app_state["ai_models"] = load_ai_models()
    app_state["sources"] = load_sources()

    from app.ai import ai_client
    from app.media import media_renderer
    from app.publishing import publishing_manager
    from app.notifications import discord_notifier

    await ai_client.initialize()
    await media_renderer.initialize()
    await publishing_manager.initialize()
    await discord_notifier.initialize(settings)

    worker.set_app_state(app_state)
    asyncio.create_task(worker.start())
    yield
    await worker.stop()


app = FastAPI(title="Social Brand Engine", lifespan=lifespan)

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))


@app.get("/health")
async def health():
    return {"status": "ok", "mode": app_state.get("settings", Settings()).mode, "worker_running": worker.is_running()}


@app.get("/media/{filename}")
async def public_media(filename: str):
    """Serve generated media for platforms that require public URLs."""
    from app.media import media_renderer

    allowed_suffixes = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".mov", ".m4v", ".webm"}
    if Path(filename).name != filename or Path(filename).suffix.lower() not in allowed_suffixes:
        raise HTTPException(status_code=404, detail="Media not found")
    file_path = media_renderer.output_dir / filename
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Media not found")
    return FileResponse(str(file_path))


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    settings: Settings = app_state.get("settings", Settings())
    return templates.TemplateResponse("login.html", {"request": request, "error": None, "app_name": settings.app_name})


@app.post("/login")
async def login(request: Request, username: str = Form(...), password: str = Form(...)):
    admin_user = os.getenv("ADMIN_USERNAME", "admin")
    admin_password = os.getenv("ADMIN_PASSWORD", "changeme")
    admin_password_hash = get_password_hash(admin_password)
    if username != admin_user or not verify_password(password, admin_password_hash):
        return HTMLResponse(
            content="<html><body><h1>Invalid credentials</h1><a href='/login'>Try again</a></body></html>",
            status_code=401,
        )
    token = create_session_token()
    SESSIONS[token] = {
        "username": username,
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(),
    }
    response = RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
    response.set_cookie(key="session_token", value=token, httponly=True, secure=False, samesite="lax")
    return response


@app.api_route("/logout", methods=["GET", "POST"])
async def logout(request: Request):
    token = request.cookies.get("session_token")
    if token:
        SESSIONS.pop(token, None)
    response = RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
    response.delete_cookie(key="session_token")
    return response


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, user: dict = Depends(require_auth)):
    brands = app_state.get("brands", [])
    settings: Settings = app_state.get("settings", Settings())
    active_brands = [b for b in brands if b.get("enabled")]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with get_db() as conn:
        connected_accounts = conn.execute(
            """SELECT COUNT(*) AS c FROM social_accounts
               WHERE authorization_status IN ('configured', 'authorized', 'connected')"""
        ).fetchone()["c"]
        published_today = conn.execute(
            "SELECT COUNT(*) AS c FROM published_posts WHERE date(published_at) = ?", (today,)
        ).fetchone()["c"]
        action_required = conn.execute(
            """SELECT COUNT(*) AS c FROM publishing_jobs
               WHERE state IN ('authentication_required', 'manual_publishing_required', 'failed')"""
        ).fetchone()["c"]
        pending_review = conn.execute(
            """SELECT COUNT(*) AS c FROM publishing_jobs pj
               JOIN master_content mc ON pj.master_content_id = mc.id
               WHERE mc.review_status = 'pending'
               AND pj.state NOT IN ('cancelled', 'published_automatically', 'published_manually')"""
        ).fetchone()["c"]
        total_accounts = conn.execute("SELECT COUNT(*) AS c FROM social_accounts").fetchone()["c"]
        recent_jobs = conn.execute(
            """SELECT pj.id as job_id, pj.caption, pj.state, pj.platform, pj.language_code,
                      pj.media_path, pj.created_at, b.name as brand_name,
                      mc.headline, mc.format_id as content_format, mc.review_status
               FROM publishing_jobs pj
               JOIN brands b ON pj.brand_id = b.id
               LEFT JOIN master_content mc ON pj.master_content_id = mc.id
               ORDER BY pj.created_at DESC
               LIMIT 8"""
        ).fetchall()
    return templates.TemplateResponse("dashboard.html", {
        "request": request,
        "user": user,
        "app_name": settings.app_name,
        "mode": settings.mode,
        "active_brands": len(active_brands),
        "connected_accounts": connected_accounts,
        "total_accounts": total_accounts,
        "published_today": published_today,
        "action_required": action_required,
        "pending_review": pending_review,
        "queue_size": worker.queue_size(),
        "brands": brands,
        "topic_groups": app_state.get("topics", {}).get("topic_groups", {}),
        "recent_jobs": [dict(row) for row in recent_jobs],
    })


@app.get("/brands", response_class=HTMLResponse)
async def brands_page(request: Request, user: dict = Depends(require_auth)):
    brands = app_state.get("brands", [])
    settings: Settings = app_state.get("settings", Settings())
    return templates.TemplateResponse("brands.html", {
        "request": request, "user": user, "brands": brands,
        "app_name": settings.app_name, "mode": settings.mode,
    })


@app.get("/accounts", response_class=HTMLResponse)
async def accounts_page(request: Request, user: dict = Depends(require_auth)):
    settings: Settings = app_state.get("settings", Settings())
    return templates.TemplateResponse("accounts.html", {
        "request": request, "user": user,
        "app_name": settings.app_name, "mode": settings.mode,
        "platforms": app_state.get("platforms", {}).get("platforms", []),
    })


@app.get("/planner", response_class=HTMLResponse)
async def planner_page(request: Request, user: dict = Depends(require_auth)):
    topics = app_state.get("topics", {})
    brands = app_state.get("brands", [])
    settings: Settings = app_state.get("settings", Settings())
    return templates.TemplateResponse("planner.html", {
        "request": request, "user": user, "topics": topics, "brands": brands,
        "app_name": settings.app_name, "mode": settings.mode,
    })


@app.get("/queue", response_class=HTMLResponse)
async def queue_page(request: Request, user: dict = Depends(require_auth)):
    settings: Settings = app_state.get("settings", Settings())
    return templates.TemplateResponse("queue.html", {
        "request": request, "user": user,
        "app_name": settings.app_name, "mode": settings.mode,
    })


@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request, user: dict = Depends(require_auth)):
    settings: Settings = app_state.get("settings", Settings())
    from app.ai import ai_client

    ai_status = await ai_client.get_status()
    from app.notifications import discord_notifier

    notification_status = discord_notifier.status()
    oauth_providers = {
        provider: {
            "name": config["name"],
            "configured": not oauth.missing_configuration(provider),
            "missing_env": oauth.missing_configuration(provider),
        }
        for provider, config in oauth.PROVIDERS.items()
    }
    return templates.TemplateResponse("settings.html", {
        "request": request,
        "user": user,
        "settings": settings,
        "app_name": settings.app_name,
        "mode": settings.mode,
        "ai_status": ai_status,
        "notification_status": notification_status,
        "oauth_providers": oauth_providers,
    })


@app.api_route("/api/reload-config", methods=["GET", "POST"])
async def reload_config(user: dict = Depends(require_auth)):
    app_state["settings"] = load_settings()
    app_state["brands"] = load_brands()
    app_state["topics"] = load_topics()
    seed_topics(app_state["topics"])
    app_state["content_formats"] = load_content_formats()
    app_state["platforms"] = load_platforms()
    app_state["languages"] = load_languages()
    app_state["ai_models"] = load_ai_models()
    app_state["sources"] = load_sources()
    return {"status": "ok"}


@app.get("/api/brands")
async def api_brands(user: dict = Depends(require_auth)):
    return app_state.get("brands", [])


@app.get("/api/topics")
async def api_topics(user: dict = Depends(require_auth)):
    return app_state.get("topics", {})


@app.get("/api/stats")
async def api_stats(user: dict = Depends(require_auth)):
    brands = app_state.get("brands", [])
    settings: Settings = app_state.get("settings", Settings())
    return {
        "active_brands": len([b for b in brands if b.get("enabled")]),
        "total_brands": len(brands),
        "mode": settings.mode,
        "worker_running": worker.is_running(),
        "queue_size": worker.queue_size(),
    }


@app.get("/api/ai/status")
async def api_ai_status(user: dict = Depends(require_auth)):
    from app.ai import ai_client

    return await ai_client.get_status()


@app.get("/api/notifications/status")
async def api_notifications_status(user: dict = Depends(require_auth)):
    from app.notifications import discord_notifier

    return discord_notifier.status()


@app.post("/api/notifications/test")
async def api_notifications_test(user: dict = Depends(require_auth)):
    from app.notifications import discord_notifier

    success = await discord_notifier.send_test()
    return {"status": "ok" if success else "error", **discord_notifier.status()}


@app.post("/api/notifications/reset-dedup")
async def api_notifications_reset_dedup(user: dict = Depends(require_auth)):
    from app.notifications import discord_notifier

    removed = discord_notifier.reset_dedup()
    return {"status": "ok", "removed": removed, **discord_notifier.status()}


@app.get("/api/oauth/status")
async def api_oauth_status(user: dict = Depends(require_auth)):
    providers = {}
    for provider, config in oauth.PROVIDERS.items():
        missing = oauth.missing_configuration(provider)
        providers[provider] = {
            "name": config["name"],
            "configured": not missing,
            "missing_env": missing,
        }
    return {"providers": providers}


# Brand management routes

@app.get("/api/brands/{brand_id}")
async def api_get_brand(brand_id: str, user: dict = Depends(require_auth)):
    brands = app_state.get("brands", [])
    for b in brands:
        if b.get("id") == brand_id:
            return b
    raise HTTPException(status_code=404, detail="Brand not found")


@app.post("/api/brands/{brand_id}/toggle")
async def api_toggle_brand(brand_id: str, user: dict = Depends(require_auth)):
    import re
    import yaml

    if not re.fullmatch(r"[a-z0-9_]+", brand_id):
        raise HTTPException(status_code=400, detail="Invalid brand id")
    brand_file = CONFIG_DIR / "brands" / f"{brand_id}.yaml"
    if not brand_file.exists():
        raise HTTPException(status_code=404, detail="Brand not found")

    with open(brand_file, "r", encoding="utf-8") as f:
        existing = yaml.safe_load(f) or {}
    new_enabled = not bool(existing.get("enabled", False))
    existing["enabled"] = new_enabled
    with open(brand_file, "w", encoding="utf-8") as f:
        yaml.dump(existing, f, default_flow_style=False, allow_unicode=True)

    brand = next((b for b in app_state.get("brands", []) if b.get("id") == brand_id), None)
    if brand is not None:
        brand["enabled"] = new_enabled
    app_state["brands"] = load_brands()
    seed_brands(app_state["brands"])
    return {"status": "ok", "enabled": new_enabled}


@app.post("/api/brands/{brand_id}/save")
async def api_save_brand(brand_id: str, brand_data: dict, user: dict = Depends(require_auth)):
    """Save brand configuration to YAML file."""
    import re
    import yaml
    from pathlib import Path

    if not re.fullmatch(r"[a-z0-9_]+", brand_id):
        raise HTTPException(status_code=400, detail="Invalid brand id")
    brands_dir = CONFIG_DIR / "brands"
    brand_file = brands_dir / f"{brand_id}.yaml"

    if not brand_file.exists():
        raise HTTPException(status_code=404, detail="Brand config file not found")

    # Read existing YAML to preserve structure
    with open(brand_file, "r", encoding="utf-8") as f:
        existing = yaml.safe_load(f)

    # Update fields from request
    if "name" in brand_data:
        existing["name"] = brand_data["name"]
    if "description" in brand_data:
        existing["description"] = brand_data["description"]
    if "enabled" in brand_data:
        existing["enabled"] = brand_data["enabled"]
    if "ideas_per_day" in brand_data:
        if "content" not in existing:
            existing["content"] = {}
        existing["content"]["ideas_per_day"] = brand_data["ideas_per_day"]
    if "primary_language" in brand_data:
        if "languages" not in existing:
            existing["languages"] = {}
        existing["languages"]["primary"] = brand_data["primary_language"]

    # Write back to YAML
    with open(brand_file, "w", encoding="utf-8") as f:
        yaml.dump(existing, f, default_flow_style=False, allow_unicode=True)

    # Reload config
    app_state["brands"] = load_brands()
    seed_brands(app_state["brands"])

    return {"status": "ok"}


# Account connection routes

@app.post("/api/accounts/{account_id}/connect")
async def api_connect_account(account_id: str, request: Request, user: dict = Depends(require_auth)):
    """Initiate a config-gated OAuth connection for an account."""
    with get_db() as conn:
        account = conn.execute(
            "SELECT * FROM social_accounts WHERE id = ?", (account_id,)
        ).fetchone()
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")

    provider = oauth.provider_for_platform(account["platform"], app_state.get("platforms", {}))
    if provider is None:
        return {
            "status": "manual",
            "manual": True,
            "message": (
                "This platform uses manual publishing. Download the package from the queue, "
                "publish it yourself, then mark the job as manually published."
            ),
        }
    if provider not in oauth.PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=f"OAuth provider '{provider}' is not supported yet for {account['platform']}.",
        )

    missing = oauth.missing_configuration(provider)
    if missing:
        provider_name = oauth.PROVIDERS[provider]["name"]
        raise HTTPException(
            status_code=400,
            detail=(
                f"{provider_name} OAuth is not configured. "
                f"Set {', '.join(missing)} in the environment."
            ),
        )

    redirect_uri = oauth.redirect_uri_for(provider, request)
    try:
        state = oauth.sign_state(account_id, account["platform"], provider)
        authorization_url = oauth.authorization_url(
            provider, account["platform"], state, redirect_uri
        )
    except oauth.OAuthConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    with get_db() as conn:
        conn.execute(
            "UPDATE social_accounts SET authorization_status = 'connecting', updated_at = ? WHERE id = ?",
            (datetime.now(timezone.utc).isoformat(), account_id),
        )

    return {
        "status": "redirect",
        "provider": provider,
        "platform": account["platform"],
        "account_id": account_id,
        "authorization_url": authorization_url,
    }


@app.get("/api/oauth/callback")
async def oauth_callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    error_description: Optional[str] = None,
):
    """Complete an OAuth flow and persist encrypted credentials."""
    import urllib.parse

    def fail(message: str) -> RedirectResponse:
        query = urllib.parse.urlencode({"oauth": "error", "message": message})
        return RedirectResponse(url=f"/accounts?{query}", status_code=status.HTTP_302_FOUND)

    if error:
        return fail(error_description or error)
    if not code or not state:
        return fail("OAuth callback is missing the authorization code or state.")

    try:
        payload = oauth.verify_state(state)
    except ValueError as exc:
        return fail(str(exc))

    account_id = payload["account_id"]
    platform = payload["platform"]
    provider = payload["provider"]

    with get_db() as conn:
        account = conn.execute(
            "SELECT * FROM social_accounts WHERE id = ?", (account_id,)
        ).fetchone()
    if not account:
        return fail("The account for this OAuth request no longer exists.")
    if account["platform"] != platform:
        return fail("OAuth state does not match the account platform.")
    expected_provider = oauth.provider_for_platform(platform, app_state.get("platforms", {}))
    if expected_provider != provider:
        return fail("OAuth provider does not match the account platform configuration.")

    redirect_uri = oauth.redirect_uri_for(provider, request)
    try:
        token_data = await oauth.exchange_code(provider, platform, code, redirect_uri)
        store_credentials(account_id, "oauth_token", token_data)
    except (oauth.OAuthError, oauth.OAuthConfigError, CredentialError) as exc:
        with get_db() as conn:
            conn.execute(
                "UPDATE social_accounts SET authorization_status = 'not_configured', updated_at = ? WHERE id = ?",
                (datetime.now(timezone.utc).isoformat(), account_id),
            )
        return fail(str(exc))

    now = datetime.now(timezone.utc)
    expires_at = None
    try:
        if token_data.get("expires_in"):
            expires_at = (now + timedelta(seconds=int(token_data["expires_in"]))).isoformat()
    except (TypeError, ValueError):
        expires_at = None

    scope_value = token_data.get("scope")
    if isinstance(scope_value, list):
        scopes = ",".join(str(s) for s in scope_value)
    else:
        scopes = scope_value or ",".join(token_data.get("requested_scopes", []))
    token_reference = f"{provider}:{platform}:{account_id}"
    with get_db() as conn:
        conn.execute(
            """UPDATE social_accounts
               SET authorization_status = 'connected', granted_scopes = ?,
                   token_expires_at = ?, token_reference = ?, updated_at = ?
               WHERE id = ?""",
            (scopes, expires_at, token_reference, now.isoformat(), account_id),
        )

    await worker.resume_jobs_for_account(account_id)
    return RedirectResponse(url="/accounts?oauth=connected", status_code=status.HTTP_302_FOUND)


@app.post("/api/accounts")
async def api_create_account(
    platform: str = Form(...),
    brand_id: str = Form(...),
    username: str = Form(...),
    display_name: Optional[str] = Form(None),
    remote_account_id: Optional[str] = Form(None),
    publishing_mode: str = Form("automatic"),
    user: dict = Depends(require_auth),
):
    """Create a social account entry that can then be connected."""
    valid_platforms = {p.get("id") for p in app_state.get("platforms", {}).get("platforms", [])}
    if platform not in valid_platforms:
        raise HTTPException(status_code=400, detail="Invalid platform")
    if publishing_mode not in ("automatic", "manual"):
        raise HTTPException(status_code=400, detail="Invalid publishing mode")
    if not any(b.get("id") == brand_id for b in app_state.get("brands", [])):
        raise HTTPException(status_code=400, detail="Invalid brand")

    clean_username = username.strip().lstrip("@")
    if not clean_username:
        raise HTTPException(status_code=400, detail="Username is required")
    clean_display_name = (display_name or "").strip()
    clean_remote_id = (remote_account_id or "").strip()

    account_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        duplicate = conn.execute(
            "SELECT id FROM social_accounts WHERE brand_id = ? AND platform = ? AND username = ?",
            (brand_id, platform, clean_username),
        ).fetchone()
        if duplicate:
            raise HTTPException(
                status_code=409,
                detail="Account already exists for this brand and platform",
            )
        conn.execute(
            """INSERT INTO social_accounts
               (id, workspace_id, platform, brand_id, username, display_name, remote_account_id,
                authorization_status, publishing_mode, created_at, updated_at)
               VALUES (?, 'default', ?, ?, ?, ?, ?, 'not_configured', ?, ?, ?)""",
            (
                account_id,
                platform,
                brand_id,
                clean_username,
                clean_display_name or clean_username,
                clean_remote_id or None,
                publishing_mode,
                now,
                now,
            ),
        )

    return {"status": "ok", "id": account_id, "account_id": account_id}


@app.post("/api/accounts/{account_id}/disconnect")
async def api_disconnect_account(account_id: str, user: dict = Depends(require_auth)):
    """Disconnect an account and clear stored credentials."""
    with get_db() as conn:
        account = conn.execute(
            "SELECT * FROM social_accounts WHERE id = ?", (account_id,)
        ).fetchone()
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")
        conn.execute(
            """UPDATE social_accounts
               SET authorization_status = 'not_configured', token_reference = NULL,
                   granted_scopes = NULL, token_expires_at = NULL, updated_at = ?
               WHERE id = ?""",
            (datetime.now(timezone.utc).isoformat(), account_id),
        )
        conn.execute("DELETE FROM encrypted_credentials WHERE account_id = ?", (account_id,))

    return {"status": "ok"}


# On-demand content generation routes

@app.post("/api/generate")
async def api_generate_content(
    brand_id: str = Form(...),
    topic_id: Optional[str] = Form(None),
    user: dict = Depends(require_auth),
):
    """Generate content for a brand now instead of waiting for the daily cycle."""
    try:
        result = await worker.generate_content_now(brand_id, topic_id or None)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"status": "ok", **result}


@app.get("/api/content-plans")
async def api_content_plans(user: dict = Depends(require_auth)):
    with get_db() as conn:
        rows = conn.execute(
            """SELECT cp.*, b.name as brand_name,
                      mc.headline as headline, mc.format_id as content_format,
                      mc.review_status as review_status
               FROM content_plans cp
               LEFT JOIN brands b ON cp.brand_id = b.id
               LEFT JOIN master_content mc ON mc.id = (
                   SELECT mc2.id FROM master_content mc2
                   WHERE mc2.brand_id = cp.brand_id AND mc2.topic_id = cp.topic_id
                   ORDER BY mc2.created_at DESC LIMIT 1
               )
               ORDER BY cp.schedule_date DESC, cp.created_at DESC
               LIMIT 200"""
        ).fetchall()
    return {"plans": [dict(r) for r in rows]}


# Queue management routes

@app.get("/api/queue")
async def api_queue(
    user: dict = Depends(require_auth),
    brand_id: Optional[str] = None,
    platform: Optional[str] = None,
    account_id: Optional[str] = None,
    language_code: Optional[str] = None,
    state: Optional[str] = None,
    review_status: Optional[str] = None,
    date: Optional[str] = None,
):
    filters = {}
    if brand_id:
        filters["brand_id"] = brand_id
    if platform:
        filters["platform"] = platform
    if account_id:
        filters["account_id"] = account_id
    if language_code:
        filters["language_code"] = language_code
    if state:
        filters["state"] = state
    if review_status:
        filters["review_status"] = review_status
    if date:
        filters["date"] = date
    jobs = await worker.get_jobs(filters if filters else None)
    return {"jobs": jobs}


def _render_job_media(job: dict, brand: dict, template_override: Optional[str] = None) -> str:
    from app.media import media_renderer
    from app.worker import FORMAT_TEMPLATES

    format_id = job.get("format_id") or job.get("content_format") or "question"
    template_id = template_override or FORMAT_TEMPLATES.get(format_id, "question_card")
    seed = f"{job.get('brand_id')}:{job.get('topic_id') or job.get('id')}:{template_id}"
    design_variant = int(hashlib.sha256(seed.encode("utf-8")).hexdigest(), 16) % 4
    return media_renderer.render(
        brand_id=job["brand_id"],
        template_id=template_id,
        content={
            "headline": job.get("headline") or job.get("caption") or "Content",
            "body_text": job.get("body_text") or "",
            "call_to_action": brand.get("branding", {}).get("call_to_action", "Follow for more"),
            "primary_color": brand.get("branding", {}).get("primary_color"),
            "secondary_color": brand.get("branding", {}).get("secondary_color"),
            "variant": design_variant,
        },
        preset="square",
        language_code=job.get("language_code") or "en",
    )


def _attach_media_to_job(job_id: str, media_path: str) -> None:
    with get_db() as conn:
        media_asset = conn.execute(
            "SELECT id FROM media_assets WHERE file_path = ? ORDER BY created_at DESC LIMIT 1",
            (media_path,),
        ).fetchone()
        conn.execute(
            "UPDATE publishing_jobs SET media_path = ?, media_asset_id = ?, updated_at = ? WHERE id = ?",
            (
                media_path,
                media_asset["id"] if media_asset else None,
                datetime.now(timezone.utc).isoformat(),
                job_id,
            ),
        )


def _load_job_with_content(job_id: str):
    with get_db() as conn:
        return conn.execute(
            """SELECT pj.*, mc.id as content_id, mc.headline, mc.hook, mc.body_text,
                      mc.topic_id, mc.educational_explanation, mc.format_id
               FROM publishing_jobs pj
               LEFT JOIN master_content mc ON pj.master_content_id = mc.id
               WHERE pj.id = ?""",
            (job_id,),
        ).fetchone()


@app.post("/api/queue/{job_id}/regenerate-media")
async def api_regenerate_media(job_id: str, template_id: Optional[str] = Form(None), user: dict = Depends(require_auth)):
    """Regenerate the branded media for an existing job."""
    row = _load_job_with_content(job_id)
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    job = dict(row)
    brand = next((b for b in app_state.get("brands", []) if b.get("id") == job["brand_id"]), {})
    try:
        media_path = _render_job_media(job, brand, template_id)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Media generation failed: {exc}")
    _attach_media_to_job(job_id, media_path)
    return {"status": "ok", "media_path": media_path}


@app.post("/api/queue/{job_id}/edit")
async def api_edit_job(
    job_id: str,
    headline: str = Form(...),
    hook: Optional[str] = Form(None),
    body_text: str = Form(...),
    caption: str = Form(...),
    hashtags: Optional[str] = Form(None),
    template_id: Optional[str] = Form(None),
    regenerate_media: bool = Form(True),
    user: dict = Depends(require_auth),
):
    """Edit the master content and caption for a job, optionally regenerating media."""
    row = _load_job_with_content(job_id)
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    job = dict(row)
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        if job.get("master_content_id"):
            conn.execute(
                """UPDATE master_content SET headline = ?, hook = ?, body_text = ?, updated_at = ? WHERE id = ?""",
                (headline.strip(), (hook or "").strip() or None, body_text.strip(), now, job["master_content_id"]),
            )
        conn.execute(
            "UPDATE publishing_jobs SET caption = ?, hashtags = ?, updated_at = ? WHERE id = ?",
            (caption.strip(), (hashtags or "").strip(), now, job_id),
        )

    media_path = job.get("media_path")
    if regenerate_media:
        job.update({"headline": headline.strip(), "hook": (hook or "").strip(), "body_text": body_text.strip(), "caption": caption.strip()})
        brand = next((b for b in app_state.get("brands", []) if b.get("id") == job["brand_id"]), {})
        try:
            media_path = _render_job_media(job, brand, template_id)
            _attach_media_to_job(job_id, media_path)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Content saved but media generation failed: {exc}")
    return {"status": "ok", "job_id": job_id, "media_path": media_path}


@app.post("/api/media/regenerate-all")
async def api_regenerate_all_media(user: dict = Depends(require_auth)):
    """Regenerate media for every non-cancelled job using the current templates."""
    with get_db() as conn:
        rows = conn.execute(
            """SELECT pj.*, mc.id as content_id, mc.headline, mc.hook, mc.body_text,
                      mc.topic_id, mc.educational_explanation, mc.format_id
               FROM publishing_jobs pj
               LEFT JOIN master_content mc ON pj.master_content_id = mc.id
               WHERE pj.state != 'cancelled'
               ORDER BY pj.created_at DESC
               LIMIT 500"""
        ).fetchall()
    brands = {b.get("id"): b for b in app_state.get("brands", [])}
    regenerated = 0
    failed = []
    for row in rows:
        job = dict(row)
        try:
            media_path = _render_job_media(job, brands.get(job["brand_id"], {}))
            _attach_media_to_job(job["id"], media_path)
            regenerated += 1
        except Exception as exc:
            failed.append({"job_id": job["id"], "error": str(exc)})
    return {"status": "ok", "regenerated": regenerated, "failed": failed}


@app.post("/api/queue/{job_id}/approve")
async def api_approve_job(job_id: str, user: dict = Depends(require_auth)):
    """Approve a job's master content so it can be published."""
    with get_db() as conn:
        job = conn.execute(
            "SELECT master_content_id FROM publishing_jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        if job["master_content_id"]:
            conn.execute(
                "UPDATE master_content SET review_status = 'approved', updated_at = ? WHERE id = ?",
                (datetime.now(timezone.utc).isoformat(), job["master_content_id"]),
            )
        conn.execute(
            """UPDATE publishing_jobs
               SET state = CASE WHEN state IN ('generated', 'ready_to_publish') THEN 'ready_to_publish' ELSE state END,
                   updated_at = ?
               WHERE id = ?""",
            (datetime.now(timezone.utc).isoformat(), job_id),
        )
    return {"status": "ok"}


@app.post("/api/queue/{job_id}/retry")
async def api_retry_job(job_id: str, user: dict = Depends(require_auth)):
    with get_db() as conn:
        job = conn.execute("SELECT * FROM publishing_jobs WHERE id = ?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        conn.execute(
            "UPDATE publishing_jobs SET state = 'generated', retry_count = 0, error_message = NULL, updated_at = ? WHERE id = ?",
            (datetime.now(timezone.utc).isoformat(), job_id),
        )
    return {"status": "ok"}


@app.post("/api/queue/{job_id}/reschedule")
async def api_reschedule_job(job_id: str, scheduled_at: str = Form(...), user: dict = Depends(require_auth)):
    ok = await worker.reschedule_job(job_id, scheduled_at)
    if not ok:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"status": "ok"}


@app.post("/api/queue/{job_id}/mark-manual")
async def api_mark_job_manual(
    job_id: str, published_url: Optional[str] = Form(None), user: dict = Depends(require_auth)
):
    ok = await worker.mark_job_manual_published(job_id, published_url)
    if not ok:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"status": "ok"}


@app.post("/api/queue/{job_id}/cancel")
async def api_cancel_job(job_id: str, user: dict = Depends(require_auth)):
    ok = await worker.cancel_job(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"status": "ok"}


@app.get("/api/queue/{job_id}/preview")
async def api_preview_job(job_id: str, user: dict = Depends(require_auth)):
    with get_db() as conn:
        job = conn.execute(
            """SELECT pj.*, b.name as brand_name, mc.headline, mc.body_text, mc.hook,
                          mc.image_search_keywords, mc.source_references, mc.media_requirements,
                          lv.caption as localized_caption,
                          COALESCE(ma.file_path, pj.media_path) as media_path
                   FROM publishing_jobs pj
                   JOIN brands b ON pj.brand_id = b.id
                   LEFT JOIN master_content mc ON pj.master_content_id = mc.id
                   LEFT JOIN localized_variants lv ON pj.localized_variant_id = lv.id
                   LEFT JOIN media_assets ma ON pj.media_asset_id = ma.id
                   WHERE pj.id = ?""",
            (job_id,),
        ).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return dict(job)


@app.get("/api/queue/{job_id}/download-media")
async def api_download_media(job_id: str, user: dict = Depends(require_auth)):
    from fastapi.responses import FileResponse
    with get_db() as conn:
        job = conn.execute(
            """SELECT COALESCE(ma.file_path, pj.media_path) as file_path
                   FROM publishing_jobs pj
                   LEFT JOIN media_assets ma ON pj.media_asset_id = ma.id
                   WHERE pj.id = ?""",
            (job_id,),
        ).fetchone()
        if not job or not job["file_path"] or not os.path.exists(job["file_path"]):
            raise HTTPException(status_code=404, detail="No media found")
        return FileResponse(job["file_path"])


@app.get("/api/queue/{job_id}/download-package")
async def api_download_package(job_id: str, user: dict = Depends(require_auth)):
    """Download a complete publishing package with media and caption text."""
    import zipfile
    import io
    from fastapi.responses import StreamingResponse

    with get_db() as conn:
        job = conn.execute(
            """SELECT pj.*, b.name as brand_name, mc.headline, mc.body_text,
                      COALESCE(ma.file_path, pj.media_path) as media_path
                   FROM publishing_jobs pj
                   JOIN brands b ON pj.brand_id = b.id
                   LEFT JOIN master_content mc ON pj.master_content_id = mc.id
                   LEFT JOIN media_assets ma ON pj.media_asset_id = ma.id
                   WHERE pj.id = ?""",
            (job_id,),
        ).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        # Caption file
        caption = (job["caption"] if job["caption"] else job["headline"] or "")
        zf.writestr("caption.txt", caption)
        # Media file
        if job["media_path"] and os.path.exists(job["media_path"]):
            zf.write(job["media_path"], arcname="media.png")
        # Metadata
        keys = job.keys()
        metadata = {
            "brand": job["brand_name"] if "brand_name" in keys and job["brand_name"] else "",
            "platform": job["platform"] if job["platform"] else "",
            "language": job["language_code"] if job["language_code"] else "",
            "state": job["state"] if job["state"] else "",
        }
        zf.writestr("metadata.json", json.dumps(metadata, indent=2))
    buffer.seek(0)

    return StreamingResponse(
        buffer,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename=package_{job_id}.zip"},
    )


# Account management routes

@app.post("/api/accounts/{account_id}/mode")
async def api_set_account_mode(account_id: str, mode: str = Form(...), user: dict = Depends(require_auth)):
    if mode not in ("automatic", "manual"):
        raise HTTPException(status_code=400, detail="Invalid mode")
    ok = await worker.update_account_publishing_mode(account_id, mode)
    if not ok:
        raise HTTPException(status_code=404, detail="Account not found")
    return {"status": "ok"}


@app.post("/api/accounts/{account_id}/reconnect")
async def api_reconnect_account(account_id: str, request: Request, user: dict = Depends(require_auth)):
    """Reconnect an account by starting the same config-gated OAuth flow."""
    return await api_connect_account(account_id, request, user)


@app.get("/api/accounts")
async def api_accounts(user: dict = Depends(require_auth)):
    with get_db() as conn:
        rows = conn.execute(
            """SELECT sa.*, b.name as brand_name FROM social_accounts sa
                   LEFT JOIN brands b ON sa.brand_id = b.id
                   ORDER BY sa.created_at DESC"""
        ).fetchall()
    return {"accounts": [dict(row) for row in rows]}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
