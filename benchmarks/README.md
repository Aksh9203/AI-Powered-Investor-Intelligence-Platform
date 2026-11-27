# Benchmarks

```
python benchmarks/run.py
```

Needs Docker (running) and any Python 3.9 or newer. The script uses only the standard library, so there is nothing to install. It takes about 15 minutes and works the same from Git Bash, PowerShell or a Linux shell.

It is a Python script rather than a `docker compose` file because compose cannot remove its own containers when a run fails, cannot restart the app with a different worker count partway through, and cannot see the host's OS, RAM or git commit.

## What it does

1. Builds the app image from the repo's `dockerfile` (`bench-app`), plus `bench-loadgen`, which is that image with the [oha](https://github.com/hatoo/oha) HTTP load generator added.
2. Creates an `--internal` Docker network (`bench-net`) with no route to the internet and no host ports. Starts `pgvector/pgvector:pg16` (`bench-pg`), the app (`bench-app`) and the load generator (`bench-loadgen`) on it. No container gets AWS credentials, a Gemini key or any other key.
3. Runs the three measurements below, repeating each 5 times.
4. Removes every `bench-*` container, the network and both images, whether the run succeeds, fails or is stopped with Ctrl+C.
5. Writes `benchmarks/results/<date>-<short sha>.json` (every run and sample) and a `.md` summary next to it.

The app container gets `RATE_LIMIT_PER_MINUTE=100000000/minute`. The load generator is one client address, so the default limit of 30 requests per minute would otherwise answer most `/api/metrics` requests with 429 (`/health` has no limit). The upload route's own limit of 10 per minute still applies. The app you run yourself keeps its limits. The committed results come from commit dd60290, before the app applied `RATE_LIMIT_PER_MINUTE` to `/api/metrics`, so they describe that route with no rate limit.

Options: `--runs N` (default 5), `--seconds S` per HTTP load cell (default 5), `--sizes 1000,10000,100000`.

The result file records the machine: CPU model, logical cores, RAM, host OS, Docker version with the CPUs and memory its VM has, the containers' Python and Postgres versions, the git SHA and whether the tree was dirty, the date, the Docker VM's load average at start and end, and how many other containers were running. Containers run without `--cpus` or `--memory` limits, so they share whatever the Docker VM has.

## What each number means

Every cell is the median of the runs, with the min to max range across runs in brackets.

**Vector search.** p50 and p95 latency of `PgVectorStore.similarity_search` (backend/vectorstore/pgvector_store.py), called as the chat route calls it: no company or year filter, `k=4`. The table comes from the real schema in `backend/database/create_table.py`, filled with 1,000, 10,000 and 100,000 rows of random 1536-dimension vectors and roughly 1 KB of chunk text each (the chunker's chunk size). There is no vector index, because the schema ships without one. Each run is 20 queries with fresh random query vectors, after 2 warm-up queries. The query embedding comes from a stand-in that returns a random vector, so no Gemini call is timed. A result counts as wrong unless it has exactly 4 rows with distances in ascending order. That catches the text-search fallback, which also returns 4 rows but without distances. The JSON also holds an `EXPLAIN (ANALYZE, BUFFERS)` plan for each size and how many Postgres cores were busy.

**Upload accept latency.** p50 and p95 time from sending `POST /api/upload` with a small generated PDF (about 1 KB) to having read the whole response with its task id, in local mode with one worker. Each upload opens a fresh connection. Each run starts a fresh app container, because uploads are limited to 10 per minute per client and the limit is kept in process memory. The first upload of a run warms the process and is not timed; the next 9 are. After each response the script reads the task's status and then waits for it to finish before the next upload, so background processing never overlaps a timed request. Processing fails without a Gemini key; the result counts tasks that ended `failed`, `completed`, or neither within 30 seconds (`stuck`), with the failure reasons.

**HTTP throughput.** Successful (2xx) requests per second and p95 latency for `GET /health` and `GET /api/metrics` at 1, 10 and 50 concurrent keep-alive clients, with the app started as `--workers 1` and as `--workers 2` (the dockerfile ships `--workers 2`). Each cell runs 5 seconds after a warm-up. The worker counts alternate run by run so that other load on the machine hits both alike. `financial_metrics` is seeded with 8 rows, and each run checks that `/api/metrics` returns those 8 rows from the database rather than the built-in sample rows. Throughput counts only 2xx responses, because oha's own requests-per-second figure also counts refused connections. Each cell records the CPU cores that the app, Postgres and the load generator used (from each container's cgroup) and how many new Postgres sessions opened per 1,000 requests.

