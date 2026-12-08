# Restricted new-client release review — issue #839

## Scope decision

On 2026-12-06 the project operator, Theko Koetlisi, stated that he is responsible for LoanHub database, security and production operations and confirmed the proposed revision: permit only genuinely new clients, with historical reconciliation as a separate task and all database/security safeguards retained. This is an operator scope decision, not independent technical certification or permission to activate either production gate. The earlier business authorization is recorded on issue #839.

The original strict assessment stays intact. The separate restricted assessment is review-only. It requires an explicit reviewed scope decision, a complete version-5 aggregate identity report, zero normalized duplicate groups and blank identities, no missing/invalid index candidates, consistent historical audit counts, all five role approvals, all original technical certifications and four additional restricted-scope certifications. Historical overlaps are not represented as resolved. No PII should be attached to the issue.

## Required reviewers and evidence

- Database owner: exact normalized DDL, current aggregate audit, all identity writers and measured legacy lock contention/rollback.
- Identity data steward: unresolved legacy relationships remain in a separate worklist; global historical matches must be rejected transactionally, never relinked or merged by registration.
- Security reviewer: current staff/branch authorization, banking encryption and verified off-host recovery of protected keys; never publish keys.
- LoanHub operations: external debt semantics, real PostgreSQL verification, production rollback rehearsal, gateway/UI and field fidelity.
- Batlokoa business owner: genuinely-new-only scope, supported fields and explicit deferred fields (email, temporary credentials, new employer creation, CDAS capture).

Each role decision must record reviewer, role, reviewed evidence, date, scope, decision and any conditions. The operator may hold multiple roles; this does not establish independent review. Preserve the distinction and obtain independent technical review before activation. Do not set evidence flags simply to make the result reviewable.

## Non-activation contract

`assess_restricted_new_client_release` is a documentation completeness check only. Even a fully reviewable result always returns `registration_enabled=False`, `authorization_to_deploy=False`, `automatic_migration_allowed=False`. No runtime route or deployment may consume it as authorization. Both independent production source gates remain false. Keep historical reconciliation separate, and do not rewrite existing clients, loans, repayments or settlements.

The production cutover order and recovery plan in issue #839 remain applicable after outstanding certifications, reviewed scope and independent release approval are complete. No production changes are part of this review-only change.
