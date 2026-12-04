"""Compose profiles, node environment, migration lock and external-db updates."""
import asyncio
import fcntl
import gzip
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "migrate_locked", ROOT / "deploy" / "migrate_locked.py"
)
migrate_locked = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(migrate_locked)

from tests.test_deployment import FAKE_DOCKER


def _if_bodies(source, header):
    """Every if/fi whose header line contains `header`, including else branches."""
    lines = source.splitlines()
    bodies = []
    for start, line in enumerate(lines):
        if header not in line:
            continue
        depth = 0
        body = []
        for candidate in lines[start:]:
            stripped = candidate.strip()
            if stripped.startswith("if "):
                depth += 1
            body.append(candidate)
            if stripped == "fi":
                depth -= 1
                if depth == 0:
                    bodies.append(body)
                    break
        else:
            raise AssertionError(f"no closing fi for {header!r}")
    return bodies


def _compose_config(tmp_path, compose_file, extra, profile=None):
    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", "/tmp"),
        # Do not load the checkout .env (it is a secret file, not a fixture).
        "COMPOSE_DISABLE_ENV_FILE": "1",
        "DB_PASSWORD": "test-db-password",
        "DB_NAME": "zerocams",
        "DB_USER": "zerocams",
        # env_file defaults to /etc/zerohome/app.conf, which exists on the
        # deploy host but not in CI. Compose checks the file is present even
        # with --no-env-resolution, so point it at an empty fixture.
        "ZEROHOME_CONFIG": str(tmp_path / "app.conf"),
    }
    (tmp_path / "app.conf").write_text("")
    env.update(extra)
    command = [
        "docker", "compose",
        "--project-directory", str(tmp_path),
        "--env-file", "/dev/null",
        "-f", str(compose_file),
        "config", "--no-env-resolution", "--format", "json",
    ]
    if profile:
        command[2:2] = ["--profile", profile]
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_builtin_compose_has_db_migrate_and_app(tmp_path):
    rendered = _compose_config(
        tmp_path, ROOT / "templates" / "compose.yaml",
        {"MYSQL_ROOT_PASSWORD": "test-root-password"},
        profile="maintenance",
    )
    assert set(rendered["services"]) == {"db", "migrate", "app"}
    assert rendered["services"]["migrate"].get("profiles") == ["maintenance"]
    command = rendered["services"]["migrate"].get("command")
    assert command == ["python", "/app/deploy/migrate_locked.py"]
    app = rendered["services"]["app"]["environment"]
    assert app["DB_HOST"] == "db"
    assert app["DB_PORT"] == "3306"


@pytest.mark.parametrize("template", ["compose.yaml", "compose.external-db.yaml"])
def test_app_compose_keeps_identity_and_only_bootstrap_environment(tmp_path, template):
    compose = ROOT / "templates" / template
    rendered = _compose_config(
        tmp_path, compose,
        {"MYSQL_ROOT_PASSWORD": "test-root-password", "DB_HOST": "db.example"},
    )
    env = rendered["services"]["app"]["environment"]
    assert env["DB_HOST"] == ("db" if template == "compose.yaml" else "db.example")
    assert env["HOST"] == "0.0.0.0"
    assert env["PORT"] == "8000"
    assert env["CACHE_DIR"] == "/data/cache"
    assert env["MOTION_FILES_DIR"] == "/data/motion_files"
    forbidden = {
        "NODE_ID", "NODE_ADDRESS", "CLUSTER_ENABLED", "CLUSTER_SECRET",
        "CLUSTER_MEDIA_HOST", "CLUSTER_MEDIA_PORT", "STORAGE_BACKEND",
        "S3_ENDPOINT", "S3_BUCKET", "S3_ACCESS_KEY", "S3_SECRET_KEY", "S3_REGION",
        "MIGRATE_LOCK_TIMEOUT_SECONDS",
    }
    assert forbidden.isdisjoint(env)
    assert "VERSION" not in env
    app_volumes = rendered["services"]["app"]["volumes"]
    identity_mounts = [mount for mount in app_volumes if isinstance(mount, dict)
                       and mount.get("target") == "/data/zerocams"]
    assert len(identity_mounts) == 1 and identity_mounts[0].get("type") == "volume"
    identity_source = identity_mounts[0].get("source")
    other_named_volumes = {mount.get("source") for mount in app_volumes if isinstance(mount, dict)
                           and mount.get("target") in {"/data/motion_files", "/data/models"}}
    assert identity_source not in other_named_volumes
    assert "identity" in rendered["volumes"]


