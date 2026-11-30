"""Check MySQL and cluster TCP from inside the running app container."""
import asyncio
import time

from sqlalchemy import select, text

from app.core.config import settings
from app.db.session import AsyncSessionLocal, engine
from app.models.node import Node
from app.models.runtime_config import GlobalSetting, NodeSetting
from app.services.cluster.identity import IDENTITY_FILE, get_node_id
from app.services.cluster.media_protocol import ProtocolError, parse_address


async def check_peer(node, default_port):
    try:
        host, port = parse_address(node.address, default_port)
        async with asyncio.timeout(3):
            _, writer = await asyncio.open_connection(host, port)
            writer.close()
            await writer.wait_closed()
    except (OSError, ValueError, ProtocolError) as exc:
        print(f"Node {node.node_id!r} at {node.address!r}: TCP failed ({type(exc).__name__}).")
        return False
    print(f"Node {node.node_id!r} at {node.address!r}: TCP OK.")
    return True


async def main():
    stage = "MySQL connection"
    try:
        if not IDENTITY_FILE.is_file():
            print("Local node identity file is missing.")
            return 1
        node_id = get_node_id()
        async with asyncio.timeout(8), AsyncSessionLocal() as db:
            await db.execute(text("SELECT 1"))
            print("MySQL connection: OK.")
            stage = "Cluster configuration"
            result = await db.execute(select(GlobalSetting.key, GlobalSetting.value).where(
                GlobalSetting.key.in_(("CLUSTER_ENABLED", "NODE_HEARTBEAT_INTERVAL_SECONDS"))
            ))
            values = {key: value for key, value in result}
            cluster_enabled = values.get("CLUSTER_ENABLED", settings.CLUSTER_ENABLED)
            nodes = (await db.scalars(select(Node).where(Node.node_id != node_id).order_by(Node.node_id))).all()
            local_port = await db.scalar(select(NodeSetting.value).where(
                NodeSetting.node_id == node_id, NodeSetting.key == "CLUSTER_MEDIA_PORT",
            ))
    except Exception as exc:
        print(f"{stage}: failed ({type(exc).__name__}).")
        return 1
    finally:
        await engine.dispose()

    print(f"Local node: {node_id!r}. Cluster: {'enabled' if cluster_enabled else 'disabled'}.")
    if not nodes:
        print("No other nodes registered.")
    if not cluster_enabled:
        print("Peer TCP checks skipped while cluster mode is disabled.")

    now = int(time.time())
    alive_within = 2 * int(values.get("NODE_HEARTBEAT_INTERVAL_SECONDS", settings.NODE_HEARTBEAT_INTERVAL_SECONDS))
    peers = []
    for node in nodes:
        age = max(0, now - node.heartbeat_at)
        if cluster_enabled and age <= alive_within:
            peers.append(node)
        else:
            print(f"Node {node.node_id!r}: last heartbeat {age}s ago"
                  f"{' (stale; TCP check skipped)' if cluster_enabled else ''}.")

    # The app uses its own configured media port for peer addresses without a port.
    port = int(local_port if local_port is not None else settings.CLUSTER_MEDIA_PORT)
    reachable = await asyncio.gather(*(check_peer(node, port) for node in peers))
    return 0 if all(reachable) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
