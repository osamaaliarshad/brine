"""Sign-in through Cloudflare Access, with tokens signed by a key of our own (no Cloudflare)."""

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import KeySet, OctKey, RSAKey

from app.auth.cloudflare import TOKEN_HEADER, CloudflareAccess
from app.config import ConfigError, parse_config
from app.main import create_app

TEAM = "team.cloudflareaccess.com"
ISS = f"https://{TEAM}"
AUD = "aud-tag-1234"

CONFIG = f"""
salt_api: {{url: 'https://salt.test:8000', username: brine, password: x}}
auth:
  provider: cloudflare_access
  team_domain: {TEAM}
  aud: ${{CF_ACCESS_AUD}}
  allowed_domains: [example.com]
roles:
  viewer: ["*@example.com", "*@other.com"]
  admin: ["boss@example.com"]
"""


class FakeCloudflare:
    """Publishes a key set at /cdn-cgi/access/certs and signs tokens with its private keys."""

    def __init__(self) -> None:
        self.keys = [RSAKey.generate_key(2048, parameters={"kid": "k1"})]
        self.fetches = 0
        self.down = False

    async def fetch(self, url: str) -> Any:
        assert url == f"{ISS}/cdn-cgi/access/certs"
        self.fetches += 1
        if self.down:
            raise httpx.ConnectError("no route to Cloudflare")
        return KeySet(list(self.keys)).as_dict(private=False)

    def rotate(self) -> None:
        self.keys = [RSAKey.generate_key(2048, parameters={"kid": f"k{len(self.keys) + 1}"})]

    def token(self, key: RSAKey | None = None, **claims: Any) -> str:
        now = int(time.time())
        body = {"iss": ISS, "aud": [AUD], "email": "alice@example.com", "iat": now}
        body |= {"nbf": now, "exp": now + 600} | claims
        body = {k: v for k, v in body.items() if v is not None}  # None leaves a claim out
        key = key or self.keys[-1]
        return jwt.encode({"alg": "RS256", "kid": key.kid}, body, key)


@pytest.fixture
def cf() -> FakeCloudflare:
    return FakeCloudflare()


@pytest.fixture
def client(tmp_path: Path, cf: FakeCloudflare) -> Iterator[TestClient]:
    settings = parse_config(
        CONFIG + f"database: 'sqlite:///{(tmp_path / 'brine.db').as_posix()}'\n",
        {"CF_ACCESS_AUD": AUD},
    )
    app = create_app(settings, frontend_dist=Path("/nonexistent"), run_collector=False)
    with TestClient(app) as c:
        c.app.state.runtime.access = CloudflareAccess(TEAM, AUD, fetch_keys=cf.fetch)  # type: ignore[attr-defined]
        yield c


def me(c: TestClient, token: str | None) -> httpx.Response:
    headers = {TOKEN_HEADER: token} if token is not None else {}
    resp: httpx.Response = c.get("/api/auth/me", headers=headers)
    return resp


def test_a_valid_token_signs_you_in_with_your_role(client: TestClient, cf: FakeCloudflare) -> None:
    assert me(client, cf.token()).json() == {
        "email": "alice@example.com",
        "name": "alice@example.com",
        "picture": None,
        "role": "viewer",
        "provider": "cloudflare_access",
    }
    assert me(client, cf.token(email="boss@example.com")).json()["role"] == "admin"


def test_every_request_needs_a_token_except_health(client: TestClient, cf: FakeCloudflare) -> None:
    for path in ["/api/fleet", "/api/keys", "/api/audit", "/api/auth/me"]:
        assert client.get(path).status_code == 401, path
        assert client.get(path, headers={TOKEN_HEADER: cf.token()}).status_code != 401, path
    assert client.get("/api/healthz").status_code == 200


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": ["another-app"]},
        {"iss": "https://evil.cloudflareaccess.com"},
        {"exp": int(time.time()) - 120},
        {"nbf": int(time.time()) + 300},
        {"exp": None},
        {"email": None, "common_name": "service-token"},
    ],
)
def test_bad_claims_are_refused(
    client: TestClient, cf: FakeCloudflare, claims: dict[str, Any]
) -> None:
    assert me(client, cf.token(**claims)).status_code == 401


