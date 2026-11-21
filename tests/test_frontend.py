import shutil
import subprocess
from pathlib import Path

import pytest

JS_TESTS = Path(__file__).parent / "js"


# node ships on GitHub's runners, so this needs no JS toolchain or packages
@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_js_modules():
    tests = sorted(str(p) for p in JS_TESTS.glob("*.test.mjs"))
    # the static modules are plain .js with no package.json, so tell node they're ESM
    cmd = ["node", "--experimental-detect-module", "--test", *tests]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
