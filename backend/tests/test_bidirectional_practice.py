from test_practice_availability import H, card, collection
from test_shareable_collections import add


def start(client, direction="en_to_da", direction_mode="both", **options):
    response = client.post(
        "/api/sessions",
        headers=H,
        json={
            "profile_id": client.get("/api/profiles").json()[0]["id"],
            "direction": direction,
            "direction_mode": direction_mode,
            **options,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def review(client, session, card, rating="hard", direction=None):
    path = f"/api/sessions/{session['id']}/cards/{card['position']}"
    body = {"direction": direction or card["direction"]}
    response = client.post(path + "/reveal", headers=H, json=body)
    assert response.status_code == 200, response.text
    body["rating"] = rating
    accepted = client.post(path + "/reviews", headers=H, json=body)
    assert accepted.status_code == 200, accepted.text
    assert (
        client.post(path + "/reviews", headers=H, json=body).json() == accepted.json()
    )
    return accepted.json()


def test_both_directions_keeps_one_card_per_slot_and_persists_queue(logged_in):
    group = collection(logged_in, "en", "da", "Danish")
    mirror = collection(logged_in, "da", "en", "Also Danish")
    cards = [card(logged_in, group["id"], f"word {i}", f"ord {i}") for i in range(12)]
    assert add(logged_in, mirror, cards[0]).status_code == 204

    session = start(logged_in, size=10, collection_ids=[group["id"], mirror["id"]])
    assert session["direction_mode"] == "both"
    assert session["available"] == 12
    assert len(session["cards"]) == 10
    eligible = {c["id"] for c in cards}
    selected = {c["entry_id"] for c in session["cards"]}
    assert len(selected) == 10 and selected <= eligible
    assert [c["direction"] for c in session["cards"]].count("en_to_da") == 5

    first = session["cards"][0]
    reverse = "en_to_da" if first["direction"] == "da_to_en" else "da_to_en"
    event = review(logged_in, session, first, direction=reverse)
    assert event["direction"] == reverse
    path = f"/api/sessions/{session['id']}"
    resumed = logged_in.get(path).json()
    assert resumed["cards"] == [{**first, "reviewed": True}, *session["cards"][1:]]
    assert resumed["direction_mode"] == "both"
    assert logged_in.get(path + "/summary").json()["needs_practice"] == [event]

    for direction in ("en_to_da", "da_to_en"):
        fixed = start(logged_in, direction, "fixed", size=10)
        assert {c["direction"] for c in fixed["cards"]} == {direction}


def test_difficult_and_mixed_choose_the_direction_that_qualified(logged_in):
    group = collection(logged_in, "en", "da", "Danish")
    hard = card(logged_in, group["id"], "hard", "svær")
    recent = card(logged_in, group["id"], "recent", "nylig")
    unseen = card(logged_in, group["id"], "unseen", "uset")
    forward = start(logged_in, "en_to_da")
    reverse = start(logged_in, "da_to_en")
    events = {c["id"]: c for c in (hard, recent, unseen)}

    def rate(session, entry, direction, rating):
        slot = next(c for c in session["cards"] if c["entry_id"] == entry["id"])
        review(logged_in, session, slot, rating=rating, direction=direction)

    rate(forward, hard, "en_to_da", "hard")
    rate(reverse, hard, "da_to_en", "easy")
    rate(reverse, recent, "da_to_en", "easy")

    difficult = start(logged_in, mode="difficult")
    assert [(c["entry_id"], c["direction"]) for c in difficult["cards"]] == [
        (hard["id"], "en_to_da")
    ]
    mixed = start(logged_in, mode="mixed")
    assigned = {c["entry_id"]: c["direction"] for c in mixed["cards"]}
    assert assigned.keys() == events.keys()
    assert assigned[hard["id"]] == "en_to_da"
    assert assigned[recent["id"]] == "da_to_en"

    # Both directions can independently be difficult for a single card.
    rate(start(logged_in), hard, "da_to_en", "again")
    difficult = start(logged_in, mode="difficult")
    assert len(difficult["cards"]) == 1
    assert difficult["cards"][0]["entry_id"] == hard["id"]
    profile = difficult["profile_id"]
    records = logged_in.get(f"/api/profiles/{profile}/learning-records").json()
    hard_records = [r for r in records if r["entry_id"] == hard["id"]]
    assert {r["direction"]: r["reviews"] for r in hard_records} == {
        "en_to_da": 1,
        "da_to_en": 2,
    }
