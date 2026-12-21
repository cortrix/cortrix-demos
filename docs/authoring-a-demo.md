# Authoring a demo

Each scenario owns one business question, fixtures, query, assertions, presentation, and accepted evidence. Shared packages and runtime adapters must not encode business-specific document IDs, expected fields, or lifecycle answers.

## Before implementation

1. Define a narrow business question and responsibility boundary.
2. Choose existing implemented baseline and provider adapters, or implement new adapters first.
3. Record Apache-2.0-compatible provenance for every repository-owned input and document external component terms.
4. Freeze scenario, technology-profile, product, and evidence-schema versions separately.
5. Define variable output and deterministic assertions without hiding unfavorable evidence.
6. Register the scenario in `scenarios/registry.json`.
7. Add separate human Run A and Run B guides that explain the same machine contract and evidence boundary.

## Required scenario structure

```text
scenarios/<scenario-id>/
  README.md
  scenario.json
  profiles/technology-profile.json
  fixtures/
  expected/
    validation.json
  docs/
    run-a-<baseline>.md
    run-a-<baseline>-step-by-step.md
    run-b-cortrix-full-stack.md
    run-b-cortrix-full-stack-step-by-step.md
  web/
  evidence/
```

Compatibility profile files may remain when required to verify historical evidence, but new implementation choices belong in the technology profile.

The two human entry guides must use the same numbered heading outline so readers can compare operating modes and results section by section. The two pipeline Runbooks must use the same Stage 0 through Stage 10 outline so developers and DBAs can compare intermediate operations without reading source.

The root `agent.json` remains the repository bootstrap and should not be duplicated per scenario. A new scenario becomes Agent-discoverable through `scenarios/registry.json`; its scenario contract, validation contract, technology profile, adapter support, human guides, and accepted pointer must all resolve from that registry entry. The validation contract owns scenario-specific version, construction disclosure, fixture count, assertion keys, runtime paths, run ID format, and acceptance method. Do not add those values to shared runner constants.

## Scenarios with Chinese data

A scenario may use Chinese as its data language when its audience reads Chinese. Add `"data_language": "zh-CN"` to `scenario.json`; omit the field, or use `en`, for English data.

1. Create the scenario as usual, with its own ID, registry entry, runs, and acceptance.
2. Put Chinese text only in `fixtures/` (documents and question files) and `expected/` (expected answers and gold annotations). Keep JSON keys in English.
3. Keep the scenario `README.md`, `docs/`, `web/`, `profiles/`, scenario metadata, code, tests, and CLI output in American English. Describe what the Chinese documents contain in English.
4. Record the provenance of every document. Real public documents need their source and license terms; invented company documents must be marked synthetic.
5. Run `make validate`. The public-safety scan fails if Chinese text appears outside the allowed paths.

Do not translate an existing English scenario in place. Changing the semantic input creates a new scenario that needs its own run and acceptance. See [Localization](localization.md) and [Public-safety contract](public-safety.md).

## Capability matrix scenarios

A comparison scenario contrasts a baseline run with a Cortrix run. A capability matrix scenario instead loads a set of fixture documents into one or more Cortrix namespaces and runs a list of cases. Each case exercises one Cortrix capability through the public REST API and is judged by deterministic assertions. Register it in `scenarios/registry.json` with `"kind": "capability_matrix"`. Entries without `kind` are comparison scenarios.

Required registry keys: `id`, `display_name`, `kind`, `scenario_contract`, `validation_contract`, `human_guide`, `status` (`candidate` or `accepted`), and `latest_candidate` (a path relative to `scenarios/` to the evidence pointer, or `null` only while the status is `candidate` and no run exists). No technology profile or accepted pointer is needed. `./democtl describe` reports capabilities, case IDs, namespaces, and the latest candidate counts; `require_runnable_scenario` refuses matrix scenarios because the comparison commands do not apply to them.