## What limits each number

This section reads the committed run, [results/2026-11-23-dd60290.md](results/2026-11-23-dd60290.md), measured at commit dd60290 on an Intel Core Ultra 9 185H laptop with 22 logical cores. The search, upload and database code has changed since that commit, and the benchmark has not been run again. On another machine, the cores and sessions columns in your own result file show whether the same limiters apply.

**Vector search: a sequential scan of every row, on Postgres CPU.** With no index, every query computes the cosine distance to all stored vectors. At 1,000 and 10,000 rows, one Postgres process does the work (0.74 and 0.94 cores busy), and the time grows with the row count: 9.7 ms, then 65 ms. At 100,000 rows the planner switches to a parallel scan with 2 workers, which is Postgres's default cap (`max_parallel_workers_per_gather = 2`). About 3 cores are busy and p50 is 189 ms, 2.9 times the 10,000-row time for 10 times the rows. The 100,000-row table is 0.95 GB, larger than the default 128 MB `shared_buffers`, so each query also reads about 115,000 blocks from outside Postgres's cache. At 0.9 GB in 0.19 s, those reads must come from the OS page cache, not disk (inferred). Postgres execution time in the EXPLAIN plan accounts for nearly all of the latency the app sees (8.1 ms in the plan against a 9.7 ms p50 at 1,000 rows, 190 ms against 189 ms at 100,000). These settings are untuned on purpose because they are what ships. An HNSW or IVFFlat index, or more parallel workers, would change these numbers, and none of them is measured here.

**Upload accept latency: one request's own work, with the split between its steps not profiled.** One client sends one upload at a time to an idle server, so this is latency, not throughput. The timed path parses the multipart body, inserts the task row in a worker thread, writes the file to local disk and returns JSON. Which step dominates the roughly 10 ms is not profiled, so treat the number as end-to-end only. The timed region ends at the response. Right after the response, all 50 tasks were still `queued`, `parsing` or `extracting_kpis`, and all 50 later ended `failed` for the expected reason, a missing Gemini key. None were stuck.

**HTTP throughput: the database connection pool, then Python worker processes.** `backend/database/postgres_sql.py` creates its engine with SQLAlchemy's default pool, 5 connections per process. `DB_POOL_SIZE` exists in settings, but nothing reads it. Once more than 5 requests in one process need a connection at the same time, the extra requests open a brand-new Postgres connection and close it afterwards. That shows up as new Postgres sessions: none per 1,000 requests at 10 clients with 2 workers (10 pooled connections), 140 to 150 at 10 clients with 1 worker, and 230 to 250 at 50 clients with either worker count. Throughput falls from 10 to 50 clients in every configuration, while Postgres CPU rises from 0.5 to 0.9 cores to 1.3 to 2.5. At 1 client, both worker counts give about 540 requests per second for `/health`. That figure is one client's round trip, not server capacity. A single worker process tops out at about 680 requests per second on `/health`. Two workers give 2.1 times that at 10 clients, because each process runs Python with one interpreter lock. The load generator used at most 0.2 of the Docker VM's 22 cores, and all containers together used at most about 7, so neither the load generator nor the machine saturated first.

## What it does not measure

- LLM latency and cost. Embeddings, KPI extraction and chat answers need a Gemini key, which the benchmark never has. Those calls usually dominate real upload processing and chat latency.
- Full upload processing. Only the time to accept the upload is measured.
- An indexed vector search. The schema has no HNSW or IVFFlat index, so these numbers describe a sequential scan.
- Production hardware. The numbers come from one developer machine running Docker, with the client, app and database sharing it, and no network between them.
- WebSocket progress streaming, the dashboard page, the research agent, and AWS mode (S3 and Step Functions).
