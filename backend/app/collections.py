"""Ordered references with independent card ownership and explicit publication."""

import hashlib
import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.access import (
    collection_capabilities,
    collection_grant,
    current_account,
    require_same_scope,
    require_write,
)
from app.grammar import (
    GRAMMAR_FIELDS,
    apply_structured_input,
    card_grammar_fields,
    clean_grammar,
    gender_field_language,
    grammar_fields,
    invalid_grammar_fields,
    missing_gender_fields,
    sync_entry_grammar,
)
from app.languages import (
    card_slots,
    card_text,
    direction_languages,
    language_label,
    pair,
    pair_mismatch_message,
    same_pair,
)
from app.models import (
    Account,
    Collection,
    CollectionEntry,
    LearningProgress,
    NotebookCollectionExclusion,
    Profile,
    SavedCollection,
    Tag,
    VocabularyEntry,
)
from app.notebook import (
    active_membership,
    collection_card_ids,
    exclude_collection_cards,
    excluded_card,
    lock_notebook,
    restore_cards,
    sync_collection_card,
)
from app.schemas import Direction, EntryText, GrammarFields, TagOutput, WordType


class CollectionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=160)
    source_language: str = "el"
    target_language: str = "it"

    @model_validator(mode="after")
    def valid_pair(self):
        self.source_language, self.target_language = pair(
            self.source_language, self.target_language
        )
        if not self.name.strip():
            raise ValueError("Collection title is required.")
        return self


class CreateCollectionBody(CollectionBody):
    make_public: bool = False


class CollectionUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=160)
    source_language: str | None = None
    target_language: str | None = None

    @model_validator(mode="after")
    def valid_pair(self):
        if (self.source_language is None) != (self.target_language is None):
            raise ValueError("Provide both language IDs to change a collection pair.")
        if self.source_language is not None:
            self.source_language, self.target_language = pair(
                self.source_language, self.target_language
            )
        if not self.name.strip():
            raise ValueError("Collection title is required.")
        return self


class VisibilityBody(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)

    @field_validator("name")
    @classmethod
    def valid_name(cls, name):
        if name is not None and not name.strip():
            raise ValueError("Collection title is required.")
        return name.strip() if name is not None else None


class MembershipBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry_id: UUID
    confirm_private_ids: list[UUID] = []
    exposure_token: str = Field(default="", max_length=64)


class PublishBody(VisibilityBody):
    model_config = ConfigDict(extra="forbid")
    confirm_private_ids: list[UUID] = []
    preview_token: str = Field(default="", max_length=64)


class OrderBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry_ids: list[UUID] = Field(max_length=5000)


def reject_structured_grammar(errors):
    raise HTTPException(
        422,
        detail={
            "code": "invalid_input",
            "message": "; ".join(
                f"{error['path']}: {error['message']}" for error in errors
            ),
            "fields": [error["path"] for error in errors],
        },
    )


def grammar_fields_for(languages, word_type):
    if word_type is None:
        return set(GRAMMAR_FIELDS)
    return set(grammar_fields(languages, word_type))


def gender_message(fields):
    return "Choose the card's gender for: " + ", ".join(
        language_label(gender_field_language(field)) for field in fields
    )


