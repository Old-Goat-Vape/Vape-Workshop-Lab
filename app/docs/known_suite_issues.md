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

## Bounded regression: six failures, same text on main `3524c2c`

Final bounded run (per module, not a full discover) on `feature/achievement-cabinet` at `8dbd261`. That commit already contained the mixer-rank commits through `19b9e43`. Lab modules and startup scrapers were off, same environment as above. Comparison base: `origin/main` `3524c2c`. Each failure below failed the same way on that main commit. Assertion text was not weakened.

Totals: 72 modules, 667 defined tests run once, 661 passed, 6 failed, 0 timeouts, 0 hangs. Failing modules: `test_guided_mix_start_perf`, `test_rally_costing_integration`, `test_recipe_profiles`.

| Test | Result | Assertion (unchanged) | Same on main `3524c2c` |
| --- | --- | --- | --- |
| `tests.test_guided_mix_start_perf.GuidedMixStartPerfTests.test_create_session_is_fast_and_minimal` | FAIL | `AssertionError: 3925 not less than 2500 : result_json still heavy: 3925 bytes` | Yes. Guided-mix `result_json` is 3925 bytes; the limit is 2500. |
| `tests.test_recipe_profiles.ProfileIntegrationTests.test_startup_runs_backfill_once_for_existing_recipes` | FAIL | `AssertionError: '[]' != '["Cream"]'` | Yes. Recipe-profile backfill runs only when `TVW_ENABLE_LAB_MODULES` is true, so the stored profiles stay `[]`. |
| `tests.test_recipe_profiles.ProfileIntegrationTests.test_lab_preview_apply_and_token_protection` | FAIL | `AssertionError: 404 != 200` | Yes. The lab recipe-profile preview route is not registered while lab modules are off. |
| `tests.test_rally_costing_integration.RallyCostingIntegrationTests.test_new_workshop_recipe_appears_in_lab_picker_immediately` | ERROR | `BuildError: Could not build url for endpoint 'recipes.cost_calculator'` | Yes. Recipe detail render calls `recipes.cost_calculator` while the recipes blueprint is not registered. |
| `tests.test_rally_costing_integration.RallyCostingIntegrationTests.test_lab_cost_calculator_accepts_deep_link_ids` | FAIL | `AssertionError: 404 != 200` | Yes. The cost-calculator route is not registered with lab modules off. |
| `tests.test_rally_costing_integration.RallyCostingIntegrationTests.test_private_recipe_not_visible_to_ordinary_member` | FAIL | `AssertionError: 404 not found in (302, 403)` | Yes. Same missing lab route, so the denial check sees 404 instead of 302 or 403. |

## Windows console encoding

On this machine Python's default text encoding is cp1252.

- `tests.test_pauly_feedback.CompletionDisplayTests` cannot read `tvw_guided_mix_session.html` (`UnicodeDecodeError` at byte `0x90`). The template is UTF-8 on main.
- `tests.test_pauly_feedback.PaulyFeedbackTests.test_help_create_overrides_private_and_is_discovered` sends an inline script containing `★` to `node --check`. The stdin writer dies, and `node --check` waits. That is a hang, not a product timeout. The same character is in the recipe-detail script on main.

## How the rank branch treats them

`feature/mixer-rank-profile` (`6b922ac` and later) mounts those lab blueprints inside the lab-focused tests and reads the Pauly templates as UTF-8, so those checks can run their real assertions. The nav check expects Catalogue, which is the label already on main. The guided-mix payload size failure is unchanged. Main itself is unchanged.

## Not a product failure

`tests.test_recipe_sharing.RecipeSharingTests.test_editor_can_save_version_but_cannot_publish_or_change_sharing` returned 302 inside one full discover and passed when run on its own. It is suite-order pollution. It is not listed as a standing main failure.
