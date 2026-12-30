# Batlokoa integration release evidence

This checklist applies to draft PR #1039, not to the separately hosted original
Batlokoa app or LoanHub's production system. A critical failing or unverified
gate blocks release readiness regardless of the number of checks that passed.

| Gate | Evidence / status |
| --- | --- |
| Pinned complete import | 362/362 original files verified with `loanhub/verify_import.py`. Source commit `b7dfcb04971436aae7843f99b30ef776adce3622`. Original web runner present; no tracked Android/iOS runners at the pin. |
| Branch and financial isolation | Draft-only integration; backend release guards remain closed, cash/origination/full lending are refused, and no user or tenant is provisioned. |
| Tenant-scoped employee and customer reads | Synthetic signed identities, wrong tenant and borrower denial, session expiry/replacement, KYC read and agreement metadata tested in the staged overlays. Real tenant/session provisioning remains unconfigured. |
| Offline regression | 36 discovered Python tests plus 12 customer-flow and 4 staff-flow subprocess tests, and 5 Node tests passed locally on 30 December 2026. No Flutter SDK was installed in that environment. |
| Flutter source and compilation | Integrated CI [52720211821](https://github.com/ithute-stak/LoanHub/actions/runs/52720211821) on `309b3d91495352d654f3707873acfb76dfa92910` passed Flutter 3.50.4 analysis, all 195 tests, company and borrower release builds, compiled asset and base-path checks with compilation/test isolated from external network. Subsequent changes require their own CI. |
| Government registration and verified payroll | Budget API contract with synthetic signed payroll envelope, exact reconciliation and expiry verified offline. No government Flutter/CDAS match flow yet. Need simulated employee number lookup, name and DOB match, mismatch and expiry; no national-ID comparison. No real CDAS or bank statement parser. |
| Persistent authentication | Simulated signed login and session flows passed. Added isolated PostgreSQL CI covering persistent customer sessions, one-use OIDC transactions, encrypted staff sessions, cookies across independent gateway instances, wrong tenant and revocation during a pending read. The new PostgreSQL gate is awaiting execution; secure real provisioning and actual browser staging remain unverified. |
| Independent build and routing | Shared compile script and private profile Compose/Caddy reference prepared; compiled outputs, offline image packaging, actual isolated routing and rollback rehearsal remain unverified. |
| Release approval | Not ready for activation. No merge, deployment, live service calls, DNS, infrastructure, or production data changes in this draft. |

The review workflow uses the Flutter version confirmed by original-repository
CI, SHA-pinned checkout and SDK setup actions, a GitHub-hosted runner and
read-only permissions. It downloads only toolchain dependencies before placing
analysis, widget tests and compilation in a network namespace with loopback.
There is no registry login, image push, deployment step or production credential.
A missing namespace or SDK cache fails the job, not the security boundary.
Imported workflows stay inert under `clients-app/batlokoa/.github/workflows/`.
