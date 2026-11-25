# AI-Powered Investor Intelligence Platform

[![CI](https://github.com/Aksh9203/AI-Powered-Investor-Intelligence-Platform/actions/workflows/deploy.yml/badge.svg?branch=main)](https://github.com/Aksh9203/AI-Powered-Investor-Intelligence-Platform/actions/workflows/deploy.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

<!-- <img width="1906" height="945" alt="RAGproject" src="https://github.com/user-attachments/assets/5024af81-e07e-47ed-a4ab-a40c439522f2" /> -->

A financial document intelligence and research platform. Its only LLM is **Google Gemini 2.5 Flash**, which can run on Gemini's free tier within its quotas. It turns uploaded 10-K annual reports, other corporate PDFs, and Yahoo Finance market data into structured metrics, dashboard charts, and a chat that answers from retrieved filing text or stored metrics and says when it could not. 10-Q quarterly filings can be uploaded. Planned, not built yet: the agent's SEC search finds 10-K filings only.

---

## Architecture overview

In local mode, an upload request returns in about 10 ms, and processing continues in the background (see benchmarks/). Progress reaches the dashboard over a WebSocket.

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

AWS mode turns on when `STEP_FUNCTIONS_STATE_MACHINE_ARN` is set. Its code is in the repository but has not been deployed or run on a real AWS account: the four Lambda step handlers and their worker image (`backend/worker/`, `docker build --target worker .`), the state machine (`infra/statemachine.asl.json`), and the CloudFormation template (`infra/template.yaml`). Tests run the handlers with fakes for S3 and Gemini against a local PostgreSQL, and run the state machine in AWS Step Functions Local with mocked steps. This diagram shows the design:

```
Web app on your machine
  |
  +-- uploads the PDF -------------> Amazon S3
  +-- writes the task (queued) ----> DynamoDB table ingestion_tasks
  +-- starts a run ----------------> AWS Step Functions
  |                                      |
  |                                      v
  |                        Parse -> Extract -> Embed -> Save
  |                        Each step is an AWS Lambda function from one
  |                        worker image in Amazon ECR. After each step,
  |                        Step Functions updates the task in DynamoDB.
  |                        Only the Save step runs inside the RDS VPC.
  |                        It writes chunks and metrics to RDS.
  |
  +-- polls DynamoDB for the task status
  +-- reads chunks and metrics from Amazon RDS for PostgreSQL
      (pgvector, public endpoint with SSL, security group allows only your IP)
```

Step Functions retries Gemini rate-limit errors with backoff. If a step still fails, Step Functions marks the task `failed`.

`infra/template.yaml` is the CloudFormation template for these AWS resources, and [docs/aws-setup.md](docs/aws-setup.md) walks through deploying it into your own account. The template passes `cfn-lint`, but it has not been deployed or tested on a real AWS account.

---

## Dual-ingestion & 360° market intelligence pipeline

Standard Retrieval-Augmented Generation (RAG) applications force users to manually source, download, clean, and upload heavy financial PDFs. This platform goes beyond passive RAG with two ways in. You can upload a PDF, or you can ask a research agent that looks up official filing links and Yahoo Finance market data. Planned, not built yet: you type a company name in the dashboard search bar, the app fetches that company's filing, and its data shows on the dashboard. Today the search bar accepts only a ticker symbol, and it returns a chat report with filing links. Only uploaded PDFs are parsed and stored.

### 1. Autonomous agentic retrieval (public companies)
* When an analyst queries a public firm, for example *"Give me an investment report on Apple"* or *"Compare Tesla's 10-K profit margins with its current valuation"*, the platform starts an **Autonomous Research Agent**.
* The agent runs on **Google Gemini 2.5 Flash** and calls these tools:
  * **Ticker & CIK Resolution:** [`ticker_tool.py`](backend/tools/ticker_tool.py) translates a ticker, a common company name, or a legal company name into its official 10-digit zero-padded SEC Central Index Key (CIK).
  * **SEC EDGAR Filing Lookup:** [`sec_edgar_tool.py`](backend/tools/sec_edgar_tool.py) queries the official SEC Submissions API with the `User-Agent` from `SEC_EDGAR_USER_AGENT`. It lists recent 10-K filings, 5 by default, with filing dates, accession numbers, and links.
  * **Live Market Valuation:** [`yahoo_finance_tool.py`](backend/tools/yahoo_finance_tool.py) fetches the latest Yahoo Finance quote, which may be delayed. It returns market cap, current price, 52-week high/low, trailing and forward P/E, and the Wall Street analyst target price and consensus. Planned, not built yet: beta and 50-day and 200-day moving averages.
  * **Automated Filing Synthesis:** Planned, not built yet: filings that the agent finds go through the ingestion pipeline automatically to extract operational KPIs, balance sheet health, and management commentary. Today the agent only links to filings. To extract KPIs from a filing, download the 10-K and upload it.

### 2. Manual intake (proprietary & private corporate data)
* For confidential investment memos, M&A pitch books, private equity portfolio audits, or internal earnings releases, analysts can upload raw PDF documents directly through the dashboard or the API. Uploads accept any PDF. The KPI extraction prompt asks for figures from a 10-K or 10-Q, and it reads only the first 15,000 characters.
* In local mode, documents are saved to local disk under `data/raw_pdfs` and processed in a background task. In AWS mode, documents are saved to **Amazon S3** and processed by four Lambda steps that Step Functions runs. That code is not yet deployed or run on a real AWS account.

---

## Core system architecture & service providers

Local mode needs no AWS account. The AWS mode column describes code and a template that have not been deployed or run on a real AWS account:

| Component | Local Mode | AWS Mode (not yet deployed) | Role & Architectural Rationale |
| :--- | :--- | :--- | :--- |
| **Generative LLM** | **Google Gemini 2.5 Flash** (`gemini-2.5-flash`) | **Google Gemini 2.5 Flash** (same) | Drives the Autonomous Research Agent's tool calling loop, extracts structured financial metrics from the first 15,000 characters of each upload, and powers the financial analyst assistant. Gemini 2.5 Flash can run on the Google AI Studio free tier, within its quotas. |
| **Vector Embeddings** | **Google** (`gemini-embedding-001`) | **Google** (`gemini-embedding-001`, same) | Generates a 1536-dimension embedding for every document chunk. Gemini output is padded or cut to 1536 values. Search is an exact scan with no index. On a 22-core laptop it takes about 10 ms at 1,000 chunks and about 190 ms at 100,000 (see benchmarks/). |
| **Market Data** | **Yahoo Finance** (`yfinance`) | **Yahoo Finance** (`yfinance`) | Latest market price, which may be delayed, valuation multiples (P/E), 52-week ranges, and Wall Street analyst recommendations. `yfinance` is an unofficial client and needs no API subscription. |
| **Regulatory Filings** | **SEC EDGAR Submissions API** | **SEC EDGAR Submissions API** | Free, official source of 10-K annual reports. Requests send the `User-Agent` from `SEC_EDGAR_USER_AGENT`. Planned, not built yet: 10-Q filings in the agent's SEC search. |
| **Object Storage** | Local disk (`data/raw_pdfs`) | **Amazon S3** | Stores the raw uploaded PDFs. Today AWS mode writes them to `raw_reports/{id}/{file}` in S3. The Lambda step handlers pass the parsed text, KPIs and embeddings to each other through S3 under `work/{task_id}/`, untested on real AWS. Planned, not built yet: an immutable bucket setting. |
| **Workflow Orchestration** | Background task in the API process | **AWS Step Functions** with **AWS Lambda** steps | Local mode runs the ingestion steps in this order: parse the PDF, extract KPIs with the LLM, chunk and embed the text, and save to the database. The four Lambda handlers (parse, extract, embed, save) and their worker image (the dockerfile's `worker` stage) exist, untested on real AWS. They raise `GeminiRateLimited` on a Gemini 429. The state machine (`infra/statemachine.asl.json`) runs them from **Amazon ECR** and retries `GeminiRateLimited` with backoff; it is tested only in AWS Step Functions Local. |
| **Task Status** | PostgreSQL table `ingestion_tasks` | **Amazon DynamoDB** table named by `DYNAMODB_TASKS_TABLE` | Holds the status and progress of each upload. `GET /api/tasks/{task_id}` reads it, and `/ws/ingestion/{task_id}` polls it. In AWS mode the app writes the task to DynamoDB before it uploads the PDF, then stores the Step Functions execution ARN and the S3 key on the task. It reads the task with strongly consistent reads, and each task expires 30 days after it is created through the `expires_at` TTL attribute. AWS mode does not start without `DYNAMODB_TASKS_TABLE`. The template creates the table, and the state machine updates it after each step. The DynamoDB code is tested only against stubbed AWS clients and stays untested against a real AWS account until the stack is deployed. |
| **Hybrid Database** | **PostgreSQL** with `pgvector` | **Amazon RDS for PostgreSQL** (PostgreSQL 18.3 with `pgvector`, db.t4g.micro) | Consolidates relational financial time-series metrics (`NUMERIC`, `VARCHAR`) and high-dimensional vector embeddings into a single PostgreSQL database, eliminating the need for a separate specialized vector database. AWS mode uses an existing Amazon RDS for PostgreSQL instance. Only the Save Lambda step runs inside its VPC. The app on your machine connects over the public endpoint with SSL, and the security group allows only your IP address. The database stays stopped when idle, and an hourly auto-stop Lambda stops it after 60 minutes with no connections. The auto-stop handler (`backend/worker/autostop.py`) and its hourly schedule in the template are untested on real AWS. Today `DATABASE_URL` accepts any PostgreSQL URL, and the app has not been run against RDS. |
| **Security & Cost Protection** | `slowapi` + `X-API-Key` | `slowapi` + `X-API-Key` (same) | Limits how fast one client address can call the API: 20 requests per minute for chat, 10 for upload, and `RATE_LIMIT_PER_MINUTE` for the other API routes. Checks an API key when `API_KEY` is set. |
| **Real-Time Messaging** | **FastAPI WebSockets** | **FastAPI WebSockets** | Sends the progress of each upload to the dashboard. `/ws/ingestion/{task_id}` checks the task status once a second and sends each change. |
| **Application Layer** | **FastAPI** (Python 3.12, `uv`) | **FastAPI** on your machine (same) | Asynchronous REST & WebSocket gateway serving the dashboard, file uploads, agent routing, and health checks. The container runs 2 Uvicorn workers. The web app runs on your own machine in both modes. |

---

## Autonomous agent & tool-calling pipeline

The autonomous research agent calls tools to answer a research question. It uses the Gemini SDK's automatic function calling, which no test covers yet:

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
                      |  - Stored KPIs from Uploaded 10-Ks              |
                      |  - Stored Risks & Growth Drivers                |
                      |  - Direct SEC EDGAR Accession Links             |
                      +-------------------------------------------------+
```

The dossier includes stored KPIs, risks, and growth drivers only after you upload that company's 10-K. Planned, not built yet: margin calculations in the dossier.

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

Each upload adds a row. Reads use the newest row for each company and year.

---

## Security, cost protection & governance (Tier 3)

Because LLM API endpoints can incur heavy compute costs if abused, the application has an optional API key, rate limits, and a configurable CORS allow list:

### 1. API key authentication (`X-API-Key`)
* When `API_KEY` is set, all generative endpoints (`/api/chat`, `/chat`, and `/api/upload`) require the key in the `X-API-Key` header or in the `?api_key=` query parameter.
* If `API_KEY` is empty, the API runs open in every environment, not only in development. In production, setting `API_KEY=your-secure-key` protects the inference endpoints.

### 2. Denial-of-wallet rate limiting (`slowapi`)
* Limits how fast one client address can call the API. Each worker process keeps its own counters in memory.
* **Chat Route:** Capped at `20 requests/minute` per IP address.
* **Ingestion Route:** Capped at `10 requests/minute` per IP address.
* **Other API Routes:** Capped at `RATE_LIMIT_PER_MINUTE` per IP address, `30/minute` by default. `/health`, `/`, and static files have no limit.
* Over a limit, the API returns HTTP 429 with a JSON error message, such as `{"error":"Rate limit exceeded: 20 per 1 minute"}`.

### 3. Production CORS whitelisting
* By default, CORS allows only the local dashboard origins. If you set `ALLOWED_ORIGINS` to `*`, the API allows every origin but does not allow credentials.
* Set the allowed domains with `ALLOWED_ORIGINS` in `.env`, for example `https://investor.yourdomain.com,http://localhost:8000`.

---

## Container hardening & runtime optimization (Tier 4)

The production Docker container has these settings:

* **Non-Root Execution:** The container creates the system user `appuser`, with its own group `appuser`, so the service never runs as root. Planned, not built yet: a fixed numeric UID and a CIS Docker Benchmark scan.
* **Multi-Worker Concurrency:** Runs Uvicorn with `--workers 2`. At 10 concurrent clients, two Uvicorn workers roughly double throughput on /health and /api/metrics (see benchmarks/). At 1 client, one and two workers measure the same. Each worker keeps its own `/ws/status` subscribers, so `/ws/status` reports only the uploads that its worker handles. The dashboard uses `/ws/ingestion/{task_id}` for each upload instead.
* **Logging & Sentry APM:** `backend/app.py` configures timestamped plain-text logs and initializes Sentry when `SENTRY_DSN` is set.

---

## Production CI/CD pipeline (Tier 2)

[`.github/workflows/deploy.yml`](.github/workflows/deploy.yml) defines the automated continuous integration and deployment pipeline:

```
GitHub Push / PR to main
          ↓
Run Automated Tests (pytest tests/)
  - Unit tests for ticker resolution (the SEC tool is stubbed)
  - Yahoo Finance tool is stubbed. Its live test runs only with -m live
  - API Integration & Security header tests
          ↓
Build Docker Image Verification (every PR and push)
  - Builds the non-root app image (the dockerfile's default last stage)
  - Builds the Lambda worker image (the dockerfile's worker stage, linux/amd64)
          ↓
AWS ECR Push (push to main only)
  - Assumes the GitHub OIDC role from the AWS_ROLE_ARN secret, with no static keys
  - Pushes investor-intelligence:app-<sha> and :worker-<sha> to Amazon ECR
  - Skips with a notice when AWS_ROLE_ARN is not set (not run on AWS yet)
```

---

## Key features & capabilities

* **Gemini 2.5 Flash LLM:** Chat, the research agent, and KPI extraction use Google Gemini 2.5 Flash, which can run on Gemini's free tier. When Gemini fails, chat answers from a template where it has the data, and the dashboard labels that answer "Template fallback (no LLM)".
* **360° Equity Analysis:** Combines figures extracted from uploaded 10-K PDFs and links to recent SEC EDGAR 10-K filings with Yahoo Finance stock quotes, valuation multiples, and Wall Street analyst targets. Planned, not built yet: audited figures read directly from SEC EDGAR.
* **Multi-Year Trend Analysis:** Compare revenue, profit margins, debt ratios, and operating cash flow across multi-year reporting cycles.
* **Semantic Document Search:** Search uploaded filings with natural language queries. Search uses vector embeddings, so it needs a Gemini API key.
* **Grounded RAG Q&A:** Ask financial questions. Each RAG answer from `/api/chat` includes the company, filing year, and chunk index of each source chunk. Planned, not built yet: showing these sources in the dashboard.
* **Automated Risk & Growth Extraction:** The LLM extracts risk factors and growth drivers from the first 15,000 characters of each upload. Planned, not built yet: finding Item 1A (Risk Factors) and Item 7 (MD&A) in the full filing.
* **Executive Financial Dashboard:** A web interface with dynamic metric cards, comparative financial charts, and interactive document ingestion monitoring.
* **Real-Time Processing Feeds:** Live status updates during document parsing and ingestion over WebSockets.
* **Security:** Protected with API key verification, rate limiting, and CORS whitelisting.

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
│       └── deploy.yml             # Automated testing, container build & ECR deployment
├── backend/                       # Python application core
│   ├── agents/                    # Autonomous LLM research agents
│   │   ├── __init__.py
│   │   └── research_agent.py      # Gemini research agent with 4 tools
│   ├── config/                    # System configuration & environment settings
│   │   ├── __init__.py
│   │   ├── security.py            # API key check & rate limiter
│   │   └── settings.py            # Pydantic BaseSettings management
│   ├── database/                  # PostgreSQL & pgvector data layer
│   │   ├── __init__.py
│   │   ├── create_table.py        # Table initialization & pgvector extension setup
│   │   ├── metrics.py             # Structured financial metrics query service
│   │   ├── postgres_sql.py        # SQLAlchemy engine & session factory
│   │   ├── save_metrics.py        # KPI persistence & metric parsing
│   │   └── tasks.py               # Ingestion task state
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
│   │   └── pgvector_store.py      # pgvector similarity search & chunk indexing
│   ├── worker/                    # AWS Lambda worker image (untested on real AWS)
│   │   ├── __init__.py
│   │   ├── autostop.py            # Stops the RDS instance after an idle hour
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

These steps run the platform locally without AWS. You need a valid Gemini API key, and Google AI Studio offers a free tier. Without a key, uploads fail. Chat then answers from a template labelled "Template fallback (no LLM)", or it says that no LLM answered. SEC EDGAR and Yahoo Finance need no subscription.

### 1. Clone the repository & set up the environment

```bash
git clone https://github.com/Aksh9203/AI-Powered-Investor-Intelligence-Platform.git
cd AI-Powered-Investor-Intelligence-Platform

# Create virtual environment with Python 3.12 (using uv or standard venv):
uv venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install dependencies:
uv pip install -r requirements.txt
```

### 2. Configure environment variables (`.env`)

Copy the template file:
```bash
cp .env.example .env
```

Configure the following essential variables:
```bash
# Free Google AI Studio API Key (obtain free from https://aistudio.google.com/):
GEMINI_API_KEY=your-gemini-api-key-here

# SEC EDGAR User-Agent (Required: Name + valid email address)
SEC_EDGAR_USER_AGENT=InvestorResearch sample.investor@example.com

# Local or Cloud PostgreSQL Database:
DATABASE_URL=postgresql://postgres:postgres@localhost:5432/investor_db

# Security & CORS (Optional for local development)
# Leave API_KEY blank for local testing, or set a secure token for production.
API_KEY=
ALLOWED_ORIGINS=http://localhost:8000,http://127.0.0.1:8000
```

### 3. Initialize the database schema

Ensure PostgreSQL is running with the `vector` extension, then run:
```bash
python backend/database/create_table.py
```

### 4. Run the application

```bash
uvicorn backend.app:app --reload --port 8000
```

Open your browser at `http://localhost:8000` to access the interactive dashboard.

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
docker tag invint:latest <registry-uri>/invint:v1

# Push the container image:
docker push <registry-uri>/invint:v1
```

---

### Other deployment options (not set up or tested)

The web app runs on your own machine, and the project sets up no hosting for it. The repository has no App Runner, ECS, or Kubernetes configuration. The image has no `HEALTHCHECK`, but `/health` returns HTTP 200 and a `database_connected` flag.

---

### Production hardening & operational best practices

1. **Continuous Deployment (CI/CD):** On each push to `main`, the GitHub Actions pipeline (`deploy.yml`) runs tests, builds the app and worker images, and pushes them to ECR through GitHub OIDC when the `AWS_ROLE_ARN` secret is set.
2. **Denial-of-Wallet Protection:** Rate limits of 20 requests per minute on chat and 10 on upload slow down a runaway client. They count requests per client address, so they are not a spend cap.
3. **Non-Root Container Security:** The service runs under the unprivileged system user `appuser`.
4. **Secrets Security:** Never store credentials in source code. The Extract and Embed Lambda handlers read the Gemini API key from the AWS Systems Manager Parameter Store SecureString named in `GEMINI_API_KEY_PARAM`. The Save handler never calls SSM or Gemini and reads the database URL from its environment, so it can run inside the RDS VPC with no internet access. This is untested on real AWS. The template creates the functions and the encrypted environment variable; you create the SSM parameter yourself (see docs/aws-setup.md).

