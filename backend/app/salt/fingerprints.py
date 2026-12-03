"""Minion key fingerprints, computed the way a minion computes its own.

An admin accepts a key after checking that the master's fingerprint for it matches what the
minion prints (`salt-call --local key.finger`). The minion hashes its key file without the
BEGIN/END lines. Salt 3006 and 3007 hash it the same way on the master, but Salt 3008's
`key.finger` hashes the whole PEM, so its fingerprints never match the minion's. brine
therefore reads the keys (`wheel key.print`) and hashes them as the minion does, on every
Salt version. If the service account isn't allowed `key.print`, it falls back to
`key.finger`, which is still right on 3006 and 3007.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Protocol

from app.salt.acl import missing

log = logging.getLogger(__name__)


class KeyReader(Protocol):
    async def permissions(self) -> list[Any]: ...
    async def wheel(self, fun: str, **kwargs: Any) -> Any: ...


def minion_finger(pem: str) -> str:
    """SHA-256 of the key without its first and last lines, as `salt.utils.crypt.pem_finger`
    does for a key file."""
    body = "".join([line for line in pem.splitlines(keepends=True) if line.strip()][1:-1])
    digest = hashlib.sha256(body.replace("\r\n", "\n").encode()).hexdigest()
    return ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))


async def key_fingerprints(client: KeyReader, match: str) -> Any:
    """Shaped like `wheel key.finger`: {"minions": {id: fingerprint}, "minions_pre": {...}}."""
    if missing(await client.permissions(), "wheel", ["key.print"]):
        log.debug("no key.print in brine's ACL; using key.finger (wrong on Salt 3008)")
        return await client.wheel("key.finger", match=match)
    pems = await client.wheel("key.print", match=match)
    if not isinstance(pems, dict):
        return pems
    found: dict[str, dict[str, Any]] = {}
    for status, keys in pems.items():
        if not isinstance(keys, dict):
            continue
        found[status] = {}
        for mid, pem in keys.items():
            if isinstance(pem, str):
                found[status][mid] = minion_finger(pem)
            elif isinstance(pem, list):  # several denied keys under one name
                found[status][mid] = [minion_finger(p) for p in pem if isinstance(p, str)]
    return found
