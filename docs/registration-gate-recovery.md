# Registration incident recovery (forward closure)

Scope: after an independently approved production activation, close only the new-only
registration gate in each repository. This is not a general-purpose rollback or approval
to activate. The currently disabled baseline needs no recovery deployment.

The normal LoanHub launcher is forward-only. Do not redeploy an older SHA, edit production
containers, downgrade Alembic, or restore an old database to undo an activation. Those
actions can break schema compatibility or lose transactions.

1. Incident owner records authorization, exact running SHA of each app, affected scope,
   and any uncertain client receipts. Suspend new registration activity while preparing
   recovery. Coordinate deployment exclusively with operations; do not run concurrent deploys.
2. From the exact active revision, create a reviewed forward commit changing only
   `return True` to `return False` in the designated production gate function. Maintain all
   other source files, manifests and migrations. Use a separate commit in each repository.
   If main has diverged from the active release, stop: a broader recovery needs its own
   review and certification, not this gate-only procedure.
3. After review/merge, verify the actual merged SHA using the script in this repository,
   against full local Git objects for the respective repository:
   ```sh
   python3 scripts/verify_registration_gate_recovery.py --repo /path/to/LoanHub --profile loanhub --active ACTIVE_SHA --candidate CANDIDATE_SHA
   python3 scripts/verify_registration_gate_recovery.py --repo /path/to/batlokoa --profile batlokoa --active ACTIVE_SHA --candidate CANDIDATE_SHA
   ```
   Replace placeholders with exact 40-character commit IDs. The check is read-only, needs
   no production credentials, and rejects all other net changes. It does not validate
   authority, image provenance or runtime behavior. Require green CI, immutable images
   for the exact certified SHA, reviewed DB backup and operations authorization.
4. Deploy the LoanHub closure first using the existing exact-SHA forward deployment
   launcher, not an unpinned latest release. This closes the source-of-truth write path.
   Use the approved Batlokoa exact-image deployment procedure to close its gateway next,
   preserving attendance configuration. Verify both health checks and both readiness
   decisions are false, and an authorized synthetic/test request is rejected before writes.
   Never send real applicant details for a smoke test. If a deployment fails, keep
   registration suspended, escalate to operations and recheck actual runtime gate states:
   automatic application rollback may return to the previously enabled release.
5. Reconcile already committed registrations and uncertain receipts via authorized readback,
   preserve all legitimate client and financial records, and record incident outcome.
   Wider application rollback and off-host recovery remain separate operational exercises.

Rehearse these steps with synthetic data in an isolated environment before relying on
them in production. Passing the source preflight alone is not a rollback rehearsal.
