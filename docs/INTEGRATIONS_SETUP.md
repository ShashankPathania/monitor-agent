# External Integration Setup Guide

All user-level integrations store credentials encrypted at rest in `user_integrations` (Fernet key `USER_INTEGRATION_ENCRYPTION_KEY`) and enforce per-user ownership checks.

---

## 1. Google Sheets (`google_sheets`)
- **Required APIs:** Google Sheets API, Google Drive API (optional, for spreadsheet search/listing).
- **OAuth Scopes:** `openid`, `https://www.googleapis.com/auth/userinfo.email`, `https://www.googleapis.com/auth/spreadsheets`, plus optional `https://www.googleapis.com/auth/drive.metadata.readonly`.
- **Redirect URI:** `http://localhost:8000/api/user-integrations/google_sheets/oauth/callback` (configurable via `GOOGLE_OAUTH_REDIRECT_URI`).
- **Environment Variables:** `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REDIRECT_URI`, `USER_INTEGRATION_ENCRYPTION_KEY`, `FRONTEND_APP_URL`.
- **Setup Steps:** Create OAuth 2.0 Web Client in Google Cloud Console, enable Sheets + Drive APIs, add the redirect URI, and add test users while in Testing mode (Google verification required only for public production publishing).
- **Test Real Connection:** Connect on `/integrations` → click **Test** and **Browse**.

## 2. Gmail (`gmail` / workflow handler `email`)
- **Required APIs:** Gmail API.
- **OAuth Scopes:** `openid`, `https://www.googleapis.com/auth/userinfo.email`, `https://www.googleapis.com/auth/gmail.send`.
- **Redirect URI:** `http://localhost:8000/api/user-integrations/gmail/oauth/callback` (configurable via `GMAIL_OAUTH_REDIRECT_URI`).
- **Environment Variables:** `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GMAIL_OAUTH_REDIRECT_URI`, `USER_INTEGRATION_ENCRYPTION_KEY`, `FRONTEND_APP_URL`.
- **Setup Steps:** Enable Gmail API in the same Google Cloud project and add the Gmail callback URI to Authorized Redirect URIs. Restricted scope `gmail.send` requires Google verification for public apps; internal/test users work immediately.
- **Test Real Connection:** Connect Gmail on `/integrations` → click **Test** → add an `email` node in `/workflows/[id]`.

## 3. Slack (`slack`)
- **Connection Type:** Slack Bot Token (`xoxb-...`) or Incoming Webhook URL (stored per-user via `/integrations`).
- **Provider Permissions (Bot Token):** `chat:write`, `channels:read`, `groups:read` (for public/private channel listing).
- **Provider Permissions (Webhook):** Incoming Webhooks enabled for the target channel.
- **Environment Variables:** `USER_INTEGRATION_ENCRYPTION_KEY`.
- **Manual Setup:** Create a Slack App at `api.slack.com/apps`, add Bot Token Scopes (`chat:write`, `channels:read`, `groups:read`), install to workspace, copy Bot User OAuth Token (`xoxb-...`), and invite the bot to target channels (`/invite @BotName`).
- **Test Real Connection:** Save connection on `/integrations` → click **Test** (runs `auth.test`) → load channels in the workflow `slack` action node.

## 4. Notion (`notion`)
- **Connection Type:** Notion Internal Integration Token (`ntn_...` / `secret_...`).
- **Provider Permissions:** Read content, Update content, Insert content on target databases/pages.
- **Environment Variables:** `USER_INTEGRATION_ENCRYPTION_KEY`.
- **Manual Setup:** Create an Internal Integration at `notion.so/my-integrations`, copy the token, connect on `/integrations`, and **share target Notion databases/pages with that integration** inside Notion's `Connections` menu.
- **Limitations:** Notion's API enforces page property types matching the target database schema; shorthand string values are mapped as `rich_text`, numbers as `number`, booleans as `checkbox`, and typed Notion JSON objects are passed directly.
- **Test Real Connection:** Save token on `/integrations` → click **Test** (`GET /v1/users/me`) → click **Load Databases** in the `notion` workflow node.

## 5. GitHub (`github`)
- **Connection Type:** GitHub Personal Access Token (`ghp_...` or fine-grained `github_pat_...`).
- **Provider Permissions:** Classic PAT `repo` (or `public_repo` for public repos); Fine-grained PAT `Issues: Read and write` + `Metadata: Read-only`.
- **Environment Variables:** `USER_INTEGRATION_ENCRYPTION_KEY`.
- **Manual Setup:** Generate a PAT in GitHub Developer Settings and connect it on `/integrations`.
- **Test Real Connection:** Click **Test** (`GET /user`) → click **Load Repos** in the `github` workflow node.

## 6. n8n (`n8n`)
- **Connection Type:** Public HTTPS n8n Webhook URL + optional API Key (`X-N8N-API-KEY`).
- **Environment Variables:** `USER_INTEGRATION_ENCRYPTION_KEY`.
- **Security Note:** Outbound requests enforce `validate_public_url()` / `safe_request()` SSRF protections, so localhost (`127.0.0.1`), private LAN (`10.x`, `192.168.x`), and cloud metadata IPs are blocked.
- **Test Real Connection:** Configure a Webhook Trigger node in n8n (public HTTPS), save on `/integrations`, click **Test**, and run an `n8n` workflow node.

## 7. Custom Webhooks (`webhook`)
- **Connection Type:** Public HTTPS endpoint URL + auth method (`none`, `bearer`, `basic`, `hmac_sha256` via `X-Signature: sha256=<hex>`, or `api_key_header` via `X-API-Key`).
- **Environment Variables:** `USER_INTEGRATION_ENCRYPTION_KEY`.
- **Security & Limits:** Enforces SSRF protection (`safe_request`), `(3s, 10s)` connect/read timeouts, and 4096-char response preview truncation.
- **Test Real Connection:** Save endpoint on `/integrations` → click **Test** → configure method/headers/query/body in a `webhook` workflow node.
