## Task 2

Implemented authorized case and shop resolution, snapshot identity consistency checks, explicit BFF item ownership verification on refresh, and per-item/per-section cache access. Reads are local. Errors retain prior observations. The source hook is _activity_ads_fetch(self, shop, item_id, section), returning status, scope, reason and data. Until Task 3 supplies a verified source the hook returns source_unavailable. No platform writes.

The Odoo runner reproduced the missing RPC before implementation. Both new ScreeningCase activity tests passed after implementation (cache lifecycle, independent sections, previous observation retention and mismatched binding). The partial response test injects pagination_incomplete at the source boundary. Real pagination belongs to Task 3. Full runner reported 184 tests, one unrelated existing error in test_live_provider_rejects_wrong_parent_token_before_search.

## Review fixes

Both refresh and subsequent local reads return an empty ownership_denied result after a 403. The prior snapshot stays private until a successful authorized refresh. First creation and refresh use an atomic PostgreSQL upsert before querying the platform. A stale repeatable-read transaction raises 40001, allowing the Odoo RPC transaction retry to obtain the committed snapshot.

Added tests for a wrong seller after a seeded cache, real cross-company denial of both RPCs, and two independent transactions racing on the initial key with a subsequent successful retry. Ran .venv/bin/python deploy/mercado/tests/run_optimization_odoo.py before and after the fixes. The first run reproduced the ownership failure and missing concurrency implementation. The final run passed all five activity tests, with 187 total, 0 assertion failures and one known unrelated ScreeningCase.test_live_provider_rejects_wrong_parent_token_before_search error.

## Scoped review

Ownership denial is recorded once per authorized item identity and hides both section snapshots. A successful item read authorizes access again. A section resource 403 after a successful ownership read reports source authorization failure. A distinct same-company case editor without BFF shop read permission is denied by both RPCs. Tests seed both sections before verifying the two different 403 outcomes.

Ran .venv/bin/python deploy/mercado/tests/run_optimization_odoo.py. All six activity tests passed; 188 suite tests, zero assertion failures, one unchanged wrong-parent-token baseline error.
