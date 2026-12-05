# Project journey and design notes

These notes explain the main design choices in the platform, what each choice costs, and what is not built yet. The history comes from `git log --all`.

---

## The problem

A typical retrieval-augmented generation (RAG) tool answers questions about documents that a user uploads. The user still has to find, download, and upload each filing first. This platform pairs PDF upload with a research agent that looks up a company's SEC filings and its Yahoo Finance market data.

---

## History from git

* **7d20ada, 2026-09-20.** The first commit. It already holds S3 upload, a Step Functions trigger, PostgreSQL with `pgvector` at `vector(1536)`, FastAPI with WebSockets, and the dashboard. No commit in the repository holds Azure code or configuration.
* **2026-10-11.** The GitHub Actions workflow (4c59394), the optional API key, the rate limits, and the non-root container user (b5e8788).
* **2026-10-12.** Google Gemini 2.5 Flash (8512373) and the Yahoo Finance tool (0e5edc8).
* **2026-11-17 onward.** CI runs the offline pytest suite on every pull request (29fe252). Then a series of test-first fixes covers the agent loop, failed ingestion steps, `DATABASE_URL`, company resolution, chat routing, and the dashboard.

---

## Design choices and their trade-offs

### One PostgreSQL database for vectors and metrics

`document_embeddings` and `financial_metrics` live in the same PostgreSQL database. One SQL query in `backend/vectorstore/pgvector_store.py` filters chunks by company and year and orders them by cosine distance. There is one database to run and back up.

The cost is that the schema has no vector index yet, so every search scans every chunk. On a laptop with an Intel Core Ultra 9 185H (22 logical cores), measured at commit dd60290, a search took about 10 ms at 1,000 chunks and about 190 ms at 100,000 (see benchmarks/). A dedicated vector database would ship an approximate-nearest-neighbour index. Planned, not built yet: an `ivfflat` index on `embedding`.

### One LLM: Gemini 2.5 Flash

`backend/llm/gemini_client.py` calls Gemini 2.5 Flash for chat, the research agent, and KPI extraction. It calls `gemini-embedding-001` for embeddings. Gemini can run on its free tier within its quotas. The column is fixed at `vector(1536)`, so the client asks for 1536 values and pads or cuts the output to fit.

The cost is that no other LLM takes over when Gemini fails. Uploads fail, and chat falls back to the templates that the section on fallbacks describes.

### Local mode runs in the API process, and AWS mode runs in Lambda

By default, `POST /api/upload` saves the PDF to local disk and runs the pipeline in a FastAPI background task inside the API process. The steps run in this order: parse, extract KPIs, chunk and embed, and save. The task state lives in the `ingestion_tasks` table, and `/ws/ingestion/{task_id}` polls that table to send progress to the dashboard.

AWS mode is written but not yet deployed or run on a real AWS account. In this design, the app writes the task to a DynamoDB table and starts a Step Functions run. Step Functions runs parse, extract, embed, and save as four AWS Lambda steps from one worker image in Amazon ECR. After each step, Step Functions updates the task status in DynamoDB, and the app polls DynamoDB for progress. The save step writes extracted metrics to a DynamoDB `MetricsTable` and document chunks with compact binary `float32` embeddings to a DynamoDB `ChunksTable` (no RDS instance or VPC needed). The web app keeps running on your own machine, reads metrics and chunks directly from DynamoDB, and computes cosine similarity in Python. That eliminates hourly RDS, public IPv4, and gp2 storage costs at the trade-off of scanning matching chunks in Python rather than using a vector index.

The costs are these:

* In local mode, a long upload holds work inside an API worker.
* The container runs 2 Uvicorn workers, and each worker keeps its own `/ws/status` subscribers. A `/ws/status` client sees only the uploads that its worker handles. The dashboard uses the per-upload socket for that reason.

### The agent looks things up, and the search box ingests

