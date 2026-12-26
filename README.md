# Social Brand Engine

Lightweight multi-brand social media automation engine for a single VPS.

**Repository:** https://github.com/code-abdulrehman/social-brand-engine

## Features

- **7 configurable brands** with YAML (no code changes to add brands)
- **300+ seed topics** across 20+ categories
- **OpenRouter AI integration** with budget controls (free model preferred, paid fallback optional)
- **Metadata-aware generation** — brand/topic/format/language resolution with deterministic format selection
- **Config-gated social OAuth** — signed state, provider token exchange, encrypted credential storage, and explicit missing-config diagnostics
- **Pillow-based branded media rendering** (8 templates, 5 platform presets)
- **Persistent SQLite job queue** with restart recovery and stuck job detection
- **Non-blocking automation** — content generation continues even when no social accounts are authenticated
- **Automatic publishing adapters** — Facebook, LinkedIn, Threads, Instagram, Pinterest, and YouTube; TikTok stays manual
- **Review approval gate** — require approval before automatic publishing
- **Manual publishing fallback** — mark posts as manually published with optional URL
- **Per-account publishing mode** — automatic or manual, independently configurable
- **Discord notifications** with deduplication (auth errors, publishing failures, manual actions, daily summary)
- **FastAPI dashboard** with a responsive sidebar, card-based queue, account gallery, and planner
- **Browser launcher extension** for one-click multi-account OAuth; it never reads cookies or tokens
- **Docker Compose deployment** — single image, persistent volumes

## Quick Start

```bash
git clone https://github.com/code-abdulrehman/social-brand-engine.git
cd social-brand-engine

cp .env.example .env
# Edit .env with your credentials (ADMIN_USERNAME, ADMIN_PASSWORD, OPENROUTER_API_KEY, DISCORD_WEBHOOK_URL)

docker compose up -d --build
```

Open http://localhost:8000 and log in with admin credentials from `.env`.

## Manual Installation (Without Docker)

### 0. Create and activate virtual environment (optional but recommended)

```bash
python3 -m venv .venv

# macOS / Linux:
source .venv/bin/activate

# Windows:
.venv\Scripts\activate
```

To deactivate later:

```bash
deactivate
```

### 1. Install Python dependencies

```bash
pip install -r requirements.txt
```

### 2. Configure environment

```bash
cp .env.example .env
# Edit .env with your credentials
```

### 3. Initialize the database

```bash
python app/database.py
```

### 4. Run the application

```bash
python app/main.py
```

Or using uvicorn directly:

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open http://localhost:8000 and log in with admin credentials from `.env`.

## Docker Deployment (Recommended)

```bash
docker compose up -d --build
```


| File | Purpose |
|------|---------|
| `config/settings.yaml` | Global settings (automation, AI, publishing, storage, notifications) |
| `config/brands/*.yaml` | Brand configurations (7 sample brands included) |
| `config/topics.yaml` | Topic library (300+ seed topics) |
| `config/ai_models.yaml` | AI routing and budget limits |
| `config/languages.yaml` | Language support (10 languages, RTL for Arabic/Urdu) |
| `config/content_formats.yaml` | Content formats (17 types) |
| `config/platforms.yaml` | Platform adapters (8 platforms) |
| `config/sources.yaml` | Approved sources (FTC, books, Openverse, original ideas) |

## Routes

| Route | Purpose |
|-------|---------|
| `/` | Dashboard |
| `/brands` | Add, edit, enable/disable brands |
| `/accounts` | Connect and manage social accounts |
| `/planner` | Weekly/monthly content plan and Generate Now |
| `/queue` | Preview, approve, retry, cancel posts |
| `/settings` | AI, budget, Discord and automation settings |
| `/health` | Server health check |

## API Endpoints

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/api/queue` | GET | List publishing jobs with filters (brand, platform, state, date, etc.) |
| `/api/queue/{id}/edit` | POST | Edit headline/body/caption and regenerate media |
| `/api/queue/{id}/approve` | POST | Approve content for publishing |
| `/api/queue/{id}/regenerate-media` | POST | Regenerate branded media for a job |
| `/api/media/regenerate-all` | POST | Regenerate media for all non-cancelled jobs |
| `/api/queue/{id}/retry` | POST | Retry a failed job |
| `/api/queue/{id}/reschedule` | POST | Reschedule a job |
| `/api/queue/{id}/mark-manual` | POST | Mark job as manually published |
| `/api/queue/{id}/cancel` | POST | Cancel a job |
| `/api/queue/{id}/preview` | GET | Preview job content |
| `/api/queue/{id}/download-media` | GET | Download individual media file |
| `/api/queue/{id}/download-package` | GET | Download complete publishing package (zip) |
| `/api/accounts/{id}/mode` | POST | Set automatic or manual publishing mode |
| `/api/accounts/{id}/connect` | POST | Start provider OAuth, or return manual-publishing instructions |
| `/api/oauth/callback` | GET | Complete provider OAuth and store encrypted credentials |
| `/api/oauth/status` | GET | Show which providers have credentials configured |
| `/api/accounts/{id}/disconnect` | POST | Disconnect account and clear credentials |
| `/api/accounts/{id}/reconnect` | POST | Start OAuth again (alias of connect) |
| `/api/accounts` | GET | List all social accounts |
| `/api/accounts` | POST | Create a social account |
| `/api/brands` | GET | List brands |
| `/api/topics` | GET | List topics |
| `/api/generate` | POST | Generate content now for a brand/topic and create today's plan and jobs |
| `/api/content-plans` | GET | List content plans with brand names, format, and headline |
| `/api/ai/status` | GET | AI provider configuration and daily usage |
| `/api/notifications/status` | GET | Discord webhook configuration and last error |
| `/api/notifications/test` | POST | Send a Discord test alert |
| `/api/notifications/reset-dedup` | POST | Clear suppressed alert keys |
| `/api/stats` | GET | Queue and automation stats |
| `/api/reload-config` | POST | Reload YAML configurations |

## Job Statuses

- `generated` — Content created, awaiting processing
- `ready_to_publish` — Ready for publishing
- `scheduled` — Scheduled for future publishing
- `authentication_required` — Account auth expired or missing
- `manual_publishing_required` — Platform requires manual publishing
- `failed` — Publishing failed after max retries
- `retry_scheduled` — Retry with exponential backoff
- `published_automatically` — Published via API
- `published_manually` — Marked as manually published
- `cancelled` — Job cancelled

## Queue Actions

For every pending or failed post:

- Approve generated content for publishing
- Edit headline, body, caption, and media design
- Copy caption and hashtags
- Regenerate branded media
- Download individual images or videos
- Download complete publishing package (media + caption + metadata)
- Open the intended social platform
- Reconnect or authenticate the account
- Retry automatic publishing
- Reschedule the post
- Mark as manually published (with optional published URL)
- Cancel the publishing job

## Testing

```bash
pip install pytest
pytest tests/
```

67 tests pass covering: missing authentication, manual publishing, reconnection, automatic retry, restart recovery, duplicate prevention, queue filtering, content download, AI fallback, metadata/format resolution, OAuth configuration gating, signed state, encrypted credential storage, publishing adapters, distinct media templates, and Discord notification delivery.

## Deployment

```bash
docker compose up -d --build
```

Persistent volumes:
- `social-data` — SQLite database and generated media
- `config/` — Brand configurations (read-only)
- `assets/` — Logos, fonts, images (read-only)

Health check: `http://your-domain:8000/health`

## License

Internal use. Media and font licenses documented in respective asset folders.