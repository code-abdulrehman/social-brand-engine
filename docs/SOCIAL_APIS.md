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

## Account Connection

Accounts are created via `POST /api/accounts` with a platform, brand, and username. They start as `not_configured`. An optional `remote_account_id` can pin the Facebook Page, LinkedIn organization, Pinterest board, or channel used for publishing.

`POST /api/accounts/{id}/connect` is config-gated:

- If the platform uses manual publishing (for example `manual`, or a provider with no OAuth support), the API returns `{"status": "manual", "manual": true, ...}` with instructions. It does **not** mark the account connected.
- If the provider environment variables are missing, the API returns HTTP 400 and names the missing variables.
- Otherwise it returns `{"status": "redirect", "authorization_url": ...}`. The browser follows the provider's authorization page.
- `GET /api/oauth/callback` validates the signed state, exchanges the authorization code, stores the token payload encrypted in `encrypted_credentials`, updates `granted_scopes`, `token_expires_at`, and `token_reference`, then resumes eligible jobs.

`POST /api/accounts/{id}/disconnect` clears encrypted credentials and resets the account to `not_configured`.

## Provider Environment Variables

| Provider | Variables | Redirect URI override |
|----------|-----------|-----------------------|
| Meta (Facebook, Instagram, Threads) | `META_APP_ID`, `META_APP_SECRET` | `META_REDIRECT_URI` |
| Google (YouTube) | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | `GOOGLE_REDIRECT_URI` |
| LinkedIn | `LINKEDIN_CLIENT_ID`, `LINKEDIN_CLIENT_SECRET` | `LINKEDIN_REDIRECT_URI` |
| Pinterest | `PINTEREST_APP_ID`, `PINTEREST_APP_SECRET` | `PINTEREST_REDIRECT_URI` |
| TikTok | `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET` | `TIKTOK_REDIRECT_URI` |

A shared `OAUTH_REDIRECT_URI` can be used instead of per-provider overrides. When neither is set, the app derives `<request-base>/api/oauth/callback`. Register that exact URI in each provider's developer console.

`CREDENTIALS_KEY` (or `SECRET_KEY`) protects both OAuth state signatures and encrypted credential storage. Use a long, random value in production.

## Publishing

OAuth connection establishes authorization and stores tokens. Automatic publishing is implemented for:

| Platform | Media support | Requirements |
|----------|---------------|--------------|
| Facebook | Text, image, video | Page access via connected account |
| LinkedIn | Text | `w_member_social` scope |
| Threads | Text, image, video | Text falls back when no public media URL |
| Instagram | Image, video | `PUBLIC_MEDIA_BASE_URL` for public media |
| Pinterest | Image | `PUBLIC_MEDIA_BASE_URL` and a board |
| YouTube | Video | `YOUTUBE_PRIVACY_STATUS` (default `public`) |
| TikTok | Manual | Requires app approval |

Platforms that cannot publish automatically (missing credentials, unsupported media, missing public media URL, or provider restrictions) return `manual_required` so jobs fall back to preview/download and manual publishing instead of failing silently.

`PUBLIC_MEDIA_BASE_URL` must point at a directory that publicly serves the generated media filenames. The app exposes generated files at `/media/<filename>`; set `PUBLIC_MEDIA_BASE_URL=https://your-domain.com/media` (or point it at your own CDN/static directory). Instagram, Pinterest, and Threads images use that URL; Facebook, LinkedIn, and YouTube upload local files directly.

TikTok remains manual until its app approval and content-posting permissions are granted.
