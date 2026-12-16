import json
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.fleet import primary_ip
from app.config import parse_config
from app.ingest import Ingest
from app.main import create_app
from app.salt.client import SaltApiForbidden, SaltApiUnavailable

NOW = datetime.now(UTC)
CSRF = {"X-Requested-With": "brine"}

GRAINS = {
    "os": "Debian",
    "osrelease": "12",
    "osfinger": "Debian-12",
    "saltversion": "3006.28",
    "ipv4": ["127.0.0.1", "172.18.0.3"],
    "fqdn_ip4": ["172.18.0.3"],
    "app_version": "2.4.1",
    "hw": {"model": "R2"},
}


class Api:
    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.ingest: Ingest = client.app.state.runtime.ingest  # type: ignore[attr-defined]

    def seed(self, fn: Callable[..., Awaitable[Any]], *args: Any, **kwargs: Any) -> Any:
        assert self.client.portal is not None
        return self.client.portal.call(lambda: fn(*args, **kwargs))

    def get(self, path: str, **params: Any) -> Any:
        resp = self.client.get(path, params=params)
        assert resp.status_code == 200, resp.text
        return resp.json()


@pytest.fixture
def api(tmp_path: Path) -> Iterator[Api]:
    settings = parse_config(
        "salt_api: {url: 'https://salt.test:8000', username: brine, password: x}\n"
        "auth: {provider: none, anonymous_role: admin}\n"
        f"database: 'sqlite:///{(tmp_path / 'brine.db').as_posix()}'\n"
        "fleet:\n"
        "  columns:\n"
        "    - {grain: app_version, label: App version}\n"
        "    - {grain: 'hw:model'}\n",
        {},
    )
    app = create_app(settings, frontend_dist=Path("/nonexistent"), run_collector=False)
    with TestClient(app) as client:
        yield Api(client)


def seed_fleet(api: Api, presence_at: datetime = NOW) -> None:
    api.seed(api.ingest.keys, {"minions": ["a", "b"], "minions_pre": ["c"]})
    api.seed(
        api.ingest.presence, ["a", "b"], at=presence_at - timedelta(minutes=1), method="events"
    )
    api.seed(api.ingest.presence, ["a"], at=presence_at, method="events")
    api.seed(api.ingest.grains, "a", GRAINS, at=presence_at, source="minion")


def test_fleet_lists_accepted_minions_with_status(api: Api) -> None:
    seed_fleet(api)
    fleet = api.get("/api/fleet")

    assert fleet["summary"] == {
        "total": 2,
        "online": 1,
        "offline": 1,
        "stale": 0,
        "unknown": 0,
        "pending_keys": 1,
    }
    assert fleet["columns"] == [
        {"grain": "app_version", "label": "App version"},
        {"grain": "hw:model", "label": "hw:model"},
    ]
    assert fleet["presence"]["method"] == "events"
    a, b = fleet["minions"]
    assert a["id"] == "a" and a["status"] == "online"
    assert a["os"] == "Debian 12" and a["salt_version"] == "3006.28" and a["ip"] == "172.18.0.3"
    assert a["columns"] == {"app_version": "2.4.1", "hw:model": "R2"}
    assert a["grains_source"] == "minion" and a["grains_at"] is not None
    assert b["status"] == "offline" and b["last_seen_at"] is not None
    assert b["os"] is None and b["columns"] == {"app_version": None, "hw:model": None}


def test_old_presence_makes_everyone_stale(api: Api) -> None:
    seed_fleet(api, presence_at=NOW - timedelta(minutes=30))
    summary = api.get("/api/fleet")["summary"]
    assert summary["stale"] == 2 and summary["online"] == 0


def test_minion_detail(api: Api) -> None:
    seed_fleet(api)
    api.seed(
        api.ingest.job_new,
        jid="j1",
        kind="local",
        fun="state.apply",
        at=NOW,
        user="alice",
        minions=["a"],
    )
    api.seed(
        api.ingest.job_return,
        jid="j1",
        kind="local",
        minion_id="a",
        fun="state.apply",
        at=NOW,
        data={},
        success=True,
        retcode=0,
    )
    api.seed(
        api.ingest.job_return,
        jid="internal",
        kind="local",
        minion_id="a",
        fun="test.ping",
        at=NOW,
        data=True,
        success=True,
        retcode=0,
        user="brine",
    )

    a = api.get("/api/minions/a")
    assert a["grains"] == GRAINS
    assert [p["connected"] for p in a["presence_history"]] == [True]
    assert [j["jid"] for j in a["recent_jobs"]] == ["j1"]  # brine's own job not recorded

    b = api.get("/api/minions/b")
    assert [p["connected"] for p in b["presence_history"]] == [False, True]  # newest first


