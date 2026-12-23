# Troubleshooting

## App won't start
- Check `.env` exists and has required values
- Check Docker logs: `docker compose logs`
- Ensure port 8000 is available

## Worker not processing
- Check `automation.enabled` in `config/settings.yaml`
- Check worker state at `/health`
- Restart: `docker compose restart`

## AI not generating
- Verify `OPENROUTER_API_KEY` in `.env`
- Check daily budget not exhausted
- Fallback content is used when no API key

## Publishing fails
- All publishers default to manual mode until OAuth configured
- Check `/queue` for manual_required jobs
- Reconnect accounts at `/accounts`

## Database issues
- SQLite WAL mode enabled
- Backup with `.backup` command, not file copy