def test_external_compose_has_no_database_service(tmp_path):
    rendered = _compose_config(
        tmp_path, ROOT / "templates" / "compose.external-db.yaml",
        {"DB_HOST": "10.9.9.9", "DB_PORT": "3307"},
        profile="maintenance",
    )
    assert set(rendered["services"]) == {"app", "migrate"}
    assert "db" not in rendered["services"]
    app = rendered["services"]["app"]
    migrate = rendered["services"]["migrate"]
    assert app["environment"]["DB_HOST"] == "10.9.9.9"
    assert app["environment"]["DB_PORT"] == "3307"
    assert "depends_on" not in app
    assert "depends_on" not in migrate
    assert migrate.get("profiles") == ["maintenance"]
    assert "mysql" not in rendered.get("volumes", {})


class FakeLockConnection:
    def __init__(self, granted):
        self.granted = granted
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if "GET_LOCK" in sql:
            return (1 if self.granted else 0,)
        if "RELEASE_LOCK" in sql:
            return (1,)
        raise AssertionError(sql)


def test_migration_lock_grant_runs_upgrade_and_releases():
    connection = FakeLockConnection(granted=True)
    ran = []
    code = migrate_locked.migrate_under_lock(connection, lambda: ran.append("upgrade"), 300)
    assert code == 0
    assert ran == ["upgrade"]
    statements = [sql for sql, _params in connection.calls]
    assert statements[0] == migrate_locked.GET_LOCK_SQL
    assert statements[-1] == migrate_locked.RELEASE_LOCK_SQL
    assert connection.calls[0][1] == (migrate_locked.LOCK_NAME, 300)


def test_migration_lock_refusal_skips_upgrade_and_still_releases():
    connection = FakeLockConnection(granted=False)
    ran = []
    code = migrate_locked.migrate_under_lock(connection, lambda: ran.append("upgrade"), 300)
    assert code == 1
    assert ran == []
    statements = [sql for sql, _params in connection.calls]
    assert any("GET_LOCK" in sql for sql in statements)
    assert statements[-1] == migrate_locked.RELEASE_LOCK_SQL


def test_migration_lock_is_released_when_upgrade_raises():
    connection = FakeLockConnection(granted=True)

    def boom():
        raise RuntimeError("migration failed")

    with pytest.raises(RuntimeError, match="migration failed"):
        migrate_locked.migrate_under_lock(connection, boom, 5)
    assert connection.calls[-1][0] == migrate_locked.RELEASE_LOCK_SQL


class DyingLockConnection(FakeLockConnection):
    """Fake GET_LOCK session whose death the migrator can observe."""

    def __init__(self):
        super().__init__(granted=True)
        self.lock_lost = threading.Event()
        self.lock_lost_reason = ""

    def die(self):
        self.lock_lost_reason = "server has gone away"
        self.lock_lost.set()


def test_live_lock_connection_still_runs_upgrade():
    connection = DyingLockConnection()
    ran = []
    code = migrate_locked.migrate_under_lock(connection, lambda: ran.append("upgrade"), 5)
    assert code == 0
    assert ran == ["upgrade"]
    assert connection.calls[0][0] == migrate_locked.GET_LOCK_SQL
    assert connection.calls[-1][0] == migrate_locked.RELEASE_LOCK_SQL


