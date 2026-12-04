"""Short, leaderless transactions for camera claims and voluntary handoffs."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Set
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.node import Assignment, CameraAssignmentLock, Node
from app.models.runtime_config import NodeCapability
from app.services.cluster.leases import Lease


CAMERA_FUNCTIONS = ("ingest", "motion")


@dataclass
class CameraChanges:
    acquired: list[Lease]
    outgoing: int | None = None


async def capacities(db: AsyncSession, function: str, node_ids: Set[str]) -> dict[str, int | None]:
    result: dict[str, int | None] = dict.fromkeys(node_ids)
    if node_ids:
        rows = await db.execute(select(NodeCapability.node_id, NodeCapability.capacity).where(
            NodeCapability.capability == function, NodeCapability.node_id.in_(node_ids),
        ))
        result.update(rows.all())
    return result


def _fair_share(limits: dict[str, int], wanted: int) -> int:
    """Smallest common ceiling that fits the work after individual caps."""
    low, high = 0, min(wanted, max(limits.values(), default=0))
    while low < high:
        share = (low + high) // 2
        if sum(min(limit, share) for limit in limits.values()) < wanted:
            low = share + 1
        else:
            high = share
    return low


def _claim(db: AsyncSession, row: Assignment | None, function: str, resource_id: int,
           node_id: str, holder: str, now: int, ttl: int) -> Lease:
    expires_at = now + ttl
    if row is None:
        row = Assignment(function=function, resource_id=resource_id, generation=0)
        db.add(row)
    if row.owner_node_id != node_id or not row.expires_at or row.expires_at <= now:
        row.generation += 1
        row.motion_active = False
    row.owner_node_id = node_id
    row.holder = holder
    row.expires_at = expires_at
    row.updated_at = now
    row.transfer_node_id = None
    row.transfer_expires_at = None
    return Lease(function, resource_id, node_id, row.generation, expires_at, holder)


async def reconcile(db: AsyncSession, function: str, node_id: str, holder: str,
                    wanted: Set[int], missing: list[int], unowned_since: dict[int, int],
                    clock: Callable[[], int], ttl: int, renew_interval: int,
                    heartbeat_interval: int) -> CameraChanges:
    # All peers take this short transaction lock before reserving receiver
    # capacity or making camera claims. No process owns it between transactions.
    locked = await db.execute(update(CameraAssignmentLock).where(
        CameraAssignmentLock.function == function,
    ).values(sequence=CameraAssignmentLock.sequence + 1))
    new_lock = locked.rowcount == 0
    if new_lock:
        db.add(CameraAssignmentLock(function=function))
        await db.flush()

    nodes = (await db.scalars(select(Node).where(
        Node.heartbeat_at >= clock() - 2 * heartbeat_interval,
    ))).all()
    peers = {node.node_id: node for node in nodes if (node.capabilities or {}).get(function)}
    configured = await capacities(db, function, peers.keys())
    limits = {peer: len(wanted) if limit is None else limit for peer, limit in configured.items()}

    rows = (await db.scalars(select(Assignment).where(
        Assignment.function == function,
    ).order_by(Assignment.resource_id).with_for_update())).all()
    assignments = {row.resource_id: row for row in rows}
    now = clock()
    limits = {peer: limit for peer, limit in limits.items()
              if peers[peer].heartbeat_at >= now - 2 * heartbeat_interval}
    if node_id not in limits:
        await db.rollback()
        return CameraChanges([])

    live = {row.resource_id: row for row in rows if row.owner_node_id and row.expires_at > now}
    actual = Counter(row.owner_node_id for row in live.values())
    projected = actual.copy()
    reservations: dict[int, str] = {}
    for row in rows:
        receiver = row.transfer_node_id
        if (row.resource_id not in wanted or receiver is None or receiver not in limits or
                not row.transfer_expires_at or row.transfer_expires_at <= now or
                projected[receiver] >= limits[receiver]):
            continue
        reservations[row.resource_id] = receiver
        projected[receiver] += 1
        if row.resource_id in live:
            projected[row.owner_node_id] -= 1

    changes = CameraChanges([])
    share = _fair_share(limits, len(wanted))
    for resource_id in sorted(missing, key=lambda rid: (reservations.get(rid) != node_id, rid)):
        row = assignments.get(resource_id)
        receiver = reservations.get(resource_id)
        if resource_id in live:
            unowned_since.pop(resource_id, None)
            if row.owner_node_id == node_id and row.holder in (None, holder) and receiver is None:
                # The prior transaction may have committed just before losing
                # its DB response. Only the same process can adopt the lease.
                changes.acquired.append(_claim(db, row, function, resource_id, node_id, holder, now, ttl))
            continue
        if receiver is not None and receiver != node_id:
            unowned_since.pop(resource_id, None)
            continue
        first_unowned = unowned_since.setdefault(resource_id, now)
        if actual[node_id] >= limits[node_id]:
            continue
        if receiver is None:
            if projected[node_id] >= limits[node_id]:
                continue
            if projected[node_id] >= share and now - first_unowned < renew_interval:
                continue
            projected[node_id] += 1
        changes.acquired.append(_claim(db, row, function, resource_id, node_id, holder, now, ttl))
        actual[node_id] += 1
        reservations.pop(resource_id, None)
        unowned_since.pop(resource_id, None)

    acquired = {lease.resource_id for lease in changes.acquired}
    for resource_id in sorted(reservations.keys() & live.keys()):
        row = live[resource_id]
        if row.owner_node_id == node_id and row.holder == holder:
            changes.outgoing = resource_id
            break

    # A healthy receiver asks for one task only after free work is accounted
    # for. A difference of one is already balanced for indivisible tasks.
    receiver = peers[node_id]
    stable = now - receiver.started_at >= heartbeat_interval and receiver.heartbeat_at > receiver.started_at
    below_share = actual[node_id] < min(limits[node_id], share)
    if not reservations and wanted <= live.keys() | acquired and stable and below_share:
        candidates = [
            row for resource_id, row in live.items()
            if resource_id in wanted and row.owner_node_id in limits and row.owner_node_id != node_id
            and row.holder is not None
            and (projected[row.owner_node_id] > projected[node_id] + 1
                 or actual[row.owner_node_id] > limits[row.owner_node_id])
        ]
        if candidates:
            row = max(candidates, key=lambda item: (projected[item.owner_node_id], item.resource_id))
            row.transfer_node_id = node_id
            row.transfer_expires_at = now + max(ttl, 3 * renew_interval)

    # A peer's advertised capacity does not guarantee that it can request a
    # handoff. Release one surplus task even when no receiver has reserved it.
    capacity = configured[node_id]
    if changes.outgoing is None and capacity is not None and actual[node_id] > capacity:
        owned = [rid for rid, row in live.items() if row.owner_node_id == node_id and row.holder == holder]
        changes.outgoing = max(owned, default=None)

    if new_lock or changes.acquired or db.dirty:
        await db.commit()
    else:
        await db.rollback()
    return changes
