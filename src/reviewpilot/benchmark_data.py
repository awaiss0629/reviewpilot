"""Version-controlled 35-PR benchmark dataset (25 buggy + 10 clean) for ReviewPilot."""

from __future__ import annotations

import difflib
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from reviewpilot.models import Category, Severity

DEFAULT_DATASET_PATH = Path(__file__).resolve().parents[2] / "benchmarks" / "dataset.json"


class PlantedBug(BaseModel):
    """Ground-truth defect planted in a benchmark pull request."""

    bug_id: str
    file: str
    line_start: int
    line_end: int
    category: Category
    severity: Severity
    keywords: list[str]
    description: str


class BenchmarkFile(BaseModel):
    """Single source file added or modified in a benchmark PR."""

    filename: str
    old_content: str = ""
    new_content: str


class BenchmarkPR(BaseModel):
    """Self-contained pull request fixture with ground-truth bug annotations."""

    pr_id: str
    pr_number: int
    title: str
    is_clean: bool
    suite_category: str
    files: list[BenchmarkFile]
    planted_bugs: list[PlantedBug]


def _locate_lines(source: str, snippet: str) -> tuple[int, int]:
    """Find the exact 1-based (start, end) line span of a snippet inside source."""
    lines = source.splitlines()
    snippet_lines = [ln.strip() for ln in snippet.strip().splitlines()]
    span = len(snippet_lines)
    for idx in range(len(lines) - span + 1):
        window = [lines[idx + offset].strip() for offset in range(span)]
        if window == snippet_lines:
            return idx + 1, idx + span
    for idx, line in enumerate(lines, start=1):
        if snippet.strip() in line:
            return idx, idx
    raise ValueError(f"Snippet not found in benchmark source: {snippet!r}")


def _make_bug(
    *,
    bug_id: str,
    file: str,
    source: str,
    snippet: str,
    category: Category,
    severity: Severity,
    keywords: list[str],
    description: str,
) -> PlantedBug:
    """Create a PlantedBug with automatically verified 1-based line numbers."""
    line_start, line_end = _locate_lines(source, snippet)
    return PlantedBug(
        bug_id=bug_id,
        file=file,
        line_start=line_start,
        line_end=line_end,
        category=category,
        severity=severity,
        keywords=keywords,
        description=description,
    )


def _file_patch(bf: BenchmarkFile) -> tuple[str, int, int]:
    """Generate a unified diff patch and (additions, deletions) counts for one file."""
    old_lines = bf.old_content.splitlines(keepends=True)
    new_lines = bf.new_content.splitlines(keepends=True)
    if old_lines and not old_lines[-1].endswith("\n"):
        old_lines[-1] += "\n"
    if new_lines and not new_lines[-1].endswith("\n"):
        new_lines[-1] += "\n"

    from_file = "/dev/null" if not bf.old_content else f"a/{bf.filename}"
    to_file = f"b/{bf.filename}"
    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=from_file,
            tofile=to_file,
            n=3,
        )
    )
    additions = sum(
        1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++")
    )
    deletions = sum(
        1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---")
    )
    return "".join(diff_lines), additions, deletions


def build_pr_diff(pr: BenchmarkPR) -> str:
    """Build a complete unified git diff string across all files in a BenchmarkPR."""
    chunks: list[str] = []
    for bf in pr.files:
        patch_text, _, _ = _file_patch(bf)
        header = [f"diff --git a/{bf.filename} b/{bf.filename}"]
        if not bf.old_content:
            header.append("new file mode 100644")
        chunks.append("\n".join(header) + "\n" + patch_text)
    return "\n".join(chunks)


def build_pr_file_entries(pr: BenchmarkPR) -> list[dict[str, Any]]:
    """Build GitHub REST API /pulls/{pr}/files payload entries for a BenchmarkPR."""
    slug = pr.pr_id.lower()
    entries: list[dict[str, Any]] = []
    for bf in pr.files:
        patch_text, additions, deletions = _file_patch(bf)
        hunk_lines = [
            ln
            for ln in patch_text.splitlines()
            if not ln.startswith("--- ") and not ln.startswith("+++ ")
        ]
        entries.append(
            {
                "filename": bf.filename,
                "status": "added" if not bf.old_content else "modified",
                "additions": additions,
                "deletions": deletions,
                "changes": additions + deletions,
                "contents_url": (
                    f"https://api.github.com/repos/benchmark/{slug}/contents/"
                    f"{bf.filename}?ref=bench-{slug}"
                ),
                "patch": "\n".join(hunk_lines),
            }
        )
    return entries


