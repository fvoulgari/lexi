from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

from test_collection_csv_flow import upload
from test_shareable_collections import H, add, card, collection, publish, session

from app.models import VocabularyEntry


def test_last_collection_removes_exclusive_cards_from_notebook_but_keeps_history(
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
    referenced = upload(
        client, "confirm", reference_csv, expected_valid=1, **destination
    )
    assert referenced.status_code == 200, referenced.text
    assert {
        item["id"]
        for item in client.get(f"/api/collections/{replacement['id']}/entries").json()
    } == {active[0]["id"], exclusive["id"]}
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
    assert client.get(f"/api/vocabulary/{entry['id']}").status_code == 200
    account_client("reader")
    assert client.get(f"/api/vocabulary/{entry['id']}").status_code == 404


def test_concurrent_personal_removals_of_the_last_two_references(
    client, account_client
):
    account_client("concurrent-notebook-owner")
    first = collection(client, "First", "da", "en")
    second = collection(client, "Second", "da", "en")
    entry = card(client, first, "hus", "house")
    assert add(client, second, entry).status_code == 204

    def hide(group):
        return client.put(
            f"/api/collections/{group['id']}/notebook-exclusion", headers=H
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert list(workers.map(hide, [first, second])) == [204, 204]
    assert client.get("/api/practice/available-pairs").json()["pairs"] == []
    assert client.get("/api/vocabulary?all_languages=true").json()["total"] == 0
    assert client.get(f"/api/vocabulary/{entry['id']}").status_code == 200


def test_public_collection_personal_removal_preserves_another_learner_access(
    client, account_client
):
    owner = account_client("published-danish-owner")
    group = collection(client, "Published Danish", "da", "en")
    entry = card(client, group, "hus", "house")
    assert publish(client, group).status_code == 200
    path = f"/api/collections/{group['id']}"
    exclusion = f"{path}/notebook-exclusion"
    reader = account_client("danish-reader")
    assert client.put(f"{path}/saved", headers=H).status_code == 204
    assert client.put(exclusion, headers=H).status_code == 403

    def review(account):
        response = session(client, account, [group], direction="da_to_en")
        assert response.status_code == 201, response.text
        queued = response.json()
        assert queued["cards"][0]["entry_id"] == entry["id"]
        base = f"/api/sessions/{queued['id']}/cards/0"
        direction = {"direction": "da_to_en"}
        assert (
            client.post(f"{base}/reveal", headers=H, json=direction).status_code == 200
        )
        assert (
            client.post(
                f"{base}/reviews", headers=H, json={**direction, "rating": "again"}
            ).status_code
            == 200
        )
        return queued

    reader_queue = review(reader)
    account_client("published-danish-owner")
    owner_queue = review(owner)
    assert client.delete(f"/api/vocabulary/{entry['id']}", headers=H).status_code == 409
    assert client.put(exclusion, headers=H).status_code == 204

    def learning_state(account):
        progress = client.get(f"/api/profiles/{account['profile_id']}/progress").json()
        pairs = client.get("/api/practice/available-pairs").json()["pairs"]
        return progress, pairs

    progress, pairs = learning_state(owner)
    assert progress["vocabulary_count"] == 0 and progress["total_reviews"] == 1
    assert pairs == []
    assert client.get("/api/vocabulary?all_languages=true&q=hus").json()["total"] == 0
    removed = client.get("/api/vocabulary?all_languages=true&notebook_removed=true")
    assert [row["id"] for row in removed.json()["items"]] == [entry["id"]]
    assert client.get(f"{path}/entries").json()[0]["id"] == entry["id"]
    own = next(
        c for c in client.get("/api/collections").json() if c["id"] == group["id"]
    )
    assert (
        own["notebook_hidden"] and own["can_edit"] and own["visibility"] == "published"
    )
    assert client.get(f"/api/sessions/{owner_queue['id']}/summary").json()["total"] == 1

    account_client("danish-reader")
    progress, pairs = learning_state(reader)
    assert progress["vocabulary_count"] == 1 and progress["total_reviews"] == 1
    assert set(pairs[0]["directions"]) == {"da_to_en", "en_to_da"}
    assert (
        client.get(f"/api/sessions/{reader_queue['id']}/summary").json()["total"] == 1
    )
    review(reader)
    assert client.delete(f"{path}/saved", headers=H).status_code == 204
    assert learning_state(reader)[1] == []
    assert client.get(f"{path}/entries").json()[0]["id"] == entry["id"]
    assert client.put(f"{path}/saved", headers=H).status_code == 204
    assert learning_state(reader)[0]["vocabulary_count"] == 1

    account_client("published-danish-owner")
    assert client.delete(exclusion, headers=H).status_code == 204
    progress, pairs = learning_state(owner)
    assert progress["vocabulary_count"] == 1 and progress["total_reviews"] == 1
    assert set(pairs[0]["directions"]) == {"da_to_en", "en_to_da"}
    assert client.get(f"{path}/entries").json()[0]["id"] == entry["id"]
