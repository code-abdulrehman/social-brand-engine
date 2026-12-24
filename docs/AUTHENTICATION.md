# Authentication

- Single admin account (configured in `.env`)
- Passwords hashed with bcrypt
- Session cookies (HttpOnly, SameSite=Lax)
- `POST /login` signs in and redirects to the dashboard; `GET`/`POST /logout` clears the session and cookie
- Protected pages/APIs redirect unauthenticated requests to `/login`
- Session expiry: 24 hours

OAuth for social platforms uses authorization code flow with PKCE where supported.
`POST /api/accounts/{id}/connect` marks an account connected; `POST /api/accounts/{id}/disconnect`
resets it to `not_configured` and clears stored credentials.
