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
4. Go to `/queue` to review and approve posts
5. Go to `/settings` to configure AI and Discord
