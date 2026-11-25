"""Reproducible benchmarks: `python benchmarks/run.py`. Needs only Docker and Python 3.9+ (stdlib).

The host side builds the images, starts Postgres, the app and a load generator on an internal Docker
network, records the machine, and always tears everything down. Subcommands starting with `_` run
inside the load-generator container (the app image plus oha), where the backend package imports.
"""
import argparse
import datetime
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

PREFIX = "bench"
NET, PG, APP, LOADGEN = f"{PREFIX}-net", f"{PREFIX}-pg", f"{PREFIX}-app", f"{PREFIX}-loadgen"
APP_IMAGE, LOADGEN_IMAGE = f"{PREFIX}-app", f"{PREFIX}-loadgen"
PG_IMAGE = "pgvector/pgvector:pg16"
OHA_IMAGE = "ghcr.io/hatoo/oha:1.14.0"
APP_URL = f"http://{APP}:8000"
K = 4  # backend/routes/chat.py calls similarity_search with k=4
DIM = 1536
METRIC_ROWS = [(c, y) for c in ("Tesla", "Apple", "Microsoft", "Alphabet") for y in (2022, 2023)]
CONTAINER_ENV = {
    "DATABASE_URL": f"postgresql://postgres:bench@{PG}:5432/postgres",
    # No credentials or keys reach any container; the network is --internal as well.
    "AWS_EC2_METADATA_DISABLED": "true",
    "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent",
    "AWS_CONFIG_FILE": "/nonexistent",
    "GEMINI_API_KEY": "",
    # The load generator is one client IP; without this the global API limit returns 429s and the HTTP cells time the limiter.
    "RATE_LIMIT_PER_MINUTE": "100000000/minute",
}
REPO = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- statistics (host and container)

def pct(values, q):
    """q-th percentile (1-99), linear interpolation between closest ranks."""
    return values[0] if len(values) == 1 else statistics.quantiles(values, n=100, method="inclusive")[q - 1]


def spread(values):
    """Median and min-to-max range of one number across repeated runs."""
    return {"median": statistics.median(values), "min": min(values), "max": max(values), "runs": len(values)}


def summarize(runs, keys):
    return {key: spread([run[key] for run in runs]) for key in keys}


def oha_cell(report):
    """Normalizes one oha JSON report. Throughput counts 2xx responses only: oha's own requestsPerSec counts refusals too."""
    codes = {int(code): n for code, n in report["statusCodeDistribution"].items()}
    ok = sum(n for code, n in codes.items() if 200 <= code < 300)
    seconds = report["summary"]["total"]
    p95 = report["latencyPercentiles"]["p95"]
    return {
        "ok": ok,
        "non_2xx": sum(codes.values()) - ok,
        "errors": sum(report["errorDistribution"].values()),
        "seconds": seconds,
        "rps": ok / seconds,
        "p95_ms": None if p95 is None else p95 * 1000,
    }


# ---------------------------------------------------------------- inside the load-generator container

def _wait_for_app():
    import urllib.request
    deadline = time.time() + 90
    while True:
        try:
            with urllib.request.urlopen(f"{APP_URL}/health", timeout=5) as resp:
                if json.load(resp).get("database_connected"):
                    return {"ready": True}
        except OSError:
            pass
        if time.time() > deadline:
            raise SystemExit("app did not report database_connected within 90 s")
        time.sleep(0.5)


def _check_app():
    """Proves /api/metrics reads the seeded rows from Postgres, not the built-in sample rows."""
    import urllib.request
    with urllib.request.urlopen(f"{APP_URL}/api/metrics", timeout=10) as resp:
        rows = json.load(resp)
    return {"metrics_rows": len(rows), "sources": sorted({r["source"] for r in rows})}


def _info():
    def first(path, prefix):
        for line in Path(path).read_text().splitlines():
            if line.startswith(prefix):
                return line.split(":", 1)[1].strip()
    return {
        "cpu_model": first("/proc/cpuinfo", "model name"),
        "cores_visible": os.cpu_count(),
        "mem_total_kb": int(first("/proc/meminfo", "MemTotal").split()[0]),
        "loadavg": Path("/proc/loadavg").read_text().split()[:3],
        "uptime_s": float(Path("/proc/uptime").read_text().split()[0]),
        "kernel": platform.release(),
        "python": platform.python_version(),
    }