```text
scenarios/<scenario-id>/
  README.md
  scenario.json             kind, versions, data_language, data_provenance, capabilities, requires.cortrix_source_revision
  fixtures/
    manifest.json           namespaces and documents (hash, namespace, upload filename and metadata, provenance)
    cases.json              ordered setup steps and cases
    <documents>
  expected/
    gold.json               anchors and per-case assertions, expected answer, optional dropped marker
    validation.json         reviewed identity, document count, case IDs, dropped case IDs, run ID pattern
  evidence/                 runs/<run-id>/ and latest-candidate.json, written by the runner
```

Document provenance is `synthetic` or `official`. An official document needs `source_url`, `license_basis`, and `retrieved_on`. `data_provenance` in `scenario.json` must be `mixed` exactly when both kinds are present.

Steps in `setup` and in each case have a unique `step_id` and one of four types: `create_namespace`, `upload` (multipart upload, then polling until the document leaves `pending`, `processing`, and `updating`; `as_filename` overrides the manifest filename and `wait` defaults to true), `query` (the body is sent verbatim to `POST /api/v1/query`), and `operations` (query parameters for `GET /api/v1/operations`). A re-upload creates a new document ID; the runner keeps every ID it saw for a fixture document.

Assertion types, each tied to a `step_id` of its case: `top_result_document`, `results_only_from_documents`, `anchor_in_result` (anchor within `max_rank`), `anchor_in_parent` (every listed anchor in the `parent_content` of the result at `rank`), `anchor_rank_improves` (the anchor ranks strictly better in `step_after` than in `step_before`), `namespaces_present`, `upload_status`, and `operations_match` (`action`, ASCII `summary_contains`, `min_count`). An anchor is an exact text that occurs exactly once in a fixture document; matching ignores whitespace on both sides. A case whose gold has `dropped` with an English `reason` is skipped and reported as dropped. `./democtl validate --scenario <id>` checks hashes, provenance, anchors, steps, assertion references, and dropped-case consistency without any network call.

Evidence is ASCII-only. The public-safety scan rejects Chinese text outside `fixtures/` and `expected/`, so a run never stores response text. For each result it records the rank, the resolved fixture document ID, the namespace, the score fields the server returned, the SHA-256 and length of the content, the character span of the content inside the fixture when it can be located, and the anchor IDs found in the content and in the parent content. Operation summaries are stored only when they are ASCII; otherwise their SHA-256 is stored.

```bash
./democtl run-matrix --scenario <id> --base-url http://127.0.0.1:8080 --dry-run
./democtl run-matrix --scenario <id> --base-url http://127.0.0.1:8080 [--case <case-id> ...] [--timeout 600] [--api-key-env NAME] [--raw-dir DIR]
./democtl stage-matrix-candidate --scenario <id> --run-id <run-id>
```

`--dry-run` prints the plan and makes no network call. A live run writes `matrix-result.json` and `run-manifest.json` under `scenarios/<id>/evidence/runs/<run-id>/` (or `--out`) with status `candidate`, and exits 0 only when every assertion of every non-dropped case passes. The manifest redacts the server host. `--api-key-env` names an environment variable whose value is sent as a bearer token and never printed or stored. `--raw-dir` keeps the full request and response JSON for debugging and must be outside the repository. `stage-matrix-candidate` checks that both run files exist and are ASCII, then writes `evidence/latest-candidate.json`.

Live runs are manual. The runner makes no call except to the base URL you give it; the only cost is whatever LLM roles you configured on that server. Pull requests must not run them. The matrix runner never promotes a run past `candidate`.

## Acceptance

1. Run discovery, catalog, fixture, schema, and public-safety validation with zero external calls.
2. Run live only when explicitly authorized and within the repository cost policy.
3. Produce a candidate and cleanup receipt.
4. Obtain independent Clean Run acceptance.
5. Promote only curated evidence, render it through the read-only viewer, and capture a real browser screenshot.
6. Validate an exact-commit fresh clone.
7. Confirm that an unfamiliar Agent can start from `agent.json` and that an unfamiliar human can reach both scenario run guides from `README.md`.

See [Repository architecture](architecture.md) and [Technology profiles](technology-profiles.md) for extension contracts.
