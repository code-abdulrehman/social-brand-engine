# Social APIs

Platform priority order:
1. Facebook - Page-based publishing
2. Instagram - Professional account
3. Pinterest - Image-first
4. Threads - Text content
5. YouTube - Video (manual by default)
6. LinkedIn - Business
7. TikTok - Manual until approval

Each platform requires a developer application and OAuth credentials. Tokens are encrypted at rest and never stored in YAML.

Accounts are created via `POST /api/accounts` with a platform, brand, and username. With no real OAuth credentials configured, accounts start as `not_configured`; `POST /api/accounts/{id}/connect` marks them connected for workflow testing, and `POST /api/accounts/{id}/disconnect` clears the token and resets them. Automated publishing to real platforms still requires implemented adapters plus valid app credentials; until then, jobs fall back to preview/download and manual publishing.
