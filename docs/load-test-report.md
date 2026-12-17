# Load test report

Run on 2026-12-17 19:53. Result: **passed** (0 failed requests).

Everything ran on one machine and in one process: the admin service and the MCP records server were started on local ports as threads next to the clients, with temporary databases and a temporary reservations file. Run as separate processes, the services would be at least this fast.

The pipeline is run with a keyword stub in place of the language model, fake embeddings and the in-process vector store, so these rows show the application code without Milvus and without the provider. The rows marked (gpt-4o-mini) repeat the dialogue through the real model, the real embeddings and Milvus.

- Customers chatting at the same time: 8
- Requests per step for the two services: 200, sent by 16 clients at once

One warm-up turn runs first, because the first turn of a process loads the guardrail models and would dominate the timings. A chat step is one request per customer, so with a few customers its p95 is close to the slowest request. Every write to the records server opens its own MCP session (connect, initialize, call), which is most of its time. The administrator's decisions are plain approvals through the REST service; a free-text answer, which the agent reads with the model, is not part of the load.

## Timings

| Component | Step | Clients | Requests | Errors | Requests/s | p50 ms | p95 ms | max ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| MCP records server | record_reservation | 16 | 200 | 0 | 46.3 | 337 | 410 | 443 |
| MCP records server | the same call again | 16 | 200 | 0 | 47.7 | 302 | 676 | 700 |
| Admin service | file a request | 16 | 200 | 0 | 138.2 | 110 | 135 | 143 |
| Admin service | administrator decides | 16 | 200 | 0 | 151.5 | 100 | 127 | 163 |
| Admin service | agent reads the answer | 16 | 200 | 0 | 242.7 | 58 | 108 | 162 |
| Chatbot | greeting | 8 | 8 | 0 | 39.6 | 160 | 185 | 187 |
| Chatbot | question (RAG) | 8 | 8 | 0 | 32.8 | 194 | 238 | 242 |
| Chatbot | reservation details | 8 | 8 | 0 | 28.1 | 231 | 260 | 263 |
| Chatbot | confirmation, sent to the administrator | 8 | 8 | 0 | 20.8 | 299 | 364 | 372 |
| Administrator | approves through the REST service | 8 | 8 | 0 | 113.2 | 38 | 54 | 56 |
| Whole pipeline | status question: approval applied, line written | 8 | 8 | 0 | 13.9 | 527 | 551 | 551 |
| Chatbot (gpt-4o-mini) | greeting | 8 | 8 | 0 | 0.9 | 1433 | 6605 | 8891 |
| Chatbot (gpt-4o-mini) | question (RAG) | 8 | 8 | 0 | 0.6 | 3536 | 10270 | 13064 |
| Chatbot (gpt-4o-mini) | reservation details | 8 | 8 | 0 | 1.6 | 2688 | 4319 | 4943 |
| Chatbot (gpt-4o-mini) | confirmation, sent to the administrator | 8 | 8 | 0 | 0.6 | 3131 | 9933 | 12692 |
| Administrator, second pass | approves through the REST service | 8 | 8 | 0 | 94.8 | 46 | 63 | 64 |
| Whole pipeline (gpt-4o-mini) | status question: approval applied, line written | 8 | 8 | 0 | 1.8 | 1309 | 3608 | 4339 |

## Checks after the load

| Check | Expected | Got | |
| --- | ---: | ---: | --- |
| lines added to the file | 200 | 200 | ok |
| different lines among them | 200 | 200 | ok |
| lines with four fields | 200 | 200 | ok |
| requests filed | 200 | 200 | ok |
| approved | 100 | 100 | ok |
| refused | 100 | 100 | ok |
| requests that reached the administrator | 8 | 8 | ok |
| customers told 'confirmed' | 8 | 8 | ok |
| lines in the reservations file | 8 | 8 | ok |
| different cars in the file | 8 | 8 | ok |
| confirmed but not written | 0 | 0 | ok |
| still pending | 0 | 0 | ok |
| requests that reached the administrator (gpt-4o-mini) | 8 | 8 | ok |
| customers told 'confirmed' (gpt-4o-mini) | 8 | 8 | ok |
| lines in the reservations file (gpt-4o-mini) | 8 | 8 | ok |
| different cars in the file (gpt-4o-mini) | 8 | 8 | ok |
| confirmed but not written (gpt-4o-mini) | 0 | 0 | ok |
| still pending (gpt-4o-mini) | 0 | 0 | ok |

## Reading the numbers

- Without the language model the median chat turn takes 160-527 ms, depending on the step. A status question does the most work in one turn: it asks the admin service, stores the decision and calls the MCP tool.
- With gpt-4o-mini the median turn takes 1309-3536 ms, so nearly all of it is the wait for the model and the embeddings.
- The slowest turns are longer than the 12 s the client waits for one call (PARKING_MODEL_TIMEOUT), which usually means that a call got no answer in that time and was repeated.
