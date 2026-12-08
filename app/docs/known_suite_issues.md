# Known calculator-suite issues on main

Recorded during the mixer-rank release check. These failures are already present on `origin/main` (`3524c2c`, merge of PR #90) when the suite runs with lab modules and startup scrapers off.

Environment used for the comparison:

- Disposable SQLite via `DATABASE_PATH` and `TVW_LOCAL_DATA_DIR` (not OneDrive, not the production database)
- `TVW_ENABLE_LAB_MODULES=false`
- `VC_IMPORT_WORKER_ENABLED=false`
- `RUN_STARTUP_BLCK_SYNC`, `RUN_STARTUP_CLYROLINX_SYNC`, `RUN_STARTUP_VC_SYNC`, `RUN_STARTUP_IDENTITY_BACKFILL`, and `RUN_STARTUP_MONTHLY_CATCHUP` set to `false`

They are not regressions from `feature/mixer-rank-profile` or `feature/achievement-cabinet`. Assertions were not changed to hide them.

## Same failure text on main

| Test | Result on main | Why |
| --- | --- | --- |
| `tests.test_guided_mix_start_perf.GuidedMixStartPerfTests.test_create_session_is_fast_and_minimal` | Fail. `result_json` is 3925 bytes, limit is 2500. | The guided-mix start payload is already over the limit on main. Timing and SQL limits were not the failure. |
| `tests.test_lab_refresh.LabRefreshTests.test_lab_return_link_and_admin_controls` | Error. `BuildError` for `library.index`. | The lab header links to the catalogue. That blueprint is registered only when lab modules are on. With lab modules on, the same test then looks for the word Inventory. The header on main already says Catalogue. |
| `tests.test_lab_supplier_prices.SupplierPriceTests.test_upload_review_and_access` | Fail. 404 instead of 403. | `/lab/supplier-prices` is not registered while lab modules are off. |
| `tests.test_lab_supplier_prices.SupplierPriceTests.test_supplier_catalogue_lists_available_packs_without_stock` | Fail. 404 instead of 200. | Same unregistered supplier-price blueprint. |

Other supplier-price tests that request `/lab/supplier-prices` or render a production-job page fail for the same reason. On a full discover they surface as 404 assertion failures, or as `BuildError: supplier_prices.index`, once an earlier test has registered the production-jobs blueprint and the page starts rendering. The missing route is the lab-off safety setting, not rank or achievement behaviour.

## Windows console encoding

On this machine Python's default text encoding is cp1252.

- `tests.test_pauly_feedback.CompletionDisplayTests` cannot read `tvw_guided_mix_session.html` (`UnicodeDecodeError` at byte `0x90`). The template is UTF-8 on main.
- `tests.test_pauly_feedback.PaulyFeedbackTests.test_help_create_overrides_private_and_is_discovered` sends an inline script containing `★` to `node --check`. The stdin writer dies, and `node --check` waits. That is a hang, not a product timeout. The same character is in the recipe-detail script on main.

## How the rank branch treats them

`feature/mixer-rank-profile` (`6b922ac` and later) mounts those lab blueprints inside the lab-focused tests and reads the Pauly templates as UTF-8, so those checks can run their real assertions. The nav check expects Catalogue, which is the label already on main. The guided-mix payload size failure is unchanged. Main itself is unchanged.

## Not a product failure

`tests.test_recipe_sharing.RecipeSharingTests.test_editor_can_save_version_but_cannot_publish_or_change_sharing` returned 302 inside one full discover and passed when run on its own. It is suite-order pollution. It is not listed as a standing main failure.
