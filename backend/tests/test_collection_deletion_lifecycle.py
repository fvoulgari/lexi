from uuid import UUID

from test_shareable_collections import H, add, card, collection, publish, session

from app.cleanup_orphaned_vocabulary import inspect_orphans
from app.models import Collection, VocabularyEntry


def test_last_collection_archives_exclusive_cards_but_keeps_history(
    client, account_client
):
    account = account_client("danish-owner")
    first = collection(client, "First", "en", "da")
    second = collection(client, "Second", "en", "da")
    exclusive = card(client, first, "vej", "road")
    shared = card(client, first, "hus", "house")
    assert add(client, second, shared).status_code == 204
    with client.app.state.sessions.begin() as db:
        db.get(VocabularyEntry, UUID(shared["id"])).source_collection_id = UUID(
            first["id"]
        )

    queue = session(client, account, [first], direction="da_to_en").json()
    position = next(
        row["position"] for row in queue["cards"] if row["entry_id"] == exclusive["id"]
    )
    base = f"/api/sessions/{queue['id']}/cards/{position}"
    direction = {"direction": "da_to_en"}
    assert client.post(f"{base}/reveal", headers=H, json=direction).status_code == 200
    assert (
        client.post(
            f"{base}/reviews", headers=H, json={**direction, "rating": "again"}
        ).status_code
        == 200
    )

    def pairs():
        return client.get("/api/practice/available-pairs").json()["pairs"]

    progress_url = f"/api/profiles/{account['profile_id']}/progress"
    assert client.get(progress_url).json()["vocabulary_count"] == 2
    assert pairs()[0]["card_count"] == 2
    path = f"/api/collections/{first['id']}"
    assert client.get(f"{path}/deletion-preview").json() == {
        "removed": 1,
        "preserved": 1,
    }
    assert client.delete(path, headers=H).status_code == 204
    assert client.delete(path, headers=H).status_code == 404
    assert [
        row["id"]
        for row in client.get("/api/vocabulary?all_languages=true").json()["items"]
    ] == [
        shared["id"],
    ]
    with client.app.state.sessions() as db:
        assert db.get(VocabularyEntry, UUID(shared["id"])).source_collection_id is None
    assert pairs()[0]["card_count"] == 1
    assert client.get(progress_url).json()["vocabulary_count"] == 1
    assert client.get(progress_url).json()["difficult_entries"] == 0
    assert (
        client.get(
            f"/api/profiles/{account['profile_id']}/difficult-entries?direction=da_to_en"
        ).json()
        == []
    )
    assert (
        "road"
        not in client.get("/api/vocabulary/export.csv?representation=vocabulary").text
    )
    assert (
        client.delete(f"/api/collections/{second['id']}", headers=H).status_code == 204
    )
    assert pairs() == []
    assert client.get(progress_url).json()["vocabulary_count"] == 0
    assert client.get(progress_url).json()["total_reviews"] == 1
    assert client.get(f"/api/sessions/{queue['id']}/summary").json()["total"] == 1
    assert (
        session(client, account, [], direction="da_to_en", mode="mixed").status_code
        == 409
    )

    empty = collection(client, "Empty", "da", "en")
    empty_path = f"/api/collections/{empty['id']}"
    assert client.get(f"{empty_path}/deletion-preview").json() == {
        "removed": 0,
        "preserved": 0,
    }
    assert client.delete(empty_path, headers=H).status_code == 204
    assert pairs() == []

    replacement = collection(client, "Reimport", "da", "en")
    card(client, replacement)
    assert set(pairs()[0]["directions"]) == {"da_to_en", "en_to_da"}


def test_saved_collection_removal_and_foreign_references_do_not_archive_cards(
    client, account_client
):
    account_client("author")
    public = collection(client)
    entry = card(client, public)
    assert publish(client, public).status_code == 200
    account_client("reader")
    path = f"/api/collections/{public['id']}"
    assert client.put(f"{path}/saved", headers=H).status_code in (200, 201, 204)
    assert client.delete(f"{path}/saved", headers=H).status_code == 204
    assert client.delete(path, headers=H).status_code == 403
    foreign = collection(client, "Foreign references")
    assert add(client, foreign, entry).status_code == 204
    assert (
        client.delete(f"/api/collections/{foreign['id']}", headers=H).status_code == 204
    )
    assert client.get(f"/api/vocabulary/{entry['id']}").status_code == 200
    account_client("author")
    assert client.delete(path, headers=H).status_code == 204
    assert client.get("/api/vocabulary?all_languages=true").json()["items"] == []
    account_client("reader")
    assert client.get(f"/api/vocabulary/{entry['id']}").status_code == 404


def test_orphan_cleanup_only_archives_still_eligible_reviewed_ids(
    client, account_client
):
    account = account_client("owner")
    account_id = UUID(account["id"])
    source = collection(client, "Old batch", "en", "da")
    orphan = card(client, source, "hus", "house")
    moved = card(client, source, "vej", "road")
    legacy = card(client, collection(client))
    # Model a collection removed before automatic archival was introduced.
    with client.app.state.sessions.begin() as db:
        db.delete(db.get(Collection, UUID(source["id"])))

    account_client("unrelated")
    foreign = card(client, collection(client, "Other", "en", "da"))
    account_client("owner")
    with client.app.state.sessions.begin() as db:
        report = inspect_orphans(db, account_id, ("en", "da"))
    assert set(report["candidate_ids"]) == {orphan["id"], moved["id"]}
    assert report["archived_ids"] == []
    assert client.get(f"/api/vocabulary/{orphan['id']}").status_code == 200

    keep = collection(client, "Keep", "en", "da")
    assert add(client, keep, moved).status_code == 204
    reviewed = {
        UUID(value)
        for value in [orphan["id"], moved["id"], legacy["id"], foreign["id"]]
    }
    with client.app.state.sessions.begin() as db:
        report = inspect_orphans(db, account_id, ("da", "en"), reviewed)
    assert report["archived_ids"] == [orphan["id"]]
    assert report["with_membership"] == 1
    with client.app.state.sessions.begin() as db:
        assert (
            inspect_orphans(db, account_id, ("en", "da"), reviewed)["archived_ids"]
            == []
        )
