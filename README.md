# AI-Powered Investor Intelligence Platform

[![CI](https://github.com/Aksh9203/AI-Powered-Investor-Intelligence-Platform/actions/workflows/deploy.yml/badge.svg?branch=main)](https://github.com/Aksh9203/AI-Powered-Investor-Intelligence-Platform/actions/workflows/deploy.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

<!-- <img width="1906" height="945" alt="RAGproject" src="https://github.com/user-attachments/assets/5024af81-e07e-47ed-a4ab-a40c439522f2" /> -->

A financial document intelligence and research platform. It uses **Google Gemini 2.5 Flash** by default, which can run on Gemini's free tier within its quotas, or **Amazon Bedrock (Claude 3 Haiku / Titan)**. It turns uploaded 10-K annual reports, other corporate PDFs, and Yahoo Finance market data into structured metrics, dashboard charts, and a chat that answers from retrieved filing text or stored metrics and says when it could not. Planned, not built yet: 10-Q quarterly filings. Uploads accept any PDF today, but extraction targets 10-K fields.

---

## Architecture Overview

Uploads are processed in a background task after the request returns, and progress is pushed to the dashboard over a WebSocket. [bench]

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
           | (/api/upload)    |   | (/ws/status)       |     | Research Agent      |
           +------------------+   +--------------------+     +---------------------+
                     |                       ^                         |
                     v                       |                         v
             +---------------+               |             +----------------------------------+
             | Amazon S3 Raw |               |             |  Autonomous Research Agent       |
             | Document Store|               |             |  (Gemini 2.5 Flash / Bedrock     |
             +---------------+               |             |   Claude 3 with 4-Tool Loop)     |
                     |                       |             +----------------------------------+
                     v                       |                   /      |        |        \
             +----------------------+        |                  /       |        |         \
             | AWS Step Functions   |--------+                 v        v        v          v
             | (planned, not built) | (Progress Streaming) [Ticker]  [SEC]   [Yahoo]    [Metrics]
             +----------------------+                      Tool      EDGAR   Finance    Database
               /        |         \                        (CIK)     (10-Ks) (Market)   (KPIs)
              /         |          \
             v          v           v
     +---------+  +------------+  +-------------+
     | PyMuPDF |  | Embeddings |  | LLM Extract |
     | Parser  |  | (gemini-   |  | (Gemini 2.5 |
     |         |  |  embedding-|  |  or Claude) |
     |         |  |  001 or    |  |             |
     |         |  |  Titan v1) |  |             |
     +---------+  +------------+  +-------------+
          |             |                |
          +-------------+----------------+
                        |
                        v
      +-------------------------------------------------------------------------+
      |        PostgreSQL, local or Amazon RDS (Single Unified Instance)        |
      |  +--------------------------------+  +-------------------------------+  |
      |  | document_embeddings (pgvector) |  | financial_metrics (SQL/JSONB) |  |
      |  |  - Cosine Distance Search (<=>)|  |  - Revenue, Net Income        |  |
      |  |  - Fixed 1536-dim Vectors      |  |  - Operating Cash Flow        |  |
      |  |  - Metadata Filter (Company/Yr)|  |  - Total Assets, Liabilities  |  |
      |  |                                |  |  - Risks & Growth Drivers     |  |
      |  +--------------------------------+  +-------------------------------+  |
      +-------------------------------------------------------------------------+
```

Planned, not built yet: the Step Functions state machine and the worker it would run. When `STEP_FUNCTIONS_STATE_MACHINE_ARN` is set, an upload goes to S3 and starts an execution of a state machine that you provide. Otherwise the upload goes to local disk, and a background task in the API process runs the parse, extract, embed, and save steps.

---

## Dual-Ingestion & 360° Market Intelligence Pipeline

Standard Retrieval-Augmented Generation (RAG) applications force users to manually source, download, clean, and upload heavy financial PDFs. This platform goes beyond passive RAG with two ways in. You can upload a PDF, or you can ask a research agent that looks up official filing links and Yahoo Finance market data. Planned, not built yet: the agent ingests the filings it finds. Today only uploaded PDFs are parsed and stored.

### 1. Autonomous Agentic Retrieval (Public Companies)
* When an analyst queries a public firm (e.g., *"Give me an investment report on Apple"* or *"Compare Tesla's 10-K profit margins with its current valuation"*), the platform activates an **Autonomous Research Agent**.
* The agent runs on **Google Gemini 2.5 Flash**, the default, which can run on Gemini's free tier, or on **Amazon Bedrock (Claude 3 Haiku)**, and calls these tools:
  * **Ticker & CIK Resolution:** [`ticker_tool.py`](backend/tools/ticker_tool.py) translates a ticker, a common company name, or a legal company name into its official 10-digit zero-padded SEC Central Index Key (CIK).
  * **SEC EDGAR Filing Lookup:** [`sec_edgar_tool.py`](backend/tools/sec_edgar_tool.py) queries the official SEC Submissions API with the `User-Agent` from `SEC_EDGAR_USER_AGENT`. It lists recent 10-K filings, 5 by default, with filing dates, accession numbers, and links.
  * **Live Market Valuation:** [`yahoo_finance_tool.py`](backend/tools/yahoo_finance_tool.py) fetches the latest Yahoo Finance quote, which may be delayed. It returns market cap, current price, 52-week high/low, trailing and forward P/E, and the Wall Street analyst target price and consensus. Planned, not built yet: beta and 50-day and 200-day moving averages.
  * **Automated Filing Synthesis:** Planned, not built yet: filings that the agent finds go through the ingestion pipeline automatically to extract operational KPIs, balance sheet health, and management commentary. Today the agent only links to filings. To extract KPIs from a filing, download the 10-K and upload it.

### 2. Manual Intake (Proprietary & Private Corporate Data)
* For confidential investment memos, M&A pitch books, private equity portfolio audits, or internal earnings releases, analysts can upload raw PDF documents directly via the dashboard or API. The upload accepts any PDF, but extraction is tuned for 10-K reports.
* Documents are saved to **Amazon S3** when `STEP_FUNCTIONS_STATE_MACHINE_ARN` is set, or to local disk under `data/raw_pdfs` otherwise. Then they are queued into the asynchronous processing workflow.

---

## Core System Architecture & Service Providers

Each component has a default provider for local use and a provider for AWS:

| Component | Default / Free Provider | Enterprise AWS Provider | Role & Architectural Rationale |
| :--- | :--- | :--- | :--- |
| **Generative LLM** | **Google Gemini 2.5 Flash** (`gemini-2.5-flash`) | **Amazon Bedrock** (`anthropic.claude-3-haiku-20240307-v1:0`) | Drives the Autonomous Research Agent's tool calling loop, extracts structured financial metrics from the first 15,000 characters of each upload, and powers the financial analyst assistant. Gemini 2.5 Flash can run on the Google AI Studio free tier, within its quotas. |
| **Vector Embeddings** | **Google** (`gemini-embedding-001`) | **Amazon Bedrock** (`amazon.titan-embed-text-v1`) | Generates a 1536-dim embedding for every document chunk. Gemini output is padded or cut to 1536 values. Search is an exact cosine scan with no index yet, so it returns the true nearest chunks. [bench] |
| **Market Data** | **Yahoo Finance** (`yfinance`) | **Yahoo Finance** (`yfinance`) | Latest market price, which may be delayed, valuation multiples (P/E), 52-week ranges, and Wall Street analyst recommendations. `yfinance` is an unofficial client and needs no API subscription. |
| **Regulatory Filings** | **SEC EDGAR Submissions API** | **SEC EDGAR Submissions API** | Free, official source of 10-K annual reports. Requests send the `User-Agent` from `SEC_EDGAR_USER_AGENT`. Planned, not built yet: 10-Q quarterly reports. |
| **Object Storage** | Local disk (`data/raw_pdfs`) | **Amazon S3** | Stores the raw uploaded PDFs, under `raw_reports/{id}/{file}` in S3. Planned, not built yet: processed filing artifacts and an immutable bucket setting. |
| **Workflow Orchestration** | Asynchronous Pipeline | **AWS Step Functions** (planned, not built yet) | Runs the ingestion steps in this order: parse the PDF, extract KPIs with the LLM, chunk and embed the text, and save to the database. By default a background task in the API process runs them. Planned, not built yet: a Step Functions state machine for these steps, and pacing of requests to respect external rate limits. Today the app can start an execution of a state machine that you provide. |
| **Hybrid Database** | **PostgreSQL** with `pgvector` | **Amazon RDS PostgreSQL** with `pgvector` (untested) | Consolidates relational financial time-series metrics (`NUMERIC`, `VARCHAR`) and high-dimensional vector embeddings into a single PostgreSQL database, eliminating the need for a separate specialized vector database. |
| **Security & Cost Protection** | `slowapi` + `X-API-Key` | AWS WAF + API Gateway (planned, not built yet) | Limits how fast one client address can call the API: 20 requests per minute for chat, 10 for upload, and `RATE_LIMIT_PER_MINUTE` for the other API routes. Checks an API key when `API_KEY` is set. |
| **Real-Time Messaging** | **FastAPI WebSockets** | **FastAPI WebSockets** | Streams live ingestion progress and execution states directly to the client dashboard in real time. [bench] |
| **Application Layer** | **FastAPI** (Python 3.12, `uv`) | **FastAPI** (Multi-worker Uvicorn) | Asynchronous REST & WebSocket gateway serving the dashboard, file uploads, agent routing, and health checks, with 2 Uvicorn workers in the container. [bench] |

---

## Autonomous Agent & Tool-Calling Pipeline

The autonomous research agent calls tools to answer a research question. On Bedrock it runs up to 5 tool turns. On Gemini it uses the SDK's automatic function calling, which no test covers yet:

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
                      |       (Gemini 2.5 Flash / Claude 3 Haiku)       |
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

### Registered Tools
1. **`lookup_company_ticker`**: Looks up a company name or ticker in an alias table and in the SEC `company_tickers.json` list. It resolves tickers, such as `NVDA`, and zero-padded 10-digit CIK numbers, such as `0001045810`.
2. **`fetch_sec_10k_filings`**: Sends HTTP requests with the `User-Agent` from `SEC_EDGAR_USER_AGENT` to retrieve historical filing metadata, filing dates, accession codes, and direct links to primary filing documents.
3. **`fetch_live_market_data`**: Fetches the latest Yahoo Finance quote, which may be delayed. It returns the current stock price, 52-week range, market capitalization, trailing and forward P/E, and the Wall Street analyst target and consensus. Planned, not built yet: regular market high and low, beta, and 50-day and 200-day moving averages.
4. **`query_processed_metrics`**: Reads previously extracted financial metrics for a company from the relational database.

*Fault-Tolerant Deterministic Fallback:* If cloud provider credentials or API quotas fail, the agent falls back to a template report of the tool results and marks the answer as degraded. The fallback recognizes only a short list of large companies.

---

## Unified Database Schema

The platform consolidates unstructured semantic vectors and structured financial statement metrics inside PostgreSQL:

### 1. Vector Store (`document_embeddings`)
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

Planned, not built yet: this `ivfflat` cosine index. Today every search is a sequential scan. [bench]

```sql
CREATE INDEX idx_document_embeddings_vector 
ON document_embeddings USING ivfflat (embedding vector_cosine_ops)
WITH (lists = 100);
```

### 2. Structured Financial Storage (`financial_metrics`)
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

## Security, Cost Protection & Governance (Tier 3)

Because LLM API endpoints can incur heavy compute costs if abused, the application has an optional API key, rate limits, and a configurable CORS allow list:

### 1. API Key Authentication (`X-API-Key`)
* When `API_KEY` is set, all generative endpoints (`/api/chat`, `/chat`, and `/api/upload`) require the key in the `X-API-Key` header or in the `?api_key=` query parameter.
* If `API_KEY` is empty, the API runs open in every environment, not only in development. In production, setting `API_KEY=your-secure-key` strictly protects inference endpoints.

### 2. Denial-of-Wallet Rate Limiting (`slowapi`)
* Limits how fast one client address can call the API. Each worker process keeps its own counters in memory.
* **Chat Route:** Capped at `20 requests/minute` per IP address.
* **Ingestion Route:** Capped at `10 requests/minute` per IP address.
* **Other API Routes:** Capped at `RATE_LIMIT_PER_MINUTE` per IP address, `30/minute` by default. `/health`, `/`, and static files have no limit.
* Over a limit, the API returns HTTP 429 with a JSON error message, such as `{"error":"Rate limit exceeded: 20 per 1 minute"}`.

### 3. Production CORS Whitelisting
* By default, CORS allows only the local dashboard origins. If you set `ALLOWED_ORIGINS` to `*`, the API allows every origin but does not allow credentials.
* Set the allowed domains with `ALLOWED_ORIGINS` in `.env`, for example `https://investor.yourdomain.com,http://localhost:8000`.

---

## Container Hardening & Runtime Optimization (Tier 4)

The production Docker container has these settings:

* **Non-Root Execution:** The container creates the system user `appuser`, with its own group `appuser`, so the service never runs as root. Planned, not built yet: a fixed numeric UID, which Kubernetes `runAsNonRoot` policies need, and a CIS Docker Benchmark scan.
* **Multi-Worker Concurrency:** Runs Uvicorn with `--workers 2` to serve concurrent requests. [bench] Each worker keeps its own `/ws/status` subscribers, so `/ws/status` reports only the uploads that its worker handles. The dashboard uses `/ws/ingestion/{task_id}` for each upload instead.
* **Logging & Sentry APM:** `backend/app.py` configures timestamped plain-text logs and initializes Sentry when `SENTRY_DSN` is set.

---

## Production CI/CD Pipeline (Tier 2)

Automated continuous integration and deployment pipeline defined in [`.github/workflows/deploy.yml`](.github/workflows/deploy.yml):

```
GitHub Push / PR to main
          ↓
Run Automated Tests (pytest tests/)
  - Unit tests for ticker resolution (the SEC tool is stubbed)
  - Yahoo Finance tool is stubbed. Its live test runs only with -m live
  - API Integration & Security header tests
          ↓
Build Docker Image Verification
  - Builds a single-stage non-root container
    (planned, not built yet: a multi-stage build)
          ↓
AWS ECR Push & Deployment Trigger
  - Authenticates with AWS access-key secrets (OIDC role supported, untested)
  - Pushes hardened image to Amazon ECR (non-blocking if credentials omitted, not exercised)
```

---

## Key Features & Capabilities

* **Dual-Provider Hybrid LLM Support:** Set `LLM_PROVIDER` to `gemini` for Google Gemini 2.5 Flash, the default, which can run on Gemini's free tier. Set it to `bedrock` for Amazon Bedrock (Claude 3 Haiku). Any other value stops the app at startup.
* **360° Equity Analysis:** Combines figures extracted from uploaded 10-K PDFs and links to recent SEC EDGAR 10-K filings with Yahoo Finance stock quotes, valuation multiples, and Wall Street analyst targets. Planned, not built yet: audited figures read directly from SEC EDGAR.
* **Multi-Year Trend Analysis:** Compare revenue, profit margins, debt ratios, and operating cash flow across multi-year reporting cycles.
* **Semantic Document Search:** Search uploaded filings with natural language queries. Search uses vector embeddings, so it needs an LLM key.
* **Grounded RAG Q&A:** Ask financial questions. Each answer lists the company, filing year, and chunk of each source that it used.
* **Automated Risk & Growth Extraction:** The LLM extracts risk factors and growth drivers from the first 15,000 characters of each upload. Planned, not built yet: finding Item 1A (Risk Factors) and Item 7 (MD&A) in the full filing.
* **Executive Financial Dashboard:** A modern web interface featuring dynamic metric cards, comparative financial charts, and interactive document ingestion monitoring.
* **Real-Time Processing Feeds:** Live status updates during document parsing and ingestion via WebSockets.
* **Security:** Protected with API key verification, rate limiting, and CORS whitelisting.

---

## Repository Structure

The tree shows the files that `git ls-files` lists, with the `tests/` folder shortened.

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
│   │   └── research_agent.py      # Gemini & Bedrock 4-tool calling loop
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
│   │   ├── s3_upload.py           # S3 raw document staging
│   │   └── step_functions_trigger.py # Step Functions execution trigger
│   ├── llm/                       # Cloud LLM client adapters
│   │   ├── __init__.py            # get_llm_client() picks Gemini or Bedrock
│   │   ├── bedrock_client.py      # Bedrock Converse & Titan Embedding client
│   │   └── gemini_client.py       # Google Gemini 2.5 Flash & gemini-embedding-001 client
│   ├── rag/                       # Document intelligence & NLP processing
│   │   ├── __init__.py
│   │   ├── chunker.py             # Structure-aware financial document chunking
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

## Quickstart & Setup Guide (Local, No AWS)

These steps run the platform locally without AWS. You need a valid Gemini API key, and Google AI Studio offers a free tier. Without a key, uploads fail and chat returns a labelled fallback answer. SEC EDGAR and Yahoo Finance need no subscription.

### 1. Clone the Repository & Setup Environment

```bash
git clone https://github.com/Aksh9203/AI-Powered-Investor-Intelligence-Platform.git
cd AI-Powered-Investor-Intelligence-Platform

# Create virtual environment with Python 3.12 (using uv or standard venv):
uv venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install dependencies:
uv pip install -r requirements.txt
```

### 2. Configure Environment Variables (`.env`)

Copy the template file:
```bash
cp .env.example .env
```

Configure the following essential variables:
```bash
# Choose LLM Provider: "gemini" (Free) or "bedrock" (AWS Cloud)
LLM_PROVIDER=gemini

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

### 3. Initialize the Database Schema

Ensure PostgreSQL is running with the `vector` extension, then run:
```bash
python backend/database/create_table.py
```

### 4. Run the Application

```bash
uvicorn backend.app:app --reload --port 8000
```

Open your browser at `http://localhost:8000` to access the interactive dashboard.

---

## Containerization, Deployment & Operations Guide

### Step 1: Build Container Image Locally

Build the container image using the hardened root `dockerfile`:

```bash
docker build -t invint:latest .
```

Verify that the image was created successfully:

```bash
docker images
```

---

### Step 2: Run and Test Locally

Execute the containerized service locally with mapped port 8000:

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

### Step 3: Authenticate & Push to Container Registry

Authenticate your Docker client against your cloud container registry (e.g., Amazon ECR):

```bash
# Example for AWS ECR:
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin <account-id>.dkr.ecr.us-east-1.amazonaws.com

# Tag the local image with the remote registry URI:
docker tag invint:latest <registry-uri>/invint:v1

# Push the container image:
docker push <registry-uri>/invint:v1
```

---

### Step 4: Deploy Workload to Target Environment

The repository has no App Runner, ECS, or Kubernetes configuration, and nobody has tested these steps against this image.

#### Option A: Cloud Managed Containers (AWS App Runner / ECS)
Create an App Runner or ECS Fargate service pointing to `<registry-uri>/invint:v1`:
* Configure Port: `8000`
* Inject PostgreSQL, Google Gemini / AWS Bedrock credentials, and S3 environment variables.
* App Runner automatically provisions TLS certificates and a managed public URL.

#### Option B: Kubernetes Deployment (EKS / AKS)
Deploy the container onto a Kubernetes cluster using `kubectl`:

```bash
kubectl create deployment invint --image=<registry-uri>/invint:v1
kubectl get deployments
```

This command passes no environment variables. Before the app can work, add the variables or Kubernetes Secrets and a Postgres host that the pod can reach.

---

### Step 5: Monitor Pod Startup

Planned, not built yet: liveness and readiness probes. The image has no `HEALTHCHECK`, but `/health` returns HTTP 200 and a `database_connected` flag.

```bash
# List all pods
kubectl get pods

# Watch startup events in real time
kubectl get pods -w
```

---

### Step 6: Real-Time Application Logs & Inspection

```bash
# View recent logs
kubectl logs <pod-name>

# Follow live output in real time
kubectl logs -f <pod-name>
```

---

### Step 7: Expose Application via Load Balancer

```bash
# Expose container port 8000 to public port 80
kubectl expose deployment invint --type=LoadBalancer --port=80 --target-port=8000

# Retrieve external IP or DNS hostname
kubectl get svc
```

---

### Production Hardening & Operational Best Practices

1. **Continuous Deployment (CI/CD):** Automated GitHub Actions pipeline (`deploy.yml`) runs tests, builds containers, and pushes to ECR. Planned, not built yet: rolling restarts. Today the pipeline starts an App Runner deployment only when `APP_RUNNER_SERVICE_ARN` is set.
2. **Denial-of-Wallet Protection:** Rate limits of 20 requests per minute on chat and 10 on upload slow down a runaway client. They count requests per client address, so they are not a spend cap.
3. **Non-Root Container Security:** The service runs under the unprivileged system user `appuser`.
4. **Secrets Security:** Never store credentials in source code. Inject environment variables using AWS Secrets Manager or Kubernetes Secrets.
5. **HTTPS & Custom Domain:** Terminate TLS using AWS Certificate Manager (ACM) or an NGINX Ingress Controller.
6. **Private Networking:** Host PostgreSQL RDS inside isolated private VPC subnets with Security Group rules restricted solely to application containers.
