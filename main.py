"""
Git Repository Cloner — Multi-Step Pipeline

Reads git URLs from a CSV file, clones repos that haven't been processed,
and updates the Status column after each step. Designed for a multi-step
pipeline where each step sets its own status and the final step marks
the repo as "completed".
"""

import csv
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

# ── Configuration ────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

CLONE_DIR = Path(os.getenv("CLONE_DIR", ""))
CSV_PATH = BASE_DIR / os.getenv("CSV_PATH", "git_url.csv")
CLAUDE_INITIAL_PROMPT = os.getenv("CLAUDE_INITIAL_PROMPT", "")

ANALYZE_PROMPT_TEMPLATE = os.getenv(
    "ANALYZE_PROMPT_TEMPLATE",
    'analyze project {repo_name} and up and run the project. '
    'If it successfully up and runs then create a file called RESULT.txt '
    'in the current working directory with the content "RUNNING_REPO" and '
    'reply with exactly "RUNNING_REPO". '
    'If you failed to run the repo then create a file called RESULT.txt '
    'in the current working directory with the content "FAILED" and '
    'reply with exactly "FAILED".',
)

# CSV column names
COL_NO = "No"
COL_STATUS = "Status"
COL_GIT_URL = "Git_URL"
COL_ISSUE_URL = "Issue_URL"
FIELDNAMES = [COL_NO, COL_STATUS, COL_GIT_URL, COL_ISSUE_URL]

# ── Status Constants ─────────────────────────────────────────────────────────
# Add new statuses here as you add pipeline steps.

STATUS_EMPTY = ""            # not started
STATUS_CLONED = "cloned"     # step 1: repo cloned
STATUS_RUNNING = "running"   # step 2: repo analyzed & running
STATUS_COMPLETED = "completed"  # final step done


# ── CSV Helpers ──────────────────────────────────────────────────────────────

def read_csv() -> list[dict]:
    """Read all rows from the CSV file."""
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f, delimiter="\t")
        return list(reader)


def write_csv(rows: list[dict]) -> None:
    """Write all rows back to the CSV file."""
    with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES, delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)


def update_status(rows: list[dict], row: dict, status: str) -> None:
    """Update a row's status and persist to CSV immediately."""
    row[COL_STATUS] = status
    write_csv(rows)
    print(f"     📝 Status → {status}")


def get_rows_by_status(rows: list[dict], status: str) -> list[dict]:
    """Return rows whose Status column matches the given value."""
    return [r for r in rows if r.get(COL_STATUS, "").strip() == status]


# ── Validation ───────────────────────────────────────────────────────────────

def validate_config() -> None:
    """Ensure required configuration is present and valid."""
    if not CLONE_DIR or str(CLONE_DIR) == ".":
        print("❌ CLONE_DIR is not set in .env")
        sys.exit(1)

    if not CSV_PATH.exists():
        print(f"❌ CSV file not found: {CSV_PATH}")
        sys.exit(1)

    CLONE_DIR.mkdir(parents=True, exist_ok=True)
    print(f"📂 Clone directory : {CLONE_DIR}")
    print(f"📄 CSV file        : {CSV_PATH}")
    print()


# ── Path Helpers ─────────────────────────────────────────────────────────────

def unc_to_wsl_path(unc_path: Path) -> str:
    r"""Convert a Windows UNC WSL path to a Linux path.
    e.g. \\wsl.localhost\Ubuntu\home\user -> /home/user
    """
    raw = str(unc_path)
    # Normalise separators
    raw = raw.replace("/", "\\")
    # Strip \\wsl.localhost\<distro> or \\wsl$\<distro> prefix
    for prefix in ("\\\\wsl.localhost\\", "\\\\wsl$\\"):
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
            break
    # First segment is distro name (e.g. "Ubuntu") — drop it
    parts = raw.split("\\")
    if parts:
        parts = parts[1:]
    return "/" + "/".join(parts)


# ── Git Helpers ──────────────────────────────────────────────────────────────

def repo_name_from_url(url: str) -> str:
    """Extract the repository name from a Git URL."""
    path = urlparse(url.strip()).path.rstrip("/")
    name = path.split("/")[-1]
    return name.removesuffix(".git")


def _cleanup(dest: Path) -> None:
    """Remove a partially cloned directory."""
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
        print(f"   🗑️  Removed partial clone: {dest}")


