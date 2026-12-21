# Public-Safety Contract

The repository was staged privately during bootstrap. Every tracked file and GitHub interaction must now remain safe for a public repository and its history.

The validator rejects:

- CJK characters anywhere except the data, question, and expected-answer files of a scenario that declares `"data_language": "zh-CN"` (see below)
- private workspace names and local absolute paths
- internal review or control-plane references
- secret-like assignments and common private-key markers
- private IPv4 literals outside the single governed local viewer default in `Makefile`; loopback addresses remain allowed
- tracked runtime caches, logs, environment files, or candidate runs
- a missing or non-Apache-2.0 root `LICENSE`, or a missing `NOTICE`
- GitHub Actions workflow YAML in the initial bootstrap

The presence of an environment-variable name in documentation is allowed. A value, assignment, or captured environment dump is not.

## CJK scope

English is the working language of the repository. Chinese is allowed only as the data language of a scenario that declares `"data_language": "zh-CN"` in its `scenario.json`. The value defaults to `en`; the only other accepted value is `zh-CN`.

For a `zh-CN` scenario, CJK characters are allowed only under these paths, relative to `scenarios/<scenario-id>/`:

- `fixtures/**`: the documents to ingest and the question files
- `expected/**`: expected answers and gold annotations

The scan still rejects CJK characters in:

- every other file of a `zh-CN` scenario, including its `README.md`, `docs/`, `web/`, `profiles/`, `evidence/`, and `scenario.json`
- any file of an `en` scenario, including its `fixtures/` and `expected/`
- the rest of the repository: documentation, code, tests, configuration, and commit-facing text
- JSON object keys, even inside the allowed paths. Keys are part of the contract and stay English.

Tests that need Chinese text must use `\u` escapes instead of literals.
