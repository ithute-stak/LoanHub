# Batlokoa integration release evidence

This checklist applies to draft PR #1039, not to the separately hosted original
Batlokoa app or LoanHub's production system. A critical failing or unverified
gate blocks release readiness regardless of the number of checks that passed.

| Gate | Evidence / status |
| --- | --- |
| Pinned complete import | 362/362 original files verified with `loanhub/verify_import.py`. Source commit `b7dfcb04971436aae7843f99b30ef776adce3622`. Original web runner present; no tracked Android/iOS runners at the pin. |
| Branch and financial isolation | Draft-only integration; backend release guards remain closed, cash/origination/full lending are refused, and no user or tenant is provisioned. |
| Tenant-scoped employee and customer reads | Synthetic signed identities, wrong tenant and borrower denial, session expiry/replacement, KYC read and agreement metadata tested in the staged overlays. Real tenant/session provisioning remains unconfigured. |
| Offline regression | 40 discovered Python tests plus 18 customer-flow and 4 staff-flow subprocess tests, and 5 Node tests passed locally on 30 December 2026. Six additional payroll compatibility cases passed with the exact checked-out LoanHub source and entirely synthetic inputs. No Flutter SDK was installed in that environment. |
| Flutter source and compilation | Integrated CI [52758296868](https://github.com/ithute-stak/LoanHub/actions/runs/52758296868) on `7c3ccd17742ae4beaa9ff00258944fc4f33b4a48` passed Flutter 3.50.4 analysis (142 infos, no warnings/errors), all 199 tests, company and borrower release builds, compiled asset and base-path checks with compilation/test isolated from external network. Subsequent changes require their own CI. |
| Government registration and verified payroll | Six local compatibility cases exercised the actual selected LoanHub payroll verification + budget handler definitions, real proof/signature logic and Batlokoa ASGI adapter against synthetic OCR, CDAS, policy/DB and audit mocks. Verified employee, full-name and DOB match, mismatch, expiry, exact cents, binding to changed evidence and no NID comparison. The Flutter budget dialog supports a matched envelope with no manual fallback; its widget/compile gate passed in [52733214024](https://github.com/ithute-stak/LoanHub/actions/runs/52733214024). Added scoped, injected government review UI, bounded document selection, remove/replace, current identity and payroll envelope handoff to read-only affordability. The [government review CI](https://github.com/ithute-stak/LoanHub/actions/runs/52769848326) on `567a112f1f96c144f0470d1be5e4487f6884320a` passed 206 Flutter tests (five new government cases), both compiled portals, private routing/rollback and persistence; the [full LoanHub quality gate](https://github.com/ithute-stak/LoanHub/actions/runs/52769857299) also passed at that exact head. New isolated native Chromium picker rehearsal requires fresh CI; it is not packaged or enabled in the normal portal. Actual authorized verifier and evidence saving remain blocked: LoanHub's payroll verification endpoint records a CDAS business-operation audit write and must not be called by this unactivated review. No real CDAS or bank statement reader. |
| Persistent authentication | Simulated signed login and session flows passed. Added isolated PostgreSQL CI covering persistent customer sessions, one-use OIDC transactions, encrypted staff sessions, cookies across independent gateway instances, wrong tenant and revocation during a pending read. [28 tests passed without skips](https://github.com/ithute-stak/LoanHub/actions/runs/52740057270/job/163230727187) on commit `5a7e4536b05fbefc91e5f3b0b72bb5970702ad9f`. The session-bound encrypted borrower vault reuses the pinned grant table. Actual persistent synthetic provisioning, read-only per-request recovery, cross-worker revocation, different-central-SID denial, key rotation, expiry, tampering and outage passed. Real issuance, operator approval, managed keys and tenant/IdP settings remain unverified. |
| Independent build and routing | Compiled asset checks passed. The draft now has a shared offline packaging script and an isolated CI Caddy/Nginx routing/rollback rehearsal against the real compiled images, with no published ports, no ACME/DNS and disabled finance routes. Packaging/routing/rollback rehearsal passed in [52740057270](https://github.com/ithute-stak/LoanHub/actions/runs/52740057270/job/163230726724), including deliberately broken borrower route detection and restoration. Live TLS and domain cutover remain unverified. |
| Compiled browser staging | Standalone private trusted-TLS Chrome review of the real Flutter bundles passed in [52743045426](https://github.com/ithute-stak/LoanHub/actions/runs/52743045426) on `93754d113c09dbb72b8e5767370e2d9cbcb1e78c`, using synthetic BFF fixtures. Added a separate combined gate: the compiled UI connects at the exact configured HTTPS origin to the real staged ASGI routes, using a fresh disposable PostgreSQL cluster, actual callback-issued synthetic sessions and encrypted session-bound grants, foreign-tenant denial and UI logout with revoked-cookie replay. The combined gate passed in [52758296868](https://github.com/ithute-stak/LoanHub/actions/runs/52758296868/job/163292263718) on `7c3ccd17742ae4beaa9ff00258944fc4f33b4a48`: actual signed session, encrypted grant, foreign tenant denial, balance and repayment view, durable logout and replay denial. A follow-up shortens private display lifetime to the authenticated grant deadline; the added expiry widget tests and repeat combined gate require fresh CI. Static files are served by test-only ASGI mounts; packaged Caddy/Nginx routing is separately reviewed. Actual operational IdP and release configuration remain unverified. |
| Borrower grant expiry | The gateway now requires a typed token/deadline from the encrypted grant and rechecks both before and after upstream reads. UI rejects invalid lifetime, includes request elapsed time and clears private views on expiry. Synthetic local regression tests passed for a shorter grant, expired/unknown deadline and changing grant expiry during a read; The follow-up exact-head integrated review [52760062024](https://github.com/ithute-stak/LoanHub/actions/runs/52760062024) passed both jobs (201 Flutter tests including two expiry cases, 28 disposable PostgreSQL cases, six payroll cases), and [LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52760068927) passed at `c637d88d2898d0350c7fc0833896655792510e59`. New changes require retesting. |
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

## Existing linked login follow-up (draft only)

The actual LoanHub source accepts an opaque `bp1_` existing-link grant
at `/api/v1/borrower-portal/context` and portfolio, while the original
integrated review path used a local access JWT. Added an explicitly
injected existing-link callback adapter, strict signed ID/central SID/phone
proof, encrypted V2 grant lifecycle, serialized issuance, same-SID reuse,
expired-envelope renewal and pre/post-read remote revocation checks.
No activation header or link creation; no runtime default, no finance
commands. Local actual-handler compatibility suite: five synthetic cases
passed (exchange/context/rotation, wrong verified claims, wrong phone or
missing/ineligible/foreign link, and invalid grant response scope/TTL).
The local toolchain lacks PostgreSQL drivers/server; the branch-only CI
must verify the two additional actual persistent-session cases (callback,
restart, wrong tenant/SID, revocation, renewal, replay and concurrent
issuance). Operational issuer registration, keys, grant lifecycle and
upstream authentication-grant write authorization remain unresolved.
The previous integrated CI at `a45d43b5844b9d3d41c5580a0a21db68acf2e880`
([52772138596](https://github.com/ithute-stak/LoanHub/actions/runs/52772138596))
passed both jobs, 206 Flutter tests, 28 PostgreSQL cases, six payroll
compatibility cases, compiled browser picker and private routing/rollback.
[LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52772146920)
also passed that head. The linked-grant change needs its own fresh review.

The [existing-linked grant review CI](https://github.com/ithute-stak/LoanHub/actions/runs/52776743558)
at `97356364ffdb9ce53d89c554725b991d429f237e` passed both jobs: 206
Flutter tests, 146 informational analyzer findings (no warnings/errors),
five actual-source existing-link contract cases, six payroll cases and
30 PostgreSQL cases without skips. The two new persistent tests verified
real callback/restart, denial/reuse/renewal, remote and local revocation,
and concurrent issuance. The compiled UI gate at that head still used
the local-JWT proof path. A follow-up caps the display lease at 300 seconds
even for a longer opaque credential, hides the unavailable activation
entry point from the integrated borrower home and runs the same real
compiled-browser assertions against an actual synthetic opaque callback
grant. Fresh exact-head CI required for those changes.


## Current scoped payroll transport candidate

The previously green exact baseline `b57d7559bb1597d6ab5f5009e7a4c77e6336dd75`
passed [Flutter/persistence CI](https://github.com/ithute-stak/LoanHub/actions/runs/52778699764)
and [LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52778711822).
It certified 207 Flutter tests, both compiled app bundles, persistent opaque and
JWT browser review, 30 disposable PostgreSQL tests, six actual-handler synthetic
payroll cases, five existing-linked opaque grant cases, native file picker and
private routing/rollback.

This candidate adds an explicitly injected synthetic-only authenticated multipart
transport and a per-session/branch payroll scope MAC, with the normal portal
entry point and real payroll route still disabled. The actual LoanHub handler
runs against only simulated OCR, name/DOB/employee CDAS, policy/DB and audit I/O.
Local synthetic results: 47 discovered Python cases (23 focused gateway/budget cases),
seven actual-handler compatibility cases and all 362 pinned import hashes passed. The new Flutter transport/widget and integrated
build require CI at the new exact commit. The branch-only CI now runs focused
gateway/budget checks inside the network-isolated job. Readiness is not 99%:
operational payroll review, regulated evidence retention, real IdP and tenant
provisioning, approved release controls, and staging sign-off remain unverified.

### Transport browser rehearsal candidate

The immediately preceding transport revision
`ef4635043ece887beba4a9bce8a6eaf82032a3b3` passed the
[integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52791618814):
208 Flutter tests, both release builds, 148 analyzer informational findings
(no warnings/errors), isolated routing/rollback, native picker and both
persistent borrower-browser modes. The isolated persistence job passed 23
focused gateway/budget checks, seven exact-handler synthetic payroll checks,
five actual-handler opaque grant checks and 30 disposable PostgreSQL tests.

This follow-up introduces an additional **test-only**, separately built Flutter
entry point, not a third packaged/deployed portal. It uses the real browser staff
gateway factory, CSRF cookie, UTF-8 multipart adapter, signed synthetic payroll
and scope seal against the staged ASGI handlers over the exact HTTPS origin
mapped only to loopback. The test is paired with disposable encrypted
PostgreSQL staff sessions and signed mocked LoanHub staff identities. It checks
wrong-company denial, a cent-precise estimate, sign-out and old-cookie denial.
The provider replies and documents are synthetic; the real handler/formula
compatibility remains independently tested by the preceding seven-case suite.
Production entry points, financial guards and live routing are unchanged.
This candidate needs its own SDK and PostgreSQL CI; do not claim it passed
merely from source review.

### Protected registration, KYC and profile document contract review

Baseline `35e0a8c7e739ed0f3fbc4e684172c82934d36d23` passed both
[integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52793554039)
and [LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52793564310):
208 Flutter tests, both release bundles and the separate test-only payroll
UI, 31 disposable PostgreSQL cases, seven actual payroll handler cases, five
opaque grant handler cases and private compiled browser/rollback rehearsals.

The staged read-only facade now rejects contradictory registration-review
flags and malformed, falsely eligible or stale-branch KYC snapshots instead
of presenting them as trustworthy. LoanHub's actual KYC review marks a verified
record **ineligible for another verification**, not eligible. Existing
write-mode paths and the 362 pinned original files remain unchanged.

The new synthetic no-egress CI suite executes selected exact checked-out
LoanHub registration-review, KYC, role/branch guard, document projection and
file content functions plus the actual advisory policy and response schema.
Six local ASGI/mock-transport cases passed, covering existing/legacy/new
identity, forbidden branch/role, KYC verified/expired/flagged/new statuses,
foreign company/profile, contradictory response, stale branch, and document
account/company/category/deletion/scan status. The fixture query and storage
collaborators are in-memory; this is not a PostgreSQL or live API integration
test of those particular LoanHub routes. The 48 existing discovered local
tests and all 362 original hashes passed; fresh isolated CI is required.

Existing LoanHub role policy includes COMPANY_OWNER_COPY while the original
standalone registration/directory helpers restrict company-wide access to
COMPANY_OWNER/COMPANY_ADMIN. The integrated read-only lending desk already
recognizes owner-copy for supported operations; the more restrictive
registration-helper policy is unchanged pending explicit role-matrix review
and synthetic verification rather than widening permissions incidentally.

Still blocking 99%: operational issuer/tenant provisioning and approved
authentication-grant lifecycle; managed key/retention/recovery evidence;
approved operational payroll verification and audit/evidence storage;
bank-statement reading remains deferred; authorized staging and domain cutover.
No live data, real CDAS, borrower registration, financial writes, deployment
or release changes are authorized by this review.

### Staff attendance versus lending identity and same-origin GET review

The preceding protected-contract candidate
`c2b05d4a9f15b5c1500561cc591b58b9a74f36ad` passed both jobs in
[integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52801458348):
208 Flutter cases, 150 analyzer informational findings with no warning/error,
both release bundles and the isolated private browser scenarios; 23 budget/
upload, seven actual-payroll, five actual-opaque-grant, six new exact-source
registration/KYC/document and 31 disposable PostgreSQL cases without skips.

A further private-read audit found that the original attendance mode's
`staff-context` response confirms membership, not identity verification.
The integrated directory, branch/employer, national-ID advisory review,
preflight and readiness routes now require agreement with the independently
verified `auth/me` identity when an attendance session is used. Compare the
exact signed user, company, role, active status, branch set and company-wide
scope. A genuine attendance login is not revoked merely because lending
identity is unverified, membership disagrees or a dependency is temporarily
unavailable. Store outages before a read also return 503 without releasing data.

The two directory/readiness GET routes now use the existing safe GET origin
guard used by branches/employers: same-origin browser GETs may omit Origin;
cross-site requests and explicit foreign origin are denied before verification.
POST CSRF/origin checks, the attendance login itself, role matrix and release
guards are unchanged. Seven staged synthetic staff-flow cases passed locally
(including all eight private read flows, wrong branch/unverified signed
attendance user, no-origin browser GET, cross-site denial, store failures
before/during reads and revoked sessions). The 48 discovered local tests,
six exact-source registration contracts and all 362 import hashes passed.
The workflow runs these seven staff-flow cases within the existing isolated
network namespace, using only mock identity responses and session fixtures.
Fresh exact-head compiler/persistence CI is required.

### Owner Copy advisory lending parity (no new command privileges)

Baseline `b6be8e9d50f0e703c12840d06f1f6826555e83a1` passed the
[combined review](https://github.com/ithute-stak/LoanHub/actions/runs/52803961053)
and [LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52803978058):
208 Flutter tests, 31 disposable PostgreSQL cases, 23 budget/upload cases,
seven actual simulated payroll cases, five actual opaque-grant cases, six
actual registration/KYC/document cases and seven staged staff-flow cases.
Both compiled portals, private Chromium and offline routing/rollback passed.

The original app accepted COMPANY_OWNER_COPY for the read-only lending desk
but denied the same verified employee's directory, identity review, preflight,
metadata and budget/payroll previews. The new advisory-only scope helper mirrors
the **actual** LoanHub lending and company management role sets. It requires
an active verified identity, fixed tenant, valid UUIDs and either an authorized
management scope or one matching verified branch. No original file, role
authorization for commands, company settings permission or registration gate
is modified. Budget/payroll now share the same strict verified-lending
membership helper as the other private reads (including denial of an
unverified-owner exception and attendance/identity scope disagreement).

Local evidence: 53 discovered Python tests passed, including 28 budget,
upload and advisory-role tests; the nested subprocess tests also passed
(19 customer, eight staff and five Node cases). The staged eight staff
cases exercise signed Owner Copy sessions through both identity and
attendance verification, all eight private read paths, foreign-tenant denial
and continued non-authorization of registration. Seven exact-source
registration/KYC/document cases verify that the same role can see read-only
records but LoanHub still refuses company configuration. Eight exact-source
payroll/budget tests now use the real lending and CDAS role/branch guards,
with synthetic lookup/audit collaborators. They verify Owner Copy's
cent-precise estimate and reject cross-branch reuse of the review seal.
All 362 pinned original hashes passed. Fresh isolated exact-head CI is
required for this candidate; no live API or financial action was exercised.

**Unresolved release gates:** approved real tenant/issuer and grant setup;
managed encryption-key custody, retention and recovery; explicit operational
payroll verification and protected evidence/audit retention; controlled staging
and release authorization for the domain. Bank-statement reading is deferred.
No readiness percentage can override these safety prerequisites.

### Persistent login structural gate and restricted database identity

Previous exact-head `d97c5939dd4047ce6655d1fd9fb628a70351b611` passed
[integrated Flutter/persistence review](https://github.com/ithute-stak/LoanHub/actions/runs/52811642801)
and [LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52811650220)
with 208 Flutter tests, 31 disposable PostgreSQL cases, 28 budget/upload/
advisory cases, eight actual payroll, five opaque-grant, seven actual
registration/KYC/document and eight staged staff-flow cases. Those tests use
synthetic inputs only.

The pinned staging schema probe covers only the first three migrations, not
the encrypted grant table needed by the integrated existing-link vault.
A reviewed read-only structural probe now checks all six required relations,
their relevant column types/nullability and actual non-deferrable valid
primary/unique and foreign-key semantics, including the scoped grant key and
FK target. Missing, incompatible or unavailable catalogs block readiness;
no customer row is selected. The new helper is not invoked on import or
gateway startup and does not activate authentication. Three pure catalog
tests and all 56 discovered local tests passed; all 362 original hashes,
staging and Python/shell syntax passed. The local runner lacks PostgreSQL
and the Flutter SDK, so the new exact-head isolated CI is required.

In disposable PostgreSQL only, new tests demonstrate that the old gate can
pass without the grant table, that the integrated probe refuses it and
incorrect same-name keys/ciphertext schema, and that an explicitly restricted
non-superuser authentication role cannot change approved link identities,
read proof/audit fields, erase auth records or change the fixture schema.
The actual opaque callback/restart/renewal/logout and compiled browser flow
now uses that restricted role (both async session/OIDC and synchronous
encrypted grant connections). The synthetic provisioning owner is separate;
the link-table RLS fixture permits PostgreSQL row locks but denies changes
by the runtime role. These are review-only disposable role/schema operations,
not changes to any real tenant database. Catalog and role evidence is
necessary but cannot replace an approved operational role, key custody,
retention/recovery or independent staging/release authorization.

The remaining operational provisioning, audit and evidence storage, real
issuer/tenant and grant lifecycle authorization, and controlled domain
release gates still prevent a 99% certification. No banking statement
reader or external CDAS is added; no merge, production change or deployment.

### Joined synthetic payroll dialog and protected budget request

Baseline `928adf7645877e082b24c7d6ae50ee3b7d7b4bf1` passed the
[integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52822691641)
and [LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52822702859)
with 208 Flutter widget/unit cases and 33 disposable PostgreSQL cases. The
previous third test bundle posted a copy of the budget payload rather than
using the actual dialog. This candidate replaces that imitation with the
real GovernmentPayrollReview and BudgetPreview widgets in the separate
test-only bundle. Its Chromium driver uses the native web file chooser
with generated fixture PDFs, enters synthetic employee/budget inputs via
the rendered text fields, checks simulated mismatch and corrected retry,
verifies displayed take-home pay/estimate and tests close/reopen isolation,
wrong tenant and persistent logout/replay. The mock asserts the exact
identity, both documents and all submitted budget fields; it never calls
CDAS or submits a registration. The normal staff/customer bundles and the
review-only capability boundary are unchanged.

The real budget widget now disables redirects before sending signed
payroll data and bounds the response stream to 4096 bytes; its new widget
case covers redirect and oversized-body rejection. Locally 56 discovered
Python tests (including nested source verification suites), all 362 pinned
original hashes, JS/Python syntax and disposable manifest staging passed.
Fresh isolated Flutter/Chromium/PostgreSQL CI is required: local runner
does not contain the Flutter SDK or database server. This is neither an
operational payroll authorization nor a full live registration test; the
operational release gates above remain unresolved.

The first candidate (`d7be83aea61c6c9ef2b72e9e465a592e7c224b1d`) passed
[LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52832611161)
and the [33-case persistence job](https://github.com/ithute-stak/LoanHub/actions/runs/52832602287/job/163545832909).
The new budget rejection widget test failed its error-frame assertion in
[Flutter CI](https://github.com/ithute-stak/LoanHub/actions/runs/52832602287/job/163545832636),
so the compiled dialog was not certified by that run. The follow-up waits
for the actual streamed response/error frame with a finite pump budget
and asserts each request was made. It requires another isolated check.

The finite-pump-only follow-up `05002274870623b625f0e40f5876823bb99eb594`
again failed the same error-state assertion in
[Flutter CI](https://github.com/ithute-stak/LoanHub/actions/runs/52835103049),
despite the independent 33-case persistence job passing. The next candidate
changes the actual response reader: reject invalid status, type or known
length before streaming; reject unknown-length overflow across chunks
using a bounded fold. This avoids delaying failure on stream cancellation.
The unknown-length stream now has a separate asynchronous unit case.
Both rejection paths still require a fresh Flutter check.

The response-reader correction `ca8e485daedca822ae156b7639be52469d49ee2b`
passed all **210 Flutter tests**, both normal release builds, the separate
review build and 33 PostgreSQL cases. In the actual compiled review,
Chromium selected both PDFs, the simulated employee mismatch returned 409,
and the corrected employee displayed verified M2999.90 take-home pay.
The browser then failed form validation before making a budget request:
the driver checked the native editor but not the target Flutter field's
semantic value. The next driver candidate waits for each target's actual
semantic value before moving focus, and records synthetic field values
only on diagnostic failure. The joined browser estimate remains unverified
until the new review passes.
[Evidence](https://github.com/ithute-stak/LoanHub/actions/runs/52835713008/job/163556413454).

### Effective identity and revocation-integrity preflight

Exact baseline `1026968f925bbf636e0a3708111dec09beb02065` passed both the
[integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52837023983)
and the [full LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52837031663).
All 210 Flutter cases and 33 PostgreSQL cases passed, and Chromium completed
the actual synthetic payroll mismatch/retry, native PDF upload, cent-precise
budget, close/reset, wrong tenant and persistent revocation/replay review.

The structural catalog gate alone cannot identify overprivileged runtime
identities. A separate read-only effective-ACL preflight now checks the
authenticated login's identity, ownership, escalation flags, membership,
effective schema/database permissions, every reviewed table/column right
(including PUBLIC grants, delegation and unknown-column access), and active
link RLS. The exact persistent fixture uses two worker pools under the same
restricted login. The synthetic drift test deliberately adds and restores
excess access or removes required access and verifies fail-closed results.
The restricted fixture also adds a monotonic revocation guard for already
revoked sessions/grants while leaving the grant visible to the actual
callback's locking read. No source migration or deployment SQL is changed.

Local evidence: 58 discovered Python tests plus the nested verification
suites, 362 pinned source hashes and syntax checks passed. The real catalog,
role drift and revocation tests require the fresh disposable PostgreSQL CI;
the local runner has no database server or Flutter SDK. This is not a
certification of operational RLS policy, arbitrary routines, real tenant
mapping, key custody/retention, evidence storage, or production credentials.
Those release gates and separately approved staging/cutover remain open.

### Restricted staff runtime and exact storage binding

The preceding customer effective-ACL candidate
`ee9a970a6f154e5a0187c5fb72ac0562cca739e8` passed the
[isolated integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52842349883),
including the real PostgreSQL role-drift and revocation-integrity checks.

Staff authentication uses a separate pinned synchronous store, with an
unqualified relation name. The new read-only staff preflight checks the
authenticated role, effective search path, exact relation resolution, no
TEMP privilege, required column types/primary key, and scoped effective
column/table rights. The disposable staff fixture now separates migration
ownership from actual runtime login and tests denied privilege drift,
unexpected relation path, temporary/shadow table creation, schema/table
changes, unauthorized UPDATE/TRUNCATE and issue-timestamp access. The same
restricted role drives real staff session restart/revocation and the compiled
payroll dialog harness. No production role, migration, original app source,
routing, or operational data is changed.

Local evidence: 59 discovered Python tests (including nested verification
suites) and 362 pinned upstream source hashes passed. Real staff catalog and
storage tests require fresh isolated PostgreSQL/Flutter CI. Operational
tenant/issuer/link provisioning, approved role policies and identity binding,
secret/key lifecycle, evidence/retention and operational staging sign-off
remain open; an isolated check is not an authorization to activate.


### Actual isolated authentication backup/restore quarantine

The exact preceding draft `7797b442092fc16621bbd33dce71f64cfae77d96` passed
[isolated review](https://github.com/ithute-stak/LoanHub/actions/runs/52844030411)
and [full LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52844043145):
210 Flutter, 33 disposable PostgreSQL and three combined persistent browser
cases, including actual staff least-privilege storage and payroll UI.

A healthy restored schema cannot prove that revoked cookies, credentials or
one-use login state stayed revoked. This candidate adds a separate, inert
read-only quarantine probe that requires the exact ephemeral customer and
staff authentication relations to be visible and empty in a write-quiescent
recovery snapshot. It uses fixed relation allowlists, no counts or row contents,
redacted faults, and refuses RLS-filtered visibility.

An additional required isolated integration case makes actual PostgreSQL
custom archives and restores separately named disposable databases on the
review runner's self-created local socket. It tests rejection of a stale
pre-revocation archive, exact preservation of latest synthetic durable
link/event/central-revocation records with transient authentication data
excluded, old cookie/grant/state denial, refusal to reissue for a revoked SID
or link, fresh synthetic sign-in with new test keys, and RLS-hidden-row denial.
The latest synthetic source is deliberately available; this does **not** prove
that real stale backup data can be reconciled, that production backups exist,
or that managed keys/remote grants have been recovered. No recovery command
for a real database, deployment, release or change to original schemas.

Local results: 60 discovered Python tests, manifest verification of 362
upstream files, staging and syntax checks passed. Fresh isolated PostgreSQL,
Flutter and LoanHub CI must pass at the exact candidate before claiming the
archive rehearsal. Actual approved tenant/link/issuer, latest authoritative
revocation and evidence retention, key and remote-session lifecycle and
operational staging/cutover remain critical unverified gates.

### Independent public factory admission guard

A public factory should not accidentally accept an in-memory customer
session, arbitrary grant callback, fixture JWT flow or synthetic payroll
review capability. The factory now refuses these before loading the pinned
upstream app. Only the persistent existing-link OIDC/vault adapter can be
explicitly supplied: authenticated tenant, exact issuer/audience, approved
RSA key type, shared signing-key source, shared async transaction/session
pool and consistent schema-qualified session/link/revocation/grant targets.
The private harness retains its synthetic-only paths for review.

Local tests verify rejection of partial or synthetic public factory inputs
without loading the original app. The existing actual persistent linked
callback case also exercises accepted configuration and denied tenant,
vault, key, nonpersistent/alternate schema/pool and synthetic capability
configurations before the same isolated signed callback/browser review.
Local 61 discovered Python tests and 362 source hashes passed. Isolated
PostgreSQL/Flutter/LoanHub CI is required for this exact candidate. The guard
does not establish operational database identity, privileges, evidence,
tenant/issuer registration or deployment authorization and never enables
payroll, registration submission or financial writes. No 99% claim.

The preceding recovery revision `96b34e9826caeda554a7db725f753ad2cfa4f9a1`
passed both [integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52847493254)
and [LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52847501710).
The named backup/restore quarantine case passed in the 34-case PostgreSQL
suite without skips; compiled and isolated routing/browser gates also passed.
The public factory admission change requires the next exact-head review.

### Async/sync persistent storage identity pairing

The preceding exact draft `24c1a7affde655210895d139d0eaa500157d02eb`
passed [integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52849480271)
and [full LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52849491578):
210 Flutter cases, 34 PostgreSQL cases, three combined persistent browser cases.

A schema-name match at factory admission does not attest the actual database
reached by the two drivers. This candidate provides an explicit isolated
pairing rehearsal using the exact configured login identities and ordinary
catalog relations, and a nonblocking random database-local transaction
advisory lock in read-only transactions. The paired synchronous connection
must see the held lock, then acquire it after release. The required real
PostgreSQL case denies a separate disposable database with the same schema
and relation names, wrong authenticated roles, a missing schema, and an
already occupied challenge. It checks release on both outcomes and no durable
data changes. Both persistent linked-callback worker pools are paired against
their actual restricted vault factory before synthetic login in the combined
browser suite. Reported failures are fixed codes, not database IDs or secrets.
No operational credential, connection, database or deployment authorization
is supplied, and the review is never automatic at startup.

Local evidence: 62 discovered Python tests, 362 original source hashes and
manifest staging/syntax checks; fresh isolated PostgreSQL/Flutter/full CI
required at the exact candidate. Operator approval of the actual tenant,
identity provider, database identities/roles, latest revocation and evidence
retention, managed keys and real payroll/document integration and
controlled staging/cutover remain unverified; point-in-time synthetic
attestation is not release approval or a 99% claim.

### Exact reviewed OIDC runtime configuration

The public factory now requires the original explicitly operator-reviewed
registration, issuer metadata and pinned offline signing-key snapshot for
persistent customer login. It checks the actual exchanger's endpoint, client
and callback, rather than relying on the separately declared service token
endpoint; the two real verifier configurations and linked-grant client must
also match, with no synthetic transport or arbitrary key source. Only the
approved public PKCE contract is supported and endpoint paths are never
inferred. Missing or inconsistent review configuration fails closed.
The unchanged private synthetic path exercises the original offline JWKS
snapshot with signed tokens and rejects an unknown key ID before grant exchange.
The isolated persistent test additionally denies foreign or different
backchannel endpoints, incorrect client/callback, missing registration or
link approval, invalid or confidential-client metadata, wrong key URL/source,
and injected mock transports. No real provider requests are made by the gate
or the review. Local evidence: 63 discovered Python tests, 362 upstream hashes
and staged syntax checks; fresh exact-candidate isolated and full CI required.
Actual operator-approved issuer, credentials, key-rotation and tenant/link
evidence, payroll/document interfaces, and controlled staging/cutover remain
unverified. No live activation, lending writes or readiness percentage is
implied by these configuration checks.

### Independent persistent staff registration candidate

The original persistent staff bootstrap depends on a legacy attendance
profile that also requires affirmative attendance-write approval. The
independent read-only lending assembly now has a separate explicit approval
path with the exact tenant/origins, reviewed RSA public-key fingerprint and
expected independent restricted session role/schema. It accepts only the
original durable encrypted store, constructs the original verified staff
login adapter without injected transports, and does not initialize any
attendance feature. Legacy flags cannot be mixed with the new option;
original employee and attendance code remains pinned and unchanged.
Directory and identity review remain separate opt-ins, registration
submission and cash/origination remain unavailable. An explicit, non-startup
isolated review probes the actual configured store factory. No default
credentials or real provider, regulator, database or production access.

Local evidence: 64 discovered Python tests, all 362 original hashes and
staged Python syntax passed. The additional mandatory PostgreSQL case
exercises the real staged public factory with isolated staff storage,
rejects partial, volatile, wrong tenant/key and mixed legacy settings,
validates restricted storage, login across independently assembled workers,
wrong tenant, local logout/replay denial and disabled attendance, staff
creation, registration and payment capabilities. Fresh exact-candidate
isolated CI is required. Operational tenant/key/identity/session-role and
retention approvals, authorized payroll/document integration and controlled
staging remain unverified; the independent option is not an activated staff
portal or 99% release evidence.

### Independent staff private-mount preparation

Added an explicit alternate staff bootstrap for the separately reviewed
read-only assembly; the normal gateway image command remains unchanged.
It reads a fixed private mount of approved tenant/role/host registration,
public verification key, encrypted-session key ring, password and pinned
current CA. No credentials, configuration values or actual mount are shipped.
It refuses ambiguous mount files, duplicate/extra JSON fields, wrong
tenant/origins/fingerprints, unapproved flags and ambient libpq overrides.
The future connection factory fixes TLS hostname verification, disables
GSS/client-certificate overrides, pins the CA descriptor during the
connection and constrains the search path to the registered schema.
No connection, database mutation or upstream request occurs at admission.

Local evidence: 70 discovered Python cases (six new pure configuration
and mount cases), all 362 original hashes and staged syntax. A new named
isolated gate uses the actual staged alternate factory, verifies the normal
default stays inactive even with the fixture mount, parses actual libpq
arguments without opening a connection, checks certificate descriptor
contents/digest, rejects changed trust, ambient overrides, wrong tenant/key
and unsafe mount, and proves zero startup I/O. Fresh integrated and full CI
are required. This does not attest a real database TLS handshake, actual
tenant identity, managed key custody, runtime role/ACL, upstream login
registration, recovery/retention or operational staging. Customer OIDC
bootstrap and authorized payroll/document integration remain separate
release blockers. Finance writes and registration submission remain closed.

### Existing-link-only customer private-mount candidate

An explicit customer-only alternate factory now composes the exact original
persistent OIDC transaction/session components and existing-link encrypted
grant vault from a fixed private mount, with separate reviewed metadata,
public-key and CA pins, public PKCE contract, restricted common async/sync
storage identity and distinct encryption/credential materials. It performs
no discovery, upstream request, connection or migration on assembly.
The ordinary image launch path remains inactive. The async pool is
lifespan-owned, starts with zero connections, and denies use when closed.
Both drivers pin the transport and reject ambient overrides; the async
trust store must contain exactly the approved CA bundle (even an unexpected
preloaded CA is denied). Public routes still deny activation and financial
writes. No combined staff/customer activation or real mount is added.

Local: 75 discovered Python tests, including five new synthetic configuration
cases, plus all 362 original hashes and staged syntax. The local Python
sandbox preloads a CA on new TLS contexts; the unit regression confirms this
is rejected rather than broadening trust. The additional mandatory isolated
CI case requires the actual successful exact-trust path, public alternate
and default factory, actual no-connect async pool lifespan, actual libpq
argument parser, both driver boundary checks, unavailable-login fail-closed
behavior, no activation/write paths and trust/identity/scope drift denial.
Both connection boundaries are intercepted; this is not a real DB TLS
handshake. Independent exact-candidate integrated/full CI required.

Remaining: combined independently approved staff/customer startup, actual
restricted database TLS and role/effective permission evidence, operator
tenant/issuer/client/link and managed key/rotation/exchange authorization,
authoritative revocation/recovery and payroll/document evidence retention,
controlled staging and cutover. No production access and no 99% certification.


### Combined independent staff/customer candidate

Both private-mount assemblies can now be selected together by the explicit
combined factory only. Admission refuses a different tenant or reviewed
LoanHub key, identical restricted role or schema names, and reused passwords,
exchange or encryption materials (including canonical encoded key spellings).
The separate original encrypted stores/cookies and existing finance/attendance
release guards remain unchanged. The normal launch path and both independent
alternate factories remain preserved. Invalid combinations are denied before
binding the shared app. Nothing is mounted or activated.

Local: 76 Python cases including normalized secret equality coverage; all
362 original hashes and staged syntax. The existing mandatory customer-mount
case now also rehearses the actual combined factory, no startup connection,
cross-portal cookie denial and fail-closed mixed configuration without app
mutation. The actual async TLS context is exercised via memory-BIO
handshakes for approved CA and hostname, foreign hostname and untrusted
certificate; no socket, database TLS handshake, or upstream service access.
Exact-candidate integrated and full CI required. Operational database
identities/role/ACL, real approval and staging evidence remain mandatory.

### Physical driver TLS and immutable trust candidate

Replaced the previously checked mutable CA inode at the synchronous libpq
boundary with a sealed in-memory CA descriptor. Both staff/customer paths
retain exact mount validation and CA pin per new connection. No unsealed
fallback. The packaged local Python lacks the Linux seal constants and
correctly denies admission to that boundary; the local system Python
verified the real seal and mutation/close assertions. Local total: 77
discovered Python tests, 362 upstream hashes, staged syntax; system Python
seven staff mount cases passed separately. The new mandatory isolated
case starts an entirely separate synthetic PostgreSQL TLS listener only
on existing loopback aliases, retains the primary Unix-socket cluster,
uses no external DNS/network and destroys the fixture. It exercises the
actual configured physical asyncpg/psycopg connections, server TLS status,
restricted login/ACL, shared storage pairing, distinct schemas, synthetic
session/grant restart/revocation and plaintext/wrong-host/wrong-CA/password
denial. Exact-candidate integrated/full CI required, not yet operational
approval. No deployment, production data/DB access, DNS, migration or
finance/registration release.

The first physical-driver candidate `3a9547d7761d932b9f03f1a3a0b9649e6abc5e34`
reached the mandatory CI test, with the 38 existing PostgreSQL cases
passing, but the new cluster failed to start. The nested Unix socket
path on that runner was 113 bytes, above the Linux 107-byte limit.
The follow-up uses the existing 0700 review socket directory with a
distinct socket filename/port and independent data directory, checks
ownership, mode, collisions and path length, and preserves startup-only
diagnostics before any fixture credentials are created. This diagnosis
and correction do not yet establish the physical TLS result; it must
be confirmed by the next exact-head review.

### Packaged runtime physical-TLS admission candidate

The previous host-backed candidate `1f51661b8b1ca8a57e5905e32153f5a900c1fc63`
passed [39 disposable PostgreSQL cases](https://github.com/ithute-stak/LoanHub/actions/runs/52884828850/job/163722226734),
[Flutter/browser/build review](https://github.com/ithute-stak/LoanHub/actions/runs/52884828850/job/163722226038)
and [full LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52884837548).
The required follow-up uses the built gateway image (not the runner's Python),
its default non-root UID, read-only root and private mounts, dropped capabilities,
no-new-privileges and actual seccomp. A fresh disposable official PostgreSQL
container owns its own tmpfs storage and only a loopback listener; the gateway
shares only that no-network namespace. No published ports, host DNS, live data,
credentials or service calls. The exact pinned schema and existing fixture ACL
recipe are reused, with synthetic seed identities and short-lived signed proof.
No owner password/server key is mounted in the gateway. Test sources remain
outside the build context and cleanup destroys the database and generated keys.

The mandatory probe checks real memfd seals and physical driver TLS after
calling the exact fixed-path combined app factory, restricted role/schema,
actual encrypted stores, synthetic tenant denial, durable session/grant
reassembly/revocation, cross-portal denial, wrong hostname/CA/password/pin
and plaintext denial. It also checks the existing financial write guards.
Only the branch-specific review workflow acquires the additional PostgreSQL
base image; it does not publish images, activate the app or alter routing.
Local 77 Python tests and 362 pinned upstream files passed; shared ACL generation
was compared statement-for-statement against the prior 19 statements. Staged
syntax, synthetic cert/mount/SQL creation and review YAML/shell checks passed.
The cloud workspace does not contain Docker/PostgreSQL or Flutter; exact
packaged-runtime and full CI remain required for this new candidate.
Operational tenant/IdP approval, credentials, lifecycle/retention and
authorized payroll/document integration and staging/cutover remain separate.

The first packaged gate at `581083c124052442d799bb4ca0fc5b8d6d4d0951`
[passed in the real built image](https://github.com/ithute-stak/LoanHub/actions/runs/52893707028/job/163751674504):
immutable CA, both actual drivers, exact assembled factory, restricted ACL,
durable grants/sessions, cross-portal and wrong-tenant denial, negative TLS and
the financial guards, with 210 Flutter tests, both release builds, test-only
payroll build, three persistent browser cases and rollback. The separately
hosted persistence job passed 38 cases but the physical TLS fixture stopped
before starting its cluster because the runner's hosts file contained a
malformed record whose first field was not an IP address. The follow-up ignores
invalid address records (never resolves them), preserves all valid addresses
for each alias, and still rejects mixed, non-loopback or widened resolver
answers. Added a pure regression for malformed records and mixed aliases.
This is a fixture robustness correction, not a relaxed TLS boundary. Both
exact-head CI workflows must pass before the combined result is certified.

### Inactive runtime model and cross-process recovery candidate

The packaged TLS gate at `553e383219c91ee419c30594c3f0b2e6a743a247`
passed both [integrated CI](https://github.com/ithute-stak/LoanHub/actions/runs/52895403021)
and [full LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52895410423),
including the repaired 39-case disposable PostgreSQL test. The independent
runtime model now requires an explicit profile, tenant, three image digests,
separate read-only mounts and internal-only networking. In CI the actual
Compose renderer is invoked with a clean environment and synthetic digest
references; no Compose service is started. Validation rejects absent inputs
and twenty-one unsafe mutations; no deployment trigger, public routing or
default entrypoint changes. The packaged gate additionally uses three
sequential independent gateway containers against one disposable TLS
database, a private ephemeral client handoff, CSRF/tenant/portal denial,
revocation and replay denial. A fourth container uses the explicit Uvicorn
command and checks actual loopback HTTP health, disabled writes and stop.
The existing isolated TLS checks remain mandatory. Actual Compose and
container results require exact-head reviewed CI; local YAML validation is
not a Compose or Docker rehearsal.

No operational credentials, real CDAS, production databases or client data
are used. The existing [inactive Caddy configuration](Caddyfile.example)
and rollback exercise are unchanged. Approved tenant/provider/client/link,
managed secrets/key lifecycle and retention, authorized payroll/document
integration and controlled staging/cutover remain release gates.


First candidate `a39b71777b7c06f0545814a7a0335a91aaf14a7f` passed the
[39-case persistence suite](https://github.com/ithute-stak/LoanHub/actions/runs/52901385827/job/163776754736)
and compiled both portals/routing rollback, but the new Compose gate rejected
the runner's normalized network model before the new process rehearsal. The
follow-up validates supported Compose-emitted default fields individually
while still requiring an isolated internal bridge, prohibiting external,
attachable, IPv6, customized IPAM or driver options and reused network names.
Six additional adverse network cases and redacted shape-only diagnostics
were added. Uvicorn shutdown must also have a successful lifecycle log and
no OOM/SIGKILL. The new gate is not certified until exact-head CI passes.


The follow-up `676e4e0feb53765e1b28a8901bbb1b4d9ebeb2b6` passed the
network validator and the disposable database suite, but the real Compose
renderer also materialized the omitted frontend command and all image
entrypoints as service model keys. The gate now permits only null image
defaults, with the exact explicit gateway command still required; non-null
overrides are rejected and tested. No deployment, release configuration,
or authentication boundary is loosened. Exact-head runtime CI remains
required.

### Combined packaged HTTPS and actual HTTP recovery candidate

The exact prior head `af2149a280427337b1b55c39457a1b3cdb435708` passed
both [integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52904220263)
and [full LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52904226293).
The actual Compose renderer and 21 rejection cases, physical packaged TLS,
cross-process session and grant recovery, Uvicorn health and graceful stop,
210 Flutter tests and both builds, 3 persistent browser cases and 39
disposable PostgreSQL cases passed.

The new candidate closes a previously separate synthetic staging boundary:
the two actual built static images, opt-in packaged gateway, disposable
TLS database and Caddy share one verified loopback-only namespace. Exact
reference routing is adapted only for private TLS and local ports; no
DNS/ACME, host exposure or live configuration. The probe uses a distinct
synthetic CA and literal loopback with logical SNI/Host, verifies the
packaged asset hashes and headers, local customer session and guarded
financial paths, wrong CA/hostname, cross-portal and origin/CSRF denial,
gateway outage with both static routes available, restoration of a fresh
process of the same image ID, local HTTP logout/cookie clearing and durable
replay denial after another process replacement. A separate process checks
linked-grant denial and non-revocation of the distinct staff session.
Existing tests remain mandatory. Pure tests exercise route transformation
and fixed-socket behavior; the actual combined chain needs exact-head CI.

Actual provider/tenant/link approval, managed distinct keys and retention,
authorized government payroll/document integration and controlled staging
sign-off/cutover remain external prerequisites. Do not infer production
readiness or enable financial or registration writes from synthetic results.


### Explicit read-only storage admission at opt-in startup

The prior candidate `441c53b3f3ba9387e95bddc04a2ede8b10a0225e`
passed the [combined packaged review](https://github.com/ithute-stak/LoanHub/actions/runs/52908049731/job/163798526684),
including actual routed TLS, outage, replacement, local logout/cookie
clearing and another replacement denying replay; 210 Flutter tests, 3
persistent browser cases and the [39-case persistence job](https://github.com/ithute-stak/LoanHub/actions/runs/52908049731/job/163798527047)
passed. [Full LoanHub exact-head CI](https://github.com/ithute-stak/LoanHub/actions/runs/52908056527) also succeeded.

The latest candidate adds an explicit storage-admitted combined startup
factory, not a change to the disabled image default or earlier factories.
It requires the actual reviewed customer pool's catalog structure and
effective role rights, paired synchronous/async storage, and actual
independent staff role and schema. The inactive Compose model pins this
factory and Uvicorn's required lifespan; only the explicit startup runs
the read-only catalog/temporary pairing checks, before serving health or
authenticated routes. Failures are redacted and prevent startup. CI uses
only disposable TLS PostgreSQL, actual missing customer/staff schemas,
an underprivileged synthetic role and incorrect synthetic password;
no production DDL or credentials. Successful startup must show the
admission marker and pass the real private HTTPS gate across replacement.
No external provider/tenant/link approval, managed retention, authorized
government payroll/document integration, operational staging or cutover
is inferred. This candidate requires fresh exact-head CI.

### Ordinary compiled staff-workspace acceptance candidate

Exact prior head `ebbba343c007a1680d625e4bfdd95c64a386f5ee` passed
[integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52909514497)
and [full LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52909520332):
210 Flutter tests, 39 disposable PostgreSQL cases, three compiled persistent
browser cases, both release builds and the combined read-only storage admission,
private TLS, outage and recovery rehearsal.

The browser coverage previously authenticated only the borrower application and
the synthetic payroll dialog, not the ordinary employee workspace. This
candidate adds a mandatory fourth compiled browser case plus a corresponding
persistent ASGI regression. A signed synthetic employee from the wrong company
is denied; a verified assigned-branch employee restores the ordinary compiled
company shell, reads a minimal directory, receives a deliberately inconsistent
synthetic provider response on search, sees no stale or foreign record, and
successfully retries. A fresh navigation clears the previous search. The
existing-identity decision opens the authorized directory without carrying an
identity number in a URL or exposing a registration write. Rendered logout
revokes the persistent session, and reuse of the old fixture cookie is denied.
The provider is strictly mocked, with only the expected synthetic branch,
employer, directory and identity-read requests allowed. Browser/API and
database credentials remain disposable and all external access remains disabled.

Local actual-route/fixture sanity passed using the original volatile test
session store, with socket connections prohibited. This is explicitly not
PostgreSQL or compiled browser certification: this execution environment has
neither Flutter nor PostgreSQL drivers/server. The new persistent and compiled
workflow cases remain pending exact-head CI. No production activation, data
modification, real payroll or database migration is authorized.

The [exact-head integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52947997336)
at `4fe71f81aa25175517f70f24afce2bb6352cece0` passed both jobs.
The [persistent review](https://github.com/ithute-stak/LoanHub/actions/runs/52947997336/job/163930310563)
reported 40 passing PostgreSQL cases, ten warnings and no skips.
The [compiled review](https://github.com/ithute-stak/LoanHub/actions/runs/52947997336/job/163930310267)
reported 210 Flutter tests, 150 analyzer infos without warnings or errors,
both release builds and all four compiled persistent-browser cases including
the ordinary employee directory/identity workflow. [Full LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52948004151) also passed at that exact head.

### Staff display lifetime and private route disposal candidate

The ordinary staff shell could retain a private directory or open review even
after its server-side session had expired while the employee was idle. The
existing server checks prevented subsequent unauthorized reads, but that alone
did not remove already-rendered details. The staged employee session endpoint
now returns only a positive bounded `expires_in` after verifying the signed
credential and re-resolving the unchanged persistent session. It is limited by
both the signed access expiry and the stored session expiry (at most 600
seconds). The app rejects missing, malformed, overlong or already-spent
leases, conservatively subtracts verification time, and schedules dismissal
of its private workspace and child routes. Resume checks also enforce the
elapsed bound if the browser suspended the timer. Existing login, branch and
role verification, cookie scope, revocation and read-only release flags are
unchanged; this is not an extension of the server session or a substitute for
per-request authorization. It does not provide instant remote revocation of
already-rendered views before the lease ends.

Isolated local actual-route checks passed for both expiry limits and denial
of an expired signed access token using the original volatile fixture store,
mocked provider and prohibited external socket connections. New strict
parser and private-directory expiry widget tests and extended real
PostgreSQL coverage require exact-head CI; no Flutter SDK or PostgreSQL
server is present in this local execution environment. The normal app remains
inert until explicit approved operational setup.

The same staff browser case is extended to the actual rendered sign-in form:
the provider mock refuses one synthetic authenticator code, accepts a second,
and the real persistent store issues a fresh session only after verified
membership. The normal UI revalidates that session, restores the employee
workspace and signs it out. Local actual-route fixture sanity also passed with the volatile store and blocked sockets. This does not prove an operational MFA service,
and no real credentials or outbound provider access are used.

The candidate `ddb86f7ea4b53ca18dcc1f6b5e27ec85aa6ad136` passed the
[40-case real PostgreSQL job](https://github.com/ithute-stak/LoanHub/actions/runs/52949530505/job/163935429683)
including both lifetime caps and the synthetic accepted/rejected staff login
contract (ten warnings, no skips). The [Flutter job](https://github.com/ithute-stak/LoanHub/actions/runs/52949530505/job/163935430020)
reported 211 passing widgets and one failed expiry widget test before
compilation: the test tapped a Home action under the bottom navigation, so
the private directory had never opened. The strict lifetime parser test passed.
The correction follows the visible directory navigation already demonstrated
in the ordinary compiled staff review, demands a hittable control and asserts
the directory and fixture row rendered before simulating expiry. No assertion
or security control was removed. The corrected candidate requires fresh
analysis, widget tests, builds, actual Chromium, persistence and full CI.

### Full borrower sign-in via a synthetic browser authorization screen — candidate

The prior exact revision `f9848d997f59634384d81d0db628918aa514d37c`
passed [integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52951324288)
and [full LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52951332593).
The [Flutter log](https://github.com/ithute-stak/LoanHub/actions/runs/52951324288/job/163941432503)
records 212 widget tests, both web compilations, 150 informational analyzer
findings (no warnings/errors), the four mandatory real persistent browser
cases including normal staff login with synthetic MFA retry, packaged TLS
and private routing/rollback. The [database job](https://github.com/ithute-stak/LoanHub/actions/runs/52951324288/job/163941432196)
records 40 PostgreSQL cases, 10 warnings, no skips.

The next candidate closes the previously unexercised *front-channel* part of
borrower sign-in: the compiled app's actual button, a separate synthetic
authorization origin, rejected foreign account, retry using an existing
linked synthetic account, top-level callback, state/secure cookie behavior,
cent-precise read-only portfolio and schedule, fresh navigation, and logout.
No cookie is seeded for this scenario. The existing injected-cookie and
durable revocation browser scenarios remain mandatory. The new fixture uses
one-use synthetic choices/codes with PKCE verification at the mock backchannel,
not a live identity service. The real gateway and persistent link/session/grant
stores still handle the callback. The private TLS browser harness maps both
logical hosts exclusively to loopback inside the same no-egress namespace;
each is dispatched to its own host-specific app. The fixture exists solely
in the review workspace and cannot be in the staged runtime image.

Local: three isolated ASGI fixture contract tests pass; exact upstream
manifest, staged application syntax and browser runner syntax pass. The
new compiled browser scenario and full CI require reviewed CI results before
claiming acceptance. No operational IdP, tenant, key, payroll, real account
link, staging, domain or financial release gate is approved by this rehearsal.

The exact-head [integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52956347103)
on `c34b794ee63664794c1c5866d5b59abe453672c9` passed both jobs. The
[compiled log](https://github.com/ithute-stak/LoanHub/actions/runs/52956347103/job/163958189216)
confirms 212 Flutter tests, 150 informational analyzer findings (no analyzer
warnings/errors), all web builds, packaged TLS, offline routing/rollback,
and four persistent browser cases including the new real rendered cross-origin
borrower sign-in journey. The [database log](https://github.com/ithute-stak/LoanHub/actions/runs/52956347103/job/163958189477)
records 40 PostgreSQL cases, ten warnings, no skips. [Full LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52956353943) also passed at this exact head. The browser uses simulated
authorization and provider responses; it does not certify an operational IdP.

### Staff shared-browser session replacement and manual affordability candidate

Previously, an already-rendered staff directory and a manually prepared
budget could remain visible within the old display lease after the browser's
shared session changed. The staged UI now binds accepted staff display
snapshots to the opening session's readable CSRF proof, rejects a proof that
changed while session verification was in flight, watches the proof while a
private route is displayed, and checks it on resume. It clears that tab and
its child routes on change without making a logout request for the replacement
account. Sign-out itself also rechecks the opening proof so a stale user action
before the next timer tick does not revoke the replacement session. Server per-request authorization and the bounded display lease remain
mandatory. This mechanism is a local privacy safeguard, not a new bearer token
or a substitute for server revocation.

Manual and matched-payroll budget dialogs now retain an immutable registration
scope and opening proof, reject invalidated or stale results, clear values
and messages on observed scope loss, and cannot silently rebind to a new
borrower or staff session. The manual review remains advisory; no manual
government fallback, policy changes, registration submission, customer writes
or financial actions. Added gateway, shell and full manual registration widget
regressions for active and idle session replacement and retained debt declarations,
including the exact 0.10 + 0.20 cent sum. The compiled ordinary staff browser
case now also replaces the synthetic cookie pair while the directory is idle,
demands local clearing without an extra API request, then restores the original
synthetic pair to finish the existing durable logout checks. The pinned
originals (362 source hashes), application staging and browser script syntax
were checked locally; the new Flutter/Chromium acceptance requires exact-head
CI. This does not claim immediate remote revocation without observing a local
cookie change or display expiry, nor operational staging approval.

The candidate `f84843976664a0dc3adc8a5c6073e802d930ff00` passed the
[40-case persistence job](https://github.com/ithute-stak/LoanHub/actions/runs/52958476420/job/163965202938)
(ten warnings, no skips). The [SDK job](https://github.com/ithute-stak/LoanHub/actions/runs/52958476420/job/163965203234)
ran 216 Flutter tests: 215 passed, including the new exact-cent manual
registration workflow, stale sign-out and in-flight proof replacement cases.
One new idle directory regression failed because the real gateway exposed
a responsive dashboard card whose fixed desktop row height overflowed by
two pixels. Correct the staged action-grid row space in both desktop and
narrow layouts rather than suppressing the render error, changing viewport,
or skipping the session-clearing assertion. Original source remains pinned;
new exact-head SDK, compiled-browser and full PR checks are required.

The corrected exact head `e4a070b6845ec35d360da17b8543fa86eb71c097`
passed [integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52959239419)
and [full PR CI](https://github.com/ithute-stak/LoanHub/actions/runs/52959245431).
The SDK ran 216 Flutter tests; 152 analyzer informational items, no analyzer
warnings/errors, seven existing widget tap warnings and three wasm dry-run
warnings. Both portal builds, synthetic payroll entry point and four
persistent browser journeys passed. PostgreSQL ran 40 cases, ten warnings,
no skips. These synthetic reviews do not satisfy operational release gates.

### Borrower shared-browser display candidate

The staged borrower display previously held a verified portfolio across a
browser session replacement until its lease expired. A late refresh or
return from a private agreement route could also reopen a changed session.
The local display now binds the accepted response to the matching
script-visible CSRF proof, checks it during display and request, checks
again on lifecycle resume and private actions, closes private routes on
expiry or observed scope change, and ignores late responses. A refresh
cannot extend the prior display after that lease expires. A stale sign-out
does not issue an operation for the new session. The gateway continues
authenticating each request with the HttpOnly cookie; the non-HttpOnly proof
is not an authentication credential. No credential is persisted by the UI.
The staged app's activation, origination, signature/document delivery and
financial-action release restrictions remain unchanged.

Eight new synthetic Flutter regression cases cover wrong/missing proof,
initial and refresh races, shorter lease expiry during refresh, stale
refresh and sign-out, agreement-route clearing and ordinary same-scope
refresh/logout. The compiled persistent borrower browser scenario now
also replaces the synthetic cookie pair while the schedule is visible and
requires clearing that view without another request; then it repeats
the existing authenticated logout and revoked-cookie denial.
Local checks: 362 original source hashes, fresh overlay staging,
byte-for-byte comparison of four affected staged files, and Node browser
runner syntax passed. Flutter SDK is unavailable in this workspace:
these new widgets, builds, browser journeys and full regressions still
require exact-head reviewed CI. The mechanism cannot guarantee instant
remote revocation without a locally observed proof change or lease expiry.
No real tenants, providers, credentials, records, or environments were
accessed; no new operational acceptance evidence is claimed.

The borrower candidate `f6ac2ca1e960e010b2094fe537c3f95b82f488a5`
passed [both integrated jobs](https://github.com/ithute-stak/LoanHub/actions/runs/52964143554):
[SDK/browser](https://github.com/ithute-stak/LoanHub/actions/runs/52964143554/job/163983977415)
224 widgets passed (eight new), 152 analyzer infos, no warnings/errors;
seven existing widget tap warnings and three wasm dry-run notices.
Both normal portal and test-only payroll bundles compiled. The standalone
and persistent synthetic private-browser borrower schedule cleared when
the cookie pair changed, without an extra request; four persistent browser
journeys passed including the original login, denial, payroll and logout
cases. [PostgreSQL](https://github.com/ithute-stak/LoanHub/actions/runs/52964143554/job/163983977056)
40 passed, ten warnings, no skips. Full LoanHub CI on the prior candidate
was still in progress when the follow-up was prepared. The exact follow-up
revision needs its own complete acceptance.

### Integrated lending workspace read isolation and regression coverage

The imported staff lending frame's existing read-only KYC action already
dismissed a stale result, but other read-only loan/document metadata actions
could finish after a dialog was closed or a different client opened. The
staged integrated frame now checks its opening proof and dialog/view
generation before and after the request, body decode and download decision;
it discards late errors as well as responses, clears records on observed
proof loss (including focus and visibility changes), and cannot silently
reload into a replacement account after local invalidation. The ordinary
upstream source is still pinned, and no lending/document delivery or money
operation becomes authorized by this display safeguard.

Local fresh-stage test evidence: **18/18 Node DOM contract cases** (13 new)
cover same-scope client loans/document metadata, close/switch/session races,
late JSON/transport, proof loss and duplicate treatment, and no rebind.
**17/17 static contracts**, including the contained **19 customer** and
**8 staff** synthetic ASGI cases, passed. Two pre-existing static
assertions were stale after the earlier approved real synthetic OIDC
journey and immutable budget snapshot: they now require the exact two-host
loopback-only resolver with catch-all rejection, and both complete
unfiltered immutable debt lists plus change invalidation. None of the
original security assertions was removed; the original explicit document
availability return guard remains. A first direct invocation using
`node --test` treated the fixture as another test file; the supported
`node portal.test.cjs <staged-fixture>` command passed. No actual provider
or record access occurred.

The existing branch-only integrated review now includes those previously
omitted static and DOM contracts inside its existing no-egress test
namespace. The only additional test dependency is PyYAML (already used by
the static contract); no trigger, permission, release, workflow jobs or
deployment changes. Local YAML equivalence verified. Fresh exact-head CI
must confirm the expanded gate and all existing SDK/persistence/browser
acceptance. All operational approval requirements remain open.

The lending isolation candidate `5bf52d764fc4d8d1a844c429086b69f2e066c314`
passed [integrated review](https://github.com/ithute-stak/LoanHub/actions/runs/52965271249)
and [full LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52965276883).
[SDK and browser](https://github.com/ithute-stak/LoanHub/actions/runs/52965271249/job/163987709894):
224 Flutter tests, 152 analyzer infos with zero analyzer warnings/errors,
seven existing tap warnings, three wasm dry-run notices, compiled portals
and payroll, packaged routing/TLS and all four persistent browser cases.
[Expanded persistence/contract job](https://github.com/ithute-stak/LoanHub/actions/runs/52965271249/job/163987710310):
53 top-level Python contract tests (including the formerly omitted 17),
18 Node cases without skips, nested 19 customer/8 staff ASGI cases and 40
PostgreSQL cases (ten warnings/no skips), plus existing exact-handler
payroll/registration/grant checks. An additional 33 pure synthetic
binding/bootstrap/admission/routed TLS cases passed locally with a cleared
environment, temporary home, network-denying Python audit hook and zero
network attempts. No operational gate was satisfied by those tests.

### Actual browser rehearsal of the integrated lending frame — test candidate

The 18 Node DOM tests verify the frame's isolation logic, but a real native
dialog, iframe host navigation and asynchronous browser transport merit
their own acceptance. The existing standalone private-TLS browser review
now also serves the actual staged lending frame HTML/CSS/JS assets under
the existing no-egress fixture. The host exercises its normal menu event,
read-only loan and document metadata, a delayed response after closing
and switching borrower, observed cookie replacement clearing the private
DOM, and no implicit reload into a different session. The fixture accepts
only those synthetic read operations; no real document file, transaction
or operational identity is involved. This is a test-only mocked BFF,
not a replacement for the separately retained actual persistent gateway
browser journeys, and not staging or human acceptance. The helper and
fixture contract are excluded from the staged runtime.

Local Node syntax, exact source asset response, strict synthetic read
allowlist, synthetic cookie denial, delayed response and fresh staged
overlay contract (19 customer + 18 DOM tests plus fixture contract)
passed. Chromium acceptance must be demonstrated by the existing reviewed
CI; no local no-egress network namespace was available. No release
guard, CI trigger, permission, operational configuration or original file
was changed.

The candidate `bca2713574c6649096292de6d1461d4647806359` failed the newly
mandatory static-contract gate: grouping the old picker invocation with
the new fixture in a standalone-only block no longer matched the existing
explicit picker guard assertion. [Failed job](https://github.com/ithute-stak/LoanHub/actions/runs/52966803994/job/163992785562)
ran 53 top-level cases with one failure. Restore the original
`if (!persistent) await pickerReview(pageSocket);` line verbatim and
independently guard the new fixture with the same condition. No assertion
or picker check is weakened or removed. The complete 17 static contracts
now pass locally, including the 19 customer, 8 staff, 18 DOM and new
fixture checks. Fresh exact-head CI is required; do not count the failed
candidate as accepted.

The corrected `d8e2cff877bb6c557f89a3f43b00474993f7854d` passed [the
expanded persistence/contract job](https://github.com/ithute-stak/LoanHub/actions/runs/52967230501/job/163994335353):
53 top-level contracts, 18 Node cases (no skips), 40 PostgreSQL tests
(ten warnings), and retained exact-handler reviews. Its [SDK/browser
job](https://github.com/ithute-stak/LoanHub/actions/runs/52967230501/job/163994335844)
compiled both portals, passed 224 Flutter tests and reached the actual
native frame's delayed document review. It timed out waiting for a
`Network.loadingFinished` event after the response was released; the
fixture logged exactly the five expected calls, no unexpected requests and
no renderer errors. The response body can be dropped after the frame's
scope check. Do not count the actual frame rehearsal as passing.

Follow-up test-only instrumentation observes the real iframe fetch promise
without changing the request, replacing the returned native promise,
forcing a body read, or altering application code. The test asserts exactly
one delayed request before the borrower switch and an actual HTTP 200
settlement after release before checking the next client's dialog and
idle proof replacement. A local fixture test checks request/return
identity, delivery observation, and rejected promises; all 17 local static
contracts (including imported 19 customer and 8 staff synthetic cases),
18 DOM cases and 362-file manifest verification passed. Full compiled
Chromium review is again mandatory; no local no-egress browser environment
was available. No existing check, release guard or deployment trigger
changed.

## 31 December — actual lending workspace through persisted staff identity

The preceding exact draft head `19d30192e0d5d09dc4d854afea5e69ba1b3f6643`
passed [integrated CI](https://github.com/ithute-stak/LoanHub/actions/runs/52968294993)
and [LoanHub CI](https://github.com/ithute-stak/LoanHub/actions/runs/52968301627).
The SDK job independently confirmed actual staged native iframe read-only
metadata, close/switch dismissal, idle proof replacement and no rebind
against the standalone mock BFF. 224 widgets, 152 informational analyzer
findings with no errors/warnings, 18 DOM cases, 53 top-level contracts,
40 PostgreSQL cases (ten warnings, no skips), four existing persistent
browser scenarios and packaged routing/rollback passed. This closes the
prior pending standalone native-frame acceptance, not the separate real
gateway or operational acceptance.

The next package joins the ordinary compiled Flutter host (its actual
Loan management / Loan clients controls) to the actual staged staff
lending router over the existing loopback TLS/PG harness. It uses a
strictly synthetic GET-only upstream transport and restricted persistent
staff credentials generated inside the test, with a scoped two-client
directory, KYC status, exact-cent active schedule excluding superseded
instalments, document metadata, simultaneous pending-read switch, foreign
branch response denial and fresh retry, idle cookie replacement and
durable logout/replay. The fixture is excluded from the packaged runtime.
No document content is downloaded, no new client or transaction is made,
and the existing four browser cases are retained. A separate mandatory
non-browser execution runs the same gateway/provider boundary, wrong
borrower/profile denial and actual persisted revocation immediately before
a late metadata response is released. Five browser cases and at least 41
PG cases are now mandatory, not optional/skipped.

A new local synthetic regression exposed an existing read-mode
inconsistency: the cashier-capable branch-manager cash preview reached the
mock provider using a POST despite the independent read-only release (the
fixture rejected it; no external request was made). The staged overlay now
requires cash mode for preview as well as repayment and applies a final
GET-only guard at the lending desk's provider boundary in read mode. This
does not alter normal read APIs or the separate scoped advisory budget
and identity handlers; neither the pinned source nor the other lending
modes are modified. The focused three new ASGI cases passed after the fix
(correct projection, wrong scope/borrower/profile denial, and no outbound
non-read methods); the existing eight staff ASGI cases, 19 customer
ASGI cases, 18 DOM cases, full 17 static contracts and 362-file manifest
passed with a temporary home, clean environment and no-external-network
Python audit hook. Local source syntax/Node observer tests passed. No
local Flutter SDK or PostgreSQL runtime was available; fresh exact-head
CI must certify the actual combined browser/PG package before it is
credited. A green mock or code-only gate does not approve provider access.

### Before/after acceptance ledger (unchanged engineering and release gates)

The existing checklist is gate-based rather than percentage-weighted.
The prior 96% development / 83% release values were estimates, not an
authorized numerical scoring rubric. Do not invent points or weight a
synthetic success as operational approval. Record explicit gate movement:

| Existing engineering acceptance item | Before this run | Candidate evidence |
| --- | --- | --- |
| Native staged frame isolation, standalone | Awaiting exact Chromium retry | PASS, exact `19d30192` SDK job |
| Integrated staff lending path, persistent | Open (standalone/mock BFF only) | Implemented actual joined workflow; pending SDK/PG CI |
| Read-only lending boundary | Existing transaction guards; untested cash preview | Reproduced mock-only failure, fixed with explicit cash+outbound guards; local scoped regression PASS, CI pending |
| Full exact-head release review | PASS at `19d30192` | New candidate requires its own green review |
| All six operator/human acceptance gates | Open | Unchanged, no real operational evidence |

External inputs remain exactly the six approvals in [OPERATOR_HANDOFF.md](OPERATOR_HANDOFF.md):
existing tenant/branch/link scope, identity provider/client callback/trust
and grant lifecycle, managed database/credential/retention/recovery,
authorized government payroll/document audit/storage and affordability
policy with consent, separate controlled staging authorization and
evidence, and signed release/cutover/rollback/monitoring decision. None is
part of the automation's authorized synthetic scope.

### Actual LoanHub loan-list compatibility and exact-cent projection

A separate independently testable acceptance gap remained: the compiled staff
lending rehearsal used a purpose-built mock provider, not the exact LoanHub
loan-list response model. The contract harness now executes the reviewed main
source's actual `list_loans` GET handler and `LoanRead`,
`RepaymentInstallmentRead` and renewal schema/enums inside FastAPI. Only synthetic
identity and in-memory query collaborators are substituted. No actual DB,
external network, documents or provider credentials are used.

The real serializer confirmed the active branch and borrower projection,
exact monetary strings, both forms of superseded instalment exclusion, and
normalization of a settled facility's old overdue flag. The new negative
case initially failed when a repeated provider row was accepted. Staged
read-mode views now reject duplicate loan/instalment IDs and non-cent,
non-finite or out-of-range displayed money instead of silently rounding.
Existing loan modes are unchanged; no interest formula, payment, balance,
eligibility rule or DB record is recalculated or altered.

Local evidence: 9/9 exact-source registration/KYC/document/loan cases
(previously 7), after reproducing the duplicate-response failure against the
previous overlay. Both new cases passed, with synthetic wrong branch,
wrong borrower and wrong tenant rows excluded by the actual route. The 17
static contracts, nested 19 customer and 11 staff ASGI cases, 18 DOM cases
and 362 source hashes passed in the clean offline test environment. The
first static invocation used the wrong import path and selected unstaged
modules; the corrected isolated invocation passed. Fresh exact-head CI
must confirm the entire joined application review.

| Additional engineering acceptance item | Before | Candidate |
| --- | --- | --- |
| Staff loan-list real handler/DTO compatibility | Mock provider only | Exact handler/scoped cent projection PASS locally |
| Duplicate or invalid-cent schedule/loan response | Reproduced failure | Corrected and PASS locally |
| Operational acceptance | 0 of 6 authorized gates | No change |

First joined browser candidate `669dadc4effa631aa90bc79bc31ad3f916cf9709`:
[database/contract job](https://github.com/ithute-stak/LoanHub/actions/runs/52972451372/job/164011486398)
passed 41 PostgreSQL cases (10 warnings, no skips), 53 main contracts,
18 DOM and 19 customer/11 staff nested cases. The
[SDK/browser job](https://github.com/ithute-stak/LoanHub/actions/runs/52972451372/job/164011485970)
passed 224 widgets, both portal builds, packaged rollback/TLS, standalone frame
and the four earlier combined browser scenarios. The new joined browser
scenario completed its KYC, loan, document, switch, scope denial/retry and
idle replacement checks, but timed out on the final reopened Home label
because the app correctly restored the remembered Loans tab. The log shows
the fresh dashboard frame and Sign out control, with no renderer errors or
unexpected outbound paths. The revised test explicitly confirms the
restored authenticated lending frame and signs out from it, then verifies
revoked-cookie replay. No assertion about scope, stale data, release guards
or persistent sign-out was relaxed. Node syntax and native observer unit
tests pass; all five joined cases still require fresh CI.