def test_unknown_minion_is_404(api: Api) -> None:
    assert api.client.get("/api/minions/nope").status_code == 404
    assert api.client.get("/api/minions/nope/grains/history").status_code == 404


def test_grains_history_diffs(api: Api) -> None:
    v1 = {"os": "Debian", "app_version": "1.0", "old": 1}
    v2 = {"os": "Debian", "app_version": "1.1", "new": 2}
    api.seed(api.ingest.grains, "a", v1, at=NOW - timedelta(hours=1), source="minion")
    api.seed(api.ingest.grains, "a", v2, at=NOW, source="minion")

    newest, oldest = api.get("/api/minions/a/grains/history")
    assert newest["added"] == {"new": 2}
    assert newest["removed"] == {"old": 1}
    assert newest["changed"] == {"app_version": {"from": "1.0", "to": "1.1"}}
    assert oldest["added"] == v1


def seed_jobs(api: Api) -> None:
    for i, (jid, user) in enumerate(
        [("j1", "alice"), ("j2", "brine"), ("j3", "bob"), ("j4", "bob")]
    ):
        api.seed(
            api.ingest.job_new,
            jid=jid,
            kind="local",
            fun="state.apply",
            at=NOW + timedelta(seconds=i),
            user=user,
            minions=["a", "b"],
        )
    api.seed(
        api.ingest.job_return,
        jid="j3",
        kind="local",
        minion_id="a",
        fun="state.apply",
        at=NOW,
        data={},
        success=True,
        retcode=0,
    )
    api.seed(
        api.ingest.job_return,
        jid="j3",
        kind="local",
        minion_id="b",
        fun="state.apply",
        at=NOW,
        data={},
        success=False,
        retcode=2,
    )


def test_jobs_list_paginates_newest_first(api: Api) -> None:
    seed_jobs(api)
    page1 = api.get("/api/jobs", limit=2)
    assert [j["jid"] for j in page1["jobs"]] == ["j4", "j3"]
    assert page1["next_before"] == "j3"
    page2 = api.get("/api/jobs", limit=2, before="j3")
    assert [j["jid"] for j in page2["jobs"]] == ["j1"]  # j2 was brine's own: not recorded
    assert page2["next_before"] is None

    j3 = page1["jobs"][1]
    assert (j3["expected"], j3["returned"], j3["succeeded"], j3["failed"]) == (2, 2, 1, 1)


def test_jobs_filters(api: Api) -> None:
    seed_jobs(api)
    assert len(api.get("/api/jobs")["jobs"]) == 3
    assert [j["jid"] for j in api.get("/api/jobs", minion="b")["jobs"]] == ["j3"]
    assert api.get("/api/jobs", fun="test.ping")["jobs"] == []
    assert api.client.get("/api/jobs", params={"before": "nope"}).status_code == 400


def seed_sync_run(api: Api, run: str, at: datetime, reason: str = "connect") -> None:
    """A re-sync run on minion a: its five jobs, state.apply changing one state."""
    sync = {"aqua_sync": run, "reason": reason}
    funs = ["saltutil.sync_all", "saltutil.refresh_pillar", "grains.items"]
    for i, fun in enumerate([*funs, "state.show_top", "state.apply"]):
        api.seed(
            api.ingest.job_new,
            jid=f"{run}-{i}",
            kind="local",
            fun=fun,
            at=at + timedelta(seconds=i),
            target="a",
            target_type="glob",
            user="salt",
            minions=["a"],
            metadata=sync,
        )
    api.seed(
        api.ingest.job_return,
        jid=f"{run}-4",
        kind="local",
        minion_id="a",
        fun="state.apply",
        at=at + timedelta(seconds=5),
        data={
            "file_|-motd_|-/etc/motd_|-managed": {"result": True, "changes": {"diff": "+hi"}},
            "pkg_|-curl_|-curl_|-installed": {"result": True, "changes": {}},
        },
        success=True,
        retcode=0,
        user="salt",
        metadata=sync,
    )


