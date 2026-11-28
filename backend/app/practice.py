"""Random queues retain their selected wording independently of library edits."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from random import shuffle
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_, select

from app.access import current_account, lock_owned_profile
from app.filters import category_conditions
from app.languages import (
    card_directions,
    direction_languages,
    same_pair,
    validate_card_direction,
)
from app.models import (
    Collection,
    CollectionEntry,
    LearningProgress,
    PracticeSession,
    ReviewEvent,
    SessionCard,
    Tag,
    VocabularyEntry,
)
from app.notebook import personal_collection, personal_vocabulary
from app.registry import get_registry
from app.schemas import RevealCard, ReviewCard, SessionCreate, VocabularyOutput


def difficult_progress(profile_id, direction=None):
    """Eligibility uses accepted reviews only, with no time-based decay."""
    query = select(LearningProgress).where(
        LearningProgress.profile_id == profile_id,
        LearningProgress.entry_id.in_(
            select(VocabularyEntry.id).where(personal_vocabulary())
        ),
        LearningProgress.reviews > 0,
        LearningProgress.weight > 0,
        LearningProgress.weighted_sum >= 0.5 * LearningProgress.weight,
    )
    if direction is not None:
        query = query.where(LearningProgress.direction == direction)
    return query


def practice_availability_router(sessions, gate):
    """Permission-scoped summary of pairs with at least one eligible card."""

    router = APIRouter(prefix="/api/practice", dependencies=[Depends(gate.require)])

    @router.get("/available-pairs")
    def available_pairs():
        with sessions() as db:
            # No collection join: a card shared through several collections must
            # still be counted once. ORM visibility scoping applies here, so
            # private, archived and revoked references cannot create an option.
            rows = db.execute(
                select(
                    VocabularyEntry.source_language.label("source"),
                    VocabularyEntry.target_language.label("target"),
                    func.count(VocabularyEntry.id).label("card_count"),
                )
                .where(personal_vocabulary())
                .group_by(
                    VocabularyEntry.source_language, VocabularyEntry.target_language
                )
                .order_by(
                    VocabularyEntry.source_language, VocabularyEntry.target_language
                )
            ).all()

        registry = get_registry()
        totals = {}
        for row in rows:
            try:
                first, second = registry.validate_pair(row.source, row.target)
                directions = list(registry.pair_directions(first, second))
            except ValueError:
                continue
            if not (registry.catalogued(first) and registry.catalogued(second)):
                continue
            key = f"{first}-{second}"
            pair = totals.setdefault(
                key,
                {
                    "key": key,
                    "languages": [first, second],
                    "directions": directions,
                    "card_count": 0,
                },
            )
            pair["card_count"] += row.card_count
        return {"pairs": list(totals.values())}

    return router


def directions_by_entry(rows):
    result = defaultdict(set)
    for entry_id, direction in rows:
        result[entry_id].add(direction)
    return result


def assign_directions(selected, directions):
    """Balance interchangeable directions around the required ones."""
    order = list(directions)
    shuffle(order)
    totals = Counter(
        next(iter(allowed)) for _, allowed in selected if len(allowed) == 1
    )
    assigned = []
    for entry, allowed in selected:
        if len(allowed) == 1:
            direction = next(iter(allowed))
        else:
            direction = min(
                (key for key in order if key in allowed), key=totals.__getitem__
            )
            totals[direction] += 1
        assigned.append((entry, direction))
    if len(directions) > 1:
        shuffle(assigned)
    return assigned


def mixed_entries(db, selection, profile_id, directions, size, difficult):
    """Largest remainders; ties prefer difficult, recent, then random."""
    entries = list(db.scalars(selection.order_by(func.random())).all())
    count = min(size, len(entries)) if size is not None else len(entries)
    quotas = [count * percent // 10 for percent in (4, 3, 3)]
    priority = sorted(range(3), key=lambda i: (-(count * (4, 3, 3)[i] % 10), i))
    for i in priority[: count - sum(quotas)]:
        quotas[i] += 1
    now = datetime.now(timezone.utc)
    recent = directions_by_entry(
        db.execute(
            select(LearningProgress.entry_id, LearningProgress.direction).where(
                LearningProgress.profile_id == profile_id,
                LearningProgress.direction.in_(directions),
                LearningProgress.reviews > 0,
                LearningProgress.last_reviewed_at >= now - timedelta(days=7),
                LearningProgress.last_reviewed_at <= now,
            )
        )
    )
    selected = []
    used = set()
    for pool, quota in ((difficult, quotas[0]), (recent, quotas[1])):
        candidates = [e for e in entries if e.id in pool and e.id not in used]
        chosen = candidates[:quota]
        selected.extend((entry, pool[entry.id]) for entry in chosen)
        used.update(e.id for e in chosen)
    selected.extend((e, directions) for e in entries if e.id not in used)
    selected = selected[:count]
    shuffle(selected)
    return selected


def practice_router(sessions, gate):
    router = APIRouter(prefix="/api/sessions", dependencies=[Depends(gate.require)])
    writes = [Depends(gate.check_csrf)]

    def metadata_permissions(db, snapshots):
        unit_ids, tag_ids = set(), set()

        def parse_id(value):
            try:
                return UUID(str(value))
            except ValueError, TypeError:
                return None

        for snapshot in snapshots:
            unit = snapshot.get("unit")
            if isinstance(unit, dict):
                unit_ids.add(parse_id(unit.get("id")))
            for tag in snapshot.get("tags") or []:
                if isinstance(tag, dict):
                    tag_ids.add(parse_id(tag.get("id")))
        unit_ids.discard(None)
        tag_ids.discard(None)
        units = (
            db.scalars(
                select(Collection).where(
                    Collection.owner_account_id == current_account().id,
                    or_(
                        Collection.id.in_(unit_ids),
                        Collection.source_unit_id.in_(unit_ids),
                    ),
                )
            ).all()
            if unit_ids
            else []
        )
        tags = (
            dict(
                db.execute(
                    select(Tag.id, Tag.name).where(
                        Tag.owner_account_id == current_account().id,
                        Tag.id.in_(tag_ids),
                    )
                ).all()
            )
            if tag_ids
            else {}
        )
        return units, tags

    def safe_snapshot(snapshot, permissions):
        # Metadata has its own access rules, independent of card ownership.
        units, tags = permissions
        redacted = dict(snapshot)
        unit = snapshot.get("unit")
        permitted = isinstance(unit, dict) and any(
            str(unit.get("id")) in (str(group.id), str(group.source_unit_id))
            and unit.get("code") == group.source_unit_code
            and unit.get("title") == group.source_unit_title
            for group in units
        )
        redacted["unit"] = unit if permitted else None
        redacted["tags"] = [
            tag
            for tag in (snapshot.get("tags") or [])
            if isinstance(tag, dict)
            and any(
                str(tag_id) == str(tag.get("id")) and name == tag.get("name")
                for tag_id, name in tags.items()
            )
        ]
        redacted.pop("unit_id", None)
        redacted.pop("practice_direction", None)
        redacted.pop("practice_direction_mode", None)
        return redacted

    def require_profile(db, profile_id):
        return lock_owned_profile(db, profile_id)

    def find_session(db, session_id):
        session = db.get(PracticeSession, session_id)
        if session is None:
            raise HTTPException(404, "Practice session not found.")
        require_profile(db, session.profile_id)
        return session

    def session_output(db, session, reviewed=()):
        cards = db.scalars(
            select(SessionCard)
            .where(SessionCard.session_id == session.id)
            .order_by(SessionCard.position)
        ).all()
        visible_ids = set(
            db.scalars(
                select(VocabularyEntry.id).where(
                    VocabularyEntry.id.in_([c.entry_id for c in cards if c.entry_id]),
                    personal_vocabulary(),
                )
            ).all()
        )
        readable_owners = dict(
            db.execute(
                select(VocabularyEntry.id, VocabularyEntry.owner_account_id)
                .where(
                    VocabularyEntry.id.in_([c.entry_id for c in cards if c.entry_id])
                )
                .execution_options(include_archived=True)
            ).all()
        )
        permissions = metadata_permissions(db, [c.snapshot for c in cards])
        return {
            "id": str(session.id),
            "profile_id": str(session.profile_id),
            "direction": session.direction,
            "direction_mode": cards[0].snapshot.get("practice_direction_mode", "fixed")
            if cards
            else "fixed",
            "requested_size": session.requested_size,
            "available": session.available,
            "active_count": sum(c.entry_id in visible_ids for c in cards),
            "cards": [
                {
                    "position": c.position,
                    "reviewed": c.position in reviewed,
                    "direction": c.snapshot.get(
                        "practice_direction", session.direction
                    ),
                    "entry_id": str(c.entry_id) if c.entry_id in visible_ids else None,
                    "snapshot": safe_snapshot(c.snapshot, permissions)
                    if c.entry_id in readable_owners
                    else None,
                    "skipped": c.entry_id not in visible_ids,
                }
                for c in cards
            ],
        }

    @router.post("", status_code=201, dependencies=writes)
    def create(body: SessionCreate):
        with sessions.begin() as db:
            require_profile(db, body.profile_id)
            selection = select(VocabularyEntry).where(
                personal_vocabulary(),
                *category_conditions(
                    body.unit_ids, body.no_unit, body.word_types, body.tag_ids
                ),
            )
            collection_ids = set(body.collection_ids)
            if body.collection_id:
                collection_ids.add(body.collection_id)
            prompt, answer = direction_languages(body.direction)
            directions = (
                get_registry().pair_directions(prompt, answer)
                if body.direction_mode == "both"
                else (body.direction,)
            )
            selection = selection.where(
                (
                    (VocabularyEntry.source_language == prompt)
                    & (VocabularyEntry.target_language == answer)
                )
                | (
                    (VocabularyEntry.source_language == answer)
                    & (VocabularyEntry.target_language == prompt)
                )
            )
            if collection_ids:
                collections = list(
                    db.scalars(
                        select(Collection).where(
                            Collection.id.in_(collection_ids),
                            personal_collection(
                                Collection.__table__, current_account().id
                            ),
                        )
                    )
                )
                if len(collections) != len(collection_ids):
                    raise HTTPException(404, "Collection not found.")
                if any(
                    not same_pair(
                        c.source_language,
                        c.target_language,
                        prompt,
                        answer,
                    )
                    for c in collections
                ):
                    raise HTTPException(
                        422, "Collections must match the practice language pair."
                    )
                selection = selection.where(
                    VocabularyEntry.id.in_(
                        select(CollectionEntry.entry_id).where(
                            CollectionEntry.collection_id.in_(collection_ids)
                        )
                    )
                )
            eligible = difficult_progress(body.profile_id).where(
                LearningProgress.direction.in_(directions)
            )
            if body.mode == "difficult":
                qualifying = (
                    eligible.with_only_columns(
                        LearningProgress.entry_id,
                        func.array_agg(LearningProgress.direction).label("directions"),
                    )
                    .group_by(LearningProgress.entry_id)
                    .subquery()
                )
                selection = selection.join(
                    qualifying, qualifying.c.entry_id == VocabularyEntry.id
                )
            available = db.scalar(
                select(func.count()).select_from(selection.subquery())
            )
            if not available:
                raise HTTPException(
                    409,
                    detail={
                        "code": "no_difficult_entries"
                        if body.mode == "difficult"
                        else "no_matches",
                        "message": (
                            "No entries match. Clear filters or add vocabulary "
                            "and try again."
                        ),
                    },
                )
            if body.mode == "mixed":
                difficult = directions_by_entry(
                    db.execute(
                        eligible.with_only_columns(
                            LearningProgress.entry_id, LearningProgress.direction
                        ).where(
                            LearningProgress.entry_id.in_(
                                selection.with_only_columns(VocabularyEntry.id)
                            )
                        )
                    )
                )
                selected = mixed_entries(
                    db, selection, body.profile_id, directions, body.size, difficult
                )
            else:
                queue = selection.order_by(func.random()).limit(body.size)
                if body.mode == "difficult":
                    selected = db.execute(
                        queue.add_columns(qualifying.c.directions)
                    ).all()
                else:
                    selected = [(entry, directions) for entry in db.scalars(queue)]
            session = PracticeSession(
                profile_id=body.profile_id,
                direction=body.direction,
                requested_size=body.size,
                available=available,
            )
            db.add(session)
            db.flush()
            for position, (entry, direction) in enumerate(
                assign_directions(selected, directions)
            ):
                if direction not in card_directions(entry):
                    raise HTTPException(422, "Direction does not match this card.")
                snapshot = VocabularyOutput.model_validate(entry).model_dump(
                    mode="json"
                )
                if body.direction_mode == "both":
                    snapshot["practice_direction"] = direction
                    snapshot["practice_direction_mode"] = body.direction_mode
                # Keep the historical flat fields and add structured grammar so
                # structured-only languages remain visible during practice.
                # Existing snapshots are immutable and need no migration.
                source = entry.source_collection
                if (
                    source is not None
                    and source.owner_account_id == current_account().id
                    and source.source_unit_code
                ):
                    # Preserve the historical snapshot shape for migrated
                    # classifications. ORM visibility still hides private
                    # source Collections from other learners.
                    snapshot["unit"] = {
                        "id": str(source.source_unit_id or source.id),
                        "code": source.source_unit_code,
                        "title": source.source_unit_title,
                        "sort_order": source.source_unit_sort_order,
                        "card_count": 0,
                        "visibility": source.visibility,
                        "can_edit": False,
                    }
                db.add(
                    SessionCard(
                        session_id=session.id,
                        position=position,
                        entry_id=entry.id,
                        snapshot=snapshot,
                    )
                )
            db.flush()
            return session_output(db, session)

    @router.get("/{session_id}")
    def read(session_id: UUID):
        with sessions() as db:
            session = find_session(db, session_id)
            reviewed = set(
                db.scalars(
                    select(ReviewEvent.position).where(
                        ReviewEvent.session_id == session_id
                    )
                )
            )
            return session_output(db, session, reviewed)

    def locked_card(db, session_id, position):
        # All practice mutations lock the learner before the session, matching
        # profile deletion and session creation to avoid inverse-lock deadlocks.
        find_session(db, session_id)
        session = db.scalar(
            select(PracticeSession)
            .where(PracticeSession.id == session_id)
            .with_for_update()
        )
        if session is None:
            raise HTTPException(404, "Practice session not found.")
        card = db.get(SessionCard, (session_id, position))
        if card is None:
            raise HTTPException(404, "Session card not found.")
        return session, card

    def require_entry(db, card):
        entry = (
            db.scalar(
                select(VocabularyEntry)
                .where(VocabularyEntry.id == card.entry_id, personal_vocabulary())
                .with_for_update(of=VocabularyEntry)
            )
            if card.entry_id
            else None
        )
        if entry is None:
            raise HTTPException(
                409,
                detail={
                    "code": "entry_deleted",
                    "message": "This entry was deleted. Skip this card.",
                },
            )

    def validate_direction(card, direction):
        try:
            validate_card_direction(card.snapshot, direction)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    def event_output(db, event, permissions=None, accessible_ids=None):
        if accessible_ids is None:
            accessible = db.execute(
                select(VocabularyEntry.owner_account_id)
                .where(VocabularyEntry.id == event.entry_id)
                .execution_options(include_archived=True)
            ).first()
            accessible_ids = {event.entry_id} if accessible else set()
        if permissions is None:
            permissions = metadata_permissions(db, [event.snapshot])
        snapshot = (
            safe_snapshot(event.snapshot, permissions)
            if event.entry_id in accessible_ids
            else None
        )
        return {
            "id": str(event.id),
            "session_id": str(event.session_id),
            "position": event.position,
            "profile_id": str(event.profile_id),
            "entry_id": str(event.entry_id),
            "direction": event.direction,
            "rating": event.rating,
            "snapshot": snapshot,
            "created_at": event.created_at.isoformat(),
        }

    @router.post("/{session_id}/cards/{position}/reveal", dependencies=writes)
    def reveal(session_id: UUID, position: int, body: RevealCard):
        with sessions.begin() as db:
            _, card = locked_card(db, session_id, position)
            validate_direction(card, body.direction)
            require_entry(db, card)
            card.revealed_direction = body.direction
            return {"revealed": True}

    @router.post("/{session_id}/cards/{position}/reviews", dependencies=writes)
    def review(session_id: UUID, position: int, body: ReviewCard):
        with sessions.begin() as db:
            session, card = locked_card(db, session_id, position)
            validate_direction(card, body.direction)
            existing = db.scalar(
                select(ReviewEvent).where(
                    ReviewEvent.session_id == session_id,
                    ReviewEvent.position == position,
                )
            )
            if existing:
                if (
                    existing.rating != body.rating
                    or existing.direction != body.direction
                ):
                    raise HTTPException(
                        409, "This card already has a different accepted review."
                    )
                return event_output(db, existing)
            if card.revealed_direction != body.direction:
                raise HTTPException(409, "Reveal this answer before rating it.")
            require_entry(db, card)
            event = ReviewEvent(
                session_id=session_id,
                position=position,
                profile_id=session.profile_id,
                entry_id=card.entry_id,
                direction=body.direction,
                rating=body.rating,
                snapshot={
                    key: value
                    for key, value in card.snapshot.items()
                    if key not in ("practice_direction", "practice_direction_mode")
                },
            )
            db.add(event)
            db.flush()
            key = (session.profile_id, card.entry_id, body.direction)
            progress = db.get(LearningProgress, key)
            if progress is None:
                progress = LearningProgress(
                    profile_id=session.profile_id,
                    entry_id=card.entry_id,
                    direction=body.direction,
                    reviews=0,
                    again=0,
                    hard=0,
                    easy=0,
                    weighted_sum=0,
                    weight=0,
                    last_reviewed_at=event.created_at,
                )
                db.add(progress)
            progress.reviews += 1
            setattr(progress, body.rating, getattr(progress, body.rating) + 1)
            progress.weighted_sum = (
                progress.weighted_sum * 0.8
                + {"again": 1, "hard": 0.5, "easy": 0}[body.rating]
            )
            progress.weight = progress.weight * 0.8 + 1
            progress.last_reviewed_at = event.created_at
            return event_output(db, event)

    @router.get("/{session_id}/summary")
    def summary(session_id: UUID):
        with sessions() as db:
            find_session(db, session_id)
            events = db.scalars(
                select(ReviewEvent)
                .where(ReviewEvent.session_id == session_id)
                .order_by(ReviewEvent.position)
            ).all()
            counts = {
                rating: sum(e.rating == rating for e in events)
                for rating in ("again", "hard", "easy")
            }
            accessible_ids = set(
                db.scalars(
                    select(VocabularyEntry.id)
                    .where(VocabularyEntry.id.in_([e.entry_id for e in events]))
                    .execution_options(include_archived=True)
                ).all()
            )
            permissions = metadata_permissions(db, [e.snapshot for e in events])
            return {
                "total": len(events),
                "counts": counts,
                "remembered": (counts["hard"] + counts["easy"]) / len(events) * 100
                if events
                else 0,
                "needs_practice": [
                    event_output(db, e, permissions, accessible_ids)
                    for e in events
                    if e.rating != "easy"
                ],
            }

    return router
