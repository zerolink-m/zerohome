from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory


migration = ScriptDirectory(str(Path(__file__).resolve().parents[1] / "alembic")).get_revision(
    "49000_user_personalization"
).module


def test_upgrade_resumes_after_partial_ddl():
    with sa.create_engine("sqlite://").begin() as db:
        db.exec_driver_sql("CREATE TABLE users (id INTEGER PRIMARY KEY)")
        with Operations.context(MigrationContext.configure(db)):
            migration.upgrade()
            db.exec_driver_sql("DROP TABLE user_tile_layout")
            db.exec_driver_sql("DROP INDEX ix_favorites_device")
            db.exec_driver_sql("INSERT INTO users (id) VALUES (1)")
            db.exec_driver_sql("INSERT INTO favorites VALUES (1, 1, 'cams', 1, 1, 1)")
            migration.upgrade()
            assert db.scalar(sa.text("SELECT count(*) FROM favorites")) == 1
            assert sa.inspect(db).has_table("user_tile_layout")
            assert sa.inspect(db).get_indexes("favorites")[0]["name"] == "ix_favorites_device"
            migration.upgrade()
            db.exec_driver_sql("DROP INDEX ix_favorites_device")
            db.exec_driver_sql("CREATE INDEX ix_favorites_device ON favorites (device_id)")
            with pytest.raises(RuntimeError, match="unexpected definition"):
                migration.upgrade()
