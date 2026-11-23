import json
import os
import subprocess
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = "Acme Research ops@acme.example"

# Fresh interpreter so module-level tool singletons are built the way the app builds them.
# Every SEC request is answered by a MockTransport that records its User-Agent; nothing leaves the process.
SCRIPT = """
import json, httpx
seen = []
real_client = httpx.Client
def record(request):
    seen.append(request.headers["User-Agent"])
    return httpx.Response(404)
httpx.Client = lambda **kw: real_client(transport=httpx.MockTransport(record), **kw)

from backend.tools.ticker_tool import ticker_tool
from backend.tools.sec_edgar_tool import sec_edgar_tool
ticker_tool.resolve("Zqx Holdings")
sec_edgar_tool.fetch_recent_10k_filings("Apple")
sec_edgar_tool.download_filing_content("https://www.sec.gov/Archives/edgar/data/320193/x.htm")
print(json.dumps(seen))
"""


@pytest.mark.parametrize("source", ["dotenv", "environment"])
def test_sec_requests_send_the_configured_user_agent(tmp_path, source):
    env = {k: v for k, v in os.environ.items() if k != "SEC_EDGAR_USER_AGENT"}
    env["PYTHONPATH"] = REPO_ROOT
    if source == "dotenv":
        (tmp_path / ".env").write_text(f'SEC_EDGAR_USER_AGENT="{AGENT}"\n', encoding="utf-8")
    else:
        env["SEC_EDGAR_USER_AGENT"] = AGENT

    run = subprocess.run([sys.executable, "-c", SCRIPT], cwd=tmp_path, env=env,
                         capture_output=True, text=True, timeout=60)

    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout.strip().splitlines()[-1]) == [AGENT, AGENT, AGENT]
