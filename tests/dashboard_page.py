"""Runs the dashboard's real inline script in Node (tests/js/dashboard_harness.js) against a DOM, fetch and WebSocket stub."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).with_name("js") / "dashboard_harness.js"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def page_spec(page_html):
    scripts = [s for s in re.findall(r"<script>(.*?)</script>", page_html, re.S) if "DOMContentLoaded" in s]
    assert len(scripts) == 1
    seed = {i: t.strip() for i, t in re.findall(r'id="([\w-]+)"[^>]*>([^<]*)<', page_html) if t.strip()}
    return {"scripts": scripts, "ids": re.findall(r'id="([\w-]+)"', page_html), "seed": seed}


def run_page(page_html, scenario, tmp_path, **spec_extra):
    """Runs `scenario` (an async JS function body using __h) after the page loads; returns its result."""
    spec = dict(page_spec(page_html), scenario=scenario, **spec_extra)
    f = tmp_path / "spec.json"
    f.write_text(json.dumps(spec), encoding="utf-8")
    out = subprocess.run(["node", str(HARNESS), str(f)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout)
    assert res["errors"] == [], res["errors"]
    result = res["result"]
    assert not (isinstance(result, dict) and "scenarioError" in result), result
    return result
