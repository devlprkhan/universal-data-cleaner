---
title: "Architecture decisions"
description: "Architecture decision records capture decisions that affect the public API, compatibility, safety guarantees, or release process. Each record states…"
---

Architecture decision records (ADRs) capture decisions that affect the public
API, compatibility, safety guarantees, or release process. Each record states the
context, the decision, and its consequences.

| ADR | Title | Status |
| --- | --- | --- |
| [0001](/adr/0001-production-hardening-strategy/) | Prioritize production hardening over new data primitives | Accepted |
| [0002](/adr/0002-exact-content-fingerprints/) | Exact content fingerprints alongside summary fingerprints | Accepted |
| [0003](/adr/0003-contract-observed-dtypes/) | Inferred contracts record the observed input kind | Accepted |
| [0004](/adr/0004-versioned-contracts/) | Versioned contracts with explicit migrations | Accepted |
| [0005](/adr/0005-artifact-integrity/) | Artifact manifest integrity verification | Accepted |
| [0006](/adr/0006-error-categories-and-events/) | Stable error categories and structured log events | Accepted |
| [0007](/adr/0007-testing-and-supply-chain-gates/) | Testing and supply-chain gates | Accepted |

## When to add an ADR

Add one when a change:

- adds or changes a public API;
- changes a safety guarantee or a documented default;
- changes artifact compatibility or serialization;
- changes the release or verification process;
- introduces an optional dependency or integration boundary.

Small internal refactors and documentation fixes do not need an ADR.

## Format

Use a short Markdown file named `NNNN-short-title.md` with these sections:

- Status
- Context
- Decision
- Consequences
- Verification (when the decision has testable outcomes)

Update the status to `Superseded` and link the replacement when a decision
changes.
