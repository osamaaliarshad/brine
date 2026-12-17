"""Retirement watches: a package watched until no minion in scope has it."""

from datetime import UTC, datetime, timedelta
from typing import Any

from app.salt.client import SaltApiUnavailable
from tests.test_api import CSRF, Api
from tests.test_salt_views import ScriptedSalt, api, use  # noqa: F401  (the fixture)

PKG = "foxglove-agent"


def read(a: Api, mid: str, packages: dict[str, str], at: datetime, truncated: bool = False) -> None:
    a.seed(a.ingest.inventory_read, mid, "packages", packages, at=at, jid=None, truncated=truncated)


def watch(a: Api, **body: str) -> dict[str, Any]:
    resp = a.client.post("/api/inventory/watches", json=body, headers=CSRF)
    assert resp.status_code == 201, resp.text
    return resp.json()  # type: ignore[no-any-return]


def test_a_watch_is_done_once_every_minion_has_read_clean_since(api: Api) -> None:  # noqa: F811
    now = datetime.now(UTC)
    read(api, "rover-01", {PKG: "1.6.0", "bash": "5.2"}, now - timedelta(hours=1))
    read(api, "rover-02", {"bash": "5.2"}, now - timedelta(hours=1))
    w = watch(api, package=PKG, target="rover-*", target_type="glob", note="drop vehicle.fox")
    assert w["state"] == "present"
    assert w["present"] == [{"minion_id": "rover-01", "version": "1.6.0"}]
    # rover-02 hasn't it, but its read is older than the watch: not proof yet.
    assert w["unseen"] == ["rover-02"] and w["clean"] == []

    read(api, "rover-01", {"bash": "5.2"}, now + timedelta(hours=1))
    read(api, "rover-02", {"bash": "5.2"}, now + timedelta(hours=1), truncated=True)
    (w,) = api.get("/api/inventory/watches")
    assert (w["state"], w["unseen"], w["clean"]) == ("waiting", ["rover-02"], ["rover-01"])
    assert not [i for i in api.get("/api/issues") if i["key"].startswith("watch-done:")]

    read(api, "rover-02", {"bash": "5.2"}, now + timedelta(hours=2))
    (w,) = api.get("/api/inventory/watches")
    assert (w["state"], w["clean"]) == ("done", ["rover-01", "rover-02"])
    (issue,) = [i for i in api.get("/api/issues") if i["key"] == f"watch-done:{w['id']}"]
    assert issue["title"] == f"{PKG} is gone from rover-*" and issue["detail"] == "drop vehicle.fox"

    assert api.client.delete(f"/api/inventory/watches/{w['id']}", headers=CSRF).status_code == 204
    assert api.get("/api/inventory/watches") == []
    actions = [e["action"] for e in api.get("/api/audit")["entries"]]
    assert {"watch.create", "watch.delete"} <= set(actions)


def test_a_nodegroup_watch_uses_the_master_cache(api: Api) -> None:  # noqa: F811
    salt = use(api, ScriptedSalt({"cache.grains": {"dock-01": {}, "gone": {}}}))
    w = watch(api, package=PKG, target="docks")
    # Only accepted minions count; dock-01 has never had its packages read.
    assert (w["state"], w["unseen"]) == ("waiting", ["dock-01"])
    assert ("runner", "cache.grains", {"tgt": "docks", "tgt_type": "nodegroup"}) in salt.calls

    salt.answers["cache.grains"] = SaltApiUnavailable("down")
    (w,) = api.get("/api/inventory/watches")
    assert w["state"] == "error" and "docks" in w["error"]

    salt.answers["cache.grains"] = {}
    assert api.get("/api/inventory/watches")[0]["state"] == "no_minions"
    assert api.client.delete("/api/inventory/watches/999", headers=CSRF).status_code == 404