def test_live_lock_connection_still_propagates_upgrade_errors():
    connection = DyingLockConnection()

    def boom():
        raise RuntimeError("migration failed")

    with pytest.raises(RuntimeError, match="migration failed"):
        migrate_locked.migrate_under_lock(connection, boom, 5)
    assert connection.calls[-1][0] == migrate_locked.RELEASE_LOCK_SQL


def test_already_lost_lock_does_not_start_upgrade(capsys):
    connection = DyingLockConnection()
    connection.die()
    ran = []
    code = migrate_locked.migrate_under_lock(connection, lambda: ran.append("upgrade"), 5)
    assert code == 1
    assert ran == []
    assert connection.calls[-1][0] == migrate_locked.RELEASE_LOCK_SQL
    assert "was lost during migration" in capsys.readouterr().err


def test_lock_connection_death_aborts_upgrade(capsys):
    connection = DyingLockConnection()
    started = threading.Event()
    finished = []

    def upgrade():
        started.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            time.sleep(0.01)
        finished.append("completed")

    def kill():
        assert started.wait(2)
        connection.die()

    threading.Thread(target=kill, daemon=True).start()
    code = migrate_locked.migrate_under_lock(connection, upgrade, 30)
    assert code == 1
    assert started.is_set()
    assert finished == []
    statements = [sql for sql, _params in connection.calls]
    assert statements[0] == migrate_locked.GET_LOCK_SQL
    assert statements[-1] == migrate_locked.RELEASE_LOCK_SQL
    err = capsys.readouterr().err
    assert "was lost during migration" in err
    assert "server has gone away" in err


def _bare_lock_holder():
    holder = migrate_locked.MysqlLockConnection.__new__(migrate_locked.MysqlLockConnection)
    holder.lock_lost = threading.Event()
    holder.lock_lost_reason = ""
    holder._conn = None
    holder._gate = None
    return holder


