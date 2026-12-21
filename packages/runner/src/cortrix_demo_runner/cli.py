from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

from .acceptance import record_screenshot, stage_accepted, verify_accepted
from .catalog import default_scenario_id, describe_scenario, list_scenarios, load_external_call_policy, require_runnable_scenario, scenario_kind, validate_catalog
from .errors import DemoContractError
from .fresh_clone import verify_fresh_clone
from .io import read_json, write_json
from .matrix import DEFAULT_POLL_INTERVAL_SECONDS, DEFAULT_WAIT_TIMEOUT_SECONDS, matrix_plan, run_matrix, stage_matrix_candidate
from .live import execute_with_retry
from .preflight import REVIEWED_ATTEMPT_LIMITS, full_stack_preflight, verify_runtime, verify_source
from .resolver import apply_lifecycle_resolver
from .safety import require_safe
from .runtime import ensure_image, require_scenario_image_provenance
from .scenario import load_assertion_contract, load_scenario, resolve_scenario_id, scenario_root, validate_scenario
from .walkthrough import abort_walkthrough, execute_run_a_step, execute_run_b_step, finalize_walkthrough, initialize_walkthrough, inspect_walkthrough, record_pricing_snapshot, walkthrough_status


def command_validate(args: argparse.Namespace) -> None:
    root = args.root.resolve()
    scenario_id = resolve_scenario_id(root, args.scenario)
    failures = validate_scenario(root, scenario_id)
    failures.extend(validate_catalog(root))
    require_safe(root)
    if failures:
        raise DemoContractError("Scenario validation failed:\n- " + "\n- ".join(failures))
    print(json.dumps({"status": "pass", "scenario": scenario_id, "external_calls": 0}, indent=2))


def command_list(args: argparse.Namespace) -> None:
    root = args.root.resolve()
    scenarios = list_scenarios(root)
    print(json.dumps({"schema_version": 1, "scenarios": scenarios, "external_calls": 0}, ensure_ascii=True, indent=2))


def command_describe(args: argparse.Namespace) -> None:
    print(json.dumps(describe_scenario(args.root.resolve(), args.scenario), ensure_ascii=True, indent=2))


def command_public_safety(args: argparse.Namespace) -> None:
    require_safe(args.root.resolve())
    print(json.dumps({"status": "pass", "external_calls": 0}, indent=2))


def command_preflight(args: argparse.Namespace) -> None:
    root = args.root.resolve()
    scenario_id = resolve_scenario_id(root, args.scenario)
    description = require_runnable_scenario(root, scenario_id, args.profile)
    if args.profile != "full-stack":
        raise DemoContractError("Only the full-stack live profile has a runtime preflight")
    policy = load_external_call_policy(root)
    scenario = load_scenario(root, scenario_id)
    provenance = require_scenario_image_provenance(scenario["requires"])
    result = full_stack_preflight(
        args.cortrix_source.resolve(),
        args.pricing_snapshot.resolve(),
        release_commit=scenario["requires"]["cortrix_release_commit"],
        source_revision=scenario["requires"]["cortrix_source_revision"],
        source_repository=provenance["source_repository"],
        source_path=args.cortrix_source.as_posix(),
        secret_env=description["technology_profile"]["llm"]["secret_env"],
        budget_usd=float(policy["budget_usd"]),
    )
    print(json.dumps(result, ensure_ascii=True, indent=2))


def command_prepare_image(args: argparse.Namespace) -> None:
    root = args.root.resolve()
    scenario_id = resolve_scenario_id(root, args.scenario)
    scenario = load_scenario(root, scenario_id)
    provenance = require_scenario_image_provenance(scenario["requires"])
    source = args.cortrix_source.resolve()
    source_identity = verify_source(
        source,
        release_commit=scenario["requires"]["cortrix_release_commit"],
        source_revision=scenario["requires"]["cortrix_source_revision"],
        source_repository=provenance["source_repository"],
        source_path=args.cortrix_source.as_posix(),
    )
    verify_runtime("prepare-image")
    image = ensure_image(source, build_if_missing=True)
    print(json.dumps({"status": "pass", "scenario": scenario_id, "source": source_identity, "image": image, "external_calls": 0}, ensure_ascii=True, indent=2))


