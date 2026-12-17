# Setup and deployment

How to run the whole system: the chatbot, the admin service, the MCP records server and
the scheduled sync. The design is described in [architecture.md](architecture.md).

## What runs

| Process | Command | Port | Keeps |
| --- | --- | --- | --- |
| Chatbot | `parking-bot chat` | none | `var/parking.db` (prices, hours, spaces, reservations) |
| Admin service | `parking-bot admin-api` | 8000 | `var/admin.db` (approval requests) |
| Records server | `parking-bot records-server` | 8001 | `var/confirmed_reservations.txt` |
| Scheduled sync | `parking-bot sync-approvals` | none | nothing of its own, works on `parking.db` |
| Milvus | `docker compose up -d milvus` | 19530 | the indexed documents |

The chatbot and the sync need the admin service and the records server. The two services
do not need each other and know nothing about the chatbot.

## Configuration

Copy `.env.example` to `.env`. The values that have to be set:

| Variable | Why |
| --- | --- |
| `OPENAI_API_KEY` | the chat model and the embeddings; the sync needs it too, it reads free-text answers with the model |
| `PARKING_ADMIN_API_KEY` | shared by the chatbot, the sync and the admin service |
| `PARKING_RECORDS_API_KEY` | shared by the chatbot, the sync and the records server; at least 16 characters and different from the admin key |

Generate the two service keys with
`python -c "import secrets; print(secrets.token_urlsafe(32))"`. Every other setting has a
default, the full list is in the README.

## One machine, no containers for the application

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e .
python -m spacy download en_core_web_md

docker compose up -d milvus      # the vector database
parking-bot init-db              # creates var/parking.db
parking-bot ingest               # indexes the documents

parking-bot admin-api            # terminal 1
parking-bot records-server       # terminal 2
parking-bot chat                 # terminal 3
```

Run the sync from a scheduler so that an approval is applied even if the customer never
writes again. Once a minute is enough:

```text
# cron
* * * * * cd /opt/parking-bot && .venv/bin/parking-bot sync-approvals >> var/sync.log 2>&1

# Windows Task Scheduler
schtasks /Create /SC MINUTE /TN parking-sync /TR "cmd /c cd /d C:\parking-bot && .venv\Scripts\parking-bot.exe sync-approvals"
```

It exits with 1 while a confirmed reservation is still missing from the file, so the
scheduler's own alerting can be used for that. An admin service that cannot be reached is
only a warning in the log, and the reservation is printed as `pending` or `not sent`.
The output contains the administrator's comments as written, so treat `var/sync.log` and
the container log like the admin database.

## Docker Compose

```bash
cp .env.example .env                              # set the three keys
docker compose up -d --wait                       # Milvus
docker compose --profile bot up -d admin-api records sync
docker compose run --rm bot ingest                # index the documents
docker compose run --rm bot                       # the chat
docker compose run --rm bot admin list            # the administrator
```

- `admin-api` and `records` publish their ports on `127.0.0.1` only.
- `records` gets only its own key, runs as a non-root user with a read-only root file
  system and no capabilities; the file lives in the `records_data` volume.
- `sync` runs `sync-approvals` every `PARKING_SYNC_SECONDS` (60 by default) on the same
  `bot_data` volume as the chatbot.
- The administrator uses `docker compose run --rm bot admin ...`, or any HTTP client
  with the `X-API-Key` header on `http://localhost:8000`.

Reading the file:

```bash
docker compose exec records cat /app/var/confirmed_reservations.txt   # Git Bash: //app/var/...
```

## Checking that it works

```bash
curl -s http://localhost:8000/health        # {"status":"ok"}
curl -s http://localhost:8001/health        # {"status":"ok"}
parking-bot load-test -o var/load-test.md   # everything under load, on temporary data
```

`load-test` starts its own copies of both services on free ports with temporary databases,
so it can be run next to a live system. The last run is in
[load-test-report.md](load-test-report.md).

## Data and backups

| What | Where | If it is lost |
| --- | --- | --- |
| Reservations | `var/parking.db` (volume `bot_data`) | reservations are gone; back it up |
| Approval requests | `var/admin.db` (volume `admin_data`) | pending reservations are sent again on the next sync |
| Confirmed reservations | `var/confirmed_reservations.txt` (volume `records_data`) | set `recorded_at` to NULL in `parking.db` and run the sync, the lines are written again |
| Indexed documents | Milvus volume | run `parking-bot ingest` |
| Chat history | memory of the chat process | the customer starts a new conversation; reservations are not affected |

An older `parking.db` is upgraded on start: missing columns are added.

## When something is wrong

| What you see | Reason | What to do |
| --- | --- | --- |
| The bot says the administrator is not reachable | the admin service is down or the key differs | start it, check `PARKING_ADMIN_API_KEY` on both sides; the request is sent on the next message or sync |
| `sync-approvals` prints "not in the file yet" and exits with 1 | the records server is down, refuses the key or cannot write | `curl /health`, compare `PARKING_RECORDS_API_KEY`, check the volume; the next run writes the line |
| The records server does not start: "Cannot write ..." | the folder or the file is not writable for its user | fix the permissions of `var/` or of the volume |
| The records server answers 421 or 400 for a call from another host name | the `Host` header is not allowed | add the name to `PARKING_RECORDS_ALLOWED_HOSTS` |
| The chatbot does not start: collection is empty | the documents were not indexed | `parking-bot ingest` |
| Approval time in the file is off by hours | the services run with different time zones | set the same `PARKING_TIMEZONE` everywhere |

## Before exposing it outside one machine

Both services speak plain HTTP and each has one shared key. Put them behind a reverse
proxy with TLS, keep the ports closed to the outside and run one records server process
(the lock that keeps the lines apart is inside the process).
