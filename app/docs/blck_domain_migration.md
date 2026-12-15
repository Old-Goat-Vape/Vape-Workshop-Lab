# BLCK domain migration (draft, live verification required)

The supplier announced blckflavour.co.za on December 14, 2026. This change centralizes the storefront origin and validates the structured catalogue before any writes. It preserves BLCK source keys, canonical flavour identities and existing database rows. A failed/empty first page, malformed payload, duplicate IDs, incompatible redirect or absent overlap with existing IDs fails closed. Known handles with changed product IDs require reconciliation. This is a guard, not proof that all individual variants survived migration; compare the complete feed against a copy of production before enabling. Partial runs and failed canonical binding refreshes are not successes. Historical records are not removed and old product URLs for missing records remain unchanged. Stale pricing UI and a full variant-by-variant migration report remain follow-up work.

The new endpoint could not be verified from the chat's network. Tests use existing local fixtures only; do not merge/deploy until actual public catalogue access and ID continuity have been checked with supplier permission. No production data has been accessed or modified.

## Read-only sandbox verification

Run from an isolated checkout of this branch with the existing application Python environment:

    python app/scripts/blck_migration_probe.py --db /var/lib/tvw/tvw_calculator.db

The source is opened read-only and copied into RAM using SQLite backup; the scraper runs twice using identical responses, and checks existing flavour/variant identities, new duplicate canonical identity groups, changes to other tables, repeat price history, foreign key violations and quick_check. The report does not dump user data. Review missing IDs and pricing before release; supplier absence is not a deletion signal. A catalogue that hits the pagination cap fails without writes. No live network test was completed in CI.

## Superseding finding: WooCommerce, not Shopify

Server response to Shopify endpoint: HTTP 404 with WordPress API link. User-supplied public WooCommerce parent and variation responses (December 15, 2026) show parent 4472 and three variants 5956–5958. New read-only adapter parses explicit concentrate category, manufacturer, pack size, ZAR minor units, and stock flags; namespace IDs as woo:<id>. Parent SKU incorrectly refers to Acai, so SKU is not identity evidence. Fixture is a reduced transcription of these public samples; no user data. The Shopify writer/rehearsal on this branch is obsolete for the new storefront and must not be deployed. Bulk variation pagination, other categories, migration mapping, legacy price history linkage, database writer, stale pricing and canonical costing still require design and validation. No production data has changed.

### Bulk feed and read-only identity report

User confirmed variation collection HTTP 200, 1431 variations at per_page=10. WooCommerce documents 100 per page. Fetcher uses deterministic ascending ID pagination, validates total counts, page lengths, content type, duplicates, product types and redirect origin. A single collection cannot be considered valid if counts change or rows disappear. Full feed is not verified from CI. Run in isolated branch checkout: `python app/scripts/blck_woocommerce_probe.py --db /var/lib/tvw/tvw_calculator.db`. No database writes, no Flask startup. Reports matched, potential new, ambiguous, rejected and missing legacy identities, not an import plan. Only explicit flavour-concentrate category is parsed so far; other categories and legacy variant migration/costing remain pending.