def command_resolve(args: argparse.Namespace) -> None:
    root = args.root.resolve()
    fixtures = read_json(scenario_root(root, args.scenario) / "fixtures" / "manifest.json")
    frozen_assertions = load_assertion_contract(root, args.scenario)["frozen"]
    result = apply_lifecycle_resolver(read_json(args.response), fixtures, read_json(args.identity_map), frozen_assertions)
    if not result["pass"]:
        raise DemoContractError("Application lifecycle resolver assertions failed")
    write_json(args.output, result)
    print(json.dumps({"status": "pass", "output": str(args.output)}, indent=2))


def command_run_full_stack(args: argparse.Namespace) -> None:
    root = args.root.resolve()
    scenario_id = resolve_scenario_id(root, args.scenario)
    require_runnable_scenario(root, scenario_id, "full-stack")
    result = execute_with_retry(root, args.cortrix_source.resolve(), args.pricing_snapshot.resolve(), args.reviewed_attempt_limit, scenario_id=scenario_id)
    print(json.dumps({"status": result["state"], "run_id": result["run_id"], "external_calls": True, "human_review_required": True}, indent=2))


def command_record_pricing(args: argparse.Namespace) -> None:
    result = record_pricing_snapshot(
        args.root.resolve(),
        args.output,
        args.input_cache_hit,
        args.input_cache_miss,
        args.output_price,
        args.observed_at,
    )
    print(json.dumps(result, ensure_ascii=True, indent=2))


def command_walkthrough_init(args: argparse.Namespace) -> None:
    result = initialize_walkthrough(
        args.root.resolve(),
        args.cortrix_source.resolve(),
        args.pricing_snapshot.resolve(),
        args.reviewed_attempt_limit,
    )
    print(json.dumps(result, ensure_ascii=True, indent=2))


def command_walkthrough_run_a(args: argparse.Namespace) -> None:
    print(json.dumps(execute_run_a_step(args.root.resolve(), args.run_id), ensure_ascii=True, indent=2))


def command_walkthrough_run_b(args: argparse.Namespace) -> None:
    print(json.dumps(execute_run_b_step(args.root.resolve(), args.run_id), ensure_ascii=True, indent=2))


def command_walkthrough_finalize(args: argparse.Namespace) -> None:
    print(json.dumps(finalize_walkthrough(args.root.resolve(), args.run_id), ensure_ascii=True, indent=2))


def command_walkthrough_status(args: argparse.Namespace) -> None:
    print(json.dumps(walkthrough_status(args.root.resolve(), args.run_id), ensure_ascii=True, indent=2))


def command_walkthrough_inspect(args: argparse.Namespace) -> None:
    print(json.dumps(inspect_walkthrough(args.root.resolve(), args.component, args.run_id), ensure_ascii=True, indent=2))


def command_walkthrough_abort(args: argparse.Namespace) -> None:
    print(json.dumps(abort_walkthrough(args.root.resolve(), args.run_id), ensure_ascii=True, indent=2))


def command_stage_accepted(args: argparse.Namespace) -> None:
    result = stage_accepted(args.root.resolve(), args.run_id, args.clean_room_review_id, scenario_id=args.scenario, replace_accepted=args.replace_accepted)
    print(json.dumps(result, ensure_ascii=True, indent=2))


def command_record_screenshot(args: argparse.Namespace) -> None:
    result = record_screenshot(args.root.resolve(), args.run_id, args.file.resolve(), args.route, args.evidence_path, scenario_id=args.scenario)
    print(json.dumps(result, ensure_ascii=True, indent=2))


