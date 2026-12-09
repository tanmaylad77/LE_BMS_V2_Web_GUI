from html.parser import HTMLParser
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


def test_settings_controls_and_debug_history_placement():
    class Sections(HTMLParser):
        def __init__(self):
            super().__init__()
            self.sections = []
            self.ancestors = {}

        def handle_starttag(self, tag, attrs):
            element_id = dict(attrs).get("id")
            if element_id:
                assert element_id not in self.ancestors
                self.ancestors[element_id] = tuple(self.sections)
            if tag == "section":
                self.sections.append(element_id)

        def handle_endtag(self, tag):
            if tag == "section":
                self.sections.pop()

    tree = Sections()
    tree.feed((Path(__file__).resolve().parents[1] / "server/static/index.html").read_text(encoding="utf-8"))
    for element_id in ("actionResults", "reconcile", "acknowledge", "writeStatus"):
        assert "page-debug" in tree.ancestors[element_id]
    for element_id in ("operationSettings", "settingsWriteStatus", "settingsResult", "currentControlError",
                       "cellSettings", "chargeSettings"):
        assert tree.ancestors[element_id][-1] == "page-settings"
    for element_id in ("geometryForm", "capacityForm"):
        assert tree.ancestors[element_id][-1] == "cellSettings"
    for element_id in ("socForm", "directionSettings", "directionForm"):
        assert tree.ancestors[element_id][-1] == "chargeSettings"
