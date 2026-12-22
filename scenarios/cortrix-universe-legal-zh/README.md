# Cortrix Universe: Legal (zh-CN)

A capability matrix scenario with Chinese data. Two official versions of a Chinese labor law and four documents of fictional companies are loaded into two Cortrix namespaces. Each case asks one question through the REST API and checks the answer against fixed anchors in the fixtures.

All companies, people, and events in the synthetic documents are fictional. They belong to the [Cortrix Universe](../../docs/cortrix-universe.md), a fixed set of fictional companies used across demos. Results are retrieval results, not legal advice.

## What is in the data

| Document | Kind | Namespace | What it contains |
| --- | --- | --- | --- |
| `labor-contract-law-2007.md` | official | `cu-legal-statutes` | The PRC Labor Contract Law as enacted on 2007-06-29, in force from 2008-01-01. Tagged `superseded`. |
| `labor-contract-law-2012.md` | official | `cu-legal-statutes` | The same law as amended on 2012-12-28, in force from 2013-07-01. Only Articles 57, 63, 66, and 92 (labor dispatch) differ, for example the minimum registered capital for a labor dispatch business rises from CNY 500,000 to CNY 2,000,000. Tagged `in-force`. |
| `labor-contract-template-v1.md` | synthetic | `cu-legal-contracts` | Version 1 of the employment contract template of CTX-SHOP E-commerce Company. Four clauses break the law on purpose: a three-month probation period for a one-year contract, probation pay at 70 percent, a deposit, and a resignation penalty. |
| `labor-contract-template-v2.md` | synthetic | `cu-legal-contracts` | Version 2 after review by CTX-LEX Legal Services: two months of probation, 80 percent pay, no deposit or penalty, and a new clause on dispatched workers. Uploaded under the same filename as version 1, so it replaces it. |
| `legal-services-agreement-2026.md` | synthetic | `cu-legal-contracts` | The 2026 retainer agreement between CTX-SHOP and CTX-LEX: parties, a CNY 48,000 annual fee in two installments, and a one-year term. |
| `template-review-memo-20260908.md` | synthetic | `cu-legal-contracts` | The CTX-LEX memo that lists what version 1 has to change. |

Provenance is recorded per document in [`fixtures/manifest.json`](fixtures/manifest.json). Laws and regulations are not protected by copyright under Article 5(1) of the PRC Copyright Law. The 2007 text comes from the State Council Gazette. The 2012 text applies the official 2012 amendment decision to it, and its article text matches the consolidated text published by the Ministry of Human Resources and Social Security. The companies and their business relationships are listed in [`fixtures/universe.json`](fixtures/universe.json).

## Cases

| Case | Capability | Question (in English) | Expected result | Status |
| --- | --- | --- | --- | --- |
| `metadata-tag-filter` | Metadata filter | What is the minimum registered capital for a labor dispatch business? | Without a filter, both versions are retrieved (CNY 2,000,000 first, the superseded CNY 500,000 second). With `filter.tags = ["in-force"]`, only the 2012 version is returned. | pass |
| `parent-child-article` | Parent-child chunking | When a company lays off staff, whom must it retain first? | The top child chunk holds paragraphs 2 and 3 of Article 41; its `parent_content` holds the whole article, including paragraph 1 (when layoffs are allowed). | pass |
| `rerank-applicable-article` | Reranking | An employee on probation wants to resign. How many days of notice are needed? | Eight articles mention probation. Without reranking, the passage on probation pay and dismissal ranks first and the answer (Article 37, three days) ranks second; with reranking, Article 37 ranks first. | pass |
| `llm-extraction-at-ingest` | Model extraction at ingest | Who are the parties, what is the fee, and what is the term of the retainer agreement? | Parties, CNY 48,000, 2026-01-01 to 2026-12-31. | dropped |
| `cross-namespace-query` | Cross-namespace query | How long may probation last, and what does the CTX-SHOP template say? | One query over both namespaces, with reranking on, returns Article 19 of the law first and clause 2 of template version 2 third, each labeled with its namespace. | pass |
| `template-change-log` | Operation log | Does replacing the template leave a record? | Two uploads of `labor-contract-template.md` in the operation log: `upload pending` for version 1 and `upload updating` for version 2, which replaces it. | pass |

Questions, anchors, and expected answers in Chinese are in [`fixtures/cases.json`](fixtures/cases.json) and [`expected/gold.json`](expected/gold.json).

### Why one case is dropped

- `llm-extraction-at-ingest`: with `enricher_llm` configured, ingestion extracted the parties, the amounts, and the dates of the retainer agreement as generic `ORG`, `MONEY`, and `DATE` entities and stored them. No REST endpoint returns the stored entities, so an Agent cannot read the extraction through the API, SDK, or MCP. Query results only show `score_signals.enriched_score`.

The case stays in the contract with its reason so it can be revived when Cortrix changes. `template-change-log` was dropped in scenario version 0.1.0 because uploads wrote no operation-log entry; it passes from Cortrix main `e4c5c6a` on.

## What the request bodies set, and why

- `granularity: "chunk"`. The default, `auto`, fuses passage and document retrieval so that each document appears once. A statute is one document, so the default returns a single passage per law. Passage questions need `chunk`.
- `filter.tags` instead of a date. `filter.date_range` compares the upload date of a document, not a date in its metadata, so "the version in force on a date" is expressed as tags (`in-force`, `superseded`). The effective dates are still stored in `upload_metadata`.
- Reranking is on in the cross-namespace case, so the server needs a longer per-namespace budget than the default. Each namespace in a cross-namespace query gets `scatter.ns_query_timeout_ms` (default 5000). On the shared CPU host used for the candidate run, reranking the statutes namespace took a little over 5 seconds, so at the default it was reported in `namespaces_failed` with `CX_ERR_NS_TIMEOUT`. The candidate run sets it to 20000 (see below).
- `crag: false`, so the result lists are not trimmed and ranks can be compared.

## Run it

Validation needs no network:

```bash
./democtl describe --scenario cortrix-universe-legal-zh --json
./democtl validate --scenario cortrix-universe-legal-zh
./democtl run-matrix --scenario cortrix-universe-legal-zh --base-url http://127.0.0.1:8420 --dry-run
```

A live run needs a fresh Cortrix server built from the source revision in [`scenario.json`](scenario.json), with the bundled embedding and reranker models, authentication off on a loopback address, and every LLM role left empty. Add this to the server configuration for the cross-namespace case; the server logs the value it applies at startup (`Cross-namespace query limits: ...`):

```yaml
scatter:
  ns_query_timeout_ms: 20000
```

The live run then makes no external model call:

```bash
./democtl run-matrix --scenario cortrix-universe-legal-zh --base-url http://127.0.0.1:8420
./democtl stage-matrix-candidate --scenario cortrix-universe-legal-zh --run-id <run-id>
```

The runner creates the two namespaces, uploads the six documents, waits until each is `ready`, and runs the cases. It exits 0 only when every assertion of every non-dropped case passes.

## Evidence

[`evidence/latest-candidate.json`](evidence/latest-candidate.json) points to the latest candidate run. Evidence is ASCII only: for each result it stores the rank, the fixture document, the namespace, the scores, the SHA-256 and length of the passage, the passage's character span in the fixture, and which anchors the passage and its parent contain. You can check every claim above against the fixtures without the server's text. The candidate has not yet been through an independent clean run.
