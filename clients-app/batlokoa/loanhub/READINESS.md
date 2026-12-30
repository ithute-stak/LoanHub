# Batlokoa integration release evidence

This checklist applies to draft PR #1039, not to the separately hosted original
Batlokoa app or LoanHub's production system. A critical failing or unverified
gate blocks release readiness regardless of the number of checks that passed.

| Gate | Evidence / status |
| --- | --- |
| Pinned complete import | 362/362 original files verified with `loanhub/verify_import.py`. Source commit `b7dfcb04971436aae7843f99b30ef776adce3622`. Original web runner present; no tracked Android/iOS runners at the pin. |
| Branch and financial isolation | Draft-only integration; backend release guards remain closed, cash/origination/full lending are refused, and no user or tenant is provisioned. |
| Tenant-scoped employee and customer reads | Synthetic signed identities, wrong tenant and borrower denial, session expiry/replacement, KYC read and agreement metadata tested in the staged overlays. Real tenant/session provisioning remains unconfigured. |
| Offline regression | 38 discovered Python tests plus 18 customer-flow and 4 staff-flow subprocess tests, and 5 Node tests passed locally on 30 December 2026. Six additional payroll compatibility cases passed with the exact checked-out LoanHub source and entirely synthetic inputs. No Flutter SDK was installed in that environment. |
| Flutter source and compilation | Integrated CI [52758296868](https://github.com/ithute-stak/LoanHub/actions/runs/52758296868) on `7c3ccd17742ae4beaa9ff00258944fc4f33b4a48` passed Flutter 3.50.4 analysis (142 infos, no warnings/errors), all 199 tests, company and borrower release builds, compiled asset and base-path checks with compilation/test isolated from external network. Subsequent changes require their own CI. |
| Government registration and verified payroll | Six local compatibility cases exercised the actual selected LoanHub payroll verification + budget handler definitions, real proof/signature logic and Batlokoa ASGI adapter against synthetic OCR, CDAS, policy/DB and audit mocks. Verified employee, full-name and DOB match, mismatch, expiry, exact cents, binding to changed evidence and no NID comparison. The Flutter budget dialog supports a matched envelope with no manual fallback; its widget/compile gate passed in [52733214024](https://github.com/ithute-stak/LoanHub/actions/runs/52733214024). Actual government document capture and verification wiring remain blocked: LoanHub's payroll verification endpoint records a CDAS business-operation audit write and must not be called by this unactivated review. No real CDAS or bank statement reader. |
| Persistent authentication | Simulated signed login and session flows passed. Added isolated PostgreSQL CI covering persistent customer sessions, one-use OIDC transactions, encrypted staff sessions, cookies across independent gateway instances, wrong tenant and revocation during a pending read. [28 tests passed without skips](https://github.com/ithute-stak/LoanHub/actions/runs/52740057270/job/163230727187) on commit `5a7e4536b05fbefc91e5f3b0b72bb5970702ad9f`. The session-bound encrypted borrower vault reuses the pinned grant table. Actual persistent synthetic provisioning, read-only per-request recovery, cross-worker revocation, different-central-SID denial, key rotation, expiry, tampering and outage passed. Real issuance, operator approval, managed keys and tenant/IdP settings remain unverified. |
| Independent build and routing | Compiled asset checks passed. The draft now has a shared offline packaging script and an isolated CI Caddy/Nginx routing/rollback rehearsal against the real compiled images, with no published ports, no ACME/DNS and disabled finance routes. Packaging/routing/rollback rehearsal passed in [52740057270](https://github.com/ithute-stak/LoanHub/actions/runs/52740057270/job/163230726724), including deliberately broken borrower route detection and restoration. Live TLS and domain cutover remain unverified. |
| Compiled browser staging | Standalone private trusted-TLS Chrome review of the real Flutter bundles passed in [52743045426](https://github.com/ithute-stak/LoanHub/actions/runs/52743045426) on `93754d113c09dbb72b8e5767370e2d9cbcb1e78c`, using synthetic BFF fixtures. Added a separate combined gate: the compiled UI connects at the exact configured HTTPS origin to the real staged ASGI routes, using a fresh disposable PostgreSQL cluster, actual callback-issued synthetic sessions and encrypted session-bound grants, foreign-tenant denial and UI logout with revoked-cookie replay. The combined gate passed in [52758296868](https://github.com/ithute-stak/LoanHub/actions/runs/52758296868/job/163292263718) on `7c3ccd17742ae4beaa9ff00258944fc4f33b4a48`: actual signed session, encrypted grant, foreign tenant denial, balance and repayment view, durable logout and replay denial. A follow-up shortens private display lifetime to the authenticated grant deadline; the added expiry widget tests and repeat combined gate require fresh CI. Static files are served by test-only ASGI mounts; packaged Caddy/Nginx routing is separately reviewed. Actual operational IdP and release configuration remain unverified. |
| Borrower grant expiry | The gateway now requires a typed token/deadline from the encrypted grant and rechecks both before and after upstream reads. UI rejects invalid lifetime, includes request elapsed time and clears private views on expiry. Synthetic local regression tests passed for a shorter grant, expired/unknown deadline and changing grant expiry during a read; fresh Flutter and persistence CI required. |
| Release approval | Not ready for activation. No merge, deployment, live service calls, DNS, infrastructure, or production data changes in this draft. |

The review workflow uses the Flutter version confirmed by original-repository
CI, SHA-pinned checkout and SDK setup actions, a GitHub-hosted runner and
read-only permissions. It downloads only toolchain dependencies before placing
analysis, widget tests and compilation in a network namespace with loopback.
There is no registry login, image push, deployment step or production credential.
A missing namespace or SDK cache fails the job, not the security boundary.
Imported workflows stay inert under `clients-app/batlokoa/.github/workflows/`.

The combined browser review uses a non-root browser and gateway, a disposable
NSS trust store, a loopback-only namespace, and a socket-only synthetic database.
It uses the same actual signed callback, persistent session, encrypted grant and
private read checks as the existing PostgreSQL suite; all provider responses are
mocked. The branch-only workflow only changes the unprivileged-port threshold
inside the disposable network namespace. No host DNS or public TLS changes,
no real user, grant, or transaction, and no control-plane provisioning.
