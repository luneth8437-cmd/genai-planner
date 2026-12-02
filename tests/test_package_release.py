"""Check which files enter the release ZIP without installing npm dependencies."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extras"))
import package_release as release


@unittest.skipUnless(shutil.which("git"), "requires Git")
class ReleaseTest(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = temp / "checkout"
        self.repo.mkdir()
        (self.repo / release.PLANNER).mkdir()
        (self.repo / "source.txt").write_text("committed source", encoding="utf-8")
        (self.repo / release.PLANNER / "package.json").write_text("{}", encoding="utf-8")
        self.git("init")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgSign=false", "commit", "-m", "Fictional snapshot")
        (self.repo / "source.txt").write_text("uncommitted source", encoding="utf-8")
        (self.repo / ".mcp.json").write_text("fictional local settings", encoding="utf-8")
        self.bundle = temp / "release.zip"

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)

    def test_build_and_archive_use_the_committed_snapshot(self):
        def fake_build(planner):
            self.assertEqual((planner.parent / "source.txt").read_text(encoding="utf-8"), "committed source")
            self.assertFalse((planner.parent / ".mcp.json").exists())
            (planner / "node_modules").mkdir()
            (planner / "node_modules" / "unneeded.js").touch()
            (planner / "dist").mkdir()
            (planner / "dist" / "index.html").write_text("<html>fictional build</html>", encoding="utf-8")

        with patch.object(release, "_build_frontend", fake_build):
            release.package_release(self.repo, self.bundle)
        with ZipFile(self.bundle) as archive:
            self.assertEqual(archive.read("source.txt"), b"committed source")
            self.assertEqual({name for name in archive.namelist() if not name.endswith("/")},
                             {"source.txt", f"{release.PLANNER}/package.json", f"{release.PLANNER}/dist/index.html"})

    def test_build_failure_preserves_previous_archive(self):
        self.bundle.write_bytes(b"previous release")
        with patch.object(release, "_build_frontend", side_effect=RuntimeError("test build failure")):
            with self.assertRaises(RuntimeError):
                release.package_release(self.repo, self.bundle)
        self.assertEqual(self.bundle.read_bytes(), b"previous release")


if __name__ == "__main__":
    unittest.main()
