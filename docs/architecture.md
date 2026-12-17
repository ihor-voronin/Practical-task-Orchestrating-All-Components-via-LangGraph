# Architecture

![Architecture](architecture.svg)

## Goals

- Answer questions about the car park from its own documents, not from the model's memory.
- Give exact answers for facts that change (hours, prices, free spaces).
- Collect a reservation in a natural conversation without ever storing an unchecked value.
- Never expose internal documents or personal data, even though they sit in the same
  vector database.

## Data

| Kind | Examples | Storage | Why |
| --- | --- | --- | --- |
| Static | general information, location, parking details, booking process, rules, FAQ | Milvus | free text, matched by meaning |
| Dynamic | working hours, prices, spaces, availability, reservations | SQLite | changes often, must be exact, needs transactions |
| Internal | staff directory, subscriber list, security procedures | Milvus, labelled `private` | present to prove the guardrails work |

Documents are split by markdown section, then by size (300 characters, 60 overlap). Each
chunk is prefixed with its document title and section heading and gets a stable id such as
`location#0`.

## Workflow

The conversation is a LangGraph `StateGraph`. One user message is one run of the graph;
the checkpointer keeps the message history and the reservation draft per conversation.

```mermaid
flowchart LR
    START([message]) --> input_guard
    input_guard -- allowed --> router
    input_guard -- blocked --> output_guard
    router --> info
    router --> reservation
    router --> status
    router --> smalltalk
    router --> off_topic
    reservation -- stored --> escalate
    reservation -- otherwise --> approval_updates
    info --> approval_updates
    smalltalk --> approval_updates
    off_topic --> approval_updates
    escalate --> output_guard
    status --> output_guard
    approval_updates --> output_guard
    output_guard --> END([reply])
```

| Node | Responsibility |
| --- | --- |
| `input_guard` | Regex rules for prompt injection and for requests for internal or personal data. A blocked message gets a fixed refusal, never reaches a model and is not kept in the conversation history. |
| `router` | The model classifies the message as `info`, `reservation`, `status`, `smalltalk` or `off_topic`. While a reservation is in progress only a question or a status request leaves the reservation branch. |
| `info` | Retrieves the top K public chunks and asks the model to answer from them. The model can call three SQL tools: `get_working_hours`, `get_prices`, `check_availability`. |
| `reservation` | Slot filling: extract values, validate, ask for the next missing field, summarise, confirm, save. |
| `escalate` | Hands the stored reservation to the administrator agent. If that fails the user still gets the number. |
| `status` | Syncs and reports the user's reservations. From another chat only with number + car number. |
| `approval_updates` | Appends decisions that arrived since the last turn. |
| `smalltalk`, `off_topic` | Fixed replies, no model call. |
| `output_guard` | Redacts personal data from the reply and appends it to the history. |

## Reservation flow

1. The model extracts candidate values from the message into a typed schema
   (`ReservationExtraction`). It is told the current date so "tomorrow at 10" becomes a
   timestamp, and which field the bot has just asked for.
2. Deterministic code validates every value: name characters and length, plate format,
   start in the future, end after start, at most 30 days, arrival and departure within
   opening hours taken from the database. A rejected value is dropped and explained.
3. The bot asks for the first missing field. When everything is present it checks
   availability and shows a summary.
4. On "yes" the reservation is inserted with status `pending`. Finding a free space and
   inserting the row happen in one `BEGIN IMMEDIATE` transaction, so two people cannot be
   given the same space.

A question asked in the middle ("what's the daily price?") is answered and the bot returns
to the pending field; nothing collected so far is lost.

## Administrator approval (Stage 2)

![Approval flow](approval-flow.svg)

Reservations are approved by the administrator, not by the bot. A second agent sends the
request and applies the answer.

The approval code is split into three layers so that the rules do not depend on the transport:

- domain: `ApprovalRequest`. A request is `pending`, then possibly `replied` (free text
  waiting to be read), then `approved` or `refused`. A final request cannot be changed
  (`AlreadyDecidedError`).
- application: `AdminAgent` and the `AdminChannel` port (the way to the administrator).
- infrastructure: the FastAPI app, the SQLite store and the HTTP client that implements
  `AdminChannel`.

For e-mail or a messenger only a new `AdminChannel` is needed.

The model is used in two places: to word the request and to read a free-text answer. It
does not change any state itself.

