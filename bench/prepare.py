"""Restore the historical replay layout without writing over an earlier run."""

from pathlib import Path
from shutil import copyfile
from sys import argv
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]


def prepare(out: Path):
    out.mkdir(parents=True, exist_ok=False)
    with ZipFile(ROOT / "bench/history.zip") as z:
        for entry in z.infolist():
            name = Path(entry.filename)
            if name.is_absolute() or ".." in name.parts:
                raise ValueError(entry.filename)
            z.extract(entry, out)
    for part in ("app", "review_core", "worker", "tests", "bench"):
        for path in (ROOT / part).iterdir():
            if not path.is_file() or path.suffix not in {".py", ".txt", ".json", ".gz"}:
                continue
            if part == "bench" and path.name == "prepare.py":
                continue
            prefix = out if part in ("tests", "bench") else out / "source"
            dest = prefix / part / path.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            copyfile(path, dest)
    for name in (
        ".env.example",
        ".gitignore",
        "Dockerfile",
        "compose.yaml",
        "requirements.txt",
        "test_webhook_local.py",
    ):
        copyfile(ROOT / name, out / "source" / name)
    copyfile(ROOT / "requirements-bench.txt", out / "requirements-bench.txt")
    copyfile(ROOT / "bench/replay.sh", out / "reproduce.sh")


if __name__ == "__main__":
    prepare(Path(argv[1]))