def test_closed_lock_socket_marks_lock_lost(monkeypatch):
    monkeypatch.setattr(migrate_locked, "LOCK_WATCH_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(migrate_locked, "HEARTBEAT_INTERVAL_SECONDS", 30)
    holder = _bare_lock_holder()
    holder._conn = SimpleNamespace(connected=True, _proto=SimpleNamespace(eof=True, exc=None))

    asyncio.run(holder._heartbeat_loop())

    assert holder.lock_lost.is_set()
    assert "closed" in holder.lock_lost_reason


def test_heartbeat_ping_failure_marks_lock_lost(monkeypatch):
    monkeypatch.setattr(migrate_locked, "LOCK_WATCH_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(migrate_locked, "HEARTBEAT_INTERVAL_SECONDS", 0)
    holder = _bare_lock_holder()

    class Boom:
        connected = True
        _proto = SimpleNamespace(eof=False, exc=None)

        def cursor(self):
            raise ConnectionError("server has gone away")

    async def drive():
        holder._gate = asyncio.Lock()
        holder._conn = Boom()
        await holder._heartbeat_loop()

    asyncio.run(drive())
    assert holder.lock_lost.is_set()
    assert "gone away" in holder.lock_lost_reason


def test_heartbeat_cancel_is_not_lock_loss():
    holder = _bare_lock_holder()
    holder._conn = SimpleNamespace(connected=True, _proto=SimpleNamespace(eof=False, exc=None))

    async def drive():
        task = asyncio.create_task(holder._heartbeat_loop())
        task.add_done_callback(holder._on_heartbeat_done)
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(drive())
    assert holder.lock_lost.is_set() is False


def test_heartbeat_task_failure_is_not_left_unread():
    holder = _bare_lock_holder()

    async def boom():
        raise ConnectionError("server has gone away")

    async def drive():
        task = asyncio.create_task(boom())
        task.add_done_callback(holder._on_heartbeat_done)
        with pytest.raises(ConnectionError):
            await task

    asyncio.run(drive())
    assert holder.lock_lost.is_set()
    assert "gone away" in holder.lock_lost_reason


def test_null_get_lock_is_not_a_grant():
    class NullConnection:
        def execute(self, sql, params=()):
            return (None,)

    assert migrate_locked.acquire_migration_lock(NullConnection(), "zerohome_migrate", 1) is False


def test_lock_timeout_rejects_negative_and_garbage():
    assert migrate_locked.lock_timeout_seconds("") == 300
    assert migrate_locked.lock_timeout_seconds("15") == 15
    with pytest.raises(SystemExit):
        migrate_locked.lock_timeout_seconds("-1")
    with pytest.raises(SystemExit):
        migrate_locked.lock_timeout_seconds("soon")


def test_lock_script_uses_settings_fields_not_database_url():
    source = (ROOT / "deploy" / "migrate_locked.py").read_text()
    assert 'environ["DATABASE_URL"]' not in source
    assert 'environ.get("DATABASE_URL"' not in source
    assert "make_url" not in source
    assert "urlsplit" not in source
    for field in ("DB_HOST", "DB_PORT", "DB_USER", "DB_PASSWORD", "DB_NAME"):
        assert f"settings.{field}" in source


def _run_update(tmp_path, extra, command=None):
    fake = tmp_path / "docker"
    fake.write_text(f"#!{sys.executable}\n" + FAKE_DOCKER)
    fake.chmod(0o755)
    log = tmp_path / "calls.jsonl"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "CALL_LOG": str(log),
        "TEST_MODE": "updated",
        "ZEROHOME_BACKUP_DIR": str(tmp_path / "backups"),
        **extra,
    }
    env.pop("ZEROHOME_IMAGE", None)
    if command is None or str(command[0]) == str(ROOT / "control.sh"):
        checkout = tmp_path / "checkout"
        shutil.copytree(ROOT / "deploy", checkout / "deploy")
        shutil.copytree(ROOT / "templates", checkout / "templates")
        local_control = shutil.copy2(ROOT / "control.sh", checkout)
        command = [local_control, *command[1:]] if command else ["bash", checkout / "deploy" / "update.sh"]
    result = subprocess.run(
        command,
        env=env, capture_output=True, text=True,
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    commands = [call["args"][5:] for call in calls if call["args"][0] == "compose"]
    return result, calls, commands


def test_control_update_explains_busy_lock(tmp_path):
    config = tmp_path / "deployment.conf"
    config.write_text("DB_HOST=shared-db\n")
    env = {**os.environ, "ZEROHOME_DEPLOY_CONFIG": str(config), "ZEROHOME_BACKUP_DIR": str(tmp_path)}
    with (tmp_path / "update.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = subprocess.run(
            [str(ROOT / "control.sh"), "update"], env=env, capture_output=True, text=True, timeout=5,
        )

    assert result.returncode == 0, result.stderr
    assert "уже выполняется другая операция ZeroHome" in result.stdout
    assert "./control.sh auto-update-logs" in result.stdout


def test_control_follows_auto_update_journal_without_deploy_config(tmp_path):
    journalctl = tmp_path / "journalctl"
    journalctl.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    journalctl.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
           "ZEROHOME_DEPLOY_CONFIG": str(tmp_path / "missing.conf")}
    result = subprocess.run(
        [str(ROOT / "control.sh"), "auto-update-logs"], env=env, capture_output=True, text=True, timeout=5,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["-u", "zerohome-update.service", "-n", "100", "--follow", "--no-pager"]


@pytest.mark.parametrize("command", ["join", "update"])
def test_control_preserves_standalone_external_migration_default(tmp_path, command):
    config = tmp_path / "deployment.conf"
    config.write_text("DB_HOST=shared-db\n")
    result, calls, commands = _run_update(
        tmp_path, {"ZEROHOME_DEPLOY_CONFIG": str(config), "ZEROHOME_MIGRATE": ""},
        [str(ROOT / "control.sh"), command],
    )
    assert result.returncode == 0, result.stderr
    assert all(
        call["args"][4].endswith("compose.external-db.yaml")
        for call in calls if call["args"][0] == "compose"
    )
    plan, apply = [args for args in commands if args[0] == "run"]
    assert plan[-1] == "--update-plan"
    assert apply[-2:] == ["--apply-update", "standalone"]
    assert "ZEROHOME_MIGRATE=0" in apply
    assert not any(args[0] == "exec" for args in commands)


def test_control_creates_and_uses_editable_compose_copy(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    for directory in ("deploy", "templates"):
        shutil.copytree(ROOT / directory, checkout / directory)
    control = shutil.copy2(ROOT / "control.sh", checkout)
    config = tmp_path / "deployment.conf"
    config.write_text("DB_HOST=shared-db\n")
    env = {"ZEROHOME_DEPLOY_CONFIG": str(config), "ZEROHOME_MIGRATE": "0"}
    init = [control, "compose-init"]
    subprocess.run(init, env={**os.environ, **env}, check=True)
    local = checkout / "docker-compose.yml"
    assert local.read_bytes() == (ROOT / "templates/compose.external-db.yaml").read_bytes()
    edited = local.read_text() + "\n# Site customization\n"
    local.write_text(edited)
    subprocess.run(init, env={**os.environ, **env}, check=True)
    assert local.read_text() == edited

    result, calls, _ = _run_update(tmp_path, env, [control, "update"])
    assert result.returncode == 0, result.stderr
    assert all(call["args"][4] == str(local) for call in calls if call["args"][0] == "compose")

    previous_calls = len(calls)
    result, calls, _ = _run_update(tmp_path, env, [control, "--mode", "builtin", "update"])
    assert result.returncode != 0
    assert "database layout does not match" in result.stderr
    assert [call["args"][5:] for call in calls[previous_calls:]] == [["config", "--format", "json"]]


@pytest.mark.parametrize("mode", ["updated", "backup-fail"])
def test_control_backs_up_builtin_mysql_without_stopping_app(tmp_path, mode):
    config = tmp_path / "deployment.conf"
    config.write_text("MYSQL_ROOT_PASSWORD=test-only\n")
    result, _, commands = _run_update(
        tmp_path, {"ZEROHOME_DEPLOY_CONFIG": str(config), "TEST_MODE": mode},
        [str(ROOT / "control.sh"), "backup"],
    )
    assert len(commands) == 1 and commands[0][:3] == ["exec", "-T", "db"]
    backups = list((tmp_path / "backups").glob("*.sql.gz"))
    if mode == "backup-fail":
        assert result.returncode != 0
        assert not backups
    else:
        assert result.returncode == 0, result.stderr
        assert len(backups) == 1
        assert gzip.decompress(backups[0].read_bytes()) == b"-- test database backup\n"
        assert backups[0].stat().st_mode & 0o777 == 0o600


def test_control_stops_only_the_app(tmp_path):
    config = tmp_path / "deployment.conf"
    config.write_text("MYSQL_ROOT_PASSWORD=test-only\n")
    result, _, commands = _run_update(
        tmp_path, {"ZEROHOME_DEPLOY_CONFIG": str(config)},
        [str(ROOT / "control.sh"), "stop"],
    )
    assert result.returncode == 0, result.stderr
    assert commands == [["stop", "-t", "60", "app"]]


def test_control_starts_app_with_deployment_config(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    control = shutil.copy2(ROOT / "control.sh", checkout)
    compose = checkout / "docker-compose.yml"
    shutil.copy2(ROOT / "templates/compose.external-db.yaml", compose)
    config = tmp_path / "deployment.conf"
    config.write_text("DB_HOST=shared-db\n")

    result, calls, commands = _run_update(
        tmp_path, {"ZEROHOME_DEPLOY_CONFIG": str(config)}, [control, "start"],
    )

    assert result.returncode == 0, result.stderr
    assert calls[0]["args"][:5] == ["compose", "--env-file", str(config), "-f", str(compose)]
    assert commands == [["up", "-d", "--no-build", "--no-recreate", "--wait", "--wait-timeout", "180", "app"]]


@pytest.mark.parametrize("schema_matches", [True, False])
def test_control_rebuild_remote_uses_committed_source_and_checks_schema(tmp_path, schema_matches):
    repo = tmp_path / "checkout"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    git("init", "-b", "main")
    (repo / "app").mkdir()
    version = repo / "app/version.py"
    version.write_text('APP_VERSION = "remote-version"\n')
    (repo / "Dockerfile").write_text("FROM scratch\n")
    git("add", "app/version.py", "Dockerfile")
    git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "remote snapshot")
    remote = tmp_path / "remote.git"
    git("clone", "--bare", ".", str(remote))
    git("remote", "add", "origin", str(remote))
    version.write_text('APP_VERSION = "local-edit"\n')
    (repo / ".env").write_text("LOCAL_ONLY=1\n")
    (repo / "docker-compose.yml").write_text(
        "name: test-host\nservices:\n  app:\n    image: test:stable\n"
    )
    config = repo / "deployment.conf"
    config.write_text("DB_HOST=example\n")
    control = shutil.copy2(ROOT / "control.sh", repo)
    docker = tmp_path / "docker"
    docker.write_text(f"#!{sys.executable}\n" + '''
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["CALL_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
if "build" in args:
    override = Path(args[args.index("build") - 1])
    build = json.loads(override.read_text())["services"]["app"]["build"]
    context = Path(build["context"])
    assert (context / "app/version.py").read_text() == 'APP_VERSION = "remote-version"\\n'
    assert (context / "Dockerfile").is_file()
    assert not (context / ".env").exists()
    assert "VERSION=remote-version" in args
elif "--check-heads" in args and os.environ["SCHEMA_MATCHES"] == "0":
    sys.exit(1)
''')
    docker.chmod(0o755)
    log = tmp_path / "calls"
    result = subprocess.run(
        [control, "rebuild"], cwd=repo, capture_output=True, text=True,
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
             "ZEROHOME_BACKUP_DIR": str(tmp_path / "backups"), "CALL_LOG": str(log),
             "ZEROHOME_DEPLOY_CONFIG": str(config),
             "SCHEMA_MATCHES": str(int(schema_matches))},
    )
    assert (result.returncode == 0) == schema_matches, result.stderr
    build, check, *deploy = [json.loads(line) for line in log.read_text().splitlines()]
    assert check[-3:] == ["alembic", "current", "--check-heads"]
    assert bool(deploy) == schema_matches
    if deploy:
        assert deploy[0][7:9] == ["up", "-d"]
        assert deploy[0][6] == check[6] == build[6]
    assert not Path(build[build.index("build") - 1]).parent.exists()
    assert version.read_text() == 'APP_VERSION = "local-edit"\n'


def test_update_external_db_branch_does_not_call_mysqldump():
    source = (ROOT / "deploy" / "update.sh").read_text()
    bodies = _if_bodies(source, 'if [[ "$external" == 1 ]]; then')
    body = next(candidate for candidate in bodies if any("refusing automatic backup" in line for line in candidate))
    else_at = next(i for i, line in enumerate(body) if line.strip() == "else")
    external_lines = body[:else_at]
    builtin_lines = body[else_at:]
    assert any("refusing automatic backup" in line for line in external_lines)
    assert not any("exec -T db" in line or "mysqldump --protocol" in line for line in external_lines)
    assert any("deploy/backup.sh" in line for line in builtin_lines)
    assert "mysqldump --protocol" in (ROOT / "deploy" / "backup.sh").read_text()


def test_update_external_db_does_not_dump_and_still_migrates(tmp_path):
    result, calls, commands = _run_update(tmp_path, {"ZEROHOME_EXTERNAL_DB": "1"})
    assert result.returncode == 0, result.stderr
    for call in calls:
        if call["args"][0] == "compose":
            assert call["args"][4].endswith("templates/compose.external-db.yaml")
    flat = [" ".join(command) for command in commands]
    assert not any(command[0] == "exec" for command in commands)
    assert not any("mysqldump" in text for text in flat)
    assert not any(command[0] == "up" and command[-1] == "db" for command in commands)
    assert "refusing automatic backup" in result.stdout
    migrations = [command for command in commands if command[0] == "run"]
    assert len(migrations) == 2
    assert migrations[0][-1] == "--update-plan"
    assert migrations[1][-2:] == ["--apply-update", "standalone"]
    assert not list((tmp_path / "backups").glob("*.sql.gz"))
    app_up = next(command for command in commands if command[0] == "up" and command[-1] == "app")
    assert commands.index(migrations[1]) < commands.index(app_up)


def test_update_checks_schema_before_stopping_when_standalone_migration_is_disabled(tmp_path):
    result, calls, commands = _run_update(tmp_path, {
        "ZEROHOME_EXTERNAL_DB": "1",
        "ZEROHOME_MIGRATE": "0",
    })
    assert result.returncode == 0, result.stderr
    flat = [" ".join(command) for command in commands]
    assert not any("mysqldump" in text or command[0] == "exec" for command, text in zip(commands, flat))
    assert not any(command[0] == "up" and command[-1] == "db" for command in commands)
    runs = [command for command in commands if command[0] == "run"]
    assert len(runs) == 2
    assert runs[0][-1] == "--update-plan"
    assert runs[1][-2:] == ["--apply-update", "standalone"]
    assert "ZEROHOME_MIGRATE=0" in runs[1]
    stop = next(i for i, command in enumerate(commands) if command[0] == "stop")
    assert commands.index(runs[0]) < commands.index(runs[1]) < stop
    app_up = next(i for i, command in enumerate(commands) if command[0] == "up" and command[-1] == "app")
    assert stop < app_up


def test_standalone_keeps_old_container_when_schema_check_fails(tmp_path):
    result, _, commands = _run_update(tmp_path, {
        "ZEROHOME_EXTERNAL_DB": "1", "ZEROHOME_MIGRATE": "0", "TEST_MODE": "schema-mismatch",
    })
    assert result.returncode != 0
    assert commands[-1][-2:] == ["--apply-update", "standalone"]
    assert not any(command[0] in ("stop", "up") for command in commands)


def test_standalone_restores_running_app_if_database_mode_changes(tmp_path):
    result, calls, commands = _run_update(tmp_path, {
        "TEST_MODE": "database-mode-changed", "ZEROHOME_EXTERNAL_DB": "1",
    })
    assert result.returncode == migrate_locked.MODE_CHANGED_EXIT_STATUS
    assert any(command[0] == "stop" for command in commands)
    assert calls[-1]["args"] == ["start", "app-container"]


@pytest.mark.parametrize("mode", ["updated", "migration-fail", "app-fail"])
def test_cluster_migration_checks_online_app_before_stopping_it(tmp_path, mode):
    result, calls, commands = _run_update(tmp_path, {
        "TEST_MODE": mode,
        "TEST_DATABASE_PLAN": "cluster-migrate",
        "ZEROHOME_EXTERNAL_DB": "1",
        "ZEROHOME_MIGRATE": "0",
    })
    plan, apply = [command for command in commands if command[0] == "run"]
    assert plan[-1] == "--update-plan"
    assert apply[-4:] == ["--apply-update", "cluster", "--local-version", "5.4.3"]
    assert "--hold-for-app-start" in apply
    assert "ZEROHOME_CLUSTER_MIGRATE=1" in apply
    assert any(call["args"][:2] == ["exec", "app-container"] for call in calls)
    if mode == "migration-fail":
        assert result.returncode != 0
        assert not any(command[0] in ("stop", "up") for command in commands)
        assert not any(call["args"][0] == "cluster-ack" for call in calls)
    else:
        assert (result.returncode == 0) == (mode == "updated"), result.stderr
        assert commands.index(apply) < next(i for i, command in enumerate(commands) if command[0] == "stop")
        started = next(i for i, call in enumerate(calls)
                       if call["args"][0] == "compose" and call["args"][5] == "up" and call["args"][-1] == "app")
        ack = "cluster-started" if mode == "updated" else "cluster-start-failed"
        assert calls[started + 1]["args"] == ["cluster-ack", ack]


class SharedMigrationDatabase:
    def __init__(self, *, cluster=True, versions=()):
        self.cluster = cluster
        self.versions = versions
        self.revision = "48700_cluster_motion_control"
        self.alive_window = None

    def query_all(self, sql, params=()):
        if "information_schema.tables" in sql:
            return [("alembic_version",), ("global_settings",), ("nodes",)]
        if "FROM global_settings" in sql:
            return [("CLUSTER_ENABLED", json.dumps(self.cluster)), ("NODE_HEARTBEAT_INTERVAL_SECONDS", "17")]
        if "FROM alembic_version" in sql:
            return [(self.revision,)]
        assert "FROM nodes" in sql
        self.alive_window = params[0]
        return self.versions


def test_cluster_lock_holder_reuses_committed_upgrade_and_ignores_standalone_flag(monkeypatch):
    database = SharedMigrationDatabase(versions=[("a", "5.4.3"), ("b", "5.4.3")])
    target = migrate_locked._upgrade_needed((database.revision,))
    upgrades = []

    def upgrade():
        upgrades.append(database.revision)
        database.revision = target

    monkeypatch.setattr(migrate_locked, "run_alembic_upgrade", upgrade)
    monkeypatch.setenv("ZEROHOME_MIGRATE", "0")
    monkeypatch.delenv("ZEROHOME_CLUSTER_MIGRATE", raising=False)
    migrate_locked.update_schema(database, expected_mode="cluster", local_version="5.4.3")
    database.versions = [("a", "5.4.3"), ("b", "5.4.4")]
    monkeypatch.setenv("ZEROHOME_CLUSTER_MIGRATE", "0")
    migrate_locked.update_schema(database, expected_mode="cluster", local_version="5.4.4")
    assert upgrades == ["48700_cluster_motion_control"]
    assert database.alive_window == 34


@pytest.mark.parametrize("local_version, versions", [
    ("5.4.3", [("a", "5.4.3"), ("b", "5.4.4")]),
    ("5.4.3", [("b", "5.4.4")]),
    ("", [("a", "5.4.3"), ("b", "5.4.4")]),
])
def test_cluster_gate_rejects_mixed_versions_and_reports_nodes_before_upgrade(monkeypatch, local_version, versions):
    database = SharedMigrationDatabase(versions=versions)
    monkeypatch.delenv("ZEROHOME_CLUSTER_MIGRATE", raising=False)
    monkeypatch.setattr(migrate_locked, "run_alembic_upgrade", lambda: pytest.fail("unsafe upgrade"))
    with pytest.raises(SystemExit, match=r"'b'='5\.4\.4'"):
        migrate_locked.update_schema(database, expected_mode="cluster", local_version=local_version)


def test_cluster_gate_rejects_disabled_or_unknown_schema_before_upgrade(monkeypatch):
    database = SharedMigrationDatabase(versions=[("a", "5.4.3")])
    monkeypatch.setattr(migrate_locked, "run_alembic_upgrade", lambda: pytest.fail("unsafe upgrade"))
    monkeypatch.setenv("ZEROHOME_CLUSTER_MIGRATE", "0")
    with pytest.raises(SystemExit, match="ZEROHOME_CLUSTER_MIGRATE=0"):
        migrate_locked.update_schema(database, expected_mode="cluster")
    database.revision = "unknown_newer"
    with pytest.raises(SystemExit, match="Cannot upgrade schema.*unknown_newer"):
        migrate_locked.update_schema(database, expected_mode="cluster")
