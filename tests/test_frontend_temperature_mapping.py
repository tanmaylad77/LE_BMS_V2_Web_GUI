from pathlib import Path
import os
import shutil
import subprocess
import pytest


def test_frontend_temperature_mapping_behavior():
    node = os.environ.get("NODE_BINARY") or shutil.which("node")
    if not node:
        pytest.skip("Node.js >=18 required for heatmap behavior tests; set NODE_BINARY.")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [node, "--test", str(root / "tests/frontend_temperature.test.cjs")],
        cwd=root, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
