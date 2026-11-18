# AI-Powered Investor Intelligence Platform

<!-- <img width="1906" height="945" alt="RAGproject" src="https://github.com/user-attachments/assets/5024af81-e07e-47ed-a4ab-a40c439522f2" /> -->

An enterprise-grade, event-driven financial document intelligence and autonomous research platform. Built with a cost-optimized, hybrid AI foundation supporting both **Google Gemini 2.5 Flash** (zero-cost default with 1M token context) and **Amazon Bedrock (Claude 3 Haiku / Titan)**, the platform transforms complex 10-K annual reports, 10-Q quarterly filings, proprietary corporate documents, and real-time market data into structured investment insights, financial visualizations, and a grounded conversational AI interface.

---

## Architecture Overview

The platform uses a decoupled, event-driven architecture designed to minimize latency, eliminate unnecessary token costs, and provide real-time updates through asynchronous execution.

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
                           |  - Denial-of-Wallet Rate Limiting (slowapi)     |
                           |  - Production CORS Origin Whitelist             |
                           +-------------------------------------------------+
                             /               |                           \
                            /                |                            \
                           v                 v                             v
           +------------------+   +--------------------+     +---------------------+
           | Ingestion Router |   | Real-time WebSocket|     | Dual-Mode Chat &    |
           | (/api/ingest)    |   | (/ws/status)       |     | Research Agent      |
           +------------------+   +--------------------+     +---------------------+
                     |                       ^                         |
                     v                       |                         v
             +---------------+               |             +----------------------------------+
             | Amazon S3 Raw |               |             |  Autonomous Research Agent       |
             | Document Store|               |             |  (Gemini 2.5 Flash / Bedrock     |
             +---------------+               |             |   Claude 3 with 4-Tool Loop)     |
                     |                       |             +----------------------------------+
                     v                       |                   /      |        |        \
             +--------------------+          |                  /       |        |         \
             | AWS Step Functions |----------+                 v        v        v          v
             | State Machine      | (Progress Streaming)   [Ticker]  [SEC]   [Yahoo]    [Metrics]
             +--------------------+                        Tool      EDGAR   Finance    Database
               /        |         \                        (CIK)     (10-Ks) (Market)   (KPIs)
              /         |          \
             v          v           v
     +---------+  +------------+  +-------------+
     | PyMuPDF |  | Embeddings |  | LLM Extract |
     | Parser  |  | (text-004 /|  | (Gemini 2.5 |
     |         |  |  Titan)    |  |  or Claude) |
     +---------+  +------------+  +-------------+
          |             |                |
          +-------------+----------------+
                        |
                        v
      +-------------------------------------------------------------------------+
      |               Amazon RDS PostgreSQL (Single Unified Instance)           |
      |  +--------------------------------+  +-------------------------------+  |
      |  | document_embeddings (pgvector) |  | financial_metrics (SQL/JSONB) |  |
      |  |  - Cosine Distance Search (<=>)|  |  - Revenue, Net Income        |  |
      |  |  - Dynamic 768 / 1536 Vectors  |  |  - Operating Cash Flow, Debt  |  |
      |  |  - Metadata Filter (Company/Yr)|  |  - Risks & Growth Drivers     |  |
      |  +--------------------------------+  +-------------------------------+  |
      +-------------------------------------------------------------------------+