def test_jobs_list_shows_a_re_sync_run_as_one_entry(api: Api) -> None:
    seed_jobs(api)  # j1, j3, j4 at NOW + 0..3 s
    seed_sync_run(api, "r1", NOW + timedelta(seconds=10))
    jobs = api.get("/api/jobs")["jobs"]
    assert [j["jid"] for j in jobs] == ["r1-4", "j4", "j3", "j1"]
    run = jobs[0]["sync"]
    assert (run["id"], run["reason"], run["changed"]) == ("r1", "connect", 1)
    assert run["steps"][0]["fun"] == "saltutil.sync_all"
    assert len(run["steps"]) == 5 and all(s["sync"] is None for s in run["steps"])
    assert jobs[1]["sync"] is None

    # A filter picks the runs with a matching job; the entry still has every step.
    (only,) = api.get("/api/jobs", fun="grains.items")["jobs"]
    assert only["jid"] == "r1-2" and len(only["sync"]["steps"]) == 5


def test_a_re_sync_runs_runner_job_is_one_of_its_steps(api: Api) -> None:
    api.seed(
        api.ingest.job_new,
        jid="r1",
        kind="runner",
        fun="aqua.sync",
        at=NOW + timedelta(seconds=9),
        target="master",
        user="Reactor",
    )
    seed_sync_run(api, "r1", NOW + timedelta(seconds=10))
    (entry,) = api.get("/api/jobs")["jobs"]
    assert [s["jid"] for s in entry["sync"]["steps"]][:2] == ["r1", "r1-0"]
    assert len(entry["sync"]["steps"]) == 6
    # Shown as its runner alone, the run still has its reason and every step.
    (only,) = api.get("/api/jobs", kind="runner")["jobs"]
    assert only["jid"] == "r1" and only["sync"]["reason"] == "connect"
    assert len(only["sync"]["steps"]) == 6


def test_jobs_list_never_splits_a_re_sync_run_across_pages(api: Api) -> None:
    seed_jobs(api)
    seed_sync_run(api, "r1", NOW + timedelta(seconds=10))
    seed_sync_run(api, "r2", NOW + timedelta(seconds=20))
    page1 = api.get("/api/jobs", limit=2)
    assert [j["jid"] for j in page1["jobs"]] == ["r2-4", "r1-4"]
    page2 = api.get("/api/jobs", limit=2, before=page1["next_before"])
    assert [j["jid"] for j in page2["jobs"]] == ["j4", "j3"]


def test_job_detail(api: Api) -> None:
    seed_jobs(api)
    api.seed(
        api.ingest.job_new,
        jid="j5",
        kind="local",
        fun="test.ping",
        at=NOW,
        user="bob",
        minions=["a", "b"],
    )
    api.seed(
        api.ingest.job_return,
        jid="j5",
        kind="local",
        minion_id="a",
        fun="test.ping",
        at=NOW,
        data=True,
        success=True,
        retcode=0,
    )
    job = api.get("/api/jobs/j5")
    assert job["missing"] == ["b"]
    assert [r["minion_id"] for r in job["results"]] == ["a"]
    assert job["results"][0]["data"] is True
    assert api.client.get("/api/jobs/nope").status_code == 404


def test_keys(api: Api) -> None:
    api.seed(api.ingest.keys, {"minions": ["a", "gone"], "minions_pre": ["c"]})
    api.seed(api.ingest.keys, {"minions": ["a"], "minions_pre": ["c"]})
    keys = api.get("/api/keys")
    assert [(k["id"], k["key_state"]) for k in keys] == [("a", "accepted"), ("c", "pending")]


def test_status_reports_collector_and_presence(api: Api) -> None:
    seed_fleet(api)
    status = api.get("/api/status")
    assert status["salt_api"]["connected"] is False
    assert status["salt_api"]["url"] == "https://salt.test:8000/"
    assert status["presence_method_configured"] == "auto"
    assert status["presence"]["method"] == "events"
    assert status["stale_after_minutes"] == 15


def test_fleet_columns_can_be_chosen_per_request(api: Api) -> None:
    seed_fleet(api)
    fleet = api.client.get("/api/fleet", params=[("column", "osfinger"), ("column", "app_version")])
    body = fleet.json()
    assert body["columns"] == [
        {"grain": "osfinger", "label": "osfinger"},
        {"grain": "app_version", "label": "App version"},  # configured label reused
    ]
    assert body["default_columns"][0] == {"grain": "app_version", "label": "App version"}
    a = next(m for m in body["minions"] if m["id"] == "a")
    assert a["columns"] == {"osfinger": "Debian-12", "app_version": "2.4.1"}


