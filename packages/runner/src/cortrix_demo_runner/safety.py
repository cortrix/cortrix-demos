from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

from .errors import DemoContractError


CJK_PATTERN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
PRIVATE_PATTERNS = {
    "/" + "Users/": "local absolute path",
    "Cortrix" + "GTM": "private control-plane name",
    "project" + "-ops/": "private control-plane path",
    "docs/" + "agentic/": "internal agentic path",
    "-----BEGIN " + "PRIVATE KEY-----": "private-key marker",
    "-----BEGIN OPENSSH " + "PRIVATE KEY-----": "private-key marker",
}
SECRET_ASSIGNMENT = re.compile(r"(?:DEEPSEEK_API_KEY|OPENAI_API_KEY|API_KEY)\s*[:=]\s*[\"']?(?![<$({])[A-Za-z0-9_\-]{12,}")
PRIVATE_IPV4 = re.compile(r"\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})\b")
# Keep the approved local preview address out of tracked text as one literal so
# the scanner can inspect its own source without granting itself a blanket pass.
PREFERRED_LOCAL_PREVIEW_ADDRESS = ".".join(("192", "168", "50", "75"))
ALLOWED_PRIVATE_IPV4 = {Path("Makefile"): {PREFERRED_LOCAL_PREVIEW_ADDRESS}}
TEXT_SUFFIXES = {"", ".c", ".cc", ".cpp", ".css", ".h", ".html", ".ini", ".js", ".json", ".md", ".py", ".sh", ".toml", ".txt", ".yaml", ".yml"}


DATA_LANGUAGES = ("en", "zh-CN")
DEFAULT_DATA_LANGUAGE = "en"
# Only these scenario subdirectories hold semantic input: the documents to ingest,
# the questions, and the expected answers. Everything else stays English.
CJK_DATA_DIRECTORIES = ("fixtures", "expected")


def scenario_data_language(scenario: dict[str, Any]) -> str:
    value = scenario.get("data_language", DEFAULT_DATA_LANGUAGE)
    if value not in DATA_LANGUAGES:
        raise DemoContractError(f"Scenario data_language must be one of {', '.join(DATA_LANGUAGES)}")
    return value


def cjk_data_scenarios(root: Path) -> set[str]:
    """Return scenario directory names that declare zh-CN data."""
    scenarios_root = root / "scenarios"
    found: set[str] = set()
    if not scenarios_root.is_dir():
        return found
    for contract in sorted(scenarios_root.glob("*/scenario.json")):
        try:
            scenario = json.loads(contract.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(scenario, dict) and scenario.get("data_language") == "zh-CN":
            found.add(contract.parent.name)
    return found


def cjk_allowed_for(relative: Path, zh_scenarios: set[str]) -> bool:
    parts = PurePosixPath(relative.as_posix()).parts
    return len(parts) >= 4 and parts[0] == "scenarios" and parts[1] in zh_scenarios and parts[2] in CJK_DATA_DIRECTORIES


def cjk_object_keys(value: Any) -> list[str]:
    keys: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            if CJK_PATTERN.search(str(key)):
                keys.append(str(key))
            keys.extend(cjk_object_keys(child))
    elif isinstance(value, list):
        for child in value:
            keys.extend(cjk_object_keys(child))
    return keys


def repository_files(root: Path) -> list[Path]:
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        check=True,
        capture_output=True,
    )
    paths = [item for item in result.stdout.decode("utf-8").split("\0") if item]
    return [root / item for item in paths]


def scan_public_safety(root: Path) -> list[str]:
    failures: list[str] = []
    license_path = root / "LICENSE"
    if not license_path.is_file():
        failures.append("The root LICENSE must contain Apache License 2.0")
    else:
        license_text = license_path.read_text(encoding="utf-8")
        if "Apache License" not in license_text or "Version 2.0" not in license_text:
            failures.append("The root LICENSE must contain Apache License 2.0")
    if not (root / "NOTICE").is_file():
        failures.append("The root NOTICE file is required")
    workflows = root / ".github" / "workflows"
    if workflows.exists() and any(path.suffix in {".yml", ".yaml"} for path in workflows.rglob("*")):
        failures.append("GitHub Actions workflows are not allowed in the initial bootstrap")
    zh_scenarios = cjk_data_scenarios(root)
    for path in repository_files(root):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        relative = path.relative_to(root)
        failures.extend(scan_text(text, relative, cjk_allowed=cjk_allowed_for(relative, zh_scenarios)))
    return failures


def scan_text(text: str, relative: Path, *, cjk_allowed: bool = False) -> list[str]:
    failures: list[str] = []
    if CJK_PATTERN.search(text):
        if not cjk_allowed:
            failures.append(f"CJK text is allowed only in data, question, and expected-answer files of zh-CN scenarios: {relative}")
        elif relative.suffix.lower() == ".json":
            try:
                bad_keys = cjk_object_keys(json.loads(text))
            except ValueError:
                bad_keys = []
            if bad_keys:
                failures.append(f"CJK text is not allowed in JSON keys: {relative}")
    for pattern, label in PRIVATE_PATTERNS.items():
        if pattern in text:
            failures.append(f"Found {label} in {relative}")
    if SECRET_ASSIGNMENT.search(text):
        failures.append(f"Found a secret-like assignment in {relative}")
    allowed = ALLOWED_PRIVATE_IPV4.get(relative, set())
    unexpected_private_ipv4 = sorted({match.group(0) for match in PRIVATE_IPV4.finditer(text)} - allowed)
    for address in unexpected_private_ipv4:
        failures.append(f"Found a private IPv4 literal in {relative}: {address}")
    return failures


def require_safe(root: Path) -> None:
    failures = scan_public_safety(root)
    if failures:
        raise DemoContractError("Public-safety validation failed:\n- " + "\n- ".join(failures))
