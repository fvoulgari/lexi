"""Inspect and archive reviewed, account-owned orphan cards for one non-legacy pair."""

import argparse
import json
from pathlib import Path
from uuid import UUID

from sqlalchemy import select, text, tuple_

from app.config import Settings
from app.database import database
from app.models import (
    Account,
    Collection,
    CollectionEntry,
    Language,
    LearningProgress,
    ReviewEvent,
    VocabularyEntry,
)
from app.vocabulary_deletion import archive_entries


def inspect_orphans(db, account_id, pair, approved=None):
    if len(set(pair)) != 2 or set(pair) == {"it", "el"}:
        raise ValueError("Choose two distinct languages outside the legacy pair.")
    if db.get(Account, account_id) is None:
        raise ValueError("No account found for the supplied ID.")
    if set(db.scalars(select(Language.id).where(Language.id.in_(pair)))) != set(pair):
        raise ValueError("Both languages must be registered.")

    entry = VocabularyEntry
    scope = (
        entry.owner_account_id == account_id,
        entry.archived_at.is_(None),
        tuple_(entry.source_language, entry.target_language).in_([pair, pair[::-1]]),
    )
    locked_ids = set()
    if approved:
        # Lock before checking references so an add cannot race with archival.
        locked_ids.update(
            db.scalars(
                select(entry.id)
                .where(*scope, entry.id.in_(approved))
                .order_by(entry.id)
                .with_for_update(of=entry)
            )
        )

    rows = db.execute(
        select(
            entry,
            select(CollectionEntry.entry_id)
            .where(CollectionEntry.entry_id == entry.id)
            .exists(),
            select(CollectionEntry.entry_id)
            .join(Collection, Collection.id == CollectionEntry.collection_id)
            .where(
                CollectionEntry.entry_id == entry.id,
                CollectionEntry.publication_confirmed.is_(True),
                Collection.owner_account_id == account_id,
                Collection.visibility == "published",
            )
            .exists(),
            select(Collection.id)
            .where(Collection.id == entry.source_collection_id)
            .exists(),
            select(ReviewEvent.id).where(ReviewEvent.entry_id == entry.id).exists(),
            select(LearningProgress.entry_id)
            .where(LearningProgress.entry_id == entry.id)
            .exists(),
        )
        .where(*scope)
        .order_by(entry.id)
    ).all()
    candidates = [
        card
        for card, membership, _, source, _, _ in rows
        if card.visibility == "private" and not membership and not source
    ]
    archived = [card for card in candidates if card.id in locked_ids]
    archive_entries(archived)
    return {
        "account_id": str(account_id),
        "pair": sorted(pair),
        "active_before": len(rows),
        "with_membership": sum(row[1] for row in rows),
        "with_publication_grant": sum(row[2] for row in rows),
        "with_live_source": sum(row[3] for row in rows),
        "with_reviews": sum(row[4] for row in rows),
        "with_progress": sum(row[5] for row in rows),
        "candidate_ids": [str(card.id) for card in candidates],
        "candidate_count": len(candidates),
        "protected_count": len(rows) - len(candidates),
        "archived_ids": [str(card.id) for card in archived],
        "approved_not_archived": len(approved or ()) - len(archived),
        "active_after": len(rows) - len(archived),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account-id", required=True, type=UUID)
    parser.add_argument("--pair", required=True, nargs=2)
    parser.add_argument("--apply-reviewed", type=Path, metavar="DRY_RUN_JSON")
    args = parser.parse_args()
    pair = tuple(sorted(args.pair))
    approved = None
    try:
        if args.apply_reviewed:
            report = json.loads(args.apply_reviewed.read_text(encoding="utf-8"))
            if report["account_id"] != str(args.account_id) or report["pair"] != list(
                pair
            ):
                raise ValueError("The reviewed report must match the account and pair.")
            if report.get("mode") != "dry-run":
                raise ValueError("Use a reviewed dry-run report.")
            approved = {UUID(value) for value in report["candidate_ids"]}
        engine, sessions = database(Settings().database_url)
        try:
            with sessions.begin() as db:
                if approved is None:
                    db.execute(text("SET TRANSACTION READ ONLY"))
                result = inspect_orphans(db, args.account_id, pair, approved)
            result["mode"] = "dry-run" if approved is None else "apply"
            print(json.dumps(result, indent=2))
        finally:
            engine.dispose()
    except (ValueError, KeyError, OSError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