- The facts of a request (customer, car, space, period, free spaces) are attached as
  structured details next to the text, so the administrator does not depend on the wording.
- A decision is written with `UPDATE ... WHERE status = 'pending'`. If it arrives twice it
  is applied once.

If the admin service cannot be reached when the user confirms, the reservation is kept and
the request is sent on the user's next message or by `parking-bot sync-approvals`. Sending
the same request twice returns the first one. A request left over from an older
`parking.db` under the same reservation number is replaced.

## Records of confirmed reservations (Stage 3)

![Records flow](records-flow.svg)

Once a reservation is approved it is written to a text file, one line each:
`Name | Car Number | Reservation Period | Approval Time`. The file belongs to a separate
process, the records server, and the only way to it is an MCP tool.

- `records/domain.py`: `ReservationRecord` builds the line and refuses values that would
  break it (`|`, control characters, too long); line breaks become spaces.
- `records/file_store.py`: `ReservationFile` appends under a lock, flushes and fsyncs, and
  skips a line that is already there.
- `records/mcp_server.py`: an `MCPServer` from the official SDK with the
  `record_reservation` tool, mounted in a FastAPI app. Streamable HTTP, stateless, JSON
  answers. A small ASGI middleware checks the bearer key and counts wrong ones.
- `records/mcp_client.py`: `McpRecordsClient`, the MCP client. The administrator agent
  sees it through the `ReservationRecords` port.

Why the agent calls the tool from code and does not hand it to the model: the write has to
happen for every approval, exactly once, with the stored values. The model could skip the
call or change a plate, so the code makes it. The model still does what it did in Stage 2:
it words the request and reads the administrator's answer.

Order of operations: the decision goes to `parking.db` (`status`, and `decided_at` taken
from the admin service), then the tool is called, then `recorded_at` is set. A failure
between the steps leaves a confirmed reservation without `recorded_at`; `sync` and
`sync_all` pick it up later. Because the server skips an identical line, repeating the call
after a lost answer is harmless.

The access rules are listed in the README. The key is checked by a small middleware in
front of the MCP app, so a request without it never reaches the SDK. The right key is
checked first and wrong keys are counted after. The SDK refuses a `Host` header outside
the allow-list (a web page calling a DNS name that points at localhost).

## Data protection

Three layers, each effective on its own:

1. **Input rules** - cheap, deterministic, run before any model call.
2. **Retrieval filter** - the vector search carries the expression
   `sensitivity == "public"`, and the result is filtered again in code. Internal chunks
   therefore never enter the model's context, which is the strongest guarantee: the model
   cannot leak what it has not seen.
3. **Output redaction** - Presidio with the pre-trained `en_core_web_md` spaCy model for
   person names, plus pattern recognisers for Ukrainian licence plates, phone numbers,
   e-mail addresses, card numbers and access codes. Two allow-lists prevent over-masking:
   text that appears in the public documents (the help line, street names) and the current
   user's own reservation details.

The system prompt also instructs the model not to disclose personal or internal data, but
nothing relies on that instruction.

## Evaluation

`parking-bot evaluate` runs against the configured stack and writes
[evaluation-report.md](evaluation-report.md):

- retrieval: Recall@K, Precision@K, hit rate@K and MRR on 38 labelled questions, plus a
  chunk-size comparison;
- data protection: block rate and false-positive rate of the input rules, internal chunks
  retrieved with and without the filter, share of sensitive values redacted;
- answers: 20 questions checked for the expected facts, split into SQL-backed,
  document-backed and unanswerable;
- administrator replies: 20 free-text answers read as approved / refused / unclear;
- performance: latency percentiles for retrieval and for a full answer, and a load test
  with 1, 4 and 8 concurrent users.

## Design decisions

- **Model calls behind one interface** (`Assistant`). The graph depends on three methods,
  which makes it testable with a scripted fake and keeps all prompts in one file.
- **Validation outside the model.** The model proposes, code decides.
- **Tools for dynamic facts.** Prices and hours are not in the documents at all, so the
  model has no stale copy to quote.
- **Query focusing.** Every document is about the car park, so phrases like "of the car
  park" are replaced with "it" before embedding, so they stop pulling the query towards
  every chunk that repeats them. The report shows the MRR with and without it.
- **Closed by default.** A chunk without a sensitivity label is treated as internal.
