import time

from fastapi import APIRouter, Depends, Request
from sqlalchemy import LargeBinary, and_, cast, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.codes import (
    FORBIDDEN_RESOURCE, INVITATION_ALREADY_EXISTS, INVITATION_INVALID,
    INVITATION_OWNER_FORBIDDEN, OBJECT_NOT_FOUND,
)
from app.core.errors import AppError
from app.core.introspection import supports
from app.core.response import bulk, bulk_listing, created, deleted, edited, failed_item, listing, single
from app.core.rate_limit import rate_limit
from app.core.security import TokenPayload
from app.db.session import get_db
from app.deps.auth import require_access
from app.deps.ids import parse_ids
from app.deps.list_query import ListQuery, list_query
from app.deps.request_body import BulkBody, SingleBody, bulk_body, read_envelope, single_body
from app.models.cams import Cam
from app.models.connection import Connection, ConnectionResource
from app.models.switch import Switch
from app.models.invitation import Invitation
from app.models.user import User
from app.schemas.invitation import InvitationCreate, InvitationOut
from app.services.connection_access import accepted_connection_invitation, remove_device_invitations

router = APIRouter(prefix="/v1/invitations", tags=["invitations"])

MAX_BULK = 100


async def _invitation_create_body(request: Request) -> SingleBody[InvitationCreate]:
    # Single-object creation uses the shared parser but does not advertise the
    # bulk-only `partial` capability through its dependency declaration.
    return await single_body("invitation", InvitationCreate)(request)


async def _optional_partial_body(request: Request) -> bool:
    _, options = await read_envelope(request, optional=True)
    return options.partial_allowed


async def _optional_delete_body(request: Request) -> None:
    await read_envelope(request, optional=True)

INVITATIONS_FIELDS = ["id", "device_type", "device_id", "email", "status", "invited_by", "added_at", "updated_at"]
invitations_query = list_query(model=Invitation, sortable=INVITATIONS_FIELDS, searchable=INVITATIONS_FIELDS)

def _to_out(i: Invitation) -> dict:
    return InvitationOut(
        id=i.id,
        device_type=i.device_type,
        device_id=i.device_id,
        email=i.email,
        invited_by=i.invited_by,
        status=i.status,
        added_at=i.added_at,
        updated_at=i.updated_at,
    ).model_dump()

def _email_matches(column, email: str):
    # Compare normalized bytes so a MySQL accent-insensitive collation cannot
    # treat distinct recipients as the same account.
    return cast(func.lower(column), LargeBinary) == email.lower().encode("utf-8")


def _recipient_where(user: User):
    return or_(
        Invitation.recipient_id == user.id,
        and_(Invitation.recipient_id.is_(None), _email_matches(Invitation.email, user.email)),
    )


def _owned_connection_where(uid: int):
    return and_(
        Invitation.device_type == "connections",
        Invitation.device_id.in_(select(Connection.id).where(Connection.uid == uid)),
    )


async def _get_visible_invitation(
    id: int, payload: TokenPayload, db: AsyncSession, *, for_update: bool = False,
) -> tuple[Invitation, User]:
    invitation = await db.get(Invitation, id, with_for_update=for_update, populate_existing=for_update)
    if invitation is None:
        raise AppError(OBJECT_NOT_FOUND, "Приглашение не найдено")

    user = await db.get(User, payload.uid)
    if user is None:
        raise AppError(OBJECT_NOT_FOUND, "Пользователь не найден")

    if payload.role != "admin" and invitation.invited_by != payload.uid and not _is_recipient(invitation, user):
        owns_connection = invitation.device_type == "connections" and await db.scalar(
            select(Connection.id).where(Connection.id == invitation.device_id, Connection.uid == payload.uid)
        )
        if not owns_connection:
            raise AppError(OBJECT_NOT_FOUND, "Приглашение не найдено")

    return invitation, user


def _is_recipient(invitation: Invitation, user: User) -> bool:
    if invitation.recipient_id is not None:
        return invitation.recipient_id == user.id
    return invitation.email.lower() == user.email.lower()


