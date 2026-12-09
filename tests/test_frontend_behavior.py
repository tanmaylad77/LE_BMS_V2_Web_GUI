import os
from pathlib import Path
import shutil
import subprocess

import pytest


def test_frontend_current_behavior():
    node = os.environ.get("NODE_BINARY") or shutil.which("node")
    if not node:
        pytest.skip("Node.js >=18 is required for frontend behavior tests; set NODE_BINARY.")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [node, "--test", str(root / "tests/frontend_current.test.cjs"), str(root / "tests/frontend_capture.test.cjs"), str(root / "tests/frontend_rtc.test.cjs"), str(root / "tests/frontend_security.test.cjs")],
        cwd=root, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