def command_verify_accepted(args: argparse.Namespace) -> None:
    root = args.root.resolve()
    scenario_id = resolve_scenario_id(root, args.scenario)
    if scenario_kind(root, scenario_id) != "comparison":
        raise DemoContractError("Capability matrix scenarios have no accepted comparison evidence", code="CX_DEMO_SCENARIO_KIND_MISMATCH", structured_data={"scenario_id": scenario_id, "next_action": "Use ./democtl describe to read the latest candidate pointer."})
    run_id = args.run_id or describe_scenario(root, scenario_id)["accepted_evidence"]["run_id"]
    if not isinstance(run_id, str) or not run_id:
        raise DemoContractError("Accepted evidence pointer does not identify a run")
    print(json.dumps(verify_accepted(root, run_id, scenario_id=scenario_id), ensure_ascii=True, indent=2))


def command_fresh_clone_verify(args: argparse.Namespace) -> None:
    print(json.dumps(verify_fresh_clone(args.root.resolve(), args.run_id), ensure_ascii=True, indent=2))


def command_run_matrix(args: argparse.Namespace) -> int:
    root = args.root.resolve()
    scenario_id = resolve_scenario_id(root, args.scenario)
    if args.dry_run:
        print(json.dumps(matrix_plan(root, scenario_id, args.case), ensure_ascii=True, indent=2))
        return 0
    outcome = run_matrix(
        root,
        scenario_id,
        args.base_url,
        out_dir=args.out,
        case_ids=args.case,
        wait_timeout=args.timeout,
        api_key_env=args.api_key_env,
        raw_dir=args.raw_dir,
        poll_interval=args.poll_interval,
    )
    failed = outcome["assertion_counts"]["failed"] > 0 or outcome["counts"]["failed"] > 0
    summary = {
        "status": "failed" if failed else "pass",
        "run_id": outcome["run_id"],
        "counts": outcome["counts"],
        "assertion_counts": outcome["assertion_counts"],
        "out": str(outcome["out"]),
        "external_calls": True,
    }
    print(json.dumps(summary, ensure_ascii=True, indent=2))
    return 1 if failed else 0


