# TVW Sensory Lab — unified architecture and prototype contract

Status: proposed architecture, prototype only. The existing Beta 0.1 is merged; Beta 0.2 PR #71 remains a separate draft. This branch is based on that draft and does not change runtime application code.

## Goal

One sensory language for concentrate tests and complete recipe evaluations. The notebook should be easy to revise and extend. Record reported experience, not universal concentrate properties. Keep the personal notebook private by default and never silently publish an observation or use it as shared evidence. This system is not an inhalation safety assessment.

## Vocabulary

Independent permanent IDs for sensory descriptors, reusable character modifiers, sensory dimensions, functional roles, interactions and associations. Preserve historical IDs when labels or placement change. All relevant modifiers and roles may be applied across descriptor families. Keep identity, character, taste, perceived mouthfeel, sensation, enjoyment, intention, contribution and recognisability independent. Distinguish missing from explicitly assessed absence. Record perceived wetness rather than actual moisture; candy-like character rather than verified sugar content. Proposed vocabulary governance: moderated additions, duplicate review, aliases and non-destructive revisions; existing community approvals must be reconciled before adding equivalent built-in terms.

## Observation contract

- Subject type: exact catalogue concentrate, exact recipe version, or ingredient occurrence in that version. Prototype uses illustrative IDs and text, not real catalogue references.
- Stable observation ID with immutable revision snapshots and owner ID in production.
- Optional prior observation link for a distinct later evaluation; preserve context and separate observation dates. Copy-forward is an editable draft, not a new independent confirmation. Clear unassessed inherited ratings.
- Intended profile/role and reported observations separate. Descriptors have independent modifier IDs and intensity. Overall sensory dimensions remain independent.
- Context: date, exact concentrate and formulation IDs, batch/version and test conditions if known; references and comparison observations linked by ID in production.
- Functional report: intended and observed role, target characteristic, perceived magnitude and recognisability, direction or transformation, unwanted effects, outcome, evidence and context. These can be repeated per ingredient. Never infer actual contribution from recipe membership.
- Corrections or additions create revisions of the same observation, not additional evidence; a genuine later assessment creates a distinct linked observation. Restoring a revision creates another revision. Original records stay available.
- Recipe version changes must not overwrite earlier sensory evidence. Intended and observed recipe identity are separate. No assumption that recipe profiles equal the sum of their ingredient profiles.

## Evidence rules

Owner-scoped private records; explicit snapshot sharing and optional aggregation only. Keep personal reports, external attributed reviews, historical usage statistics, direct comparisons and derived summaries separate. Trace every derived claim to source and exact context; repeated revisions and copied reviews are not independent evidence. Missing or conflicting observations remain visible. No inferred causal effects or universal recommendation from co-occurrence. Summaries rebuildable; original records authoritative. No invented numerical ratings for qualitative reports. Production persistence requires authorization, validation, CSRF, transaction boundaries, stale-revision detection, export and migration tests.

## UX

One editor with Quick, Advanced and Research modes. Hiding advanced fields must not delete their data. Existing notebook opens on the latest relevant observation with an edit action. Re-evaluate copies appropriate fields into an unsaved linked draft, resets observation-specific context and prompts explicit reassessment; independent evaluation starts blank. Revision history enables viewing and restoration. User is warned before abandoning unsaved changes. Shared editor reused for recipes rather than a second wheel.

## Design fixtures (reported examples, not universal properties)

| Example | Required distinction |
|---|---|
| FLV Alpine Strawberry / Yogi the Pink Bear | Wild strawberry, jammy character, reported sensitivity and dominance; individual note vs recipe context. |
| Cheesecake (unspecified) | Fullness without recognisable cheesecake identity; do not assume every product behaves alike. |
| Cactus (unspecified) | Perceived wetness vs recognisable identity; report context and exact product when known. |
| Cucumber (unspecified) | Shared functional vocabulary across different identities. |
| CAP Super Sweet | General sweetness distinguished from sugar-like character. |
| FLV Sweetness | Reported contextual differences and dry note. |
| Pop-It | Reported candy/lollipop-like fruit transformation, no assumed cause beyond report. |
| The One That Knocks – Blue Edition | Intended abstract blue association; experienced profile not supplied. |

## Prototype acceptance checklist

1. Open the standalone HTML file in a current browser. No installation, server access or production database is required.
2. Select Fruit > Berry > Strawberry > Wild / Alpine strawberry; search for another family and add a descriptor. Apply the same modifier independently to both and set distinct intensities.
3. Switch to Quick and back; advanced values remain. Set a rating to None and another to Not assessed; verify different exported values.
4. Edit an existing record and save. The stable observation ID remains unchanged and revision count increments. Reload and check persistence.
5. View an earlier revision and restore it. Save creates a new revision, not a new observation.
6. Re-evaluate; inherited fields remain editable, context/date/outcome reset, confirm reassessment. Save creates a distinct linked record. Start blank creates an unlinked record.
7. Open the example recipe and record an observed profile independently of its intention. Switch demo version; earlier version stays unchanged. Add multiple functional reports.
8. Switch subject with an unsaved edit; cancel and verify draft remains. Export JSON and inspect IDs, revisions and context.
9. Test desktop and mobile layout, keyboard navigation, disabled storage fallback and empty states.

## Roadmap and scope

0.1 wheel and descriptor governance; 0.2 shared modifiers and descriptor details, modifier governance and regression testing; 0.3 shared living observation editor and real recipe version records; 0.4 functional reports and richer sensory dimensions; 0.5 comparisons; 0.6 reference and temporal context; 0.7 ingredient relationship evidence; 0.8 consent-based community aggregation; 0.9 evidence interpretation; 1.0 integration. Prototype demonstrates selected pieces of 0.2–0.5, not a production implementation. It does not implement moderation, real account isolation, database migration, real ingredient IDs, comparative statistics or the Knowledge Engine. No recipe generation or concentration advice.

## Validation status

Three pure state-model checks executed during creation: edit retains ID and earlier revision, linked re-evaluation creates separate record with prior link, cross-subject edit is rejected. Browser tests and production Flask integration not yet executed. Use the acceptance checklist before implementing the production data layer.
