# Project journey and design notes

These notes explain the main design choices in the platform, what each choice costs, and what is not built yet. The history comes from `git log --all`.

---

## The problem

A typical retrieval-augmented generation (RAG) tool answers questions about documents that a user uploads. The user still has to find, download, and upload each filing first. This platform pairs PDF upload with a research agent that looks up a company's SEC filings and its Yahoo Finance market data.

---

## History from git

* **7d20ada, 2026-09-20.** The first commit. It already holds the AWS design: Amazon Bedrock with Claude 3 Haiku and Titan Embeddings v1, S3 upload, a Step Functions trigger, PostgreSQL with `pgvector` at `vector(1536)`, FastAPI with WebSockets, and the dashboard. No commit in the repository holds Azure code or configuration.
* **2026-10-11.** The GitHub Actions workflow (4c59394), the optional API key, the rate limits, and the non-root container user (b5e8788).
* **2026-10-12.** Google Gemini 2.5 Flash, which became the default provider (8512373), and the Yahoo Finance tool (0e5edc8).
* **2026-11-17 onward.** CI runs the offline pytest suite on every pull request (29fe252). Then a series of test-first fixes covers the agent loop, failed ingestion steps, `DATABASE_URL`, company resolution, chat routing, and the dashboard.

---

## Design choices and their trade-offs

### One PostgreSQL database for vectors and metrics

`document_embeddings` and `financial_metrics` live in the same PostgreSQL database. One SQL query in `backend/vectorstore/pgvector_store.py` filters chunks by company and year and orders them by cosine distance. There is one database to run and back up.

The cost is that the schema has no vector index yet, so every search scans every chunk. [bench] A dedicated vector database would ship an approximate-nearest-neighbour index. Planned, not built yet: an `ivfflat` index on `embedding`.

### Two LLM providers behind one factory

`get_llm_client()` in `backend/llm/__init__.py` returns a Gemini or a Bedrock client based on `LLM_PROVIDER`. Gemini 2.5 Flash is the default and can run on Gemini's free tier within its quotas. Bedrock runs Claude 3 Haiku (`anthropic.claude-3-haiku-20240307-v1:0`) and Titan Embeddings v1. An unknown `LLM_PROVIDER` stops the app at startup.

The two embedding models produce different vector spaces. If you switch providers, you must embed the stored chunks again. The column is fixed at `vector(1536)`. The Gemini client pads or cuts its output to 1536 values, and Titan v1 returns 1536 values. Titan v2 returns at most 1024 values, so it does not fit the column.

### A background task by default, with Step Functions as an opt-in hand-off

By default, `POST /api/upload` saves the PDF to local disk and runs the pipeline in a FastAPI background task inside the API process. The steps run in this order: parse, extract KPIs, chunk and embed, and save. The task state lives in the `ingestion_tasks` table, and progress goes to the dashboard over `/ws/ingestion/{task_id}`.

When `STEP_FUNCTIONS_STATE_MACHINE_ARN` is set, the upload goes to S3 instead, and the app starts an execution of that state machine. An external pipeline can report progress to `POST /api/tasks/{task_id}/events`.

The costs are these:

* The repository ships no state machine and no worker, so AWS mode needs a pipeline that you provide.
* In local mode, a long upload holds work inside an API worker.
* The container runs 2 Uvicorn workers, and each worker keeps its own `/ws/status` subscribers. A `/ws/status` client sees only the uploads that its worker handles. The dashboard uses the per-upload socket for that reason.

### The agent looks things up, and ingestion stays manual

The research agent has four tools: `lookup_company_ticker`, `fetch_sec_10k_filings`, `fetch_live_market_data`, and `query_processed_metrics`. On Bedrock it runs a Converse tool loop of up to 5 turns. On Gemini it uses the SDK's automatic function calling.

The SEC tool lists recent 10-K filings, 5 by default, with links. The agent does not download or ingest them. `download_filing_content` in `backend/tools/sec_edgar_tool.py` has no caller. As a result, stored KPIs for a company exist only after a user uploads its 10-K. Planned, not built yet: agent-driven filing ingestion and 10-Q support.

### KPI extraction reads the first 15,000 characters

`backend/rag/kpi_extractor.py` sends `document_text[:15000]` to the LLM and asks for one JSON object. This keeps each extraction to one bounded prompt. In a full 10-K, Item 1A, Item 7, and the financial statements can sit past that point, so extraction can miss them. The code rejects output that is not a JSON object and stores missing fields as NULL. No accuracy evaluation exists yet.

### Chunking by characters

`backend/rag/chunker.py` builds windows of 1,000 characters with 150 characters of overlap. It splits on paragraphs first and on sentences when a paragraph is too long. It does not detect tables or footnotes, so a chunk boundary can cut through one.

### Fallbacks for chat, not for ingestion

When the LLM is unavailable, the agent returns a template report of its tool results, and RAG chat returns an answer marked `llm_unavailable`. Both answers are labelled as degraded. Ingestion has no fallback. Without a working LLM key, an upload task ends as `failed`. Chat stays usable in tests and demos without a key, and the database never receives invented KPIs.

### Security defaults

* The API key is optional. When `API_KEY` is empty, the API is open in every environment. When it is set, protected routes accept the key in the `X-API-Key` header or the `?api_key=` query parameter.
* Rate limits allow 20 requests per minute on chat and 10 on upload. The other API routes use `RATE_LIMIT_PER_MINUTE`. Each worker keeps its counters in memory.
* CORS allows only the local dashboard origins by default. `ALLOWED_ORIGINS=*` allows every origin without credentials.
* The container runs as the system user `appuser`. The UID is not fixed.

### uv and Python 3.12

The Docker build and CI install dependencies with `uv` on Python 3.12, for install speed. [bench] The builds install `requirements.txt`, which uses `>=` ranges. `uv.lock` exists, but no build uses it, so two builds can resolve different versions.

### Offline tests

The tests use fake LLM clients (`tests/llm_fakes.py`) and stub the SEC and Yahoo Finance tools. The one live Yahoo Finance test runs only with `-m live`. Database tests need `TEST_DATABASE_URL`, and dashboard tests need Node.js. CI has no PostgreSQL, so the database tests skip there.

---

## Not built yet

* The Step Functions state machine and its worker.
* Agent-driven filing ingestion, and 10-Q support.
* A vector index on `document_embeddings`.
* Beta and moving averages in the Yahoo Finance tool.
* A multi-stage Docker build, a fixed numeric UID, and liveness and readiness probes.
* Builds pinned to `uv.lock`.
