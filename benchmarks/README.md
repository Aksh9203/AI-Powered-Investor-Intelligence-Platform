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

Options: `--runs N` (default 5), `--seconds S` per HTTP load cell (default 5), `--sizes 1000,10000,100000`.

The result file records the machine: CPU model, logical cores, RAM, host OS, Docker version with the CPUs and memory its VM has, the containers' Python and Postgres versions, the git SHA and whether the tree was dirty, the date, the Docker VM's load average at start and end, and how many other containers were running. Containers run without `--cpus` or `--memory` limits, so they share whatever the Docker VM has.

## What each number means

Every cell is the median of the runs, with the min to max range across runs in brackets.

**Vector search.** p50 and p95 latency of `PgVectorStore.similarity_search` (backend/vectorstore/pgvector_store.py), called as the chat route calls it: no company or year filter, `k=4`. The table comes from the real schema in `backend/database/create_table.py`, filled with 1,000, 10,000 and 100,000 rows of random 1536-dimension vectors and roughly 1 KB of chunk text each (the chunker's chunk size). There is no vector index, because the schema ships without one. Each run is 20 queries with fresh random query vectors, after 2 warm-up queries. The query embedding comes from a stand-in that returns a random vector, so no Gemini call is timed. A result counts as wrong unless it has exactly 4 rows with distances in ascending order. That catches the text-search fallback, which also returns 4 rows but without distances. The JSON also holds an `EXPLAIN (ANALYZE, BUFFERS)` plan for each size and how many Postgres cores were busy.

**Upload accept latency.** p50 and p95 time from sending `POST /api/upload` with a small generated PDF (about 1 KB) to having read the whole response with its task id, in local mode with one worker. Each upload opens a fresh connection. Each run starts a fresh app container, because uploads are limited to 10 per minute per client and the limit is kept in process memory. The first upload of a run warms the process and is not timed; the next 9 are. After each response the script reads the task's status and then waits for it to finish before the next upload, so background processing never overlaps a timed request. Processing fails without a Gemini key; the result counts tasks that ended `failed`, `completed`, or neither within 30 seconds (`stuck`), with the failure reasons.

**HTTP throughput.** Successful (2xx) requests per second and p95 latency for `GET /health` and `GET /api/metrics` at 1, 10 and 50 concurrent keep-alive clients, with the app started as `--workers 1` and as `--workers 2` (the dockerfile ships `--workers 2`). Each cell runs 5 seconds after a warm-up. The worker counts alternate run by run so that other load on the machine hits both alike. `financial_metrics` is seeded with 8 rows, and each run checks that `/api/metrics` returns those 8 rows from the database rather than the built-in sample rows. Throughput counts only 2xx responses, because oha's own requests-per-second figure also counts refused connections. Each cell records the CPU cores that the app, Postgres and the load generator used (from each container's cgroup) and how many new Postgres sessions opened per 1,000 requests.

## What limits each number

LIMITERS_PLACEHOLDER

## What it does not measure

- LLM latency and cost. Embeddings, KPI extraction and chat answers need a Gemini or Bedrock key, which the benchmark never has. Those calls usually dominate real upload processing and chat latency.
- Full upload processing. Only the time to accept the upload is measured.
- An indexed vector search. The schema has no HNSW or IVFFlat index, so these numbers describe a sequential scan.
- Production hardware. The numbers come from one developer machine running Docker, with the client, app and database sharing it, and no network between them.
- WebSocket progress streaming, the dashboard page, the research agent, and AWS mode (S3 and Step Functions).
