# Deployment

Single VPS with Docker Compose:

```bash
docker compose up -d --build
```

Persistent volumes:
- `social-data` - SQLite database and generated media
- `config/` - Brand configurations (read-only)
- `assets/` - Logos, fonts, images (read-only)

Health check: `http://your-domain:8000/health`

Backup: SQLite `.backup` command daily, copy to external storage.