def test_forged_and_garbage_tokens_are_refused(client: TestClient, cf: FakeCloudflare) -> None:
    forger = RSAKey.generate_key(2048, parameters={"kid": "k1"})  # same kid, wrong key
    assert me(client, cf.token(key=forger)).status_code == 401
    assert me(client, "not-a-jwt").status_code == 401
    assert me(client, "").status_code == 401
    claims = {"iss": ISS, "aud": [AUD], "email": "a@example.com", "exp": int(time.time()) + 60}
    hmac = jwt.encode({"alg": "HS256"}, claims, OctKey.import_key("x" * 32), algorithms=["HS256"])
    assert me(client, hmac).status_code == 401


def test_allowed_domains_and_roles_apply(client: TestClient, cf: FakeCloudflare) -> None:
    assert me(client, cf.token(email="mallory@other.com")).status_code == 401  # domain not allowed
    assert me(client, cf.token(email="carol@example.org")).status_code == 401


def test_rotated_keys_are_fetched_again_but_not_on_every_request(
    client: TestClient, cf: FakeCloudflare
) -> None:
    assert me(client, cf.token()).status_code == 200
    assert me(client, cf.token()).status_code == 200
    assert cf.fetches == 1  # cached
    cf.rotate()
    client.app.state.runtime.access._fetched_at -= 61  # type: ignore[attr-defined]  # a minute on
    assert me(client, cf.token()).status_code == 200
    assert cf.fetches == 2
    # An unknown kid right after a fetch doesn't fetch again (no hammering Cloudflare).
    stranger = RSAKey.generate_key(2048, parameters={"kid": "nope"})
    assert me(client, cf.token(key=stranger)).status_code == 401
    assert cf.fetches == 2


def test_cloudflare_unreachable(client: TestClient, cf: FakeCloudflare) -> None:
    cf.down = True
    assert me(client, cf.token()).status_code == 503
    cf.down = False
    assert me(client, cf.token()).status_code == 200
    cf.down = True  # cached keys keep working
    assert me(client, cf.token()).status_code == 200


def test_info_login_and_logout(client: TestClient) -> None:
    assert client.get("/api/auth/info").json() == {
        "provider": "cloudflare_access",
        "display_name": "Cloudflare Access",
        "logout_url": f"{ISS}/cdn-cgi/access/logout",
    }
    resp = client.get("/api/auth/login", params={"next": "/jobs"}, follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/jobs"


def test_config_needs_team_domain_and_aud() -> None:
    base = (
        "salt_api: {url: 'https://s:8000', username: b, password: x}\n"
        "auth:\n  provider: cloudflare_access\n"
    )
    with pytest.raises(ConfigError, match="team_domain"):
        parse_config(base + f"  team_domain: {TEAM}\n", {})
    with pytest.raises(ConfigError):
        parse_config(base + f"  team_domain: https://{TEAM}\n  aud: x\n", {})


def sign_ins_and_outs(c: TestClient, cf: FakeCloudflare) -> list[tuple[str, str]]:
    headers = {TOKEN_HEADER: cf.token(email="boss@example.com", iat=1)}  # admin, to read it
    entries = c.get("/api/audit", params={"action": "auth."}, headers=headers).json()["entries"]
    return [
        (e["action"], e["actor"]) for e in reversed(entries) if e["actor"] != "boss@example.com"
    ]


def test_a_sign_in_is_recorded_once_per_cloudflare_session(
    client: TestClient, cf: FakeCloudflare
) -> None:
    now = int(time.time())
    for _ in range(3):
        assert me(client, cf.token(iat=now)).status_code == 200
    assert sign_ins_and_outs(client, cf) == [("auth.login", "alice@example.com")]
    # brine restarts: the last sign-in comes from the audit log, not logged again
    client.app.state.runtime.access = CloudflareAccess(TEAM, AUD, fetch_keys=cf.fetch)  # type: ignore[attr-defined]
    assert me(client, cf.token(iat=now)).status_code == 200
    assert sign_ins_and_outs(client, cf) == [("auth.login", "alice@example.com")]
    # signing in through Cloudflare again starts a new session
    assert me(client, cf.token(iat=now + 5)).status_code == 200
    assert sign_ins_and_outs(client, cf) == [("auth.login", "alice@example.com")] * 2


def test_sign_out_is_recorded_from_the_cloudflare_token(
    client: TestClient, cf: FakeCloudflare
) -> None:
    csrf = {"X-Requested-With": "brine"}
    assert (
        client.post("/api/auth/logout", headers=csrf | {TOKEN_HEADER: cf.token()}).status_code
        == 204
    )
    assert (
        client.post("/api/auth/logout", headers=csrf | {TOKEN_HEADER: "forged"}).status_code == 204
    )
    assert sign_ins_and_outs(client, cf) == [("auth.logout", "alice@example.com")]
