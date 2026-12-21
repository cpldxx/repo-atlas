"""The npm launcher (npm/bin/repo-atlas.js), run with node against a stand-in for uv that records what it is asked."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

NPM = Path(__file__).resolve().parent.parent / "npm"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE or sys.platform == "win32", reason="needs node and a POSIX shell")


@pytest.fixture
def launcher(tmp_path):
    """A copy of the package as npm installs it, without the bundled wheel, and a `uv` that only writes down its
    arguments. Returns run(*args, wheel=False, **env) -> (exit code, output, what uv was asked to run or None)."""
    pkg = tmp_path / "pkg"
    (pkg / "bin").mkdir(parents=True)
    shutil.copy(NPM / "bin" / "repo-atlas.js", pkg / "bin" / "repo-atlas.js")
    shutil.copy(NPM / "package.json", pkg / "package.json")
    version = json.loads((pkg / "package.json").read_text())["version"]
    wheel_path = pkg / "vendor" / f"repo_atlas-{version}-py3-none-any.whl"
    fake = tmp_path / "bin"
    fake.mkdir()
    calls = tmp_path / "uv-calls"
    (fake / "uv").write_text(f'#!/bin/sh\n[ "$1" = "--version" ] && exit 0\necho "$@" >> "{calls}"\n')
    (fake / "uv").chmod(0o755)

    def run(*args, wheel=False, **env):
        if wheel:
            wheel_path.parent.mkdir(exist_ok=True)
            wheel_path.write_bytes(b"")
        r = subprocess.run(
            [NODE, str(pkg / "bin" / "repo-atlas.js"), *args], capture_output=True, text=True, timeout=60,
            stdin=subprocess.DEVNULL, env={"PATH": f"{fake}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(tmp_path), **env})
        return r.returncode, r.stdout + r.stderr, calls.read_text() if calls.exists() else None

    run.wheel = wheel_path
    return run


def test_launcher_runs_the_wheel_it_ships_with(launcher):
    code, _, asked = launcher("status", wheel=True)
    assert code == 0
    assert asked.split() == ["tool", "run", "--from", str(launcher.wheel), "repo-atlas", "status"]


def test_launcher_runs_another_build_when_told_to(launcher):
    code, _, asked = launcher("status", REPO_ATLAS_FROM="/somewhere/else")
    assert code == 0
    assert asked.split()[:4] == ["tool", "run", "--from", "/somewhere/else"]


def test_launcher_without_its_wheel_downloads_nothing_by_name(launcher):
    # A checkout of the repository has no wheel in npm/vendor until it is packed. The app is not published under its
    # own name on the Python package index, so asking uv for "repo-atlas==<version>" would run whatever package
    # someone else puts there.
    code, said, asked = launcher("status")
    assert asked is None
    assert code == 1
    assert "REPO_ATLAS_FROM" in said
