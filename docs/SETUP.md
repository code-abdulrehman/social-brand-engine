# Setup

## Prerequisites
- Docker and Docker Compose
- OpenRouter API key (optional, for AI content)
- Discord webhook URL (optional, for notifications)

## Installation

1. Clone the repository
2. Copy `.env.example` to `.env` and fill in values
3. Run `docker compose up -d --build`
4. Open http://your-domain:8000
5. Log in with admin credentials from `.env`

## First Steps
1. Go to `/brands` and review brand configurations
2. Go to `/accounts` and create/connect social accounts
3. Go to `/planner`, pick a brand and topic, and click Generate Now
4. Go to `/queue`, approve generated content, then review and publish posts
5. Go to `/settings` to configure AI and Discord

## Social OAuth

OAuth is optional. Without provider credentials, accounts remain `not_configured` and jobs fall back to manual publishing.

1. Create a developer app for each provider you want to connect.
2. Register the redirect URI: `https://your-domain.com/api/oauth/callback` (or set a provider-specific `*_REDIRECT_URI`).
3. Add the provider variables from `docs/SOCIAL_APIS.md` to `.env`.
4. Set a strong `CREDENTIALS_KEY` or `SECRET_KEY`; it protects OAuth state and encrypted credential storage.
5. Restart the app, then use **Reconnect** on `/accounts`.
6. Use **Connect all pending** to authenticate multiple accounts sequentially, or load the launcher in `browser-extension/` for a one-click entry point. The extension never reads cookies, passwords, or tokens.

`/settings` shows which providers are configured and lists any missing environment variables. `/api/ai/status` reports the AI provider, model, API-key readiness, and daily usage.

## Automatic Publishing

Facebook, LinkedIn, Threads, Instagram, Pinterest, and YouTube adapters are included. TikTok remains manual until its app approval is granted.

Instagram, Pinterest, and Threads need publicly reachable media. The app serves generated files at `/media/<filename>`; set `PUBLIC_MEDIA_BASE_URL=https://your-domain.com/media` (or point it at your CDN). YouTube uses `YOUTUBE_PRIVACY_STATUS` (default `public`).

If a provider is not configured or cannot publish, the job returns to manual fallback instead of failing silently.

## Discord alerts

Set `DISCORD_WEBHOOK_URL` and `DISCORD_ENABLED=true`, then restart. `/settings` shows whether the webhook is configured, the last send/error, and buttons to send a test alert or clear deduplication keys.

If alerts repeat too often, raise or lower `DISCORD_DEDUP_HOURS` (default 24). Authentication, publishing, and manual-action alerts are deduplicated per brand/platform.
