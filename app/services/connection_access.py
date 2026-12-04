"""Invitation scope and membership shared by device and connection routes."""

from sqlalchemy import delete, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.cams import Cam
from app.models.connection import Connection, ConnectionResource
from app.models.invitation import Invitation
from app.models.switch import Switch


def accepted_connection_invitation(connection_id, recipient_id):
    return select(Invitation.id).where(
        Invitation.device_type == "connections",
        Invitation.device_id == connection_id,
        Invitation.status == "accepted",
        Invitation.recipient_id == recipient_id,
    ).correlate(Connection)


def camera_connection_access(recipient_id: int):
    return exists(
        select(ConnectionResource.id).join(Connection, Connection.id == ConnectionResource.connection_id)
        .where(
            ConnectionResource.id == Cam.connection_resource_id,
            ConnectionResource.resource_type == "camera",
            ConnectionResource.available == 1,
            Connection.uid == Cam.ownuser,
            Connection.enabled == 1,
            accepted_connection_invitation(Connection.id, recipient_id).exists(),
        ).correlate(Cam)
    )


def switch_connection_access(recipient_id: int):
    return exists(
        select(Connection.id).where(
            Connection.id == Switch.connection_id,
            Connection.uid == Switch.ownuser,
            Connection.enabled == 1,
            Switch.added_by == "auto",
            accepted_connection_invitation(Connection.id, recipient_id).exists(),
        ).correlate(Switch)
    )


async def remove_device_invitations(db: AsyncSession, connection: Connection, email: str) -> None:
    """Consume only grants for this recipient and this connection's devices."""
    cams = select(Cam.id).join(ConnectionResource, Cam.connection_resource_id == ConnectionResource.id).where(
        ConnectionResource.connection_id == connection.id,
        ConnectionResource.resource_type == "camera",
        Cam.ownuser == connection.uid,
    )
    switches = select(Switch.id).where(
        Switch.connection_id == connection.id,
        Switch.ownuser == connection.uid,
        Switch.added_by == "auto",
    )
    await db.execute(delete(Invitation).where(
        func.lower(Invitation.email) == email,
        or_(
            (Invitation.device_type == "cams") & Invitation.device_id.in_(cams),
            (Invitation.device_type == "switches") & Invitation.device_id.in_(switches),
        ),
    ))


async def remove_connection_invitations(db: AsyncSession, connection_id: int) -> None:
    await db.execute(delete(Invitation).where(
        Invitation.device_type == "connections",
        Invitation.device_id == connection_id,
    ))