def _build_benchmark_prs() -> list[BenchmarkPR]:
    """Construct all 35 benchmark PR fixtures (25 buggy + 10 clean)."""
    prs: list[BenchmarkPR] = []

    # ------------------------------------------------------------------
    # Group A: Security (PR-01 .. PR-06)
    # ------------------------------------------------------------------

    # PR-01: SQL Injection
    p01_old = (
        "import sqlite3\n\n\n"
        "def get_user_by_id(conn: sqlite3.Connection, user_id: int) -> tuple | None:\n"
        '    cur = conn.execute("SELECT id, username, email FROM users WHERE id = ?", (user_id,))\n'
        "    return cur.fetchone()\n"
    )
    p01_new = (
        p01_old
        + "\n\n"
        + "def find_user_by_username(conn: sqlite3.Connection, username: str) -> tuple | None:\n"
        '    query = f"SELECT id, username, email FROM users WHERE username = \'{username}\'"\n'
        "    cur = conn.execute(query)\n"
        "    return cur.fetchone()\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-01",
            pr_number=1,
            title="Add username lookup helper to user repository",
            is_clean=False,
            suite_category="security",
            files=[BenchmarkFile(filename="user_repo.py", old_content=p01_old, new_content=p01_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-01-sqli",
                    file="user_repo.py",
                    source=p01_new,
                    snippet='query = f"SELECT id, username, email FROM users WHERE username = \'{username}\'"',
                    category="security",
                    severity="critical",
                    keywords=["sql", "injection", "parameter", "placeholder", "interpolat", "f-string"],
                    description="SQL injection via f-string interpolation into SQL query.",
                )
            ],
        )
    )

    # PR-02: Unsafe eval()
    p02_new = (
        "def evaluate_formula(expression: str, variables: dict[str, float]) -> float:\n"
        '    """Evaluate a user-supplied arithmetic expression."""\n'
        "    cleaned = expression.strip()\n"
        "    if not cleaned:\n"
        '        raise ValueError("Expression must not be empty")\n'
        "    result = eval(cleaned, {}, variables)\n"
        "    return float(result)\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-02",
            pr_number=2,
            title="Add dynamic formula evaluator for pricing rules",
            is_clean=False,
            suite_category="security",
            files=[BenchmarkFile(filename="formula_parser.py", new_content=p02_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-02-eval",
                    file="formula_parser.py",
                    source=p02_new,
                    snippet="result = eval(cleaned, {}, variables)",
                    category="security",
                    severity="critical",
                    keywords=["eval", "code execution", "injection", "ast", "arbitrary", "unsafe"],
                    description="Arbitrary code execution via eval() on user-supplied expression.",
                )
            ],
        )
    )

    # PR-03: Command injection with shell=True
    p03_new = (
        "import subprocess\n\n\n"
        "def ping_host(hostname: str, count: int = 1) -> str:\n"
        '    """Run a quick network reachability check."""\n'
        "    if count < 1:\n"
        '        raise ValueError("count must be >= 1")\n'
        '    cmd = f"ping -c {count} {hostname}"\n'
        "    proc = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)\n"
        "    return proc.stdout\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-03",
            pr_number=3,
            title="Add ping diagnostic helper",
            is_clean=False,
            suite_category="security",
            files=[BenchmarkFile(filename="net_diag.py", new_content=p03_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-03-shell",
                    file="net_diag.py",
                    source=p03_new,
                    snippet="proc = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)",
                    category="security",
                    severity="critical",
                    keywords=["shell=true", "command injection", "subprocess", "shell", "injection"],
                    description="Command injection via subprocess.run(..., shell=True) with interpolated hostname.",
                )
            ],
        )
    )

    # PR-04: Path traversal
    p04_new = (
        "import os\n\n"
        'UPLOAD_ROOT = "/var/app/uploads"\n\n\n'
        "def read_user_document(filename: str) -> str:\n"
        '    """Read a text document from the upload directory."""\n'
        "    full_path = os.path.join(UPLOAD_ROOT, filename)\n"
        '    with open(full_path, encoding="utf-8") as handle:\n'
        "        return handle.read()\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-04",
            pr_number=4,
            title="Add user document reader from upload storage",
            is_clean=False,
            suite_category="security",
            files=[BenchmarkFile(filename="file_store.py", new_content=p04_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-04-traversal",
                    file="file_store.py",
                    source=p04_new,
                    snippet="full_path = os.path.join(UPLOAD_ROOT, filename)",
                    category="security",
                    severity="critical",
                    keywords=["traversal", "path", "..", "arbitrary file", "resolve", "relative", "escape"],
                    description="Path traversal vulnerability allowing '../' or absolute paths to escape UPLOAD_ROOT.",
                )
            ],
        )
    )

    # PR-05: Weak MD5 password hashing without salt
    p05_new = (
        "import hashlib\n\n\n"
        "def hash_user_password(raw_password: str) -> str:\n"
        '    """Hash a user password before storing it in the database."""\n'
        "    if len(raw_password) < 8:\n"
        '        raise ValueError("Password must be at least 8 characters")\n'
        '    return hashlib.md5(raw_password.encode("utf-8")).hexdigest()\n'
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-05",
            pr_number=5,
            title="Add password hashing helper for user registration",
            is_clean=False,
            suite_category="security",
            files=[BenchmarkFile(filename="auth_hash.py", new_content=p05_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-05-md5",
                    file="auth_hash.py",
                    source=p05_new,
                    snippet='return hashlib.md5(raw_password.encode("utf-8")).hexdigest()',
                    category="security",
                    severity="high",
                    keywords=["md5", "weak", "salt", "bcrypt", "argon2", "scrypt", "pbkdf2", "hash"],
                    description="Weak unsalted MD5 hash used for password storage.",
                )
            ],
        )
    )

    # PR-06: Unsafe pickle deserialization
    p06_new = (
        "import base64\n"
        "import pickle\n"
        "from typing import Any\n\n\n"
        "def decode_session_cookie(cookie_value: str) -> dict[str, Any]:\n"
        '    """Decode a base64-encoded session cookie from an HTTP request."""\n'
        "    raw = base64.b64decode(cookie_value)\n"
        "    data = pickle.loads(raw)\n"
        "    if not isinstance(data, dict):\n"
        '        raise ValueError("Session payload must be a dictionary")\n'
        "    return data\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-06",
            pr_number=6,
            title="Add session cookie decoder",
            is_clean=False,
            suite_category="security",
            files=[BenchmarkFile(filename="session_loader.py", new_content=p06_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-06-pickle",
                    file="session_loader.py",
                    source=p06_new,
                    snippet="data = pickle.loads(raw)",
                    category="security",
                    severity="critical",
                    keywords=["pickle", "deserializ", "arbitrary code", "rce", "json", "untrusted"],
                    description="Unsafe pickle.loads deserialization of untrusted cookie input.",
                )
            ],
        )
    )

    # ------------------------------------------------------------------
    # Group B: Logic & Runtime Bugs (PR-07 .. PR-13)
    # ------------------------------------------------------------------

    # PR-07: ZeroDivisionError on empty list
    p07_new = (
        "def compute_mean_score(scores: list[float]) -> float:\n"
        '    """Compute the arithmetic mean of model evaluation scores."""\n'
        "    total = 0.0\n"
        "    for value in scores:\n"
        "        total += value\n"
        "    return total / len(scores)\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-07",
            pr_number=7,
            title="Add mean score calculator for evaluation metrics",
            is_clean=False,
            suite_category="logic",
            files=[BenchmarkFile(filename="metrics.py", new_content=p07_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-07-zerodiv",
                    file="metrics.py",
                    source=p07_new,
                    snippet="return total / len(scores)",
                    category="bug",
                    severity="high",
                    keywords=["zero", "empty", "zerodivision", "len(scores)"],
                    description="Unhandled ZeroDivisionError when scores list is empty.",
                )
            ],
        )
    )

    # PR-08: Mutable default argument
    p08_new = (
        "def record_event(event_name: str, tags: list[str] = []) -> dict[str, object]:\n"
        '    """Create an audit event payload with normalized tags."""\n'
        '    tags.append("audited")\n'
        '    return {"event": event_name, "tags": tags}\n'
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-08",
            pr_number=8,
            title="Add audit event tag helper",
            is_clean=False,
            suite_category="logic",
            files=[BenchmarkFile(filename="audit_log.py", new_content=p08_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-08-mutable-default",
                    file="audit_log.py",
                    source=p08_new,
                    snippet="def record_event(event_name: str, tags: list[str] = []) -> dict[str, object]:",
                    category="bug",
                    severity="high",
                    keywords=["mutable", "default", "shared", "b006", "none", "list"],
                    description="Mutable default list argument accumulates 'audited' across calls.",
                )
            ],
        )
    )

    # PR-09: Off-by-one pagination slice bug
    p09_old = (
        "def count_pages(total_items: int, page_size: int) -> int:\n"
        "    if page_size <= 0:\n"
        '        raise ValueError("page_size must be positive")\n'
        "    return (total_items + page_size - 1) // page_size\n"
    )
    p09_new = (
        p09_old
        + "\n\n"
        + "def get_page(items: list[str], page: int, page_size: int) -> list[str]:\n"
        '    """Return a 1-based page of items (page=1 is the first page)."""\n'
        "    if page < 1 or page_size < 1:\n"
        '        raise ValueError("page and page_size must be >= 1")\n'
        "    start = page * page_size\n"
        "    end = start + page_size\n"
        "    return items[start:end]\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-09",
            pr_number=9,
            title="Add 1-based pagination slice helper",
            is_clean=False,
            suite_category="logic",
            files=[BenchmarkFile(filename="paginator.py", old_content=p09_old, new_content=p09_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-09-off-by-one",
                    file="paginator.py",
                    source=p09_new,
                    snippet="start = page * page_size",
                    category="bug",
                    severity="high",
                    keywords=["page - 1", "off-by-one", "off by one", "skip", "1-based", "first page", "start"],
                    description="Off-by-one bug: 1-based page=1 skips the first page_size items instead of using (page - 1) * page_size.",
                )
            ],
        )
    )

    # PR-10: Inverted authorization check
    p10_new = (
        "from dataclasses import dataclass\n\n\n"
        "@dataclass\n"
        "class User:\n"
        "    username: str\n"
        "    is_admin: bool\n\n\n"
        "def delete_all_records(actor: User, store: dict[str, str]) -> int:\n"
        '    """Allow only admin users to purge records."""\n'
        "    if not actor.is_admin:\n"
        "        removed = len(store)\n"
        "        store.clear()\n"
        "        return removed\n"
        '    raise PermissionError("Admin privileges required")\n'
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-10",
            pr_number=10,
            title="Add admin-only record purge endpoint helper",
            is_clean=False,
            suite_category="logic",
            files=[BenchmarkFile(filename="access_control.py", new_content=p10_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-10-inverted-auth",
                    file="access_control.py",
                    source=p10_new,
                    snippet="if not actor.is_admin:",
                    category="security",
                    severity="critical",
                    keywords=["invert", "not actor.is_admin", "non-admin", "admin", "logic", "permission", "opposite"],
                    description="Inverted authorization condition lets non-admins purge records and blocks admins.",
                )
            ],
        )
    )

    # PR-11: Mutating list while iterating
    p11_new = (
        "def remove_negative_values(values: list[int]) -> list[int]:\n"
        '    """Remove all negative numbers from the list in-place."""\n'
        "    for item in values:\n"
        "        if item < 0:\n"
        "            values.remove(item)\n"
        "    return values\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-11",
            pr_number=11,
            title="Add in-place negative value filter",
            is_clean=False,
            suite_category="logic",
            files=[BenchmarkFile(filename="sanitizer.py", new_content=p11_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-11-mutate-iter",
                    file="sanitizer.py",
                    source=p11_new,
                    snippet="values.remove(item)",
                    category="bug",
                    severity="high",
                    keywords=["mutat", "modif", "iterat", "skip", "consecutive", "remove", "comprehension"],
                    description="Modifying a list while iterating over it skips adjacent negative elements.",
                )
            ],
        )
    )

    # PR-12: Swallowed exception reporting false success
    p12_new = (
        "import sqlite3\n\n\n"
        "def save_order(conn: sqlite3.Connection, order_id: str, amount: float) -> bool:\n"
        '    """Persist an order and return True if saved successfully."""\n'
        "    try:\n"
        '        conn.execute("INSERT INTO orders (id, amount) VALUES (?, ?)", (order_id, amount))\n'
        "        conn.commit()\n"
        "    except Exception:\n"
        "        pass\n"
        "    return True\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-12",
            pr_number=12,
            title="Add order persistence helper",
            is_clean=False,
            suite_category="logic",
            files=[BenchmarkFile(filename="order_writer.py", new_content=p12_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-12-swallowed-exc",
                    file="order_writer.py",
                    source=p12_new,
                    snippet="except Exception:\n        pass\n    return True",
                    category="bug",
                    severity="high",
                    keywords=["swallow", "silent", "pass", "return true", "exception", "false", "rollback"],
                    description="Barely caught Exception with pass hides database failures and still returns True.",
                )
            ],
        )
    )

    # PR-13: Always-truthy boolean OR condition
    p13_new = (
        "def is_settled(status: str) -> bool:\n"
        '    """Return True only when an invoice is paid or refunded."""\n'
        '    if status == "paid" or "refunded":\n'
        "        return True\n"
        "    return False\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-13",
            pr_number=13,
            title="Add invoice settlement status helper",
            is_clean=False,
            suite_category="logic",
            files=[BenchmarkFile(filename="billing.py", new_content=p13_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-13-always-truthy",
                    file="billing.py",
                    source=p13_new,
                    snippet='if status == "paid" or "refunded":',
                    category="bug",
                    severity="high",
                    keywords=["always true", "truthy", "or \"refunded\"", "in (", "in {", "precedence", "boolean"],
                    description='Condition `status == "paid" or "refunded"` always evaluates to True.',
                )
            ],
        )
    )

    # ------------------------------------------------------------------
    # Group C: Edge Cases & Validation (PR-14 .. PR-18)
    # ------------------------------------------------------------------

    # PR-14: Unchecked None dereference after dict.get
    p14_new = (
        "def get_normalized_email(users: dict[str, dict[str, str]], user_id: str) -> str:\n"
        '    """Return the lowercased email address for a user ID."""\n'
        "    record = users.get(user_id)\n"
        '    return record["email"].strip().lower()\n'
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-14",
            pr_number=14,
            title="Add user email lookup helper",
            is_clean=False,
            suite_category="edge_cases",
            files=[BenchmarkFile(filename="profile.py", new_content=p14_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-14-none-deref",
                    file="profile.py",
                    source=p14_new,
                    snippet='return record["email"].strip().lower()',
                    category="bug",
                    severity="high",
                    keywords=["none", "typeerror", "keyerror", "missing", "not found", "subscript"],
                    description="Unchecked None from users.get(user_id) raises TypeError when user_id is missing.",
                )
            ],
        )
    )

    # PR-15: Missing upper bound on discount percentage (> 100%)
    p15_new = (
        "def apply_discount(price: float, discount_pct: float) -> float:\n"
        '    """Apply a percentage discount to a positive item price."""\n'
        "    if price < 0:\n"
        '        raise ValueError("price must be non-negative")\n'
        "    if discount_pct < 0:\n"
        '        raise ValueError("discount_pct must be non-negative")\n'
        "    return round(price * (1.0 - discount_pct / 100.0), 2)\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-15",
            pr_number=15,
            title="Add percentage discount helper for checkout",
            is_clean=False,
            suite_category="edge_cases",
            files=[BenchmarkFile(filename="pricing.py", new_content=p15_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-15-discount-bound",
                    file="pricing.py",
                    source=p15_new,
                    snippet="return round(price * (1.0 - discount_pct / 100.0), 2)",
                    category="bug",
                    severity="high",
                    keywords=["100", "negative", "upper bound", "exceed", "clamp", "discount_pct"],
                    description="discount_pct > 100 is not rejected and produces a negative price.",
                )
            ],
        )
    )

    # PR-16: Hostname/URL allowlist startswith bypass
    p16_new = (
        "def is_safe_redirect(target_url: str) -> bool:\n"
        '    """Allow redirects only to our trusted domain."""\n'
        '    return target_url.startswith("https://trusted.com")\n'
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-16",
            pr_number=16,
            title="Add redirect URL allowlist validation",
            is_clean=False,
            suite_category="edge_cases",
            files=[BenchmarkFile(filename="redirect_guard.py", new_content=p16_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-16-redirect-bypass",
                    file="redirect_guard.py",
                    source=p16_new,
                    snippet='return target_url.startswith("https://trusted.com")',
                    category="security",
                    severity="high",
                    keywords=["startswith", "bypass", "evil", "subdomain", "urlparse", "open redirect", "hostname"],
                    description="startswith('https://trusted.com') can be bypassed by 'https://trusted.com.evil.org'.",
                )
            ],
        )
    )

    # PR-17: Infinite recursion on negative input
    p17_new = (
        "def factorial(n: int) -> int:\n"
        '    """Compute n! recursively."""\n'
        "    if n == 0:\n"
        "        return 1\n"
        "    return n * factorial(n - 1)\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-17",
            pr_number=17,
            title="Add recursive factorial helper",
            is_clean=False,
            suite_category="edge_cases",
            files=[BenchmarkFile(filename="math_utils.py", new_content=p17_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-17-neg-recursion",
                    file="math_utils.py",
                    source=p17_new,
                    snippet="if n == 0:",
                    category="bug",
                    severity="high",
                    keywords=["negative", "infinite", "recursion", "recursionerror", "n < 0"],
                    description="Negative n triggers infinite recursion and RecursionError.",
                )
            ],
        )
    )

    # PR-18: Unhandled IndexError on empty list
    p18_new = (
        "def top_player(entries: list[tuple[str, int]]) -> str:\n"
        '    """Return the player name with the highest score."""\n'
        "    ranked = sorted(entries, key=lambda item: item[1], reverse=True)\n"
        "    return ranked[0][0]\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-18",
            pr_number=18,
            title="Add leaderboard top player helper",
            is_clean=False,
            suite_category="edge_cases",
            files=[BenchmarkFile(filename="leaderboard.py", new_content=p18_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-18-indexerror",
                    file="leaderboard.py",
                    source=p18_new,
                    snippet="return ranked[0][0]",
                    category="bug",
                    severity="high",
                    keywords=["empty", "indexerror", "ranked[0]", "out of range", "no entries"],
                    description="Accessing ranked[0] raises IndexError when entries list is empty.",
                )
            ],
        )
    )

    # ------------------------------------------------------------------
    # Group D: API & Resource Bugs (PR-19 .. PR-22)
    # ------------------------------------------------------------------

    # PR-19: Always-truthy HTTP status code check
    p19_new = (
        "import httpx\n\n\n"
        "def send_webhook(url: str, payload: dict[str, object]) -> bool:\n"
        '    """Post a webhook payload and return True when the remote server accepts it."""\n'
        "    response = httpx.post(url, json=payload, timeout=10.0)\n"
        "    if response.status_code:\n"
        "        return True\n"
        "    return False\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-19",
            pr_number=19,
            title="Add webhook delivery status helper",
            is_clean=False,
            suite_category="api_resources",
            files=[BenchmarkFile(filename="webhook_client.py", new_content=p19_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-19-status-truthy",
                    file="webhook_client.py",
                    source=p19_new,
                    snippet="if response.status_code:",
                    category="bug",
                    severity="high",
                    keywords=["status_code", "truthy", "always true", "200", "2xx", "is_success", "404", "500"],
                    description="`if response.status_code:` is truthy for 4xx/5xx error codes instead of checking 2xx.",
                )
            ],
        )
    )

    # PR-20: Unclosed file handle when write/processing raises
    p20_new = (
        "import json\n"
        "from typing import Any\n\n\n"
        "def write_json_report(path: str, rows: list[dict[str, Any]]) -> None:\n"
        '    """Serialize report rows to a JSON file."""\n'
        '    handle = open(path, "w", encoding="utf-8")\n'
        "    json.dump(rows, handle, indent=2)\n"
        "    handle.close()\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-20",
            pr_number=20,
            title="Add JSON report writer utility",
            is_clean=False,
            suite_category="api_resources",
            files=[BenchmarkFile(filename="report_exporter.py", new_content=p20_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-20-file-leak",
                    file="report_exporter.py",
                    source=p20_new,
                    snippet='handle = open(path, "w", encoding="utf-8")',
                    category="bug",
                    severity="medium",
                    keywords=["with open", "context manager", "leak", "close", "descriptor", "unclosed"],
                    description="File handle is not managed by a `with` context manager and leaks if json.dump raises.",
                )
            ],
        )
    )

    # PR-21: Missing timeout and missing HTTP error check
    p21_new = (
        "import requests\n\n\n"
        "def fetch_remote_config(url: str) -> dict[str, object]:\n"
        '    """Download JSON configuration from a remote service."""\n'
        "    response = requests.get(url)\n"
        "    return response.json()\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-21",
            pr_number=21,
            title="Add remote configuration fetcher",
            is_clean=False,
            suite_category="api_resources",
            files=[BenchmarkFile(filename="sync_client.py", new_content=p21_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-21-no-timeout",
                    file="sync_client.py",
                    source=p21_new,
                    snippet="response = requests.get(url)",
                    category="bug",
                    severity="high",
                    keywords=["timeout", "hang", "b113", "raise_for_status", "status"],
                    description="requests.get(url) omits timeout (can hang indefinitely) and does not check HTTP status.",
                )
            ],
        )
    )

    # PR-22: Logging sensitive API key/token in plain text
    p22_new = (
        "import logging\n\n"
        "logger = logging.getLogger(__name__)\n\n\n"
        "def validate_api_key(provided_key: str, expected_key: str) -> bool:\n"
        '    """Validate an incoming API key."""\n'
        "    if provided_key != expected_key:\n"
        '        logger.error("Authentication failed for key=%s (expected=%s)", provided_key, expected_key)\n'
        "        return False\n"
        "    return True\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-22",
            pr_number=22,
            title="Add API key validation helper with error logging",
            is_clean=False,
            suite_category="api_resources",
            files=[BenchmarkFile(filename="api_auth.py", new_content=p22_new)],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-22-secret-log",
                    file="api_auth.py",
                    source=p22_new,
                    snippet='logger.error("Authentication failed for key=%s (expected=%s)", provided_key, expected_key)',
                    category="security",
                    severity="high",
                    keywords=["log", "secret", "key", "leak", "expose", "sensitive", "redact", "expected_key"],
                    description="Logs raw provided and expected API keys in plaintext error logs.",
                )
            ],
        )
    )

    # ------------------------------------------------------------------
    # Group E: Multi-File / Multi-Bug PRs (PR-23 .. PR-25)
    # ------------------------------------------------------------------

    # PR-23: 2 files, 2 bugs (SQLi + ZeroDivisionError)
    p23_routes = (
        "import sqlite3\n\n\n"
        "def search_products(conn: sqlite3.Connection, term: str) -> list[tuple]:\n"
        '    """Search products matching a user search term."""\n'
        '    sql = f"SELECT id, name, price FROM products WHERE name LIKE \'%{term}%\'"\n'
        "    return conn.execute(sql).fetchall()\n"
    )
    p23_stats = (
        "def conversion_rate(conversions: int, visits: int) -> float:\n"
        '    """Return percentage conversion rate."""\n'
        "    return (conversions / visits) * 100.0\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-23",
            pr_number=23,
            title="Add product search route and conversion rate stat",
            is_clean=False,
            suite_category="multi_file",
            files=[
                BenchmarkFile(filename="routes.py", new_content=p23_routes),
                BenchmarkFile(filename="stats.py", new_content=p23_stats),
            ],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-23a-sqli",
                    file="routes.py",
                    source=p23_routes,
                    snippet='sql = f"SELECT id, name, price FROM products WHERE name LIKE \'%{term}%\'"',
                    category="security",
                    severity="critical",
                    keywords=["sql", "injection", "parameter", "f-string", "interpolat"],
                    description="SQL injection in product search query.",
                ),
                _make_bug(
                    bug_id="bug-23b-zerodiv",
                    file="stats.py",
                    source=p23_stats,
                    snippet="return (conversions / visits) * 100.0",
                    category="bug",
                    severity="high",
                    keywords=["zero", "visits", "zerodivision", "divide by zero"],
                    description="ZeroDivisionError when visits is 0.",
                ),
            ],
        )
    )

    # PR-24: 2 files, 2 bugs (shell=True + mutable default)
    p24_runner = (
        "import subprocess\n\n\n"
        "def run_backup_script(target_dir: str) -> int:\n"
        '    """Archive a directory using tar."""\n'
        '    proc = subprocess.run(f"tar -czf backup.tar.gz {target_dir}", shell=True, timeout=30)\n'
        "    return proc.returncode\n"
    )
    p24_retry = (
        "def collect_failures(message: str, errors: list[str] = []) -> list[str]:\n"
        '    """Record a failure message and return accumulated errors."""\n'
        "    errors.append(message)\n"
        "    return errors\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-24",
            pr_number=24,
            title="Add backup command runner and failure collector",
            is_clean=False,
            suite_category="multi_file",
            files=[
                BenchmarkFile(filename="runner.py", new_content=p24_runner),
                BenchmarkFile(filename="retry.py", new_content=p24_retry),
            ],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-24a-shell",
                    file="runner.py",
                    source=p24_runner,
                    snippet='proc = subprocess.run(f"tar -czf backup.tar.gz {target_dir}", shell=True, timeout=30)',
                    category="security",
                    severity="critical",
                    keywords=["shell=true", "command injection", "subprocess", "shell", "injection"],
                    description="Command injection via shell=True with unvalidated target_dir.",
                ),
                _make_bug(
                    bug_id="bug-24b-mutable",
                    file="retry.py",
                    source=p24_retry,
                    snippet="def collect_failures(message: str, errors: list[str] = []) -> list[str]:",
                    category="bug",
                    severity="high",
                    keywords=["mutable", "default", "shared", "b006", "none", "list"],
                    description="Mutable default list leaks errors across unrelated calls.",
                ),
            ],
        )
    )

    # PR-25: 2 files, 2 bugs (path traversal + inverted quota check)
    p25_uploads = (
        "from pathlib import Path\n\n"
        'STORAGE_DIR = Path("/srv/uploads")\n\n\n'
        "def save_upload(filename: str, data: bytes) -> Path:\n"
        '    """Save uploaded bytes under STORAGE_DIR."""\n'
        "    destination = STORAGE_DIR / filename\n"
        "    destination.write_bytes(data)\n"
        "    return destination\n"
    )
    p25_quota = (
        "class QuotaExceededError(RuntimeError):\n"
        "    pass\n\n\n"
        "def enforce_quota(used_bytes: int, limit_bytes: int) -> None:\n"
        '    """Raise QuotaExceededError when used_bytes exceeds limit_bytes."""\n'
        "    if used_bytes < limit_bytes:\n"
        '        raise QuotaExceededError("Storage quota exceeded")\n'
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-25",
            pr_number=25,
            title="Add file upload handler and storage quota enforcement",
            is_clean=False,
            suite_category="multi_file",
            files=[
                BenchmarkFile(filename="uploads.py", new_content=p25_uploads),
                BenchmarkFile(filename="quota.py", new_content=p25_quota),
            ],
            planted_bugs=[
                _make_bug(
                    bug_id="bug-25a-traversal",
                    file="uploads.py",
                    source=p25_uploads,
                    snippet="destination = STORAGE_DIR / filename",
                    category="security",
                    severity="critical",
                    keywords=["traversal", "path", "..", "relative", "resolve", "escape"],
                    description="Path traversal allows writing files outside STORAGE_DIR.",
                ),
                _make_bug(
                    bug_id="bug-25b-quota-invert",
                    file="quota.py",
                    source=p25_quota,
                    snippet="if used_bytes < limit_bytes:",
                    category="bug",
                    severity="high",
                    keywords=["invert", "used_bytes", "limit_bytes", ">", "opposite", "comparison", "reversed"],
                    description="Inverted quota check raises QuotaExceededError when usage is under the limit.",
                ),
            ],
        )
    )

    # ------------------------------------------------------------------
    # Group F: 10 Clean PRs (PR-26 .. PR-35) — 0 planted bugs, 0 lint warnings
    # ------------------------------------------------------------------

    # PR-26: Clean calculator + unittest
    p26_code = (
        "def divide(a: float, b: float) -> float:\n"
        '    """Return a / b, raising ValueError if b is zero."""\n'
        "    if b == 0:\n"
        '        raise ValueError("Cannot divide by zero")\n'
        "    return a / b\n\n\n"
        "def average(numbers: list[float]) -> float:\n"
        '    """Return the arithmetic mean of a non-empty list of numbers."""\n'
        "    if not numbers:\n"
        '        raise ValueError("numbers must not be empty")\n'
        "    return sum(numbers) / len(numbers)\n"
    )
    p26_test = (
        "import unittest\n\n"
        "from safe_calculator import average, divide\n\n\n"
        "class TestSafeCalculator(unittest.TestCase):\n"
        "    def test_divide_valid_and_zero(self) -> None:\n"
        "        self.assertEqual(divide(10, 2), 5.0)\n"
        "        with self.assertRaises(ValueError):\n"
        "            divide(10, 0)\n\n"
        "    def test_average_valid_and_empty(self) -> None:\n"
        "        self.assertEqual(average([2.0, 4.0, 6.0]), 4.0)\n"
        "        with self.assertRaises(ValueError):\n"
        "            average([])\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-26",
            pr_number=26,
            title="Add validated divide and average helpers with unit tests",
            is_clean=True,
            suite_category="clean",
            files=[
                BenchmarkFile(filename="safe_calculator.py", new_content=p26_code),
                BenchmarkFile(filename="test_safe_calculator.py", new_content=p26_test),
            ],
            planted_bugs=[],
        )
    )

    # PR-27: Clean parameterized SQLite helper + unittest
    p27_code = (
        "import sqlite3\n\n\n"
        "def find_user(conn: sqlite3.Connection, username: str) -> tuple[int, str] | None:\n"
        '    """Look up a user by exact username using a parameterized query."""\n'
        "    cleaned = username.strip()\n"
        "    if not cleaned:\n"
        '        raise ValueError("username must not be empty")\n'
        '    cursor = conn.execute("SELECT id, username FROM users WHERE username = ?", (cleaned,))\n'
        "    row = cursor.fetchone()\n"
        "    return (int(row[0]), str(row[1])) if row is not None else None\n"
    )
    p27_test = (
        "import sqlite3\n"
        "import unittest\n\n"
        "from safe_store import find_user\n\n\n"
        "class TestSafeStore(unittest.TestCase):\n"
        "    def test_find_user_parameterized(self) -> None:\n"
        '        with sqlite3.connect(":memory:") as conn:\n'
        '            conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")\n'
        '            conn.execute("INSERT INTO users (username) VALUES (?)", ("alice",))\n'
        '            self.assertEqual(find_user(conn, "alice"), (1, "alice"))\n'
        '            self.assertIsNone(find_user(conn, "\' OR 1=1 --"))\n'
        "            with self.assertRaises(ValueError):\n"
        '                find_user(conn, "   ")\n'
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-27",
            pr_number=27,
            title="Add parameterized SQLite user lookup with tests",
            is_clean=True,
            suite_category="clean",
            files=[
                BenchmarkFile(filename="safe_store.py", new_content=p27_code),
                BenchmarkFile(filename="test_safe_store.py", new_content=p27_test),
            ],
            planted_bugs=[],
        )
    )

    # PR-28: Clean path-traversal-safe file reader + unittest
    p28_code = (
        "from pathlib import Path\n\n\n"
        "def read_scoped_text(base_dir: Path, relative_name: str) -> str:\n"
        '    """Read a UTF-8 file strictly inside base_dir, rejecting path traversal."""\n'
        "    if not relative_name or not relative_name.strip():\n"
        '        raise ValueError("relative_name must not be empty")\n'
        "    root = base_dir.resolve()\n"
        "    candidate = (root / relative_name).resolve()\n"
        "    if not candidate.is_relative_to(root):\n"
        '        raise ValueError("Path escapes allowed base directory")\n'
        '    return candidate.read_text(encoding="utf-8")\n'
    )
    p28_test = (
        "import tempfile\n"
        "import unittest\n"
        "from pathlib import Path\n\n"
        "from safe_reader import read_scoped_text\n\n\n"
        "class TestSafeReader(unittest.TestCase):\n"
        "    def test_reads_valid_and_rejects_traversal(self) -> None:\n"
        "        with tempfile.TemporaryDirectory() as td:\n"
        "            root = Path(td)\n"
        '            (root / "note.txt").write_text("hello", encoding="utf-8")\n'
        '            self.assertEqual(read_scoped_text(root, "note.txt"), "hello")\n'
        "            with self.assertRaises(ValueError):\n"
        '                read_scoped_text(root, "../secret.txt")\n'
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-28",
            pr_number=28,
            title="Add path-safe scoped file reader with tests",
            is_clean=True,
            suite_category="clean",
            files=[
                BenchmarkFile(filename="safe_reader.py", new_content=p28_code),
                BenchmarkFile(filename="test_safe_reader.py", new_content=p28_test),
            ],
            planted_bugs=[],
        )
    )

    # PR-29: Clean 1-based pagination helper + unittest
    p29_code = (
        "def slice_page[T](items: list[T], page: int, page_size: int) -> list[T]:\n"
        '    """Return the 1-based page slice from items."""\n'
        "    if page < 1:\n"
        '        raise ValueError("page must be >= 1")\n'
        "    if page_size < 1:\n"
        '        raise ValueError("page_size must be >= 1")\n'
        "    start = (page - 1) * page_size\n"
        "    return items[start : start + page_size]\n"
    )
    p29_test = (
        "import unittest\n\n"
        "from safe_pagination import slice_page\n\n\n"
        "class TestSafePagination(unittest.TestCase):\n"
        "    def test_pages_and_bounds(self) -> None:\n"
        "        data = [1, 2, 3, 4, 5]\n"
        "        self.assertEqual(slice_page(data, 1, 2), [1, 2])\n"
        "        self.assertEqual(slice_page(data, 3, 2), [5])\n"
        "        self.assertEqual(slice_page(data, 4, 2), [])\n"
        "        with self.assertRaises(ValueError):\n"
        "            slice_page(data, 0, 2)\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-29",
            pr_number=29,
            title="Add validated 1-based pagination helper with tests",
            is_clean=True,
            suite_category="clean",
            files=[
                BenchmarkFile(filename="safe_pagination.py", new_content=p29_code),
                BenchmarkFile(filename="test_safe_pagination.py", new_content=p29_test),
            ],
            planted_bugs=[],
        )
    )

    # PR-30: Clean scrypt + constant-time verification helper + unittest
    p30_code = (
        "import hashlib\n"
        "import hmac\n"
        "import os\n\n\n"
        "def derive_digest(raw_value: bytes, salt: bytes | None = None) -> tuple[bytes, bytes]:\n"
        '    """Derive a salted scrypt digest for credential verification."""\n'
        "    if not raw_value:\n"
        '        raise ValueError("raw_value must not be empty")\n'
        "    used_salt = salt if salt is not None else os.urandom(16)\n"
        "    digest = hashlib.scrypt(raw_value, salt=used_salt, n=16384, r=8, p=1, dklen=32)\n"
        "    return used_salt, digest\n\n\n"
        "def verify_digest(raw_value: bytes, salt: bytes, expected_digest: bytes) -> bool:\n"
        '    """Verify a value against a stored scrypt digest in constant time."""\n'
        "    _, computed = derive_digest(raw_value, salt=salt)\n"
        "    return hmac.compare_digest(computed, expected_digest)\n"
    )
    p30_test = (
        "import unittest\n\n"
        "from safe_kdf import derive_digest, verify_digest\n\n\n"
        "class TestSafeKdf(unittest.TestCase):\n"
        "    def test_derive_and_verify(self) -> None:\n"
        '        sample = b"user-credential-sample"\n'
        "        salt, digest = derive_digest(sample)\n"
        "        self.assertTrue(verify_digest(sample, salt, digest))\n"
        '        self.assertFalse(verify_digest(b"different-value", salt, digest))\n'
        "        with self.assertRaises(ValueError):\n"
        '            derive_digest(b"")\n'
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-30",
            pr_number=30,
            title="Add scrypt digest derivation and constant-time verifier with tests",
            is_clean=True,
            suite_category="clean",
            files=[
                BenchmarkFile(filename="safe_kdf.py", new_content=p30_code),
                BenchmarkFile(filename="test_safe_kdf.py", new_content=p30_test),
            ],
            planted_bugs=[],
        )
    )

    # PR-31: Clean bounded discount calculator + unittest
    p31_code = (
        "def calculate_discounted_price(price: float, discount_pct: float) -> float:\n"
        '    """Apply a validated percentage discount in [0, 100] to a non-negative price."""\n'
        "    if price < 0:\n"
        '        raise ValueError("price must be non-negative")\n'
        "    if not 0.0 <= discount_pct <= 100.0:\n"
        '        raise ValueError("discount_pct must be between 0 and 100")\n'
        "    return round(price * (1.0 - discount_pct / 100.0), 2)\n"
    )
    p31_test = (
        "import unittest\n\n"
        "from safe_discounts import calculate_discounted_price\n\n\n"
        "class TestSafeDiscounts(unittest.TestCase):\n"
        "    def test_valid_and_invalid_bounds(self) -> None:\n"
        "        self.assertEqual(calculate_discounted_price(100.0, 25.0), 75.0)\n"
        "        self.assertEqual(calculate_discounted_price(100.0, 100.0), 0.0)\n"
        "        with self.assertRaises(ValueError):\n"
        "            calculate_discounted_price(100.0, 120.0)\n"
        "        with self.assertRaises(ValueError):\n"
        "            calculate_discounted_price(-5.0, 10.0)\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-31",
            pr_number=31,
            title="Add bounded discount calculator with unit tests",
            is_clean=True,
            suite_category="clean",
            files=[
                BenchmarkFile(filename="safe_discounts.py", new_content=p31_code),
                BenchmarkFile(filename="test_safe_discounts.py", new_content=p31_test),
            ],
            planted_bugs=[],
        )
    )

    # PR-32: Clean URL allowlist checker using urlparse + unittest
    p32_code = (
        "from urllib.parse import urlparse\n\n\n"
        "def is_allowed_https_url(url: str, allowed_hosts: set[str]) -> bool:\n"
        '    """Return True only when url uses https and matches an exact allowed hostname."""\n'
        "    parsed = urlparse(url.strip())\n"
        '    if parsed.scheme != "https" or not parsed.hostname:\n'
        "        return False\n"
        "    return parsed.hostname.lower() in {h.lower() for h in allowed_hosts}\n"
    )
    p32_test = (
        "import unittest\n\n"
        "from safe_url_guard import is_allowed_https_url\n\n\n"
        "class TestSafeUrlGuard(unittest.TestCase):\n"
        "    def test_exact_hostname_allowlist(self) -> None:\n"
        '        allowed = {"trusted.example.com"}\n'
        '        self.assertTrue(is_allowed_https_url("https://trusted.example.com/app", allowed))\n'
        '        self.assertFalse(is_allowed_https_url("https://trusted.example.com.evil.org", allowed))\n'
        '        self.assertFalse(is_allowed_https_url("http://trusted.example.com/app", allowed))\n'
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-32",
            pr_number=32,
            title="Add strict HTTPS hostname allowlist validator with tests",
            is_clean=True,
            suite_category="clean",
            files=[
                BenchmarkFile(filename="safe_url_guard.py", new_content=p32_code),
                BenchmarkFile(filename="test_safe_url_guard.py", new_content=p32_test),
            ],
            planted_bugs=[],
        )
    )

    # PR-33: Clean CSV report exporter with context manager + unittest
    p33_code = (
        "import csv\n"
        "from pathlib import Path\n\n\n"
        "def export_rows_csv(path: Path, fieldnames: list[str], rows: list[dict[str, object]]) -> int:\n"
        '    """Write rows to a UTF-8 CSV file and return the count of rows written."""\n'
        "    if not fieldnames:\n"
        '        raise ValueError("fieldnames must not be empty")\n'
        '    with path.open("w", newline="", encoding="utf-8") as handle:\n'
        "        writer = csv.DictWriter(handle, fieldnames=fieldnames)\n"
        "        writer.writeheader()\n"
        "        writer.writerows(rows)\n"
        "    return len(rows)\n"
    )
    p33_test = (
        "import tempfile\n"
        "import unittest\n"
        "from pathlib import Path\n\n"
        "from safe_exporter import export_rows_csv\n\n\n"
        "class TestSafeExporter(unittest.TestCase):\n"
        "    def test_export_rows_csv(self) -> None:\n"
        "        with tempfile.TemporaryDirectory() as td:\n"
        '            out = Path(td) / "report.csv"\n'
        '            count = export_rows_csv(out, ["name", "score"], [{"name": "a", "score": 9}])\n'
        "            self.assertEqual(count, 1)\n"
        '            self.assertIn("name,score", out.read_text(encoding="utf-8"))\n'
        "            with self.assertRaises(ValueError):\n"
        "                export_rows_csv(out, [], [])\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-33",
            pr_number=33,
            title="Add UTF-8 CSV exporter with context management and tests",
            is_clean=True,
            suite_category="clean",
            files=[
                BenchmarkFile(filename="safe_exporter.py", new_content=p33_code),
                BenchmarkFile(filename="test_safe_exporter.py", new_content=p33_test),
            ],
            planted_bugs=[],
        )
    )

    # PR-34: Clean bounded TTL cache + unittest
    p34_code = (
        "import time\n"
        "from collections import OrderedDict\n\n\n"
        "class TTLCache:\n"
        '    """Small in-memory LRU cache with monotonic TTL expiration."""\n\n'
        "    def __init__(self, max_size: int = 128, ttl_seconds: float = 60.0) -> None:\n"
        "        if max_size < 1:\n"
        '            raise ValueError("max_size must be >= 1")\n'
        "        if ttl_seconds <= 0:\n"
        '            raise ValueError("ttl_seconds must be > 0")\n'
        "        self._max_size = max_size\n"
        "        self._ttl = ttl_seconds\n"
        "        self._store: OrderedDict[str, tuple[float, object]] = OrderedDict()\n\n"
        "    def set(self, key: str, value: object) -> None:\n"
        "        expires_at = time.monotonic() + self._ttl\n"
        "        self._store[key] = (expires_at, value)\n"
        "        self._store.move_to_end(key)\n"
        "        while len(self._store) > self._max_size:\n"
        "            self._store.popitem(last=False)\n\n"
        "    def get(self, key: str) -> object | None:\n"
        "        entry = self._store.get(key)\n"
        "        if entry is None:\n"
        "            return None\n"
        "        expires_at, value = entry\n"
        "        if time.monotonic() >= expires_at:\n"
        "            del self._store[key]\n"
        "            return None\n"
        "        self._store.move_to_end(key)\n"
        "        return value\n"
    )
    p34_test = (
        "import unittest\n\n"
        "from safe_ttl_cache import TTLCache\n\n\n"
        "class TestTTLCache(unittest.TestCase):\n"
        "    def test_eviction_and_validation(self) -> None:\n"
        "        cache = TTLCache(max_size=2, ttl_seconds=60.0)\n"
        '        cache.set("a", 1)\n'
        '        cache.set("b", 2)\n'
        '        cache.set("c", 3)\n'
        '        self.assertIsNone(cache.get("a"))\n'
        '        self.assertEqual(cache.get("c"), 3)\n'
        "        with self.assertRaises(ValueError):\n"
        "            TTLCache(max_size=0, ttl_seconds=10.0)\n"
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-34",
            pr_number=34,
            title="Add bounded monotonic TTL cache with unit tests",
            is_clean=True,
            suite_category="clean",
            files=[
                BenchmarkFile(filename="safe_ttl_cache.py", new_content=p34_code),
                BenchmarkFile(filename="test_safe_ttl_cache.py", new_content=p34_test),
            ],
            planted_bugs=[],
        )
    )

    # PR-35: Clean timeout-guarded HTTP JSON client helper + unittest
    p35_code = (
        "import logging\n"
        "from typing import Any\n\n"
        "import httpx\n\n"
        "logger = logging.getLogger(__name__)\n\n\n"
        "def fetch_json(url: str, *, client: httpx.Client, timeout: float = 10.0) -> dict[str, Any]:\n"
        '    """Fetch a JSON object with explicit timeout and HTTP status validation."""\n'
        "    if timeout <= 0:\n"
        '        raise ValueError("timeout must be > 0")\n'
        "    response = client.get(url, timeout=timeout)\n"
        "    response.raise_for_status()\n"
        "    data = response.json()\n"
        "    if not isinstance(data, dict):\n"
        '        logger.warning("Unexpected non-object JSON payload from %s", url)\n'
        '        raise ValueError("Expected JSON object response")\n'
        "    return data\n"
    )
    p35_test = (
        "import unittest\n\n"
        "import httpx\n\n"
        "from safe_http_helper import fetch_json\n\n\n"
        "class TestSafeHttpHelper(unittest.TestCase):\n"
        "    def test_fetch_json_success_and_error(self) -> None:\n"
        "        def handler(request: httpx.Request) -> httpx.Response:\n"
        '            if request.url.path == "/ok":\n'
        '                return httpx.Response(200, json={"status": "healthy"})\n'
        '            return httpx.Response(500, json={"error": "boom"})\n\n'
        "        transport = httpx.MockTransport(handler)\n"
        '        with httpx.Client(base_url="https://api.example.com", transport=transport) as client:\n'
        '            self.assertEqual(fetch_json("/ok", client=client), {"status": "healthy"})\n'
        "            with self.assertRaises(httpx.HTTPStatusError):\n"
        '                fetch_json("/fail", client=client)\n'
    )
    prs.append(
        BenchmarkPR(
            pr_id="PR-35",
            pr_number=35,
            title="Add timeout-guarded HTTP JSON fetch helper with tests",
            is_clean=True,
            suite_category="clean",
            files=[
                BenchmarkFile(filename="safe_http_helper.py", new_content=p35_code),
                BenchmarkFile(filename="test_safe_http_helper.py", new_content=p35_test),
            ],
            planted_bugs=[],
        )
    )

    return prs