def test_fleet_columns_are_deduplicated_and_capped(api: Api) -> None:
    seed_fleet(api)
    params = [("column", "os"), ("column", " os "), ("column", "")]
    assert [c["grain"] for c in api.client.get("/api/fleet", params=params).json()["columns"]] == [
        "os"
    ]
    too_many = [("column", f"g{i}") for i in range(31)]
    assert api.client.get("/api/fleet", params=too_many).status_code == 422


def test_grain_keys_lists_top_level_and_nested(api: Api) -> None:
    seed_fleet(api)
    api.seed(
        api.ingest.grains, "b", {"os": "Debian", "hw": {"model": "R1"}}, at=NOW, source="minion"
    )
    keys = {k["key"]: k["minions"] for k in api.get("/api/grains/keys")}
    assert keys["os"] == 2
    assert keys["hw:model"] == 2
    assert keys["app_version"] == 1
    assert "hw" in keys


class FakeLiveClient:
    def __init__(self, result: dict[str, Any] | Exception) -> None:
        self.result = result
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def close(self) -> None:
        pass

    async def local(self, tgt: str, fun: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((tgt, fun, kwargs))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def use_live_client(api: Api, fake: FakeLiveClient) -> None:
    runtime = api.client.app.state.runtime  # type: ignore[attr-defined]
    runtime.client = fake
    runtime.memo.clear()  # a different master: nothing cached from the last one


def test_live_view_returns_what_the_minion_answered(api: Api) -> None:
    seed_fleet(api)
    fake = FakeLiveClient({"a": {"db": {"password": "<str>"}}})
    use_live_client(api, fake)
    view = api.get("/api/minions/a/live/pillar")
    assert view["answered"] is True and view["function"] == "pillar.obfuscate"
    assert view["data"] == {"db": {"password": "<str>"}}
    assert fake.calls == [
        ("a", "pillar.obfuscate", {"kwarg": {}, "tgt_type": "list", "salt_timeout": 10})
    ]


def test_live_view_passes_return_yaml_false(api: Api) -> None:
    seed_fleet(api)
    fake = FakeLiveClient({"a": {}})
    use_live_client(api, fake)
    api.get("/api/minions/a/live/beacons")
    assert fake.calls[0][1:] == (
        "beacons.list",
        {"kwarg": {"return_yaml": False}, "tgt_type": "list", "salt_timeout": 10},
    )


def test_live_view_reports_no_answer(api: Api) -> None:
    seed_fleet(api)
    use_live_client(api, FakeLiveClient({}))
    view = api.get("/api/minions/b/live/schedules")
    assert view["answered"] is False and view["data"] is None


def test_live_view_errors(api: Api) -> None:
    seed_fleet(api)
    assert api.client.get("/api/minions/nope/live/mine").status_code == 404
    assert api.client.get("/api/minions/a/live/secrets").status_code == 422
    use_live_client(api, FakeLiveClient(SaltApiUnavailable("down")))
    resp = api.client.get("/api/minions/a/live/mine")
    assert resp.status_code == 502 and "down" in resp.json()["detail"]


def test_jobs_search_and_kind_filter(api: Api) -> None:
    seed_jobs(api)
    api.seed(api.ingest.job_new, jid="r1", kind="runner", fun="manage.up", at=NOW, user="alice")
    api.seed(
        api.ingest.job_new,
        jid="c1",
        kind="local",
        fun="cmd.run",
        at=NOW,
        user="carol",
        target="rover-*",
    )
    assert [j["jid"] for j in api.get("/api/jobs", kind="runner")["jobs"]] == ["r1"]
    assert [j["jid"] for j in api.get("/api/jobs", q="ROVER")["jobs"]] == ["c1"]  # target
    assert [j["jid"] for j in api.get("/api/jobs", q="carol")["jobs"]] == ["c1"]  # user
    assert {j["jid"] for j in api.get("/api/jobs", q="state.")["jobs"]} == {"j1", "j3", "j4"}


def test_job_detail_parses_state_results(api: Api) -> None:
    out = {
        "file_|-motd_|-/etc/motd_|-managed": {"result": True, "comment": "ok", "changes": {"x": 1}}
    }
    api.seed(
        api.ingest.job_new,
        jid="s1",
        kind="local",
        fun="state.apply",
        at=NOW,
        user="alice",
        minions=["a"],
    )
    api.seed(
        api.ingest.job_return,
        jid="s1",
        kind="local",
        minion_id="a",
        fun="state.apply",
        at=NOW + timedelta(seconds=9),
        data=out,
        success=True,
        retcode=0,
    )
    job = api.get("/api/jobs/s1")
    assert job["finished_at"] is not None
    (result,) = job["results"]
    assert result["states"][0]["function"] == "file.managed" and result["states"][0]["changed"]


def test_state_runs_shows_each_minions_latest(api: Api) -> None:
    api.seed(api.ingest.keys, {"minions": ["a", "b", "c"]})
    ok = {"file_|-motd_|-/etc/motd_|-managed": {"result": True, "comment": "", "changes": {}}}
    bad = {"pkg_|-curl_|-curl_|-installed": {"result": False, "comment": "no", "changes": {}}}
    for jid, minion, data, offset in [
        ("old", "a", bad, 0),
        ("new", "a", ok, 60),
        ("b1", "b", bad, 30),
    ]:
        api.seed(
            api.ingest.job_new,
            jid=jid,
            kind="local",
            fun="state.apply",
            at=NOW + timedelta(seconds=offset),
            user="alice",
            minions=[minion],
        )
        api.seed(
            api.ingest.job_return,
            jid=jid,
            kind="local",
            minion_id=minion,
            fun="state.apply",
            at=NOW + timedelta(seconds=offset + 5),
            data=data,
            success=data is ok,
            retcode=0 if data is ok else 2,
        )
    runs = api.get("/api/jobs/state-runs")
    by_minion = {r["minion_id"]: r for r in runs["runs"]}
    assert by_minion["a"]["jid"] == "new" and by_minion["a"]["succeeded"] == 1
    assert (
        by_minion["b"]["failed"] == 1 and by_minion["b"]["states"][0]["function"] == "pkg.installed"
    )
    assert runs["never"] == ["c"]


class FakeWheelClient(FakeLiveClient):
    async def wheel(self, fun: str, **kwargs: Any) -> Any:
        self.calls.append(("", fun, kwargs))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_reactors_returns_only_the_reactor_setting(api: Api) -> None:
    config = {
        "reactor": [
            {"salt/minion/*/start": ["/srv/reactor/start.sls"]},
            {"custom/tag": "/srv/reactor/one.sls"},
        ],
        "external_auth": {"pam": {"brine": ["secret stuff"]}},
    }
    use_live_client(api, FakeWheelClient(config))
    resp = api.client.get("/api/reactors")
    assert resp.json() == [
        {"tag": "salt/minion/*/start", "sls": ["/srv/reactor/start.sls"]},
        {"tag": "custom/tag", "sls": ["/srv/reactor/one.sls"]},
    ]
    assert "secret" not in resp.text


def test_reactors_handles_none_configured_and_errors(api: Api) -> None:
    use_live_client(api, FakeWheelClient({}))
    assert api.get("/api/reactors") == []
    use_live_client(api, FakeWheelClient(SaltApiUnavailable("down")))
    assert api.client.get("/api/reactors").status_code == 502


def test_issues(api: Api) -> None:
    api.seed(api.ingest.keys, {"minions": ["a", "b", "c", "d"], "minions_pre": ["new"]})
    api.seed(api.ingest.presence, ["a", "b", "c"], at=NOW - timedelta(minutes=2), method="events")
    api.seed(api.ingest.presence, ["a", "b"], at=NOW, method="events")  # c went offline
    for mid, version in [("a", "3006.28"), ("b", "3006.28"), ("c", "3006.9")]:
        api.seed(api.ingest.grains, mid, {"saltversion": version}, at=NOW, source="minion")
    bad = {"cmd_|-calibrate_|-false_|-run": {"result": False, "comment": "no", "changes": {}}}
    api.seed(
        api.ingest.job_new,
        jid="s1",
        kind="local",
        fun="state.apply",
        at=NOW,
        user="root",
        minions=["a"],
    )
    api.seed(
        api.ingest.job_return,
        jid="s1",
        kind="local",
        minion_id="a",
        fun="state.apply",
        at=NOW,
        data=bad,
        success=False,
        retcode=2,
    )
    api.seed(
        api.ingest.job_new,
        jid="c1",
        kind="local",
        fun="cmd.run",
        at=NOW,
        user="root",
        target="*",
        minions=["a", "b"],
    )
    api.seed(
        api.ingest.job_return,
        jid="c1",
        kind="local",
        minion_id="b",
        fun="cmd.run",
        at=NOW,
        data="boom",
        success=False,
        retcode=1,
    )

    issues = api.get("/api/issues")
    keys = [i["key"] for i in issues]
    # The collector isn't running in tests, so salt-api shows as unreachable.
    assert keys[:2] == ["salt-api", "state:a"]
    assert {"key:new", "offline:c", "never:d", "version:c", "job-failed:c1"} <= set(keys)
    by_key = {i["key"]: i for i in issues}
    assert by_key["state:a"]["jid"] == "s1" and by_key["state:a"]["title"] == "a: 1 state failed"
    assert by_key["version:c"]["detail"] == "Most of the fleet runs 3006.28."
    assert by_key["job-failed:c1"]["title"] == "cmd.run failed on 1 minion"
    severities = [i["severity"] for i in issues]
    assert severities == sorted(severities, key=["critical", "warning", "info"].index)


def test_minions_on_another_salt_version_than_the_master(api: Api) -> None:
    api.seed(api.ingest.keys, {"minions": ["a", "b", "c"]})
    for mid, version in [("a", "3008.6"), ("b", "3008.10"), ("c", "3006.31")]:
        api.seed(api.ingest.grains, mid, {"saltversion": version}, at=NOW, source="minion")
    api.client.app.state.runtime.collector.status.master_version = "3008.6"  # type: ignore[attr-defined]

    by_key = {i["key"]: i for i in api.get("/api/issues")}
    assert "version:a" not in by_key
    assert by_key["version:b"]["severity"] == "warning"  # 3008.10 > 3008.6, not as text
    assert by_key["version:b"]["title"] == "b runs Salt 3008.10, newer than the master"
    assert by_key["version:c"]["severity"] == "info"
    assert "The master runs 3008.6." in by_key["version:c"]["detail"]
    assert api.get("/api/status")["salt_api"]["master_version"] == "3008.6"


def test_presence_blind_minions_are_stale_not_offline(api: Api) -> None:
    seed_fleet(api)  # a online, b offline
    api.seed(api.ingest.presence_blind, {"a": {"ipv4": ["10.0.0.1"]}})  # b has no cached IPs
    by_id = {m["id"]: m["status"] for m in api.get("/api/fleet")["minions"]}
    assert by_id == {"a": "online", "b": "stale"}
    keys = {k["id"]: k["status"] for k in api.get("/api/keys")}
    assert keys["b"] == "stale"
    issue_keys = [i["key"] for i in api.get("/api/issues")]
    assert "blind:b" in issue_keys and "offline:b" not in issue_keys


def test_settings_never_leak_secrets(tmp_path: Path) -> None:
    from tests.test_auth import FakeIdP, sign_in

    settings = parse_config(
        "salt_api: {url: 'https://salt.test:8000', username: brine, password: hunter2}\n"
        "auth: {issuer: 'https://accounts.example.com', client_id: id, client_secret: s3cret}\n"
        "roles: {viewer: ['*@example.com']}\n"
        f"database: 'sqlite:///{(tmp_path / 'brine.db').as_posix()}'\n",
        {},
    )
    idp = FakeIdP()
    app = create_app(settings, frontend_dist=Path("/nonexistent"), run_collector=False)
    with TestClient(app) as c:
        c.app.state.runtime.oidc = idp  # type: ignore[attr-defined]
        sign_in(c, idp, "alice@example.com")
        resp = c.get("/api/settings")
        # Nor do the session secret or sign-in tokens appear anywhere.
        secret = c.app.state.runtime.session_secret  # type: ignore[attr-defined]
    body = resp.json()
    assert "hunter2" not in resp.text and "s3cret" not in resp.text and secret not in resp.text
    assert body["salt_api"]["username"] == "brine"
    assert body["database"]["backend"] == "sqlite"
    assert body["database"]["url"].startswith("sqlite:///")
    assert body["auth"]["configured"] is True
    assert body["auth"]["display_name"] == "accounts.example.com"
    # Counts only: who holds which role isn't shown to every viewer.
    assert body["auth"]["role_patterns"] == {"viewer": 1, "operator": 0, "admin": 0}
    assert "@example.com" not in json.dumps(body["auth"])
    assert body["presence"]["method"] == "auto"


def test_settings_hide_database_passwords(tmp_path: Path) -> None:
    from app.api.system import settings_view  # noqa: F401  (import check only)
    from app.db import async_url

    url = async_url("postgresql://brine:pw@db:5432/brine")
    shown = url.set(drivername=url.get_backend_name()).render_as_string(hide_password=True)
    assert shown == "postgresql://brine:***@db:5432/brine"


def test_grain_values_groups_the_fleet(api: Api) -> None:
    api.seed(api.ingest.keys, {"minions": ["a", "b", "c", "d"], "minions_pre": ["p"]})
    for mid, grains in [
        ("a", {"app_version": "2.4.1", "roles": ["rover", "lidar"], "hw": {"model": "R2"}}),
        ("b", {"app_version": "2.4.1", "roles": ["rover", "lidar"], "hw": {"model": "R2"}}),
        ("c", {"app_version": "2.3.0", "roles": ["dock"], "hw": {"model": "D1"}}),
    ]:
        api.seed(api.ingest.grains, mid, grains, at=NOW, source="minion")

    dist = api.get("/api/grains/values", grain="app_version")
    assert dist["total"] == 4
    assert [(v["text"], v["minions"]) for v in dist["values"]] == [
        ("2.4.1", ["a", "b"]),
        ("2.3.0", ["c"]),
    ]
    assert dist["missing"] == ["d"]  # never reported grains; pending keys aren't counted

    roles = api.get("/api/grains/values", grain="roles")["values"]
    assert roles[0]["text"] == "rover, lidar" and roles[0]["value"] == ["rover", "lidar"]
    nested = api.get("/api/grains/values", grain="hw:model")["values"]
    assert [v["text"] for v in nested] == ["R2", "D1"]
    assert api.client.get("/api/grains/values").status_code == 422


class FakeGrainsClient(FakeLiveClient):
    async def local(self, tgt: str, fun: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((tgt, fun, kwargs))
        return {tgt: True} if fun == "saltutil.refresh_grains" else {tgt: {"os": "Ubuntu"}}


def test_refresh_grains_refreshes_then_stores_them(api: Api) -> None:
    seed_fleet(api)
    fake = FakeGrainsClient({})
    use_live_client(api, fake)
    assert api.client.post("/api/minions/a/grains/refresh", headers=CSRF).status_code == 204
    assert [fun for _, fun, _ in fake.calls] == ["saltutil.refresh_grains", "grains.items"]
    assert api.get("/api/minions/a")["grains"] == {"os": "Ubuntu"}
    entries = api.get("/api/audit", action="grains.")["entries"]
    assert [(e["action"], e["target"]) for e in entries] == [("grains.refresh", "a")]


def test_refresh_grains_errors(api: Api) -> None:
    seed_fleet(api)

    def post(mid: str) -> httpx.Response:
        resp: httpx.Response = api.client.post(f"/api/minions/{mid}/grains/refresh", headers=CSRF)
        return resp

    assert post("nope").status_code == 404
    assert post("b").status_code == 409  # offline
    use_live_client(api, FakeLiveClient({}))
    assert post("a").status_code == 504  # didn't answer
    use_live_client(
        api, FakeLiveClient(SaltApiForbidden("brine's Salt account isn't allowed", 403))
    )
    resp = post("a")
    assert resp.status_code == 403 and "isn't allowed" in resp.json()["detail"]


class FakePresenceClient(FakeLiveClient):
    async def wheel(self, fun: str, **kwargs: Any) -> Any:
        self.calls.append(("", fun, kwargs))
        if isinstance(self.result, Exception):
            raise self.result
        return list(self.result)


def use_presence_client(api: Api, fake: FakePresenceClient) -> None:
    api.client.app.state.runtime.collector.client = fake  # type: ignore[attr-defined]


def test_check_presence_now(api: Api) -> None:
    seed_fleet(api, presence_at=NOW - timedelta(hours=1))  # stale: a online, b offline
    fake = FakePresenceClient({"b": True})
    use_presence_client(api, fake)
    assert api.client.post("/api/fleet/presence/check", headers=CSRF).status_code == 204
    assert [fun for _, fun, _ in fake.calls] == ["minions.connected"]  # events can't be asked
    statuses = {m["id"]: m["status"] for m in api.get("/api/fleet")["minions"]}
    assert statuses == {"a": "offline", "b": "online"}
    # Asked again straight away, the check just made is as good as a new one.
    assert api.client.post("/api/fleet/presence/check", headers=CSRF).status_code == 204
    assert len(fake.calls) == 1


def test_check_presence_reports_salt_api_errors(api: Api) -> None:
    use_presence_client(api, FakePresenceClient(SaltApiUnavailable("down")))
    assert api.client.post("/api/fleet/presence/check", headers=CSRF).status_code == 502


# lemon: resolving its own hostname gives every local address, the Docker bridge first.
LEMON = {
    "fqdn_ip4": ["172.17.0.1", "100.100.1.94", "10.1.10.94", "192.168.66.94"],
    "ipv4": ["10.1.10.94", "100.100.1.94", "127.0.0.1", "172.17.0.1", "192.168.66.94"],
    "ip4_interfaces": {
        "docker0": ["172.17.0.1"],
        "eth0": ["192.168.66.94"],
        "lo": ["127.0.0.1"],
        "tailscale0": ["100.100.1.94"],
        "wlan0": ["10.1.10.94"],
    },
}


def test_primary_ip_skips_bridges_and_loopback() -> None:
    assert primary_ip(LEMON) == "192.168.66.94"
    bridged = {
        "ip4_interfaces": {
            "br-1a2b": ["172.18.0.1"],
            "l4tbr0": ["192.168.55.1"],
            "veth9": ["169.254.3.1"],
            "tailscale0": ["100.100.1.5"],
        }
    }
    assert primary_ip(bridged) == "100.100.1.5"
    assert primary_ip({"fqdn_ip4": ["127.0.1.1"], "ipv4": ["10.0.0.7"]}) == "10.0.0.7"
    assert primary_ip({"ip4_interfaces": {"docker0": ["172.17.0.1"]}}) is None


def test_fleet_shows_where_the_master_sees_a_minion_from(api: Api) -> None:
    seed_fleet(api)
    api.seed(api.ingest.grains, "a", LEMON, at=NOW, source="minion")
    assert api.get("/api/minions/a")["ip"] == "192.168.66.94"  # from grains
    api.seed(api.ingest.minion_addresses, {"a": "10.1.10.94"})
    assert api.get("/api/minions/a")["ip"] == "10.1.10.94"
    assert {m["id"]: m["ip"] for m in api.get("/api/fleet")["minions"]}["a"] == "10.1.10.94"


def test_grains_compare_leaves_out_what_every_machine_has_its_own_of(api: Api) -> None:
    seed_fleet(api)
    ours = {"id": "a", "os": "Ubuntu", "hw": {"model": "R2", "rev": 3}, "roles": ["rover"], "x": 1}
    theirs = {"id": "b", "os": "Ubuntu", "hw": {"model": "R1", "rev": 3}, "roles": ["dock"], "y": 2}
    api.seed(api.ingest.grains, "a", ours, at=NOW, source="minion")
    fleet = api.get("/api/grains/compare", reference="a")
    assert fleet["reference_sources"] == ["grains"]
    assert [m["minion_id"] for m in fleet["minions"]] == ["b"]
    assert fleet["minions"][0]["read"] is False  # b has no grains yet
    api.seed(api.ingest.grains, "b", theirs, at=NOW, source="minion")
    (b,) = api.get("/api/grains/compare", reference="a")["minions"]
    assert (b["read"], b["different"], b["only_reference"], b["only_minion"]) == (True, 2, 1, 1)
    diff = api.get("/api/grains/compare/b", reference="a")
    assert diff["sources_compared"] == ["grains"]
    assert [(d["name"], d["reference"], d["minion"]) for d in diff["differences"]] == [
        ("hw:model", "R2", "R1"),
        ("roles", '["rover"]', '["dock"]'),
        ("x", "1", None),
        ("y", None, "2"),
    ]
    assert [(d["name"], d["reference"]) for d in diff["same"]] == [
        ("hw:rev", "3"),
        ("os", "Ubuntu"),
    ]
    assert api.client.get("/api/grains/compare/c", params={"reference": "a"}).status_code == 404
