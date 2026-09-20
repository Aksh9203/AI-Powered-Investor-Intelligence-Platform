# Project Journey: AI-Powered Investor Intelligence Platform

> **From Passive RAG to Active Autonomous Financial Intelligence:** An Architectural Evolution and Engineering Log

---

## Executive Summary

The **AI-Powered Investor Intelligence Platform** was conceived to solve a critical limitation in financial document analysis: while traditional Retrieval-Augmented Generation (RAG) tools can answer questions about documents a user manually uploads, they remain fundamentally *passive*. In real-world capital markets, investment analysts and equity researchers spend hours discovering, downloading, and formatting SEC filings across multi-year reporting cycles before analysis can even begin.

This journey log documents the strategic decisions, architectural milestones, and engineering solutions that transformed a legacy reference concept into a production-grade, event-driven **Dual-Ingestion Active Intelligence Platform** powered by Amazon Web Services (AWS) and modern agentic AI.

---

## The Strategic Architecture Pivot

### The Starting Point: Legacy Cloud Reference
The initial architectural blueprint relied on a fragmented, multi-vendor cloud setup:
* **LLM Engine:** Azure OpenAI (GPT-4 / GPT-3.5)
* **Search Engine:** Azure AI Search
* **Database:** Azure SQL Database
* **Orchestration:** Manual synchronous pipeline
* **Deployment:** Azure Kubernetes Service (AKS)

### The Pivot: Cost-Optimized, Event-Driven AWS Architecture
To achieve near-instant inference speed, reduce operational cloud expenditure by over 70%, and support autonomous agentic workflows, the platform was migrated to an AWS-native stack:

| Component | Legacy Reference | Modernized AWS Architecture | Key Engineering Benefit |
| :--- | :--- | :--- | :--- |
| **Generative LLM** | Azure OpenAI GPT-4 | **Amazon Bedrock (Claude 3 Haiku)** | Sub-second latency, native tool calling via Converse API, lowest token cost. |
| **Embeddings** | Azure OpenAI text-embedding-ada-002 | **Amazon Bedrock (Titan Embeddings v2)** | 1536-dimensional dense vector embeddings with zero vendor lock-in. |
| **Vector & Relational Store** | Split (Azure AI Search + Azure SQL) | **Amazon RDS PostgreSQL + `pgvector`** | Unified database instance eliminating dual-database synchronization overhead. |
| **Object Storage** | Local / Azure Blob | **Amazon S3** | Durable, immutable raw PDF intake and document staging. |
| **Pipeline Orchestration** | Synchronous REST calls | **AWS Step Functions** | Asynchronous, resilient state machine preventing timeouts on heavy filings. |
| **Live User Feedback** | Polling endpoints | **FastAPI WebSockets** | Real-time event streaming during long-running ingestion. |
| **Tooling & Environment** | Standard pip / conda | **Astral `uv` (Python 3.12)** | 10x faster deterministic dependency resolution and reproducible builds. |

---

## Key Innovation: The Dual-Ingestion Active Pipeline

During Phase 1 planning, we identified that an investor intelligence platform must handle two fundamentally distinct corporate data sources:

```text
                           +---------------------------------------------------+
                           |            Dual-Ingestion Intake System           |
                           +---------------------------------------------------+
                                            /                 \
                                           /                   \
                                          v                     v
                        +----------------------+    +-----------------------+
                        |  Autonomous Agent    |    |  Manual Upload Portal |
                        |  (Public Companies)  |    |  (Private / M&A Data) |
                        +----------------------+    +-----------------------+
                                  |                             |
                       Resolves CIK & Ticker          Uploads proprietary
                       Queries SEC EDGAR API          PDF via Web Dashboard
                       Pulls 5-Year 10-Ks                       |
                                  \                             /
                                   \                           /
                                    v                         v
                           +---------------------------------------------------+
                           |       Unified Asynchronous Ingestion Engine       |
                           |   (S3 -> Step Functions -> Parser -> pgvector)    |
                           +---------------------------------------------------+
```

1. **Autonomous Public Research:** Instead of searching EDGAR manually, an analyst types *"Give me a research dossier on Tesla and Apple"*. The agent autonomously resolves tickers to official SEC CIKs, interfaces directly with the SEC EDGAR Submissions API, downloads up to 5 consecutive years of 10-K filings, and kicks off parsing and extraction.
2. **Confidential Proprietary Intake:** For pitch books, private equity portfolio audits, and internal M&A valuation memos, analysts drag and drop PDFs directly into the platform.

