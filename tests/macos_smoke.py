"""macOS CI smoke test. It uses no TUM credentials and trashes one synthetic file."""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import URLError
from urllib.request import urlopen
from uuid import uuid4

import keyring
from keyring.backends.macOS import Keyring

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import moodle_sync
import practice


def main():
    assert isinstance(keyring.get_keyring(), Keyring), "macOS Keychain backend unavailable"
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        sample = root / f"TUM Helper CI 测试 {uuid4().hex}.txt"
        sample.write_text("synthetic smoke test", encoding="utf-8")
        moodle_sync._recycle(sample)
        assert not sample.exists(), "sample remains at its original path"
        runner = practice.write_runner(root)
        assert runner.suffix == ".command" and os.access(runner, os.X_OK)
        check_launcher(root)


def check_launcher(root):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    command = [str(ROOT / "moodle-ui.command"), "--no-browser", "--port", str(port),
               "--map", str(root / "课程对照表.md"), "--planner", str(root / "Planner")]
    base = f"http://127.0.0.1:{port}"
    # The launcher prints a local access token to stdout. Keep it out of CI logs.
    with subprocess.Popen(command, cwd=root, stdout=subprocess.DEVNULL) as process:
        try:
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError(f"Mac launcher exited with status {process.returncode}")
                try:
                    with urlopen(base + "/api/ping", timeout=1) as response:
                        assert json.load(response) == {"ok": True}
                    break
                except URLError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Mac launcher did not start the local server")
            with urlopen(base + "/", timeout=3) as response:
                assert b"app.js" in response.read(), "study dashboard did not load"
            with urlopen(base + "/planner/", timeout=3) as response:
                assert b'type="module"' in response.read(), "semester planner build did not load"
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()


if __name__ == "__main__":
    main()
