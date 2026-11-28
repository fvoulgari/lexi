"""Personal learning scope, separate from authorization and archival."""

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.dialects.postgresql import insert

from app.access import current_account
from app.models import (
    Account,
    Collection,
    CollectionEntry,
    NotebookCardExclusion,
    NotebookCollectionExclusion,
    SavedCollection,
    VocabularyEntry,
)


def lock_notebook(db, account_id):
    """Serialize personal removals before testing for remaining memberships."""
    db.scalar(select(Account.id).where(Account.id == account_id).with_for_update())


def collection_hidden(collection_id, account_id):
    return (
        select(NotebookCollectionExclusion.collection_id)
        .where(
            NotebookCollectionExclusion.account_id == account_id,
            NotebookCollectionExclusion.collection_id == collection_id,
        )
        .exists()
    )


def personal_collection(collections, account_id):
    saved = (
        select(SavedCollection.collection_id)
        .where(
            SavedCollection.account_id == account_id,
            SavedCollection.collection_id == collections.c.id,
        )
        .exists()
    )
    return and_(
        ~collection_hidden(collections.c.id, account_id),
        or_(
            collections.c.owner_account_id == account_id,
            and_(collections.c.visibility == "published", saved),
        ),
    )


def active_membership(entry_id, account_id, excluding=None):
    refs = CollectionEntry.__table__.alias()
    collections = Collection.__table__.alias()
    query = (
        select(refs.c.entry_id)
        .join(collections, collections.c.id == refs.c.collection_id)
        .where(
            refs.c.entry_id == entry_id,
            personal_collection(collections, account_id),
        )
    )
    if excluding is not None:
        query = query.where(collections.c.id != excluding)
    return query.exists()


def card_exclusion(entry_id, account_id):
    return (
        select(NotebookCardExclusion.entry_id)
        .where(
            NotebookCardExclusion.account_id == account_id,
            NotebookCardExclusion.entry_id == entry_id,
        )
        .exists()
    )


def excluded_card(account_id=None):
    if account_id is None:
        account_id = current_account().id
    entry_id = VocabularyEntry.id
    return and_(
        card_exclusion(entry_id, account_id),
        ~active_membership(entry_id, account_id),
    )


def personal_vocabulary():
    account_id = current_account().id
    return and_(
        VocabularyEntry.archived_at.is_(None),
        or_(
            active_membership(VocabularyEntry.id, account_id),
            and_(
                ~card_exclusion(VocabularyEntry.id, account_id),
                or_(
                    VocabularyEntry.owner_account_id == account_id,
                    # Legacy shared vocabulary predates saved Collections.
                    VocabularyEntry.owner_account_id.is_(None),
                ),
            ),
        ),
    )


def collection_card_ids(collection_id):
    return select(CollectionEntry.entry_id).where(
        CollectionEntry.collection_id == collection_id
    )


def exclude_collection_cards(db, collection_id, account_id):
    ids = list(
        db.scalars(
            collection_card_ids(collection_id).where(
                ~active_membership(CollectionEntry.entry_id, account_id, collection_id)
            )
        )
    )
    exclude_cards(db, account_id, ids)
    return ids


def exclude_cards(db, account_id, ids):
    if ids:
        db.execute(
            insert(NotebookCardExclusion).on_conflict_do_nothing(),
            [{"account_id": account_id, "entry_id": entry_id} for entry_id in ids],
        )


def restore_cards(db, account_id, ids):
    db.execute(
        delete(NotebookCardExclusion).where(
            NotebookCardExclusion.account_id == account_id,
            NotebookCardExclusion.entry_id.in_(ids),
        )
    )


def sync_collection_cards(db, collection, ids):
    """An intentional addition updates the owner's personal membership."""
    account_id = collection.owner_account_id
    if not db.scalar(select(collection_hidden(collection.id, account_id))):
        restore_cards(db, account_id, ids)
    else:
        absent = list(
            db.scalars(
                select(VocabularyEntry.id).where(
                    VocabularyEntry.id.in_(ids),
                    ~active_membership(VocabularyEntry.id, account_id),
                )
            )
        )
        exclude_cards(db, account_id, absent)


def sync_collection_card(db, collection, entry_id):
    sync_collection_cards(db, collection, [entry_id])
