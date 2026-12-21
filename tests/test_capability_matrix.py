from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from cortrix_demo_runner import cli
from cortrix_demo_runner.catalog import describe_scenario, require_runnable_scenario
from cortrix_demo_runner.errors import DemoContractError
from cortrix_demo_runner.matrix import locate_span, matrix_plan, run_matrix, stage_matrix_candidate
from cortrix_demo_runner.safety import scan_public_safety
from cortrix_demo_runner.scenario import validate_scenario

SCENARIO_ID = "synthetic-zh-matrix"
REVISION = "0123456789abcdef0123456789abcdef01234567"
DOC_A = "\u7b2c\u4e00\u6761 \u5408\u540c\u5e94\u5f53\u91c7\u7528\u4e66\u9762\u5f62\u5f0f\u3002\n\u7b2c\u4e8c\u6761 \u4ef7\u683c\u6761\u6b3e\u5e94\u5f53\u660e\u786e\u3002\n"
DOC_B = "\u7b2c\u4e00\u6761 \u4fdd\u5bc6\u4e49\u52a1\u81f3\u5c11\u6301\u7eed\u4e24\u5e74\u3002\n"
ANCHOR_A1 = "\u5408\u540c\u5e94\u5f53\u91c7\u7528\u4e66\u9762\u5f62\u5f0f"
ANCHOR_A2 = "\u4ef7\u683c\u6761\u6b3e\u5e94\u5f53\u660e\u786e"
ANCHOR_B1 = "\u4fdd\u5bc6\u4e49\u52a1\u81f3\u5c11\u6301\u7eed\u4e24\u5e74"
QUERY_ONE = "\u67e5\u8be2\u4e00"
QUERY_TWO = "\u67e5\u8be2\u4e8c"
CJK_SUMMARY = "\u4e2d\u6587 superseded"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def q_assert(**kwargs: object) -> dict[str, object]:
    return dict(kwargs)