Both ingestion vectors funnel into the same standardized vector and relational schemas.

---

## Detailed Chronological Milestones

### Phase 1: Problem Definition & Architecture Strategy
* **Status:** `Completed`
* **Objective:** Define real-world requirements for financial statement analysis beyond basic document chat.
* **Key Decisions:**
  * Selected annual reports (Form 10-K) and quarterly reports (Form 10-Q) as primary targets.
  * Formulated the Dual-Ingestion strategy: Agentic SEC EDGAR fetching + Manual document intake.
  * Replaced split vector/relational databases with a single PostgreSQL instance using `pgvector`.

---

### Phase 2: Modern Python Environment & Dependency Locking
* **Status:** `Completed`
* **Objective:** Establish a high-performance, deterministic development environment.
* **Activities:**
  * Adopted Astral `uv` for blazing-fast virtual environment creation and package management under Python 3.12.
  * Locked core production dependencies: `fastapi`, `uvicorn`, `boto3`, `sqlalchemy`, `pgvector`, `psycopg2-binary`, `pymupdf`, `jinja2`, and `httpx`.
  * Configured `.env.example` templates covering AWS region parameters, Bedrock model IDs, PostgreSQL connection parameters, and SEC compliance headers.

---

### Phase 3: Relational & Vector Data Modeling (PostgreSQL + `pgvector`)
* **Status:** `Completed`
* **Objective:** Consolidate high-dimensional vector embeddings and structured accounting metrics in a unified database.
* **Deliverables:**
  * [`backend/database/postgres_sql.py`](backend/database/postgres_sql.py): Robust SQLAlchemy engine with automatic URL password escaping, connection pooling, and configurable SSL modes.
  * [`backend/database/create_table.py`](backend/database/create_table.py): Automated DDL execution for `CREATE EXTENSION IF NOT EXISTS vector` and schema provisioning.
  * [`document_embeddings`](backend/vectorstore/pgvector_store.py): Table storing chunk text, document name, metadata, and 1536-dimensional Titan vectors with IVFFlat cosine indexing.
  * [`financial_metrics`](backend/database/metrics.py): Table storing company, year, Revenue, Net Income, Operating Cash Flow, Total Assets/Liabilities, and JSONB `risk_factors` and `growth_drivers`.
  * [`backend/database/save_metrics.py`](backend/database/save_metrics.py): High-resilience financial metric parser handling formatted monetary values (`$383.29B`), raw integers, and accounting parenthetical negatives `(1,234.50)`.

---

### Phase 4: Document Parsing & S3 Cloud Staging
* **Status:** `Completed`
* **Objective:** Transform complex multi-page financial PDFs into clean, structured text representations.
* **Deliverables:**
  * [`backend/ingestion/document_parser.py`](backend/ingestion/document_parser.py): PyMuPDF (`fitz`) engine extracting document layout, page boundaries, and section headers.
  * [`backend/ingestion/s3_upload.py`](backend/ingestion/s3_upload.py): Asynchronous S3 document staging storing raw files under `raw_filings/{company}/{year}/`.
  * [`backend/ingestion/step_functions_trigger.py`](backend/ingestion/step_functions_trigger.py): Boto3 state machine trigger orchestrating multi-step background processing.

---

### Phase 5: Financial Chunking & Bedrock Titan Embeddings
* **Status:** `Completed`
* **Objective:** Slice lengthy financial disclosures into semantically coherent segments and generate embeddings.
* **Deliverables:**
  * [`backend/rag/chunker.py`](backend/rag/chunker.py): Structure-aware text chunker with configurable token windows and overlap to ensure financial tables and footnote contexts remain unbroken.
  * [`backend/llm/bedrock_client.py`](backend/llm/bedrock_client.py): Unified Bedrock client invoking `amazon.titan-embed-text-v1/v2:0` for embedding generation with automated dimension normalization.

---

### Phase 6: Automated KPI Extraction & Disclosure Analysis
* **Status:** `Completed`
* **Objective:** Extract audited financial figures and strategic narrative disclosures using LLMs.
* **Deliverables:**
  * [`backend/rag/kpi_extractor.py`](backend/rag/kpi_extractor.py): Zero-shot financial extraction prompt powered by Claude 3 Haiku that reliably parses Item 1A (Risk Factors), Item 7 (MD&A), and Consolidated Financial Statements.
  * Automated JSON schema enforcement ensuring clean insertion into the `financial_metrics` table.

