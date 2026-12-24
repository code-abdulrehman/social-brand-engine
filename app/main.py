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
    return Settings(
        app_name=data.get("app", {}).get("name", "Social Brand Engine"),
        timezone=data.get("app", {}).get("timezone", "UTC"),
        mode=data.get("app", {}).get("mode", "review"),
        automation_enabled=data.get("automation", {}).get("enabled", True),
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
    await discord_notifier.initialize()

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


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    return templates.TemplateResponse("login.html", {"request": request, "error": None})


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
    return templates.TemplateResponse("dashboard.html", {
        "request": request,
        "user": user,
        "app_name": settings.app_name,
        "mode": settings.mode,
        "active_brands": len(active_brands),
        "brands": brands,
    })


@app.get("/brands", response_class=HTMLResponse)
async def brands_page(request: Request, user: dict = Depends(require_auth)):
    brands = app_state.get("brands", [])
    return templates.TemplateResponse("brands.html", {"request": request, "user": user, "brands": brands})


@app.get("/accounts", response_class=HTMLResponse)
async def accounts_page(request: Request, user: dict = Depends(require_auth)):
    return templates.TemplateResponse("accounts.html", {"request": request, "user": user})


@app.get("/planner", response_class=HTMLResponse)
async def planner_page(request: Request, user: dict = Depends(require_auth)):
    topics = app_state.get("topics", {})
    brands = app_state.get("brands", [])
    return templates.TemplateResponse("planner.html", {"request": request, "user": user, "topics": topics, "brands": brands})


@app.get("/queue", response_class=HTMLResponse)
async def queue_page(request: Request, user: dict = Depends(require_auth)):
    return templates.TemplateResponse("queue.html", {"request": request, "user": user})


@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request, user: dict = Depends(require_auth)):
    settings: Settings = app_state.get("settings", Settings())
    return templates.TemplateResponse("settings.html", {"request": request, "user": user, "settings": settings})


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
async def api_connect_account(account_id: str, user: dict = Depends(require_auth)):
    """Initiate OAuth connection for an account."""
    with get_db() as conn:
        account = conn.execute(
            "SELECT * FROM social_accounts WHERE id = ?", (account_id,)
        ).fetchone()
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")

        conn.execute(
            "UPDATE social_accounts SET authorization_status = 'connecting', updated_at = ? WHERE id = ?",
            (datetime.now(timezone.utc).isoformat(), account_id),
        )

    return {
        "status": "ok",
        "message": f"OAuth connection initiated for {account['platform']}",
        "platform": account["platform"],
        "account_id": account_id,
    }


@app.post("/api/accounts")
async def api_create_account(
    platform: str = Form(...),
    brand_id: str = Form(...),
    username: str = Form(...),
    display_name: Optional[str] = Form(None),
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
               (id, workspace_id, platform, brand_id, username, display_name,
                authorization_status, publishing_mode, created_at, updated_at)
               VALUES (?, 'default', ?, ?, ?, ?, 'not_configured', ?, ?, ?)""",
            (
                account_id,
                platform,
                brand_id,
                clean_username,
                clean_display_name or clean_username,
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
               SET authorization_status = 'not_configured', token_reference = NULL, updated_at = ?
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
            """SELECT cp.*, b.name as brand_name
               FROM content_plans cp
               LEFT JOIN brands b ON cp.brand_id = b.id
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
    if date:
        filters["date"] = date
    jobs = await worker.get_jobs(filters if filters else None)
    return {"jobs": jobs}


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
async def api_reconnect_account(account_id: str, user: dict = Depends(require_auth)):
    with get_db() as conn:
        account = conn.execute(
            "SELECT * FROM social_accounts WHERE id = ?", (account_id,)
        ).fetchone()
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")
        conn.execute(
            "UPDATE social_accounts SET authorization_status = 'reconnecting', updated_at = ? WHERE id = ?",
            (datetime.now(timezone.utc).isoformat(), account_id),
        )
    # Resume eligible jobs for this account
    await worker.resume_jobs_for_account(account_id)
    return {"status": "ok"}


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
