# Recover vocabulary left behind by an older Collection deletion

Use this procedure for one verified learner account and one unordered language
pair. The operation uses Vocabulary archival. Reviews, learning progress and
session records retain their existing identities. No schema migration is needed.

## 1. Verify the account and recovery point

Sign in as the affected learner and inspect the same-origin response from
`GET /api/auth/session` in the browser's Network panel. Take the UUID from
`account.id`. The profile UUID and display name identify different things.
Keep the account UUID and all inspection output in the protected operator
session.

Before applying changes, verify the selected production environment and a
recoverable PostgreSQL backup. Follow the [Railway backup and recovery runbook](railway-release.md#backups)
for a protected logical dump or manual snapshot. Review the candidate list
and obtain the learner's approval before applying it.

## 2. Inspect the current database without making changes

Before the new application image is installed, run the following in the existing
private-network PostgreSQL operator session, using its protected libpq settings.
Substitute the verified account UUID at the prompt.

```sql
\prompt 'Verified account UUID: ' account_id
BEGIN READ ONLY;
WITH scoped AS (
  SELECT v.id,
         v.visibility,
         EXISTS (SELECT 1 FROM collection_entries ce
                 WHERE ce.entry_id = v.id) AS membership,
         EXISTS (SELECT 1 FROM collection_entries ce
                 JOIN collections c ON c.id = ce.collection_id
                 WHERE ce.entry_id = v.id AND ce.publication_confirmed
                   AND c.owner_account_id = v.owner_account_id
                   AND c.visibility = 'published') AS publication_grant,
         EXISTS (SELECT 1 FROM collections c
                 WHERE c.id = v.source_collection_id) AS live_source,
         EXISTS (SELECT 1 FROM review_events r WHERE r.entry_id = v.id) AS reviews,
         EXISTS (SELECT 1 FROM learning_progress p WHERE p.entry_id = v.id)
           AS progress
  FROM vocabulary_entries v
  WHERE v.owner_account_id = :'account_id'::uuid AND v.archived_at IS NULL
    AND (v.source_language, v.target_language) IN (('da', 'en'), ('en', 'da'))
)
SELECT count(*) AS active_owned_pair_cards,
       count(*) FILTER (WHERE membership) AS with_membership,
       count(*) FILTER (WHERE publication_grant) AS with_publication_grant,
       count(*) FILTER (WHERE live_source) AS with_live_source,
       count(*) FILTER (WHERE reviews) AS with_reviews,
       count(*) FILTER (WHERE progress) AS with_progress,
       count(*) FILTER (WHERE visibility = 'private' AND NOT membership
                         AND NOT live_source) AS candidates,
       array_agg(id ORDER BY id) FILTER (WHERE visibility = 'private'
                                        AND NOT membership AND NOT live_source)
         AS candidate_ids
FROM scoped;
ROLLBACK;
```

These are candidates for review. Collectionless cards can be legitimate. The
tool protects the original Italian–Greek pair, any card with a remaining
Collection reference or live source, and cards outside the supplied account
and pair.

## 3. Generate and review the executable dry-run report

After the new application image is available, enter the application container
using the existing Railway private-network procedure.

```sh
railway ssh --project "$LEXI_PROJECT" --environment "$LEXI_ENVIRONMENT" --service "$LEXI_APP_SERVICE"
```

Inside the container, from its application directory:

```sh
cd /app/backend
umask 077
read -r ACCOUNT_ID
python -m app.cleanup_orphaned_vocabulary --account-id "$ACCOUNT_ID" --pair en da \
  > /tmp/lexi-orphans-reviewed.json
python -m json.tool /tmp/lexi-orphans-reviewed.json
```

The command runs in a read-only transaction by default. Compare
`active_before`, the membership and history counts, `protected_count`,
and `candidate_ids` with the incident. Review every candidate and remove
any ID you do not approve from the protected JSON report. A card with
historical reviews can still be a candidate because archival retains history.

## 4. Apply the approved report and verify

After the learner approves the dry-run results, run this in the same protected
operator session and Railway application container:

```sh
python -m app.cleanup_orphaned_vocabulary --account-id "$ACCOUNT_ID" --pair en da \
  --apply-reviewed /tmp/lexi-orphans-reviewed.json
python -m app.cleanup_orphaned_vocabulary --account-id "$ACCOUNT_ID" --pair en da
```

Apply locks the reviewed cards and rechecks scope, visibility, source and
memberships before archiving. The result reports `archived_ids`, `active_after`
and how many approved IDs were skipped. Repeating the same approved report
does not archive cards again or include newly discovered candidates.

Repeat the read-only SQL or dry run. In the learner's authenticated session,
verify `GET /api/practice/available-pairs` and
`GET /api/profiles/<profile-id>/progress`. Each archived card that was visible
to the learner reduces their active vocabulary count by one. English–Danish
disappears from Practice only when no eligible cards for the pair remain,
including accessible shared cards. Historical review totals remain intact.

Vocabulary also supports **Select cards → Archive selected**. Use that only
for individually verified cards. The current Vocabulary filters cannot isolate
all collectionless cards by language pair, so the scoped runbook is safer for
a large mixed notebook.
