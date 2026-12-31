# Batlokoa client integration

The original [Batlokoa source](https://github.com/ithute-stak/batlokoa/tree/b7dfcb04971436aae7843f99b30ef776adce3622) is pinned to commit `b7dfcb04971436aae7843f99b30ef776adce3622`. The imported Git tree is `de43640fa7e89114ff591bb4c8809beee04cf71d`. The snapshot contains all 362 tracked files, including the Flutter web runner, branding, staff lending UI, Python gateway, tests, deployment references and five workflow files. Upstream has no Android or iOS runner directories at this revision.

Run `python -B loanhub/verify_import.py` from `clients-app/batlokoa` to check the original bytes. Keep LoanHub additions in this subdirectory. The nested upstream workflows are inert. Never promote them to the repository workflow directory. Historical deployment notes and Compose overlays are reference material only. Do not run the upstream deployment, migration, live smoke or money movement scripts.

This draft has no live binding. The existing Batlokoa tenant UUID must come from trusted server configuration. The domain alone cannot authorize a session. No company or customer account should be created during setup. Keep production traffic on its existing route.

## Entry points and scope

The independent build uses `lib/company_web.dart` at the root and `lib/borrower_web.dart` at `/borrower/`. The demo in `lib/main.dart` remains available only as source. The routing example sends API requests to the same-origin gateway. The staged gateway redirects a successful login to `/borrower/` and sends failed logins back there through the help link. The employee lending workspace retains its same-origin frame policy. The company build carries the six existing attendance and owner-workspace UI flags from Batlokoa's pinned production build, in addition to the read-only lending workspace. The staff image uses the original attendance review Nginx template (same-origin geolocation only); the borrower image uses the original restrictive template (no geolocation). Camera and microphone remain disabled for both. This does not enable an attendance API, prompt for location, turn on login-location or ongoing monitoring flags, or supply credentials. Normal browser permission and existing staff authorization gates still apply.

Run the gateway from the staged build, which includes the portal overlay. Use `loanhub.gateway:create_app` as a Uvicorn factory. A trusted operator must supply `LOANHUB_BATLOKOA_COMPANY_ID` from the existing company record. Never infer it from a URL, name, browser header or submitted form. The staff, attendance and any supplied borrower portal company settings must agree with this value. The OIDC login and session resolver must share the same store and use the exact callback at `/api/v1/auth/callback`. Initialise the gateway once per process. A second binding is rejected. Staff authentication retains the upstream pilot controls and verification key; independent read-only persistent staff assembly is a separate explicit option (see below). Enabled lending must use read mode with the required persistent sessions. The factory rejects cash, origination and full lending modes. Customer access requires separate startup injection of the verified OIDC auth configuration, public key and a session-bound borrower credential source via the `session_token_for` argument. The integrated gateway no longer accepts a tenant/borrower-only token callback. The gateway rejects an injected activation provisioner at startup because that service can create account links and use a separate grant path. The original activation implementation is preserved but must not be enabled on this review gateway. The review stack deliberately does not supply these credentials. No login is approved by a successful health check.

The staff client directory, registration branch and employer lookups, national ID check, readiness and preflight use the original authenticated staff gateway. Final registration remains blocked by the upstream release guard. All five staged registration advisory reads (branch and employer directories, readiness, national-ID check and preflight) re-resolve the original staff session before releasing results. Logout, session replacement or expiry returns an unauthenticated response; a temporary staff-verification or session-store outage returns unavailable without revoking the session. In the embedded lending workspace, authorised lenders can open **Clients → active client → KYC status**. The existing gateway command checks staff, tenant, branch and account before reading LoanHub. The view shows identity, address and phone checks plus review and expiry dates when supplied. Closing the client, selecting a different one or changing session discards pending results. Verification, activation and money movement remain unavailable. Borrowers can view agreement references, versions and signature status. The LoanHub agreement-document review endpoint records delivery in its audit log, so the independent read-only gateway explicitly disables that POST, as well as applications and signing. The Flutter review page uses the server's capability flag to show agreement details and branch-contact guidance without offering PDF delivery. This limitation applies only to the staged integration, not the original Batlokoa app; future audited agreement delivery needs separate approval. The borrower sign-in error page links back to `/borrower/`. Registration affordability preview has a separate read-only adapter. The review build applies an overlay to the Flutter registration form in a temporary directory. The manual-income dialog is restricted to non-government employment and a checked new identity in the selected branch; the government path requires a matched payroll envelope. It sums entered instalments in cents, rejects retained debt entries when the existing-loan declaration is cleared, and clears its preview on edit or close. The server remains authoritative. Government registration still requires a separate reviewed payroll flow. Do not substitute manual income for that flow. Do not infer that a registration, KYC approval or loan was submitted. No new money movement paths are enabled.

## Offline checks and future staging

1. In a clean checkout with reviewed dependencies available, run `python -B loanhub/verify_import.py`, `python -B -m unittest discover -s loanhub -p 'test_*.py'` and `sh -n loanhub/build.sh`. The tests use Git, Node.js 22 or newer, FastAPI, Pydantic 2, PyYAML, HTTPX, PyJWT and cryptography. The temporary build test runs the staged lending script against a synthetic DOM with intercepted requests. The adapter tests verify staff directory and scoped loan reads. The staged customer route tests use Python 3.11 or newer, synthetic signed tokens, in-memory login transactions and mock HTTP transports. They cover callback routing, rejected credentials, tenant isolation, loan schedules, activation and write denial, and logout. Customer portfolio reads revalidate the same authenticated session after remote credential checks (before making the LoanHub portfolio request) and again after the upstream response. The tests cover expiry, revocation and changed borrower, tenant or central session at both boundaries, and verify that disabled agreement delivery sends no upstream request while agreement metadata remains visible. The staff client directory and read-mode lending workspace also re-resolve the authenticated login after upstream results, including KYC and attachment downloads. The staged staff read tests use signed synthetic employee credentials and a mock session configuration, and check expiry, revocation, replaced credentials, changed login event and temporary storage failure. A storage outage returns unavailable without revoking the session. These local tests do not certify the real persistent staff store; the isolated PostgreSQL CI job does. The session module imports the pool type only for type checking. The gateway image still requires both PostgreSQL drivers. The local in-memory tests do not exercise the persistent store, full staff startup or a real identity provider. Test keys and identities exist in memory only.
2. In an isolated runner with the gateway development dependencies, run the upstream gateway tests against synthetic fixtures. Keep external network access disabled. Verify signed staff membership, branch constraints, borrower account linkage, expired sessions, denied writes and cross-company denials before enabling any service.
3. The optional `sh loanhub/build.sh` requires a pre-cached Flutter toolchain, a local Docker engine with Python 3.12 slim and Nginx stable Alpine images, and an absolute `BATLOKOA_WHEELS` path containing reviewed Python wheels for the target platform. It stages only manifest-listed upstream inputs and explicit overlays, and bundles Flutter web resources locally. Before packaging either image, the build checks that each portal has the correct base path, its own JavaScript bundle, a same-origin bootstrap and the original logo. It rejects missing files and symbolic links. The temporary pages describe staff and borrower services separately and omit the demo wallet text. To repeat the checks against real outputs, run `python3 -B -m loanhub.web_build /path/to/build` from the app directory with both the `company` and `borrower` outputs present. Source checks alone cannot certify compiled bundles. The build uses `loanhub/package_review.sh` for the same independent local review images as the branch-only CI. It creates local review images only. It never pushes or launches them. Use an isolated runner with outbound access blocked. Validate both Flutter bundles, borrower asset paths, CSP and unauthenticated redirects.
4. Validate `loanhub/compose.review.yaml` with a synthetic `REVIEW_SYNTHETIC_COMPANY_ID`. Its profile is opt-in with no host ports or external network. Syntax-check the Caddy example in isolation without starting Caddy or requesting certificates. Do not attach the stack to a shared network or install this example.
5. Before any separately approved cutover, record the currently active upstreams, immutable image digests and previous route configuration. Verify staff login, customer callback, logout, tenant rejection, unavailable payments and loan totals against a synthetic staging baseline. On failure keep traffic on the existing service. If a later approved cutover needs rollback, restore the saved route and image versions and verify the same checks. No database restore or DNS change is part of this draft.

## Affordability contract

Only a verified staff deployment with lending mode `read` mounts `POST /api/v1/staff/clients/registration-budget`. The browser must use the existing same-origin session, double-submit CSRF protection, an assigned branch UUID, whole dependants and decimal strings for all amounts. Provide either net income or a matched payroll envelope with a short-lived gateway scope seal. The latter is denied unless the synthetic payroll review service is explicitly installed. The adapter rejects unbalanced gross, deductions and take-home totals and checks the receipt's public expiry before and after the estimate. LoanHub remains responsible for authenticating the receipt, signature and policy. The adapter forwards no browser-selected company, staff role or bearer token. It calls only `/api/v1/company-clients/registration-budget`, checks the reported payments, disposable income and remaining amount to the cent, and returns a restricted no-store summary. A zero limit can accompany a negative remaining amount. LoanHub alone determines the limit. The gateway checks the same staff login, including its session event ID, before sending financial inputs and again before releasing the result. Session replacement returns unauthenticated; a temporary verification or session-store outage returns unavailable without exposing any estimate. The Flutter dialog checks for a changed session before sending amounts and before displaying an estimate. The preview cannot issue loans or save a registration.

Run `python -B -m unittest discover -s loanhub -p 'test_*.py'` with FastAPI, Pydantic 2 and the packages listed above. These synthetic tests verify the request and response contract with an in-memory upstream. They do not certify credentials, actual payroll, registration approval or deployment readiness.

The Flutter overlay and its widget test live outside the original source tree. Run the independent build in a disposable working directory with Git, Flutter and Python installed. The build applies both registration and portal patches only to a temporary copy. For a review that cannot reach the authenticated read gateway, the dialog reports that the estimate is unavailable. It does not fall back to a demo amount. The integrated SDK-equipped runner passed these checks on commit `5a7e4536b05fbefc91e5f3b0b72bb5970702ad9f`; rerun for later revisions.

## Integrated compile evidence

See [READINESS.md](READINESS.md) for the blocking gates and actual test evidence. The
branch-only Batlokoa integrated Flutter review workflow shares
`loanhub/compile_web.sh` with the offline packaging script. It prepares dependencies
in a manifest-staged disposable directory, then runs analyzer, widget tests and both
portal builds in an isolated network namespace. The compiled assets are verified
without activating or publishing anything. Flutter 3.50.4 is pinned to the version
used by the original source CI; a green original-repository run is not proof that
the integration overlay compiles.

## Persistent authentication certification

The integration overlay now returns a no-store temporary failure when customer or
staff session storage is unavailable, without claiming logout or clearing a
still-active cookie. Customer session status and logout reject a cookie scoped
to another company. Staff session status re-resolves the original stored login
after upstream identity verification.

The dedicated branch-only persistence job uses `loanhub/persistence_stage.py` to
stage only manifest-verified source fixtures in a disposable directory. After
installing reviewed development dependencies, it enters a network namespace and
runs `run_persistence_review.sh`. The script creates its own short-lived PostgreSQL
cluster, with a private Unix socket, no TCP listener, random synthetic identities
and test-only schema changes. It applies only the pinned test fixture schemas in
that cluster and rejects skipped tests. It verifies the source PostgreSQL stores
and integration HTTP handlers using simulated signed tokens, including callbacks
and staff cookies across different gateway instances, tenant denial and revocation.
No live connection URL is accepted by the runner. The test suite is not a deployed
staging app or actual customer login; production IdP, keys, vault and tenant
provisioning are still deliberately unconfigured.

### Session-bound persistent borrower credentials

The integrated overlay now requires a credential for the specific authenticated
central SID and existing linked subject, not simply the borrower and tenant.
The new `loanhub.borrower_vault.PersistentBorrowerVault` is an opt-in, server-side
adapter of the **existing pinned** `customer_grants` table (004). It performs
no schema creation and is never instantiated by default. The CI fixture applies
that original schema only in the disposable socket-only cluster. No new
production migration is supplied.

A separately approved operator can supply a verified active session, approved
existing link and short-lived LoanHub token to its explicit provisioning method.
The provision operation independently verifies LoanHub's effective borrower
identity and checks the persisted issuer/subject/tenant/borrower link, central
SID and live session again before inserting. No link creation, activation,
refresh, real-service exchange or automatic provisioning route is enabled.
The grant is encrypted with AES-GCM and authenticated metadata for the exact
link, identity, expiry and key ID; the row contains ciphertext, not a plaintext
token. Existing entries (including revoked rows or another grant format) are
never replaced. The maximum lifetime is five minutes, bounded by verified
token and local session deadlines. Existing active central sessions that
do not have their own approved credential cannot inherit one.

For later authorized integration, inject the vault as `session_token_for` from
trusted startup using a least-privilege **read-only** database connection for
serving the portal. A separate approval/provisioning process must use its own
restricted write connection and independently verified authentication. Supply
the pinned issuer, company UUID and managed AES-256 key ring; keep old key IDs
until their grants expire, never reuse a key ID and never store keys in Git.
A secure, operational credential-issuance/renewal mechanism and expired-grant
retention policy still require separate approval. Do not apply schemas or
enable the upstream activation provisioner to work around this gate.

The integrated portal verifies LoanHub's signed credential and effective account
on every read, rechecks the exact local session and re-reads the credential before
the upstream portfolio call and again before releasing its response. The vault
returns a server-only SessionCredential containing the opaque token and its
authenticated stored expiry; the integrated route rejects a token without this
deadline. A changed deadline, revoked session, separately revoked credential,
changed identity, expired/altered ciphertext or unavailable store cannot release
private data. The response's display lifetime is bounded by both the grant and
local session, and the Flutter overlay subtracts elapsed request time, rejects
missing or excessive lifetimes, and clears private views when the grant expires.
Payments, loan applications, signatures and agreement delivery remain disabled. Real tenant,
identity-provider registration, production key management and actual credential
provisioning remain unverified.

## Government payroll contract review

The test-only `loanhub/payroll_contract_review.py` loads the actual checked-out
LoanHub payroll and affordability pure service modules, and compiles just the
selected payroll-verification and read-only budget handler definitions with
their Pydantic input models. This is intentionally not a full LoanHub server.
It injects synthetic OCR, CDAS responses, an in-memory audit recorder, a
synthetic policy query and no compute-worker or external service access.
The actual Batlokoa budget ASGI adapter sends the matched income evidence to
those handler definitions, not to a duplicate policy calculator. Tests verify
name, employee number and calendar DOB match, mismatch, uncertain dates,
changed document/identity/branch rejection, exact signed gross/net/deductions,
payroll commitments counted once, expiry and tampering. No CDAS NID is needed
or compared. No submission handler is loaded; database mutation calls fail
test assertions. These six cases passed locally against source fetched at
the draft head before this change.

The reviewed Flutter budget dialog can now consume a verified income envelope,
display non-editable verified net and deductions, require the matched source,
and invalidate a pending or displayed estimate when the proof expires. The
server remains the authority for signature and policy. The government
registration screen now has an opt-in, scoped document and verification review
dialog. It takes the already checked national ID, complete given names and
surname, date of birth and assigned branch from the current form, prompts for
one ID document, one payslip and the employee number, and accepts a matched,
balanced short-lived payroll envelope only from an explicitly supplied
verifier. The web picker accepts one bounded PDF/JPG/PNG selection at a time;
basic MIME/magic/size checks are not a replacement for the server's security
scan or OCR. The dialog discards its owned byte buffers on removal,
replacement, successful verification, cancellation or scope loss. These
are in-memory buffers, not a forensic erasure guarantee. An estimate remains
read-only and carries only the signed envelope, never a manual net amount or
document bytes. A changed identity, branch, employer, debt declaration,
session or expired proof cannot carry a result into another review.

The branch-only compiler also stages a tiny independent **test-only** Dart
entry point for the real web file picker. In the loopback trusted-TLS browser
review, DevTools selects a generated synthetic PDF through the native file
input, verifies the accepted type, clears the owned buffer and rejects a
disguised invalid PDF. The harness checks that the inputs are removed and no
API request occurs. The extra build is never copied into either packaged
portal or the gateway. This separate browser check does not execute CDAS or
verify documents in the normal staff portal.

Normal staff entry points **do not inject** the required verification
capability. No browser or gateway payroll-verification route is enabled in
the review build and no synthetic proof or credentials exist in the runtime
app. The injected widget tests use only synthetic files and verifier responses,
while the separate Python compatibility suite exercises the actual selected
LoanHub verification handler against mocked OCR/CDAS/audit dependencies.
This does not certify real CDAS or actual ID/payslip recognition. LoanHub's
CDAS verification records a business-operation audit entry, which is outside
the read-only release guard. Connecting a real verifier, authorizing its
audit/retention behavior and saving registration evidence require separate
approval. Payments, origination and registration submission remain disabled.

## Private routing and rollback review

After the compiler/asset gate, the branch CI acquires only the public base
images already used by the independent Dockerfiles, a review-only Caddy image
and Python wheels. The shared packaging script builds the two distinct web
images and staged gateway with local bases, no registry push and networking
disabled for image build steps. The CI routing rehearsal validates the exact
inactive Caddy reference using a no-network container, then substitutes only
an explicit HTTP site scheme for an internal test (no certificate request).
Container ports are not published. The temporary internal network serves
the Host header locally, verifies the exact compiled script/branding hashes,
base paths, security headers and unauthenticated/disabled API responses.
It deliberately sends the borrower path to the wrong local portal, checks
that the mismatch is detected, restores the saved config and repeats the
same checks. All temporary routes and containers are removed. This is not a
live TLS/DNS or cutover test, and it never reads an existing deployment.

## Compiled browser review

The branch-only browser review additionally tests the actual compiled Flutter
portals in a fresh sandboxed Chrome profile. It creates a new private TLS
test CA inside a disposable home, trusts that CA only in the temporary NSS
database, and serves synthetic BFF responses and compiled assets from a
random HTTPS port on loopback. The private network namespace has no default
route and Chrome's host resolver maps the Batlokoa host only to that local
fixture. The browser sandbox and certificate validation must remain enabled.
No production credential, DNS, route, certificate request or external
request is used; a missing sandbox or untrusted certificate fails the test.

The test exercises the staff sign-in screen, the borrower sign-in and denied
account states, a synthetic authenticated portfolio with exact cents and
repayment schedule, the secure HttpOnly session cookie, the real Flutter
sign-out action and subsequent denial of private data. Only the fixture's
local logout POST is allowed; no registration, activation or finance command
is submitted. These are browser/compiled UI tests of a **synthetic response
fixture**, not a browser-driven real LoanHub login or full deployed gateway.
The actual persistent/authenticated ASGI handlers and routing are separately
exercised by the PostgreSQL and private Caddy/Nginx gates.

The browser fixture and its temporary trust store are not packaged with the
app. Its initial CI result must be verified before claiming browser coverage.

## Existing linked borrower login compatibility (opt-in review)

LoanHub's existing borrower sign-in integration exchanges a signed
`batlokoa-customers` ID token for a short-lived, opaque `bp1_…` grant.
It is not a LoanHub local access JWT and cannot authenticate general
LoanHub APIs. The prior integrated vault path supported only signed
LoanHub local access JWTs. The new optional existing-link-only callback
adapter follows the original portal contract without offering activation.
It requires an already linked, active persistent session, validates the
signed ID token's exact issuer, audience, nonce, subject, SID, verified
phone and expiry against the independently verified access/session proof,
and sends **no activation header**. An incorrect account, company, subject
or SID in the exchange response denies login. Only the scoped, active
opaque token is retained; neither identity token nor phone is persisted.

The AES-GCM V2 envelope binds the grant to the same immutable link, company,
borrower, subject, SID, expiry and key ID. Current grants are reused only
after live context validation; a known, expired, non-revoked V2 envelope
can renew following fresh signed OIDC proof. Account and SID transaction
locks serialize overlapping callbacks. Other-format, tampered or revoked
rows are not overwritten. Each read verifies the exact LoanHub context
before and after the portfolio request, so remote grant revocation,
local logout, changed tenant or expiration cannot release returning data.

This adapter has **no default bootstrap or transport**. The branch review
injects it into disposable PostgreSQL sessions and synthetic signed IdP
responses. Separately, the actual checked-out LoanHub exchange, signed ID
parsing, grant-member and account-context functions are exercised against
an in-memory synthetic authentication database. The upstream exchange
writes/revokes authentication grants even without activation; these are
synthetic only in review. No real exchange is authorized. If upstream
issuance succeeds but the local storage or verification fails, the
callback returns no browser session token and does not retry a possibly
committed exchange. Operator review must cover this failure mode,
least-privilege secrets, lifecycle/retention, operational issuer settings
and authorization before any activation. Registration, activation,
agreement delivery/signing and financial write routes remain disabled.

The opaque grant may last up to 900 seconds. The private portfolio response
now caps the browser display lease independently at 300 seconds, consistent
with the reviewed Flutter lease validator; the actual encrypted credential
and its verified deadline are not rewritten. The integrated borrower home
offers only linked sign-in and branch assistance, not the disabled
activation option. The original upstream activation component remains
preserved and its direct tests still run. The compiled browser gate now
also exercises a separate callback-issued opaque grant against the real
persistent ASGI gateway and disposable database, in addition to the
existing local-JWT credential path.

### Synthetic-only government verification transport

The optional overlay now provides a precise multipart transport to the existing
LoanHub verification contract, not a second CDAS implementation. A trusted
review harness must explicitly inject `PayrollReviewService` with the configured
company UUID, a synthetic 32-byte MAC key and an exact HTTPX MockTransport.
A network transport is rejected; there is no environment switch or default
bootstrap. The normal Flutter entry point still does not inject a review adapter.
The separate test adapter negotiates a same-origin, authenticated, branch-scoped
synthetic capability before permitting document selection, and never accepts
a bearer token, custom host or client-selected company.

The review gateway bounds both documents and aggregate multipart data, validates
allowed form keys, MIME and magic bytes, rejects duplicate parts, uses generic
outbound filenames, and clears owned byte buffers on exit. Transport/library
copies may remain in memory until collected; this is not forensic erasure.
LoanHub still owns content validation, scanning, names and date-of-birth comparison,
employee lookup and receipt signing. CDAS NID is not required and is not
compared. A mismatch, incomplete/expired payroll, unbalanced amounts or a stale
staff session cannot produce a matched estimate. Only a valid response is
released, with a MAC tied to exact income, company, branch, role and staff
login event, token and CSRF. The budget route strips the seal before forwarding
the existing signed income to LoanHub, which verifies its own proof.
The dialog does not save documents or register clients; closing or changing
identity/branch/staff clears its local scope. A permitted staff session can still
replay the same scoped read-only estimate until expiry; this is not a server-side
borrower draft or an authorization to create a client.

The actual handler compatibility suite forwards synthetic multipart through
the new gateway to the selected LoanHub verification definition, with simulated
OCR, CDAS, policy, DB and audit I/O. The verification handler normally records
a CDAS business-operation audit; the draft never calls that operational endpoint.
A separately approved operational integration, real tenant/IdP provisioning,
document retention and lifecycle approval, independent release and staging
validation remain required. No registration submission, evidence storage,
real CDAS access, bank statement parsing or financial mutation is enabled.

The branch-review build also provides an isolated, separate
`payroll-review` Flutter bundle under the explicit review-only compiler option.
It uses the actual browser staff gateway factory and synthetic payroll adapter
at the exact canonical HTTPS hostname mapped to loopback. The browser fixture
runs against the genuine staged multipart and affordability gateway handlers
using signed mock staff identity, disposable encrypted PostgreSQL sessions,
synthetic documents and mock-only providers. It checks unauthenticated and
wrong-company denial, bounded UTF-8 multipart, scope-sealed affordability,
cookie privacy, durable sign-out and stale login replay. The browser harness
uses programmatically generated documents; actual picker behavior is exercised
separately. Neither normal portal packages this rehearsal bundle.

### Integrated persistent-login structural and privilege preflight

The preserved upstream `staging_schema_preflight.inspect_staging_schema`
predates the encrypted grant store: its three-migration check can pass when
`customer_grants` does not exist. For this integration, in an independently
approved, isolated synthetic environment, use
`loanhub.persistence_preflight.inspect_persistence_schema(pool, schema=...)`
before constructing the linked-grant vault. The supplied pool must already be
approved; the helper never creates a connection or executes DDL. It takes a
read-only, repeatable-read catalog snapshot, checks all six auth/session
relations and required column types/nullability, and validates the actual
primary/unique keys and foreign-key target schema, columns and delete action.
It rejects an invalid/deferred key, missing or incompatible ciphertext
storage and catalog outages without exposing DB diagnostics. Constraint
names alone cannot certify readiness. The probe is a **structural gate**;
it does not prove every constraint, actual role grants, identity provider
settings, key custody, retention, tenant mapping or operational approval.

The disposable PostgreSQL review also separates the migration/link-provisioning
owner from a randomly named non-superuser, non-inheriting gateway role. The
role has access only to the synthetic session/credential structures it needs,
cannot read link approval hashes or link events, create/update/delete links,
delete sessions/revocations/grants, rewrite their identity keys or alter the
review schema. PostgreSQL row locking needs an UPDATE grant on the link
relation; the fixture exercises row-level SELECT/UPDATE policies that permit
the existing lock but reject changed link rows. That role executes the actual
opaque callback, encrypted vault, cross-worker read, renewal, replay and
logout tests and the existing compiled-browser check. The separate trusted
fixture owner inserts approved synthetic link rows and simulates expiry.
These SQL grants and policies are test fixtures only, not an operational
migration or a template to apply without review. The RLS fixture protects
link integrity; tenant scope remains enforced by the signed gateway checks.
Actual role provisioning, independent privilege inspection and managed key
and lifecycle authorization are still required before any activation.

#### Effective runtime-identity gate (offline review)

In a separately approved synthetic environment, inspect the **actual login**
used by each authentication store, not an administration connection or a
connection on which `SET ROLE` was used:

```python
from loanhub.persistence_preflight import (
    inspect_persistence_schema, inspect_runtime_permissions,
)

structural = await inspect_persistence_schema(approved_runtime_pool, schema=approved_schema)
runtime = await inspect_runtime_permissions(
    approved_runtime_pool, schema=approved_schema, expected_role=approved_runtime_role,
)
# Both reports must be ready; this is still not release approval.
```

The runtime probe reads only PostgreSQL catalogs in a read-only consistent
snapshot. It checks the expected authenticated role, login/session identity,
ownership, escalation flags, role membership (including non-inheriting
memberships that may allow SET ROLE), schema/database creation/delegation,
and effective privileges on the six required relations and columns. It
requires the minimal reviewed session, grant and OIDC rights, forbids
approval-proof/audit access and permission delegation, and detects rights
introduced by PUBLIC or an unreviewed added column. It requires row security
to be active for the account-link relation. A database/catalog error fails
closed without returning connection identifiers. The probe is not called automatically by the default or legacy alternate
gateway factories, creates no connection/role, and does not access borrower
rows. The explicit storage-admitted combined candidate below calls it
during startup using its separately reviewed connections. If asyncpg and psycopg are configured with different login
identities, each identity needs its own independently approved matching pool
and probe.

This gate does **not** certify arbitrary functions, privileges in other
schemas, actual RLS policy expressions, per-tenant DB isolation, or the
operational deployment identity. The synthetic restricted role fixture
retains SELECT FOR UPDATE visibility of revoked grants but adds a review-only
immutability trigger to reject restoration or replacement of already revoked
session and grant rows. Hiding revoked grants from locking reads could cause
a remote exchange before a conflicting INSERT is discovered; the actual
callback must reject the visible revoked grant before issuing anything.
These triggers and grants are disposable test fixtures, not migrations.
A separately approved production role and write/retention policy, including
independent revocation-integrity and recovery proof, remains required.

#### Separate staff session identity and relation binding

The pinned staff store uses the unqualified `staff_gateway_sessions` relation
on a synchronous psycopg connection factory. Its identity and relation
resolution must be checked independently of the asynchronous borrower pool:

```python
from loanhub.persistence_preflight import inspect_staff_runtime

staff = inspect_staff_runtime(
    approved_staff_connection_factory,
    schema=approved_staff_schema,
    expected_role=approved_staff_role,
)
```

The staff preflight requires the exact resolved relation and effective search
path (`pg_catalog`, then the approved schema), no database TEMP privilege
(which could enable temporary-table shadowing), a non-owner/non-escalating
login, required column types/nullability and the actual primary key. Its
read-only catalog snapshot measures effective rights, including PUBLIC.
The existing staff store needs insert access to six session columns, select
access to five, and table DELETE for expiry and logout; it does not require
UPDATE, TRUNCATE, TRIGGER, REFERENCES, MAINTAIN or permission delegation.
The review is intentionally limited to the pinned store's relation and
schema; it is not a substitute for evaluating the entire database and
operational key/session/retention policy. No gateway startup configuration,
original store, schema migration, or real role is changed.

The isolated review now runs the actual persistent staff login, restart,
wrong-tenant, outage and logout checks and compiled payroll browser with
a dedicated restricted staff login. Only the newly created disposable CI
database temporarily removes its PUBLIC TEMP grant, restoring it during
fixture cleanup. The fixture tests rejected privilege drift and an
unexpected search path, inability to create or alter relations, inability
to mutate expiry or inspect the unneeded issue timestamp, and continued
authentication on the approved relation. Never run the fixture on an
existing database or apply its DDL as operational setup.

### Quarantined authentication recovery review (inert, synthetic only)

A restored database is not necessarily a safe database. A backup taken before
logout, central-session revocation or OIDC callback consumption can contain
valid-looking authentication rows that have since been invalidated. Treat any
restore as quarantined; never route traffic or resume issuance to it merely
because PostgreSQL and the schema are healthy. Restoring old encryption keys
alongside stale data does not solve this.

The isolated review exercises actual PostgreSQL custom-format archive creation
and restoration into randomly named databases inside the self-created,
socket-only cluster. It checks a stale archive containing a previously valid
borrower session, cached grant, pending OIDC state and encrypted staff session
and expects the recovery gate to reject it. In the same synthetic fixture a
separate archive from the latest quiescent authoritative source preserves link
records, link audit events and central revocations, restores auth table
structure without ephemeral session/grant/OIDC/staff data, and uses fresh
test-only keys. The rehearsal must reject the old cookies, grant, state,
revoked central SID and revoked link, preserve the durable fixture records
exactly, and permit a fresh sign-in for the still-active link. No actor or
production system is contacted, no app is served from either restored database,
and all generated archives and databases are disposed of by the private runner.

A separately authorized recovery verifier can inspect the quarantined,
write-quiescent database before **any** authentication issuance resumes:

```python
from loanhub.persistence_preflight import inspect_recovery_state

customer = inspect_recovery_state(
    approved_recovery_customer_connection, schema=approved_customer_schema, scope="customer"
)
staff = inspect_recovery_state(
    approved_recovery_staff_connection, schema=approved_staff_schema, scope="staff"
)
```

This read-only repeatable-read probe checks only whether the four exact
ephemeral authentication relations are visible and empty. It reports relation
names, never rows, counts, or credential material. Missing/nonstandard table
types, unavailable connections and row-security-filtered reads fail closed.
It must be used with independently established full visibility of those
relations; it is not a way to grant that visibility or to run normal health
checks after new sessions have been issued. It does not prove the correctness
of durable mapping data, nor does it wipe or restore data.

**Operational release remains blocked** until an approved recovery procedure
independently reconciles the latest authoritative tenant/account-link,
link-audit and revocation evidence; reconciles upstream IdP/LoanHub sessions
and grants; establishes new key custody/rotation and retention; verifies
quiescence, structure, role grants and the release gates; and receives explicit
staging/cutover approval. If the latest evidence is missing, keep recovery
quarantined. Never overwrite or discard real link, financial, document or
retention records with this fixture or infer that a stale backup's mappings
are current. The test has no deploy trigger, startup hook or recovery command
for a real database; do not execute it outside the disposable review runner.

### Public factory versus private synthetic harness

The public gateway factory has a separate configuration-only admission check
before importing or binding the pinned application. It refuses any injected
synthetic payroll service, partial customer configuration, volatile/custom
customer session or transaction stores, arbitrary credential callbacks, weak
or missing verification keys and the fixture-only local-access-JWT login
path. A customer configuration must use the reviewed persistent session store,
one-use persistent OIDC transaction store, exact existing-link grant service
and encrypted vault, with the exact configured tenant, issuer, audience and
shared trusted signing-key source. The two asynchronous stores must share the
same reviewed pool and schema; the vault must target the identical qualified
auth/link/grant relations. This is a deliberate fail-closed restriction on
the independent public factory, not on the preserved original app or internal
synthetic contract tests.

The check has no network or database calls and does not provision credentials
or a production endpoint. Matching identifiers does **not** prove that the
synchronous vault's separately configured connection resolves to the same
actual database, deployment roles or tenant evidence. Those operational
checks, the schema/ACL and quarantine reviews, and managed secret and issuer
approval remain independently necessary. The test-only payroll and JWT
compatibility harnesses continue to use the private staged binding; do not
wire them into the public factory or expose their synthetic results.

### Cross-driver database identity rehearsal (private, never startup)

A matching schema string on the asynchronous customer-session/OIDC store
and the synchronous encrypted-grant vault is not proof that both connections
reach the same database. The explicit `inspect_storage_pair` review accepts
the exact independently approved asynchronous pool and synchronous factory,
a schema and two expected authenticated login roles. In read-only
repeatable-read transactions it verifies the actual login and effective
role, primary/non-recovery state, transaction read-only flag, database
catalog identity, schema usage and the six ordinary persistent auth
relation identities. It also checks a randomly selected nonblocking
transaction-level advisory lock: the synchronous connection must observe
the asynchronous lock held, then acquire it after the asynchronous
transaction ends. It retains the same synchronous connection across both
observations; every transaction and lock is released on exit. This shared
database-local lock domain is stronger evidence than matching names/OIDs
alone. There are no durable row, schema or permissions writes, no borrower
row reads, and no returned catalog IDs, credential material or challenge
values. An unavailable or unexpectedly held challenge fails rather than
waiting/retrying. This transient lock proof must be performed only in the
isolated review, never as an automatic service/readiness/startup check or
against production.

The disposable PostgreSQL case includes a second separately created
database with the same schema and relation names and expected runtime role,
and requires the pairing check to reject it. It also checks a wrong
authenticated login, missing schema, intentionally occupied challenge, lock
release after success and rejection, and unchanged empty auth tables. The
actual isolated linked-callback/browser test pairs each of its two worker
pools with the restricted grant vault factory before any synthetic
authentication. No new deployment setting, live connection or access grant
is supplied. Independently approved operational connection identities and
role policy are still required; a one-time pairing does not certify future
pool connections, actual tenant/link mapping, managed key custody or
release authorization.

### Reviewed OIDC registration and exact backchannel admission

The public factory still activates no customer login by default. When a
persistent customer configuration is supplied explicitly, it must additionally
supply the original `ApprovedStagingRegistration`, `VerifiedOidcMetadata` and
`PinnedSigningKeys` for the exact existing Batlokoa tenant, audience and
callback. Operator registration, metadata and borrower-link proof must all
have been reviewed. Only the reviewed public PKCE client (`none` token
authentication) is supported. A confidential-client provider needs a separate
reviewed adapter. Authorization, token and JWKS endpoints must be exact,
canonical same-issuer HTTPS paths, with no encoded or ambiguous components.
No endpoint paths are inferred, and no discovery request runs at admission.

The declared endpoints, actual code exchanger, verifiers and linked-grant
client must agree with the reviewed registration and metadata. The original
`ApprovedJwksSnapshot` must supply the same bounded RSA public-key snapshot
to all three verification paths. No arbitrary signing key source, test
transport, or mismatched token endpoint/client/callback is admitted. The
linked-grant transport factory uses certificate verification, no environment
proxy and no automatic retries. The private synthetic tests retain isolated
mock transports; a separate inert public-shaped configuration tests admission
without any network call. The persistent callback test uses real synthetic
signed tokens and the offline key snapshot, including an unknown key ID
rejected before any upstream grant exchange. This gate is not operator proof:
actual approved registration, key custody/rotation, provider contract and
runtime staging evidence are still required before any activation.

### Independent persistent staff sign-in (no attendance release dependency)

The original employee pilot's persistent-session configuration requires a
separate attendance profile and attendance-write approval, including legacy
database host names. Do not acquire an attendance release just to open the
read-only LoanHub lending workspace.

The staged public factory now has an alternative explicit staff assembly:
`staff_registration`, `staff_public_key` and `staff_sessions` are supplied
together by an independently reviewed future bootstrap, or not at all.
`ApprovedStaffRegistration` describes the exact existing company, Batlokoa
and LoanHub origins, the reviewed LoanHub RSA verification key's SHA-256
DER SubjectPublicKeyInfo fingerprint, the expected restricted session schema
and login role, and affirmative staff-identity and persistent-session-policy
reviews. Always obtain these from approved operator evidence, not a browser,
a guessed company name or a test fixture. The injected store must be the
original encrypted `PostgresStaffSessionStore`, not the volatile pilot.
The gateway constructs the original LoanHub staff verifier and login routes
with no custom client, no attendance-only verification and no unverified
owner exception.

The independent assembly refuses simultaneous legacy employee, attendance,
session, lending, directory or identity activation flags. It uses only
lending mode `read`. Staff directory and national-ID review are separate
explicit approvals and are off by default. All original attendance code and
the existing separately approved legacy pilot remain unchanged; this new
choice does not provision or activate any attendance service. Registration
submission, financial commands, staff creation and synthetic payroll
injection remain disabled. The factory accepts no environment-based shortcut,
creates no network connection or database role and does not fetch keys at
admission. Default launch still supplies none of these new parameters.

For an explicitly authorized **isolated** review, the function
`inspect_independent_staff_storage(company, plan, config, env)` checks the
exact prepared store's connection factory using the existing restricted
role and search-path probe. It is not a startup hook or a substitute for
reviewing operational credentials, keys or session recovery. The required
disposable PostgreSQL test checks actual independent factory assembly,
wrong tenant/key, partial and volatile configuration and mixed legacy flags,
read-only capabilities, protected cookie login across independently assembled
workers, foreign membership denial and replay after logout. The public
assembly itself performs no I/O; only the private synthetic test injects a
mock upstream after admission. No existing operational store or release
configuration is modified.

#### Offline preparation of the independent staff bootstrap

The independent staff option now has an explicit alternative factory
`loanhub.staff_bootstrap:create_app`. This is a prepared code path, **not
a deployed configuration**. The normal image command remains
`loanhub.gateway:create_app`; merely placing a mount beside it cannot
activate the independent staff path. Do not launch the alternative on an
existing service until all operational evidence and approvals are complete.
It does not configure the customer OIDC/link bootstrap.

The alternative factory reads only five fixed files under
`/run/secrets/batlokoa-staff/`. The mount is operator-owned, read-only
and private to the approved gateway runtime (0700 directory and 0400
or 0600 regular files owned by root or the runtime UID; the runtime must
have read access). No path comes from browser or environment input.
Symlinks, hardlinks, nonregular files, oversized files, duplicate JSON
fields and group/world permissions are rejected. No real config, keys,
passwords, certificate files or mount are included in the repository.

| Filename | Required contents (not supplied here) |
| --- | --- |
| `registration.json` | Exactly version 1, mode `reviewed_independent_read_only`, approved existing `company_id` equal to the configured tenant, `public_origin`, `loanhub_origin`, `loanhub_key_sha256`, `expected_schema`, `expected_role`, independent identity and persistent-session approvals, separate directory and identity-review booleans, `database_host`, `database_port`, `database_name`, and `database_ca_sha256`. The exact field names are defined in `staff_bootstrap.FIELDS`. |
| `loanhub-public.pem` | One approved RSA SubjectPublicKeyInfo public-key PEM; its DER SHA-256 must equal the reviewed fingerprint. No private key material. |
| `session-keys.json` | Exactly `active_key_id` and `keys`: a bounded ring of distinct canonical base64-encoded 32-byte encryption keys, independently generated and securely retained by the operator. |
| `database-password` | A distinct generated credential as a literal, not a DSN, without trailing newline or whitespace. |
| `database-ca.pem` | The independently reviewed current CA certificate bundle, with exact byte SHA-256 and CA constraints; no private key or unrelated text. |

No DB connection, HTTP client, credentials provisioning, schema migration
or attendance activation occurs during admission. When explicitly used
later, the original encrypted staff store receives a connection factory
with the exact approved DNS host, port, database name, restricted user,
credential and search path. This factory fixes TLS hostname verification
(`verify-full`), disables GSS encryption and ambient client certificates,
and refuses libpq environment overrides (including address, service,
password-file and options variables). The verified CA file descriptor is
held across the synchronous connection, avoiding a name/symlink swap
during that call; immutable mounts and separate permission/role review
are still required. This Linux path requires procfs and a libpq version
supporting the explicit options; it fails closed rather than downgrading
TLS. No deployment or compose service is activated by the overlay.

The synthetic review checks the actual alternate public factory and
normal default, exact libpq argument parsing, fixed trust file descriptor,
wrong tenant/verification key/CA fingerprint, unsafe mounts, changed CA,
ambient overrides and zero admission I/O. It deliberately substitutes
a no-network connection boundary after construction, so it certifies
configuration and parsing, not a real TLS handshake or operational role
approval. The independent actual disposable PostgreSQL authentication and
storage tests remain required. Operational configuration, verified TLS and
runtime role/retention approval, and the separate OIDC customer bootstrap
remain release prerequisites.

### Customer existing-link private-mount candidate (not activated)

The default gateway still has no customer authentication or financial write
configuration. The new explicit alternate entrypoint
`loanhub.customer_bootstrap:create_app` (factory, customer-only) requires
`/run/secrets/batlokoa-customer` to be a private operator-reviewed directory;
it is **not** selected by the image command or any release configuration.
No mount, secret, real tenant ID, data, or provider access is provisioned here.
An explicit combined candidate is described below; neither alternate
entrypoint is authorized for live activation.

The directory must be mode 0700, owned by the runtime UID or root, and each
file must be private (0400/0600), regular, singly linked, and bounded:

- `registration.json`: exactly the v1 manifest fields declared in
  `customer_bootstrap.FIELDS`. Mode `reviewed_existing_link_read_only`;
  exact configured existing company UUID, Batlokoa public origin, LoanHub
  API origin, existing-link issuer/client/callback contract, five explicit
  independent review approvals, SHA-256 pins for the reviewed metadata,
  public JWKS snapshot, LoanHub public verification key (DER SPKI) and CA,
  and the separately approved storage schema, restricted role, DNS hostname,
  port and database name. Do not infer provider endpoints or use a LoanHub
  audience. Approval booleans are not proof of actual operator approval.
- `issuer-metadata.json`: exact curated subset (see `METADATA_FIELDS`) of
  the approved discovery contract with canonical explicit HTTPS endpoints
  and advertised authorization code, S256 PKCE, RS256 and public-client
  token exchange. No online discovery or browser-controlled endpoints.
- `approved-jwks.json`: pinned public RS256 RSA keys only (unique kid and
  key material; no private key component, remote key URLs or dynamic fetch).
  `loanhub-public.pem`: pinned public RSA SPKI key only.
- `oidc-state-key`: canonical 44-byte Fernet key; `grant-keys.json`:
  separately generated canonical 32-byte AES key ring with active key ID.
  Key reuse across transaction encryption and grants is rejected.
- `exchange-key` and `database-password`: distinct generated opaque
  credentials (no trailing newline). `database-ca.pem`: reviewed,
  nonexpired CA cert bundle only, exact hash, not a private key.

Both async and sync factories use the same explicit reviewed host, port,
database and login role and constrain the schema search path. Async TLS
requires hostname verification and exactly the reviewed CA (including
rejecting unexpected preloaded trust); sync libpq pins a verified CA
descriptor, requires verify-full and disables GSS and client certificates.
Neither accepts ambient PG options or caller DSNs. The async pool opens zero connections during assembly and closes at
shutdown. The legacy alternate factory has a lazy pool; the explicit
storage-admitted candidate below checks storage at lifespan start. Existing links only; no JWT fallback, activation, document
delivery, loan applications, repayments, payments or disbursements.
Staff/default image and original imported files are preserved.

This candidate does not establish real operator-approved identity/provider
registration, database TLS handshake, role/ACL policy, revocation or
recovery, evidence retention or controlled staging. Do not select either
alternate factory for live service without all independent gates.


### Combined independent read-only gateway candidate

`loanhub.customer_bootstrap:create_combined_app` is an explicit alternate
factory, never the image default. It requires **both** reviewed private mounts,
assembles them before binding the single app, and rejects inconsistent company
or LoanHub verification key, shared role/schema names or shared secret
material (including encoded key spellings). No credentials or digest values
are printed or stored by the cross-check. The distinct staff and customer
cookies, adapters and persistent stores remain separate; the customer pool
is closed at shutdown. Missing/invalid/conflicting mounts cannot partially
install an app. The actual isolated factory rehearsal checks cross-portal
credential isolation and disabled financial and attendance/registration
features without reaching either storage or the upstream services.

The isolated async TLS check uses the actual configured SSL context for
synthetic memory-BIO handshakes: correct CA/hostname succeeds, wrong hostname
and untrusted certificate fail. This is not a PostgreSQL driver TLS
connection. Actual database TLS, restricted runtime ACLs, external identity
and document authorization, recovery and cutover remain release gates.

### Immutable CA and physical database TLS review candidate

The existing explicit staff/customer factories now give libpq an immutable
Linux memfd CA snapshot (write/grow/shrink/seal seals, private descriptor,
verified bytes and pin). A mutable mounted inode is never passed to libpq
after hashing. Every connection still reopens and validates the approved
private CA mount; no tempfile, system trust or unsealed fallback. The
Linux runtime must support memfd creation, sealing and the private procfs
descriptor through connection establishment; missing features fail closed.

The isolated persistence runner's original database remains Unix-socket-only.
Its new named physical-driver test creates a **second** entirely disposable
cluster with a TLS listener on locally resolved loopback aliases only,
inside the already-verified no-egress namespace. It uses its own synthetic
CA/hostname, restricted SCRAM logins, schemas and one synthetic link. The
fixture owner is available only through its private socket, and the host
rules reject plaintext. The test uses the actual assembled asyncpg pool
and psycopg customer/staff factories, checks encrypted PostgreSQL transport,
effective least-privilege rights, shared storage pair, cross-schema denial,
synthetic session/grant durability after fresh assembly and revocation.
It also attempts wrong hostname (same loopback address), untrusted CA, wrong
password, and plaintext, requiring denial. All keys/clusters are temporary;
neither a gateway image nor the live routing/CI release configuration is
altered. No host/DNS configuration is modified. If the isolated runner lacks
two existing usable loopback aliases, the case fails rather than weakening
hostname verification or reaching an external address.

This rehearsal is not operator evidence for the actual tenant, actual
database service, managed credentials/revocation, authorized production
document/retention integrations, infrastructure or staging cutover.

### Offline packaged TLS admission review

The isolated branch-only CI acquires the official PostgreSQL 16 Debian image
before isolation and runs `loanhub/container_tls_review.sh` only after the
gateway has been packaged with the pinned source overlay and local wheel cache.
The script rejects non-CI use, creates an ephemeral synthetic certificate,
read-only mount sets and SQL for one newly created database, and runs the
actual gateway image under its normal UID and security restrictions, sharing
only the database's loopback-only namespace. The gateway receives neither
the fixture owner password nor the server private key. The existing host TLS
review and actual pinned migration/ACL recipe are preserved; test sources
and generated material are not included in the gateway image. This is not
an operational migration or deployment procedure; all fixtures are destroyed
and no network, DNS, infrastructure, live service, or release is activated.

### Inactive independent runtime configuration and process recovery

`compose.independent.example.yaml` is a **configuration-only review
reference**, not a deployment recipe. All three services have an explicit
`independent-review` profile, require separate operator-supplied immutable
image references and never pull images automatically. The gateway explicitly
selects the combined read-only factory; the image default remains disabled.
Its only environment input is the reviewed tenant UUID; the customer/staff
credential mounts must be distinct, existing, read-only private directories
with the fixed bootstrap target paths. The resolved configuration is validated
by `independent_config_review.py` (including digest references, no host ports,
internal networking, no privilege escalation or overlapping credential mounts).
No service starts as part of Compose validation; the synthetic digest-shaped
references are not real release artifacts. The isolated network has no
external dependencies or route to the public domain. The existing inactive
Caddy reference remains separate; do not activate routing.

The existing packaged TLS gate now also rehearses a real process boundary.
A first non-root, read-only gateway container issues a synthetic customer
session, a linked opaque grant and a separate synthetic staff session. It
exits before a new container starts; only a private ephemeral client handoff
file (0600, read-only to consumers, never logged/packaged) carries the cookies
and synthetic credential. A second container must recover both sessions and
the grant from the same disposable TLS database, reject cross-portal,
wrong-CSRF and wrong-tenant access, then revoke both. A third container
must deny replay of the customer and staff sessions, the revoked grant and
central identity proof. All three processes use exactly the packaged factory
and fixed mounts. An additional no-egress startup runs the exact opt-in
Uvicorn command, checks local HTTP health and disabled financial/application
writes, and stops cleanly. No upstream authentication service or real
borrower registration is exercised here.

Do not substitute this rehearsal for actual operational approval. A future
cutover still requires approved tenant, provider/client and account-link proof,
managed independent credentials/key lifecycle and retention/revocation,
authorized payroll/document integrations, a reviewed network/routing design,
controlled staging, and explicit release authorization. Do not start Compose,
change public DNS or use actual credentials in this draft's review.

### Combined packaged HTTPS session and recovery review

The branch-only packaged gate also joins the actual built company and borrower
Nginx images, the opt-in gateway image, Caddy and disposable PostgreSQL in a
single loopback-only Docker network namespace. It uses the actual local image
IDs, not mutable tags for gateway restart. The reviewed Caddy reference is
adapted only for the fixture: an explicit loopback TLS port, automatic HTTPS
disabled, the three local upstream ports and a fresh synthetic certificate.
The borrower Nginx image retains its packaged assets and configuration except
for its local listener port; the other static image is unchanged. No
production-shaped DNS lookup or ACME request is performed. The HTTPS probe
uses a literal loopback socket with the configured logical Host/SNI and a
separate private review CA, not system trust. This is transport-level HTTP
evidence, not a real browser/IdP or public certificate test.

The test verifies actual compiled bundle/branding hashes, privacy and
security headers, distinct portal paths and financial guards through the
same router and gateway. A fresh synthetic session and linked grant are
issued only inside a disposable database. The probe verifies cookie
session status through HTTPS, wrong CA/hostname denial, cross-portal
cookie and CSRF/origin denial, and preservation of the valid session after
failed logout. It stops only that disposable gateway, checks that the
private endpoint fails while both portals still route, starts a new process
of the same image, recovers the session, performs the real local logout
route and verifies cookie clearing. A second replacement denies replay;
an independent store confirms that the logged-out customer grant is
unavailable and the distinct staff session was not revoked. No active staff
cookie is sent to a route that would call a real upstream verifier.

This combined rehearsal supplements the existing compiled Chromium and
private routing/rollback gates. It does not activate any stack, request an
operational identity grant, approve real tenant/link/retention/credential
configuration, authorize payroll/document writes, or prove production
routing. All synthetic secrets, certificates, cookies and data vanish with
the disposable fixture.


### Explicit storage-admitted independent runtime candidate

The inactive independent Compose reference now specifies
`loanhub.customer_bootstrap:create_admitted_combined_app` and Uvicorn
`--lifespan on`. This is a distinct opt-in factory; the disabled image
default and the earlier customer-only and combined factories are unchanged.
Assembly still performs no network I/O. Before serving, its lifespan uses
the exact configured customer pool and sync vault/staff stores to require
the existing catalog structure, actual customer login/column ACLs,
async/sync physical storage pairing and independent staff login/schema/ACL
checks. Catalog transactions are read-only; the pairing check uses only a
temporary nonblocking transaction advisory lock and releases it. There is
no tenant/customer-row query, DDL, credential export, provider call or
migration. Any missing report, incorrect effective role, schema mismatch,
storage mismatch or connectivity failure fails startup with one redacted
message. Passing this point-in-time gate is not persistent health or
external operator approval.

The packaged branch review exercises the admitted factory, denies actual
synthetic missing customer/staff schemas, a distinct SCRAM login without
the reviewed relation privileges and a wrong storage credential before
the HTTP server starts. It then runs the existing isolated HTTPS
outage/recovery/logout review with the proper restricted roles. Default
factory behavior, financial write guards and independent mounts remain
unchanged. The test-only denied mounts and role are disposable; never
apply their SQL to an operational database.

### Ordinary staff browser review (synthetic acceptance)

The private review runner additionally exercises the normal compiled company
app over trusted loopback HTTPS: signed synthetic staff authorization, assigned
branch directory, wrong-company response rejection, stale row clearing and
retry, an advisory existing-identity review, fresh navigation and persistent
logout. No registration is sent, no real identity is used, and no financial
write or external network is allowed. The JUnit gate requires all four real
compiled browser cases and at least 40 non-browser PostgreSQL cases, without
skips. These counts are requirements, not passing evidence; consult the exact
candidate's CI before claiming completion.

The ordinary staff workspace now has a bounded display lifetime from the
verified server session. Network responses without a valid lifetime are
rejected. On expiry the portal discards private views and returns to its own
sign-in route, including on resume after a suspended timer. Timing starts with
the authenticated session request; it never extends the underlying signed
credential or stored session. Actual persistent authorization still runs on
every protected request. The imported source stays unchanged; these are
staged integration overlays, and the new exact-head Flutter and PostgreSQL
gates must pass before claiming certification.

For an actionable, non-activating review handoff, see
[OPERATOR_HANDOFF.md](OPERATOR_HANDOFF.md). It distinguishes exact-head
engineering acceptance from the external identity, credential, compliance,
staging and cutover approvals that remain outside this draft.

The compiled staff gate also attempts the actual sign-in form with synthetic
credentials and a simulated rejected/accepted authenticator code, confirms
session issuance only after membership verification, and securely revokes
the new fixture login. This is simulated provider acceptance, not operational
MFA or real employee authentication.
