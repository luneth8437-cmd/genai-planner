"""Build the release ZIP from a committed Git snapshot and its frontend build."""

import argparse
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
PLANNER = "master-program-planner"


def _build_frontend(planner):
    npm = ["cmd.exe", "/d", "/c", "npm.cmd"] if os.name == "nt" else ["npm"]
    subprocess.run([*npm, "ci"], cwd=planner, check=True)
    subprocess.run([*npm, "run", "build"], cwd=planner, check=True)


def package_release(root, output):
    output = Path(output).expanduser().absolute()
    with TemporaryDirectory(prefix="genai-release-", dir=output.parent) as temporary:
        stage = Path(temporary)
        bundle = stage / "release.zip"
        subprocess.run(["git", "archive", "--format=zip", "-o", str(bundle), "HEAD"], cwd=root, check=True)

        checkout = stage / "source"
        with ZipFile(bundle) as archive:
            archive.extractall(checkout)
        planner = checkout / PLANNER
        _build_frontend(planner)
        dist = planner / "dist"
        if not (dist / "index.html").is_file():
            raise RuntimeError("The Course Planner build did not produce dist/index.html.")

        with ZipFile(bundle, "a", compression=ZIP_DEFLATED) as archive:
            for path in sorted(dist.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(checkout).as_posix())
        bundle.replace(output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT.parent / "genai-planner.zip")
    args = parser.parse_args()
    if args.output.suffix.lower() != ".zip":
        parser.error("--output must end in .zip")
    try:
        result = package_release(ROOT, args.output)
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        parser.exit(1, f"Could not create the release ZIP: {exc}\n")
    print(result)


if __name__ == "__main__":
    main()
