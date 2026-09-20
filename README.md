# AI-Powered Investor Intelligence Platform

<!-- <img width="1906" height="945" alt="RAGproject" src="https://github.com/user-attachments/assets/5024af81-e07e-47ed-a4ab-a40c439522f2" /> -->

An enterprise-grade, event-driven financial document intelligence and autonomous research platform. Built on an AWS-native, cost-optimized serverless foundation, the platform transforms complex 10-K annual reports, 10-Q quarterly filings, and proprietary corporate documents into structured investment insights, financial visualizations, and a grounded conversational AI interface.

---

## Architecture Overview

The platform uses a decoupled, event-driven architecture designed to minimize latency, avoid API rate limits, and provide real-time updates through asynchronous execution.

```
                           +-------------------------------------------------+
                           |                 User / Analyst                  |
                           +-------------------------------------------------+
                                      |                            |
                              (Manual PDF Upload)           (Agentic Inquiry)
                                      |                            |
                                      v                            v
                           +-------------------------------------------------+
                           |           FastAPI Gateway (backend/app.py)      |
                           +-------------------------------------------------+
                             /               |                           \
                            /                |                            \
                           v                 v                             v
           +------------------+   +--------------------+     +---------------------+
           | Ingestion Router |   | Real-time WebSocket|     | Dual-Mode Chat &    |
           | (/api/ingest)    |   | (/ws/status)       |     | Research Agent      |
           +------------------+   +--------------------+     +---------------------+
                     |                       ^                         |         |
                     v                       |                         |         v
             +---------------+               |             +---------------+  +-------------------+
             | Amazon S3 Raw |               |             | Ticker Tool   |  | SEC EDGAR Tool    |
             | Document Store|               |             | (CIK Resolver)|  | (10-K Submissions)|
             +---------------+               |             +---------------+  +-------------------+
                     |                       |                         ^         ^
                     v                       |                         |         |
             +--------------------+          |             +----------------------------------+
             | AWS Step Functions |----------+             |  Autonomous Research Agent       |
             | State Machine      | (Progress Streaming)   |  (Bedrock Claude 3 Haiku Converse|
             +--------------------+                        |   with Tool Calling Loop)        |
               /        |         \                        +----------------------------------+
              /         |          \                                   |
             v          v           v                                  |
     +---------+  +------------+  +-------------+                      |
     | PyMuPDF |  | Titan Text |  | Claude 3    |                      |
     | Parser  |  | Embeddings |  | Haiku (KPI) |                      |
     +---------+  +------------+  +-------------+                      |
          |             |                |                             |
          +-------------+----------------+                             |
                        |                                              |
                        v                                              v
      +-------------------------------------------------------------------------+
      |               Amazon RDS PostgreSQL (Single Unified Instance)           |
      |  +--------------------------------+  +-------------------------------+  |
      |  | document_embeddings (pgvector) |  | financial_metrics (SQL/JSONB) |  |
      |  |  - 1536-dim Titan Vector       |  |  - Revenue, Net Income        |  |
      |  |  - Cosine Distance Search (<=>)|  |  - Operating Cash Flow, Debt  |  |
      |  |  - Metadata Filter (Company/Yr)|  |  - Risks & Growth Drivers     |  |
      |  +--------------------------------+  +-------------------------------+  |
      +-------------------------------------------------------------------------+
```

---

## Dual-Ingestion Active Intelligence Pipeline

Standard Retrieval-Augmented Generation (RAG) applications force users to manually source, download, clean, and upload heavy financial PDFs. This platform goes beyond passive RAG by introducing an active, dual-pathway intake system:

