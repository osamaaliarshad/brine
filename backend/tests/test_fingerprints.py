"""Key fingerprints as the minion computes them (Salt 3008's key.finger doesn't)."""

from typing import Any

from app.salt.fingerprints import key_fingerprints, minion_finger

# rover-01's key from the demo fleet, and what `salt-call --local key.finger` printed for it on
# that minion (Salt 3008.6). The master's `salt-key -f` said 3a:5a:f8:... for the same key.
ROVER_PEM = """-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAtHfFnIWwzxSVPODVPvc6
QAN+FpmI7Bj9FGLXrsAZMMFRKtRTkhxoxmcx9m0Su/YFmwJo9FiWizNjnH5Ok/P0
YiVGBkK2xEMx1dwvKrGQqM2gmlnMYMyaX3l1sHpBis9gvlMIqytk+bTie1qr3pZS
MerCHYeij0Es2N8cPjTuXJJOF1dLQ6lNQyj2OeRXn/8KoLuhzUUMxbH+1HPOy20q
muoSWU4BOcmDfkSkHMxFNQ13WT3dblk9eTlOuDZ+sy1816JaWHz1sXLUBXUUsXfy
LxzQVzUd4G4ytZlx7gFhHwaFcnc7P08aoOxhAFFTQrZ/ELBEdi/vYU8QCRjzOtXI
7wIDAQAB
-----END PUBLIC KEY-----
"""
ROVER_FINGER = (
    "40:e7:b2:93:b5:13:39:95:97:8a:93:08:5a:b7:47:b4:"
    "e4:bf:2b:ab:6b:f6:9e:38:f6:80:07:a2:30:f8:e8:34"
)


def test_matches_what_the_minion_prints() -> None:
    assert minion_finger(ROVER_PEM) == ROVER_FINGER
    assert minion_finger(ROVER_PEM.rstrip("\n")) == ROVER_FINGER  # key cache without the newline
    assert minion_finger(ROVER_PEM.replace("\n", "\r\n")) == ROVER_FINGER


class FakeMaster:
    def __init__(self, perms: list[Any]) -> None:
        self.perms = perms
        self.calls: list[str] = []

    async def permissions(self) -> list[Any]:
        return self.perms

    async def wheel(self, fun: str, **kwargs: Any) -> Any:
        self.calls.append(fun)
        if fun == "key.print":
            return {
                "minions": {"rover-01": ROVER_PEM},
                "minions_denied": {"rover-09": [ROVER_PEM, ROVER_PEM]},
            }
        return {"minions": {"rover-01": "3a:5a"}}


async def test_hashes_the_keys_when_the_acl_allows_key_print() -> None:
    master = FakeMaster([{"@wheel": ["key.print$", "key.finger$"]}])
    assert await key_fingerprints(master, "rover-*") == {
        "minions": {"rover-01": ROVER_FINGER},
        "minions_denied": {"rover-09": [ROVER_FINGER, ROVER_FINGER]},
    }
    assert master.calls == ["key.print"]


async def test_falls_back_to_key_finger_without_it() -> None:
    master = FakeMaster([{"@wheel": ["key.finger$"]}])
    assert await key_fingerprints(master, "rover-01") == {"minions": {"rover-01": "3a:5a"}}
    assert master.calls == ["key.finger"]