def _connection_id_query(device_type: str, device_id: int):
    if device_type == "cams":
        return select(ConnectionResource.connection_id).join(
            Cam, Cam.connection_resource_id == ConnectionResource.id,
        ).where(Cam.id == device_id, ConnectionResource.resource_type == "camera")
    return select(Switch.connection_id).where(Switch.id == device_id, Switch.added_by == "auto")


async def _connection_id(device_type: str, device_id: int, db: AsyncSession) -> int | None:
    if device_type == "connections":
        return device_id
    return await db.scalar(_connection_id_query(device_type, device_id))


async def _lock_connection(connection_id: int, db: AsyncSession) -> Connection | None:
    return await db.get(Connection, connection_id, with_for_update=True, populate_existing=True)


async def _lock_targets(targets: list[tuple[str, int]], db: AsyncSession) -> None:
    connection_ids = set()
    for device_type, device_id in targets:
        connection_id = await _connection_id(device_type, device_id, db)
        if connection_id is not None:
            connection_ids.add(connection_id)
    if connection_ids:
        await db.execute(
            select(Connection.id).where(Connection.id.in_(connection_ids)).order_by(Connection.id).with_for_update()
        )


async def _recipient_by_email(email: str, db: AsyncSession) -> User | None:
    return await db.scalar(select(User).where(_email_matches(User.email, email)).limit(1)
                           .with_for_update().execution_options(populate_existing=True))


async def _covered_by_connection(
    connection: Connection | None, recipient_id: int | None, db: AsyncSession,
) -> bool:
    return connection is not None and recipient_id is not None and await db.scalar(
        accepted_connection_invitation(connection.id, recipient_id).with_for_update()
    ) is not None


async def _invitation_exists(
    body: InvitationCreate, db: AsyncSession, *, recipient_id: int | None = None,
) -> bool:
    recipient = func.lower(Invitation.email) == body.email.lower()
    if recipient_id is not None:
        recipient = or_(recipient, Invitation.recipient_id == recipient_id)
    return await db.scalar(
        select(Invitation.id).where(
            Invitation.device_type == body.device_type,
            Invitation.device_id == body.device_id,
            recipient,
        ).with_for_update()
    ) is not None


async def _build_invitation(body: InvitationCreate, payload: TokenPayload, db: AsyncSession) -> Invitation:
    connection_id = await _connection_id(body.device_type, body.device_id, db)
    connection = await _lock_connection(connection_id, db) if connection_id is not None else None
    if body.device_type == "connections":
        owner_id = connection.uid if connection else None
    else:
        model = Cam if body.device_type == "cams" else Switch
        device = await db.get(model, body.device_id, with_for_update=True, populate_existing=True)
        owner_id = device.ownuser if device else None
        if connection is not None and connection.uid != owner_id:
            connection = None

    if owner_id is None:
        raise AppError(OBJECT_NOT_FOUND, "Устройство не найдено")
    if payload.role != "admin" and owner_id != payload.uid:
        raise AppError(FORBIDDEN_RESOURCE, "Приглашения может создавать только владелец или admin")

    owner = await db.get(User, owner_id)
    recipient = await _recipient_by_email(body.email, db) if connection is not None else None
    recipient_id = recipient.id if recipient is not None else None
    if recipient_id == owner_id or (owner is not None and owner.email.lower() == body.email.lower()):
        raise AppError(INVITATION_OWNER_FORBIDDEN, "Нельзя пригласить владельца устройства")

    if await _covered_by_connection(connection, recipient_id, db):
        raise AppError(INVITATION_ALREADY_EXISTS, "У этого пользователя уже есть приглашение на соединение")
    if await _invitation_exists(
        body, db, recipient_id=recipient_id if body.device_type == "connections" else None,
    ):
        raise AppError(INVITATION_ALREADY_EXISTS, "Этот email уже приглашён на устройство")

    return Invitation(
        device_type=body.device_type,
        device_id=body.device_id,
        email=body.email,
        recipient_id=recipient_id if body.device_type == "connections" else None,
        invited_by=payload.uid,
        status="pending",
        added_at=int(time.time()),
    )

