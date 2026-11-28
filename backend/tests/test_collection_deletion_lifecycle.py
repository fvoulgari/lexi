from uuid import UUID

from test_collection_csv_flow import upload
from test_shareable_collections import H, add, card, collection, publish, session

from app.models import VocabularyEntry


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
    destination = {"collection_id": replacement["id"], "fixed_destination": True}
    csv_data = "text_da,text_en,word_type\nvej,road,expression\n"
    preview = upload(client, "preview", csv_data, **destination)
    assert preview.status_code == 200, preview.text
    assert preview.json()["counts"]["valid"] == 1
    confirmed = upload(client, "confirm", csv_data, expected_valid=1, **destination)
    assert confirmed.status_code == 200, confirmed.text
    active = client.get(f"/api/collections/{replacement['id']}/entries").json()
    assert len(active) == 1
    assert active[0]["id"] != exclusive["id"]
    assert (active[0]["source_text"], active[0]["target_text"]) == ("vej", "road")

    reference_csv = (
        f"text_da,text_en,word_type,entry_id\nvej,road,expression,{exclusive['id']}\n"
    )
    referenced = upload(client, "preview", reference_csv, **destination)
    assert referenced.status_code == 200, referenced.text
    assert referenced.json()["counts"]["error"] == 1
    assert "Card reference is unavailable." in referenced.json()["rows"][0]["errors"]
    assert client.get(progress_url).json()["total_reviews"] == 1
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