### 1. Autonomous Agentic Retrieval (Public Companies)
* When an analyst queries a public firm (e.g., *"Give me a research report on Apple"* or *"Fetch Tesla's latest 10-K filings"*), the platform activates an **Autonomous Research Agent**.
* Powered by **Amazon Bedrock (Claude 3 Haiku)** utilizing the native Bedrock Converse Tool Calling protocol:
  * **Ticker & CIK Resolution:** [`ticker_tool.py`](backend/tools/ticker_tool.py) translates informal company names or market tickers into official 10-digit zero-padded SEC Central Index Keys (CIKs).
  * **SEC EDGAR Direct Ingestion:** [`sec_edgar_tool.py`](backend/tools/sec_edgar_tool.py) queries the official SEC Submissions API using compliant institutional headers to pull up to 5 consecutive years of official 10-K filings and metadata.
  * **Automated Filing Synthesis:** Filings are automatically processed through the ingestion pipeline to extract operational KPIs, balance sheet health, and executive management commentary without user intervention.

### 2. Manual Intake (Proprietary & Private Corporate Data)
* For confidential investment memos, M&A pitch books, private equity portfolio audits, or internal earnings releases, analysts can upload raw PDF documents directly via the dashboard or API.
* Documents are immediately staged in **Amazon S3** and queued into the asynchronous processing workflow.

---

## Core System Architecture & AWS Services

The platform replaces expensive, fragmented cloud stacks with an integrated, cost-optimized AWS architecture:

| Component | AWS Service | Role & Architectural Rationale |
| :--- | :--- | :--- |
| **Object Storage** | **Amazon S3** | Durable, cost-effective staging for raw 10-K/10-Q PDF documents and processed filing artifacts. Serves as the immutable source of truth for all corporate disclosures. |
| **Workflow Orchestration** | **AWS Step Functions** | Coordinates the multi-step asynchronous ingestion pipeline (PDF parsing $\rightarrow$ text chunking $\rightarrow$ Titan embedding generation $\rightarrow$ Claude KPI extraction $\rightarrow$ database commit). Sequentially paces multi-year downloads to respect external API rate limits. |
| **Generative LLM** | **Amazon Bedrock** (`anthropic.claude-3-haiku-20240307-v1:0`) | Drives the Autonomous Research Agent's tool calling loop, extracts structured financial metrics from dense MD&A text, and powers the Wall Street-grade financial analyst chat assistant. Claude 3 Haiku delivers near-instant response times at minimal cost. |
| **Vector Embeddings** | **Amazon Bedrock** (`amazon.titan-embed-text-v1/v2:0`) | Generates dense 1536-dimensional semantic embeddings for all document chunks to power fast, high-recall vector search across hundreds of pages of financial disclosures. |
| **Hybrid Database** | **Amazon RDS PostgreSQL** with `pgvector` | Consolidates relational financial time-series metrics (`NUMERIC`, `VARCHAR`) and high-dimensional vector embeddings into a single managed PostgreSQL instance, eliminating the need to maintain a separate specialized vector database. |
| **Real-Time Messaging** | **FastAPI WebSockets** | Streams live ingestion progress, chunking statistics, and Step Functions execution states directly to the client dashboard in real time. |
| **Application Layer** | **FastAPI** (Python 3.12, `uv`) | High-concurrency asynchronous REST & WebSocket gateway serving the dashboard, file uploads, agent routing, and health checks. |

---

## Autonomous Agent & Tool-Calling Pipeline

The autonomous research agent acts as an automated equity research associate, executing multi-turn reasoning and tool invocation via the Bedrock Converse API:

```
                      +---------------------------------------+
                      |         User Research Inquiry         |
                      | ("Give me a report on Tesla and Apple") |
                      +---------------------------------------+
                                          |
                                          v
                      +---------------------------------------+
                      |       Bedrock Converse Loop           |
                      |   (Claude 3 Haiku + Tool Config)      |
                      +---------------------------------------+
                                   /      |      \
                                  /       |       \
                                 v        v        v
           [lookup_company_ticker]  [fetch_sec_10k]  [query_processed_metrics]
                     |                     |                    |
                     v                     v                    v
              Resolves CIK &         Queries SEC EDGAR       Reads structured
              Stock Ticker           Submissions API         KPIs from PostgreSQL
                                 \         |         /
                                  \        |        /
                                   v       v       v
                      +---------------------------------------+
                      |   Context Aggregation & Reasoning     |
                      +---------------------------------------+
                                          |
                                          v
                      +---------------------------------------+
                      | Comprehensive Research Dossier        |
                      |  - Multi-Year Revenue & Net Income    |
                      |  - Operating Cash Flow & Balance Sheet|
                      |  - Critical Risks & Strategic Drivers |
                      |  - Direct SEC Accession Links         |
                      +---------------------------------------+
```

