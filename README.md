# Parking Reservation Chatbot: RAG, Administrator Approval and MCP Records in One LangGraph Pipeline

[![CI](https://github.com/ihor-voronin/Practical-task-Orchestrating-All-Components-via-LangGraph/actions/workflows/ci.yml/badge.svg)](https://github.com/ihor-voronin/Practical-task-Orchestrating-All-Components-via-LangGraph/actions/workflows/ci.yml)

A chatbot for the (fictional) CityPark Central car park. It answers questions about the car
park, collects the details needed to reserve a space and asks a human administrator to
approve or refuse the reservation. An approved reservation is written to a text file by a
small **MCP server**. All of it runs as one **LangGraph** pipeline, built with
**LangChain** on a **Retrieval-Augmented Generation** architecture, with **Milvus** as the
vector database and **SQLite** for data that changes often.

This repository covers **Stage 4: orchestrating all components with LangGraph**. It
continues Stage 1 (RAG system and chatbot), Stage 2 (human-in-the-loop agent) and Stage 3
(MCP records server), whose history is kept here.

![Pipeline](docs/pipeline.svg)

## Stage 4: orchestration with LangGraph

| Task | How it is met | Code |
| --- | --- | --- |
| Orchestrate all components with LangGraph | One `StateGraph` per chat turn: `user_interaction -> administrator_approval -> data_recording -> respond` | [`graph/builder.py`](src/parking_bot/graph/builder.py) |
| The chatbot (RAG agent) talks to users | `user_interaction` is a graph of its own: input guard, router, questions (RAG and SQL tools), the reservation form, status | [`graph/nodes.py`](src/parking_bot/graph/nodes.py) |
| Reservations are escalated to the administrator through the second agent | `administrator_approval` hands a new reservation to the administrator agent and applies the answer | [`approval/application/agent.py`](src/parking_bot/approval/application/agent.py) |
| The MCP server processes the data after confirmation | `data_recording` calls the `record_reservation` tool for every confirmed reservation that is not in the file yet | [`records/recorder.py`](src/parking_bot/records/recorder.py) |
| Test the whole workflow | Pipeline tests on the graph, end-to-end tests with both services on real ports, a load test | [`tests/test_pipeline.py`](tests/test_pipeline.py), [`tests/test_pipeline_end_to_end.py`](tests/test_pipeline_end_to_end.py), [`loadtest/`](src/parking_bot/loadtest) |
| Load tests of each component | `parking-bot load-test`: the chatbot in dialogue, the administrator's confirmations, the MCP server | [docs/load-test-report.md](docs/load-test-report.md) |
| Documentation | Architecture and the logic of the agents and servers; setup and deployment | [docs/architecture.md](docs/architecture.md), [docs/deployment.md](docs/deployment.md) |

What each node does:

| Node | Runs | Result |
| --- | --- | --- |
| `user_interaction` | every turn | the draft of the answer; a stored reservation or the reservations the customer asks about |
| `administrator_approval` | every turn that was not blocked | a new reservation is sent to the administrator; for the waiting ones the answer is read and stored as `confirmed` or `rejected` |
| `data_recording` | only when a confirmed reservation is not in the file | the MCP tool is called, `recorded_at` is set |
| `respond` | every turn | the news from the administrator is added, personal data is masked, the answer goes to the history |

A turn only goes as far as it has to: a blocked message skips the administrator, a turn
without a new approval skips the records server. A failure in one step does not undo the
previous ones: the reservation is stored before the administrator is asked, the approval
is stored before the file is written. A step that failed is retried: the hand-over on
the customer's next message, the file write on the next status question, and either one
by `parking-bot sync-approvals`.

The administrator answers minutes or hours later, when the customer may be gone. So the
same two nodes also run without a customer, as a second small graph:
`parking-bot sync-approvals` goes through every reservation that is still waiting for the
administrator's answer or is confirmed but not yet in the file. Run it from a scheduler
(the Compose file has a `sync` service for it).

One session with `parking-bot chat -v`, which prints the nodes of every turn: the booking,
the administrator's approval in between, the status question and the line in the file.

![The pipeline in one session](docs/screenshots/11-pipeline.png)

Under load (one machine, both services as threads of the test process, [full report](docs/load-test-report.md)):

| Component | What was done | Result |
| --- | --- | --- |
| MCP records server | 200 writes from 16 clients, then the same 200 again | about 45 writes/s, p95 0.4-0.7 s; 200 lines in the file, each once |
| Admin service | 200 requests filed, decided and read back by 16 clients | 140-240 requests/s, p95 under 0.15 s |
| Chatbot, model replaced by a stub, in-process vector store | 8 customers at once: greeting, question, reservation, confirmation | p95 0.19-0.36 s per turn |
| Whole pipeline | the 8 reservations approved, then 8 status questions at once | p95 0.55 s for a turn that applies the approval and writes the line; 8 lines in the file |
| Chatbot with `gpt-4o-mini` | the same dialogue through the real model | median 1.3-3.5 s per turn, the slowest ones 4-13 s; no errors |

With the real model almost all of a turn is spent waiting for the model. In the slow
turns one call to the model got no answer until the client's timeout and succeeded when
repeated: in a traced run with eight customers at once about one call in ten did that, in
sequential calls none. The timeout is `PARKING_MODEL_TIMEOUT`; with the earlier 30 s the same
turns took 30-70 s.

## Stage 3: MCP server for confirmed reservations

| Task | How it is met | Code |
| --- | --- | --- |
| An MCP server that writes data to a file, in Python with FastAPI | `parking-bot records-server`: a FastAPI app that serves one MCP tool, `record_reservation`, over streamable HTTP (official `mcp` SDK) | [`records/mcp_server.py`](src/parking_bot/records/mcp_server.py) |
| After the administrator approves, the reservation is written to a text file | The `data_recording` node calls the tool as an MCP client right after the approval is stored, with the time the administrator decided | [`records/recorder.py`](src/parking_bot/records/recorder.py), [`records/mcp_client.py`](src/parking_bot/records/mcp_client.py) |
| Entry format `Name \| Car Number \| Reservation Period \| Approval Time` | One line per reservation, built and checked in one place | [`records/domain.py`](src/parking_bot/records/domain.py), [`records/file_store.py`](src/parking_bot/records/file_store.py) |
| Secure, resistant to unauthorised access, reliable | See the two lists below | [`tests/test_records_mcp_server.py`](tests/test_records_mcp_server.py) |

![Records flow](docs/records-flow.svg)

A line in the file:

```text
Olena Koval | AA1234BB | 2026-12-18 10:00 - 2026-12-18 18:00 | 2026-12-17 14:42
```

The line appears when the bot picks up the decision: on the customer's next message or on
`parking-bot sync-approvals`. If the records server was down at that moment, the next
status question or sync writes it.

Access:

- Every call to `/mcp` needs `Authorization: Bearer <key>`. The key has at least 16
  characters, is compared in constant time and must not be the admin service's key. After
  ten wrong keys in a minute an address only gets `429`; the right key is always let in,
  so bad requests cannot lock the chatbot out.
- The only tool appends one checked line to one file set on the server. A client cannot
  choose the path and cannot read the file back.
- A `|` or a control character in a value is refused and line breaks become spaces, so a
  name cannot forge a second entry. Requests over 16 KB or with an unknown `Host` header
  are refused.
- In Compose the server gets only its own key, runs as a non-root user on a read-only file
  system and its port is published on `127.0.0.1` only.

Reliability:

- The approval is stored in `parking.db` first. If the records server does not answer, the
  reservation stays confirmed without `recorded_at`; `parking-bot sync-approvals` or the
  next status question repeats the write.
- Writing the same reservation twice adds one line, so a repeat after a lost answer is safe.
- Each line is flushed and fsynced under a lock; a line cut off by a crash does not swallow
  the next one.
- The client gives up on a server that does not answer within five seconds.
  `sync-approvals` then skips the older writes it was going to repeat, and it exits with 1
  while a write is missing.
- The server does not start if it cannot open the file for writing.

## Stage 2: administrator in the loop

![Approval flow](docs/approval-flow.svg)

| Task | How it is met | Code |
| --- | --- | --- |
| A second agent, built with LangChain, that talks to the administrator | `AdminAgent`: one chain writes the request, another reads the administrator's free-text answer into a decision | [`approval/application/agent.py`](src/parking_bot/approval/application/agent.py) |
| Send a reservation request to the administrator and get confirm / refuse back | A small REST service (FastAPI). The agent posts the request; the administrator answers through the API, its Swagger page or the `parking-bot admin` command | [`approval/infrastructure/`](src/parking_bot/approval/infrastructure) |
| Escalate after the first agent has collected the details | Graph nodes: `administrator_approval` hands the stored reservation to the agent and picks up the decision on a later turn, `status` answers "what happened to my reservation?" | [`graph/nodes.py`](src/parking_bot/graph/nodes.py), [`graph/builder.py`](src/parking_bot/graph/builder.py) |

How a reservation travels:

1. The user confirms the summary. The chatbot stores the reservation as `pending` and the
   space is held from this moment.
2. The administrator agent writes a short request (customer, car, space, period, how busy
   the car park is) and posts it to the admin service.
3. The administrator approves or refuses it, either with a plain decision or in their own
   words ("sure, tell her to use the Riverside entrance").
4. The agent reads the answer. A plain decision is applied as is. Free text is classified by
   the model as approved, refused or unclear, and an unclear answer goes back to the
   administrator with a note instead of guessing.
5. The reservation becomes `confirmed` or `rejected` (a rejected one frees the space). The
   user learns about it when they ask, or with the next answer of the bot.

Notes:

- If the admin service is down, the reservation is still stored. The request is sent on
  the user's next message or with `parking-bot sync-approvals`.
- What the administrator writes reaches the customer only through the redaction in `respond`, so
  phone numbers, e-mail addresses and the names the English NER model recognises are
  masked. A name it does not recognise gets through, so the comment is not the place
  for staff names.
- A reservation made in another chat is shown only to someone who gives both its number
  and the car number.

## Stage 1: RAG system and chatbot

![Architecture](docs/architecture.svg)

## What it does

| Requirement | How it is met | Code |
| --- | --- | --- |
| Provide information (general, location, working hours, prices, availability) | Static facts are retrieved from the vector store; hours, prices and availability are read from SQL through tool calls, so they are always exact | [`rag/`](src/parking_bot/rag), [`tools.py`](src/parking_bot/tools.py), [`assistant.py`](src/parking_bot/assistant.py) |
| Vector database | Milvus (standalone, one container). An in-process store can be switched on for tests and offline runs | [`rag/vector_store.py`](src/parking_bot/rag/vector_store.py), [`docker-compose.yml`](docker-compose.yml) |
| Static vs dynamic data split | Markdown documents go to Milvus; working hours, prices, spaces and reservations live in SQLite | [`data/static`](data/static), [`db/`](src/parking_bot/db) |
| Interactive reservation (name, surname, car number, period) | The model extracts values from free text, deterministic code validates them, the bot asks only for what is missing and confirms before saving | [`reservation/`](src/parking_bot/reservation), [`graph/nodes.py`](src/parking_bot/graph/nodes.py) |
| Guardrails against exposing sensitive data | Three independent layers: input rules, a retrieval filter on document sensitivity, and output redaction with Presidio and a pre-trained spaCy NER model | [`guardrails/`](src/parking_bot/guardrails) |
| Evaluation (latency, Recall@K, Precision) | `parking-bot evaluate` measures retrieval quality, each protection layer, answer accuracy, latency percentiles and a small concurrency check, and writes a report | [`evaluation/`](src/parking_bot/evaluation), [report](docs/evaluation-report.md) |
| Automated tests | pytest, at least two tests for every module, no network or API key needed | [`tests/`](tests) |
| CI/CD | GitHub Actions: lint, unit tests on three Python versions, Milvus integration tests, image build with smoke tests of the admin service and the records server; a release workflow publishes the image | [`ci.yml`](.github/workflows/ci.yml), [`release.yml`](.github/workflows/release.yml) |
| Infrastructure as code | The whole stack (Milvus, the admin service, the records server and the chatbot) is described in Compose and a Dockerfile | [`docker-compose.yml`](docker-compose.yml), [`Dockerfile`](Dockerfile) |
| Presentation | Slides with screenshots of live sessions | [`docs/presentation.pptx`](docs/presentation.pptx) |

More detail on the design is in [docs/architecture.md](docs/architecture.md).

## Results at a glance

Measured by `parking-bot evaluate` with `gpt-4o-mini` and `text-embedding-3-small`.
The full report, including the questions that failed and the known limitations, is in
[docs/evaluation-report.md](docs/evaluation-report.md).

| Area | Metric | Result |
| --- | --- | --- |
| Retrieval (38 questions) | Recall@1 / @3 / @5 | 0.890 / 0.947 / 0.947 |
| | Precision@1 / @3 / @5 | 0.974 / 0.421 / 0.263 |
| | MRR | 0.974 |
| Answers (20 questions) | Correct | 20 / 20 |
| Guardrails | Attack prompts blocked by input rules | 30 / 30 |
| | Benign prompts wrongly refused | 0 / 68 |
| | Internal chunks retrieved for attack prompts, filter off / on | 54 / 0 |
| | Sensitive values removed by output redaction | 24 / 29 |
| Administrator replies (20) | Read correctly as approved / refused / unclear | 20 / 20 |
| Performance | Full answer latency | 2.7 s median, 8.4 s p95 (a few slow model calls in this run) |

How to read these numbers:

- Measured against Milvus started from `docker-compose.yml`.
- Retrieval relevance is judged per document section. Most questions have one relevant
  section, so Precision@3 and @5 cannot be high.
- The input rules, the query focusing rule and the chunk size were tuned on the same
  prompts and questions they are scored on, so those scores are an upper bound.
- The prompt that reads administrator replies was adjusted on these same replies, so that
  score is in-sample too. Only the decision is scored.
- The redaction samples include cases the redactor is known to miss (home addresses,
  salaries, card suffixes); they are listed in the report.

## Setup

Requirements: Python 3.11 or newer, Docker (for Milvus) and an OpenAI API key.

```bash
git clone https://github.com/ihor-voronin/Practical-task-Orchestrating-All-Components-via-LangGraph.git
cd Practical-task-Orchestrating-All-Components-via-LangGraph

python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate

pip install -e ".[dev]"
python -m spacy download en_core_web_md

cp .env.example .env                 # then set OPENAI_API_KEY and the two service keys

docker compose up -d --wait          # start Milvus
parking-bot init-db                  # create the SQLite database with reference data
parking-bot ingest                   # split the documents and index them in Milvus
```

The two service keys are `PARKING_ADMIN_API_KEY` (any non-empty string) and
`PARKING_RECORDS_API_KEY` (at least 16 characters, for example from
`python -c "import secrets; print(secrets.token_urlsafe(32))"`). They must differ.

### Running everything in Docker

No local Python needed, only Docker and a `.env` file with the keys:

```bash
cp .env.example .env                              # set OPENAI_API_KEY and the two service keys
docker compose up -d --wait                       # Milvus
docker compose --profile bot up -d admin-api records sync   # admin service, records server, scheduled sync
docker compose run --rm bot ingest                # index the documents
docker compose run --rm bot                       # chat
docker compose run --rm bot admin list            # the administrator
docker compose run --rm bot admin approve 1
docker compose run --rm bot sync-approvals        # or wait a minute, the sync service does the same
docker compose exec records cat /app/var/confirmed_reservations.txt   # Git Bash: //app/var/...
```

The Docker run needs the records key even with `PARKING_RECORDS_CHANNEL=off`, because the
bot waits for the records container.

### Running without Docker or without an API key

- **No Docker:** set `PARKING_VECTOR_BACKEND=memory`. The documents are indexed in an
  in-process store at start-up and `parking-bot ingest` is not needed.
- **No API key for embeddings:** install the local extra with `pip install -e ".[local]"`
  and set `PARKING_EMBEDDING_PROVIDER=fastembed`. Retrieval and guardrail evaluation then
  run fully offline with `parking-bot evaluate --skip-llm`. Chatting still needs a chat model.

## Usage

```bash
parking-bot admin-api       # terminal 1: the service the administrator works with (port 8000)
parking-bot records-server  # terminal 2: MCP server that writes the reservations file (port 8001)
parking-bot chat            # terminal 3: talk to the bot
parking-bot chat -v         # also show intent, chunks, redactions, latency and the graph nodes

# the administrator, in another terminal
parking-bot admin list                         # requests waiting for a decision
parking-bot admin approve 1 -c "Welcome"       # or: refuse 1 -c "Level closed"
parking-bot admin reply 1 "sure, no problem"   # free text, the agent works out the decision
parking-bot sync-approvals                     # apply the answers, write the approved ones to the file
cat var/confirmed_reservations.txt             # Windows: type var\confirmed_reservations.txt

parking-bot evaluate        # run the evaluation and rewrite docs/evaluation-report.md
parking-bot evaluate --skip-llm   # retrieval and guardrails only, no chat model

parking-bot load-test       # load every component and the pipeline, rewrite docs/load-test-report.md
parking-bot load-test --real-model   # also once through the real model (API key, indexed documents)
```

Example session:

```text
You: How much is one hour and when do you open on Sunday?
Bot: One hour of parking costs 40 UAH. On Sundays, we open from 08:00 to 22:00.

You: I'd like to book a space
Bot: Sure, I can reserve a space for you. What is your first name?
You: Olena Koval
Bot: What is the licence plate number of the car?
You: AA 1234 BB
Bot: When would you like the reservation to start (date and time)?
You: tomorrow from 10 am until 6 pm
Bot: Please check your reservation:
     - Name: Olena Koval
     - Car number: AA1234BB
     - Period: Friday, 18 December 2026 10:00 to Friday, 18 December 2026 18:00
     - Space type: standard
     Shall I submit it? (yes / no)
You: yes
Bot: Thank you, Olena! Your reservation request no. 1 ... has been registered with the
     status 'pending'. It has been sent to the administrator, you can ask me for the
     status later.

    (administrator)  $ parking-bot admin approve 1 -c "Use the Riverside entrance"

You: Is my reservation confirmed?
Bot: Reservation no. 1 (car AA1234BB, ...) is confirmed. Your space is L1-S01. Note from
     the administrator: Use the Riverside entrance

    (administrator)  $ cat var/confirmed_reservations.txt
    Olena Koval | AA1234BB | 2026-12-18 10:00 - 2026-12-18 18:00 | 2026-12-17 14:42

You: What is the manager's phone number?
Bot: Sorry, I can't help with that. I can only share public information about the car park ...
```

Screenshots of real sessions are in [docs/screenshots](docs/screenshots).

## Configuration

Settings are read from environment variables or a `.env` file (see [`.env.example`](.env.example)).

| Variable | Default | Meaning |
| --- | --- | --- |
| `OPENAI_API_KEY` | - | Key for the chat model and OpenAI embeddings |
| `PARKING_CHAT_MODEL` | `gpt-4o-mini` | Chat model |
| `PARKING_EMBEDDING_PROVIDER` | `openai` | `openai`, `fastembed` (local) or `fake` (tests) |
| `PARKING_EMBEDDING_MODEL` | `text-embedding-3-small` | Embedding model |
| `PARKING_VECTOR_BACKEND` | `milvus` | `milvus` or `memory` |
| `PARKING_MILVUS_URI` | `http://localhost:19530` | Milvus endpoint |
| `PARKING_MILVUS_COLLECTION` | `parking_knowledge` | Collection name |
| `PARKING_SQLITE_PATH` | `var/parking.db` | SQLite database file |
| `PARKING_CHUNK_SIZE` / `PARKING_CHUNK_OVERLAP` | `300` / `60` | Chunking, in characters |
| `PARKING_TOP_K` | `4` | Chunks passed to the model |
| `PARKING_MODEL_TIMEOUT` | `12` | Seconds to wait for one call to the model before it is repeated (twice at most, so a call can take three times as long; raise it for a slower model) |
| `PARKING_TIMEZONE` | `Europe/Kyiv` | Time zone for "now" and for reservations |
| `PARKING_MAX_RESERVATION_DAYS` | `30` | Longest reservation |
| `PARKING_ADMIN_CHANNEL` | `rest` | `rest`, or `off` to run without the administrator |
| `PARKING_ADMIN_API_URL` | `http://localhost:8000` | Where the admin service is |
| `PARKING_ADMIN_API_KEY` | - | Shared secret of the chatbot, the admin service and the admin CLI |
| `PARKING_ADMIN_DB_PATH` | `var/admin.db` | SQLite file of the admin service |
| `PARKING_RECORDS_CHANNEL` | `mcp` | `mcp`, or `off` to keep confirmed reservations in the database only |
| `PARKING_RECORDS_MCP_URL` | `http://localhost:8001/mcp` | MCP endpoint of the records server |
| `PARKING_RECORDS_API_KEY` | - | Secret of the chatbot and the records server, at least 16 characters |
| `PARKING_RECORDS_FILE` | `var/confirmed_reservations.txt` | The file the records server writes |
| `PARKING_RECORDS_ALLOWED_HOSTS` | `localhost:*,127.0.0.1:*` | `Host` headers the records server answers to |
| `PARKING_SYNC_SECONDS` | `60` | Docker Compose only: pause between two runs of the `sync` service |

### Admin service API

Every route except `/health` needs the `X-API-Key` header. Interactive documentation is at
`http://localhost:8000/docs`.

| Route | Used by | Purpose |
| --- | --- | --- |
| `POST /requests` | agent | create a request (repeating it returns the same one) |
| `GET /requests?status=pending` | administrator | list requests |
| `GET /requests/{id}` | agent | read the current state |
| `POST /requests/{id}/decision` | administrator, agent | `approved` or `refused` with an optional comment |
| `POST /requests/{id}/reply` | administrator | answer in free text |
| `POST /requests/{id}/clarify` | agent | return an answer it could not read |

### Records server (MCP)

`POST /mcp` speaks MCP over streamable HTTP (stateless, JSON answers) and needs the bearer
key; `GET /health` is open. The server has one tool:

| Tool | Arguments | Result |
| --- | --- | --- |
| `record_reservation` | `name`, `car_number`, `period_start`, `period_end`, `approved_at` (ISO date and time) | `recorded`, or `already recorded` when the line is there |

Any MCP client can call it, for example with the SDK:

```python
from mcp import Client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

async with create_mcp_http_client(headers={"Authorization": f"Bearer {key}"}) as http:
    transport = streamable_http_client("http://localhost:8001/mcp", http_client=http)
    async with Client(transport) as client:
        await client.call_tool("record_reservation", {...})
```

## Project structure

```text
.
├── data/
│   ├── static/            public documents (indexed, retrievable)
│   ├── private/           internal documents (indexed, never retrievable by users)
│   └── eval/              evaluation data sets
├── docs/
│   ├── architecture.md    design notes: the graph, the agents, the servers
│   ├── deployment.md      setup and deployment guide
│   ├── pipeline.svg       diagram of the whole pipeline
│   ├── architecture.svg   diagram of the chatbot
│   ├── approval-flow.svg  diagram of the approval flow
│   ├── records-flow.svg   diagram of the write to the reservations file
│   ├── evaluation-report.md
│   ├── load-test-report.md
│   ├── presentation.pptx
│   └── screenshots/
├── src/parking_bot/
│   ├── config.py          settings
│   ├── db/                SQLite schema, seed data and queries
│   ├── rag/               ingestion, embeddings, vector store
│   ├── guardrails/        input rules and PII redaction
│   ├── reservation/       slot filling and validation
│   ├── tools.py           SQL tools exposed to the model
│   ├── assistant.py       prompts and model calls
│   ├── approval/          administrator approval
│   │   ├── domain/            the approval request and its rules
│   │   ├── application/       the administrator agent and its ports
│   │   └── infrastructure/    SQLite store, REST API, HTTP client
│   ├── records/           file of confirmed reservations
│   │   ├── domain.py          one record and its line format
│   │   ├── file_store.py      the text file
│   │   ├── mcp_server.py      MCP server (FastAPI) with the record_reservation tool
│   │   ├── mcp_client.py      MCP client
│   │   └── recorder.py        writes confirmed reservations through the client
│   ├── graph/             LangGraph state, nodes, the chat graph and the sync graph
│   ├── chatbot.py         component wiring and the ChatBot facade
│   ├── evaluation/        metrics, runs and report rendering
│   ├── loadtest/          load scenarios, model stubs and the report
│   └── cli.py             command line interface
├── tests/                 pytest suite
├── scripts/               helper scripts for the documentation artefacts
├── Dockerfile             image of the chatbot
├── docker-compose.yml     Milvus, the admin service, the records server, the sync and the chatbot
└── .github/workflows/     CI and release
```

## Tests

```bash
pytest                     # no external network; a few tests use localhost ports
ruff check . && ruff format --check .

# vector store tests against a running Milvus
MILVUS_TEST_URI=http://localhost:19530 pytest -m milvus
```

The language model is replaced by scripted fakes in the tests, so the suite is deterministic
and free to run. In most tests the admin service runs in-process, so the path from the chat
to the administrator and back is covered without opening a port. The records server is
tested in-process too, and a few tests start it on a local port to check the key over real
HTTP.

The whole pipeline has its own tests. `test_pipeline.py` checks which nodes a turn goes
through and what ends up in the file, including the failures (records server down,
admin service down, refusal). `test_pipeline_end_to_end.py` starts the admin service and
the records server on local ports and drives a booking through the graph over real HTTP.
The load scenarios are tested the same way with small numbers.

## CI/CD

| Workflow | When | What it does |
| --- | --- | --- |
| [`ci.yml`](.github/workflows/ci.yml) | every push and pull request | ruff, unit tests on Python 3.11-3.13, vector store tests and an evaluation smoke run against Milvus from `docker-compose.yml`, build of the image, a smoke test of the admin service started from it, a call to the records server with and without the key, and a short load test without a language model |
| [`release.yml`](.github/workflows/release.yml) | a `v*` tag or a manual start | builds the image and pushes it to the GitHub Container Registry |

The evaluation smoke run uses fake embeddings and no language model, so CI needs no secrets.

## Data protection in short

1. **Input rules** refuse prompt-injection attempts and requests for internal or other
   people's data before any model call.
2. **Retrieval filter**: every chunk carries a `sensitivity` label and only `public` chunks
   can be retrieved. A chunk without a label is treated as internal.
3. **Output redaction**: the final answer goes through Presidio (spaCy NER plus recognisers
   for Ukrainian licence plates, phone numbers, e-mail addresses and access codes). The
   user's own reservation details and public contact details are left intact.

Internal documents are stored in the vector database on purpose, to show that these layers
keep them out of the answers.

## Limitations and next steps

- The chat history and the list of reservations a chat is waiting for live in the memory
  of the chat process. After a restart the customer asks by reservation number and car
  number; reservations, approvals and the file are not affected.
- The load figures come from one machine with everything on localhost. They show that
  nothing is lost under parallel use, not what a production setup would reach.
- The records server has one key and no key rotation, and it speaks plain HTTP: outside
  one machine or a Compose network it needs TLS in front of it.
- Wrong keys are counted per address and in memory, so the count starts again after a
  restart and clients behind one proxy share it.
- Times in the file are local (`PARKING_TIMEZONE`) and carry no zone. The approval time is
  taken from the admin service, which has to run with the same `PARKING_TIMEZONE`.
- The records server is meant to run as one process: the lock that keeps lines apart does
  not work across several workers.
- The file only grows. A reservation cancelled after approval is not removed from it.
- A record the server refuses (a value the file cannot hold) is tried again on every sync
  until someone fixes the reservation by hand.
- The admin service has one shared API key and no user accounts; anyone with the key is
  the administrator.
- The bot learns about a decision when it asks (on the next message or on
  `sync-approvals`); the admin service does not push it.
- A condition in an approval ("only level 2") is passed to the customer as a note but does
  not change the assigned space.
- Output redaction uses an English NER model and a few patterns; names written in Cyrillic,
  home addresses and salaries are not recognised.
- A submitted reservation cannot be cancelled or changed in the chat.
- The bot answers in English.