```

---

## Dual-Ingestion & 360Â° Market Intelligence Pipeline

Standard Retrieval-Augmented Generation (RAG) applications force users to manually source, download, clean, and upload heavy financial PDFs. This platform goes beyond passive RAG by introducing an active, dual-pathway intake system combining official regulatory filings with real-time market data:

### 1. Autonomous Agentic Retrieval (Public Companies)
* When an analyst queries a public firm (e.g., *"Give me an investment report on Apple"* or *"Compare Tesla's 10-K profit margins with its current valuation"*), the platform activates an **Autonomous Research Agent**.
* Powered by **Google Gemini 2.5 Flash** (default zero-cost) or **Amazon Bedrock (Claude 3 Haiku)** utilizing autonomous Tool Calling:
  * **Ticker & CIK Resolution:** [`ticker_tool.py`](backend/tools/ticker_tool.py) translates informal company names or market tickers into official 10-digit zero-padded SEC Central Index Keys (CIKs).
  * **SEC EDGAR Direct Ingestion:** [`sec_edgar_tool.py`](backend/tools/sec_edgar_tool.py) queries the official SEC Submissions API using compliant institutional headers to pull up to 5 consecutive years of official 10-K filings and metadata.
  * **Live Market Valuation:** [`yahoo_finance_tool.py`](backend/tools/yahoo_finance_tool.py) queries Yahoo Finance in real time to retrieve live market cap, current price, 52-week high/low, trailing & forward P/E, beta, 50-day / 200-day moving averages, and Wall Street analyst target consensus.
  * **Automated Filing Synthesis:** Filings are automatically processed through the ingestion pipeline to extract operational KPIs, balance sheet health, and executive management commentary without user intervention.

### 2. Manual Intake (Proprietary & Private Corporate Data)
* For confidential investment memos, M&A pitch books, private equity portfolio audits, or internal earnings releases, analysts can upload raw PDF documents directly via the dashboard or API.
* Documents are immediately staged in **Amazon S3** (or local storage in development) and queued into the asynchronous processing workflow.

---

## Core System Architecture & Service Providers

The platform provides a flexible, cost-optimized cloud and on-premise architecture:

| Component | Default / Free Provider | Enterprise AWS Provider | Role & Architectural Rationale |
| :--- | :--- | :--- | :--- |
| **Generative LLM** | **Google Gemini 2.5 Flash** (`gemini-2.5-flash`) | **Amazon Bedrock** (`anthropic.claude-3-haiku`) | Drives the Autonomous Research Agent's tool calling loop, extracts structured financial metrics from dense MD&A text, and powers the financial analyst assistant. Gemini 2.5 Flash provides a 1M token context window at zero cost via Google AI Studio. |
| **Vector Embeddings** | **Google** (`text-embedding-004`) | **Amazon Bedrock** (`amazon.titan-embed-text-v1/v2:0`) | Generates dense semantic embeddings (768-dim or 1536-dim) for all document chunks to power fast, high-recall vector search across hundreds of pages of financial disclosures. |
| **Market Data** | **Yahoo Finance** (`yfinance`) | **Yahoo Finance** (`yfinance`) | Real-time market pricing, valuation multiples (P/E), 52-week ranges, and Wall Street analyst recommendations without API subscription costs. |
| **Regulatory Filings** | **SEC EDGAR Submissions API** | **SEC EDGAR Submissions API** | Free, official source of truth for 10-K annual and 10-Q quarterly reports with compliant `User-Agent` declaration. |
| **Object Storage** | Local Staging / Mock S3 | **Amazon S3** | Durable staging for raw PDF documents and processed filing artifacts. Serves as the immutable source of truth for corporate disclosures. |
| **Workflow Orchestration** | Asynchronous Pipeline | **AWS Step Functions** | Coordinates multi-step ingestion (PDF parsing $\rightarrow$ text chunking $\rightarrow$ embedding generation $\rightarrow$ LLM KPI extraction $\rightarrow$ database commit). Paces requests to respect external rate limits. |
| **Hybrid Database** | **PostgreSQL** with `pgvector` | **Amazon RDS PostgreSQL** with `pgvector` | Consolidates relational financial time-series metrics (`NUMERIC`, `VARCHAR`) and high-dimensional vector embeddings into a single managed PostgreSQL instance, eliminating the need for a separate specialized vector database. |
| **Security & Cost Protection** | `slowapi` + `X-API-Key` | AWS WAF + API Gateway | Protects endpoints against denial-of-wallet loops and unauthorized access with IP-based rate limiting (10 req/min for chat) and API key verification. |
| **Real-Time Messaging** | **FastAPI WebSockets** | **FastAPI WebSockets** | Streams live ingestion progress, chunking statistics, and execution states directly to the client dashboard in real time. |
| **Application Layer** | **FastAPI** (Python 3.12, `uv`) | **FastAPI** (Multi-worker Uvicorn) | High-concurrency asynchronous REST & WebSocket gateway serving the dashboard, file uploads, agent routing, and health checks. |

---

## Autonomous Agent & Tool-Calling Pipeline

The autonomous research agent acts as an automated equity research associate, executing multi-turn reasoning and tool invocation across both Gemini and Bedrock:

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
                     Resolves CIK   Pulls 5-Year  Live Quote,   Reads historical
                     & Official     10-K SEC      P/E Ratio,    KPIs from
                     Ticker Symbol  Submissions   Analyst Target PostgreSQL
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
                      |  - Multi-Year Revenue, Margins & Cash Flow      |
                      |  - Critical Risks & Strategic Drivers (Item 1A) |
                      |  - Direct SEC EDGAR Accession Links             |
                      +-------------------------------------------------+
```