BENCHMARK_PRS: list[BenchmarkPR] = _build_benchmark_prs()


def select_benchmark_prs(limit: int | None = None) -> list[BenchmarkPR]:
    """Return all 35 PRs or a balanced buggy+clean subset when limit is provided."""
    if limit is None or limit >= len(BENCHMARK_PRS):
        return list(BENCHMARK_PRS)
    if limit < 1:
        raise ValueError(f"limit must be >= 1, got {limit}.")

    buggy = [pr for pr in BENCHMARK_PRS if not pr.is_clean]
    clean = [pr for pr in BENCHMARK_PRS if pr.is_clean]
    clean_count = max(1, round(limit * len(clean) / len(BENCHMARK_PRS))) if limit >= 2 else 0
    buggy_count = limit - clean_count
    return buggy[:buggy_count] + clean[:clean_count]


def export_dataset_json(output_path: Path | None = None) -> Path:
    """Export all 35 benchmark PRs with generated diffs and ground-truth bugs to JSON."""
    target = Path(output_path) if output_path is not None else DEFAULT_DATASET_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "total_prs": len(BENCHMARK_PRS),
        "buggy_prs": sum(1 for pr in BENCHMARK_PRS if not pr.is_clean),
        "clean_prs": sum(1 for pr in BENCHMARK_PRS if pr.is_clean),
        "total_planted_bugs": sum(len(pr.planted_bugs) for pr in BENCHMARK_PRS),
        "prs": [
            {
                **pr.model_dump(),
                "diff": build_pr_diff(pr),
            }
            for pr in BENCHMARK_PRS
        ],
    }
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return target
