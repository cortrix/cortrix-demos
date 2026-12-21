"""Capability matrix scenarios.

A capability matrix scenario loads fixture documents into one or more Cortrix
namespaces and then runs a list of cases. Each case exercises one capability
through the public REST API and is judged by deterministic assertions.

Evidence written by a live run is ASCII-only. Response text is never stored;
only hashes, lengths, ranks, resolved document IDs, and anchor IDs are.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .catalog import scenario_entry, _require_relative_file
from .errors import DemoContractError
from .io import read_json, sha256_file, write_json
from .safety import DATA_LANGUAGES

KIND_MATRIX = "capability_matrix"
KIND_COMPARISON = "comparison"
MATRIX_STATUSES = ("candidate", "accepted")
DATA_PROVENANCE_VALUES = ("synthetic", "official", "mixed")
API_PREFIX = "/api/v1"
# Document lifecycle per the Cortrix API (Document.status): pending, parsing, chunking,
# embedding, indexing, then ready or failed. Only ready and failed are terminal.
TERMINAL_DOCUMENT_STATUSES = {"ready", "failed"}
REQUEST_TIMEOUT_SECONDS = 120
DEFAULT_WAIT_TIMEOUT_SECONDS = 600.0
DEFAULT_POLL_INTERVAL_SECONDS = 2.0
STEP_TYPES = ("create_namespace", "upload", "query", "operations")
SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
REGISTRY_REQUIRED_KEYS = ("id", "display_name", "kind", "scenario_contract", "validation_contract", "human_guide", "status")
SCENARIO_REQUIRED_KEYS = (
    "schema_version", "id", "display_name", "title", "kind", "scenario_version", "data_language",
    "data_provenance", "construction_note", "requires", "fixtures", "cases", "gold",
    "validation_contract", "capabilities", "locales", "evidence_schema",
)

# assertion type -> (required field -> kind, step kind each step field must point at)
ASSERTION_FIELDS: dict[str, dict[str, str]] = {
    "top_result_document": {"step": "step", "document_id": "str"},
    "results_only_from_documents": {"step": "step", "document_ids": "strlist"},
    "anchor_in_result": {"step": "step", "anchor": "str", "max_rank": "rank"},
    "anchor_in_parent": {"step": "step", "anchors": "strlist", "rank": "rank"},
    "anchor_rank_improves": {"step_before": "step", "step_after": "step", "anchor": "str"},
    "namespaces_present": {"step": "step", "namespaces": "strlist"},
    "upload_status": {"step": "step", "status": "str"},
    "operations_match": {"step": "step", "action": "str", "summary_contains": "ascii", "min_count": "rank"},
}
ASSERTION_STEP_TYPE = {
    "top_result_document": "query",
    "results_only_from_documents": "query",
    "anchor_in_result": "query",
    "anchor_in_parent": "query",
    "anchor_rank_improves": "query",
    "namespaces_present": "query",
    "upload_status": "upload",
    "operations_match": "operations",
}


# ---------------------------------------------------------------- helpers


def is_ascii(value: str) -> bool:
    return value.isascii()


def safe_text(value: Any) -> Any:
    """Return an ASCII-safe stand-in for a server-provided string."""
    if isinstance(value, str) and not value.isascii():
        return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()
    return value


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize_ws(value: str) -> str:
    return "".join(value.split())


def non_ascii_keys(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            if not str(key).isascii():
                found.append(str(key))
            found.extend(non_ascii_keys(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(non_ascii_keys(child))
    return found


def count_occurrences(text: str, needle: str) -> int:
    if not needle:
        return 0
    count = 0
    start = text.find(needle)
    while start != -1:
        count += 1
        start = text.find(needle, start + 1)
    return count


def locate_span(text: str, content: str) -> list[int] | None:
    """Find [start, end) of content inside text: exact first, then whitespace-normalized."""
    if not content:
        return None
    index = text.find(content)
    if index != -1:
        return [index, index + len(content)]
    kept = [(i, ch) for i, ch in enumerate(text) if not ch.isspace()]
    haystack = "".join(ch for _, ch in kept)
    needle = normalize_ws(content)
    if not needle:
        return None
    position = haystack.find(needle)
    if position == -1:
        return None
    return [kept[position][0], kept[position + len(needle) - 1][0] + 1]


def _inside(base: Path, value: object, label: str) -> Path:
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        raise DemoContractError(f"{label} must be a non-empty relative path")
    root = base.resolve()
    path = (root / value).resolve()
    if root not in path.parents:
        raise DemoContractError(f"{label} escapes its root", structured_data={"path": value})
    return path


def scenario_directory(root: Path, scenario_id: str) -> Path:
    return root / "scenarios" / scenario_id


def entry_kind(entry: dict[str, Any]) -> str:
    kind = entry.get("kind", KIND_COMPARISON)
    if kind not in (KIND_COMPARISON, KIND_MATRIX):
        raise DemoContractError("Scenario registry kind is invalid", structured_data={"scenario_id": entry.get("id"), "kind": safe_text(kind) if isinstance(kind, str) else None})
    return kind


def validate_registry_entry(root: Path, entry: dict[str, Any]) -> None:
    missing = [key for key in REGISTRY_REQUIRED_KEYS if not isinstance(entry.get(key), str) or not entry.get(key)]
    if missing:
        raise DemoContractError(
            "Capability matrix registry entry is incomplete",
            structured_data={"scenario_id": entry.get("id"), "missing": missing, "next_action": "Add the missing keys to the scenario entry in scenarios/registry.json."},
        )
    if entry["status"] not in MATRIX_STATUSES:
        raise DemoContractError("Capability matrix status must be candidate or accepted", structured_data={"scenario_id": entry["id"]})
    if "latest_candidate" not in entry:
        raise DemoContractError("Capability matrix registry entry needs latest_candidate (a path or null)", structured_data={"scenario_id": entry["id"]})
    latest = entry["latest_candidate"]
    if latest is None:
        if entry["status"] != "candidate":
            raise DemoContractError("Only a candidate scenario may have a null latest_candidate", structured_data={"scenario_id": entry["id"]})
    else:
        _require_relative_file(root / "scenarios", latest, "Latest candidate pointer")
    for key in ("scenario_contract", "validation_contract", "human_guide"):
        _require_relative_file(root / "scenarios", entry[key], f"Registry {key}")


# ---------------------------------------------------------------- loading


def load_matrix_files(root: Path, scenario_id: str) -> dict[str, Any]:
    base = scenario_directory(root, scenario_id)
    scenario = read_json(base / "scenario.json")
    fixtures = scenario.get("fixtures")
    manifest_rel = fixtures.get("manifest") if isinstance(fixtures, dict) else None
    manifest_path = _inside(base, manifest_rel, "Fixture manifest")
    cases_path = _inside(base, scenario.get("cases"), "Cases file")
    gold_path = _inside(base, scenario.get("gold"), "Gold file")
    validation_path = _inside(base, scenario.get("validation_contract"), "Validation contract")
    return {
        "base": base,
        "scenario": scenario,
        "manifest": read_json(manifest_path),
        "manifest_path": manifest_path,
        "cases": read_json(cases_path),
        "gold": read_json(gold_path),
        "validation": read_json(validation_path),
    }


# ---------------------------------------------------------------- validation


def validate_matrix_scenario(root: Path, scenario_id: str) -> list[str]:
    failures: list[str] = []
    try:
        entry = scenario_entry(root, scenario_id)
        validate_registry_entry(root, entry)
        data = load_matrix_files(root, scenario_id)
    except (DemoContractError, OSError, ValueError) as exc:
        return [str(exc)]
    scenario, manifest, cases, gold, validation = (data[key] for key in ("scenario", "manifest", "cases", "gold", "validation"))
    base: Path = data["base"]

    for label, value in (("scenario.json", scenario), ("fixtures manifest", manifest), ("cases.json", cases), ("gold.json", gold), ("validation.json", validation)):
        bad = non_ascii_keys(value)
        if bad:
            failures.append(f"{label} has non-ASCII JSON keys")

    failures.extend(_validate_scenario_contract(scenario, scenario_id, entry))
    capabilities = scenario.get("capabilities") if isinstance(scenario.get("capabilities"), list) else []
    documents, namespace_ids = _validate_manifest(manifest, data["manifest_path"].parent, scenario, scenario_id, failures)
    anchors = _validate_gold_anchors(gold, documents, data["manifest_path"].parent, scenario_id, failures)
    case_list = _validate_cases(cases, scenario_id, capabilities, documents, namespace_ids, failures)
    _validate_gold_cases(gold, case_list, anchors, documents, namespace_ids, failures)
    _validate_matrix_validation_contract(validation, scenario, scenario_id, documents, case_list, gold, failures)
    return failures


def _validate_scenario_contract(scenario: dict[str, Any], scenario_id: str, entry: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    for key in SCENARIO_REQUIRED_KEYS:
        if key not in scenario:
            failures.append(f"scenario.json is missing {key}")
    if scenario.get("schema_version") != 1:
        failures.append("scenario.json schema_version must be 1")
    if scenario.get("id") != scenario_id:
        failures.append("scenario.json id does not match its directory")
    if scenario.get("kind") != KIND_MATRIX:
        failures.append("scenario.json kind must be capability_matrix")
    if entry.get("id") != scenario_id:
        failures.append("Registry id does not match the scenario")
    if scenario.get("display_name") != entry.get("display_name"):
        failures.append("scenario.json display_name does not match the registry")
    if scenario.get("data_language") not in DATA_LANGUAGES:
        failures.append("scenario.json data_language must be en or zh-CN")
    if scenario.get("data_provenance") not in DATA_PROVENANCE_VALUES:
        failures.append("scenario.json data_provenance must be synthetic, official, or mixed")
    requires = scenario.get("requires")
    if not isinstance(requires, dict) or not isinstance(requires.get("cortrix_source_revision"), str) or not HEX40.match(requires["cortrix_source_revision"]):
        failures.append("scenario.json requires.cortrix_source_revision must be a 40-character hex revision")
    if scenario.get("evidence_schema") != 1:
        failures.append("Evidence schema must be version 1")
    capabilities = scenario.get("capabilities")
    if not isinstance(capabilities, list) or not capabilities or any(not isinstance(item, str) or not SLUG.match(item) for item in capabilities) or len(set(capabilities)) != len(capabilities):
        failures.append("scenario.json capabilities must be a non-empty list of unique ASCII slugs")
    locales = scenario.get("locales")
    if not isinstance(locales, dict) or not isinstance(locales.get("default"), str) or locales.get("default") not in (locales.get("available") or []):
        failures.append("Scenario locale bundle must include its default locale")
    for key in ("title", "construction_note", "scenario_version"):
        if not isinstance(scenario.get(key), str) or not scenario.get(key):
            failures.append(f"scenario.json {key} must be a non-empty string")
    return failures


def _validate_manifest(manifest: dict[str, Any], fixtures_root: Path, scenario: dict[str, Any], scenario_id: str, failures: list[str]) -> tuple[dict[str, dict[str, Any]], set[str]]:
    if manifest.get("schema_version") != 1:
        failures.append("Fixture manifest schema_version must be 1")
    if manifest.get("scenario_id") != scenario_id:
        failures.append("Fixture manifest scenario_id does not match")
    namespace_ids: set[str] = set()
    namespaces = manifest.get("namespaces")
    if not isinstance(namespaces, list) or not namespaces:
        failures.append("Fixture manifest needs a non-empty namespaces list")
        namespaces = []
    for item in namespaces:
        ns_id = item.get("id") if isinstance(item, dict) else None
        if not isinstance(ns_id, str) or not SLUG.match(ns_id) or not isinstance(item.get("role"), str):
            failures.append("Fixture namespace entries need an ASCII id and a role")
        elif ns_id in namespace_ids:
            failures.append(f"Duplicate namespace id: {ns_id}")
        else:
            namespace_ids.add(ns_id)
    documents: dict[str, dict[str, Any]] = {}
    kinds: set[str] = set()
    raw_documents = manifest.get("documents")
    if not isinstance(raw_documents, list) or not raw_documents:
        failures.append("Fixture manifest needs a non-empty documents list")
        raw_documents = []
    for index, document in enumerate(raw_documents):
        if not isinstance(document, dict):
            failures.append(f"Fixture document {index} is not an object")
            continue
        doc_id = document.get("document_id")
        label = f"document {doc_id if isinstance(doc_id, str) else index}"
        if not isinstance(doc_id, str) or not SLUG.match(doc_id):
            failures.append(f"Fixture document {index} needs an ASCII slug document_id")
            continue
        if doc_id in documents:
            failures.append(f"Duplicate document_id: {doc_id}")
            continue
        documents[doc_id] = document
        try:
            path = _inside(fixtures_root, document.get("path"), f"{label} path")
        except DemoContractError as exc:
            failures.append(str(exc))
            path = None
        if path is not None:
            if not path.is_file():
                failures.append(f"{label} file is missing: {document.get('path')}")
            elif sha256_file(path) != document.get("sha256"):
                failures.append(f"{label} checksum mismatch: {document.get('path')}")
        if document.get("namespace") not in namespace_ids:
            failures.append(f"{label} references an unknown namespace")
        filename = document.get("upload_filename")
        if not isinstance(filename, str) or not filename or not filename.isascii() or "/" in filename:
            failures.append(f"{label} upload_filename must be a non-empty ASCII file name")
        if not isinstance(document.get("upload_metadata"), dict):
            failures.append(f"{label} upload_metadata must be an object")
        provenance = document.get("provenance")
        kind = provenance.get("kind") if isinstance(provenance, dict) else None
        if kind not in ("official", "synthetic"):
            failures.append(f"{label} provenance kind must be official or synthetic")
            continue
        kinds.add(kind)
        if not isinstance(provenance.get("note"), str):
            failures.append(f"{label} provenance needs a note")
        if kind == "official":
            for key in ("source_url", "license_basis", "retrieved_on"):
                if not isinstance(provenance.get(key), str) or not provenance.get(key):
                    failures.append(f"{label} official provenance needs {key}")
            if isinstance(provenance.get("retrieved_on"), str) and not DATE.match(provenance["retrieved_on"]):
                failures.append(f"{label} retrieved_on must be YYYY-MM-DD")
    declared = scenario.get("data_provenance")
    if kinds:
        expected = "mixed" if len(kinds) == 2 else next(iter(kinds))
        if declared in DATA_PROVENANCE_VALUES and declared != expected:
            failures.append(f"scenario.json data_provenance is {declared} but the documents imply {expected}")
    return documents, namespace_ids


def _validate_gold_anchors(gold: dict[str, Any], documents: dict[str, dict[str, Any]], fixtures_root: Path, scenario_id: str, failures: list[str]) -> dict[str, dict[str, Any]]:
    if gold.get("schema_version") != 1:
        failures.append("Gold schema_version must be 1")
    if gold.get("scenario_id") != scenario_id:
        failures.append("Gold scenario_id does not match")
    anchors = gold.get("anchors")
    if not isinstance(anchors, dict):
        failures.append("Gold anchors must be an object")
        return {}
    for anchor_id, anchor in anchors.items():
        if not isinstance(anchor, dict) or not isinstance(anchor.get("document_id"), str) or not isinstance(anchor.get("text"), str) or not anchor.get("text"):
            failures.append(f"Anchor {anchor_id} needs document_id and text")
            continue
        document = documents.get(anchor["document_id"])
        if document is None:
            failures.append(f"Anchor {anchor_id} references an unknown document")
            continue
        try:
            text = _inside(fixtures_root, document.get("path"), "fixture path").read_text(encoding="utf-8")
        except (DemoContractError, OSError, UnicodeDecodeError):
            failures.append(f"Anchor {anchor_id} cannot read its fixture document")
            continue
        occurrences = count_occurrences(text, anchor["text"])
        if occurrences == 0:
            failures.append(f"Anchor {anchor_id} text does not occur in its document")
        elif occurrences > 1:
            failures.append(f"Anchor {anchor_id} text is not unique in its document ({occurrences} occurrences)")
    return {key: value for key, value in anchors.items() if isinstance(value, dict)}


def _validate_cases(cases: dict[str, Any], scenario_id: str, capabilities: list[Any], documents: dict[str, dict[str, Any]], namespace_ids: set[str], failures: list[str]) -> list[dict[str, Any]]:
    if cases.get("schema_version") != 1:
        failures.append("Cases schema_version must be 1")
    if cases.get("scenario_id") != scenario_id:
        failures.append("Cases scenario_id does not match")
    setup = cases.get("setup")
    if not isinstance(setup, list):
        failures.append("Cases setup must be a list of steps")
        setup = []
    _validate_steps(setup, "setup", documents, namespace_ids, failures)
    raw_cases = cases.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        failures.append("Cases file needs a non-empty cases list")
        return []
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_cases:
        case_id = item.get("case_id") if isinstance(item, dict) else None
        if not isinstance(case_id, str) or not SLUG.match(case_id):
            failures.append("Every case needs an ASCII slug case_id")
            continue
        if case_id in seen:
            failures.append(f"Duplicate case_id: {case_id}")
            continue
        seen.add(case_id)
        if item.get("capability") not in capabilities:
            failures.append(f"Case {case_id} capability is not listed in scenario.json capabilities")
        if not isinstance(item.get("title"), str) or not item["title"].isascii() or not item["title"]:
            failures.append(f"Case {case_id} needs an English (ASCII) title")
        steps = item.get("steps")
        if not isinstance(steps, list) or not steps:
            failures.append(f"Case {case_id} needs a non-empty steps list")
        else:
            _validate_steps(steps, f"case {case_id}", documents, namespace_ids, failures)
        result.append(item)
    return result


def _validate_steps(steps: list[Any], label: str, documents: dict[str, dict[str, Any]], namespace_ids: set[str], failures: list[str]) -> None:
    seen: set[str] = set()
    for step in steps:
        step_id = step.get("step_id") if isinstance(step, dict) else None
        if not isinstance(step_id, str) or not SLUG.match(step_id):
            failures.append(f"A step in {label} needs an ASCII slug step_id")
            continue
        if step_id in seen:
            failures.append(f"Duplicate step_id {step_id} in {label}")
        seen.add(step_id)
        kind = step.get("type")
        where = f"step {step_id} in {label}"
        if kind not in STEP_TYPES:
            failures.append(f"{where} has an unknown type")
        elif kind == "create_namespace":
            if step.get("namespace") not in namespace_ids:
                failures.append(f"{where} references an unknown namespace")
        elif kind == "upload":
            if step.get("document_id") not in documents:
                failures.append(f"{where} references an unknown document")
            as_filename = step.get("as_filename")
            if as_filename is not None and (not isinstance(as_filename, str) or not as_filename.isascii() or not as_filename or "/" in as_filename):
                failures.append(f"{where} as_filename must be an ASCII file name")
            if "wait" in step and not isinstance(step["wait"], bool):
                failures.append(f"{where} wait must be a boolean")
        elif kind == "query":
            body = step.get("body")
            if not isinstance(body, dict):
                failures.append(f"{where} needs a body object")
            else:
                for key in ("namespaces", "namespace"):
                    value = body.get(key)
                    values = value if isinstance(value, list) else [value] if value is not None else []
                    for namespace in values:
                        if namespace not in namespace_ids:
                            failures.append(f"{where} body references an unknown namespace")
        elif kind == "operations":
            if not isinstance(step.get("params"), dict):
                failures.append(f"{where} needs a params object")


def _validate_gold_cases(gold: dict[str, Any], case_list: list[dict[str, Any]], anchors: dict[str, dict[str, Any]], documents: dict[str, dict[str, Any]], namespace_ids: set[str], failures: list[str]) -> None:
    gold_cases = gold.get("cases")
    if not isinstance(gold_cases, dict):
        failures.append("Gold cases must be an object keyed by case_id")
        return
    case_ids = {case["case_id"] for case in case_list}
    for extra in sorted(set(gold_cases) - case_ids):
        failures.append(f"Gold has an entry for unknown case {extra}")
    for case in case_list:
        case_id = case["case_id"]
        entry = gold_cases.get(case_id)
        if not isinstance(entry, dict):
            failures.append(f"Case {case_id} has no gold entry")
            continue
        if not isinstance(entry.get("expected_answer"), str):
            failures.append(f"Case {case_id} gold needs an expected_answer string")
        dropped = entry.get("dropped")
        if dropped is not None and (not isinstance(dropped, dict) or not isinstance(dropped.get("reason"), str) or not dropped["reason"] or not dropped["reason"].isascii()):
            failures.append(f"Case {case_id} dropped needs an English (ASCII) reason")
        assertions = entry.get("assertions")
        if not isinstance(assertions, list):
            failures.append(f"Case {case_id} gold needs an assertions list")
            continue
        if not assertions and dropped is None:
            failures.append(f"Case {case_id} has no assertions and is not dropped")
        steps = {step.get("step_id"): step for step in case.get("steps", []) if isinstance(step, dict)}
        for index, assertion in enumerate(assertions):
            _validate_assertion(case_id, index, assertion, steps, anchors, documents, namespace_ids, failures)


def _validate_assertion(case_id: str, index: int, assertion: Any, steps: dict[str, dict[str, Any]], anchors: dict[str, Any], documents: dict[str, Any], namespace_ids: set[str], failures: list[str]) -> None:
    where = f"Case {case_id} assertion {index}"
    kind = assertion.get("type") if isinstance(assertion, dict) else None
    spec = ASSERTION_FIELDS.get(kind) if isinstance(kind, str) else None
    if spec is None:
        failures.append(f"{where} has an unknown type")
        return
    unknown = sorted(set(assertion) - set(spec) - {"type"})
    if unknown:
        failures.append(f"{where} has unknown fields: {', '.join(str(key) for key in unknown if str(key).isascii())}")
    for field, field_kind in spec.items():
        value = assertion.get(field)
        if field_kind == "step":
            if value not in steps:
                failures.append(f"{where} refers to a step that is not in the case: {value if isinstance(value, str) and value.isascii() else field}")
            elif steps[value].get("type") != ASSERTION_STEP_TYPE[kind]:
                failures.append(f"{where} step {value} must be a {ASSERTION_STEP_TYPE[kind]} step")
        elif field_kind == "str":
            if not isinstance(value, str) or not value:
                failures.append(f"{where} needs a non-empty {field}")
        elif field_kind == "ascii":
            if not isinstance(value, str) or not value or not value.isascii():
                failures.append(f"{where} {field} must be a non-empty ASCII string")
        elif field_kind == "strlist":
            if not isinstance(value, list) or not value or any(not isinstance(item, str) or not item for item in value):
                failures.append(f"{where} needs a non-empty list {field}")
        elif field_kind == "rank":
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                failures.append(f"{where} {field} must be a positive integer")
    for key in ("anchor",):
        if key in spec and isinstance(assertion.get(key), str) and assertion[key] not in anchors:
            failures.append(f"{where} references an unknown anchor")
    if "anchors" in spec and isinstance(assertion.get("anchors"), list):
        for anchor in assertion["anchors"]:
            if anchor not in anchors:
                failures.append(f"{where} references an unknown anchor")
    if "document_id" in spec and isinstance(assertion.get("document_id"), str) and assertion["document_id"] not in documents:
        failures.append(f"{where} references an unknown document")
    if "document_ids" in spec and isinstance(assertion.get("document_ids"), list):
        for doc in assertion["document_ids"]:
            if doc not in documents:
                failures.append(f"{where} references an unknown document")
    if "namespaces" in spec and isinstance(assertion.get("namespaces"), list):
        for namespace in assertion["namespaces"]:
            if namespace not in namespace_ids:
                failures.append(f"{where} references an unknown namespace")


def _validate_matrix_validation_contract(validation: dict[str, Any], scenario: dict[str, Any], scenario_id: str, documents: dict[str, Any], case_list: list[dict[str, Any]], gold: dict[str, Any], failures: list[str]) -> None:
    if validation.get("schema_version") != 1 or validation.get("scenario_id") != scenario_id:
        failures.append("Scenario validation contract identity is invalid")
    identity = validation.get("scenario_identity")
    if not isinstance(identity, dict):
        failures.append("Scenario validation identity is missing")
    else:
        for key in ("scenario_version", "data_language", "data_provenance", "construction_note"):
            if identity.get(key) != scenario.get(key):
                failures.append(f"Scenario reviewed identity mismatch for {key}")
    fixture_rules = validation.get("fixture_contract")
    count = fixture_rules.get("document_count") if isinstance(fixture_rules, dict) else None
    if not isinstance(count, int) or count < 1:
        failures.append("Scenario validation contract has no positive fixture document count")
    elif count != len(documents):
        failures.append(f"Fixture manifest must contain exactly {count} reviewed documents")
    case_rules = validation.get("case_contract")
    case_ids = [case["case_id"] for case in case_list]
    if not isinstance(case_rules, dict) or case_rules.get("case_ids") != case_ids:
        failures.append("Validation case_ids must equal the ordered cases in cases.json")
    gold_cases = gold.get("cases") if isinstance(gold.get("cases"), dict) else {}
    dropped = [case_id for case_id in case_ids if isinstance(gold_cases.get(case_id), dict) and gold_cases[case_id].get("dropped") is not None]
    if not isinstance(case_rules, dict) or case_rules.get("dropped_case_ids") != dropped:
        failures.append("Validation dropped_case_ids must match the cases dropped in gold.json")
    evidence = validation.get("evidence_contract")
    if not isinstance(evidence, dict) or not isinstance(evidence.get("acceptance_method"), str) or not evidence.get("acceptance_method"):
        failures.append("Validation evidence_contract needs an acceptance_method")
    else:
        try:
            re.compile(str(evidence.get("run_id_pattern")))
        except re.error:
            failures.append("Validation evidence_contract run_id_pattern is not a valid regular expression")
        if not isinstance(evidence.get("run_id_pattern"), str):
            failures.append("Validation evidence_contract needs a run_id_pattern")


# ---------------------------------------------------------------- describe


def read_candidate_pointer(root: Path, entry: dict[str, Any]) -> dict[str, Any]:
    latest = entry.get("latest_candidate")
    if latest is None:
        return {"pointer": None, "run_id": None, "passed": None, "failed": None}
    pointer = read_json(_require_relative_file(root / "scenarios", latest, "Latest candidate pointer"))
    return {"pointer": latest, "run_id": pointer.get("run_id"), "passed": pointer.get("passed"), "failed": pointer.get("failed")}


def describe_matrix_scenario(root: Path, entry: dict[str, Any]) -> dict[str, Any]:
    validate_registry_entry(root, entry)
    scenario_id = entry["id"]
    data = load_matrix_files(root, scenario_id)
    scenario = data["scenario"]
    if scenario.get("id") != scenario_id or data["validation"].get("scenario_id") != scenario_id or scenario.get("kind") != KIND_MATRIX:
        raise DemoContractError("Scenario catalog identity does not match its contracts")
    validation_path = _inside(root / "scenarios", entry["validation_contract"], "Scenario validation contract")
    return {
        "schema_version": 1,
        "scenario": {
            "id": scenario_id,
            "display_name": scenario.get("display_name"),
            "version": scenario.get("scenario_version"),
            "status": entry.get("status"),
            "kind": KIND_MATRIX,
            "data_language": scenario.get("data_language"),
            "data_provenance": scenario.get("data_provenance"),
        },
        "capabilities": list(scenario.get("capabilities", [])),
        "case_ids": [case.get("case_id") for case in data["cases"].get("cases", []) if isinstance(case, dict)],
        "namespaces": [item.get("id") for item in data["manifest"].get("namespaces", []) if isinstance(item, dict)],
        "latest_candidate": read_candidate_pointer(root, entry),
        "validation_contract": validation_path.relative_to(root.resolve()).as_posix(),
        "lifecycle": ["discover", "describe", "validate", "run-matrix", "stage-matrix-candidate"],
        "review_gates": {
            "independent_clean_run": "required",
            "human_review_required_for": ["remote_publication"],
            "human_guide": entry.get("human_guide"),
        },
    }


# ---------------------------------------------------------------- HTTP client


class ApiClient:
    def __init__(self, base_url: str, api_key: str | None, trace: list[dict[str, Any]] | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.trace = trace

    def call(self, method: str, path: str, *, params: dict[str, Any] | None = None, json_body: Any = None, multipart: tuple[dict[str, str], str, str, bytes] | None = None) -> Any:
        url = f"{self.base_url}{API_PREFIX}{path}"
        if params:
            url += "?" + urllib.parse.urlencode({key: _param_text(value) for key, value in params.items()}, doseq=False)
        headers = {"Accept": "application/json"}
        data: bytes | None = None
        trace_request: Any = None
        if json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
            trace_request = json_body
        elif multipart is not None:
            fields, filename, content_type, payload = multipart
            boundary = "cxdemo" + uuid.uuid4().hex
            parts: list[bytes] = []
            for name, value in fields.items():
                parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8") + value.encode("utf-8") + b"\r\n")
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n'.encode("utf-8") + payload + b"\r\n")
            parts.append(f"--{boundary}--\r\n".encode("utf-8"))
            data = b"".join(parts)
            headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
            trace_request = {"fields": fields, "filename": filename, "content_type": content_type, "bytes": len(payload)}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        status: int | None = None
        body: Any = None
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                status = response.status
                body = _parse_body(response.read())
        except urllib.error.HTTPError as exc:
            status = exc.code
            body = _parse_body(exc.read())
            exc.close()
        except TimeoutError as exc:
            self._trace(method, path, trace_request, None, None)
            raise DemoContractError(f"Request timed out: {method} {API_PREFIX}{path}", code="CX_DEMO_MATRIX_REQUEST_TIMEOUT", category="timeout") from exc
        except (urllib.error.URLError, OSError) as exc:
            self._trace(method, path, trace_request, None, None)
            raise DemoContractError(
                f"Cannot reach the Cortrix API: {method} {API_PREFIX}{path}",
                code="CX_DEMO_MATRIX_UNREACHABLE",
                category="transient",
                retryable=True,
                retry_after_ms=5000,
                structured_data={"next_action": "Check --base-url and that the Cortrix server is running."},
            ) from exc
        self._trace(method, path, trace_request, status, body)
        if status is None or status >= 400:
            raise _http_error(method, path, status)
        return body

    def _trace(self, method: str, path: str, request: Any, status: int | None, response: Any) -> None:
        if self.trace is not None:
            self.trace.append({"method": method, "path": f"{API_PREFIX}{path}", "request": request, "http_status": status, "response": response})


def _param_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _parse_body(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def _http_error(method: str, path: str, status: int | None) -> DemoContractError:
    message = f"HTTP {status} from {method} {API_PREFIX}{path}"
    data = {"http_status": status}
    if status in (401, 403):
        return DemoContractError(message, code="CX_DEMO_MATRIX_HTTP_AUTH", category="auth", structured_data={**data, "next_action": "Pass --api-key-env with the name of an environment variable that holds a valid key."})
    if status == 429:
        return DemoContractError(message, code="CX_DEMO_MATRIX_HTTP_QUOTA", category="quota", structured_data=data)
    if status is not None and status >= 500:
        return DemoContractError(message, code="CX_DEMO_MATRIX_HTTP_SERVER", category="transient", retryable=True, retry_after_ms=5000, structured_data=data)
    return DemoContractError(message, code="CX_DEMO_MATRIX_HTTP_REQUEST", category="permanent", structured_data=data)


def _pick(body: Any, key: str, *fallbacks: str) -> Any:
    """Read a field from a response, also looking one level down in a data envelope."""
    candidates = [body]
    if isinstance(body, dict) and isinstance(body.get("data"), dict):
        candidates.append(body["data"])
    for source in candidates:
        if isinstance(source, dict):
            for name in (key, *fallbacks):
                if name in source and source[name] is not None:
                    return source[name]
    return None


def _pick_list(body: Any, *names: str) -> list[Any]:
    if isinstance(body, list):
        return body
    value = _pick(body, *names)
    return value if isinstance(value, list) else []


# ---------------------------------------------------------------- step execution


class MatrixRun:
    def __init__(self, root: Path, data: dict[str, Any], client: ApiClient, wait_timeout: float, poll_interval: float) -> None:
        self.root = root
        self.data = data
        self.client = client
        self.wait_timeout = wait_timeout
        self.poll_interval = poll_interval
        base: Path = data["base"]
        fixtures_root: Path = data["manifest_path"].parent
        self.documents = {doc["document_id"]: doc for doc in data["manifest"]["documents"]}
        self.texts = {doc_id: _inside(fixtures_root, doc["path"], "fixture path").read_bytes() for doc_id, doc in self.documents.items()}
        self.fixture_text = {doc_id: raw.decode("utf-8") for doc_id, raw in self.texts.items()}
        self.anchors: dict[str, dict[str, Any]] = data["gold"]["anchors"]
        self.anchor_norm = {anchor_id: normalize_ws(anchor["text"]) for anchor_id, anchor in self.anchors.items()}
        self.doc_ids: dict[str, list[str]] = {}
        self.owner: dict[str, str] = {}
        self.base = base

    # public, private = run_step(...)
    def run_step(self, step: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        kind = step["type"]
        public: dict[str, Any] = {"step_id": step["step_id"], "type": kind}
        private: dict[str, Any] = {}
        if kind == "create_namespace":
            result = "created"
            try:
                self.client.call("POST", "/namespaces", json_body={"name": step["namespace"]})
            except DemoContractError as exc:
                if exc.structured_data.get("http_status") != 409:
                    raise
                result = "exists"
            public.update({"namespace": step["namespace"], "result": result})
        elif kind == "upload":
            self._upload(step, public)
        elif kind == "query":
            self._query(step, public)
        elif kind == "operations":
            self._operations(step, public, private)
        return public, private

    def _upload(self, step: dict[str, Any], public: dict[str, Any]) -> None:
        document = self.documents[step["document_id"]]
        namespace = document["namespace"]
        filename = step.get("as_filename") or document["upload_filename"]
        fields = {"metadata": json.dumps(document["upload_metadata"], ensure_ascii=False)}
        body = self.client.call(
            "POST",
            f"/namespaces/{urllib.parse.quote(namespace, safe='')}/documents",
            multipart=(fields, filename, _content_type(filename), self.texts[step["document_id"]]),
        )
        doc_id = _pick(body, "doc_id", "document_id", "id")
        status = _pick(body, "status")
        superseded = _pick(body, "superseded_doc_id")
        if isinstance(doc_id, str):
            self.doc_ids.setdefault(step["document_id"], []).append(doc_id)
            self.owner[doc_id] = step["document_id"]
        public.update({
            "document_id": step["document_id"],
            "namespace": namespace,
            "upload_filename": filename,
            "status": safe_text(status),
            "doc_id": safe_text(doc_id),
            "superseded_doc_id": safe_text(superseded),
        })
        if isinstance(superseded, str):
            self.owner.setdefault(superseded, step["document_id"])
        final_status = None
        if step.get("wait", True) and isinstance(doc_id, str):
            final_status = self._wait_for_document(namespace, doc_id)
        public["final_status"] = safe_text(final_status)

    def _wait_for_document(self, namespace: str, doc_id: str) -> Any:
        deadline = time.monotonic() + self.wait_timeout
        while True:
            body = self.client.call("GET", f"/documents/{urllib.parse.quote(doc_id, safe='')}", params={"namespace": namespace})
            status = _pick(body, "status")
            if isinstance(status, str) and status in TERMINAL_DOCUMENT_STATUSES:
                return status
            if time.monotonic() >= deadline:
                raise DemoContractError(
                    "Document processing did not finish before the timeout",
                    code="CX_DEMO_MATRIX_UPLOAD_TIMEOUT",
                    category="timeout",
                    structured_data={"namespace": namespace, "next_action": "Raise --timeout or check the server's ingestion workers."},
                )
            time.sleep(self.poll_interval)

    def _query(self, step: dict[str, Any], public: dict[str, Any]) -> None:
        body = self.client.call("POST", "/query", json_body=step["body"])
        raw_results = _pick_list(body, "results")
        results = [self._result_record(index + 1, item) for index, item in enumerate(raw_results) if isinstance(item, dict)]
        public.update({"http_status": 200, "result_count": len(results), "results": results})

    def _result_record(self, rank: int, item: dict[str, Any]) -> dict[str, Any]:
        # Query result items carry the document ID inside `metadata` (`doc_id`);
        # top-level fields are accepted too for older or future response shapes.
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        raw_id = item.get("doc_id", item.get("document_id", metadata.get("doc_id")))
        document_id = self.owner.get(raw_id) if isinstance(raw_id, str) else None
        content = item.get("content") if isinstance(item.get("content"), str) else ""
        parent = item.get("parent_content") if isinstance(item.get("parent_content"), str) else ""
        record: dict[str, Any] = {
            "rank": rank,
            "document_id": document_id,
            "doc_id": safe_text(raw_id) if isinstance(raw_id, str) else None,
            "namespace": safe_text(item.get("namespace")) if isinstance(item.get("namespace"), str) else None,
        }
        for key in ("score", "rerank_score"):
            if isinstance(item.get(key), (int, float)) and not isinstance(item.get(key), bool):
                record[key] = item[key]
        record["content_sha256"] = sha256_text(content)
        record["content_chars"] = len(content)
        record["content_span"] = locate_span(self.fixture_text[document_id], content) if document_id in self.fixture_text else None
        record["anchors_in_content"] = self._anchors_in(content)
        record["parent_sha256"] = sha256_text(parent) if parent else None
        record["parent_chars"] = len(parent)
        record["anchors_in_parent"] = self._anchors_in(parent)
        return record

    def _anchors_in(self, text: str) -> list[str]:
        normalized = normalize_ws(text)
        return [anchor_id for anchor_id, needle in self.anchor_norm.items() if needle and needle in normalized]

    def _operations(self, step: dict[str, Any], public: dict[str, Any], private: dict[str, Any]) -> None:
        body = self.client.call("GET", "/operations", params=step["params"])
        entries = [item for item in _pick_list(body, "operations", "items", "results") if isinstance(item, dict)]
        public["http_status"] = 200
        public["entry_count"] = len(entries)
        public["entries"] = [
            {
                "action": safe_text(item.get("action")),
                "resource_id": safe_text(item.get("resource_id")),
                "summary": safe_text(item.get("summary")),
                "timestamp": safe_text(item.get("timestamp", item.get("created_at"))),
            }
            for item in entries
        ]
        private["entries"] = [{"action": item.get("action"), "summary": item.get("summary") if isinstance(item.get("summary"), str) else ""} for item in entries]


def _content_type(filename: str) -> str:
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return {"md": "text/markdown", "txt": "text/plain", "json": "application/json", "html": "text/html", "pdf": "application/pdf"}.get(suffix, "application/octet-stream")


# ---------------------------------------------------------------- assertions


def _first_rank(step: dict[str, Any], anchor: str) -> float:
    for record in step.get("results", []):
        if anchor in record["anchors_in_content"] or anchor in record["anchors_in_parent"]:
            return record["rank"]
    return float("inf")


def evaluate_assertion(assertion: dict[str, Any], steps: dict[str, tuple[dict[str, Any], dict[str, Any]]]) -> tuple[bool, str]:
    kind = assertion["type"]

    def get(name: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        item = steps.get(assertion[name])
        return item if item is not None and item[0].get("error") is None else None

    ref = "step_after" if kind == "anchor_rank_improves" else "step"
    entry = get(ref)
    if entry is None:
        return False, "step did not complete"
    public, private = entry
    results = public.get("results", [])
    if kind == "top_result_document":
        if not results:
            return False, "no results"
        actual = results[0]["document_id"]
        return actual == assertion["document_id"], "top result matches" if actual == assertion["document_id"] else f"top result is {actual}"
    if kind == "results_only_from_documents":
        bad = sorted({str(record["document_id"]) for record in results if record["document_id"] not in assertion["document_ids"]})
        if not results:
            return False, "no results"
        return not bad, "all results from allowed documents" if not bad else f"unexpected documents: {', '.join(bad)}"
    if kind == "anchor_in_result":
        for record in results:
            if record["rank"] <= assertion["max_rank"] and assertion["anchor"] in record["anchors_in_content"]:
                return True, f"anchor found at rank {record['rank']}"
        return False, f"anchor not found within rank {assertion['max_rank']}"
    if kind == "anchor_in_parent":
        record = next((item for item in results if item["rank"] == assertion["rank"]), None)
        if record is None:
            return False, f"no result at rank {assertion['rank']}"
        if not record["parent_chars"]:
            return False, "parent content is empty"
        missing = [anchor for anchor in assertion["anchors"] if anchor not in record["anchors_in_parent"]]
        return not missing, "all anchors in parent content" if not missing else f"missing anchors: {', '.join(missing)}"
    if kind == "anchor_rank_improves":
        before = get("step_before")
        if before is None:
            return False, "step_before did not complete"
        rank_before = _first_rank(before[0], assertion["anchor"])
        rank_after = _first_rank(public, assertion["anchor"])
        ok = rank_after < rank_before
        return ok, f"rank before {_rank_text(rank_before)}, after {_rank_text(rank_after)}"
    if kind == "namespaces_present":
        present = {record["namespace"] for record in results}
        missing = [namespace for namespace in assertion["namespaces"] if namespace not in present]
        return not missing, "all namespaces present" if not missing else f"missing namespaces: {', '.join(missing)}"
    if kind == "upload_status":
        actual = public.get("status")
        return actual == assertion["status"], "status matches" if actual == assertion["status"] else f"status is {actual}"
    if kind == "operations_match":
        count = sum(1 for item in private.get("entries", []) if item["action"] == assertion["action"] and assertion["summary_contains"] in item["summary"])
        return count >= assertion["min_count"], f"{count} matching entries, need {assertion['min_count']}"
    return False, "unknown assertion type"


def _rank_text(rank: float) -> str:
    return "missing" if rank == float("inf") else str(int(rank))


# ---------------------------------------------------------------- plan and run


def _step_plan(step: dict[str, Any], documents: dict[str, Any]) -> dict[str, Any]:
    kind = step["type"]
    plan: dict[str, Any] = {"step_id": step["step_id"], "type": kind}
    if kind == "create_namespace":
        plan.update({"method": "POST", "path": f"{API_PREFIX}/namespaces", "namespace": step["namespace"]})
    elif kind == "upload":
        document = documents[step["document_id"]]
        plan.update({"method": "POST", "path": f"{API_PREFIX}/namespaces/{document['namespace']}/documents", "document_id": step["document_id"], "wait": step.get("wait", True)})
    elif kind == "query":
        plan.update({"method": "POST", "path": f"{API_PREFIX}/query", "body_keys": sorted(step["body"])})
    else:
        plan.update({"method": "GET", "path": f"{API_PREFIX}/operations", "param_keys": sorted(step["params"])})
    return plan


def select_cases(data: dict[str, Any], case_ids: list[str] | None) -> list[dict[str, Any]]:
    cases = data["cases"]["cases"]
    if not case_ids:
        return list(cases)
    known = {case["case_id"] for case in cases}
    unknown = [case_id for case_id in case_ids if case_id not in known]
    if unknown:
        raise DemoContractError("Unknown case ID", code="CX_DEMO_MATRIX_CASE_NOT_FOUND", structured_data={"case_ids": [safe_text(item) for item in unknown], "next_action": "Run ./democtl describe to list the case IDs."})
    return [case for case in cases if case["case_id"] in case_ids]


def require_valid_matrix(root: Path, scenario_id: str) -> dict[str, Any]:
    entry = scenario_entry(root, scenario_id)
    if entry_kind(entry) != KIND_MATRIX:
        raise DemoContractError(
            "Scenario is not a capability matrix",
            code="CX_DEMO_SCENARIO_KIND_MISMATCH",
            structured_data={"scenario_id": scenario_id, "next_action": "Use run-matrix only with capability_matrix scenarios."},
        )
    failures = validate_matrix_scenario(root, scenario_id)
    if failures:
        raise DemoContractError("Scenario validation failed:\n- " + "\n- ".join(failures))
    return load_matrix_files(root, scenario_id)


def matrix_plan(root: Path, scenario_id: str, case_ids: list[str] | None) -> dict[str, Any]:
    data = require_valid_matrix(root, scenario_id)
    documents = {doc["document_id"]: doc for doc in data["manifest"]["documents"]}
    gold_cases = data["gold"]["cases"]
    selected = select_cases(data, case_ids)
    return {
        "schema_version": 1,
        "scenario_id": scenario_id,
        "dry_run": True,
        "external_calls": 0,
        "api_prefix": API_PREFIX,
        "setup": [_step_plan(step, documents) for step in data["cases"]["setup"]],
        "cases": [
            {
                "case_id": case["case_id"],
                "capability": case["capability"],
                "title": case["title"],
                "dropped": gold_cases[case["case_id"]].get("dropped") is not None,
                "steps": [_step_plan(step, documents) for step in case["steps"]],
                "assertion_count": len(gold_cases[case["case_id"]]["assertions"]),
            }
            for case in selected
        ],
    }


def make_run_id(scenario_id: str, now: datetime | None = None) -> str:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return f"{scenario_id}-{stamp}"


def redact_base_url(base_url: str) -> str:
    parts = urllib.parse.urlsplit(base_url)
    return urllib.parse.urlunsplit((parts.scheme, "<redacted-host>", parts.path.rstrip("/"), "", ""))


def _git_head(root: Path) -> str:
    try:
        result = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True)
        return result.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _server_version(client: ApiClient) -> dict[str, Any] | None:
    try:
        body = client.call("GET", "/system/version")
    except DemoContractError:
        return None
    source = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else body
    if not isinstance(source, dict):
        return None
    return {str(key): safe_text(value) for key, value in source.items() if str(key).isascii() and isinstance(value, (str, int, float, bool))}


def _utc(now: datetime) -> str:
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def _check_raw_dir(root: Path, raw_dir: Path) -> Path:
    resolved = raw_dir.resolve()
    repo = root.resolve()
    if resolved == repo or repo in resolved.parents:
        raise DemoContractError("--raw-dir must be outside the repository", code="CX_DEMO_MATRIX_RAW_DIR_INSIDE_REPO", structured_data={"next_action": "Choose a private directory outside the repository checkout."})
    return resolved


def run_matrix(
    root: Path,
    scenario_id: str,
    base_url: str,
    *,
    out_dir: Path | None = None,
    case_ids: list[str] | None = None,
    wait_timeout: float = DEFAULT_WAIT_TIMEOUT_SECONDS,
    api_key_env: str | None = None,
    raw_dir: Path | None = None,
    poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    clock = clock or (lambda: datetime.now(timezone.utc))
    data = require_valid_matrix(root, scenario_id)
    selected = select_cases(data, case_ids)
    api_key = None
    if api_key_env:
        api_key = os.environ.get(api_key_env)
        if not api_key:
            raise DemoContractError("The API key environment variable is not set", code="CX_DEMO_MATRIX_API_KEY_MISSING", category="auth", structured_data={"env": api_key_env if api_key_env.isascii() else "<non-ascii>"})
    resolved_raw = _check_raw_dir(root, raw_dir) if raw_dir is not None else None
    started = clock()
    run_id = make_run_id(scenario_id, started)
    pattern = data["validation"]["evidence_contract"]["run_id_pattern"]
    if not re.match(pattern, run_id):
        raise DemoContractError("Generated run ID does not match the scenario run_id_pattern", structured_data={"run_id": run_id})
    destination = out_dir if out_dir is not None else root / "scenarios" / scenario_id / "evidence" / "runs" / run_id
    if destination.exists() and any(destination.iterdir()):
        raise DemoContractError("Evidence directory already exists and is not empty", code="CX_DEMO_MATRIX_OUT_EXISTS", structured_data={"next_action": "Wait one second for a new run ID, or choose an empty --out directory."})
    trace: list[dict[str, Any]] = []
    client = ApiClient(base_url, api_key, trace if resolved_raw else None)
    run = MatrixRun(root, data, client, wait_timeout, poll_interval)
    server_version = _server_version(client)

    def raw_write(label: str, step_id: str, start: int) -> None:
        if resolved_raw is None:
            return
        target = resolved_raw / run_id / label / f"{step_id}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(trace[start:], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    setup_records: list[dict[str, Any]] = []
    for step in data["cases"]["setup"]:
        mark = len(trace)
        public, _ = run.run_step(step)
        raw_write("setup", step["step_id"], mark)
        setup_records.append(public)

    gold_cases = data["gold"]["cases"]
    case_records: list[dict[str, Any]] = []
    counts = {"passed": 0, "failed": 0, "dropped": 0}
    assertion_counts = {"passed": 0, "failed": 0}
    for case in selected:
        gold = gold_cases[case["case_id"]]
        record: dict[str, Any] = {"case_id": case["case_id"], "capability": case["capability"], "title": case["title"]}
        if gold.get("dropped") is not None:
            record.update({"status": "dropped", "dropped_reason": gold["dropped"]["reason"], "steps": [], "assertions": []})
            counts["dropped"] += 1
            case_records.append(record)
            continue
        steps: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        step_records: list[dict[str, Any]] = []
        for step in case["steps"]:
            mark = len(trace)
            try:
                public, private = run.run_step(step)
            except DemoContractError as exc:
                public = {"step_id": step["step_id"], "type": step["type"], "error": {"code": exc.code, "category": exc.category, "http_status": exc.structured_data.get("http_status")}}
                private = {}
            raw_write(case["case_id"], step["step_id"], mark)
            steps[step["step_id"]] = (public, private)
            step_records.append(public)
        assertion_records: list[dict[str, Any]] = []
        for assertion in gold["assertions"]:
            ok, reason = evaluate_assertion(assertion, steps)
            assertion_records.append({**{key: _ascii_copy(value) for key, value in assertion.items() if key != "type"}, "type": assertion["type"], "pass": ok, "reason": reason})
            assertion_counts["passed" if ok else "failed"] += 1
        passed = all(item["pass"] for item in assertion_records)
        record.update({"status": "passed" if passed else "failed", "steps": step_records, "assertions": assertion_records})
        counts["passed" if passed else "failed"] += 1
        case_records.append(record)

    finished = clock()
    result = {
        "schema_version": 1,
        "run_id": run_id,
        "scenario_id": scenario_id,
        "scenario_version": data["scenario"]["scenario_version"],
        "setup": setup_records,
        "cases": case_records,
        "counts": counts,
        "assertion_counts": assertion_counts,
    }
    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "scenario_id": scenario_id,
        "scenario_version": data["scenario"]["scenario_version"],
        "demo_commit": _git_head(root),
        "required_cortrix_source_revision": data["scenario"]["requires"]["cortrix_source_revision"],
        "server_version": server_version,
        "base_url": redact_base_url(base_url),
        "started_at": _utc(started),
        "finished_at": _utc(finished),
        "case_filter": list(case_ids) if case_ids else None,
        "counts": counts,
        "assertion_counts": assertion_counts,
        "status": "candidate",
    }
    write_json(destination / "matrix-result.json", result)
    write_json(destination / "run-manifest.json", manifest)
    return {"run_id": run_id, "out": destination, "counts": counts, "assertion_counts": assertion_counts, "result": result, "manifest": manifest}


def _ascii_copy(value: Any) -> Any:
    if isinstance(value, list):
        return [_ascii_copy(item) for item in value]
    return safe_text(value)


# ---------------------------------------------------------------- staging


def stage_matrix_candidate(root: Path, scenario_id: str, run_id: str) -> dict[str, Any]:
    entry = scenario_entry(root, scenario_id)
    if entry_kind(entry) != KIND_MATRIX:
        raise DemoContractError("Scenario is not a capability matrix", code="CX_DEMO_SCENARIO_KIND_MISMATCH", structured_data={"scenario_id": scenario_id})
    data = load_matrix_files(root, scenario_id)
    pattern = data["validation"].get("evidence_contract", {}).get("run_id_pattern")
    if not isinstance(pattern, str) or not re.match(pattern, run_id):
        raise DemoContractError("Run ID does not match the scenario run_id_pattern", structured_data={"next_action": "Pass the run ID printed by run-matrix."})
    run_dir = root / "scenarios" / scenario_id / "evidence" / "runs" / run_id
    names = ("matrix-result.json", "run-manifest.json")
    payloads: dict[str, dict[str, Any]] = {}
    for name in names:
        path = run_dir / name
        if not path.is_file():
            raise DemoContractError(f"Run file is missing: {name}", code="CX_DEMO_MATRIX_RUN_INCOMPLETE", structured_data={"next_action": "Run run-matrix with its default --out, or copy the run files to the evidence directory."})
        try:
            path.read_bytes().decode("ascii")
        except UnicodeDecodeError as exc:
            raise DemoContractError(f"Run file is not ASCII-only: {name}", code="CX_DEMO_MATRIX_EVIDENCE_NOT_ASCII") from exc
        payloads[name] = read_json(path)
    result, manifest = payloads["matrix-result.json"], payloads["run-manifest.json"]
    for label, payload in (("matrix-result.json", result), ("run-manifest.json", manifest)):
        if payload.get("run_id") != run_id or payload.get("scenario_id") != scenario_id:
            raise DemoContractError(f"Run identity does not match in {label}")
    counts = manifest.get("counts")
    if not isinstance(counts, dict) or counts != result.get("counts") or any(not isinstance(counts.get(key), int) for key in ("passed", "failed", "dropped")):
        raise DemoContractError("Run counts are missing or inconsistent")
    pointer = {
        "schema_version": 1,
        "status": "candidate",
        "run_id": run_id,
        "result": f"evidence/runs/{run_id}/matrix-result.json",
        "manifest": f"evidence/runs/{run_id}/run-manifest.json",
        "passed": counts["passed"],
        "failed": counts["failed"],
        "dropped": counts["dropped"],
    }
    write_json(root / "scenarios" / scenario_id / "evidence" / "latest-candidate.json", pointer)
    return pointer