### Registered Tools
1. **`lookup_company_ticker`**: Analyzes natural language strings to match corporate names against public SEC registries, resolving tickers (e.g., `NVDA`) and zero-padded 10-digit CIK numbers (`0001045810`).
2. **`fetch_sec_10k_filings`**: Submits SEC-compliant HTTP requests with declared identity headers to retrieve historical filing metadata, filing dates, accession codes, and direct links to primary filing documents.
3. **`fetch_live_market_data`**: Queries Yahoo Finance in real time to fetch current stock price, regular market high/low, 52-week range, market capitalization, trailing & forward P/E, beta, 50-day and 200-day moving averages, and Wall Street analyst target consensus.
4. **`query_processed_metrics`**: Accesses previously extracted financial metrics from the relational database to synthesize multi-year performance trends.

*Fault-Tolerant Deterministic Fallback:* If cloud provider credentials or API quotas expire, the agent automatically activates a deterministic fallback engine to guarantee continuous, realistic analytical output for evaluation and testing.

---

## Unified Database Schema

The platform consolidates unstructured semantic vectors and structured financial statement metrics inside PostgreSQL:

### 1. Vector Store (`document_embeddings`)
Optimized for cosine similarity retrieval across corporate filings (dynamically supports 768-dim Gemini or 1536-dim Titan vectors):

```sql
CREATE TABLE document_embeddings (
    id SERIAL PRIMARY KEY,
    document_name VARCHAR(255) NOT NULL,
    chunk_text TEXT NOT NULL,
    chunk_metadata JSONB,
    embedding vector(768) NOT NULL, -- or vector(1536) for Bedrock Titan
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_document_embeddings_vector 
ON document_embeddings USING ivfflat (embedding vector_cosine_ops)
WITH (lists = 100);
```

### 2. Structured Financial Storage (`financial_metrics`)
Normalized balance sheet, income statement, and strategic disclosure metrics:

```sql
CREATE TABLE financial_metrics (
    id SERIAL PRIMARY KEY,
    company VARCHAR(100) NOT NULL,
    year INTEGER NOT NULL,
    revenue NUMERIC(15, 2),
    net_income NUMERIC(15, 2),
    operating_income NUMERIC(15, 2),
    cash_flow NUMERIC(15, 2),
    total_assets NUMERIC(15, 2),
    total_liabilities NUMERIC(15, 2),
    risk_factors JSONB,
    growth_drivers JSONB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_company_year UNIQUE (company, year)
);
```

---

## Security, Cost Protection & Governance (Tier 3)

Because LLM API endpoints can incur heavy compute costs if abused, the application implements strict defense-in-depth protections before exposing services publicly:

### 1. API Key Authentication (`X-API-Key`)
* All generative endpoints (`/api/chat`, `/chat`, and `/api/ingest`) require a valid `X-API-Key` HTTP header.
* In development mode, if `API_KEY` is not set in `.env`, the endpoint runs open for seamless local testing. In production, setting `API_KEY=your-secure-key` strictly protects inference endpoints.

### 2. Denial-of-Wallet Rate Limiting (`slowapi`)
* Prevents runaway scripts, scrapers, or DDoS attacks from exhausting API quotas.
* **Chat Route:** Capped at `10 requests/minute` per IP address.
* **Ingestion Route:** Capped at `20 requests/minute` per IP address.
* Automated HTTP 429 response formatting returns clear JSON error messages with retry guidance.

### 3. Production CORS Whitelisting
* Wildcard access (`allow_origins=["*"]`) is restricted in production.
* Whitelist allowed domains via `CORS_ORIGINS` in `.env` (e.g. `https://investor.yourdomain.com,http://localhost:8000`).

---

## Container Hardening & Runtime Optimization (Tier 4)

The production Docker container adheres to security best practices and high-throughput requirements:

* **Non-Root Execution:** The container creates a dedicated system group and user (`appuser:appgroup`, UID 1001) to ensure the service never runs as root, adhering to CIS Docker Benchmarks and enterprise Kubernetes security policies.
* **Multi-Worker Concurrency:** Runs Uvicorn with `--workers 2` to handle concurrent user chats and asynchronous document processing tasks simultaneously.
* **Structured Logging & Sentry APM:** Centralized logging module in [`backend/config/logging.py`](backend/config/logging.py) formats timestamped requests and integrates with Sentry for real-time error tracking when `SENTRY_DSN` is configured.

---

## Production CI/CD Pipeline (Tier 2)

Automated continuous integration and deployment pipeline defined in [`.github/workflows/deploy.yml`](.github/workflows/deploy.yml):

```
GitHub Push / PR to main
          â†“
Run Automated Tests (pytest tests/)
  - Unit tests for Ticker & SEC Tools
  - Yahoo Finance live market data tests
  - API Integration & Security header tests
          â†“
Build Docker Image Verification
  - Builds non-root container with multi-stage dependencies
          â†“
AWS ECR Push & Deployment Trigger
  - Authenticates via GitHub OIDC or AWS Secrets
  - Pushes hardened image to Amazon ECR (non-blocking if credentials omitted)
```

