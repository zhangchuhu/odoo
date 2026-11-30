## Task 2

Implemented authorized case and shop resolution, snapshot identity consistency checks, explicit BFF item ownership verification on refresh, and per-item/per-section cache access. Reads are local. Errors retain prior observations. The source hook is _activity_ads_fetch(self, shop, item_id, section), returning status, scope, reason and data. Until Task 3 supplies a verified source the hook returns source_unavailable. No platform writes.

The Odoo runner reproduced the missing RPC before implementation. Both new ScreeningCase activity tests passed after implementation (cache lifecycle, independent sections, previous observation retention and mismatched binding). The partial response test injects pagination_incomplete at the source boundary. Real pagination belongs to Task 3. Full runner reported 184 tests, one unrelated existing error in test_live_provider_rejects_wrong_parent_token_before_search.
