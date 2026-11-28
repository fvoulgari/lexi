"""Ordinary deletion archives content without changing any learner history."""

from datetime import datetime, timezone

from sqlalchemy import select

from app.access import require_write
from app.models import VocabularyEntry


def delete_entries(db, ids):
    entries = list(
        db.scalars(
            select(VocabularyEntry)
            .where(VocabularyEntry.id.in_(ids))
            .execution_options(include_archived=True)
        )
    )
    for entry in entries:
        require_write(entry)
    archive_entries(entries)


def archive_entries(entries):
    archived_at = datetime.now(timezone.utc)
    for entry in entries:
        if entry.archived_at is None:
            entry.archived_at = archived_at
