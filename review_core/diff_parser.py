"""Shared selection for the prompt, the dry run, and the inline validator."""

import re
from pathlib import PurePosixPath

HUNK_PATTERN = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
EXTENSIONS = frozenset(
    [
        ".py",
        ".pyi",
        ".pyx",
        ".pxd",
        ".pxi",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".vue",
        ".svelte",
        ".swift",
        ".rs",
        ".c",
        ".h",
        ".cc",
        ".hh",
        ".cpp",
        ".hpp",
        ".cu",
        ".cuh",
        ".m",
        ".mm",
        ".cs",
        ".razor",
        ".java",
        ".kt",
        ".kts",
        ".go",
        ".rb",
        ".php",
        ".scala",
        ".dart",
        ".sql",
        ".prisma",
        ".sh",
        ".bash",
        ".zsh",
        ".ps1",
        ".tcl",
        ".lua",
        ".html",
        ".css",
        ".scss",
        ".less",
        ".json",
        ".jsonc",
        ".toml",
        ".yaml",
        ".yml",
        ".ini",
        ".conf",
        ".xml",
        ".gradle",
        ".properties",
        ".md",
        ".mdx",
        ".rst",
        ".txt",
    ]
)
SPECIAL_FILES = {"Dockerfile", "Makefile", "Jenkinsfile", "README"}
GENERATED = ("-lock.json", ".min.js", ".min.css", ".g.cs", ".pb.go", ".generated.ts")


def reviewable(file):
    path = PurePosixPath(file["filename"])
    patch = file.get("patch")
    return bool(
        patch
        and "\x00" not in patch
        and not file.get("generated")
        and not file.get("binary")
        and not path.name.lower().endswith(GENERATED)
        and not path.name.lower().startswith(".env")
        and (path.suffix.lower() in EXTENSIONS or path.name in SPECIAL_FILES)
    )


def added_lines(files):
    """Yield path, new line number and original text, including blank lines."""
    for file in files:
        if not reviewable(file):
            continue
        line_no = None
        for line in file["patch"].split("\n"):
            hunk = HUNK_PATTERN.match(line)
            if hunk:
                line_no = int(hunk.group(1))
            elif line.startswith("@@"):
                line_no = None
            elif line_no is not None:
                if line.startswith("+"):
                    if line_no > 0:
                        yield file["filename"], line_no, line[1:].removesuffix("\r")
                    line_no += 1
                elif line.startswith(" "):
                    line_no += 1


def get_allowed_positions(files):
    return [
        {"path": path, "line": n, "side": "RIGHT"} for path, n, _ in added_lines(files)
    ]


def review_changes(files):
    selected = [f for f in files if reviewable(f)]
    diff = "\n\n".join(f"File: {f['filename']}\n{f['patch']}" for f in selected)
    return diff, get_allowed_positions(selected)