def _seed_metrics():
    from backend.database.create_table import create_tables
    from backend.database.save_metrics import save_metrics
    create_tables()
    for company, year in METRIC_ROWS:
        save_metrics(company=company, year=year, metrics={
            "revenue": 1.0e11, "net_income": 1.0e10, "operating_income": 2.0e10, "cash_flow": 1.5e10,
            "total_assets": 3.0e11, "total_liabilities": 1.0e11,
            "risk_factors": ["Supply chain"], "growth_drivers": ["Cloud"],
        })
    return {"seeded": len(METRIC_ROWS)}


def _vector_seed(rows):
    """Grows document_embeddings to `rows` rows of random 1536-d vectors, ~1 KB chunk text each (the chunker's size)."""
    from sqlalchemy import text
    from backend.database.create_table import create_tables
    from backend.database.postgres_sql import get_engine
    create_tables()
    engine = get_engine()
    t0 = time.perf_counter()
    with engine.begin() as conn:
        have = conn.execute(text("SELECT count(*) FROM document_embeddings")).scalar()
        conn.execute(text(f"""
            INSERT INTO document_embeddings (document_name, chunk_text, chunk_metadata, embedding)
            SELECT 'bench-doc-' || g, repeat('Revenue grew on strong demand. ', 32),
                   jsonb_build_object('company', 'BenchCo', 'year', '2023', 'chunk_index', g),
                   (SELECT array_agg(random() * 2 - 1) FROM generate_series(1, {DIM}) WHERE g > 0)::vector
            FROM generate_series(:start, :stop) AS g
        """), {"start": have + 1, "stop": rows})
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("VACUUM ANALYZE document_embeddings"))
        count = conn.execute(text("SELECT count(*) FROM document_embeddings")).scalar()
        size = conn.execute(text("SELECT pg_total_relation_size('document_embeddings')")).scalar()
    if count != rows:
        raise SystemExit(f"expected {rows} rows, found {count}")
    return {"rows": count, "table_bytes": size, "seed_s": time.perf_counter() - t0}


def _vector_query(runs, queries):
    """Times PgVectorStore.similarity_search as the chat route calls it (no filters, k=4)."""
    import random
    from sqlalchemy import text
    from backend.vectorstore import pgvector_store

    class RandomEmbedder:
        # shortcut: a random query vector stands in for a Gemini embedding; the scan costs the same for any vector
        def get_embedding(self, _text):
            return [random.uniform(-1, 1) for _ in range(DIM)]

    pgvector_store.get_llm_client = RandomEmbedder
    store = pgvector_store.PgVectorStore()
    for _ in range(2):
        store.similarity_search("warm-up", k=K)
    results = []
    t_start = time.perf_counter()
    for _ in range(runs):
        latencies, errors, wrong = [], 0, 0
        for _ in range(queries):
            t0 = time.perf_counter()
            try:
                found = store.similarity_search("benchmark query", k=K)
            except Exception:
                errors += 1
                continue
            latencies.append((time.perf_counter() - t0) * 1000)
            distances = [row.get("distance") for row in found]
            # The text fallback also returns k rows, but without distances: count it as wrong, not as a vector search.
            if len(found) != K or None in distances or distances != sorted(distances):
                wrong += 1
        results.append({"p50_ms": pct(latencies, 50), "p95_ms": pct(latencies, 95), "queries": len(latencies),
                        "errors": errors, "wrong_results": wrong})
    timed_s = time.perf_counter() - t_start
    vec = "[" + ",".join(str(random.uniform(-1, 1)) for _ in range(DIM)) + "]"
    with store._get_engine().connect() as conn:
        plan = [r[0][:120] for r in conn.execute(text(
            "EXPLAIN (ANALYZE, BUFFERS) SELECT id FROM document_embeddings ORDER BY embedding <=> :e LIMIT 4"), {"e": vec})]
    return {"runs": results, "timed_s": timed_s, "explain": plan}