class CardBody(GrammarFields):
    source_text: EntryText
    target_text: EntryText
    word_type: WordType = "expression"
    source_language: str | None = None
    target_language: str | None = None
    # Common fields are editable through the same schema-driven form for every
    # pair, including universal cards that have no grammar definition.
    tag_ids: list[UUID] = []
    confirm_exposure: bool = False

    @model_validator(mode="before")
    @classmethod
    def discard_incompatible_grammar(cls, values):
        return cls.clean_grammar_input(values)

    @field_validator("source_text", "target_text")
    @classmethod
    def valid_text(cls, value):
        if any(ord(c) == 0 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
            raise ValueError("Text contains invalid Unicode.")
        return value

    @model_validator(mode="after")
    def valid_languages(self):
        languages = ("it", "el")
        if self.source_language is not None or self.target_language is not None:
            pair(self.source_language, self.target_language)
            languages = (self.source_language, self.target_language)
        # Grammar exists only where a language definition and word type allow
        # it. Legacy columns outside this card's IDs are never accepted.
        for field in GRAMMAR_FIELDS:
            if field not in grammar_fields_for(languages, self.word_type):
                setattr(self, field, None)
        invalid = invalid_grammar_fields(self.model_dump(), languages)
        if invalid:
            raise ValueError(
                "Invalid grammar for: " + ", ".join(invalid) + "."
            )
        return self


class CardUpdate(CardBody):
    word_type: WordType | None = None
    withdraw: bool = False


def collection_router(sessions, gate):
    router = APIRouter(prefix="/api/collections", dependencies=[Depends(gate.require)])
    writes = [Depends(gate.check_csrf)]

    def find(db, collection_id, write=False):
        collection = db.scalar(
            select(Collection).where(Collection.id == collection_id).with_for_update()
            if write
            else select(Collection).where(Collection.id == collection_id)
        )
        if collection is None:
            raise HTTPException(404, "Collection not found.")
        if write and collection.owner_account_id != current_account().id:
            raise HTTPException(403, "Only the collection creator can change it.")
        return collection

    def cards(db, collection):
        return list(
            db.scalars(
                select(VocabularyEntry)
                .join(CollectionEntry, CollectionEntry.entry_id == VocabularyEntry.id)
                .where(CollectionEntry.collection_id == collection.id)
                .order_by(CollectionEntry.position)
            )
        )

    def card_token(card):
        return hashlib.sha256(
            json.dumps(
                [
                    str(card.id),
                    card_text(card, card.source_language),
                    card_text(card, card.target_language),
                    str(card.updated_at),
                ]
            ).encode()
        ).hexdigest()

    def shared_elsewhere(db, card, excluding=None):
        return bool(
            db.scalar(
                select(collection_grant(excluding=excluding))
                .select_from(VocabularyEntry)
                .where(VocabularyEntry.id == card.id)
            )
        )

    def card_output(db, card):
        return {
            "id": str(card.id),
            "source_language": card.source_language,
            "target_language": card.target_language,
            "source_text": card_text(card, card.source_language),
            "target_text": card_text(card, card.target_language),
            "word_type": card.word_type,
            **card_grammar_fields(card, (card.source_language, card.target_language)),
            "grammar": card.grammar,
            "visibility": card.visibility,
            "shared_via_collection": shared_elsewhere(db, card),
            "requires_confirmation": card.owner_account_id == current_account().id
            and card.visibility == "private",
            "can_edit": card.owner_account_id == current_account().id,
            "exposure_token": card_token(card),
            "notes": card.notes,
            "tags": [TagOutput.model_validate(tag) for tag in card.tags],
        }

    def set_card_tags(db, entry, tag_ids):
        tags = db.scalars(select(Tag).where(Tag.id.in_(set(tag_ids)))).all()
        if len(tags) != len(set(tag_ids)):
            raise HTTPException(
                422,
                detail={
                    "code": "invalid_input",
                    "message": "Choose existing tags.",
                    "fields": ["tag_ids"],
                },
            )
        for tag in tags:
            require_same_scope(entry, tag)
        entry.tags = tags

    def output(db, collection, *, saved=False, owner_name=None, notebook_hidden=False):
        accessible = cards(db, collection)
        references = list(
            db.scalars(
                select(CollectionEntry.entry_id).where(
                    CollectionEntry.collection_id == collection.id
                )
            )
        )
        readable = {e.id for e in accessible}
        return {
            "id": str(collection.id),
            "name": collection.title,
            "source_language": collection.source_language,
            "target_language": collection.target_language,
            "visibility": collection.visibility,
            **collection_capabilities(collection),
            "saved": saved,
            "notebook_hidden": notebook_hidden,
            "owner_name": owner_name,
            "entry_ids": [str(c.id) for c in accessible],
            "card_count": len(accessible),
            "unavailable_entry_ids": [str(e) for e in references if e not in readable]
            if collection.owner_account_id == current_account().id
            else [],
        }

    def preview_token(db, collection, private):
        payload = {
            "collection": output(db, collection),
            "private": [
                [
                    str(e.id),
                    card_text(e, e.source_language),
                    card_text(e, e.target_language),
                    str(e.updated_at),
                ]
                for e in sorted(private, key=lambda e: str(e.id))
            ],
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def exposures(db, collection):
        # Inspect every reference, including inaccessible/archived ones, without
        # returning hidden text. Publication fails closed rather than leaking it.
        ids = list(
            db.scalars(
                select(CollectionEntry.entry_id).where(
                    CollectionEntry.collection_id == collection.id
                )
            )
        )
        entries = list(
            db.scalars(
                select(VocabularyEntry)
                .where(VocabularyEntry.id.in_(ids))
                .with_for_update(of=VocabularyEntry)
            )
        )
        if len(entries) != len(ids):
            raise HTTPException(409, "Remove unavailable cards before publishing.")
        for entry in entries:
            if entry.visibility not in {"private", "published"}:
                raise HTTPException(
                    409, "Restricted cards cannot be published in a collection."
                )
        return [
            e
            for e in entries
            if e.visibility == "private"
            and e.owner_account_id == collection.owner_account_id
        ]

    def confirm_publication(db, collection, entries, confirmed):
        if {e.id for e in entries} != set(confirmed):
            raise HTTPException(
                409, "Review and confirm the current private cards before publishing."
            )
        for entry in entries:
            reference = db.get(CollectionEntry, (collection.id, entry.id))
            reference.publication_confirmed = True

    @router.get("")
    def listing(
        source_language: str | None = None,
        target_language: str | None = None,
        published: bool = False,
    ):
        with sessions() as db:
            query = select(Collection).order_by(Collection.title, Collection.id)
            if source_language is not None or target_language is not None:
                try:
                    a, b = pair(source_language, target_language)
                except ValueError as error:
                    raise HTTPException(422, str(error)) from None
                query = query.where(
                    Collection.source_language == a, Collection.target_language == b
                )
            if published:
                query = query.where(Collection.visibility == "published")
            account_id = current_account().id
            visible_collections = list(db.scalars(query))
            saved_ids = set(
                db.scalars(
                    select(SavedCollection.collection_id).where(
                        SavedCollection.account_id == account_id
                    )
                )
            )
            hidden_ids = set(db.scalars(
                select(NotebookCollectionExclusion.collection_id).where(
                    NotebookCollectionExclusion.account_id == account_id
                )
            ))
            owner_ids = {
                c.owner_account_id
                for c in visible_collections
                if c.visibility == "published" and c.owner_account_id != account_id
            }
            accounts, profiles = Account.__table__, Profile.__table__
            # Only public Collection authors' display names are exposed here.
            owners = (
                dict(
                    db.execute(
                        select(accounts.c.id, profiles.c.display_name)
                        .join(profiles, accounts.c.profile_id == profiles.c.id)
                        .where(accounts.c.id.in_(owner_ids))
                    ).all()
                )
                if owner_ids
                else {}
            )
            return [
                output(
                    db,
                    c,
                    saved=c.id in saved_ids,
                    notebook_hidden=c.id in hidden_ids,
                    owner_name=owners.get(c.owner_account_id),
                )
                for c in visible_collections
            ]

    @router.put("/{collection_id}/saved", status_code=204, dependencies=writes)
    def save_reference(collection_id: UUID):
        with sessions.begin() as db:
            account_id = current_account().id
            lock_notebook(db, account_id)
            collection = db.scalar(
                select(Collection)
                .where(
                    Collection.id == collection_id, Collection.visibility == "published"
                )
                .with_for_update(read=True)
            )
            if collection is None:
                raise HTTPException(404, "Collection not found.")
            if collection.owner_account_id == account_id:
                raise HTTPException(422, "You already own this collection.")
            db.execute(
                insert(SavedCollection)
                .values(account_id=account_id, collection_id=collection_id)
                .on_conflict_do_nothing(
                    index_elements=[
                        SavedCollection.account_id,
                        SavedCollection.collection_id,
                    ]
                )
            )
            restore_cards(db, account_id, collection_card_ids(collection_id))

    @router.delete("/{collection_id}/saved", status_code=204, dependencies=writes)
    def remove_reference(collection_id: UUID):
        with sessions.begin() as db:
            account_id = current_account().id
            lock_notebook(db, account_id)
            removed = db.execute(
                delete(SavedCollection).where(
                    SavedCollection.account_id == account_id,
                    SavedCollection.collection_id == collection_id,
                ).returning(SavedCollection.collection_id)
            ).scalar_one_or_none()
            if removed is not None:
                exclude_collection_cards(db, collection_id, account_id)

    @router.post("", status_code=201, dependencies=writes)
    def create(body: CreateCollectionBody):
        with sessions.begin() as db:
            collection = Collection(
                title=body.name.strip(),
                owner_account_id=current_account().id,
                source_language=body.source_language,
                target_language=body.target_language,
                visibility="published" if body.make_public else "private",
            )
            db.add(collection)
            db.flush()
            return output(db, collection)

    @router.patch("/{collection_id}", dependencies=writes)
    def rename(collection_id: UUID, body: CollectionUpdateBody):
        with sessions.begin() as db:
            collection = find(db, collection_id, True)
            if body.source_language is not None:
                next_pair = (body.source_language, body.target_language)
                if next_pair != (
                    collection.source_language,
                    collection.target_language,
                ):
                    has_cards = db.scalar(
                        select(CollectionEntry.entry_id)
                        .where(CollectionEntry.collection_id == collection.id)
                        .limit(1)
                    )
                    if has_cards is not None:
                        raise HTTPException(
                            422,
                            "Remove every card before changing the collection "
                            "language pair.",
                        )
                    collection.source_language, collection.target_language = next_pair
            collection.title = body.name.strip()
            return output(db, collection)

    @router.put(
        "/{collection_id}/notebook-exclusion", status_code=204, dependencies=writes
    )
    def hide_from_notebook(collection_id: UUID):
        with sessions.begin() as db:
            lock_notebook(db, current_account().id)
            collection = find(db, collection_id, True)
            account_id = collection.owner_account_id
            db.execute(insert(NotebookCollectionExclusion).values(
                collection_id=collection_id, account_id=account_id,
            ).on_conflict_do_nothing())
            exclude_collection_cards(db, collection_id, account_id)

    @router.delete(
        "/{collection_id}/notebook-exclusion", status_code=204, dependencies=writes
    )
    def restore_to_notebook(collection_id: UUID):
        with sessions.begin() as db:
            lock_notebook(db, current_account().id)
            collection = find(db, collection_id, True)
            account_id = collection.owner_account_id
            db.execute(delete(NotebookCollectionExclusion).where(
                NotebookCollectionExclusion.collection_id == collection_id,
                NotebookCollectionExclusion.account_id == account_id,
            ))
            restore_cards(db, account_id, collection_card_ids(collection_id))

    @router.get("/{collection_id}/deletion-preview")
    def deletion_preview(collection_id: UUID):
        with sessions() as db:
            collection = find(db, collection_id)
            account_id = current_account().id
            if collection.owner_account_id != account_id:
                raise HTTPException(403, "Only the collection creator can change it.")
            membership = collection_card_ids(collection.id)
            total = db.scalar(select(func.count(VocabularyEntry.id)).where(
                VocabularyEntry.id.in_(membership), ~excluded_card(account_id),
            ))
            removed = db.scalar(select(func.count(VocabularyEntry.id)).where(
                VocabularyEntry.id.in_(membership),
                ~active_membership(VocabularyEntry.id, account_id, collection.id),
                ~excluded_card(account_id),
            ))
            return {"removed": removed, "preserved": total - removed}

    @router.delete("/{collection_id}", status_code=204, dependencies=writes)
    def remove(collection_id: UUID):
        with sessions.begin() as db:
            lock_notebook(db, current_account().id)
            collection = find(db, collection_id, True)
            exclude_collection_cards(db, collection.id, collection.owner_account_id)
            db.execute(
                update(VocabularyEntry)
                .where(
                    VocabularyEntry.owner_account_id == collection.owner_account_id,
                    VocabularyEntry.source_collection_id == collection.id,
                )
                .values(source_collection_id=None)
            )
            db.delete(collection)

    @router.get("/{collection_id}/entries")
    def entries(collection_id: UUID):
        with sessions() as db:
            return [card_output(db, c) for c in cards(db, find(db, collection_id))]

    @router.get("/{collection_id}/search")
    def search(collection_id: UUID, q: str = ""):
        with sessions() as db:
            c = find(db, collection_id)
            from app.filters import vocabulary_conditions

            query = select(VocabularyEntry).where(
                (
                    (VocabularyEntry.source_language == c.source_language)
                    & (VocabularyEntry.target_language == c.target_language)
                )
                | (
                    (VocabularyEntry.source_language == c.target_language)
                    & (VocabularyEntry.target_language == c.source_language)
                ),
                *vocabulary_conditions(q, [], False, [], []),
            )
            return [
                card_output(db, e)
                for e in db.scalars(
                    query.order_by(VocabularyEntry.italian, VocabularyEntry.id).limit(
                        50
                    )
                )
            ]

    @router.get("/{collection_id}/publish-preview")
    def preview(collection_id: UUID):
        with sessions.begin() as db:
            c = find(db, collection_id, True)
            private = exposures(db, c)
            return {
                **output(db, c),
                "private_cards": [card_output(db, e) for e in private],
                "preview_token": preview_token(db, c, private),
            }

    @router.post("/{collection_id}/publish", dependencies=writes)
    def publish(collection_id: UUID, body: PublishBody):
        with sessions.begin() as db:
            c = find(db, collection_id, True)
            private = exposures(db, c)
            if body.preview_token != preview_token(db, c, private):
                raise HTTPException(
                    409, "Collection changed; review publication again."
                )
            confirm_publication(db, c, private, body.confirm_private_ids)
            if body.name is not None:
                c.title = body.name
            c.visibility = "published"
            db.flush()
            return output(db, c)

    @router.get("/{collection_id}/unpublish-preview")
    def unpublish_preview(collection_id: UUID):
        with sessions() as db:
            c = find(db, collection_id, True)
            confirmed = set(
                db.scalars(
                    select(CollectionEntry.entry_id).where(
                        CollectionEntry.collection_id == c.id,
                        CollectionEntry.publication_confirmed.is_(True),
                    )
                )
            )
            private = [
                entry
                for entry in cards(db, c)
                if entry.id in confirmed
                and entry.owner_account_id == c.owner_account_id
                and entry.visibility == "private"
            ]
            hidden, remaining = [], []
            for entry in private:
                (
                    remaining if shared_elsewhere(db, entry, excluding=c.id) else hidden
                ).append(card_output(db, entry))
            return {
                **output(db, c),
                "private_cards": hidden,
                "still_shared_cards": remaining,
            }

    @router.post("/{collection_id}/unpublish", dependencies=writes)
    def unpublish(collection_id: UUID, body: VisibilityBody | None = None):
        with sessions.begin() as db:
            c = find(db, collection_id, True)
            if body is not None and body.name is not None:
                c.title = body.name
            c.visibility = "private"
            db.execute(
                update(CollectionEntry)
                .where(CollectionEntry.collection_id == c.id)
                .values(publication_confirmed=False)
            )
            db.flush()
            return output(db, c)

    def add_card(db, c, entry_id, confirmed, expected_token=""):
        entry = db.scalar(
            select(VocabularyEntry)
            .where(VocabularyEntry.id == entry_id)
            .with_for_update(of=VocabularyEntry)
        )
        if entry is None:
            raise HTTPException(404, "Vocabulary card not found.")
        if not same_pair(
            entry.source_language,
            entry.target_language,
            c.source_language,
            c.target_language,
        ):
            raise HTTPException(
                422,
                pair_mismatch_message(
                    entry.source_language,
                    entry.target_language,
                    c.source_language,
                    c.target_language,
                ),
            )
        own_private = (
            entry.visibility == "private"
            and entry.owner_account_id == c.owner_account_id
        )
        if c.visibility == "published":
            if entry.visibility not in {"private", "published"}:
                raise HTTPException(409, "Restricted cards cannot be published.")
            if own_private and expected_token != card_token(entry):
                raise HTTPException(409, "Card changed; review publication again.")
            if set(confirmed) != ({entry.id} if own_private else set()):
                raise HTTPException(
                    409, "Confirm this collection's private card exposure."
                )
        reference = db.get(CollectionEntry, (c.id, entry_id))
        if reference is None:
            position = (
                db.scalar(
                    select(func.coalesce(func.max(CollectionEntry.position), -1)).where(
                        CollectionEntry.collection_id == c.id
                    )
                )
                + 1
            )
            reference = CollectionEntry(
                collection_id=c.id, entry_id=entry_id, position=position
            )
            db.add(reference)
        if c.visibility == "published" and own_private:
            reference.publication_confirmed = True
        sync_collection_card(db, c, entry_id)

    @router.post("/{collection_id}/entries", status_code=204, dependencies=writes)
    def add_body(collection_id: UUID, body: MembershipBody):
        with sessions.begin() as db:
            add_card(
                db,
                find(db, collection_id, True),
                body.entry_id,
                body.confirm_private_ids,
                body.exposure_token,
            )

    @router.put(
        "/{collection_id}/entries/{entry_id}", status_code=204, dependencies=writes
    )
    def add(collection_id: UUID, entry_id: UUID):
        return add_body(collection_id, MembershipBody(entry_id=entry_id))

    @router.delete(
        "/{collection_id}/entries/{entry_id}", status_code=204, dependencies=writes
    )
    def discard(collection_id: UUID, entry_id: UUID):
        with sessions.begin() as db:
            find(db, collection_id, True)
            db.execute(
                delete(CollectionEntry).where(
                    CollectionEntry.collection_id == collection_id,
                    CollectionEntry.entry_id == entry_id,
                )
            )

    @router.put("/{collection_id}/order", dependencies=writes)
    def reorder(collection_id: UUID, body: OrderBody):
        with sessions.begin() as db:
            c = find(db, collection_id, True)
            refs = list(
                db.scalars(
                    select(CollectionEntry).where(CollectionEntry.collection_id == c.id)
                )
            )
            # Keep hidden references when reordering.
            if len(body.entry_ids) != len(set(body.entry_ids)) or set(
                body.entry_ids
            ) != {r.entry_id for r in refs}:
                raise HTTPException(
                    409,
                    "Include every reference exactly once; "
                    "remove unavailable cards first.",
                )
            positions = {key: i for i, key in enumerate(body.entry_ids)}
            for ref in refs:
                ref.position = positions[ref.entry_id]
            return {"ordered": True}

    @router.post("/{collection_id}/cards", status_code=201, dependencies=writes)
    def create_card(collection_id: UUID, body: CardBody):
        with sessions.begin() as db:
            c = find(db, collection_id, True)
            if c.visibility == "published" and not body.confirm_exposure:
                raise HTTPException(
                    409,
                    "Confirm exposure of this new card in the published collection.",
                )
            source, target = (
                body.source_language or c.source_language,
                body.target_language or c.target_language,
            )
            if not same_pair(source, target, c.source_language, c.target_language):
                raise HTTPException(
                    422,
                    pair_mismatch_message(
                        source, target, c.source_language, c.target_language
                    ),
                )
            source, target, source_text, target_text = card_slots(
                source, target, body.source_text, body.target_text
            )
            values = clean_grammar(
                body.model_dump(exclude={"confirm_exposure", "tag_ids"}),
                body.word_type,
                (source, target),
            )
            errors, grammar = apply_structured_input(
                values, (source, target), body.word_type, VocabularyEntry
            )
            if errors:
                reject_structured_grammar(errors)
            values.pop("source_text", None)
            values.pop("target_text", None)
            values.pop("source_language", None)
            values.pop("target_language", None)
            values.pop("word_type", None)
            languages = (source, target)
            invalid = invalid_grammar_fields(values, languages)
            if invalid:
                raise HTTPException(
                    422,
                    detail={
                        "code": "invalid_input",
                        "message": "Check grammar for: " + ", ".join(invalid) + ".",
                        "fields": invalid,
                    },
                )
            missing = missing_gender_fields(
                {**values, "word_type": body.word_type}, languages
            )
            if missing:
                raise HTTPException(
                    422,
                    detail={
                        "code": "invalid_input",
                        "message": gender_message(missing),
                        "fields": missing,
                    },
                )
            entry = VocabularyEntry(
                source_language=source,
                target_language=target,
                source_text=source_text,
                target_text=target_text,
                word_type=body.word_type,
                owner_account_id=current_account().id,
                visibility="private",
                **values,
            )
            sync_entry_grammar(entry, grammar)
            db.add(entry)
            db.flush()
            if body.tag_ids:
                set_card_tags(db, entry, body.tag_ids)
            add_card(
                db,
                c,
                entry.id,
                [entry.id] if c.visibility == "published" else [],
                card_token(entry),
            )
            return card_output(db, entry)

    @router.patch("/cards/{entry_id}", dependencies=writes)
    def update_card(entry_id: UUID, body: CardUpdate):
        with sessions.begin() as db:
            entry = db.scalar(
                select(VocabularyEntry)
                .where(VocabularyEntry.id == entry_id)
                .with_for_update(of=VocabularyEntry)
            )
            require_write(entry)
            # Shared legacy editorial permission remains governed by existing API.
            if entry.owner_account_id != current_account().id:
                raise HTTPException(403, "Only the card creator can change it here.")
            if (
                body.source_language is not None or body.target_language is not None
            ) and (
                body.source_language,
                body.target_language,
            ) != (entry.source_language, entry.target_language):
                raise HTTPException(
                    422, "Card language IDs cannot be changed after creation."
                )
            entry.source_text, entry.target_text = body.source_text, body.target_text
            languages = (entry.source_language, entry.target_language)
            word_type = body.word_type or entry.word_type
            values = {
                field: getattr(entry, field)
                for field in GRAMMAR_FIELDS
                if hasattr(entry, field)
            }
            body_values = body.model_dump(exclude_unset=True)
            tag_ids = body_values.pop("tag_ids", None)
            notes = body_values.pop("notes", None)
            values.update(
                {
                    field: value
                    for field, value in body_values.items()
                    if field in GRAMMAR_FIELDS
                }
            )
            if "grammar" in body_values:
                values["grammar"] = body_values["grammar"]
            values = clean_grammar(values, word_type, languages)
            errors, grammar = apply_structured_input(
                values, languages, word_type, VocabularyEntry
            )
            if errors:
                reject_structured_grammar(errors)
            missing = missing_gender_fields(
                {**values, "word_type": word_type}, languages
            )
            if missing:
                raise HTTPException(
                    422,
                    detail={
                        "code": "invalid_input",
                        "message": gender_message(missing),
                        "fields": missing,
                    },
                )
            for field, value in values.items():
                setattr(entry, field, value)
            sync_entry_grammar(entry, grammar)
            if body.word_type is not None:
                entry.word_type = word_type
            if "notes" in body.model_fields_set:
                entry.notes = notes
            if tag_ids is not None:
                set_card_tags(db, entry, tag_ids)
            if body.withdraw:
                db.execute(
                    update(CollectionEntry)
                    .where(CollectionEntry.entry_id == entry.id)
                    .values(publication_confirmed=False)
                )
            db.flush()
            return card_output(db, entry)

    @router.get("/{collection_id}/progress")
    def collection_progress(collection_id: UUID, direction: Direction):
        with sessions() as db:
            c = find(db, collection_id)
            prompt, answer = direction_languages(direction)
            if not same_pair(prompt, answer, c.source_language, c.target_language):
                raise HTTPException(422, "Direction does not match collection.")
            ids = [e.id for e in cards(db, c)]
            records = list(
                db.scalars(
                    select(LearningProgress).where(
                        LearningProgress.entry_id.in_(ids),
                        LearningProgress.direction == direction,
                    )
                )
            )
            return {
                "card_count": len(ids),
                "practised": len(records),
                "reviews": sum(p.reviews for p in records),
                "difficult": sum(
                    p.reviews > 0 and p.weight > 0 and p.weighted_sum >= 0.5 * p.weight
                    for p in records
                ),
            }

    return router
