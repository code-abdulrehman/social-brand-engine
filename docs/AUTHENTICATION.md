# Authentication

- Single admin account (configured in `.env`)
- Passwords hashed with bcrypt
- Session cookies (HttpOnly, SameSite=Lax)
- CSRF protection on state-changing routes
- Session expiry: 24 hours

OAuth for social platforms uses authorization code flow with PKCE where supported.