@router.get("", dependencies=[Depends(rate_limit("invitations_read", capacity=60, per_minute=60))])
async def list_invitations(
    q: ListQuery = Depends(invitations_query),
    payload: TokenPayload = Depends(require_access),
    db: AsyncSession = Depends(get_db),
):
    user = await db.get(User, payload.uid)
    if user is None:
        raise AppError(OBJECT_NOT_FOUND, "Пользователь не найден")

    stmt = select(Invitation)
    if payload.role != "admin":
        stmt = stmt.where(
            or_(
                Invitation.invited_by == payload.uid,
                _recipient_where(user),
                _owned_connection_where(payload.uid),
            )
        )

    rows, total = await q.paginate(db, stmt)
    return listing("invitations", [_to_out(i) for i in rows], query=q, total=total)

@router.get("/pending", dependencies=[Depends(rate_limit("invitations_read", capacity=60, per_minute=60))])
async def list_pending_invitations(
    request: Request,
    q: ListQuery = Depends(invitations_query),
    payload: TokenPayload = Depends(require_access),
    db: AsyncSession = Depends(get_db),
):
    user = await db.get(User, payload.uid)
    if user is None:
        raise AppError(OBJECT_NOT_FOUND, "Пользователь не найден")
    stmt = select(Invitation).where(Invitation.status == "pending", _recipient_where(user))
    if not q.sort_by:
        q.sort_by = ["id"]
        q.raw["sort_by"] = "id"
        if "order" not in request.query_params:
            q.order = ["desc"]
    rows, total = await q.paginate(db, stmt)
    return listing("invitations", [_to_out(row) for row in rows], query=q, total=total)


@router.get("/{id}", dependencies=[Depends(rate_limit("invitations_read", capacity=60, per_minute=60))])
async def get_invitation(
    id: int,
    payload: TokenPayload = Depends(require_access),
    db: AsyncSession = Depends(get_db),
):
    invitation, _ = await _get_visible_invitation(id, payload, db)
    return single("invitation", _to_out(invitation))


@router.get("/bulk/{ids}", dependencies=[Depends(rate_limit("invitations_read", capacity=60, per_minute=60))])
@supports("bulk", max_bulk=MAX_BULK)
async def get_invitations_bulk(
    ids: str,
    payload: TokenPayload = Depends(require_access),
    db: AsyncSession = Depends(get_db),
):
    id_list = parse_ids(ids, MAX_BULK)
    rows = []
    for invitation_id in id_list:
        invitation, _ = await _get_visible_invitation(invitation_id, payload, db)
        rows.append(_to_out(invitation))
    return bulk_listing("invitations", rows, requested=len(id_list))

@router.post("", dependencies=[Depends(rate_limit("invitations_write", capacity=20, per_minute=20))])
async def create_invitation(
    body_: SingleBody[InvitationCreate] = Depends(_invitation_create_body),
    payload: TokenPayload = Depends(require_access),
    db: AsyncSession = Depends(get_db),
):
    body = body_.obj
    invitation = await _build_invitation(body, payload, db)
    db.add(invitation)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        code = INVITATION_ALREADY_EXISTS if await _invitation_exists(body, db) else INVITATION_INVALID
        raise AppError(code, "Этот email уже приглашён на устройство") from exc

    return created("invitation", _to_out(invitation))


