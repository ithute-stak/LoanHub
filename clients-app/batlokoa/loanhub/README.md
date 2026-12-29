# Batlokoa client integration

The original [Batlokoa source](https://github.com/ithute-stak/batlokoa/tree/b7dfcb04971436aae7843f99b30ef776adce3622) is pinned to commit `b7dfcb04971436aae7843f99b30ef776adce3622`. The imported Git tree is `de43640fa7e89114ff591bb4c8809beee04cf71d`. The snapshot contains all 362 tracked files, including the Flutter web runner, branding, staff lending UI, Python gateway, tests, deployment references and five workflow files. Upstream has no Android or iOS runner directories at this revision.

Run `python -B loanhub/verify_import.py` from `clients-app/batlokoa` to check the original bytes. Keep LoanHub additions in this subdirectory. The nested upstream workflows are inert. Never promote them to the repository workflow directory. Historical deployment notes and Compose overlays are reference material only. Do not run the upstream deployment, migration, live smoke or money movement scripts.

This draft has no live binding. The existing Batlokoa tenant UUID must come from trusted server configuration. The domain alone cannot authorize a session. No company or customer account should be created during setup. Keep production traffic on its existing route.
