# tg-forwarder

Minimal headless Telegram forwarder built with PyroFork.

```
SOURCE_IDS → DESTINATION_ID
```

Monitors one or more sources (channels, groups, users, bots) and copies every new,
incoming message to a single destination using Telegram's `copy_message`, so the
destination message has no "Forwarded from" header. Messages sent by the logged-in
account itself are ignored.

## Project structure

```
app/
  config.py    # loads and validates .env into a Config object
  logger.py    # logging setup
  forwarder.py # Pyrogram client, message handler, FloodWait/retry logic
  main.py      # startup, run loop, graceful shutdown
Dockerfile
docker-compose.yml
requirements.txt
.env.example
```

## Dashboard

Web dashboard (FastAPI, `templates/`, `static/`) to manage routes:

- Pick source and destination channels by name (search your Telegram chats), or paste an ID / @username.
- Turn routes on/off, edit or duplicate them in a side panel, undo a delete.
- Live activity feed of copied and failed files, sent counts per route.
- Caption options with a live preview of the file-name caption.

Two tools that don't need a route:

- **Copy range** (`/copy`): paste the first and last message link of a chat; every message between them is copied (albums stay together) to the channels you pick, with the same caption options as the Captions page (routes use them too).
- **Captions** (`/captions`): change captions on posts already in a channel you admin (file name as caption, remove words, regex find/replace, add text before/after). Preview first; old captions are saved so the whole change can be undone.

Both run as background jobs (MongoDB `jobs`, `caption_backups`) with pause, resume and cancel. A job running during a restart shows as "Stopped by restart" and can be resumed.

Every enabled route that watches a source runs, so two routes may share a source.

## Setup

1. Copy `.env.example` to `.env` and fill in your values:

   - `API_ID`, `API_HASH` — from https://my.telegram.org
   - `SESSION_STRING` — a Pyrogram/PyroFork **user** session string
   - `SOURCE_IDS` — comma-separated chat IDs/usernames to watch
   - `DESTINATION_ID` — chat ID/username to forward messages to

2. Run with Docker Compose (recommended):

   ```bash
   docker compose up -d
   ```

   View logs:

   ```bash
   docker compose logs -f
   ```

   Stop:

   ```bash
   docker compose down
   ```

### Run locally without Docker

```bash
pip install -r requirements.txt
python -m app.main
```

## Behavior

- Validates all required environment variables at startup and exits with a clear
  error if anything is missing or malformed.
- Listens for new, incoming messages in every configured source (ignoring messages
  sent by the logged-in account) and copies each to the destination.
- On `FloodWait`, sleeps for the required duration and retries.
- On other Telegram RPC errors, retries with a short backoff (up to 3 attempts)
  before giving up on that message and moving on.
- Logs startup info, each forwarded message, and any errors to stdout.
- Shuts down cleanly on `SIGINT`/`SIGTERM`.