def _upload(uploads):
    """Times POST /api/upload until its response is read, one fresh connection per upload, then follows each task."""
    import http.client
    import uuid
    import fitz  # pymupdf, installed in the app image

    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "BenchCo Annual Report 2023\nTotal revenue was $1.2 billion.")
    pdf = doc.tobytes()

    def task(task_id):
        conn = http.client.HTTPConnection(APP, 8000, timeout=10)
        conn.request("GET", f"/api/tasks/{task_id}")
        row = json.loads(conn.getresponse().read())
        conn.close()
        return row["status"], row.get("message")

    samples = []
    for i in range(uploads):
        boundary = uuid.uuid4().hex
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="bench-{i}.pdf"\r\n'
                f"Content-Type: application/pdf\r\n\r\n").encode() + pdf + f"\r\n--{boundary}--\r\n".encode()
        conn = http.client.HTTPConnection(APP, 8000, timeout=30)
        t0 = time.perf_counter()
        conn.request("POST", "/api/upload", body, {"Content-Type": f"multipart/form-data; boundary={boundary}"})
        resp = conn.getresponse()
        payload = resp.read()
        accept_ms = (time.perf_counter() - t0) * 1000
        conn.close()
        sample = {"status_code": resp.status, "accept_ms": accept_ms}
        if resp.status == 200:
            task_id = json.loads(payload)["task_id"]
            final, message = task(task_id)
            sample["status_after_response"] = final
            t1 = time.perf_counter()
            while final not in ("completed", "failed") and time.perf_counter() - t1 < 30:
                time.sleep(0.05)
                final, message = task(task_id)
            # Waiting for the task to finish keeps its background work out of the next upload's timed region.
            sample["final_status"] = final if final in ("completed", "failed") else "stuck"
            sample["final_message"] = message
        samples.append(sample)
    return {"samples": samples, "pdf_bytes": len(pdf)}


# ---------------------------------------------------------------- host side

def docker(*args, check=True, stdin=None):
    proc = subprocess.run(["docker", *args], input=stdin, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args[:3])} failed: {proc.stderr.strip()[-2000:]}")
    return proc.stdout.strip()


def in_loadgen(*args):
    return json.loads(docker("exec", LOADGEN, "python", "-m", "benchmarks.run", *map(str, args)).splitlines()[-1])


def env_args():
    return [arg for key, value in CONTAINER_ENV.items() for arg in ("-e", f"{key}={value}")]


def cpu_seconds(container):
    """CPU time the container's cgroup has used so far (cgroup v2, else v1)."""
    out = docker("exec", container, "sh", "-c",
                 "cat /sys/fs/cgroup/cpu.stat 2>/dev/null || cat /sys/fs/cgroup/cpuacct/cpuacct.usage")
    for line in out.splitlines():
        if line.startswith("usage_usec"):
            return int(line.split()[1]) / 1e6
    return int(out) / 1e9


def pg_sessions():
    """Sessions Postgres has opened so far, minus the one this query opens."""
    return int(docker("exec", PG, "psql", "-U", "postgres", "-tAc",
                      "SELECT sum(sessions) FROM pg_stat_database")) - 1


def start_app(workers):
    docker("rm", "-f", APP, check=False)
    docker("run", "-d", "--name", APP, "--network", NET, *env_args(), APP_IMAGE,
           "uvicorn", "backend.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", str(workers))
    in_loadgen("_wait_for_app")


def oha(path, concurrency, seconds):
    out = docker("exec", LOADGEN, "oha", "-z", f"{seconds}s", "-c", str(concurrency), "-w", "--no-tui",
                 "--output-format", "json", f"{APP_URL}{path}")
    return json.loads(out)


def teardown():
    for container in (APP, LOADGEN, PG):
        docker("rm", "-f", container, check=False)
    docker("network", "rm", NET, check=False)
    docker("rmi", APP_IMAGE, LOADGEN_IMAGE, check=False)


def host_ram_bytes():
    if sys.platform == "win32":
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong) for name in ("total", "avail", "pagetotal", "pageavail",
                                                        "virttotal", "virtavail", "extavail")]
        status = MemoryStatus(dwLength=ctypes.sizeof(MemoryStatus))
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return status.total
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


def machine():
    git = lambda *a: subprocess.run(["git", "-C", str(REPO), *a], capture_output=True, text=True).stdout.strip()
    info = json.loads(docker("info", "--format", "{{json .}}"))
    others = [n for n in docker("ps", "--format", "{{.Names}}").splitlines() if not n.startswith(PREFIX + "-")]
    return {
        "date_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "git_sha": git("rev-parse", "HEAD"),
        "git_dirty": bool(git("status", "--porcelain")),
        "host_os": platform.platform(),
        "host_logical_cores": os.cpu_count(),
        "host_ram_bytes": host_ram_bytes(),
        "host_loadavg": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
        "host_python": platform.python_version(),
        "docker_version": docker("version", "--format", "{{.Server.Version}}"),
        "docker_os": info.get("OperatingSystem"),
        "docker_cpus": info.get("NCPU"),
        "docker_mem_bytes": info.get("MemTotal"),
        "other_running_containers": len(others),
    }