---

### Phase 7: SEC EDGAR Integration & Autonomous Research Agent
* **Status:** `Completed`
* **Objective:** Build an autonomous equity research agent capable of executing multi-turn reasoning and tool invocation.
* **Deliverables:**
  * [`backend/tools/ticker_tool.py`](backend/tools/ticker_tool.py): Fast company-to-CIK resolution using offline mappings of Fortune 500 / tech leaders with fallback to the SEC official JSON database.
  * [`backend/tools/sec_edgar_tool.py`](backend/tools/sec_edgar_tool.py): Direct SEC EDGAR Submissions API client adhering to institutional User-Agent declaration standards (`User-Agent: SampleCompany AdminContact@domain.com`).
  * [`backend/agents/research_agent.py`](backend/agents/research_agent.py): Full Bedrock Converse Tool Calling loop coordinating `lookup_company_ticker`, `fetch_sec_10k_filings`, and `query_processed_metrics`.
  * **Deterministic Fallback Engine:** Built-in resilience guaranteeing continuous analytical output even when AWS credentials or temporary network sessions expire.

---

### Phase 8: Dual-Mode Conversational Gateway
* **Status:** `Completed`
* **Objective:** Expose a unified conversational API that intelligently handles both live web research and grounded document QA.
* **Deliverables:**
  * [`backend/routes/chat.py`](backend/routes/chat.py): Dual-mode routing that analyzes user queries:
    * *Agentic Research Route:* Triggered for broad research ("Give me a report on Tesla", "Fetch 10-K filings").
    * *Grounded RAG Route:* Performs cosine similarity search across `document_embeddings` and injects exact context excerpts into Claude 3 Haiku.
  * Supported across both `/api/chat` and `/chat` for frontend and external client compatibility.

---

### Phase 9: Real-Time Event Streaming & Executive Dashboard
* **Status:** `Completed`
* **Objective:** Provide analysts with an intuitive, executive-grade dashboard and real-time processing visibility.
* **Deliverables:**
  * [`backend/routes/websocket.py`](backend/routes/websocket.py): WebSockets connection manager streaming live progress notifications during multi-step ingestion.
  * [`frontend/templates/dashboard.html`](frontend/templates/dashboard.html): High-fidelity financial dashboard featuring KPI metric summary cards, comparative performance charts, risk/growth breakdown panels, and an interactive analyst chatbot.

---

### Phase 10: Containerization, Automated Verification & Documentation
* **Status:** `Completed`
* **Objective:** Containerize the application and achieve 100% automated test verification.
* **Deliverables:**
  * [`dockerfile`](dockerfile): Production-ready multi-stage container running `backend.app:app` on port 8000.
  * [`tests/test_agent_and_tools.py`](tests/test_agent_and_tools.py): Unit test suite verifying ticker resolution, SEC tool queries, and Bedrock agent fallback.
  * [`tests/test_api.py`](tests/test_api.py): Integration test suite verifying `/health`, `GET /`, `/api/metrics`, `/chat` agent mode, and `/api/chat` RAG mode.
  * [`README.md`](README.md): Comprehensive system architecture, data flows, database DDL schemas, and deployment operations guide.

---

## Architectural Lessons & Key Insights

1. **Consolidated Databases Outperform Split Architectures for Financial RAG:**
   Separating vector search (e.g., Azure AI Search) from relational time-series databases (e.g., Azure SQL) created synchronization drift and double billing. Consolidating both into PostgreSQL with `pgvector` drastically simplified the data architecture while enabling single-query hybrid search (filtering by company/year while searching vector similarity).

2. **Claude 3 Haiku Delivers Optimal Economics for Document Intelligence:**
   Processing hundreds of pages of financial disclosures requires substantial token throughput. Claude 3 Haiku provided near-instant responses with sub-dollar costs per company report, matching the accuracy of larger models when guided by precise system prompts.

3. **Active Agentic Retrieval Eliminates User Friction:**
   Standard RAG applications fail in enterprise settings when users find the manual document upload process tedious. Giving the agent the autonomous ability to fetch filings directly from SEC EDGAR transforms the user experience from a passive document reader into an automated equity analyst.

4. **Deterministic Fallbacks Guarantee High Availability:**
   Cloud AI APIs and network-bound tools can encounter rate limits or credential expiration. Embedding deterministic local fallbacks into the agent ensures the platform remains operational and testable under all conditions.
