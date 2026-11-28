"""Atomic operations on explicitly selected shared vocabulary cards."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select

from app.access import current_account, require_write
from app.filters import vocabulary_conditions
from app.languages import pair_mismatch_message, same_pair
from app.models import Collection, CollectionEntry, VocabularyEntry
from app.notebook import sync_collection_card
from app.schemas import VocabularyBulk, WordType
from app.vocabulary_deletion import delete_entries


def vocabulary_bulk_router(sessions, gate):
    router = APIRouter(prefix="/api/vocabulary", dependencies=[Depends(gate.require)])

    @router.get("/selection")
    def selection(
        q: str = Query("", max_length=500),
        unit_ids: list[UUID] = Query(default=[]),
        no_unit: bool = False,
        word_types: list[WordType] = Query(default=[]),
        tag_ids: list[UUID] = Query(default=[]),
        collection_id: UUID | None = None,
    ):
        with sessions() as db:
            conditions = vocabulary_conditions(
                q, unit_ids, no_unit, word_types, tag_ids
            )
            if collection_id is not None:
                if db.get(Collection, collection_id) is None:
                    raise HTTPException(404, "Collection not found.")
                conditions.append(
                    VocabularyEntry.id.in_(
                        select(CollectionEntry.entry_id).where(
                            CollectionEntry.collection_id == collection_id
                        )
                    )
                )
            ids = db.scalars(
                select(VocabularyEntry.id)
                .where(*conditions)
                .order_by(VocabularyEntry.id)
            ).all()
            return {"entry_ids": [str(id) for id in ids]}

    @router.post("/bulk", dependencies=[Depends(gate.check_csrf)])
    def bulk(body: VocabularyBulk):
        ids = set(body.entry_ids)
        with sessions.begin() as db:
            # Reviews and single-card deletion lock these same rows. Stable order
            # prevents deadlocks between overlapping bulk operations.
            selected = list(
                db.scalars(
                    select(VocabularyEntry)
                    .where(VocabularyEntry.id.in_(ids))
                    .order_by(VocabularyEntry.id)
                    .with_for_update(of=VocabularyEntry)
                ).all()
            )
            for entry in selected:
                require_write(entry)
            found = db.scalars(
                select(VocabularyEntry.id)
                .where(VocabularyEntry.id.in_(ids))
                .order_by(VocabularyEntry.id)
                .with_for_update(of=VocabularyEntry)
            ).all()
            missing = ids - set(found)
            if missing and body.action in {"move", "add_to_collection"}:
                raise HTTPException(
                    409,
                    {
                        "code": "bulk_missing",
                        "message": "Some selected cards no longer exist. "
                        "Select them again.",
                    },
                )
            if body.action == "add_to_collection":
                collection = db.scalar(
                    select(Collection)
                    .where(Collection.id == body.collection_id)
                    .with_for_update()
                )
                if (
                    collection is None
                    or collection.owner_account_id != current_account().id
                ):
                    raise HTTPException(403, "Choose a collection you own.")
                if collection.visibility != "private":
                    raise HTTPException(
                        409, "Add cards to a private collection before publishing it."
                    )
                mismatched = next(
                    (
                        entry
                        for entry in selected
                        if not same_pair(
                            entry.source_language,
                            entry.target_language,
                            collection.source_language,
                            collection.target_language,
                        )
                    ),
                    None,
                )
                if mismatched is not None:
                    raise HTTPException(
                        422,
                        pair_mismatch_message(
                            mismatched.source_language,
                            mismatched.target_language,
                            collection.source_language,
                            collection.target_language,
                        ),
                    )
                existing = set(
                    db.scalars(
                        select(CollectionEntry.entry_id).where(
                            CollectionEntry.collection_id == collection.id
                        )
                    )
                )
                position = (
                    db.scalar(
                        select(
                            func.coalesce(func.max(CollectionEntry.position), -1)
                        ).where(CollectionEntry.collection_id == collection.id)
                    )
                    + 1
                )
                for entry in selected:
                    if entry.id not in existing:
                        db.add(
                            CollectionEntry(
                                collection_id=collection.id,
                                entry_id=entry.id,
                                position=position,
                            )
                        )
                        position += 1
                    sync_collection_card(db, collection, entry.id)
            elif body.action == "move":
                raise HTTPException(422, "Choose a Collection to add cards.")
            else:
                blocked = missing
                if blocked:
                    raise HTTPException(
                        409,
                        {
                            "code": "bulk_blocked",
                            "message": "No cards were deleted. "
                            "Some selected cards are unavailable.",
                            "entry_ids": sorted(str(id) for id in blocked),
                        },
                    )
                delete_entries(db, ids)
            return {"count": len(ids), "action": body.action}

    return router