---

## Key Features & Capabilities

* **Dual-Provider Hybrid LLM Support:** Seamlessly switch between Google Gemini 2.5 Flash (free default) and Amazon Bedrock (Claude 3 Haiku).
* **360Â° Equity Analysis:** Combines official SEC EDGAR 10-K audited accounting figures with live Yahoo Finance stock quotes, valuation multiples, and Wall Street analyst targets.
* **Multi-Year Trend Analysis:** Compare revenue, profit margins, debt ratios, and operating cash flow across multi-year reporting cycles.
* **Semantic Document Search:** Locate exact disclosures, accounting policies, and footnotes using natural language queries powered by dense vector embeddings.
* **Grounded RAG Q&A:** Ask complex financial questions with answers supported by source chunk excerpts, company names, and filing years.
* **Automated Risk & Growth Extraction:** Automatically isolates Item 1A (Risk Factors) and Item 7 (MD&A) disclosures into structured key takeaways.
* **Executive Financial Dashboard:** A modern web interface featuring dynamic metric cards, comparative financial charts, and interactive document ingestion monitoring.
* **Real-Time Processing Feeds:** Live status updates during document parsing and ingestion via WebSockets.
* **Enterprise Security:** Protected with API key verification, rate limiting, and CORS whitelisting.

---

## Repository Structure

```
.
â”œâ”€â”€ .dockerignore                  # Docker build exclusion rules
â”œâ”€â”€ .env.example                   # Environment configuration template
â”œâ”€â”€ .gitignore                     # Git tracking exclusions
â”œâ”€â”€ CICD_Deployment_Guide.md       # Production CI/CD & GitHub Actions documentation
â”œâ”€â”€ deployment-Document.md         # AWS infrastructure provisioning specifications
â”œâ”€â”€ dockerfile                     # Hardened non-root production container definition
â”œâ”€â”€ instructions.md                # System engineering directives & specifications
â”œâ”€â”€ project_journey.md             # Architecture decisions and migration logs
â”œâ”€â”€ README.md                      # High-level architecture and platform guide
â”œâ”€â”€ requirements.txt               # Locked Python dependencies
â”œâ”€â”€ .github/                       # CI/CD Workflows
â”‚   â””â”€â”€ workflows/
â”‚       â””â”€â”€ deploy.yml             # Automated testing, container build & ECR deployment
â”œâ”€â”€ backend/                       # Python application core
â”‚   â”œâ”€â”€ agents/                    # Autonomous LLM research agents
â”‚   â”‚   â”œâ”€â”€ __init__.py
â”‚   â”‚   â””â”€â”€ research_agent.py      # Gemini & Bedrock 4-tool calling loop
â”‚   â”œâ”€â”€ config/                    # System configuration & environment settings
â”‚   â”‚   â”œâ”€â”€ __init__.py
â”‚   â”‚   â”œâ”€â”€ logging.py             # Centralized structured logging & Sentry setup
â”‚   â”‚   â””â”€â”€ settings.py            # Pydantic BaseSettings management
â”‚   â”œâ”€â”€ database/                  # PostgreSQL & pgvector data layer
â”‚   â”‚   â”œâ”€â”€ __init__.py
â”‚   â”‚   â”œâ”€â”€ create_table.py        # Table initialization & pgvector extension setup
â”‚   â”‚   â”œâ”€â”€ metrics.py             # Structured financial metrics query service
â”‚   â”‚   â”œâ”€â”€ postgres_sql.py        # SQLAlchemy engine & session factory
â”‚   â”‚   â””â”€â”€ save_metrics.py        # KPI persistence & metric parsing
â”‚   â”œâ”€â”€ ingestion/                 # Document intake & cloud triggers
â”‚   â”‚   â”œâ”€â”€ __init__.py
â”‚   â”‚   â”œâ”€â”€ document_parser.py     # PDF text & structure extraction
â”‚   â”‚   â”œâ”€â”€ s3_upload.py           # S3 raw document staging
â”‚   â”‚   â””â”€â”€ step_functions_trigger.py # Step Functions execution trigger
â”‚   â”œâ”€â”€ llm/                       # Cloud LLM client adapters
â”‚   â”‚   â”œâ”€â”€ __init__.py
â”‚   â”‚   â”œâ”€â”€ bedrock_client.py      # Bedrock Converse & Titan Embedding client
â”‚   â”‚   â”œâ”€â”€ client_factory.py      # Dynamic LLM provider factory (Gemini / Bedrock)
â”‚   â”‚   â””â”€â”€ gemini_client.py       # Google Gemini 2.5 Flash & text-embedding-004 client
â”‚   â”œâ”€â”€ rag/                       # Document intelligence & NLP processing
â”‚   â”‚   â”œâ”€â”€ __init__.py
â”‚   â”‚   â”œâ”€â”€ chunker.py             # Structure-aware financial document chunking
â”‚   â”‚   â””â”€â”€ kpi_extractor.py       # LLM-driven financial statement extraction
â”‚   â”œâ”€â”€ routes/                    # FastAPI API endpoints
â”‚   â”‚   â”œâ”€â”€ __init__.py
â”‚   â”‚   â”œâ”€â”€ chat.py                # Dual-mode RAG and agent research routing
â”‚   â”‚   â”œâ”€â”€ ingestion.py           # Document upload & ingestion trigger endpoints
â”‚   â”‚   â””â”€â”€ websocket.py           # Real-time WebSocket connection manager
â”‚   â”œâ”€â”€ tools/                     # Agent execution tools
â”‚   â”‚   â”œâ”€â”€ __init__.py
â”‚   â”‚   â”œâ”€â”€ sec_edgar_tool.py      # SEC EDGAR submissions API integration
â”‚   â”‚   â”œâ”€â”€ ticker_tool.py         # SEC CIK & ticker symbol resolver
â”‚   â”‚   â””â”€â”€ yahoo_finance_tool.py  # Live stock quotes, P/E & analyst consensus tool
â”‚   â”œâ”€â”€ vectorstore/               # High-dimensional similarity search
â”‚   â”‚   â”œâ”€â”€ __init__.py
â”‚   â”‚   â””â”€â”€ pgvector_store.py      # pgvector similarity search & chunk indexing
â”‚   â””â”€â”€ app.py                     # FastAPI application factory & dashboard mounting
â”œâ”€â”€ frontend/                      # Presentation layer
â”‚   â”œâ”€â”€ static/                    # CSS stylesheets, JavaScript modules, and assets
â”‚   â””â”€â”€ templates/                 # Jinja2 dashboard templates
â””â”€â”€ tests/                         # Automated test suite
    â”œâ”€â”€ test_agent_and_tools.py    # Unit tests for ticker, SEC, Yahoo Finance & agent
    â””â”€â”€ test_api.py                # Integration tests for REST endpoints, auth & rate limits
```