def build_scenario(root: Path) -> None:
    (root / "LICENSE").write_text("Apache License\nVersion 2.0\n", encoding="utf-8")
    (root / "NOTICE").write_text("Notice\n", encoding="utf-8")
    base = root / "scenarios" / SCENARIO_ID
    (base / "README.md").parent.mkdir(parents=True, exist_ok=True)
    (base / "README.md").write_text("# Synthetic matrix\n", encoding="utf-8")
    write(root / "scenarios" / "registry.json", {
        "schema_version": 1,
        "default_scenario": SCENARIO_ID,
        "scenarios": [{
            "id": SCENARIO_ID,
            "display_name": "Synthetic Matrix",
            "kind": "capability_matrix",
            "scenario_contract": f"{SCENARIO_ID}/scenario.json",
            "validation_contract": f"{SCENARIO_ID}/expected/validation.json",
            "human_guide": f"{SCENARIO_ID}/README.md",
            "status": "candidate",
            "latest_candidate": None,
        }],
    })
    (base / "fixtures" / "docs").mkdir(parents=True, exist_ok=True)
    (base / "fixtures" / "docs" / "a.md").write_text(DOC_A, encoding="utf-8")
    (base / "fixtures" / "docs" / "b.md").write_text(DOC_B, encoding="utf-8")
    synthetic = {"kind": "synthetic", "note": "Invented for tests."}
    write(base / "scenario.json", {
        "schema_version": 1, "id": SCENARIO_ID, "display_name": "Synthetic Matrix", "title": "Synthetic matrix", "kind": "capability_matrix",
        "scenario_version": "1.0.0", "data_language": "zh-CN", "data_provenance": "synthetic", "construction_note": "Invented documents.",
        "requires": {"cortrix_source_revision": REVISION}, "fixtures": {"manifest": "fixtures/manifest.json"},
        "cases": "fixtures/cases.json", "gold": "expected/gold.json", "validation_contract": "expected/validation.json",
        "capabilities": ["retrieval", "versioning"], "locales": {"default": "en", "available": ["en"]}, "evidence_schema": 1,
    })
    write(base / "fixtures" / "manifest.json", {
        "schema_version": 1, "scenario_id": SCENARIO_ID,
        "namespaces": [{"id": "ns-main", "role": "primary"}, {"id": "ns-aux", "role": "empty"}],
        "documents": [
            {"document_id": "doc-a", "path": "docs/a.md", "sha256": sha(DOC_A), "namespace": "ns-main", "upload_filename": "a.md", "upload_metadata": {"title": "\u5408\u540c"}, "provenance": synthetic},
            {"document_id": "doc-b", "path": "docs/b.md", "sha256": sha(DOC_B), "namespace": "ns-main", "upload_filename": "b.md", "upload_metadata": {}, "provenance": synthetic},
        ],
    })
    query = lambda step_id, text: {"step_id": step_id, "type": "query", "body": {"query": text, "namespaces": ["ns-main"]}}
    write(base / "fixtures" / "cases.json", {
        "schema_version": 1, "scenario_id": SCENARIO_ID,
        "setup": [
            {"step_id": "ns", "type": "create_namespace", "namespace": "ns-main"},
            {"step_id": "up-a", "type": "upload", "document_id": "doc-a", "wait": True},
            {"step_id": "up-b", "type": "upload", "document_id": "doc-b", "wait": True},
        ],
        "cases": [
            {"case_id": "case-retrieval", "capability": "retrieval", "title": "Ranking improves", "steps": [query("q1", QUERY_ONE), query("q2", QUERY_TWO)]},
            {"case_id": "case-update", "capability": "versioning", "title": "Re-upload supersedes", "steps": [
                {"step_id": "up", "type": "upload", "document_id": "doc-a", "as_filename": "v2.md", "wait": True},
                {"step_id": "ops", "type": "operations", "params": {"limit": 10}},
            ]},
            {"case_id": "case-dropped", "capability": "retrieval", "title": "Dropped case", "steps": [query("q1", QUERY_ONE)]},
            {"case_id": "case-fail", "capability": "retrieval", "title": "Every assertion fails", "steps": [
                query("q1", QUERY_ONE), query("q2", QUERY_TWO),
                {"step_id": "up", "type": "upload", "document_id": "doc-b", "wait": False},
                {"step_id": "ops", "type": "operations", "params": {}},
            ]},
            {"case_id": "case-error", "capability": "retrieval", "title": "Server error", "steps": [query("q1", "boom")]},
        ],
    })
    write(base / "expected" / "gold.json", {
        "schema_version": 1, "scenario_id": SCENARIO_ID,
        "anchors": {
            "a1": {"document_id": "doc-a", "text": ANCHOR_A1},
            "a2": {"document_id": "doc-a", "text": ANCHOR_A2},
            "b1": {"document_id": "doc-b", "text": ANCHOR_B1},
        },
        "cases": {
            "case-retrieval": {"expected_answer": "\u7b54\u6848", "assertions": [
                q_assert(type="top_result_document", step="q2", document_id="doc-a"),
                q_assert(type="results_only_from_documents", step="q2", document_ids=["doc-a"]),
                q_assert(type="anchor_in_result", step="q2", anchor="a1", max_rank=1),
                q_assert(type="anchor_in_parent", step="q2", anchors=["a1", "a2"], rank=1),
                q_assert(type="anchor_rank_improves", step_before="q1", step_after="q2", anchor="a1"),
                q_assert(type="namespaces_present", step="q2", namespaces=["ns-main"]),
            ]},
            "case-update": {"expected_answer": "x", "assertions": [
                q_assert(type="upload_status", step="up", status="updating"),
                q_assert(type="operations_match", step="ops", action="supersede", summary_contains="superseded", min_count=2),
            ]},
            "case-dropped": {"expected_answer": "x", "assertions": [], "dropped": {"reason": "Not supported by the server yet."}},
            "case-fail": {"expected_answer": "x", "assertions": [
                q_assert(type="top_result_document", step="q1", document_id="doc-a"),
                q_assert(type="results_only_from_documents", step="q2", document_ids=["doc-b"]),
                q_assert(type="anchor_in_result", step="q1", anchor="a1", max_rank=1),
                q_assert(type="anchor_in_parent", step="q1", anchors=["a1"], rank=2),
                q_assert(type="anchor_rank_improves", step_before="q2", step_after="q1", anchor="a1"),
                q_assert(type="namespaces_present", step="q2", namespaces=["ns-aux"]),
                q_assert(type="upload_status", step="up", status="processing"),
                q_assert(type="operations_match", step="ops", action="supersede", summary_contains="superseded", min_count=5),
            ]},
            "case-error": {"expected_answer": "x", "assertions": [q_assert(type="top_result_document", step="q1", document_id="doc-a")]},
        },
    })
    write(base / "expected" / "validation.json", {
        "schema_version": 1, "scenario_id": SCENARIO_ID,
        "scenario_identity": {"scenario_version": "1.0.0", "data_language": "zh-CN", "data_provenance": "synthetic", "construction_note": "Invented documents."},
        "fixture_contract": {"document_count": 2},
        "case_contract": {"case_ids": ["case-retrieval", "case-update", "case-dropped", "case-fail", "case-error"], "dropped_case_ids": ["case-dropped"]},
        "evidence_contract": {"run_id_pattern": r"^synthetic-zh-matrix-\d{8}T\d{6}Z$", "acceptance_method": "independent_clean_run"},
    })
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)


