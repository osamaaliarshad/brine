"""Per-minion views fetched live from the minion through salt-api (not stored by brine).

These mirror SaltGUI's pillar/beacons/schedules/mine pages. Each answer says when it was
fetched; an offline minion simply doesn't answer.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import RuntimeDep, SessionDep
from app.api.fleet import reachable
from app.api.schemas import LiveView
from app.audit import record
from app.auth.users import CurrentUser, require_role
from app.models import Minion
from app.salt.client import SaltApiError, SaltApiForbidden

router = APIRouter()

LiveKind = Literal["pillar", "beacons", "schedules", "mine"]

# kind -> (execution function, kwargs). pillar.obfuscate keeps secret values out of the browser:
# it returns the structure with each value replaced by its type.
LIVE_CALLS: dict[str, tuple[str, dict[str, Any]]] = {
    "pillar": ("pillar.obfuscate", {}),
    "beacons": ("beacons.list", {"return_yaml": False}),
    "schedules": ("schedule.list", {"return_yaml": False}),
    "mine": ("mine.valid", {}),
}

LIVE_TIMEOUT_SECONDS = 10


@router.get("/minions/{minion_id}/live/{kind}", response_model=LiveView)
async def live_view(
    minion_id: str, kind: LiveKind, runtime: RuntimeDep, session: SessionDep, user: CurrentUser
) -> LiveView:
    if await session.get(Minion, minion_id) is None:
        raise HTTPException(404, f"no minion {minion_id!r}")
    fun, kwarg = LIVE_CALLS[kind]
    _, offline = await reachable(runtime, session)
    if minion_id in offline:
        return LiveView(
            kind=kind,
            function=fun,
            fetched_at=datetime.now(UTC),
            answered=False,
            offline=True,
            data=None,
        )
    try:
        result = await runtime.client.local(
            minion_id, fun, kwarg=kwarg, tgt_type="list", salt_timeout=LIVE_TIMEOUT_SECONDS
        )
    except SaltApiError as exc:
        raise HTTPException(502, f"salt-api: {exc}") from exc
    fetched_at = datetime.now(UTC)
    if minion_id not in result:
        return LiveView(kind=kind, function=fun, fetched_at=fetched_at, answered=False, data=None)
    if kind == "pillar":
        # Values are masked, but which keys a minion's pillar has is still worth an audit trail.
        await record(runtime.sessions, actor=user.email, action="pillar.view", target=minion_id)
    return LiveView(
        kind=kind, function=fun, fetched_at=fetched_at, answered=True, data=result[minion_id]
    )


@router.post(
    "/minions/{minion_id}/grains/refresh",
    status_code=204,
    dependencies=[Depends(require_role("operator"))],
)
async def refresh_grains(
    minion_id: str,
    runtime: RuntimeDep,
    session: SessionDep,
    user: CurrentUser,
) -> None:
    """Have an online minion re-read its grains (custom grain modules too), and store them."""
    if await session.get(Minion, minion_id) is None:
        raise HTTPException(404, f"no minion {minion_id!r}")
    ask, _ = await reachable(runtime, session)
    if minion_id not in ask:
        raise HTTPException(409, f"{minion_id} is offline")
    try:
        # One after the other: grains.items run alongside would read the old grains.
        for fun in ("saltutil.refresh_grains", "grains.items"):
            result = await runtime.client.local(
                minion_id, fun, tgt_type="list", salt_timeout=LIVE_TIMEOUT_SECONDS
            )
            if minion_id not in result:
                raise HTTPException(504, f"{minion_id} didn't answer {fun}")
    except SaltApiForbidden as exc:
        raise HTTPException(403, str(exc)) from exc
    except SaltApiError as exc:
        raise HTTPException(502, f"salt-api: {exc}") from exc
    grains = result[minion_id]
    if isinstance(grains, dict):
        changes = await runtime.ingest.grains(
            minion_id, grains, at=datetime.now(UTC), source="minion"
        )
        runtime.bus.publish_changes(changes)
    await record(runtime.sessions, actor=user.email, action="grains.refresh", target=minion_id)
