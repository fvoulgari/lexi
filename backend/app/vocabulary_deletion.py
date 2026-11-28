"""Ordinary deletion archives content without changing any learner history."""

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select

from app.access import collection_grant, require_write
from app.models import Collection, CollectionEntry, VocabularyEntry


def delete_entries(db, ids):
    entries = list(
        db.scalars(
            select(VocabularyEntry)
            .where(VocabularyEntry.id.in_(ids))
            .order_by(VocabularyEntry.id)
            .with_for_update(of=VocabularyEntry)
            .execution_options(include_archived=True)
        )
    )
    for entry in entries:
        require_write(entry)
    refs, collections = CollectionEntry.__table__, Collection.__table__
    foreign_reference = (
        select(refs.c.entry_id)
        .join(collections, collections.c.id == refs.c.collection_id)
        .where(
            refs.c.entry_id == VocabularyEntry.id,
            collections.c.owner_account_id.is_distinct_from(
                VocabularyEntry.owner_account_id
            ),
        )
        .exists()
    )
    if db.scalar(select(VocabularyEntry.id).where(
        VocabularyEntry.id.in_(ids),
        VocabularyEntry.archived_at.is_(None),
        (VocabularyEntry.visibility == "published")
        | collection_grant(VocabularyEntry)
        | foreign_reference,
    ).limit(1)):
        raise HTTPException(409, detail={
            "code": "shared_card_archive_blocked",
            "message": "A shared card still belongs to another learner's library.",
        })
    archive_entries(entries)


def archive_entries(entries):
    archived_at = datetime.now(timezone.utc)
    for entry in entries:
        if entry.archived_at is None:
            entry.archived_at = archived_at