---

## Quickstart & Setup Guide (100% Free Zero-Cost Stack)

Follow these steps to run the complete platform locally using free Google Gemini 2.5 Flash, SEC EDGAR, and Yahoo Finance APIs without paying any subscription or cloud fees.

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
LLM_PROVIDER="gemini"

# Free Google AI Studio API Key (obtain free from https://aistudio.google.com/):
GEMINI_API_KEY="your-gemini-api-key-here"

# SEC EDGAR User-Agent (Required: Name + valid email address)
SEC_EDGAR_USER_AGENT="InvestorResearch sample.investor@example.com"

# Local or Cloud PostgreSQL Database:
DATABASE_URL="postgresql://postgres:postgres@localhost:5432/investor_db"

# Security & CORS (Optional for local development)
API_KEY=""  # Leave blank for local testing, or set a secure token for production
CORS_ORIGINS="http://localhost:8000,http://127.0.0.1:8000"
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

Verify the local instance:
* Open `http://localhost:8000` in your web browser.
* Confirm that the Investor Intelligence Dashboard renders with financial KPI metrics.
* Verify that the `/health` endpoint responds with HTTP 200 OK.
* Test document upload and chat response flows.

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

---

### Step 5: Monitor Pod Startup & Health Checks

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

1. **Continuous Deployment (CI/CD):** Automated GitHub Actions pipeline (`deploy.yml`) runs tests, builds containers, pushes to ECR, and executes rolling restarts.
2. **Denial-of-Wallet Protection:** Rate limits (10 req/min) on LLM routes protect against unauthorized budget exhaustion.
3. **Non-Root Container Security:** The service runs under unprivileged user `appuser` (UID 1001), mitigating container escape risks.
4. **Secrets Security:** Never store credentials in source code. Inject environment variables using AWS Secrets Manager or Kubernetes Secrets.
5. **HTTPS & Custom Domain:** Terminate TLS using AWS Certificate Manager (ACM) or an NGINX Ingress Controller.
6. **Private Networking:** Host PostgreSQL RDS inside isolated private VPC subnets with Security Group rules restricted solely to application containers.
