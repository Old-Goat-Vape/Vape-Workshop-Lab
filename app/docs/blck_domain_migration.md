# BLCK domain migration (draft, live verification required)

The supplier announced blckflavour.co.za on December 14, 2026. This change centralizes the storefront origin and validates the structured catalogue before any writes. It preserves BLCK source keys, canonical flavour identities and existing database rows. A failed/empty first page, malformed payload, duplicate IDs, incompatible redirect or absent overlap with existing IDs fails closed. Known handles with changed product IDs require reconciliation. This is a guard, not proof that all individual variants survived migration; compare the complete feed against a copy of production before enabling. Partial runs and failed canonical binding refreshes are not successes. Historical records are not removed and old product URLs for missing records remain unchanged. Stale pricing UI and a full variant-by-variant migration report remain follow-up work.

The new endpoint could not be verified from the chat's network. Tests use existing local fixtures only; do not merge/deploy until actual public catalogue access and ID continuity have been checked with supplier permission. No production data has been accessed or modified.

## Read-only sandbox verification

Run from an isolated checkout of this branch with the existing application Python environment:

    python app/scripts/blck_migration_probe.py --db /var/lib/tvw/tvw_calculator.db

The source is opened read-only and copied into RAM using SQLite backup; the scraper runs twice using identical responses, and checks existing flavour/variant identities, new duplicate canonical identity groups, changes to other tables, repeat price history, foreign key violations and quick_check. The report does not dump user data. Review missing IDs and pricing before release; supplier absence is not a deletion signal. A catalogue that hits the pagination cap fails without writes. No live network test was completed in CI.
