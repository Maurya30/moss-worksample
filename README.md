# Moss Inference work sample

What I ran against Moss Inference on 2026-11-27, with the scripts and raw logs.
Everything was run from a laptop in Ontario on home Wi-Fi, on the free Developer plan,
with the Python SDK 1.26.0 and plain HTTPS calls. Total spend was $0.57 of the $10 credit.

## What is here

| File | What it does |
|---|---|
| `01_inference_latency.py` | Time to first token on `/v1/responses`, 240 streamed requests |
| `02_inference_behaviour.py` | Grounding accuracy, both caches, error shapes, rate limit, stream endings |
| `04_inference_followups.py` | Reply cache after an index update, the 32-index limit, empty input, idle index |
| `05_dharma.py` | Moss on my own app: 2,353 scripture verses, 20 questions, next to the app's live backend |
| `03_tasks.py` | 11 browser tasks with known answers, then validation, idempotency, limits, cancel, queue |
| `06_tasks_followups.py` | Which JSON Schema keywords `verification` actually checks |
| `hedge.py`, `07_hedge_benchmark.py` | A client that sends a backup request when the first is slow, and its benchmark |
| `voice/` | Talk to Krishna: a voice demo on the Dharma index |
| `logs/` | One JSON line per request or task, with request ids |
| `data/` | The made-up FAQ (16 facts a model cannot guess) and its questions |

To rerun: put `MOSS_PROJECT_ID` and `MOSS_PROJECT_KEY` in `.env`, then
`python3 00_setup_index.py` and the numbered scripts. Scripts 00, 04 and 05 need the Moss SDK
(Python 3.10+). The rest use only the standard library.

## Inference API

### Time to first token, `moss/fastlane-1`

40 streamed requests per row, unique prompts, `X-Moss-Cache: off`, one at a time.
Times start when the request is sent on an open connection.

| Mode | p50 | p90 | max |
|---|---|---|---|
| Plain, new connection each time | 139 ms | 264 ms | 343 ms |
| Grounded in a 16-document index | 190 ms | 299 ms | 1,565 ms |
| Index named, `X-Moss-Retrieve: off` | 158 ms | 224 ms | 294 ms |
| Plain, kept-alive connection | 134 ms | 212 ms | 273 ms |
| Grounded, kept-alive connection | 189 ms | 235 ms | 454 ms |

- The portal's Logs page reports first token p50 of about 54 ms plain and 90 ms grounded for the
  same requests, so roughly 85 to 100 ms of my number is the network path from Ontario.
- `X-Moss-Retrieve-Ms` was 12.8 ms at the median. Two searches were slow: 1,274 ms and 739 ms.
  Both were the first request ever sent to a newly created index. An index left idle for 30 minutes
  answered in 10 ms, and 400 later requests had no slow search at all (see Hedging below). So it is
  a one-time cold start per index, not a random tail.
- Opening a new TLS connection cost another 123 to 153 ms at the median, so keep-alive matters more
  than anything else a client can do.

### Grounding

16 questions whose answers exist only in the index.

| | Correct |
|---|---|
| With `X-Moss-Indexes` | 16 of 16 |
| Without | 0 of 16 (the scorer counted 1, a false match on the word "not") |

### Caches

- Reply cache: the second identical request reported `input_tokens: 0` and came back in 56 to 100 ms
  instead of 285 ms. `X-Moss-Cache: off` skipped it. Matches the docs.
- No response header says a reply came from the cache. The only signal is `input_tokens: 0`.
- A cache hit reported 9 output tokens for the same text the first call reported as 11.
- Prefix cache: a repeated 9,088-token prompt reported 8,800 cached tokens from the second call on.
- After I changed a document in the index, the cached reply was dropped. Good. But for 5 to 15
  seconds after `add_docs` had already returned, requests with the cache off still answered from
  the old document. The index write returns before inference sees it.

### Errors and limits against the docs

| Case | Docs | Got |
|---|---|---|
| Wrong key, malformed token | 401 | 401, clear messages |
| Unknown model, vendor name without a key | 400 | 400, the message says what to send instead |
| `previous_response_id`, unknown field | 400 `unsupported_parameter` | as documented |
| Prompt over 262,144 tokens | 400 `context_length_exceeded` | as documented, with the token count |
| Body over 4 MB | 413 | 413 with curl. Python's `http.client` gets a broken pipe, because the server answers and closes before reading the body |
| 33 names in `X-Moss-Indexes` | 400 | 200 when the 33 names are the same real index; 403 when they do not exist. I could not get a 400 |
| A misspelled index name | 403 only for "outside this project" | 403 "names an index outside this project", which reads like a permissions problem, not a typo |
| Empty `input` | not documented | 200, and the model replied "It's Friday, November 27, 2026. How can I assist you today?" with 87 input tokens. There is a hidden system prompt carrying the date, and it is billed |
| 40 requests at once | burst 10, then 429 with `Retry-After` | exactly 10 succeeded, 30 got 429 with `Retry-After: 1` |

Every response, including refusals, carried `X-Moss-Request-Id`.

## Moss on a real app (Dharma)

Dharma is my iOS scripture app. Its guide does RAG as pgvector search, top 2 verses into the
system prompt, then Claude Haiku, on a Vercel backend. I put the same 2,353 verses in a Moss index
(25 s to create) and asked 20 questions a user would ask.

| Path | First token p50 | p90 |
|---|---|---|
| `moss/fastlane-1` + Moss index | 217 ms | 322 ms |
| `anthropic/claude-haiku-5.5` through Moss + Moss index | 495 ms | 876 ms |
| Dharma's production `/chat` | 1,183 ms | 1,550 ms |
| Moss search alone, index loaded locally by the SDK | 8.1 ms | 13.8 ms |

