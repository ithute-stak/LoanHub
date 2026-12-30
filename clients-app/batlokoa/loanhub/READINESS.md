# Batlokoa integration release evidence

This checklist applies to draft PR #1039, not to the separately hosted original
Batlokoa app or LoanHub's production system. A critical failing or unverified
gate blocks release readiness regardless of the number of checks that passed.

| Gate | Evidence / status |
| --- | --- |
| Pinned complete import | 362/362 original files verified with `loanhub/verify_import.py`. Source commit `b7dfcb04971436aae7843f99b30ef776adce3622`. Original web runner present; no tracked Android/iOS runners at the pin. |
| Branch and financial isolation | Draft-only integration; backend release guards remain closed, cash/origination/full lending are refused, and no user or tenant is provisioned. |
| Tenant-scoped employee and customer reads | Synthetic signed identities, wrong tenant and borrower denial, session expiry/replacement, KYC read and agreement metadata tested in the staged overlays. Real tenant/session provisioning remains unconfigured. |
| Offline regression | 37 discovered Python tests plus 15 customer-flow and 4 staff-flow subprocess tests, and 5 Node tests passed locally on 30 December 2026. Six additional payroll compatibility cases passed with the exact checked-out LoanHub source and entirely synthetic inputs. No Flutter SDK was installed in that environment. |
| Flutter source and compilation | Integrated CI [52733214024](https://github.com/ithute-stak/LoanHub/actions/runs/52733214024) on `da1ffcdea7299f140fe029fac259c43b71862251` passed Flutter 3.50.4 analysis (142 infos, no warnings/errors), all 199 tests, company and borrower release builds, compiled asset and base-path checks with compilation/test isolated from external network. Subsequent changes require their own CI. |
| Government registration and verified payroll | Six local compatibility cases exercised the actual selected LoanHub payroll verification + budget handler definitions, real proof/signature logic and Batlokoa ASGI adapter against synthetic OCR, CDAS, policy/DB and audit mocks. Verified employee, full-name and DOB match, mismatch, expiry, exact cents, binding to changed evidence and no NID comparison. The Flutter budget dialog supports a matched envelope with no manual fallback; its widget/compile gate passed in [52733214024](https://github.com/ithute-stak/LoanHub/actions/runs/52733214024). Actual government document capture and verification wiring remain blocked: LoanHub's payroll verification endpoint records a CDAS business-operation audit write and must not be called by this unactivated review. No real CDAS or bank statement reader. |
| Persistent authentication | Simulated signed login and session flows passed. Added isolated PostgreSQL CI covering persistent customer sessions, one-use OIDC transactions, encrypted staff sessions, cookies across independent gateway instances, wrong tenant and revocation during a pending read. [27 tests passed without skips](https://github.com/ithute-stak/LoanHub/actions/runs/52733214024/job/163207710672) on the previous head. The new session-bound encrypted borrower vault reuses the pinned grant table; local mock tests cover different central SID denial and grant revocation during a response. Added tests for actual persistent provisioning, read-only per-request recovery, cross-worker revocation, key rotation, expiry, tampering and outage; the new PostgreSQL CI gate is pending. Real issuance, operator approval, managed keys, tenant/IdP settings and actual browser staging remain unverified. |
| Independent build and routing | Compiled asset checks passed. The draft now has a shared offline packaging script and an isolated CI Caddy/Nginx routing/rollback rehearsal against the real compiled images, with no published ports, no ACME/DNS and disabled finance routes. Packaging/routing/rollback rehearsal passed in [52733214024](https://github.com/ithute-stak/LoanHub/actions/runs/52733214024/job/163207711183), including deliberately broken borrower route detection and restoration. Live TLS, domain cutover and actual browser staging remain unverified. |
| Release approval | Not ready for activation. No merge, deployment, live service calls, DNS, infrastructure, or production data changes in this draft. |

The review workflow uses the Flutter version confirmed by original-repository
CI, SHA-pinned checkout and SDK setup actions, a GitHub-hosted runner and
read-only permissions. It downloads only toolchain dependencies before placing
analysis, widget tests and compilation in a network namespace with loopback.
There is no registry login, image push, deployment step or production credential.
A missing namespace or SDK cache fails the job, not the security boundary.
Imported workflows stay inert under `clients-app/batlokoa/.github/workflows/`.