@router.post("/bulk", dependencies=[Depends(rate_limit("invitations_write", capacity=20, per_minute=20))])
async def create_invitations_bulk(
    body: BulkBody[InvitationCreate] = Depends(bulk_body("invitations", InvitationCreate, max_items=MAX_BULK)),
    payload: TokenPayload = Depends(require_access),
    db: AsyncSession = Depends(get_db),
):
    partial = body.partial_allowed
    succeeded: list[dict] = []
    failed: list[dict] = body.invalid()
    pending: list[tuple[int, Invitation]] = []
    seen: set[tuple[str, int, str]] = set()
    if not partial:
        await _lock_targets([(item.device_type, item.device_id) for _, item in body.valid()], db)

    for index, item in body.valid():
        key = (item.device_type, item.device_id, item.email.lower())
        try:
            if key in seen:
                # Partial writes are committed per item; an earlier successful
                # item is already invited. Atomic duplicates are still 390.
                code = INVITATION_ALREADY_EXISTS if partial else INVITATION_INVALID
                raise AppError(code, "Этот email повторяется в запросе для устройства")
            invitation = await _build_invitation(item, payload, db)
            if partial:
                db.add(invitation)
                try:
                    await db.commit()
                except IntegrityError as exc:
                    await db.rollback()
                    code = INVITATION_ALREADY_EXISTS if await _invitation_exists(item, db) else INVITATION_INVALID
                    raise AppError(code, "Этот email уже приглашён на устройство") from exc
                succeeded.append(_to_out(invitation))
            else:
                pending.append((index, invitation))
            seen.add(key)
        except AppError as exc:
            if not partial:
                await db.rollback()
                raise
            await db.rollback()
            failed.append(failed_item(index, exc))

    if not partial:
        db.add_all([invitation for _, invitation in pending])
        try:
            await db.commit()
        except IntegrityError as exc:
            await db.rollback()
            code = INVITATION_INVALID
            for _, item in body.valid():
                if await _invitation_exists(item, db):
                    code = INVITATION_ALREADY_EXISTS
                    break
            raise AppError(code, "Приглашение уже существует") from exc
        succeeded = [_to_out(invitation) for _, invitation in pending]

    failed.sort(key=lambda entry: entry["id"])
    all_failed_code = None
    if partial and failed and not succeeded:
        causes = {getattr(item, "code", None) for item in failed}
        invitation_codes = {INVITATION_INVALID, INVITATION_ALREADY_EXISTS, INVITATION_OWNER_FORBIDDEN}
        if len(causes) > 1 and causes <= invitation_codes:
            # These causes all returned 390/400 before their dedicated codes.
            all_failed_code = INVITATION_INVALID
    return bulk("invitations", succeeded, failed, op="create", partial=partial,
                all_failed_code=all_failed_code)

@router.post("/{id}/accept", dependencies=[Depends(rate_limit("invitations_write", capacity=20, per_minute=20))])
async def accept_invitation(
    id: int,
    payload: TokenPayload = Depends(require_access),
    db: AsyncSession = Depends(get_db),
):
    """Custom action: the invitee (or admin) accepts the invitation."""
    invitation, user, connection = await _locked_invitation(id, payload, db)

    if payload.role != "admin" and not _is_recipient(invitation, user):
        raise AppError(FORBIDDEN_RESOURCE, "Принять приглашение может только приглашённый пользователь или admin")

    changed = invitation.status != "accepted"
    if invitation.device_type == "connections" and connection is None:
        raise AppError(OBJECT_NOT_FOUND, "Соединение не найдено")
    if changed or invitation.device_type != "connections":
        if invitation.recipient_id is None:
            recipient = await _recipient_by_email(invitation.email, db)
        else:
            recipient = await db.get(User, invitation.recipient_id, with_for_update=True, populate_existing=True)
        recipient_id = recipient.id if recipient is not None else None
        if payload.role != "admin" and recipient_id != user.id:
            raise AppError(FORBIDDEN_RESOURCE, "Принять приглашение может только приглашённый пользователь или admin")
        if await _covered_by_connection(connection, recipient_id, db):
            raise AppError(INVITATION_ALREADY_EXISTS, "У этого пользователя уже есть приглашение на соединение")
        if invitation.device_type == "connections":
            if recipient_id is None:
                raise AppError(OBJECT_NOT_FOUND, "Приглашённый пользователь не найден")
            if recipient_id == connection.uid:
                raise AppError(INVITATION_OWNER_FORBIDDEN, "Нельзя пригласить владельца соединения")
            invitation.recipient_id = recipient_id
            await remove_device_invitations(db, connection, recipient.email.lower())
    if changed:
        invitation.status = "accepted"
        invitation.updated_at = int(time.time())
        await db.commit()

    return edited("invitation", _to_out(invitation), changed=changed)