- This is not a like-for-like comparison. Dharma's backend also classifies the message, uses a longer
  persona prompt, calls a separate embedding API and runs on serverless functions.
- Retrieval looked right by eye: "attached to outcomes" returned Gita 2.47 first, "angry at my
  brother" returned 2.63, "mind as friend or enemy" returned 6.6. Both models cited the verse they used.
- Grounded requests added about 450 to 500 input tokens. I found no way to set how many hits the
  header-based search adds. Dharma caps this at 2 verses and 150 words, and I would want that control.
- The first local query after `load_index` returned its hits with a score of 0.0. Later queries had
  real scores.

## What I built with it

### Talk to Krishna (`voice/`)

A voice version of Dharma's guide. You ask a question out loud, and the answer is spoken back from
the 2,353 verses, with a timeline under each answer showing search time, time to first word and
when the voice started.

- `python3 voice/server.py`, then open http://localhost:8787 in Chrome.
- The browser does speech-to-text and text-to-speech. The server keeps the key off the page and
  streams from Moss with `X-Moss-Indexes: dharma-verses`.
- The voice starts on the first finished sentence, not at the end of the reply, so the wait a person
  hears is close to the first-word time. Tapping the mic while it speaks cuts it off and closes the
  stream, which stops the model.
- The server keeps warm TLS connections and refills them when the mic opens, because a new
  connection cost more than the model did in the latency runs.
- Typed questions measured in the page: search 9 to 12 ms, first word 172 to 292 ms.
- It is a separate page. It does not change the Dharma app or its backend.

### Hedging (`hedge.py`)

Before I knew the slow searches were cold starts, I wrote a client that sends the same request on a
second warm connection if no text has arrived after 350 ms, and uses whichever answers first.
I then ran 200 plain and 200 hedged requests, alternating, grounded in the Dharma index.

| Arm | p50 | p90 | p99 | max | Over 500 ms | Backups sent |
|---|---|---|---|---|---|---|
| Plain | 180 ms | 248 ms | 308 ms | 434 ms | 0 | 0 |
| Hedged | 182 ms | 232 ms | 267 ms | 338 ms | 0 | 0 |

No request in either arm was slow enough to trigger a backup, so this run shows no benefit from
hedging and I am not claiming one. What it does show is a steady first token: 400 grounded requests
with a worst case of 434 ms from Ontario. The voice demo keeps the hedge on as insurance, and the
fix for the cold start is simpler: send one throwaway grounded request after creating an index.

## Tasks API

### Suite: 11 browser tasks on public practice sites, `moss-fast`, each with an `output_schema`

| Task | Result | Time | Cost |
|---|---|---|---|
| Read one heading | correct | 40 s | $0.008 |
| Find a book's price | correct | 16 s | $0.005 |
| Count books in a category | correct | 20 s | $0.005 |
| Go to page 2, first author | correct | 23 s | $0.006 |
| JavaScript-rendered page | correct | 13 s | $0.004 |
| Cheapest book in a category | correct | 23 s | $0.006 |
| Log in on a practice site | correct | 16 s | $0.005 |
| Fill and submit a form | correct | 29 s | $0.006 |
| Infinite scroll, count 100 quotes | correct | 23 s | $0.006 |
| A book that does not exist | correct, said `found: false` | 46 s | $0.011 |
| Sum the prices of all 1,000 books, 60 s limit | correct (35,070.35), finished at 61 s | 61 s | $0.012 |

10 of 10 answers that could be checked were right, and it did not make up a price for the missing book.

### Where it broke

1. **`verification.passed` is true for answers that break the schema.** With the true price 51.77:

   | Schema for `price_gbp` | Output | `verification.passed` |
   |---|---|---|
   | `number`, `maximum: 10` | 51.77 | true (ran twice) |
   | `number`, `multipleOf: 5` | 51.77 | true |
   | `string`, `pattern: "^FREE$"` | "£51.77" | true |
   | `number`, `enum: [1, 2, 3]` | 51.77 | false, with a clear problem message |

   Types and `enum` are checked. `maximum`, `multipleOf` and `pattern` are not. The docs tell you to
   check `verification.passed` before using the output, so this one can pass bad data downstream.
2. **No files.** `GET /tasks/{id}/files` returned an empty list for a completed task and for a
   cancelled one. The docs say a finished task keeps its screenshots.
3. **I could not reach the queue limit.** 26 tasks created in a row all went straight to `running`,
   so the documented 429 at 20 queued never appeared. The plan page lists 1 concurrent session for
   my plan, and I do not know how that relates to 26 browsers running at once.
4. **I could not trigger `time_limit`.** The hardest task I wrote finished correctly in 61 s
   against a 60 s limit.
5. **The error for an unknown model lists tiers the docs do not mention**: `moss-balanced-handoff`
   and `moss-fast-beta`.

### What matched the docs

- 15 of 15 bad requests returned 400 with a message naming the field and the allowed range.
- Idempotency: same key and body returned the same task with `Idempotent-Replayed: true`; another
  body returned 422; five creates at the same instant with one key made one task.
- Cost cap of $0.01: failed with `budget_exceeded` at $0.010083 of model spend.
- Cancel: a running task returned `cancel_requested: true` and was `cancelled` 4 s later.
- Files before the task ended: 409 `task_not_finished`.

## Things I did not test

Vendor models other than Claude Haiku, bring-your-own-key, tool calling, MCP servers, the
`moss_search` tool, `moss-balanced` and `moss-advanced` task models, tasks longer than a minute,
and anything at a volume above a few hundred requests.
