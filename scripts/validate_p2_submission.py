#!/usr/bin/env python3
"""Validate Phase 2 (BUCT Campus Challenge Period 2) Harbor Skill submission packages.

Enforces all hard rejection / zero-score rules from the official BUCT Phase 2 task specs:
- UTF-8 text files only (allowlisted extensions; rejects .pdf/.docx/.pptx/.png/.pyc/etc.)
- No symlinks, <= 50 files, <= 500 KB per file, <= 2 MB total
- Valid SKILL.md with YAML frontmatter containing non-empty `name` and `description`
- Root SUBMISSION.md containing the three required sections: 好任务, 好作品, 好效果
- Root GITHUB_URL.txt with a public GitHub URL on line 1 (and valid relative target on line 2 if set)
- Secret / credential leak scan (API keys, tokens, passwords)
- Optional execution of bundled scripts/self_test.py

Usage:
    python -B scripts/validate_p2_submission.py submissions/challenge-a0e888fa
    python -B scripts/validate_p2_submission.py --all-p2 --run-self-test
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

P2_CHALLENGE_IDS = [
    # Track 1: Research Data Analysis (4)
    "challenge-a0e888fa",
    "challenge-c0e1e220",
    "challenge-9562cc8d",
    "agent-6aefb2fd",
    # Track 2: Scientific Illustration & Visualization (3)
    "challenge-c6011c12",
    "challenge-f2630d48",
    "challenge-aa714625",
    # Track 3: Academic Presentations (3)
    "ppt-c7b80f0d",
    "ppt-6ad93034",
    "ppt-710fbc72",
]

ALLOWED_EXTENSIONS = {
    ".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".csv",
    ".tex", ".py", ".sh", ".js", ".html", ".css", ".svg",
}
ALLOWED_EXTENSIONLESS = {"LICENSE"}

MAX_FILES = 50
MAX_FILE_BYTES = 500 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024

SECRET_PATTERNS = [
    ("OpenAI/DeepSeek-style key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("GitHub PAT", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("Playground token", re.compile(r"\basp_[A-Za-z0-9_-]{16,}\b")),
    ("Hardcoded secret assignment", re.compile(
        r"(?i)\b(?:PLAYGROUND_TOKEN|API_KEY|OPENAI_API_KEY|DEEPSEEK_API_KEY|BOHR_ACCESS_KEY)\s*=\s*['\"]?[A-Za-z0-9_\-\.]{12,}"
    )),
]

REQUIRED_SUBMISSION_HEADINGS = ["好任务", "好作品", "好效果"]


def parse_frontmatter(text: str) -> dict[str, str]:
    m = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n", text, re.DOTALL)
    if not m:
        return {}
    data: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.lstrip().startswith("#"):
            k, v = line.split(":", 1)
            k = k.strip()
            v = v.strip().strip("'\"")
            if k and v:
                data[k] = v
    return data


def validate_directory(sub_dir: Path, run_self_test: bool = False) -> tuple[list[str], list[str], dict]:
    errors: list[str] = []
    warnings: list[str] = []
    stats = {"files": 0, "total_bytes": 0, "max_file_bytes": 0}

    if not sub_dir.exists() or not sub_dir.is_dir():
        return [f"Directory does not exist: {sub_dir}"], warnings, stats

    all_files: list[Path] = []
    for root, dirs, files in os.walk(sub_dir, followlinks=False):
        root_path = Path(root)
        # Flag forbidden cache/VCS dirs inside submission
        for d in list(dirs):
            d_path = root_path / d
            if d_path.is_symlink():
                errors.append(f"Symlink directory forbidden: {d_path.relative_to(sub_dir)}")
            if d in {"__pycache__", ".git", ".pytest_cache", "node_modules"}:
                errors.append(f"Cache/VCS directory forbidden inside submission: {d_path.relative_to(sub_dir)}")
        for fname in files:
            fpath = root_path / fname
            rel = fpath.relative_to(sub_dir)
            if fpath.is_symlink():
                errors.append(f"Symlink file forbidden: {rel}")
                continue
            all_files.append(fpath)

    stats["files"] = len(all_files)
    if len(all_files) > MAX_FILES:
        errors.append(f"File count {len(all_files)} exceeds limit {MAX_FILES}")

    total_bytes = 0
    max_bytes = 0
    for fpath in sorted(all_files):
        rel = fpath.relative_to(sub_dir)
        size = fpath.stat().st_size
        total_bytes += size
        max_bytes = max(max_bytes, size)
        if size > MAX_FILE_BYTES:
            errors.append(f"File exceeds 500 KB limit ({size} bytes): {rel}")

        ext = fpath.suffix.lower()
        if ext:
            if ext not in ALLOWED_EXTENSIONS:
                errors.append(f"ZERO-SCORE RISK — disallowed file extension '{ext}': {rel}")
        else:
            if fpath.name not in ALLOWED_EXTENSIONLESS:
                errors.append(f"ZERO-SCORE RISK — disallowed extensionless file: {rel}")

        try:
            raw = fpath.read_bytes()
            if b"\x00" in raw:
                errors.append(f"ZERO-SCORE RISK — NUL byte (binary content) detected: {rel}")
                continue
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            errors.append(f"Invalid UTF-8 encoding in {rel}: {exc}")
            continue

        for label, pat in SECRET_PATTERNS:
            if pat.search(text):
                errors.append(f"Potential credential/secret leak ({label}) in {rel}")

    stats["total_bytes"] = total_bytes
    stats["max_file_bytes"] = max_bytes
    if total_bytes > MAX_TOTAL_BYTES:
        errors.append(f"Total size {total_bytes} bytes exceeds 2 MB limit ({MAX_TOTAL_BYTES})")

    # 1. SKILL.md check
    skill_md = sub_dir / "SKILL.md"
    if not skill_md.is_file():
        errors.append("Missing required root SKILL.md")
    else:
        skill_text = skill_md.read_text(encoding="utf-8", errors="replace")
        fm = parse_frontmatter(skill_text)
        if not fm.get("name"):
            errors.append("SKILL.md missing valid YAML frontmatter 'name'")
        if not fm.get("description"):
            errors.append("SKILL.md missing valid YAML frontmatter 'description'")

    # 2. SUBMISSION.md check
    submission_md = sub_dir / "SUBMISSION.md"
    if not submission_md.is_file():
        errors.append("Missing required root SUBMISSION.md")
    else:
        sub_text = submission_md.read_text(encoding="utf-8", errors="replace")
        for heading in REQUIRED_SUBMISSION_HEADINGS:
            if heading not in sub_text:
                errors.append(f"SUBMISSION.md missing required section heading: '{heading}'")
        if len(sub_text.strip()) < 200:
            warnings.append("SUBMISSION.md is very short (<200 chars); consider expanding 好任务/好作品/好效果")

    # 3. GITHUB_URL.txt check
    gh_file = sub_dir / "GITHUB_URL.txt"
    if not gh_file.is_file():
        errors.append("Missing required root GITHUB_URL.txt (+5 bonus points)")
    else:
        lines = [ln.strip() for ln in gh_file.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        if not lines or not lines[0].startswith("https://github.com/"):
            errors.append("GITHUB_URL.txt line 1 must be a public https://github.com/... URL")
        if len(lines) >= 2:
            target = sub_dir / lines[1]
            if not target.exists():
                errors.append(f"GITHUB_URL.txt line 2 target does not exist: {lines[1]}")

    # 4. Self-test check
    self_test = sub_dir / "scripts" / "self_test.py"
    if not self_test.is_file():
        warnings.append("No scripts/self_test.py found")
    elif run_self_test:
        proc = subprocess.run(
            [sys.executable, "-B", str(self_test)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            errors.append(f"scripts/self_test.py failed (exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")

    return errors, warnings, stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate BUCT Phase 2 Harbor Skill submissions.")
    parser.add_argument("dirs", nargs="*", help="Submission directories to validate")
    parser.add_argument("--all-p2", action="store_true", help="Validate all 10 Phase 2 directories under submissions/")
    parser.add_argument("--run-self-test", action="store_true", help="Execute scripts/self_test.py if present")
    args = parser.parse_args()

    targets = [Path(d) for d in args.dirs]
    if args.all_p2:
        targets = [Path("submissions") / cid for cid in P2_CHALLENGE_IDS]

    if not targets:
        parser.print_help()
        return 2

    any_failed = False
    for target in targets:
        errors, warnings, stats = validate_directory(target, run_self_test=args.run_self_test)
        status = "PASS" if not errors else "FAIL"
        if errors:
            any_failed = True
        print(
            f"[{status}] {target} | files={stats['files']}/{MAX_FILES} "
            f"total={stats['total_bytes']/1024:.1f}KB/{MAX_TOTAL_BYTES//1024}KB"
        )
        for w in warnings:
            print(f"  WARN: {w}")
        for e in errors:
            print(f"  ERR : {e}")

    return 1 if any_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