def bench_http(runs, seconds):
    cells = {}
    checks = []
    for _ in range(runs):
        for workers in (1, 2):  # alternate worker counts so drift and other load hit both alike
            start_app(workers)
            checks.append({"workers": workers, **in_loadgen("_check_app")})
            for path in ("/health", "/api/metrics"):
                oha(path, 10, 1)  # warm-up, not reported
            for path in ("/health", "/api/metrics"):
                for concurrency in (1, 10, 50):
                    before, sessions = {c: cpu_seconds(c) for c in (APP, PG, LOADGEN)}, pg_sessions()
                    cell = oha_cell(oha(path, concurrency, seconds))
                    after = {c: cpu_seconds(c) for c in (APP, PG, LOADGEN)}
                    cell["pg_sessions_per_1k_requests"] = (pg_sessions() - sessions) * 1000 / max(cell["ok"], 1)
                    for container, name in ((APP, "app"), (PG, "pg"), (LOADGEN, "loadgen")):
                        cell[f"{name}_cores"] = (after[container] - before[container]) / cell["seconds"]
                    cells.setdefault((workers, path, concurrency), []).append(cell)
            print(f"  http: workers={workers} done", flush=True)
    return [{"workers": w, "endpoint": p, "concurrency": c, "runs": rs,
             **summarize(rs, ("rps", "p95_ms", "app_cores", "pg_cores", "loadgen_cores", "pg_sessions_per_1k_requests")),
             "non_2xx": sum(r["non_2xx"] for r in rs), "errors": sum(r["errors"] for r in rs)}
            for (w, p, c), rs in cells.items()], checks


def bench_upload(runs, uploads):
    out = []
    for _ in range(runs):
        start_app(1)  # a fresh process per run resets the in-memory 10/minute upload limit
        samples = in_loadgen("_upload", uploads + 1)["samples"]
        timed = samples[1:]  # the first upload warms the process and is not timed
        accept = [s["accept_ms"] for s in timed if s["status_code"] == 200]
        out.append({"p50_ms": pct(accept, 50), "p95_ms": pct(accept, 95), "uploads": len(accept),
                    "non_2xx": sum(s["status_code"] != 200 for s in timed), "samples": samples})
        print("  upload: run done", flush=True)
    every = [s for run in out for s in run["samples"]]
    return {"runs": out, **summarize(out, ("p50_ms", "p95_ms")),
            "status_after_response": dict(Counter(s.get("status_after_response") for s in every)),
            "final_status": dict(Counter(s.get("final_status") for s in every)),
            "final_message": dict(Counter(s.get("final_message") for s in every))}


def bench_vector(sizes, runs, queries):
    out = []
    for rows in sizes:
        seed = in_loadgen("_vector_seed", rows)
        before = cpu_seconds(PG)
        result = in_loadgen("_vector_query", runs, queries)
        pg_cores = (cpu_seconds(PG) - before) / result["timed_s"]
        out.append({"rows": rows, **seed, "pg_cores": pg_cores, **result,
                    **summarize(result["runs"], ("p50_ms", "p95_ms")),
                    "errors": sum(r["errors"] for r in result["runs"]),
                    "wrong_results": sum(r["wrong_results"] for r in result["runs"])})
        print(f"  vector: {rows} rows done", flush=True)
    return out


def fmt(s, digits=1):
    return f"{s['median']:.{digits}f} ({s['min']:.{digits}f} to {s['max']:.{digits}f})"