### Registered Tools
1. **`lookup_company_ticker`**: Analyzes natural language strings to match corporate names against public SEC registries, resolving tickers (e.g., `NVDA`) and zero-padded 10-digit CIK numbers (`0001045810`).
2. **`fetch_sec_10k_filings`**: Submits SEC-compliant HTTP requests with declared identity headers to retrieve historical filing metadata, filing dates, accession codes, and direct links to primary filing documents.
3. **`query_processed_metrics`**: Accesses previously extracted financial metrics from the relational database to synthesize multi-year performance trends.

*Fault-Tolerant Deterministic Fallback:* If cloud provider credentials or tokens expire, the agent activates a deterministic local fallback engine to ensure continuous operation for testing and offline analysis.

---

## Unified Database Schema

The platform consolidates unstructured semantic vectors and structured financial statement metrics inside PostgreSQL:

### 1. Vector Store (`document_embeddings`)
Optimized for cosine similarity retrieval across corporate filings:

```sql
CREATE TABLE document_embeddings (
    id SERIAL PRIMARY KEY,
    document_name VARCHAR(255) NOT NULL,
    chunk_text TEXT NOT NULL,
    chunk_metadata JSONB,
    embedding vector(1536) NOT NULL,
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

## Key Features & Capabilities

* **Multi-Year Trend Analysis:** Compare revenue, profit margins, debt ratios, and operating cash flow across multi-year cycles.
* **Semantic Document Search:** Locate exact disclosures, accounting policies, and footnotes using natural language queries powered by Bedrock Titan embeddings.
* **Grounded RAG Q&A:** Ask complex financial questions with answers generated by Claude 3 Haiku, supported by source chunk excerpts, company names, and filing years.
* **Automated Risk & Growth Extraction:** Automatically isolates Item 1A (Risk Factors) and Item 7 (MD&A) disclosures into structured key takeaways.
* **Executive Financial Dashboard:** A modern web interface featuring dynamic metric cards, comparative financial charts, and interactive document ingestion monitoring.
* **Real-Time Processing Feeds:** Live status updates during document parsing and ingestion via WebSockets.

---

## Repository Structure

```
.
├── .dockerignore                  # Docker build exclusion rules
├── .env.example                   # Environment configuration template
├── .gitignore                     # Git tracking exclusions
├── CICD_Deployment_Guide.md       # Production CI/CD & GitHub Actions documentation
├── deployment-Document.md         # AWS infrastructure provisioning specifications
├── dockerfile                     # Production container definition
├── instructions.md                # System engineering directives & specifications
├── project_journey.md             # Architecture decisions and migration logs
├── README.md                      # High-level architecture and platform guide
├── requirements.txt               # Locked Python dependencies
├── backend/                       # Python application core
│   ├── agents/                    # Autonomous LLM research agents
│   │   ├── __init__.py
│   │   └── research_agent.py      # Bedrock Converse tool-calling orchestration
│   ├── config/                    # System configuration & environment settings
│   │   ├── __init__.py
│   │   └── settings.py            # Pydantic BaseSettings management
│   ├── database/                  # PostgreSQL & pgvector data layer
│   │   ├── __init__.py
│   │   ├── create_table.py        # Table initialization & pgvector extension setup
│   │   ├── metrics.py             # Structured financial metrics query service
│   │   ├── postgres_sql.py        # SQLAlchemy engine & session factory
│   │   └── save_metrics.py        # KPI persistence & metric parsing
│   ├── ingestion/                 # Document intake & cloud triggers
│   │   ├── __init__.py
│   │   ├── document_parser.py     # PDF text & structure extraction
│   │   ├── s3_upload.py           # S3 raw document staging
│   │   └── step_functions_trigger.py # Step Functions execution trigger
│   ├── llm/                       # Cloud LLM client adapters
│   │   ├── __init__.py
│   │   └── bedrock_client.py      # Bedrock Converse & Titan Embedding client
│   ├── rag/                       # Document intelligence & NLP processing
│   │   ├── __init__.py
│   │   ├── chunker.py             # Structure-aware financial document chunking
│   │   └── kpi_extractor.py       # Claude-driven financial statement extraction
│   ├── routes/                    # FastAPI API endpoints
│   │   ├── __init__.py
│   │   ├── chat.py                # Dual-mode RAG and agent research routing
│   │   ├── ingestion.py           # Document upload & ingestion trigger endpoints
│   │   └── websocket.py           # Real-time WebSocket connection manager
│   ├── tools/                     # Agent execution tools
│   │   ├── __init__.py
│   │   ├── sec_edgar_tool.py      # SEC EDGAR submissions API integration
│   │   └── ticker_tool.py         # SEC CIK & ticker symbol resolver
│   ├── vectorstore/               # High-dimensional similarity search
│   │   ├── __init__.py
│   │   └── pgvector_store.py      # pgvector similarity search & chunk indexing
│   └── app.py                     # FastAPI application factory & dashboard mounting
├── frontend/                      # Presentation layer
│   ├── static/                    # CSS stylesheets, JavaScript modules, and assets
│   └── templates/                 # Jinja2 dashboard templates
└── tests/                         # Automated test suite
    ├── test_agent_and_tools.py    # Unit tests for ticker tool, SEC tool & agent
    └── test_api.py                # Integration tests for REST endpoints & chat
