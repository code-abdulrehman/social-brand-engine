# Authentication

- Single admin account (configured in `.env`)
- Passwords are hashed before comparison (SHA-256 today; bcrypt/argon2 is recommended for production)
- Session cookies (HttpOnly, SameSite=Lax)
- `POST /login` signs in and redirects to the dashboard; `GET`/`POST /logout` clears the session and cookie
- Protected pages/APIs redirect unauthenticated requests to `/login`
- Session expiry: 24 hours

## Social OAuth

Social platform OAuth uses the authorization-code flow with a signed, expiring state value.

- `POST /api/accounts/{id}/connect` starts the flow only when the provider is configured.
- Missing provider environment variables produce HTTP 400 naming the missing variables.
- Manual platforms return explicit manual-publishing instructions instead of faking a connection.
- `GET /api/oauth/callback` validates the state, exchanges the code, encrypts the token payload with Fernet (key derived from `CREDENTIALS_KEY` or `SECRET_KEY`), and stores it in `encrypted_credentials`.
- `POST /api/accounts/{id}/disconnect` resets the account to `not_configured` and deletes stored credentials.

See `docs/SOCIAL_APIS.md` for provider environment variables and redirect URI configuration.
