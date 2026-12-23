# Social Brand Engine

## Project Overview
Lightweight multi-brand social media automation engine running on a single VPS.

## Architecture
- **Framework**: FastAPI + Jinja2 + HTMX
- **Database**: SQLite (WAL mode)
- **Worker**: Single async worker with durable job queue
- **AI**: OpenRouter (openrouter/free model)
- **Media**: Pillow rendering, optional FFmpeg
- **Deployment**: Docker Compose

## Key Directories
- `app/main.py` - FastAPI app and routes
- `app/database.py` - SQLite schema and connection
- `app/worker.py` - Background job queue worker
- `app/ai.py` - OpenRouter AI client
- `app/media.py` - Pillow media renderer
- `app/publishing.py` - Social publishing adapters
- `app/notifications.py` - Discord webhook notifier
- `config/` - YAML configuration files
- `data/` - SQLite database and generated media

## Environment Variables
Copy `.env.example` to `.env` and configure:
- `ADMIN_USERNAME`, `ADMIN_PASSWORD`
- `OPENROUTER_API_KEY`
- `DISCORD_WEBHOOK_URL`
- `DATABASE_URL`

## Running
```bash
docker compose up -d --build
```

## Testing
```bash
pytest tests/
```

## Adding a Brand
Copy an existing brand YAML in `config/brands/`, edit the ID/name, and reload config via dashboard.
