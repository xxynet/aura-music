# Aura Music Sync Backend (FastAPI)

This backend provides:
- Room-based **authoritative playback state** (queue, play mode, current song, play/pause, current time)
- **WebSocket** realtime sync
- **Local file upload** + static media hosting (so imported local songs are playable on other devices)
- **SQLite** persistence

## Requirements

- Python 3.10+

## Install

```bash
python -m venv .venv
. .venv/bin/activate  # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Run (dev)

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 5237
```

Media files are stored in `backend/data/media/` and served at `/media/...`. The SQLite database lives at `backend/data/data.db`; a legacy `backend/data.sqlite3` / `backend/media/` layout is migrated there automatically on startup.

## Auth & roles

- Users carry a `role` (`admin` or `user`). While the users table is empty, `GET /api/auth/status` reports `initialized: false` and the frontend prompts to create the admin account via `POST /api/auth/init-admin` (rejected once any user exists; the created account gets `role=admin` and is logged in immediately). Regular accounts register through `POST /api/auth/register` afterwards.
- Media rows record the uploader's user id and store the file path relative to the media directory.
- Browser login, registration, admin initialization and cookie refresh return only the user and set HttpOnly cookies. Agents can post credentials to `/api/auth/login?json_tokens=true` and send `{"refreshToken":"..."}` to `/api/auth/refresh` without cookies to receive `accessToken`, `refreshToken` and `expiresIn` in JSON instead. A refresh cookie always takes precedence.
- Revocation closes matching sockets on the local worker. Other workers check revocation before applying each command.
- Failed room writes return `PERSISTENCE_ERROR` without broadcasting state or acknowledging success.
- Agents that need a credential longer than the 30-minute access token can create a revocable token: `POST /api/auth/agent-tokens` `{"name":"kira"}` (login required) returns the raw token once (`aura_agt_...`). List with `GET /api/auth/agent-tokens`; revoke with `DELETE /api/auth/agent-tokens/{id}`. Present the token as `Authorization: Bearer`, the `access_token` cookie, or the websocket query parameter `?token=`.
- If a websocket connection presents a token that is expired, invalid, or revoked, the server sends `{"type":"ERROR","code":"AUTH_EXPIRED"|"AUTH_INVALID"|"AUTH_REVOKED"}` and closes with code `4401`. It does not silently join as a guest. Connections that send no token still join as guests.

## Room websocket commands

Clients send `{"type":"COMMAND","clientId":"...","command":"...","payload":{...}}`. An optional `requestId` asks the server to reply to the sender only:

- success: `{"type":"ACK","requestId":"...","ok":true,"revision":N}` after the usual `STATE` broadcast
- failure: `{"type":"ERROR","requestId":"...","code":"...","message":"..."}` — `PERMISSION_DENIED`, `INVALID_PAYLOAD`, `INDEX_OUT_OF_RANGE`, `UNKNOWN_COMMAND`, …

Commands without `requestId` keep the old behavior: success is inferred from `STATE`, permission failures still send `ERROR PERMISSION_DENIED` without a request id, and a missing `clientId` is ignored. Invalid payloads no longer close the socket; the server replies with `INVALID_PAYLOAD` (and `requestId` when the client sent one) and keeps the connection open. Existing frontends ignore `ACK` and unknown `ERROR` codes.

## Admin settings

Admins get a settings button in the top bar. It manages, through `/api/admin/*` endpoints (admin-only):

- **General** — runtime switches persisted to `backend/data/config.json`: `allowRegister` (off = `POST /api/auth/register` returns 403), `allowUpload` (off = regular users cannot upload), `allowGuestUpload` (off by default = anonymous visitors cannot upload), and `allowRoomCreate` (off by default = regular users cannot create rooms). Admins can always upload media and create rooms.
- **Users** — list accounts, delete any account except your own (their sessions stop working immediately).
- **Rooms** — list every room with its host and queue size, enter a room, or delete any room (connected clients are kicked with `ROOM_DELETED`).

The config file is created on first write; delete it to restore defaults (`allowRegister`/`allowUpload` are `true`; `allowGuestUpload`/`allowRoomCreate` are `false`).

## Production (single process)

When a built frontend is present, the backend serves it itself: it hosts the SPA at `/` (with fallback to `index.html` for unknown paths), so `uvicorn` alone can host the whole app. The static directory comes from `AURA_STATIC_DIR` and defaults to the repo-root `dist/`; pointing it at a missing directory disables static hosting.

```bash
# From the repo root: build with base "/" (the default /aura-music/ base is for GitHub Pages).
VITE_BASE_PATH=/ npm run build
uvicorn app.main:app --host 0.0.0.0 --port 5237
```

The `Dockerfile` at the repo root does exactly this — build the SPA with `VITE_BASE_PATH=/`, copy the result into the image, and run `uvicorn` as the only server.

