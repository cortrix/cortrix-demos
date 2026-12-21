# Cortrix Universe

The Cortrix Universe is a fixed set of fictional companies that the demos share. Each industry scenario uses the documents of one or two of them, so readers meet the same companies again and the companies can do business with each other. That gives cross-namespace and multi-company questions a real reason to exist.

Everything about these companies is fictional: names, addresses, people, contracts, figures, and events. Every synthetic document says so in its header, and every scenario README says so near the top. Results from these demos are retrieval results, not legal, tax, or other professional advice.

## Companies

| ID | English name | Industry |
| --- | --- | --- |
| `ctx-lex` | CTX-LEX Legal Services | Legal |
| `ctx-tax` | CTX-TAX Accounting Services | Tax and accounting |
| `ctx-bid` | CTX-BID Tendering Agency | Tendering and procurement |
| `ctx-edu` | CTX-EDU Training School | Education and training |
| `ctx-shop` | CTX-SHOP E-commerce Company | E-commerce |

The first time a company appears in English text, call it fictional, for example "CTX-LEX Legal Services, a fictional law firm in the Cortrix Universe". Chinese names are kept with the Chinese data in each scenario's `fixtures/universe.json`.

## Business relationships

| From | To | Relationship | Used by |
| --- | --- | --- | --- |
| CTX-LEX | CTX-SHOP | Retained counsel; reviews the employment contract template | [`cortrix-universe-legal-zh`](../scenarios/cortrix-universe-legal-zh/README.md) |
| CTX-LEX | CTX-BID | Compliance review of tender documents | Planned |
| CTX-TAX | CTX-EDU | Bookkeeping | Planned |
| CTX-TAX | CTX-SHOP | Export tax refund filings | Planned |
| CTX-EDU | CTX-BID | Procurement of classroom equipment through a tender | Planned |
| CTX-SHOP | CTX-EDU | Bids in the school's procurement tender | Planned |

## Rules for new scenarios

1. Reuse these companies and their relationships; add a company only when an industry needs one, and add it to this file first.
2. Combine synthetic documents with official public documents whose license allows redistribution. Record the source and license basis of every official document, and mark every synthetic document as synthetic in the fixture manifest.
3. Design the differences between versions of a synthetic document in advance, so the expected answers are known before any run.
4. Do not use real people, students, employees, customers, or real company names in synthetic documents.
5. A scenario with Chinese data declares `"data_language": "zh-CN"`; see [Authoring a demo](authoring-a-demo.md).
