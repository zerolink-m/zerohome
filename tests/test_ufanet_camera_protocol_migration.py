from io import StringIO
from pathlib import Path

import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import mysql


def _migration():
    config = Config()
    config.set_main_option('script_location', str(Path(__file__).resolve().parents[1] / 'alembic'))
    return ScriptDirectory.from_config(config).get_revision('48600_ufanet_camera_protocol').module


def test_ufanet_protocol_backfill_and_downgrade(monkeypatch):
    migration = _migration()
    engine = sa.create_engine('sqlite://')
    with engine.begin() as db:
        db.exec_driver_sql('CREATE TABLE connections(id INTEGER PRIMARY KEY, provider TEXT, enabled INTEGER)')
        db.exec_driver_sql('CREATE TABLE connection_resources(id INTEGER PRIMARY KEY, connection_id INTEGER, resource_type TEXT, available INTEGER)')
        db.exec_driver_sql('CREATE TABLE cams(id INTEGER PRIMARY KEY, connection_resource_id INTEGER, protocol TEXT, updated_at INTEGER)')
        db.exec_driver_sql("INSERT INTO connections VALUES (1, 'ufanet-smart-home', 0), (2, 'other', 1), (3, 'UFANET-SMART-HOME', 1)")
        db.exec_driver_sql("INSERT INTO connection_resources VALUES (1, 1, 'camera', 0), (2, 2, 'camera', 1), (3, 1, 'skud', 1), (4, 1, 'camera', 1), (5, 3, 'camera', 1)")
        db.exec_driver_sql("INSERT INTO cams VALUES (1, 1, NULL, 12), (2, 2, NULL, 12), (3, 3, NULL, 12), (4, NULL, 'rtsp', 12), (5, 4, 'rtsp', 12), (6, 5, NULL, 12), (7, 2, 'ufanet-smart-home', 12)")
        monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(db)))

        def rows():
            return db.exec_driver_sql('SELECT protocol, updated_at FROM cams ORDER BY id').all()

        before = rows()
        migration.upgrade()
        assert rows() == [('ufanet-smart-home', 12), *before[1:]]
        migration.upgrade()
        assert rows() == [('ufanet-smart-home', 12), *before[1:]]
        migration.downgrade()
        assert rows() == before


def test_ufanet_protocol_migration_compiles_for_mysql(monkeypatch):
    migration = _migration()
    output = StringIO()
    ctx = MigrationContext.configure(dialect=mysql.dialect(), opts={'as_sql': True, 'literal_binds': True, 'output_buffer': output})
    monkeypatch.setattr(migration, 'op', Operations(ctx))
    migration.upgrade()
    migration.downgrade()
    sql = output.getvalue()
    assert sql.count('UPDATE cams SET protocol=') == 2
    assert 'CAST(connections.provider AS BINARY)' in sql
    assert "cams.protocol IS NULL" in sql and "SET protocol=NULL" in sql