def markdown(r):
    m = r["machine"]
    lines = [
        f"# Benchmark run {m['date_utc']} at {m['git_sha'][:7]}{' (dirty tree)' if m['git_dirty'] else ''}", "",
        f"Machine: {m['cpu_model']}, {m['host_logical_cores']} logical cores, {m['host_ram_bytes'] / 2**30:.1f} GiB RAM, "
        f"{m['host_os']}. Docker {m['docker_version']} ({m['docker_os']}) with {m['docker_cpus']} CPUs and "
        f"{m['docker_mem_bytes'] / 2**30:.1f} GiB. Container Python {m['container_python']}. "
        f"Docker VM load at start {' '.join(m['vm_loadavg_start'])}, {m['other_running_containers']} other containers running.",
        "", "Each cell: median (min to max) across runs. Full data in the JSON file next to this one.", "",
        "## Vector search (PgVectorStore.similarity_search, k=4, no index)", "",
        "| rows | p50 ms | p95 ms | queries x runs | errors | wrong results | Postgres cores busy |",
        "|---|---|---|---|---|---|---|",
    ]
    for v in r["vector_search"]:
        lines.append(f"| {v['rows']:,} | {fmt(v['p50_ms'])} | {fmt(v['p95_ms'])} | {v['runs'][0]['queries']} x "
                     f"{len(v['runs'])} | {v['errors']} | {v['wrong_results']} | {v['pg_cores']:.2f} |")
    u = r["upload"]
    lines += ["", "## Upload accept latency (POST /api/upload until the response is read, 1 worker)", "",
              f"p50 {fmt(u['p50_ms'])} ms, p95 {fmt(u['p95_ms'])} ms over {len(u['runs'])} runs of "
              f"{u['runs'][0]['uploads']} uploads. Non-2xx: {sum(x['non_2xx'] for x in u['runs'])}. "
              f"Task status right after the response: {u['status_after_response']}. "
              f"Final task status: {u['final_status']}. Failure reasons: {u['final_message']}.",
              "", "## HTTP throughput (oha, keep-alive, 2xx only)", "",
              "| workers | endpoint | clients | req/s | p95 ms | non-2xx | errors | app cores | Postgres cores | load-gen cores | new PG sessions per 1k req |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for h in r["http"]:
        lines.append(f"| {h['workers']} | {h['endpoint']} | {h['concurrency']} | {fmt(h['rps'], 0)} | {fmt(h['p95_ms'])} | "
                     f"{h['non_2xx']} | {h['errors']} | {h['app_cores']['median']:.2f} | {h['pg_cores']['median']:.2f} | "
                     f"{h['loadgen_cores']['median']:.2f} | {h['pg_sessions_per_1k_requests']['median']:.0f} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=5, help="repetitions of every measurement (default 5)")
    parser.add_argument("--seconds", type=int, default=5, help="duration of each HTTP load cell (default 5)")
    parser.add_argument("--sizes", default="1000,10000,100000", help="vector table sizes")
    args = parser.parse_args()
    sizes = [int(s) for s in args.sizes.split(",")]

    teardown()  # leftovers from an interrupted run
    try:
        print("building images...", flush=True)
        docker("build", "-t", APP_IMAGE, str(REPO))
        docker("build", "-t", LOADGEN_IMAGE, "-",
               stdin=f"FROM {APP_IMAGE}\nCOPY --from={OHA_IMAGE} /bin/oha /usr/local/bin/oha\n")
        docker("network", "create", "--internal", NET)
        docker("run", "-d", "--name", PG, "--network", NET, "-e", "POSTGRES_PASSWORD=bench", PG_IMAGE)
        docker("run", "-d", "--name", LOADGEN, "--network", NET, *env_args(), LOADGEN_IMAGE, "sleep", "infinity")
        # TCP check: the image's first-boot init server listens only on a Unix socket.
        for _ in range(60):
            if subprocess.run(["docker", "exec", PG, "pg_isready", "-q", "-h", "127.0.0.1", "-U", "postgres"]).returncode == 0:
                break
            time.sleep(1)
        info = machine()
        vm = in_loadgen("_info")
        info.update(cpu_model=vm["cpu_model"], vm_cores=vm["cores_visible"], vm_mem_kb=vm["mem_total_kb"],
                    vm_kernel=vm["kernel"], vm_loadavg_start=vm["loadavg"], vm_uptime_s=vm["uptime_s"],
                    container_python=vm["python"],
                    postgres=docker("exec", PG, "psql", "-U", "postgres", "-tAc", "SELECT version()"))
        in_loadgen("_seed_metrics")
        print("http throughput...", flush=True)
        http, checks = bench_http(args.runs, args.seconds)
        print("upload accept latency...", flush=True)
        upload = bench_upload(args.runs, 9)
        print("vector search...", flush=True)
        vector = bench_vector(sizes, args.runs, 20)
        info["vm_loadavg_end"] = in_loadgen("_info")["loadavg"]
        result = {
            "machine": info,
            "config": {"runs": args.runs, "http_seconds_per_cell": args.seconds, "vector_sizes": sizes,
                       "vector_queries_per_run": 20, "k": K, "uploads_per_run": 9, "oha": OHA_IMAGE, "postgres_image": PG_IMAGE,
                       "container_limits": "none: containers share the Docker VM's CPUs and memory"},
            "http": http, "http_checks": checks, "upload": upload, "vector_search": vector,
        }
    finally:
        teardown()
    out_dir = REPO / "benchmarks" / "results"
    out_dir.mkdir(exist_ok=True)
    stem = out_dir / f"{info['date_utc'][:10]}-{info['git_sha'][:7]}"
    stem.with_suffix(".json").write_text(json.dumps(result, indent=1) + "\n")
    stem.with_suffix(".md").write_text(markdown(result))
    print(f"wrote {stem}.json and {stem}.md")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1].startswith("_"):
        args = [int(a) for a in sys.argv[2:]]
        print(json.dumps(globals()[sys.argv[1]](*args)))
    else:
        main()