```

---

## Containerization, Deployment & Operations Guide

This section incorporates the complete step-by-step operational lifecycle for building, testing, containerizing, deploying, and managing the platform across container runtimes and Kubernetes/Cloud environments.

### Deployment Flow Architecture

```text
Local Application / Source
          ↓
Container Image Build (dockerfile)
          ↓
Container Registry (Amazon ECR / Cloud Registry)
          ↓
Runtime Hosting (AWS App Runner / ECS / Kubernetes)
          ↓
PostgreSQL + pgvector Database
          ↓
Public Ingress / Load Balancer (Port 80 → Port 8000)
          ↓
End-User Investor Intelligence Dashboard
```

---

### Step 1: Build Container Image Locally

Build the container image using the project's root `dockerfile`:

```bash
docker build -t invint:latest .
```

Verify that the image was created successfully:

```bash
docker images
```

*Expected Output:*
```text
REPOSITORY    TAG       IMAGE ID       SIZE
invint        latest    xxxxxxxxxxxx   ~450MB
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

Stop the local container:
```bash
Ctrl + C
```

---

### Step 3: Authenticate & Push to Container Registry

Authenticate your Docker client against your cloud container registry (e.g., Amazon ECR or Cloud Container Registry):

```bash
# Example for AWS ECR:
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin <account-id>.dkr.ecr.us-east-1.amazonaws.com

# Tag the local image with the remote registry URI:
docker tag invint:latest <registry-uri>/invint:v1

# Push the container image:
docker push <registry-uri>/invint:v1
```

Verify that the remote image repository lists your image tag:
```bash
# ECR validation:
aws ecr describe-images --repository-name invint --region us-east-1
```

---

### Step 4: Deploy Workload to Target Environment

#### Option A: Cloud Managed Containers (AWS App Runner / ECS)
Create an App Runner or ECS Fargate service pointing to `<registry-uri>/invint:v1`:
* Configure Port: `8000`
* Inject PostgreSQL, AWS region, and S3 environment variables.
* App Runner automatically provisions TLS certificates and a managed public URL.

