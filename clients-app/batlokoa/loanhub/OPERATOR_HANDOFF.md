# Batlokoa integration — release decision handoff (inactive)

**Scope:** LoanHub draft #1039, branch `feat/batlokoa-client-app`. This is
an acceptance checklist for a future separately authorized operator review,
not a deployment procedure or authorization. The original Batlokoa app and
current LoanHub production remain untouched. Never put operational IDs,
credentials, keys, borrower documents, or private evidence in this repository
or the PR.

The current product decision is a **read-only** Batlokoa employee and
existing-linked-customer web application. Registration, identity and
affordability preparation are advisory until their independent release
approval; payments, repayments, disbursements, activation and new client
creation remain disabled. The pinned source has a web runner, not tracked
Android/iOS runners. Native distribution would be separate scope.

## Engineering acceptance (isolated evidence)

Use [READINESS.md](READINESS.md) for exact commit and CI links. The final
chosen draft revision, rather than an older green commit, must satisfy
each item.

- [ ] Source snapshot: all 362 pinned source hashes match, imported workflows
  inert; integration additions only in `loanhub/`.
- [ ] Flutter: analysis with warnings/errors visible; actual SDK widget tests,
  separate company and borrower release builds, and five mandatory compiled
  persistent-browser scenarios complete with no skipped cases (including the
  staff lending frame through the actual persistent gateway).
- [ ] Authentication and authorization: signed synthetic identities, stored
  session and grant expiry, tenant and branch denial, protected staff
  directory/identity review, stale result dismissal, and durable sign-out.
- [ ] Government review: synthetic worker name/DOB comparison, payroll evidence
  match/mismatch/expiry, exact-cent verified affordability, no NID comparison,
  no manual fallback for unmatched government payroll, no real CDAS.
- [ ] Storage/runtime: disposable PostgreSQL privilege and driver TLS checks,
  read-only storage admission, isolated recovery/quarantine, packaged
  private TLS and routing rollback, with money/registration writes refused.
- [ ] Branch release review: exact-head integrated and full LoanHub CI green;
  reconcile main divergence only through separately approved review. No
  repository merge or deployment is implied by a CI merge-test reference.

## Outstanding approvals and evidence

These critical gates cannot be satisfied by more synthetic test counts.
All are **pending** unless separately documented by an authorized reviewer.

| Gate | Responsible reviewer | Evidence needed before approval |
| --- | --- | --- |
| Existing tenant and scope | Company owner and LoanHub identity administrator | Verified existing Batlokoa tenant; approved staff roles/branch scope and customer existing-link mapping; no new linked customer or tenant created during review. |
| Identity provider and browser session | Identity administrator and security reviewer | Approved issuer, public client, callback, signing/trust configuration and existing-link grant lifecycle; approved staging test identities only; verify deny, expire and revoke behavior. |
| Managed credentials and storage | Credential custodian and database operator | Independently managed staff/customer keys and roles, approved schema/ACL and TLS bindings, rotation/retention and recovery policy; redacted preflight evidence with no live borrower-row or secret export. |
| Payroll, document and affordability | Compliance and lending owner | Explicit approval of payroll and document-provider access and retention, including CDAS's audit-writing behavior, consent and correct names/DOB handling; validated policy inputs and evidence requirements. No policy change inferred from mock results. |
| Controlled staging | Product owner and release operator | Separate staging authorization, isolated credentials and synthetic identities, exact artifact and regression evidence, private ingress/TLS routing and approved rollback rehearsed. No staging or live infrastructure change is authorized here. |
| Cutover and monitoring | Product owner and release operator | Signed release decision for the exact reviewed revision, readiness/rollback criteria, owner-approved timing and monitoring. Preserve existing domain routing until separately authorized. |

## Handoff packet (references, not secrets)

- [READINESS.md](READINESS.md): cumulative evidence and known gaps.
- [README.md](README.md): staged sources, boundary contracts, inactive
  gateway configuration, credential-mount requirements and operational caveats.
- [compose.independent.example.yaml](compose.independent.example.yaml) and
  [Caddyfile.example](Caddyfile.example): **inactive examples only**.
- `verify_import.py`, `persistence_stage.py`, `run_persistence_review.sh` and
  `browser_review.cjs`: reviewed offline tests. The persistent runner requires
  a disposable network namespace and socket-only database; never substitute
  a real database URL.

Record only a sanitized pass/fail decision, reviewer role, acceptance date,
exact Git revision/artifact identifier, and reference to evidence held in the
approved private system. If any critical gate is missing, leave the draft and
current production unchanged; do not describe the integration as 99% ready
for activation. Do not activate financial commands to demonstrate readiness.
