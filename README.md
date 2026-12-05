# AI-Powered Investor Intelligence Platform

[![CI](https://github.com/Aksh9203/AI-Powered-Investor-Intelligence-Platform/actions/workflows/deploy.yml/badge.svg?branch=main)](https://github.com/Aksh9203/AI-Powered-Investor-Intelligence-Platform/actions/workflows/deploy.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

<!-- <img width="1906" height="945" alt="RAGproject" src="https://github.com/user-attachments/assets/5024af81-e07e-47ed-a4ab-a40c439522f2" /> -->

A financial document intelligence and research platform. Its only LLM is **Google Gemini 2.5 Flash**, which can run on Gemini's free tier within its quotas. It extracts structured metrics from 10-K annual reports and other corporate documents, shows them in dashboard charts, and has a chat that answers from retrieved filing text, stored metrics, or Yahoo Finance market data and says when it could not. You can upload a PDF, or type a company name or ticker in the dashboard search box to fetch and ingest that company's newest 10-K from SEC EDGAR. 10-Q quarterly filings can be uploaded. Planned, not built yet: fetching 10-Q or 20-F filings, or a 10-K for a chosen year, from SEC EDGAR.

To run it on your own machine, go to the [Quickstart](#quickstart--setup-guide-local-no-aws).

---

## Architecture overview

In local mode, an upload request returned in about 10 ms in the benchmark (measured at commit dd60290, see benchmarks/), and processing continues in the background. Progress reaches the dashboard over a WebSocket.

```
                           +-------------------------------------------------+
                           |                 User / Analyst                  |
                           +-------------------------------------------------+
                                      |                            |
                              (Manual PDF Upload)           (Agentic Inquiry)
                                      |                            |
                                      v                            v
                           +-------------------------------------------------+
                           |       FastAPI Gateway (backend/app.py)          |
                           |  - Tier 3 Security: API Key (X-API-Key) Header  |
                           |  - Rate Limiting on API Routes (slowapi)        |
                           |  - CORS Allow List (ALLOWED_ORIGINS)            |
                           +-------------------------------------------------+
                             /               |                           \
                            /                |                            \
                           v                 v                             v
           +------------------+   +--------------------+     +---------------------+
           | Upload Router    |   | Real-time WebSocket|     | Dual-Mode Chat &    |
           | (/api/upload)    |   | (/ws/ingestion)    |     | Research Agent      |
           +------------------+   +--------------------+     +---------------------+
                     |                       ^                         |
                     v                       |                         v
             +---------------+               |             +----------------------------------+
             | Local Disk    |               |             |  Autonomous Research Agent       |
             | data/raw_pdfs |               |             |  (Gemini 2.5 Flash with          |
             +---------------+               |             |   4-Tool Loop)                   |
                     |                       |             +----------------------------------+
                     v                       |                   /      |        |        \
             +----------------------+        |                  /       |        |         \
             | Background Task in   |--------+                 v        v        v          v
             | the API Process      | (Progress Streaming) [Ticker]  [SEC]   [Yahoo]    [Metrics]
             +----------------------+                      Tool      EDGAR   Finance    Database
               |                                           (CIK)     (10-Ks) (Market)   (KPIs)
               v
     +---------+     +-------------+     +--------------+
     | PyMuPDF |     | LLM Extract |     | Embeddings   |
     | Parser  | --> | (Gemini 2.5 | --> | (gemini-     |
     |         |     |  Flash)     |     |  embedding-  |
     |         |     |             |     |  001)        |
     +---------+     +-------------+     +--------------+
                                                |
                        +-----------------------+
                        |
                        v
      +-------------------------------------------------------------------------+
      |           PostgreSQL with pgvector (Single Unified Instance)            |
      |  +--------------------------------+  +-------------------------------+  |
      |  | document_embeddings (pgvector) |  | financial_metrics (SQL/JSONB) |  |
      |  |  - Cosine Distance Search (<=>)|  |  - Revenue, Net Income        |  |
      |  |  - Fixed 1536-dim Vectors      |  |  - Operating Cash Flow        |  |
      |  |  - Metadata Filter (Company/Yr)|  |  - Total Assets, Liabilities  |  |
      |  |                                |  |  - Risks & Growth Drivers     |  |
      |  +--------------------------------+  +-------------------------------+  |
      +-------------------------------------------------------------------------+
```

The diagram shows local mode, which needs no AWS account. The web app runs on your own machine in both modes. The project has no hosted deployment.

AWS mode turns on when `STEP_FUNCTIONS_STATE_MACHINE_ARN` is set (together with `DYNAMODB_TASKS_TABLE`, `DYNAMODB_METRICS_TABLE`, and `DYNAMODB_CHUNKS_TABLE`). Its code is in the repository but has not been deployed or run on a real AWS account: the four Lambda step handlers and their worker image (`backend/worker/`, `docker build --target worker .`), the state machine (`infra/statemachine.asl.json`), and the CloudFormation template (`infra/template.yaml`). Tests run the handlers with fakes for S3 and Gemini against local PostgreSQL and stubbed DynamoDB clients, and run the state machine in AWS Step Functions Local with mocked steps. This diagram shows the design:

```
Web app on your machine
  |
  +-- uploads the PDF -------------> Amazon S3
  +-- writes the task (queued) ----> DynamoDB table (TasksTable)
  +-- starts a run ----------------> AWS Step Functions
  |                                      |
  |                                      v
  |                        Parse -> Extract -> Embed -> Save
  |                        Each step is an AWS Lambda function from one
  |                        worker image in Amazon ECR. After each step,
  |                        Step Functions updates the task in DynamoDB.
  |                        Save writes metrics and binary float32 chunks
  |                        to DynamoDB (no VPC or RDS required).
  |
  +-- polls DynamoDB for the task status
  +-- reads metrics and chunks from DynamoDB (cosine similarity in Python)
```

Step Functions retries Gemini rate-limit errors with backoff. If a step still fails, Step Functions marks the task `failed`.

`infra/template.yaml` is the CloudFormation template for these AWS resources, and [docs/aws-setup.md](docs/aws-setup.md) walks through deploying it into your own account, starting with the bucket and ECR repository that you create first. No `cfn-lint` run of the template is recorded, CI does not run `cfn-lint`, and the template has not been deployed or tested on a real AWS account.

---

## Dual-ingestion & 360° market intelligence pipeline

Standard Retrieval-Augmented Generation (RAG) applications force users to manually source, download, clean, and upload heavy financial PDFs. This platform goes beyond passive RAG with two ways in. You can upload a PDF, or you can type a company name or ticker in the dashboard search box. The search box calls `POST /api/ingest/company` (see [API endpoints](#api-endpoints)). It finds the company's newest 10-K on SEC EDGAR, downloads its HTML, and ingests it like an upload. If a metrics row already matches the company and either the year of the 10-K's report date or the fiscal year this 10-K's text was saved under, the dashboard shows the stored figures instead and nothing is downloaded. The second match covers companies, often retailers, that name a fiscal year by the year it starts. The first match can also be met by another document for that year, such as an uploaded 10-Q, and then the 10-K is not fetched. A company with no 10-K, such as a foreign company that files a 20-F, gets an error that says so. The chat also has a research agent that looks up filing links and Yahoo Finance market data. The agent does not ingest anything.

### 1. Autonomous agentic retrieval (public companies)
* When an analyst queries a public firm, for example *"Give me an investment report on Apple"* or *"Compare Tesla's 10-K profit margins with its current valuation"*, the platform starts an **Autonomous Research Agent**.
* The agent runs on **Google Gemini 2.5 Flash** and calls these tools:
  * **Ticker & CIK Resolution:** [`ticker_tool.py`](backend/tools/ticker_tool.py) translates a ticker, a common company name, or a legal company name into its official 10-digit zero-padded SEC Central Index Key (CIK).
  * **SEC EDGAR Filing Lookup:** [`sec_edgar_tool.py`](backend/tools/sec_edgar_tool.py) queries the official SEC Submissions API with the `User-Agent` from `SEC_EDGAR_USER_AGENT`. It lists recent 10-K filings, 5 by default, with filing dates, accession numbers, and links.
  * **Live Market Valuation:** [`yahoo_finance_tool.py`](backend/tools/yahoo_finance_tool.py) fetches the latest Yahoo Finance quote, which may be delayed. It returns market cap, current price, 52-week high/low, trailing and forward P/E, and the Wall Street analyst target price and consensus. Planned, not built yet: beta and 50-day and 200-day moving averages.
  * **Automated Filing Synthesis:** The dashboard search box ingests a company's newest 10-K (see above). Planned, not built yet: the chat agent sending the filings it finds through the ingestion pipeline. Today the agent only links to filings.

### 2. Manual intake (proprietary & private corporate data)
* For confidential investment memos, M&A pitch books, private equity portfolio audits, or internal earnings releases, analysts can upload raw PDF documents directly through the dashboard or the API. Uploads accept PDF files up to 50 MB. The KPI extraction prompt asks for figures from a 10-K or 10-Q, and it reads up to the first 600,000 characters of the document.
* Google's [Gemini API terms](https://ai.google.dev/gemini-api/terms) say that Google may use content sent to the free (unpaid) tier to improve its products, that human reviewers may read it, and that you should not send confidential information to it. Use a paid Gemini API key for confidential documents.
* In local mode, documents are saved to local disk under `data/raw_pdfs` and processed in a background task. In AWS mode, documents are saved to **Amazon S3** and processed by four Lambda steps that Step Functions runs. That code is not yet deployed or run on a real AWS account.

---

## Core system architecture & service providers

Local mode needs no AWS account. The AWS mode column describes code and a template that have not been deployed or run on a real AWS account:

| Component | Local Mode | AWS Mode (not yet deployed) | Role & Architectural Rationale |
| :--- | :--- | :--- | :--- |
| **Generative LLM** | **Google Gemini 2.5 Flash** (`gemini-2.5-flash`) | **Google Gemini 2.5 Flash** (same) | Drives the Autonomous Research Agent's tool calling loop, extracts structured financial metrics from up to the first 600,000 characters of each document, and powers the financial analyst assistant. Gemini 2.5 Flash can run on the Google AI Studio free tier, within its quotas. |
| **Vector Embeddings** | **Google** (`gemini-embedding-001`) | **Google** (`gemini-embedding-001`, same) | Generates a 1536-dimension embedding for every document chunk. Gemini output is padded or cut to 1536 values. Search is an exact scan with no index. On a laptop with an Intel Core Ultra 9 185H (22 logical cores), at commit dd60290, it took about 10 ms at 1,000 chunks and about 190 ms at 100,000 (see benchmarks/). |
| **Market Data** | **Yahoo Finance** (`yfinance`) | **Yahoo Finance** (`yfinance`) | Latest market price, which may be delayed, valuation multiples (P/E), 52-week ranges, and Wall Street analyst recommendations. `yfinance` is an unofficial client and needs no API subscription. |
| **Regulatory Filings** | **SEC EDGAR Submissions API** | **SEC EDGAR Submissions API** | Free, official source of 10-K annual reports. The agent lists filing links, and the dashboard search box downloads the newest 10-K as HTML. Requests send the `User-Agent` from `SEC_EDGAR_USER_AGENT`. Planned, not built yet: 10-Q filings in the agent's SEC search. |
| **Object Storage** | Local disk (`data/raw_pdfs`) | **Amazon S3** | Stores the raw uploaded PDFs and the 10-K HTML files that the search box downloads. Today AWS mode writes them to `raw_reports/{id}/{file}` in S3. The Lambda step handlers pass the parsed text, KPIs and embeddings to each other through S3 under `work/{task_id}/`, untested on real AWS. Planned, not built yet: an immutable bucket setting. |
| **Workflow Orchestration** | Background task in the API process | **AWS Step Functions** with **AWS Lambda** steps | Local mode runs the ingestion steps in this order: parse the PDF, extract KPIs with the LLM, chunk and embed the text, and save to the database. The four Lambda handlers (parse, extract, embed, save) and their worker image (the dockerfile's `worker` stage) exist, untested on real AWS. They raise `GeminiRateLimited` on a Gemini 429. The state machine (`infra/statemachine.asl.json`) runs them from **Amazon ECR** and retries `GeminiRateLimited` with backoff; it is tested only in AWS Step Functions Local. |
| **Task Status** | PostgreSQL table `ingestion_tasks` | **Amazon DynamoDB** table named by `DYNAMODB_TASKS_TABLE` | Holds the status and progress of each ingestion task, from an upload or a search. A read reports an unfinished task as failed, on the assumption that its worker died, when it has had no update for 2 hours in AWS mode or 5 minutes in local mode. A local run touches its task every minute while it works, for up to 2 hours, so after a restart its task shows as failed within 5 minutes. A local task still queued for a free thread keeps the 2-hour limit. A late update from a slow worker still lands. When a status poll gets a 5xx or network error, the dashboard retries 4 times, after 3, 6, 12 and 24 seconds, before it gives up. A 4xx stops it at once. `GET /api/tasks/{task_id}` reads it, and `/ws/ingestion/{task_id}` polls it. In AWS mode the app writes the task to DynamoDB before it uploads the PDF, then stores the Step Functions execution ARN and the S3 key on the task. It reads the task with strongly consistent reads, and each task expires 30 days after it is created through the `expires_at` TTL attribute. AWS mode does not start without `DYNAMODB_TASKS_TABLE`, `DYNAMODB_METRICS_TABLE`, and `DYNAMODB_CHUNKS_TABLE`. The template creates all three tables, and the state machine updates the task table after each step. The DynamoDB code is tested only against stubbed AWS clients and stays untested against a real AWS account until the stack is deployed. |
| **Metrics & Vector Storage** | **PostgreSQL** with `pgvector` | **Amazon DynamoDB** (`DYNAMODB_METRICS_TABLE` + `DYNAMODB_CHUNKS_TABLE`, `PAY_PER_REQUEST`) | Local mode consolidates relational financial time-series metrics (`NUMERIC`, `VARCHAR`) and high-dimensional vector embeddings into a single PostgreSQL database (no vector index yet, so every search scans every chunk). AWS mode replaces RDS with two on-demand DynamoDB tables to avoid hourly RDS, IPv4, and gp2 storage bills: `MetricsTable` stores the latest KPIs per `(company, year)`, and `ChunksTable` stores document chunks with compact binary `float32` embeddings (6 KB per 1536-dim vector). Because DynamoDB has no native vector index, AWS-mode similarity search scans matching chunks and computes cosine distance in Python—fast and practically free for dozens of filings, but not designed for hundreds of thousands of chunks. Tested only against stubbed DynamoDB clients until the stack is deployed. |
| **Security & Cost Protection** | `slowapi` + `X-API-Key` | `slowapi` + `X-API-Key` (same) | Limits how fast one client address can call the API: 20 requests per minute for chat, 10 for upload and for company search, and `RATE_LIMIT_PER_MINUTE` for the other API routes. Checks an API key when `API_KEY` is set. |
| **Real-Time Messaging** | **FastAPI WebSockets** | **FastAPI WebSockets** | Sends the progress of each upload to the dashboard. `/ws/ingestion/{task_id}` checks the task status once a second and sends each change. |
| **Application Layer** | **FastAPI** (Python 3.12, `uv`) | **FastAPI** on your machine (same) | Asynchronous REST & WebSocket gateway serving the dashboard, file uploads, agent routing, and health checks. The container runs 2 Uvicorn workers. The web app runs on your own machine in both modes. |

---

## Autonomous agent & tool-calling pipeline

The autonomous research agent calls tools to answer a research question. It uses the Gemini SDK's automatic function calling. The tests run the real `google-genai` client against scripted HTTP replies (`tests/llm_fakes.py`), so the SDK's function-calling loop runs offline. No test calls the real Gemini API:

```
                      +-------------------------------------------------+
                      |              User Research Inquiry              |
                      |   ("Give me an investment dossier on Apple and  |
                      |    compare its 10-K margins to live valuation") |
                      +-------------------------------------------------+
                                              |
                                              v
                      +-------------------------------------------------+
                      |           Autonomous Tool Calling Loop          |
                      |               (Gemini 2.5 Flash)                |
                      +-------------------------------------------------+
                                /         |           |         \
                               /          |           |          \
                              v           v           v           v
                     [lookup_ticker] [fetch_sec]  [fetch_market] [query_metrics]
                            |             |           |             |
                            v             v           v             v
                     Resolves CIK   Lists Recent  Live Quote,   Reads historical
                     & Official     10-K Filings  P/E Ratio,    KPIs from
                     Ticker Symbol  & Links       Analyst Target PostgreSQL
                                \         |           |         /
                                 \        |           |        /
                                  v       v           v       v
                      +-------------------------------------------------+
                      |         Context Aggregation & Reasoning         |
                      +-------------------------------------------------+
                                              |
                                              v
                      +-------------------------------------------------+
                      |         Comprehensive Research Dossier          |
                      |  - Live Market Cap, P/E & Analyst Consensus     |
                      |  - Stored KPIs from Ingested 10-Ks              |
                      |  - Stored Risks & Growth Drivers                |
                      |  - Direct SEC EDGAR Accession Links             |
                      +-------------------------------------------------+
```

The dossier includes stored KPIs, risks, and growth drivers only after that company's 10-K has been ingested, by upload or by the search box. Planned, not built yet: margin calculations in the dossier.

### Registered tools
1. **`lookup_company_ticker`**: Looks up a company name or ticker in an alias table and in the SEC `company_tickers.json` list. It resolves tickers, such as `NVDA`, and zero-padded 10-digit CIK numbers, such as `0001045810`.
2. **`fetch_sec_10k_filings`**: Sends HTTP requests with the `User-Agent` from `SEC_EDGAR_USER_AGENT` to retrieve historical filing metadata, filing dates, accession codes, and direct links to primary filing documents.
3. **`fetch_live_market_data`**: Fetches the latest Yahoo Finance quote, which may be delayed. It returns the current stock price, 52-week range, market capitalization, trailing and forward P/E, and the Wall Street analyst target and consensus. Planned, not built yet: regular market high and low, beta, and 50-day and 200-day moving averages.
4. **`query_processed_metrics`**: Reads previously extracted financial metrics for a company from the relational database.

*Fault-Tolerant Deterministic Fallback:* If Gemini fails, for example because the API key is missing or a quota runs out, the agent answers with a template report of its tool results. The dashboard labels that answer "Template fallback (no LLM)" and marks it as degraded. The template recognizes only a short list of large companies.

---

## Unified database schema

The platform consolidates unstructured semantic vectors and structured financial statement metrics inside PostgreSQL:

### 1. Vector store (`document_embeddings`)
Cosine similarity search across corporate filings. Every vector has 1536 dimensions, and Gemini output is padded or cut to fit. `backend/database/create_table.py` creates this table:

```sql
CREATE TABLE document_embeddings (
    id SERIAL PRIMARY KEY,
    document_name VARCHAR(255),
    chunk_text TEXT,
    chunk_metadata JSONB,
    embedding vector(1536),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

Planned, not built yet: this `ivfflat` cosine index. Today every search is a sequential scan, and benchmarks/ records its timings.

```sql
CREATE INDEX idx_document_embeddings_vector 
ON document_embeddings USING ivfflat (embedding vector_cosine_ops)
WITH (lists = 100);
```

### 2. Structured financial storage (`financial_metrics`)
Normalized balance sheet, income statement, and strategic disclosure metrics:

```sql
CREATE TABLE financial_metrics (
    id SERIAL PRIMARY KEY,
    company VARCHAR(100),
    year VARCHAR(10),
    revenue NUMERIC,
    net_income NUMERIC,
    operating_income NUMERIC,
    cash_flow NUMERIC,
    total_assets NUMERIC,
    total_liabilities NUMERIC,
    risk_factors JSONB,
    growth_drivers JSONB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

Ingesting the same file again (same file name, company and fiscal year) replaces its stored text chunks, so a repeat upload or search does not add duplicates. A different document for the same year, such as a 10-Q, keeps its own chunks. Each ingest adds a metrics row, and reads use the newest row for each company and year.

---

## API endpoints

"Key" means the route checks `API_KEY` when it is set. "Limit" is the per-client-address rate limit.

| Route | What it does | Key | Limit |
| :--- | :--- | :--- | :--- |
| `GET /` | The dashboard page. It loads its data from `/api/metrics`. | no | none |
| `GET /health` | Returns HTTP 200 and a `database_connected` flag. | no | none |
| `GET /api/metrics` | Newest metrics row for each company and year, or the sample rows. | yes | `RATE_LIMIT_PER_MINUTE` |
| `POST /api/upload` | Multipart upload of one `.pdf` file, up to 50 MB (larger files get HTTP 413). A request whose `Content-Length` is over the limit by more than 1 MB is refused before its body is read. Starts an ingestion task. | yes | 10/minute |
| `POST /api/ingest/company` | Fetches a company's newest 10-K from SEC EDGAR and starts an ingestion task. | yes | 10/minute |
| `GET /api/tasks/{task_id}` | Status and progress of one ingestion task. | yes | none |
| `POST /api/chat`, `POST /chat` | Chat and the research agent. | yes | 20/minute |
| `WS /ws/ingestion/{task_id}` | Sends each status change of one task. | yes | none |
| `WS /ws/status` | Sends status changes of the uploads that this worker process handles. | yes | none |

### `POST /api/ingest/company`

Request body: `{"company": "Nvidia"}`. The value can be a company name or a ticker, 1 to 100 characters after trimming.

The route resolves the name with the SEC ticker list, reads the company's filing list from SEC EDGAR, and takes the newest 10-K. Its year is the year of the filing's report date, the end of the fiscal period it covers.

* **200, already stored:** `{"status": "exists", "company": "...", "year": 2024}`. A metrics row for the company matches the 10-K's report-date year or the fiscal year its stored text was saved under, so nothing is downloaded and Gemini is not called. `year` is the stored fiscal year, which can differ from the year of the report date.
* **200, started:** `{"status": "started", "company": "...", "year": 2024, "task_id": "...", "mode": "local", "file_name": "NVDA_2024_10k.htm", "s3_uri": "...", "websocket_url": "/ws/ingestion/...", "message": "..."}`. The 10-K HTML was downloaded and is ingested like an upload. Follow progress on `websocket_url` or `GET /api/tasks/{task_id}`.
* **400:** the value is blank or longer than 100 characters.
* **404:** no US-listed company matches, or the company has no 10-K on SEC EDGAR. The second message says that foreign companies file a 20-F, which the app cannot read yet.
* **502:** SEC EDGAR is unavailable, the 10-K download failed, or in AWS mode the S3 upload or Step Functions start failed.
* **503:** the task store is unreachable, so the task cannot be recorded.
* **401** without a valid key when `API_KEY` is set, and **429** over the limit.

---

## Security, cost protection & governance (Tier 3)

Because LLM API endpoints can incur heavy compute costs if abused, the application has an optional API key, rate limits, and a configurable CORS allow list:

### 1. API key authentication (`X-API-Key`)
* The key is optional and off by default. If `API_KEY` is empty, the API runs open in every environment, not only in development.
* When `API_KEY` is set, every route that returns filing data or starts work needs the key: `/api/chat`, `/chat`, `/api/upload`, `/api/ingest/company`, `/api/metrics`, `/api/tasks/{task_id}`, `/ws/ingestion/{task_id}` and `/ws/status`. HTTP routes accept it in the `X-API-Key` header or the `?api_key=` query parameter. Browsers cannot set headers on a WebSocket, so the dashboard sends it to the sockets as `?api_key=`. A key in a URL can end up in server access logs and browser history.
* `/`, `/health` and static files need no key. The dashboard page reads the key from `?api_key=` in its own URL, or from `localStorage` key `api_key`, and remembers a key from the URL in `localStorage`.

### 2. Denial-of-wallet rate limiting (`slowapi`)
* Limits how fast one client address can call the API. Each worker process keeps its own counters in memory.
* **Chat Route:** Capped at `20 requests/minute` per IP address.
* **Ingestion Routes:** `/api/upload` and `/api/ingest/company` are each capped at `10 requests/minute` per IP address.
* **Other API Routes:** Capped at `RATE_LIMIT_PER_MINUTE` per IP address, `30/minute` by default. `/health`, `/`, `/api/tasks/{task_id}`, static files and the WebSockets have no limit. The dashboard polls `/api/tasks/{task_id}` every 1.5 seconds when its WebSocket drops.
* Over a limit, the API returns HTTP 429 with a JSON error message, such as `{"error":"Rate limit exceeded: 20 per 1 minute"}`.

### 3. Production CORS whitelisting
* By default, CORS allows only the local dashboard origins. If you set `ALLOWED_ORIGINS` to `*`, or leave it empty, the API allows every origin but does not allow credentials.
* Set the allowed domains with `ALLOWED_ORIGINS` in `.env`, for example `https://investor.yourdomain.com,http://localhost:8000`.

---

## Container hardening & runtime optimization (Tier 4)

The production Docker container has these settings:

* **Non-Root Execution:** The container creates the system user `appuser`, with its own group `appuser`, so the service never runs as root. Planned, not built yet: a fixed numeric UID and a CIS Docker Benchmark scan.
* **Multi-Worker Concurrency:** Runs Uvicorn with `--workers 2`. In the benchmark at commit dd60290, before the app applied `RATE_LIMIT_PER_MINUTE` to `/api/metrics` (today's default of 30 per minute per client would cap this load), two Uvicorn workers roughly doubled throughput on /health and /api/metrics at 10 concurrent clients (see benchmarks/). At 1 client, one and two workers measure the same. Each worker keeps its own `/ws/status` subscribers, so `/ws/status` reports only the uploads that its worker handles. The dashboard uses `/ws/ingestion/{task_id}` for each upload instead.
* **Logging & Sentry APM:** `backend/app.py` configures timestamped plain-text logs and initializes Sentry when `SENTRY_DSN` is set.

---

## CI pipeline (Tier 2)

[`.github/workflows/deploy.yml`](.github/workflows/deploy.yml) defines continuous integration. It runs the tests and builds both images on every pull request, whatever its base branch, and on every push to `main`. On a push to `main` it also pushes both images to Amazon ECR, but only when the `AWS_ROLE_ARN` secret is set. Nothing deploys the images or the AWS stack.

```
Pull request (any base branch) or push to main
          |
          +--> Run Automated Tests (python -m pytest -q)
          |      - Unit tests for ticker resolution (the SEC tool is stubbed)
          |      - Yahoo Finance tool is stubbed. Its live test runs only with -m live
          |      - API Integration & Security header tests
          |
          +--> Build Docker Images (runs at the same time as the tests)
                 - Builds the non-root app image (the dockerfile's default last stage)
                 - Builds the Lambda worker image (the dockerfile's worker stage, linux/amd64)
          |
          v  (after both jobs pass)
AWS ECR Push (push to main only)
  - Assumes the GitHub OIDC role from the AWS_ROLE_ARN secret, with no static keys
  - Pushes investor-intelligence:app-<sha> and :worker-<sha> to Amazon ECR
  - Skips with a notice when AWS_ROLE_ARN is not set (not run on AWS yet)
```

---

## Key features & capabilities

* **Gemini 2.5 Flash LLM:** Chat, the research agent, and KPI extraction use Google Gemini 2.5 Flash, which can run on Gemini's free tier. When Gemini fails, chat answers from a template where it has the data, and the dashboard labels that answer "Template fallback (no LLM)".
* **360° Equity Analysis:** Combines figures extracted from 10-Ks, uploaded as PDFs or fetched by the search box, and links to recent SEC EDGAR 10-K filings with Yahoo Finance stock quotes, valuation multiples, and Wall Street analyst targets. Planned, not built yet: audited figures read directly from SEC EDGAR.
* **Multi-Year Trend Analysis:** Compare revenue, profit margins, debt ratios, and operating cash flow across multi-year reporting cycles.
* **Semantic Document Search:** Search stored filings with natural language queries. Search uses vector embeddings, so it needs a Gemini API key.
* **Chat modes:** The dashboard chat starts in Auto mode. `/api/chat` then picks by keywords: questions that mention filings or comparisons, or name two companies, go to the research agent, and the rest are answered from the selected company's stored filing text (RAG), or from its stored metrics when no text matches. Click the mode badge to force Agent or RAG.
* **Grounded RAG Q&A:** Ask financial questions. Each RAG answer from `/api/chat` includes the company, filing year, and chunk index of each source chunk. Planned, not built yet: showing these sources in the dashboard.
* **Automated Risk & Growth Extraction:** The LLM extracts risk factors and growth drivers from up to the first 600,000 characters of each document. Planned, not built yet: finding Item 1A (Risk Factors) and Item 7 (MD&A) in the full filing.
* **Executive Financial Dashboard:** A web interface with dynamic metric cards, comparative financial charts, and interactive document ingestion monitoring.
* **Real-Time Processing Feeds:** Live status updates during document parsing and ingestion over WebSockets.
* **Security:** An optional API key (off by default), per-IP rate limits kept in each worker's memory, and a CORS allow list.

---

## Repository structure

The tree shows the files that `git ls-files` lists, with the `tests/` and `frontend/` folders shortened.

```
.
├── .dockerignore                  # Docker build exclusion rules
├── .env.example                   # Environment configuration template
├── .gitignore                     # Git tracking exclusions
├── LICENSE                        # MIT licence
├── dockerfile                     # Hardened non-root production container definition
├── project_journey.md             # Design notes and trade-offs
├── pyproject.toml                 # Project metadata and pytest settings
├── README.md                      # High-level architecture and platform guide
├── requirements.txt               # Minimum dependency versions (builds do not use uv.lock)
├── uv.lock                        # uv lockfile
├── .github/                       # CI/CD Workflows
│   └── workflows/
│       └── deploy.yml             # Tests, container builds & ECR push
├── backend/                       # Python application core
│   ├── agents/                    # Autonomous LLM research agents
│   │   ├── __init__.py
│   │   └── research_agent.py      # Gemini research agent with 4 tools
│   ├── config/                    # System configuration & environment settings
│   │   ├── __init__.py
│   │   ├── security.py            # API key check & rate limiter
│   │   └── settings.py            # Pydantic BaseSettings management
│   ├── database/                  # PostgreSQL (local) & DynamoDB (AWS) data layer
│   │   ├── __init__.py
│   │   ├── create_table.py        # Table initialization & pgvector extension setup
│   │   ├── dynamodb_client.py     # Shared boto3 DynamoDB client factory
│   │   ├── dynamodb_metrics.py    # AWS-mode DynamoDB metrics store
│   │   ├── metrics.py             # Structured financial metrics query service
│   │   ├── postgres_sql.py        # SQLAlchemy engine & session factory
│   │   ├── save_metrics.py        # KPI persistence & metric parsing
│   │   └── tasks.py               # Ingestion task state (Postgres / DynamoDB)
│   ├── ingestion/                 # Document intake & cloud triggers
│   │   ├── __init__.py
│   │   ├── document_parser.py     # PDF text extraction with PyMuPDF
│   │   ├── pipeline.py            # Ingestion steps shared by local mode and the Lambda handlers
│   │   ├── s3_upload.py           # S3 raw document staging
│   │   └── step_functions_trigger.py # Step Functions execution trigger
│   ├── llm/                       # Cloud LLM client adapters
│   │   ├── __init__.py
│   │   └── gemini_client.py       # Google Gemini 2.5 Flash & gemini-embedding-001 client
│   ├── rag/                       # Document intelligence & NLP processing
│   │   ├── __init__.py
│   │   ├── chunker.py             # 1,000-character chunks with 150 characters of overlap
│   │   └── kpi_extractor.py       # LLM-driven financial statement extraction
│   ├── routes/                    # FastAPI API endpoints
│   │   ├── __init__.py
│   │   ├── chat.py                # Dual-mode RAG and agent research routing
│   │   ├── ingestion.py           # Document upload & ingestion trigger endpoints
│   │   └── websocket.py           # Real-time WebSocket connection manager
│   ├── tools/                     # Agent execution tools
│   │   ├── __init__.py
│   │   ├── sec_edgar_tool.py      # SEC EDGAR submissions API integration
│   │   ├── ticker_tool.py         # SEC CIK & ticker symbol resolver
│   │   └── yahoo_finance_tool.py  # Live stock quotes, P/E & analyst consensus tool
│   ├── vectorstore/               # High-dimensional similarity search
│   │   ├── __init__.py
│   │   ├── dynamodb_store.py      # AWS-mode DynamoDB chunk store & Python cosine search
│   │   └── pgvector_store.py      # Local pgvector similarity search & chunk indexing
│   ├── worker/                    # AWS Lambda worker image (untested on real AWS)
│   │   ├── __init__.py
│   │   └── handlers.py            # Parse, Extract, Embed and Save step handlers
│   └── app.py                     # FastAPI application factory & dashboard mounting
├── frontend/                      # Presentation layer
│   ├── static/                    # CSS stylesheet (style.css)
│   └── templates/                 # Jinja2 dashboard templates
└── tests/                         # Automated test suite
    ├── conftest.py                # Shared fixtures
    ├── llm_fakes.py               # Fake LLM clients
    ├── test_agent_and_tools.py    # Ticker resolution, currency parsing, agent fallback, live Yahoo test
    ├── test_api.py                # Integration tests for REST endpoints
    └── ...                        # Other test_*.py suites and helpers
```

---

## Quickstart & setup guide (local, no AWS)

These steps run the platform locally without AWS. You need a valid Gemini API key, and Google AI Studio offers a free tier. Read the note on the free tier and confidential documents under [Manual intake](#2-manual-intake-proprietary--private-corporate-data) first. Without a key, ingestion fails, whether it starts from an upload or a company search. Chat then answers from a template labelled "Template fallback (no LLM)", or it says that no LLM answered. SEC EDGAR and Yahoo Finance need no subscription.

### 1. Clone the repository & set up the environment

You need git, Docker (for PostgreSQL), and [uv](https://docs.astral.sh/uv/getting-started/installation/) (`pip install uv` works). `pyproject.toml` allows Python 3.11 or newer. CI and the Docker images use Python 3.12, so the commands below ask `uv` for 3.12, and `uv` downloads it if needed.

```bash
git clone https://github.com/Aksh9203/AI-Powered-Investor-Intelligence-Platform.git
cd AI-Powered-Investor-Intelligence-Platform

# Create a virtual environment with Python 3.12:
uv venv --python 3.12 .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install dependencies:
uv pip install -r requirements.txt
```

### 2. Configure environment variables (`.env`)

Copy the template file:
```bash
cp .env.example .env
```

Local mode needs only `GEMINI_API_KEY`, `SEC_EDGAR_USER_AGENT` and `DATABASE_URL`. Leave `STEP_FUNCTIONS_STATE_MACHINE_ARN` empty to stay in local mode. Configure these variables:
```bash
# Google AI Studio API key (https://aistudio.google.com/):
GEMINI_API_KEY=your-gemini-api-key-here

# SEC EDGAR User-Agent: your own name and a real email address
SEC_EDGAR_USER_AGENT=Jane Example jane@example.com

# Local or Cloud PostgreSQL Database:
DATABASE_URL=postgresql://postgres:postgres@localhost:5432/investor_intelligence

# Security & CORS (Optional for local development)
# Leave API_KEY blank for local testing, or set a secure token for production.
API_KEY=
ALLOWED_ORIGINS=http://localhost:8000,http://127.0.0.1:8000
```

SEC asks automated clients to identify themselves in the User-Agent with a name and an email address, and SEC EDGAR may refuse requests that do not. Put your own details there, not the example above.

### 3. Initialize the database schema

You need PostgreSQL with the `pgvector` extension available. One way is Docker, which matches the `DATABASE_URL` above:
```bash
docker run -d --name investor-pg -e POSTGRES_PASSWORD=postgres -p 5432:5432 pgvector/pgvector:pg16
```

Wait a few seconds for PostgreSQL to start (`docker logs investor-pg` shows "ready to accept connections"), then run:
```bash
python backend/database/create_table.py
```

The script creates the database named in `DATABASE_URL` if it does not exist, enables the `vector` extension, and creates the tables. The app also creates missing tables on its first database connection, but it does not create the database.

### 4. Run the application

```bash
uvicorn backend.app:app --reload --port 8000
```

Open your browser at `http://localhost:8000` to access the interactive dashboard.

With an empty or unreachable database, the dashboard shows four sample companies labelled "Sample data, not from your filings". To see real data, upload a 10-K PDF, or type a company name or ticker in the search box and press **GET DOCS FROM INTERNET**. Ingesting a filing either way needs `GEMINI_API_KEY`.

---

## Run the tests

pytest is not in `requirements.txt`. CI installs it next to the app's dependencies, and you can do the same inside the virtual environment:

```bash
uv pip install -r requirements.txt pytest
python -m pytest -q
```

* The tests run offline. They use fake LLM clients and stub SEC EDGAR and Yahoo Finance, and a fixture makes Python socket connections to any host other than this machine fail.
* Database tests skip unless `TEST_DATABASE_URL` is set to a PostgreSQL server with `pgvector`, for example `postgresql://postgres:postgres@localhost:5432/postgres`. They create and drop their own databases, so the URL's user needs permission to do that. CI has no PostgreSQL, so these tests skip there.
* Dashboard JavaScript tests skip unless `node` is on your `PATH`.
* `pyproject.toml` excludes two markers by default. `-m live` runs the test that calls the real Yahoo Finance service. `-m sfn_local` runs the state machine in an `amazon/aws-stepfunctions-local` Docker container, and it skips when Docker is unavailable.

No end-to-end run with a real Gemini key is recorded in this repository. Every test uses fake LLM clients, so how accurate the extracted figures are on real filings has not been measured.

---

## Containerization, deployment & operations guide

### Step 1: Build container image locally

Build the container image with the hardened `dockerfile` at the repository root:

```bash
docker build -t invint:latest .
```

Check that the image exists:

```bash
docker images
```

---

### Step 2: Run and test locally

Run the container locally with port 8000 mapped:

```bash
docker run -p 8000:8000 --env-file .env invint:latest
```

Inside the container, `localhost` is the container itself. Point `DATABASE_URL` at a Postgres host that the container can reach, such as `host.docker.internal` on Docker Desktop.

Verify the local instance:
* Open `http://localhost:8000` in your web browser.
* Confirm that the Investor Intelligence Dashboard renders with financial KPI metrics.
* Verify that the `/health` endpoint responds with HTTP 200 OK.
* With a valid `GEMINI_API_KEY`, test the document upload and chat flows.

---

### Step 3: Authenticate & push to container registry

Authenticate your Docker client against your cloud container registry, such as Amazon ECR:

```bash
# Example for AWS ECR:
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin <account-id>.dkr.ecr.us-east-1.amazonaws.com

# Tag the local image with the remote registry URI:
docker tag invint:latest <registry-uri>/investor-intelligence:app-local

# Push the container image:
# The ECR repository must exist first. CI pushes to the same investor-intelligence repository with app-<sha> and worker-<sha> tags.
docker push <registry-uri>/investor-intelligence:app-local
```

---

### Other deployment options (not set up or tested)

The web app runs on your own machine, and the project sets up no hosting for it. The repository has no App Runner, ECS, or Kubernetes configuration. The image has no `HEALTHCHECK`, but `/health` returns HTTP 200 and a `database_connected` flag.

---

### Production hardening & operational best practices

1. **CI and image push:** On each push to `main`, the GitHub Actions pipeline (`deploy.yml`) runs tests, builds the app and worker images, and pushes them to ECR through GitHub OIDC when the `AWS_ROLE_ARN` secret is set. Nothing deploys them.
2. **Denial-of-Wallet Protection:** Rate limits of 20 requests per minute on chat and 10 on upload slow down a runaway client. They count requests per client address, so they are not a spend cap.
3. **Non-Root Container Security:** The service runs under the unprivileged system user `appuser`.
4. **Secrets Security:** Never store credentials in source code. The Extract and Embed Lambda handlers read the Gemini API key from the AWS Systems Manager Parameter Store SecureString named in `GEMINI_API_KEY_PARAM`. The Save handler never calls SSM or Gemini and writes only to the DynamoDB tables named in its environment variables via its IAM execution role. This is untested on real AWS. The template creates the functions and tables; you create the SSM parameter yourself (see docs/aws-setup.md).