#### Option B: Kubernetes Deployment (EKS / AKS)
Deploy the container onto a Kubernetes cluster using `kubectl`:

```bash
# Create application deployment
kubectl create deployment invint --image=<registry-uri>/invint:v1

# Verify deployment status
kubectl get deployments
```

*Expected Output:*
```text
NAME     READY   UP-TO-DATE   AVAILABLE   AGE
invint   1/1     1            1           30s
```

*Configuring Registry Pull Secrets (if required):*
```bash
kubectl create secret docker-registry registry-secret \
  --docker-server=<registry-uri> \
  --docker-username=<username> \
  --docker-password=<token-or-password>

# Patch default service account to use the secret:
kubectl patch serviceaccount default -p "{\"imagePullSecrets\": [{\"name\": \"registry-secret\"}]}"
```

---

### Step 5: Monitor Pod Startup & Health Checks

Track the container startup and pod lifecycle:

```bash
# List all pods
kubectl get pods

# Watch startup events in real time
kubectl get pods -w
```

*Expected Output:*
```text
NAME                      READY   STATUS    RESTARTS   AGE
invint-7d8b5c964b-abcde   1/1     Running   0          45s
```

---

### Step 6: Real-Time Application Logs & Inspection

Stream application logs to verify database connectivity and Bedrock model availability:

```bash
# View recent logs
kubectl logs <pod-name>

# Follow live output in real time
kubectl logs -f <pod-name>

# Inspect previous container instance logs (if crash-looping)
kubectl logs <pod-name> --previous

# Describe pod configuration and event log
kubectl describe pod <pod-name>
```

---

### Step 7: Expose Application via Load Balancer

Expose the container deployment through a public Load Balancer:

```bash
# Expose container port 8000 to public port 80
kubectl expose deployment invint --type=LoadBalancer --port=80 --target-port=8000

# Retrieve external IP or DNS hostname
kubectl get svc
```

*Expected Output:*
```text
NAME         TYPE           CLUSTER-IP     EXTERNAL-IP      PORT(S)        AGE
invint       LoadBalancer   10.0.123.45    20.xxx.xxx.xxx   80:31234/TCP   1m
kubernetes   ClusterIP      10.0.0.1       <none>           443/TCP        2d
```

Navigate to `http://<external-ip>` in your browser to access the production Investor Intelligence Platform.

---

### Common Operational & Troubleshooting Commands

```bash
# Node & Cluster Inspection
kubectl get nodes
kubectl describe node <node-name>

# Pod Diagnostics
kubectl get pods -o wide
kubectl describe pod <pod-name>
kubectl delete pod <pod-name>

# Workload Scaling & Restarts
kubectl scale deployment invint --replicas=3
kubectl rollout restart deployment/invint
kubectl rollout status deployment/invint

# Service & Networking Diagnostics
kubectl get svc invint
kubectl describe svc invint

# Complete Resource Teardown
kubectl delete service invint
kubectl delete deployment invint
kubectl delete all --all
```

---

### Production Hardening & Operational Best Practices

1. **Continuous Deployment (CI/CD):** Automated GitHub Actions pipeline to run tests, build containers, push to ECR, and execute rolling restarts.
2. **Secrets Security:** Never store credentials in source code. Inject environment variables using AWS Secrets Manager or Kubernetes Secrets.
3. **HTTPS & Custom Domain:** Terminate TLS using AWS Certificate Manager (ACM) or an NGINX Ingress Controller with Let's Encrypt certificates.
4. **Resilience & Autoscaling:** Configure Horizontal Pod Autoscaling (HPA) based on CPU/memory usage thresholds.
5. **Private Networking:** Host PostgreSQL RDS inside isolated private VPC subnets with Security Group rules restricted solely to application containers.
6. **Web Application Firewall (WAF):** Place AWS WAF in front of public load balancers to protect against DDoS and malicious traffic patterns.