The research agent has four tools: `lookup_company_ticker`, `fetch_sec_10k_filings`, `fetch_live_market_data`, and `query_processed_metrics`. It uses the Gemini SDK's automatic function calling.

The SEC tool lists recent 10-K filings, 5 by default, with links. The chat agent only lists them; it does not download or ingest them. The dashboard search box does: `POST /api/ingest/company` resolves the typed name, finds the newest 10-K, downloads its HTML and ingests it like an upload. If a metrics row already matches that company and the 10-K's year, or the fiscal year its stored text was saved under, it returns the stored figures without calling the LLM. It fetches only the newest 10-K; choosing a year, and 10-Q or 20-F filings, are not supported yet.

### KPI extraction reads the whole filing

`backend/rag/kpi_extractor.py` sends up to 600,000 characters of the document to the LLM in one prompt and asks for one JSON object. A full 10-K is about 200,000 characters (about 50,000 tokens), so the financial statements near the end are included. Earlier versions sent only the first 15,000 characters, which usually stopped before them. The prompt tells the model not to estimate: a figure the document does not state is stored as NULL. The code rejects output that is not a JSON object. No accuracy evaluation exists yet.

### Chunking by characters

`backend/rag/chunker.py` builds windows of 1,000 characters with 150 characters of overlap. It splits on paragraphs first and on sentences when a paragraph is too long. It does not detect tables or footnotes, so a chunk boundary can cut through one.

### Fallbacks for chat, not for ingestion

When Gemini fails, the agent answers with a template report of its tool results. RAG chat answers from a template of the selected company's metrics when the app has them, and otherwise it returns no answer. The template says whether the metrics come from a stored 10-K or from sample data. The dashboard labels a template answer "Template fallback (no LLM)" and marks it as degraded. Ingestion has no fallback. Without a working LLM key, an upload task ends as `failed`. Chat stays usable in tests and demos without a key, and the database never receives invented KPIs.

### Security defaults

* The API key is optional. When `API_KEY` is empty, the API is open in every environment. When it is set, protected routes accept the key in the `X-API-Key` header or the `?api_key=` query parameter.
* Rate limits allow 20 requests per minute on chat and 10 on upload. The other API routes use `RATE_LIMIT_PER_MINUTE`. Each worker keeps its counters in memory.
* CORS allows only the local dashboard origins by default. `ALLOWED_ORIGINS=*` allows every origin without credentials.
* The container runs as the system user `appuser`. The UID is not fixed.

### uv and Python 3.12

The Docker build and CI install dependencies with `uv` on Python 3.12. `pyproject.toml` allows Python 3.11 or newer. The builds install `requirements.txt`, which uses `>=` ranges. `uv.lock` exists, but no build uses it, so two builds can resolve different versions.

### Offline tests

The tests use fake LLM clients (`tests/llm_fakes.py`) and stub the SEC and Yahoo Finance tools. The one live Yahoo Finance test runs only with `-m live`. Database tests need `TEST_DATABASE_URL`, and dashboard tests need Node.js. CI has no PostgreSQL, so the database tests skip there.

---

## Written, not yet deployed

* AWS mode: S3 for uploads, Step Functions with four Lambda steps from one worker image in Amazon ECR, and three on-demand DynamoDB tables for task status, financial metrics, and document chunk embeddings (with Python cosine similarity). The CloudFormation template and `docs/aws-setup.md` exist; nothing has run on a real AWS account.
* CI builds the app and worker images and pushes them to ECR through a GitHub OIDC role, with no static AWS keys. The push runs only on main once `AWS_ROLE_ARN` is set.

## Not built yet

* Fetching a 10-K for a chosen year, or 10-Q and 20-F filings, from SEC EDGAR. The search box fetches only the newest 10-K.
* 10-Q filings in the agent's SEC search.
* A vector index on `document_embeddings`.
* Beta and moving averages in the Yahoo Finance tool.
* A fixed numeric UID.
* Builds pinned to `uv.lock`.