def command_stage_matrix_candidate(args: argparse.Namespace) -> None:
    root = args.root.resolve()
    print(json.dumps(stage_matrix_candidate(root, resolve_scenario_id(root, args.scenario), args.run_id), ensure_ascii=True, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run and validate evidence-backed Cortrix demos.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    listing = subparsers.add_parser("list")
    listing.add_argument("--root", type=Path, default=Path.cwd())
    listing.add_argument("--json", action="store_true", help="Compatibility flag; output is always JSON.")
    listing.set_defaults(handler=command_list)

    describe = subparsers.add_parser("describe")
    describe.add_argument("--root", type=Path, default=Path.cwd())
    describe.add_argument("--scenario", required=True)
    describe.add_argument("--json", action="store_true", help="Compatibility flag; output is always JSON.")
    describe.set_defaults(handler=command_describe)

    validate = subparsers.add_parser("validate")
    validate.add_argument("--root", type=Path, default=Path.cwd())
    validate.add_argument("--scenario")
    validate.set_defaults(handler=command_validate)

    safety = subparsers.add_parser("public-safety")
    safety.add_argument("--root", type=Path, default=Path.cwd())
    safety.set_defaults(handler=command_public_safety)

    preflight = subparsers.add_parser("preflight")
    preflight.add_argument("--root", type=Path, default=Path.cwd())
    preflight.add_argument("--scenario")
    preflight.add_argument("--profile", default="full-stack")
    preflight.add_argument("--cortrix-source", type=Path, default=Path(".runtime/cortrix-src"))
    preflight.add_argument("--pricing-snapshot", type=Path, default=Path(".runs/pricing-snapshot.json"))
    preflight.set_defaults(handler=command_preflight)

    prepare_image = subparsers.add_parser("prepare-image")
    prepare_image.add_argument("--root", type=Path, default=Path.cwd())
    prepare_image.add_argument("--scenario")
    prepare_image.add_argument("--cortrix-source", type=Path, default=Path(".runtime/cortrix-src"))
    prepare_image.set_defaults(handler=command_prepare_image)

    resolve = subparsers.add_parser("resolve")
    resolve.add_argument("--root", type=Path, default=Path.cwd())
    resolve.add_argument("--scenario")
    resolve.add_argument("--response", type=Path, required=True)
    resolve.add_argument("--identity-map", type=Path, required=True)
    resolve.add_argument("--output", type=Path, required=True)
    resolve.set_defaults(handler=command_resolve)

    live = subparsers.add_parser("run-full-stack")
    live.add_argument("--root", type=Path, default=Path.cwd())
    live.add_argument("--scenario")
    live.add_argument("--cortrix-source", type=Path, default=Path(".runtime/cortrix-src"))
    live.add_argument("--pricing-snapshot", type=Path, default=Path(".runs/pricing-snapshot.json"))
    live.add_argument("--reviewed-attempt-limit", type=int, choices=REVIEWED_ATTEMPT_LIMITS, default=2, help="Use 3, 4, or 5 only when an explicit Human Review authorizes that exact cumulative limit.")
    live.set_defaults(handler=command_run_full_stack)

    pricing = subparsers.add_parser("record-pricing")
    pricing.add_argument("--root", type=Path, default=Path.cwd())
    pricing.add_argument("--output", type=Path, default=Path(".runs/pricing-snapshot.json"))
    pricing.add_argument("--input-cache-hit", type=float, required=True)
    pricing.add_argument("--input-cache-miss", type=float, required=True)
    pricing.add_argument("--output-price", type=float, required=True)
    pricing.add_argument("--observed-at")
    pricing.set_defaults(handler=command_record_pricing)

    walkthrough = subparsers.add_parser("walkthrough")
    walkthrough_subparsers = walkthrough.add_subparsers(dest="walkthrough_command", required=True)

    walkthrough_init = walkthrough_subparsers.add_parser("init")
    walkthrough_init.add_argument("--root", type=Path, default=Path.cwd())
    walkthrough_init.add_argument("--cortrix-source", type=Path, default=Path(".runtime/cortrix-src"))
    walkthrough_init.add_argument("--pricing-snapshot", type=Path, default=Path(".runs/pricing-snapshot.json"))
    walkthrough_init.add_argument("--reviewed-attempt-limit", type=int, choices=REVIEWED_ATTEMPT_LIMITS, default=2)
    walkthrough_init.set_defaults(handler=command_walkthrough_init)

    for name, handler in (
        ("run-a", command_walkthrough_run_a),
        ("run-b", command_walkthrough_run_b),
        ("finalize", command_walkthrough_finalize),
        ("status", command_walkthrough_status),
        ("abort", command_walkthrough_abort),
    ):
        walkthrough_command = walkthrough_subparsers.add_parser(name)
        walkthrough_command.add_argument("--root", type=Path, default=Path.cwd())
        walkthrough_command.add_argument("--run-id")
        walkthrough_command.set_defaults(handler=handler)

    walkthrough_inspect = walkthrough_subparsers.add_parser("inspect")
    walkthrough_inspect.add_argument("--root", type=Path, default=Path.cwd())
    walkthrough_inspect.add_argument("--run-id")
    walkthrough_inspect.add_argument("--component", choices=("run-a", "run-b", "candidate"), required=True)
    walkthrough_inspect.set_defaults(handler=command_walkthrough_inspect)

    accepted = subparsers.add_parser("stage-accepted")
    accepted.add_argument("--root", type=Path, default=Path.cwd())
    accepted.add_argument("--scenario")
    accepted.add_argument("--run-id", required=True)
    accepted.add_argument("--clean-room-review-id", required=True)
    accepted.add_argument("--replace-accepted", action="store_true", help="Replace only the accepted pointer after a separately reviewed rerun; older accepted evidence remains immutable.")
    accepted.set_defaults(handler=command_stage_accepted)

    screenshot = subparsers.add_parser("record-screenshot")
    screenshot.add_argument("--root", type=Path, default=Path.cwd())
    screenshot.add_argument("--scenario")
    screenshot.add_argument("--run-id", required=True)
    screenshot.add_argument("--file", type=Path, required=True)
    screenshot.add_argument("--route", default="/packages/viewer/index.html")
    screenshot.add_argument("--evidence-path", default="run-manifest.json")
    screenshot.set_defaults(handler=command_record_screenshot)

    verify = subparsers.add_parser("verify-accepted")
    verify.add_argument("--root", type=Path, default=Path.cwd())
    verify.add_argument("--scenario")
    verify.add_argument("--run-id", help="Accepted run ID. Omit it to follow the scenario's accepted-run pointer.")
    verify.set_defaults(handler=command_verify_accepted)

    matrix = subparsers.add_parser("run-matrix", help="Run a capability_matrix scenario against a live Cortrix API.")
    matrix.add_argument("--root", type=Path, default=Path.cwd())
    matrix.add_argument("--scenario", required=True)
    matrix.add_argument("--base-url", required=True, help="Cortrix server base URL, without the /api/v1 prefix.")
    matrix.add_argument("--out", type=Path, help="Evidence directory. Defaults to scenarios/<id>/evidence/runs/<run-id>/.")
    matrix.add_argument("--case", action="append", help="Run only this case ID. Repeat for several cases.")
    matrix.add_argument("--timeout", type=float, default=DEFAULT_WAIT_TIMEOUT_SECONDS, help="Seconds to wait for each uploaded document to finish processing.")
    matrix.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL_SECONDS, help="Seconds between document status polls.")
    matrix.add_argument("--api-key-env", help="Name of the environment variable that holds a bearer token. The value is never printed.")
    matrix.add_argument("--raw-dir", type=Path, help="Private directory outside the repository for full request and response JSON.")
    matrix.add_argument("--dry-run", action="store_true", help="Print the plan as JSON and make no network calls.")
    matrix.set_defaults(handler=command_run_matrix)

    stage_matrix = subparsers.add_parser("stage-matrix-candidate", help="Write the latest-candidate pointer for a recorded matrix run.")
    stage_matrix.add_argument("--root", type=Path, default=Path.cwd())
    stage_matrix.add_argument("--scenario", required=True)
    stage_matrix.add_argument("--run-id", required=True)
    stage_matrix.set_defaults(handler=command_stage_matrix_candidate)

    fresh = subparsers.add_parser("fresh-clone-verify")
    fresh.add_argument("--root", type=Path, default=Path.cwd())
    fresh.add_argument("--run-id")
    fresh.set_defaults(handler=command_fresh_clone_verify)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        code = args.handler(args)
        if isinstance(code, int):
            return code
    except (DemoContractError, OSError, subprocess.CalledProcessError) as exc:
        message = str(exc)
        paths = [Path.cwd().resolve()]
        paths.extend(value.resolve() for value in vars(args).values() if isinstance(value, Path))
        for path in sorted({str(path) for path in paths}, key=len, reverse=True):
            message = message.replace(path, "[local-path]")
        if isinstance(exc, DemoContractError):
            payload = exc.as_dict(message)
            payload["error"]["structured_data"] = _sanitize_value(payload["error"]["structured_data"], paths)
        else:
            payload = {
                "error": {
                    "code": "CX_DEMO_RUNTIME_ERROR",
                    "category": "permanent",
                    "retryable": False,
                    "message": message,
                    "structured_data": {},
                }
            }
        print(json.dumps(payload, ensure_ascii=True), file=sys.stderr)
        return 1
    return 0


def _sanitize_value(value: object, paths: list[Path]) -> object:
    if isinstance(value, str):
        sanitized = value
        for path in sorted({str(path) for path in paths}, key=len, reverse=True):
            sanitized = sanitized.replace(path, "[local-path]")
        return sanitized
    if isinstance(value, list):
        return [_sanitize_value(item, paths) for item in value]
    if isinstance(value, dict):
        return {key: _sanitize_value(item, paths) for key, item in value.items()}
    return value
