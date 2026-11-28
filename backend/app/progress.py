"""Review-history counts, independent of lasting mastery claims."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import String, case, cast, distinct, func, or_, select

from app.access import current_account
from app.models import (
    Collection,
    LearningProgress,
    Profile,
    ReviewEvent,
    VocabularyEntry,
)
from app.notebook import personal_vocabulary
from app.practice import difficult_progress
from app.registry import get_registry

RATINGS = ("again", "hard", "easy")


def progress_router(sessions, gate):
    router = APIRouter(prefix="/api/profiles", dependencies=[Depends(gate.require)])

    @router.get("/{profile_id}/progress")
    def progress(profile_id: UUID):
        with sessions() as db:
            if db.get(Profile, profile_id) is None:
                raise HTTPException(404, "Learner profile not found.")
            registry = get_registry()
            directions = tuple(registry.directions)
            history = ReviewEvent.profile_id == profile_id
            metrics = [
                func.count().label("total_reviews"),
                func.count(distinct(ReviewEvent.entry_id)).label("entries_practised"),
                *[
                    func.count().filter(ReviewEvent.rating == r).label(r)
                    for r in RATINGS
                ],
            ]

            def aggregate(*conditions):
                row = db.execute(select(*metrics).where(history, *conditions)).one()
                return output(row)

            def output(row):
                return {
                    "total_reviews": row.total_reviews,
                    "entries_practised": row.entries_practised,
                    "counts": {r: getattr(row, r) for r in RATINGS},
                }

            def breakdown(key):
                rows = db.execute(
                    select(key.label("key"), *metrics)
                    .where(
                        history,
                        ReviewEvent.entry_id.in_(
                            select(VocabularyEntry.id).execution_options(
                                include_archived=True
                            )
                        ),
                    )
                    .execution_options(include_archived=True)
                    .group_by(key)
                    .order_by(key)
                ).all()
                return [{"key": row.key, **output(row)} for row in rows]

            difficult = (
                difficult_progress(profile_id)
                .where(LearningProgress.direction.in_(directions))
                .with_only_columns(
                    LearningProgress.entry_id, LearningProgress.direction
                )
                .subquery()
            )
            reviewed_directions = set(db.scalars(
                select(ReviewEvent.direction).where(history).distinct()
            ))
            direction_rows = [
                {
                    "key": direction,
                    **aggregate(ReviewEvent.direction == direction),
                    "difficult_entries": db.scalar(
                        select(func.count())
                        .select_from(difficult)
                        .where(difficult.c.direction == direction)
                    ),
                }
                for direction in directions
                if registry.directions[direction].legacy
                or direction in reviewed_directions
            ]
            recent = db.execute(
                select(
                    ReviewEvent.session_id,
                    func.max(ReviewEvent.created_at).label("last_reviewed_at"),
                    func.array_agg(distinct(ReviewEvent.direction)).label("directions"),
                )
                .where(history)
                .group_by(ReviewEvent.session_id)
                .order_by(
                    func.max(ReviewEvent.created_at).desc(), ReviewEvent.session_id
                )
                .limit(1)
            ).first()
            recent_session = None
            if recent:
                summary = aggregate(ReviewEvent.session_id == recent.session_id)
                recent_session = {
                    "id": str(recent.session_id),
                    "last_reviewed_at": recent.last_reviewed_at.isoformat(),
                    "directions": recent.directions,
                    **summary,
                    "remembered": (
                        summary["counts"]["hard"] + summary["counts"]["easy"]
                    )
                    / summary["total_reviews"]
                    * 100,
                }
            # Snapshot dimensions retain the classification used during practice.
            snapshot_unit_id = ReviewEvent.snapshot["unit"]["id"].as_string()
            own_unit = (
                select(Collection.id)
                .where(
                    Collection.owner_account_id == current_account().id,
                    or_(
                        cast(Collection.id, String) == snapshot_unit_id,
                        cast(Collection.source_unit_id, String) == snapshot_unit_id,
                    ),
                    Collection.source_unit_code
                    == ReviewEvent.snapshot["unit"]["code"].as_string(),
                    Collection.source_unit_title
                    == ReviewEvent.snapshot["unit"]["title"].as_string(),
                )
                .correlate(ReviewEvent)
                .exists()
            )
            unit = case(
                (
                    own_unit,
                    ReviewEvent.snapshot["unit"]["code"].as_string(),
                ),
                else_=None,
            )
            unit_title = case(
                (
                    own_unit,
                    ReviewEvent.snapshot["unit"]["title"].as_string(),
                ),
                else_=None,
            )
            unit_rows = db.execute(
                select(unit.label("key"), unit_title.label("title"), *metrics)
                .where(history, ReviewEvent.entry_id.in_(select(VocabularyEntry.id)))
                .execution_options(include_archived=True)
                .group_by(unit, unit_title)
                .order_by(unit, unit_title)
            ).all()
            return {
                "vocabulary_count": db.scalar(
                    select(func.count()).select_from(VocabularyEntry).where(personal_vocabulary())
                ),
                **aggregate(),
                "difficult_entries": db.scalar(
                    select(func.count(distinct(difficult.c.entry_id)))
                ),
                "directions": direction_rows,
                "word_types": breakdown(ReviewEvent.snapshot["word_type"].as_string()),
                "units": [
                    {"key": row.key, "title": row.title, **output(row)}
                    for row in unit_rows
                ],
                "recent_session": recent_session,
            }

    return router
