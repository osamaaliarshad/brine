"""Retirement watches: a package being removed from some minions (a Salt state purges it), watched
until none of them has it, so the state that removes it can be deleted.

Worked out on request from brine's package inventory; nothing runs on minions. A nodegroup's
members come from the master's cache, as on the Nodegroups page.
"""

from __future__ import annotations

from fnmatch import fnmatchcase

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy import select

from app.api.deps import RuntimeDep, SessionDep
from app.api.schemas import PackagePresent, PackageWatchIn, PackageWatchView
from app.audit import record
from app.auth.users import CurrentUser, require_role
from app.models import InventoryItem, InventoryRead, Minion, PackageWatch
from app.salt.client import SaltApiError

router = APIRouter()

PACKAGES = "packages"


async def _members(runtime: RuntimeDep, session: SessionDep, watch: PackageWatch) -> list[str]:
    accepted = set(await session.scalars(select(Minion.id).where(Minion.key_state == "accepted")))
    if watch.target_type == "glob":
        return sorted(m for m in accepted if fnmatchcase(m, watch.target))
    found = await runtime.client.runner("cache.grains", tgt=watch.target, tgt_type="nodegroup")
    return sorted(accepted & set(found)) if isinstance(found, dict) else []


async def watch_view(
    runtime: RuntimeDep, session: SessionDep, watch: PackageWatch
) -> PackageWatchView:
    view = PackageWatchView(
        id=watch.id,
        package=watch.package,
        target=watch.target,
        target_type=watch.target_type,
        note=watch.note,
        created_at=watch.created_at,
        created_by=watch.created_by,
        state="error",
    )
    try:
        members = await _members(runtime, session, watch)
    except SaltApiError as exc:
        view.error = f"Couldn't look up nodegroup {watch.target}: {exc}"
        return view
    if not members:
        view.state = "no_minions"
        return view
    has = await session.execute(
        select(InventoryItem.minion_id, InventoryItem.value).where(
            InventoryItem.source == PACKAGES,
            InventoryItem.name == watch.package,
            InventoryItem.minion_id.in_(members),
        )
    )
    present = {mid: version for mid, version in has}
    reads = {
        r.minion_id: r
        for r in await session.scalars(
            select(InventoryRead).where(
                InventoryRead.source == PACKAGES, InventoryRead.minion_id.in_(members)
            )
        )
    }
    for mid in members:
        if mid in present:
            view.present.append(PackagePresent(minion_id=mid, version=present[mid]))
            continue
        read = reads.get(mid)
        # A cut-short read doesn't prove the package is gone.
        if (
            read is None
            or read.read_at is None
            or read.read_at < watch.created_at
            or read.truncated
        ):
            view.unseen.append(mid)
        else:
            view.clean.append(mid)
    view.state = "present" if view.present else "waiting" if view.unseen else "done"
    return view


async def all_watches(runtime: RuntimeDep, session: SessionDep) -> list[PackageWatchView]:
    watches = await session.scalars(select(PackageWatch).order_by(PackageWatch.created_at))
    return [await watch_view(runtime, session, w) for w in watches]


@router.get("/inventory/watches", response_model=list[PackageWatchView])
async def list_watches(runtime: RuntimeDep, session: SessionDep) -> list[PackageWatchView]:
    return await all_watches(runtime, session)


@router.post(
    "/inventory/watches",
    response_model=PackageWatchView,
    status_code=201,
    dependencies=[Depends(require_role("operator"))],
)
async def create_watch(
    body: PackageWatchIn, runtime: RuntimeDep, session: SessionDep, user: CurrentUser
) -> PackageWatchView:
    watch = PackageWatch(
        package=body.package.strip(),
        target=body.target.strip(),
        target_type=body.target_type,
        note=(body.note or "").strip() or None,
        created_at=runtime.ingest.now(),
        created_by=user.email,
    )
    async with runtime.sessions() as s, s.begin():
        s.add(watch)
    await record(
        runtime.sessions,
        actor=user.email,
        action="watch.create",
        target=f"{watch.target_type}:{watch.target}",
        detail={"package": watch.package, "note": watch.note},
    )
    return await watch_view(runtime, session, watch)


@router.delete(
    "/inventory/watches/{watch_id}",
    status_code=204,
    dependencies=[Depends(require_role("operator"))],
)
async def delete_watch(watch_id: int, runtime: RuntimeDep, user: CurrentUser) -> Response:
    async with runtime.sessions() as s, s.begin():
        watch = await s.get(PackageWatch, watch_id)
        if watch is None:
            raise HTTPException(404, f"no watch {watch_id}")
        await s.delete(watch)
        gone = {"package": watch.package, "target": f"{watch.target_type}:{watch.target}"}
    await record(runtime.sessions, actor=user.email, action="watch.delete", detail=gone)
    return Response(status_code=204)
