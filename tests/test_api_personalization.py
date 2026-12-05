from sqlalchemy import select

from app.models.personalization import Favorite, UserTileLayout
from tests.conftest import bearer, mint_test_token


async def test_favorites_layout_and_pending_follow_account_access(client, mk_user, mk_cam, sessionmaker_):
    owner_id = await mk_user("layout-owner@example.org")
    guest_email = "layout-guest@example.org"
    guest_id = await mk_user(guest_email)
    owner = bearer(await mint_test_token(owner_id))
    guest = bearer(await mint_test_token(guest_id))
    cam_id = await mk_cam(owner_id)
    own_cam_id = await mk_cam(guest_id)
    tile = f"cam:{cam_id}"

    async def favorite(device_id, auth=guest):
        return await client.post("/v1/favorites", headers=auth, json={"data": {"favorite": {
            "device_type": "cams", "device_id": device_id,
        }}})

    async def layout(area, keys, auth=guest):
        return await client.put(f"/v1/tile-layout/{area}", headers=auth,
                                json={"data": {"tile_layout": {"tiles": keys}}})

    async def get(path, auth=guest):
        response = await client.get(f"/v1/{path}", headers=auth)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    assert (await favorite(cam_id)).status_code == 404
    assert (await layout("cams", [tile])).status_code == 422
    invite = await client.post("/v1/invitations", headers=owner, json={"data": {"invitation": {
        "device_type": "cams", "device_id": cam_id, "email": guest_email,
    }}})
    assert invite.status_code == 201, invite.text
    invitation_id = invite.json()["data"]["invitation"]["id"]
    assert (await get("invitations/pending", owner))["invitations"] == []
    assert [row["id"] for row in (await get("invitations/pending"))["invitations"]] == [invitation_id]
    assert (await client.post(f"/v1/invitations/{invitation_id}/accept", headers=guest)).status_code == 200
    assert (await get("invitations/pending"))["invitations"] == []
    result = await favorite(cam_id)
    assert result.status_code == 201, result.text
    first_id = result.json()["data"]["favorite"]["id"]
    assert (await favorite(cam_id)).json()["data"]["favorite"]["id"] == first_id
    second_id = (await favorite(own_cam_id)).json()["data"]["favorite"]["id"]
    order = await client.put("/v1/favorites/order", headers=guest,
                             json={"data": {"favorite_order": {"ids": [second_id]}}})
    assert order.status_code == 200, order.text
    assert [row["id"] for row in order.json()["data"]["favorites"]] == [second_id, first_id]
    assert (await get("favorites", owner))["favorites"] == []
    assert (await client.delete(f"/v1/favorites/{first_id}", headers=owner)).status_code == 404
    assert (await layout("home", ["switches", "cams"])).status_code == 200
    assert (await layout("cams", [tile, f"cam:{own_cam_id}"])).status_code == 200
    assert (await layout("switches", [tile])).status_code == 422
    assert (await get("tile-layout", owner))["tile_layout"]["home"] == []
    assert (await get("tile-layout"))["tile_layout"]["home"] == ["switches", "cams"]
    assert (await get("tile-layout"))["tile_layout"]["cams"] == [tile, f"cam:{own_cam_id}"]
    assert (await client.delete(f"/v1/invitations/{invitation_id}", headers=owner)).status_code == 200
    assert [row["id"] for row in (await get("favorites"))["favorites"]] == [second_id]
    assert (await get("tile-layout"))["tile_layout"]["cams"] == [f"cam:{own_cam_id}"]
    assert (await layout("cams", [f"cam:{own_cam_id}"])).status_code == 200
    async with sessionmaker_() as db:
        hidden = await db.get(UserTileLayout, (guest_id, "cams", tile))
        assert hidden is not None and hidden.position == 1
    assert (await client.delete(f"/v1/cams/{cam_id}", headers=owner)).status_code == 200
    async with sessionmaker_() as db:
        assert await db.get(UserTileLayout, (guest_id, "cams", tile)) is None
        assert await db.scalar(select(Favorite.id).where(Favorite.id == first_id)) is None
    assert (await layout("cams", [])).status_code == 200
    assert (await get("tile-layout"))["tile_layout"]["cams"] == []


async def test_pending_order_and_accent_sensitive_recipient(client, mk_user, mk_cam):
    owner_id = await mk_user("inbox-owner@example.org")
    guest_id = await mk_user("guest@example.org")
    owner = bearer(await mint_test_token(owner_id))
    guest = bearer(await mint_test_token(guest_id))
    ids = []
    for email in ("guest@example.org", "guést@example.org", "guest@example.org"):
        device_id = await mk_cam(owner_id)
        response = await client.post("/v1/invitations", headers=owner, json={"data": {"invitation": {
            "device_type": "cams", "device_id": device_id, "email": email,
        }}})
        assert response.status_code == 201, response.text
        if email == "guest@example.org":
            ids.append(response.json()["data"]["invitation"]["id"])
    for query, order, expected in (("", "desc", ids[::-1]), ("?order=asc", "asc", ids)):
        response = await client.get(f"/v1/invitations/pending{query}", headers=guest)
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["settings"]["order"] == order
        assert data["settings"]["sort_by"] == "id"
        assert data["settings"]["total"] == 2
        assert [row["id"] for row in data["invitations"]] == expected
