# Changelog

All notable changes to this repository will be documented here after the first accepted local release candidate.

## Unreleased

- Revived the operation-log case of `cortrix-universe-legal-zh` and turned reranking on in its cross-namespace case (scenario version 0.2.0, pinned to Cortrix main `e4c5c6a`); the cross-namespace case needs `scatter.ns_query_timeout_ms: 20000` in the server configuration.
- Added the `capability_matrix` scenario kind: fixture documents loaded into Cortrix namespaces, one capability per case through the REST API, deterministic anchor assertions, `run-matrix` and `stage-matrix-candidate` commands, and ASCII-only evidence.
- Added the Cortrix Universe, a fixed set of five fictional companies shared by demos, and its first scenario, `cortrix-universe-legal-zh` (Chinese data, candidate status).
- Added the private bootstrap for the `order-api-field-migration` scenario.
- Added shared runner, evidence-schema, and read-only viewer contracts.
- Defined scenario contract `1.1.0` with separate dense, BGE cross-encoder, Full Stack final-order, and application-policy evidence.
- Bound candidate and accepted evidence to the tracked scenario version and frozen assertion-contract checksum.
- Extended the review-gated ceiling to a fifth attempt, preserved sixth-attempt denial, and kept the hard Full Stack budget at USD 5.00.
- Persisted ignored query observations before resolver validation so rejected identity failures remain diagnosable.
- Defined scenario contract `1.2.0` with chunk-only query identity and F41 document summaries retained as ingestion-only evidence.
- Defined sealed synthetic scenario contract `2.0.0` with one shared query, an intentionally unfiltered pgvector baseline, a lifecycle-aware application resolver, and an independent four-slot Full Stack campaign.
- Added a no-external-call baseline calibration record and invalidated the current accepted-run pointer until the `2.0.0` candidate passes independent clean room review.
- Replaced the pre-screenshot human review claim with explicit independent clean room acceptance provenance while keeping final human review required after screenshot capture.
- Kept licensing, automation, hosting, releases, forks, and public visibility behind separate gates.
