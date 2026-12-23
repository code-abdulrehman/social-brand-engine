# Social Brand Engine

Lightweight multi-brand social media automation engine for a single VPS.

**Repository:** https://github.com/code-abdulrehman/social-brand-engine

## Features
- 7 configurable brands with YAML (no code changes to add brands)
- 300+ seed topics across 20+ categories
- OpenRouter AI integration with budget controls
- Pillow-based branded media rendering (8 templates)
- Persistent SQLite job queue with restart recovery
- Discord notifications
- FastAPI dashboard (single admin)
- Docker Compose deployment

## Quick Start

```bash
git clone <repository>
cd social-brand-engine

cp .env.example .env
# Edit .env with your credentials

docker compose up -d --build
```

Open http://localhost:8000 and log in with admin credentials from `.env`.

## Configuration
- `config/settings.yaml` - Global settings
- `config/brands/*.yaml` - Brand configurations
- `config/topics.yaml` - Topic library
- `config/ai_models.yaml` - AI routing
- `config/languages.yaml` - Language support
- `config/content_formats.yaml` - Content formats
- `config/platforms.yaml` - Platform adapters
- `config/sources.yaml` - Approved sources

## Routes
- `/` - Dashboard
- `/brands` - Brand management
- `/accounts` - Social accounts
- `/planner` - Content planner
- `/queue` - Publishing queue
- `/settings` - Settings
- `/health` - Health check

## License
Internal use. Media and font licenses documented in respective asset folders.