async def _locked_invitation(id: int, payload: TokenPayload, db: AsyncSession) -> tuple[Invitation, User, Connection | None]:
    invitation, _ = await _get_visible_invitation(id, payload, db)
    connection_id = await _connection_id(invitation.device_type, invitation.device_id, db)
    connection = await _lock_connection(connection_id, db) if connection_id is not None else None
    current, user = await _get_visible_invitation(id, payload, db, for_update=True)
    return current, user, connection


def _can_delete(invitation: Invitation, user: User, payload: TokenPayload, connection: Connection | None) -> bool:
    return (
        payload.role == "admin"
        or invitation.invited_by == payload.uid
        or _is_recipient(invitation, user)
        or (invitation.device_type == "connections" and connection is not None and connection.uid == payload.uid)
    )

@router.post("/{id}/decline", dependencies=[Depends(rate_limit("invitations_write", capacity=20, per_minute=20))])
async def decline_invitation(
    id: int,
    payload: TokenPayload = Depends(require_access),
    db: AsyncSession = Depends(get_db),
):
    """Custom action: the invitee (or admin) declines the invitation (it is removed)."""
    invitation, user, _ = await _locked_invitation(id, payload, db)

    if payload.role != "admin" and not _is_recipient(invitation, user):
        raise AppError(FORBIDDEN_RESOURCE, "Отклонить приглашение может только приглашённый пользователь или admin")

    await db.delete(invitation)
    await db.commit()

    return deleted("invitation", {"id": id})

@router.delete("/{id}", dependencies=[Depends(rate_limit("invitations_write", capacity=20, per_minute=20))])
async def delete_invitation(
    id: int,
    _body: None = Depends(_optional_delete_body),
    payload: TokenPayload = Depends(require_access),
    db: AsyncSession = Depends(get_db),
):
    invitation, user, connection = await _locked_invitation(id, payload, db)

    if not _can_delete(invitation, user, payload, connection):
        raise AppError(FORBIDDEN_RESOURCE, "Удалять может только отправитель, получатель или admin")

    await db.delete(invitation)
    await db.commit()

    return deleted("invitation", {"id": id})


@router.delete("/bulk/{ids}", dependencies=[Depends(rate_limit("invitations_write", capacity=20, per_minute=20))])
@supports("bulk", "partial", max_bulk=MAX_BULK)
async def delete_invitations_bulk(
    ids: str,
    partial_allowed: bool = Depends(_optional_partial_body),
    payload: TokenPayload = Depends(require_access),
    db: AsyncSession = Depends(get_db),
):
    id_list = parse_ids(ids, MAX_BULK)
    succeeded: list[dict] = []
    failed: list[dict] = []
    if not partial_allowed:
        targets = []
        for invitation_id in id_list:
            invitation, _ = await _get_visible_invitation(invitation_id, payload, db)
            targets.append((invitation.device_type, invitation.device_id))
        await _lock_targets(targets, db)
    for invitation_id in id_list:
        try:
            invitation, user, connection = await _locked_invitation(invitation_id, payload, db)
            if not _can_delete(invitation, user, payload, connection):
                raise AppError(FORBIDDEN_RESOURCE, "Удалять может только отправитель, получатель или admin")
            await db.delete(invitation)
            succeeded.append({"id": invitation_id})
            if partial_allowed:
                await db.commit()
        except AppError as exc:
            await db.rollback()
            if not partial_allowed:
                raise
            failed.append(failed_item(invitation_id, exc))
    if not partial_allowed or succeeded:
        await db.commit()
    return bulk(
        "invitations", succeeded, failed, op="delete", partial=partial_allowed,
        all_failed_code=failed[0].code if failed else None,
    )
