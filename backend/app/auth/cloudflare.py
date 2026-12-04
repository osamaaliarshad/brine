"""Cloudflare Access: the identity Cloudflare signs onto every request it lets through.

Cloudflare puts a JWT in the `Cf-Access-Jwt-Assertion` header of each request that passed the
Access application. brine checks it on every request (signature against the team's published
keys, issuer, audience, expiry), so a request that went around Cloudflare, or carries a forged
header, gets nothing. See docs/oidc-providers.md for the Cloudflare side.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from joserfc import jwt
from joserfc.errors import InvalidKeyIdError, JoseError
from joserfc.jwk import KeySet

from app.config import AuthConfig

log = logging.getLogger(__name__)

TOKEN_HEADER = "Cf-Access-Jwt-Assertion"  # noqa: S105 (a header name, not a secret)
LEEWAY_SECONDS = 60  # clock drift between Cloudflare and brine's host
REFETCH_SECONDS = 60  # a token signed with an unknown key re-fetches the keys at most this often


class AccessDenied(Exception):
    """No token, or one that doesn't check out: a 401."""


class KeysUnavailable(Exception):
    """Cloudflare's signing keys couldn't be fetched, and none are cached: a 503."""


class CloudflareAccess:
    def __init__(
        self,
        team_domain: str,
        aud: str,
        fetch_keys: Callable[[str], Awaitable[Any]] | None = None,
    ) -> None:
        self.issuer = f"https://{team_domain}"
        self.certs_url = f"{self.issuer}/cdn-cgi/access/certs"
        self.logout_url = f"{self.issuer}/cdn-cgi/access/logout"
        self.aud = aud
        self._fetch_keys = fetch_keys or _fetch_json
        self._keys: KeySet | None = None
        self._fetched_at = -math.inf
        self._lock = asyncio.Lock()
        # email -> iat of the session last recorded as auth.login (see auth/users.py)
        self.recorded_sessions: dict[str, int | None] = {}
        self.record_lock = asyncio.Lock()

    async def _key_set(self, refresh: bool = False) -> KeySet:
        async with self._lock:
            recent = time.monotonic() - self._fetched_at < REFETCH_SECONDS
            if self._keys is not None and (not refresh or recent):
                return self._keys
            try:
                keys = KeySet.import_key_set(await self._fetch_keys(self.certs_url))
            except (httpx.HTTPError, JoseError, ValueError, KeyError, TypeError) as exc:
                if self._keys is None:
                    raise KeysUnavailable(f"can't fetch {self.certs_url}: {exc}") from exc
                log.warning(
                    "couldn't refresh Cloudflare Access keys, keeping the old ones: %s", exc
                )
                return self._keys
            self._keys, self._fetched_at = keys, time.monotonic()
            return keys

    async def identity(self, token: str | None) -> tuple[str, int | None]:
        """The verified email in `token` and when Cloudflare signed them in (`iat`), or
        AccessDenied. Every request of one Cloudflare session carries the same `iat`."""
        if not token:
            raise AccessDenied("no Cloudflare Access token")
        try:
            try:
                decoded = jwt.decode(token, await self._key_set(), algorithms=["RS256"])
            except InvalidKeyIdError:  # Cloudflare rotated its keys since we fetched them
                decoded = jwt.decode(token, await self._key_set(refresh=True), algorithms=["RS256"])
            jwt.JWTClaimsRegistry(
                leeway=LEEWAY_SECONDS,
                iss={"essential": True, "value": self.issuer},
                aud={"essential": True, "value": self.aud},
                exp={"essential": True},
            ).validate(decoded.claims)
        except (JoseError, ValueError) as exc:
            raise AccessDenied(f"invalid Cloudflare Access token: {exc}") from exc
        email = decoded.claims.get("email")
        if not isinstance(email, str) or not email:
            # A service token signs requests with a common_name, not a person's email.
            raise AccessDenied("Cloudflare Access token has no email")
        iat = decoded.claims.get("iat")
        return email, iat if isinstance(iat, int) else None


def make_cloudflare_access(auth: AuthConfig) -> CloudflareAccess | None:
    if auth.provider != "cloudflare_access" or not auth.team_domain or not auth.aud:
        return None
    return CloudflareAccess(auth.team_domain, auth.aud)


async def _fetch_json(url: str) -> Any:
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.json()