def clone_repo(url: str, dest: Path) -> bool:
    """Clone a single repository. Returns True on success."""
    try:
        result = subprocess.run(
            ["git", "clone", url.strip(), str(dest)],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if result.returncode == 0:
            return True
        print(f"   ⚠️  git error: {result.stderr.strip()}")
        _cleanup(dest)
        return False
    except subprocess.TimeoutExpired:
        print("   ⚠️  Clone timed out (5 min)")
        _cleanup(dest)
        return False
    except FileNotFoundError:
        print("   ❌ 'git' command not found. Is Git installed?")
        sys.exit(1)


# ── Claude Interactive Runner ────────────────────────────────────────────────

from claude_controller import ClaudeController

RESULT_FILENAME = "RESULT.txt"
PROMPT_DELAY = 10   # seconds between prompts
RESULT_TIMEOUT = 600  # seconds to wait for RESULT.txt


# ── Pipeline Steps ───────────────────────────────────────────────────────────
# Each step filters rows by a prerequisite status, does work, then sets
# the next status. Add new steps following this pattern.

def step_clone(rows: list[dict]) -> list[dict]:
    """Step 1: Clone repos that have no status yet.
    Returns list of rows that were processed."""
    pending = get_rows_by_status(rows, STATUS_EMPTY)

    if not pending:
        return []

    print(f"🔍 Clone step — {len(pending)} repo(s) pending:\n")
    cloned, failed = 0, 0

    for row in pending:
        url = row.get(COL_GIT_URL, "").strip()
        if not url:
            continue

        repo_name = repo_name_from_url(url)
        dest = CLONE_DIR / repo_name
        no = row.get(COL_NO, "?")

        print(f"[{no}] Cloning {repo_name}")
        print(f"     URL  → {url}")
        print(f"     Dest → {dest}")

        if dest.exists():
            print(f"     ⏭️  Already exists.")
            update_status(rows, row, STATUS_CLONED)
            cloned += 1
            continue

        if clone_repo(url, dest):
            print(f"     ✅ Cloned successfully.")
            update_status(rows, row, STATUS_CLONED)
            cloned += 1
        else:
            print(f"     ❌ Clone failed.")
            failed += 1

        print()

    print(f"📊 Clone step done — Cloned: {cloned}  |  Failed: {failed}\n")
    return pending


def step_analyze_run(rows: list[dict]) -> list[dict]:
    """Step 2: Open Claude in a visible CMD window, send /effort max and
    the analyze prompt via clipboard paste, then check RESULT.txt."""
    pending = get_rows_by_status(rows, STATUS_CLONED)

    if not pending:
        return []

    print(f"🤖 Analyze & Run step — {len(pending)} repo(s) pending\n")
    done, failed = 0, 0

    for row in pending:
        url = row.get(COL_GIT_URL, "").strip()
        if not url:
            continue

        repo_name = repo_name_from_url(url)
        dest = CLONE_DIR / repo_name
        result_file = CLONE_DIR / RESULT_FILENAME
        no = row.get(COL_NO, "?")
        analyze_prompt = ANALYZE_PROMPT_TEMPLATE.format(repo_name=repo_name)

        # Clean up any leftover result file
        result_file.unlink(missing_ok=True)

        print(f"[{no}] Analyzing & running {repo_name}")

        # 1. Launch Claude in a visible console
        ctrl = ClaudeController(str(CLONE_DIR))
        if not ctrl.start():
            print(f"     ❌ Failed to open Claude window.")
            failed += 1
            print()
            continue

        # 2. Send /effort max
        if CLAUDE_INITIAL_PROMPT:
            print(f"     📤 Sending: {CLAUDE_INITIAL_PROMPT}")
            ctrl.send(CLAUDE_INITIAL_PROMPT)
            import time
            time.sleep(PROMPT_DELAY)

        # 3. Send the analyze prompt
        print(f"     📤 Sending analyze prompt...")
        ctrl.send(analyze_prompt)

        # 4. Wait for RESULT.txt to appear
        result = ctrl.wait_for_result_file(
            str(result_file), timeout=RESULT_TIMEOUT
        )

        # 5. Stop Claude
        ctrl.stop()

        # 6. Check result
        if result and "RUNNING_REPO" in result:
            print(f"     ✅ Repo is running!")
            update_status(rows, row, STATUS_RUNNING)
            done += 1
        elif result and "FAILED" in result:
            print(f"     ❌ Repo failed to run. Deleting...")
            _cleanup(dest)
            update_status(rows, row, "failed_to_run")
            failed += 1
        else:
            print(f"     ⚠️  No valid result. Claude may not have finished.")
            failed += 1

        # Cleanup result file
        result_file.unlink(missing_ok=True)
        print()

    print(f"📊 Analyze step done — Running: {done}  |  Failed: {failed}\n")
    return pending


# ── Add future steps here ───────────────────────────────────────────────────
# Follow the same pattern: filter by previous status, do work, set next status.
# The last step should set STATUS_COMPLETED.


# ── Pipeline Runner ──────────────────────────────────────────────────────────

# Define your pipeline steps in order. Each entry is (name, function).
# Add new steps here as you build them.
PIPELINE_STEPS = [
    ("Clone", step_clone),
    ("Analyze & Run", step_analyze_run),
]


def run_pipeline() -> None:
    """Execute pipeline steps in order, skipping completed ones."""
    validate_config()
    rows = read_csv()

    print("═" * 50)
    print("  PIPELINE START")
    print("═" * 50 + "\n")

    for i, (name, step_fn) in enumerate(PIPELINE_STEPS, 1):
        processed = step_fn(rows)
        if not processed:
            print(f"  ⏭️  Step {i} ({name}) — already done, skipping.")
        else:
            print(f"  ✅ Step {i} ({name}) — finished.\n")

    print()
    print("═" * 50)
    print("  PIPELINE COMPLETE")
    print("═" * 50)


if __name__ == "__main__":
    run_pipeline()
