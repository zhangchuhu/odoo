# SHEIN term recovery acceptance

Run the following commands from `deploy/mercado` on the macOS research host. The Worker replay opens the original #496 SQLite evidence in read-only mode and verifies the SHA-256 of all five JPEGs. Set `SHEIN_ACCEPTANCE_SOURCE` to a preserved copy of the directory containing `collector-bindings.sqlite` and `research-scoped-host-files/` to use another evidence location.

```sh
../../.venv/bin/python -m optimization_worker.tests.acceptance.term_496
../../.venv/bin/python -m optimization_worker.tests.acceptance.term_browser
```

The browser harness requires Playwright Chromium in the Python environment, a visible macOS session, Swift, and macOS Accessibility permission to press the pinned toolbar button in the temporary Chrome for Testing profile. Search HTML and images are fulfilled locally. The fixture renders the original card IDs and sales labels, substitutes small images, and intentionally returns an empty sixth viewport. The toolbar grants the extension access to capture the selected tab. The harness exercises the popup script in a background extension tab so closing it preserves the selected search tab.

## Verified on 2026-12-03

The five archived JPEGs and observations use request `8f9aca26-8323-43e8-89b5-bf65655de316`, lease epoch 3, search term 0. Both the direct replay and the browser recovery produced the following results in each Worker database.

| Measure | Expected | Observed |
| --- | --- | --- |
| Unique cards | 26 | 26 |
| Known sales | 8 | 8 |
| Threshold met | 565881147, 569864230 | 565881147, 569864230 |
| Supplemental | 137079103, 283733671, 350836106, 565218854, 572767613, 579440576 | 137079103, 283733671, 350836106, 565218854, 572767613, 579440576 |
| End reason | read_failure | read_failure |
| Detail queue after resending final receipt request | 8 | 8 |

The isolated browser saved five batches. A separate product tab then became active, which paused the extension with `window_unavailable`. The harness checked that no file had been exported before closing Chrome. After reopening the same temporary profile, it exported the persisted batches and imported the missing suffix for independent Worker databases with zero and four prior confirmations.

Odoo 19.0 ran three real post-install regression tests against an isolated PostgreSQL database named `term_accept`. All three passed. The tests exercise single-candidate import and repeated receipt handling using synthetic known-good product `shein-us:123`, primary-photo reuse and upgrade, and the new-task snapshot rollout boundary. Live SHEIN task evidence is tracked separately from these fixtures.