def edit_json(root: Path, relative: str, mutate) -> None:
    path = root / "scenarios" / SCENARIO_ID / relative
    value = json.loads(path.read_text(encoding="utf-8"))
    mutate(value)
    write(path, value)


class FakeCortrix:
    """Serves canned Cortrix API responses on an ephemeral loopback port."""

    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []
        self.uploads: dict[str, int] = {}
        self.polls: dict[str, int] = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                return

            def _send(self, status: int, payload: object) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                parts = urlsplit(self.path)
                outer.requests.append({"method": method, "path": parts.path, "query": parse_qs(parts.query), "body": body, "auth": self.headers.get("Authorization")})
                if method == "GET" and parts.path == "/api/v1/system/version":
                    return self._send(200, {"version": "9.9.9", "git_commit": "abc123", "note": "\u7248\u672c"})
                if method == "POST" and parts.path == "/api/v1/namespaces":
                    return self._send(201, {"name": "ns-main"})
                if method == "POST" and parts.path == "/api/v1/namespaces/ns-main/documents":
                    filename = "b.md" if b'filename="b.md"' in body else "v2.md" if b'filename="v2.md"' in body else "a.md"
                    seen = outer.uploads.get(filename, 0)
                    outer.uploads[filename] = seen + 1
                    doc_id = {"a.md": "d-1", "b.md": "d-2", "v2.md": "d-3"}[filename]
                    status = "updating" if seen or filename == "v2.md" else "processing"
                    payload = {"doc_id": doc_id, "status": status}
                    if filename == "v2.md":
                        payload["superseded_doc_id"] = "d-1"
                    return self._send(202, payload)
                if method == "GET" and parts.path.startswith("/api/v1/documents/"):
                    doc_id = parts.path.rsplit("/", 1)[-1]
                    outer.polls[doc_id] = outer.polls.get(doc_id, 0) + 1
                    return self._send(200, {"doc_id": doc_id, "status": "parsing" if outer.polls[doc_id] == 1 else "ready"})
                if method == "POST" and parts.path == "/api/v1/query":
                    text = json.loads(body.decode("utf-8"))["query"]
                    if text == "boom":
                        return self._send(500, {"detail": "boom"})
                    spaced = " ".join(ANCHOR_A1)
                    if text == QUERY_ONE:
                        results = [
                            {"doc_id": "d-2", "namespace": "ns-main", "content": DOC_B, "score": 0.9, "rerank_score": 0.8},
                            {"doc_id": "d-1", "namespace": "ns-main", "content": spaced, "score": 0.5},
                        ]
                    else:
                        results = [{"doc_id": "d-1", "namespace": "ns-main", "content": spaced, "parent_content": DOC_A, "score": 0.7}]
                    return self._send(200, {"results": results})
                if method == "GET" and parts.path == "/api/v1/operations":
                    return self._send(200, {"operations": [
                        {"action": "supersede", "resource_id": "d-1", "summary": "superseded by d-3", "timestamp": "2026-01-01T00:00:00Z"},
                        {"action": "supersede", "resource_id": "d-9", "summary": CJK_SUMMARY, "timestamp": "2026-01-01T00:00:01Z"},
                    ]})
                return self._send(404, {"detail": "not found"})

            def do_GET(self) -> None:
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self) -> "FakeCortrix":
        self.thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class MatrixValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        build_scenario(self.root)

    def failures(self) -> list[str]:
        return validate_scenario(self.root, SCENARIO_ID)

    def test_valid_scenario_passes_with_public_safety(self) -> None:
        self.assertEqual([], self.failures())
        self.assertEqual([], scan_public_safety(self.root))

    def test_hash_mismatch(self) -> None:
        (self.root / "scenarios" / SCENARIO_ID / "fixtures" / "docs" / "b.md").write_text(DOC_B + "x", encoding="utf-8")
        self.assertTrue(any("checksum mismatch" in item for item in self.failures()))

    def test_unknown_anchor(self) -> None:
        edit_json(self.root, "expected/gold.json", lambda gold: gold["cases"]["case-retrieval"]["assertions"][2].update(anchor="nope"))
        self.assertTrue(any("unknown anchor" in item for item in self.failures()))

    def test_anchor_not_unique(self) -> None:
        edit_json(self.root, "expected/gold.json", lambda gold: gold["anchors"]["a1"].update(text="\u7b2c"))
        self.assertTrue(any("not unique" in item for item in self.failures()))

    def test_anchor_missing_from_document(self) -> None:
        edit_json(self.root, "expected/gold.json", lambda gold: gold["anchors"]["a1"].update(text="\u4e0d\u5b58\u5728"))
        self.assertTrue(any("does not occur" in item for item in self.failures()))

    def test_assertion_step_missing_or_wrong_type(self) -> None:
        edit_json(self.root, "expected/gold.json", lambda gold: gold["cases"]["case-retrieval"]["assertions"][0].update(step="zzz"))
        self.assertTrue(any("not in the case" in item for item in self.failures()))
        edit_json(self.root, "expected/gold.json", lambda gold: gold["cases"]["case-retrieval"]["assertions"][0].update(step="q2"))
        edit_json(self.root, "expected/gold.json", lambda gold: gold["cases"]["case-update"]["assertions"][0].update(step="ops"))
        self.assertTrue(any("must be a upload step" in item for item in self.failures()))

    def test_unknown_assertion_type_and_capability(self) -> None:
        edit_json(self.root, "expected/gold.json", lambda gold: gold["cases"]["case-retrieval"]["assertions"][0].update(type="mystery"))
        self.assertTrue(any("unknown type" in item for item in self.failures()))
        edit_json(self.root, "fixtures/cases.json", lambda cases: cases["cases"][0].update(capability="other"))
        self.assertTrue(any("capability is not listed" in item for item in self.failures()))

    def test_dropped_case_consistency(self) -> None:
        edit_json(self.root, "expected/validation.json", lambda value: value["case_contract"].update(dropped_case_ids=[]))
        self.assertTrue(any("dropped_case_ids" in item for item in self.failures()))

    def test_case_ids_must_match_in_order(self) -> None:
        edit_json(self.root, "expected/validation.json", lambda value: value["case_contract"]["case_ids"].reverse())
        self.assertTrue(any("ordered cases" in item for item in self.failures()))

    def test_provenance_rules(self) -> None:
        edit_json(self.root, "fixtures/manifest.json", lambda manifest: manifest["documents"][0].update(provenance={"kind": "official", "note": "n"}))
        failures = self.failures()
        self.assertTrue(any("official provenance needs source_url" in item for item in failures))
        self.assertTrue(any("imply mixed" in item for item in failures))

    def test_mixed_provenance_is_consistent(self) -> None:
        official = {"kind": "official", "source_url": "https://example.org/law", "license_basis": "Public official text", "retrieved_on": "2026-01-02", "note": "n"}
        edit_json(self.root, "fixtures/manifest.json", lambda manifest: manifest["documents"][0].update(provenance=official))
        edit_json(self.root, "scenario.json", lambda value: value.update(data_provenance="mixed"))
        edit_json(self.root, "expected/validation.json", lambda value: value["scenario_identity"].update(data_provenance="mixed"))
        self.assertEqual([], self.failures())

    def test_cjk_json_keys_and_path_escape_are_rejected(self) -> None:
        edit_json(self.root, "fixtures/manifest.json", lambda manifest: manifest["documents"][0]["upload_metadata"].update({"\u952e": "v"}))
        self.assertTrue(any("non-ASCII JSON keys" in item for item in self.failures()))
        edit_json(self.root, "fixtures/manifest.json", lambda manifest: manifest["documents"][0].update(path="../../scenario.json"))
        self.assertTrue(any("escapes" in item for item in self.failures()))

    def test_describe_output(self) -> None:
        description = describe_scenario(self.root, SCENARIO_ID)
        self.assertEqual("capability_matrix", description["scenario"]["kind"])
        self.assertEqual("zh-CN", description["scenario"]["data_language"])
        self.assertEqual("synthetic", description["scenario"]["data_provenance"])
        self.assertEqual(["retrieval", "versioning"], description["capabilities"])
        self.assertEqual(["case-retrieval", "case-update", "case-dropped", "case-fail", "case-error"], description["case_ids"])
        self.assertEqual(["ns-main", "ns-aux"], description["namespaces"])
        self.assertIsNone(description["latest_candidate"]["pointer"])
        self.assertEqual(f"scenarios/{SCENARIO_ID}/expected/validation.json", description["validation_contract"])
        self.assertIn("review_gates", description)
        json.dumps(description, ensure_ascii=True)

    def test_registry_requires_latest_candidate_and_comparison_guard(self) -> None:
        path = self.root / "scenarios" / "registry.json"
        registry = json.loads(path.read_text(encoding="utf-8"))
        registry["scenarios"][0]["status"] = "accepted"
        write(path, registry)
        with self.assertRaises(DemoContractError):
            describe_scenario(self.root, SCENARIO_ID)
        registry["scenarios"][0]["status"] = "candidate"
        write(path, registry)
        with self.assertRaises(DemoContractError) as raised:
            require_runnable_scenario(self.root, SCENARIO_ID, "full-stack")
        self.assertIn("run-matrix", raised.exception.structured_data["next_action"])

    def test_locate_span(self) -> None:
        self.assertEqual([0, 3], locate_span("abcdef", "abc"))
        self.assertEqual([3, 8], locate_span("ab c d\ne f", "c d e"[:5]))
        self.assertIsNone(locate_span("abcdef", "xyz"))

    def test_dry_run_plan_makes_no_network_calls(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("network")):
            plan = matrix_plan(self.root, SCENARIO_ID, ["case-update"])
            output = io.StringIO()
            argv = ["democtl", "run-matrix", "--root", str(self.root), "--scenario", SCENARIO_ID, "--base-url", "http://127.0.0.1:1", "--dry-run"]
            with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(output):
                self.assertEqual(0, cli.main())
        self.assertEqual(["case-update"], [case["case_id"] for case in plan["cases"]])
        self.assertEqual(3, len(plan["setup"]))
        printed = json.loads(output.getvalue())
        self.assertEqual(5, len(printed["cases"]))
        self.assertTrue(printed["cases"][2]["dropped"])
        output.getvalue().encode("ascii")


class MatrixRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        build_scenario(self.root)

    def run_cases(self, fake: FakeCortrix, cases: list[str], **extra: object) -> dict:
        return run_matrix(self.root, SCENARIO_ID, fake.url, case_ids=cases, poll_interval=0.01, **extra)

    def test_passing_run_writes_ascii_evidence(self) -> None:
        with FakeCortrix() as fake:
            outcome = self.run_cases(fake, ["case-retrieval", "case-update", "case-dropped"])
        self.assertEqual({"passed": 2, "failed": 0, "dropped": 1}, outcome["counts"])
        self.assertEqual({"passed": 8, "failed": 0}, outcome["assertion_counts"])
        for name in ("matrix-result.json", "run-manifest.json"):
            raw = (outcome["out"] / name).read_bytes()
            raw.decode("ascii")
        manifest = json.loads((outcome["out"] / "run-manifest.json").read_text(encoding="ascii"))
        self.assertEqual("candidate", manifest["status"])
        self.assertEqual("http://<redacted-host>", manifest["base_url"])
        self.assertNotIn("127.0.0.1", json.dumps(manifest))
        self.assertEqual("9.9.9", manifest["server_version"]["version"])
        self.assertTrue(manifest["server_version"]["note"].startswith("sha256:"))
        self.assertRegex(manifest["run_id"], r"^synthetic-zh-matrix-\d{8}T\d{6}Z$")
        result = json.loads((outcome["out"] / "matrix-result.json").read_text(encoding="ascii"))
        q2 = result["cases"][0]["steps"][1]["results"][0]
        self.assertEqual("doc-a", q2["document_id"])
        self.assertEqual(["a1"], q2["anchors_in_content"])
        self.assertEqual(["a1", "a2"], q2["anchors_in_parent"])
        self.assertIsNotNone(q2["content_span"])
        start, end = q2["content_span"]
        self.assertEqual("".join(ANCHOR_A1.split()), "".join(DOC_A[start:end].split()))
        ops = result["cases"][1]["steps"][1]["entries"]
        self.assertEqual("superseded by d-3", ops[0]["summary"])
        self.assertTrue(ops[1]["summary"].startswith("sha256:"))
        upload = result["cases"][1]["steps"][0]
        self.assertEqual({"status": "updating", "doc_id": "d-3", "superseded_doc_id": "d-1", "final_status": "ready"}, {key: upload[key] for key in ("status", "doc_id", "superseded_doc_id", "final_status")})
        self.assertEqual("dropped", result["cases"][2]["status"])
        self.assertEqual([], scan_public_safety(self.root))

    def test_failing_assertions_are_reported_per_type(self) -> None:
        with FakeCortrix() as fake:
            outcome = self.run_cases(fake, ["case-fail"])
        self.assertEqual({"passed": 0, "failed": 1, "dropped": 0}, outcome["counts"])
        assertions = outcome["result"]["cases"][0]["assertions"]
        self.assertEqual(8, len(assertions))
        self.assertTrue(all(not item["pass"] for item in assertions), [(item["type"], item["reason"]) for item in assertions if item["pass"]])
        for item in assertions:
            item["reason"].encode("ascii")

    def test_http_error_fails_the_case_without_aborting(self) -> None:
        with FakeCortrix() as fake:
            outcome = self.run_cases(fake, ["case-error", "case-retrieval"])
        self.assertEqual({"passed": 1, "failed": 1, "dropped": 0}, outcome["counts"])
        step = outcome["result"]["cases"][1]["steps"][0]
        self.assertEqual(500, step["error"]["http_status"])
        self.assertEqual("step did not complete", outcome["result"]["cases"][1]["assertions"][0]["reason"])

    def test_cli_exit_codes_and_staging(self) -> None:
        output = io.StringIO()
        with FakeCortrix() as fake:
            base = ["democtl", "run-matrix", "--root", str(self.root), "--scenario", SCENARIO_ID, "--base-url", fake.url, "--poll-interval", "0.01"]
            with mock.patch.object(sys, "argv", base + ["--case", "case-retrieval"]), contextlib.redirect_stdout(output):
                self.assertEqual(0, cli.main())
            passed = json.loads(output.getvalue())
            time.sleep(1.1)
            with mock.patch.object(sys, "argv", base + ["--case", "case-fail"]), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(1, cli.main())
        run_id = passed["run_id"]
        runs = self.root / "scenarios" / SCENARIO_ID / "evidence" / "runs"
        self.assertTrue((runs / run_id / "matrix-result.json").is_file())
        with self.assertRaises(DemoContractError):
            stage_matrix_candidate(self.root, SCENARIO_ID, "synthetic-zh-matrix-20990101T000000Z")
        pointer = stage_matrix_candidate(self.root, SCENARIO_ID, run_id)
        self.assertEqual({"schema_version": 1, "status": "candidate", "run_id": run_id, "result": f"evidence/runs/{run_id}/matrix-result.json", "manifest": f"evidence/runs/{run_id}/run-manifest.json", "passed": 1, "failed": 0, "dropped": 0}, pointer)
        registry_path = self.root / "scenarios" / "registry.json"
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
        registry["scenarios"][0]["latest_candidate"] = f"{SCENARIO_ID}/evidence/latest-candidate.json"
        write(registry_path, registry)
        latest = describe_scenario(self.root, SCENARIO_ID)["latest_candidate"]
        self.assertEqual(run_id, latest["run_id"])
        self.assertEqual(1, latest["passed"])

    def test_staging_rejects_non_ascii_evidence(self) -> None:
        with FakeCortrix() as fake:
            outcome = self.run_cases(fake, ["case-retrieval"])
        path = outcome["out"] / "matrix-result.json"
        path.write_bytes(path.read_bytes() + "\u4e2d".encode("utf-8"))
        with self.assertRaises(DemoContractError):
            stage_matrix_candidate(self.root, SCENARIO_ID, outcome["run_id"])

    def test_public_safety_rejects_cjk_in_evidence(self) -> None:
        evidence = self.root / "scenarios" / SCENARIO_ID / "evidence" / "runs" / "x" / "matrix-result.json"
        write(evidence, {"text": "\u4e2d\u6587"})
        failures = scan_public_safety(self.root)
        self.assertTrue(any("CJK text" in item and "evidence" in item for item in failures))

    def test_api_key_is_sent_but_never_stored(self) -> None:
        secret = "token-" + "x" * 20
        with mock.patch.dict(os.environ, {"MATRIX_TEST_KEY": secret}), FakeCortrix() as fake:
            outcome = self.run_cases(fake, ["case-retrieval"], api_key_env="MATRIX_TEST_KEY")
            self.assertTrue(all(item["auth"] == f"Bearer {secret}" for item in fake.requests))
        self.assertNotIn(secret, (outcome["out"] / "matrix-result.json").read_text(encoding="ascii"))
        with FakeCortrix() as fake:
            self.assertTrue(all(item["auth"] is None for item in fake.requests))
            with self.assertRaises(DemoContractError):
                self.run_cases(fake, ["case-retrieval"], api_key_env="MATRIX_TEST_MISSING_KEY")

    def test_raw_dir_must_be_outside_repo(self) -> None:
        with FakeCortrix() as fake:
            with self.assertRaises(DemoContractError):
                self.run_cases(fake, ["case-retrieval"], raw_dir=self.root / "raw")
            raw = Path(self.tmp.name) / "raw"
            outcome = self.run_cases(fake, ["case-retrieval"], raw_dir=raw)
        stored = list((raw / outcome["run_id"]).rglob("*.json"))
        self.assertTrue(stored)
        self.assertIn("\u5408\u540c", (raw / outcome["run_id"] / "case-retrieval" / "q2.json").read_text(encoding="utf-8"))

    def test_unknown_case_is_rejected(self) -> None:
        with self.assertRaises(DemoContractError):
            matrix_plan(self.root, SCENARIO_ID, ["nope"])


if __name__ == "__main__":
    unittest.main()
