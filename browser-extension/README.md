# Social Brand Engine browser launcher

A tiny Manifest V3 extension that opens the app's account connection flow. It is a launcher, not a credential scraper.

## Security boundary

The extension does **not** read cookies, passwords, browser storage, or provider tokens. It requests only `storage` (to remember the app URL) and `tabs` (to open pages).

OAuth happens on the app's own domain. The provider redirects back to `/api/oauth/callback`; the server exchanges the authorization code and stores tokens encrypted in `encrypted_credentials`. The extension never sees those tokens.

Do not install or build extensions that extract cookies/session tokens from a browser. That is credential theft and also breaks provider terms.

## Install

1. Open `chrome://extensions` (or `edge://extensions`).
2. Enable **Developer mode**.
3. Choose **Load unpacked** and select this `browser-extension/` folder.
4. Open the extension, set the app URL (for example `https://your-domain.com`), and save.

## One-click multi-account flow

1. Click **Connect accounts**. It opens `/accounts?bulk=connect`.
2. The app queues every account that is not connected and does not use manual/TikTok publishing.
3. OAuth opens for the first account. After the callback, the same tab continues with the next queued account automatically.
4. The queue is kept in the tab's `sessionStorage`, so it survives redirects but not a closed tab.

If a provider is not configured, the app skips that account and shows the missing environment variables. Manual platforms are left for manual publishing.

## Permissions

| Permission | Why |
|------------|-----|
| `storage` | Remember the app URL |
| `tabs` | Open the app pages |
