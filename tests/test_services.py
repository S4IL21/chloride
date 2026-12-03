import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml

from chloride import services as services_module
from chloride.config import Tier


@pytest.fixture
def service_root(tmp_path: Path, monkeypatch):
    root = tmp_path / "workspace" / "services"
    root.mkdir(parents=True)
    monkeypatch.setattr(services_module, "SERVICES", root)
    return root


@pytest.mark.parametrize("name", ["", "../escape", "bad/name", "bad.name", "name with spaces"])
def test_manifest_path_rejects_unsafe_service_names(service_root, name):
    supervisor = services_module.ServiceSupervisor(None)

    with pytest.raises(ValueError, match="identifier"):
        supervisor._manifest_path(name)


@pytest.mark.parametrize("command", [None, [], "python script.py", [1], [""]])
def test_service_rejects_invalid_commands(service_root, command):
    with pytest.raises(ValueError, match="command"):
        services_module.Service({"name": "worker", "command": command}, service_root / "worker.yaml")


def test_service_cwd_is_existing_and_confined_to_workspace(service_root, tmp_path):
    project = service_root.parent / "project"
    project.mkdir()
    service = services_module.Service(
        {"name": "worker", "command": ["python"], "cwd": "project"},
        service_root / "worker.yaml",
    )
    assert service.cwd == str(project.resolve())

    with pytest.raises(ValueError, match="inside /workspace"):
        services_module.Service(
            {"name": "outside", "command": ["python"], "cwd": str(tmp_path)},
            service_root / "outside.yaml",
        )
    with pytest.raises(ValueError, match="existing directory"):
        services_module.Service(
            {"name": "missing", "command": ["python"], "cwd": "missing"},
            service_root / "missing.yaml",
        )


def test_load_manifests_validates_shape_and_filename(service_root):
    (service_root / "good.yaml").write_text(yaml.safe_dump({"name": "good", "command": ["python"]}))
    (service_root / "wrong.yaml").write_text(yaml.safe_dump({"name": "other", "command": ["python"]}))
    (service_root / "list.yaml").write_text(yaml.safe_dump(["not", "a", "mapping"]))
    (service_root / "bad-command.yaml").write_text(yaml.safe_dump({"name": "bad-command", "command": "python"}))

    supervisor = services_module.ServiceSupervisor(None)
    supervisor.load_manifests()

    assert list(supervisor.services) == ["good"]


def test_start_closes_log_when_subprocess_creation_fails(service_root, monkeypatch):
    service = services_module.Service({"name": "worker", "command": ["python"]}, service_root / "worker.yaml")
    log_file = io.BytesIO()

    async def fail_to_start(*args, **kwargs):
        raise OSError("spawn failed")

    monkeypatch.setattr(Path, "open", lambda self, *args, **kwargs: log_file)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_to_start)

    asyncio.run(service.start())

    assert log_file.closed
    assert service.process is None


def test_stop_clears_process_state_for_exited_process(service_root):
    service = services_module.Service({"name": "worker", "command": ["python"]}, service_root / "worker.yaml")
    service.process = SimpleNamespace(returncode=1)
    service._started = 1.0

    asyncio.run(service.stop())

    assert service.process is None
    assert service._started is None


def test_duplicate_manifest_stems_are_not_loaded(service_root):
    manifest = yaml.safe_dump({"name": "worker", "command": ["python"]})
    (service_root / "worker.yaml").write_text(manifest)
    (service_root / "worker.yml").write_text(manifest)
    supervisor = services_module.ServiceSupervisor(None)

    supervisor.load_manifests()

    assert "worker" not in supervisor.services


def test_create_replaces_every_same_name_manifest(service_root, monkeypatch):
    (service_root / "worker.yml").write_text(yaml.safe_dump({"name": "worker", "command": ["old"], "owner_id": 42}))
    supervisor = services_module.ServiceSupervisor(None)
    old = services_module.Service({"name": "worker", "command": ["old"], "owner_id": 42}, service_root / "worker.yml")
    supervisor.services["worker"] = old

    async def no_op(*args, **kwargs):
        return None

    monkeypatch.setattr(services_module.Service, "start", no_op)
    monkeypatch.setattr(services_module.Service, "stop", no_op)
    asyncio.run(supervisor.create("worker", ["new"], owner_id=42))

    assert not (service_root / "worker.yml").exists()
    assert yaml.safe_load((service_root / "worker.yaml").read_text())["command"] == ["new"]


def test_remove_deletes_every_same_name_manifest(service_root, monkeypatch):
    for suffix in (".yaml", ".yml", ".json"):
        (service_root / f"worker{suffix}").write_text("{}")
    supervisor = services_module.ServiceSupervisor(None)
    supervisor.services["worker"] = services_module.Service(
        {"name": "worker", "command": ["python"], "owner_id": 42}, service_root / "worker.yaml"
    )

    async def no_op(*args, **kwargs):
        return None

    monkeypatch.setattr(services_module.Service, "stop", no_op)
    asyncio.run(supervisor.remove("worker", actor_id=42))

    assert not any(path.exists() for path in supervisor._manifest_paths("worker"))


def test_remove_reports_manifest_deletion_failure(service_root, monkeypatch):
    manifest = service_root / "worker.yaml"
    manifest.write_text("{}")
    supervisor = services_module.ServiceSupervisor(None)
    supervisor.services["worker"] = services_module.Service(
        {"name": "worker", "command": ["python"], "owner_id": 42}, manifest
    )

    async def no_op(*args, **kwargs):
        return None

    original_unlink = Path.unlink

    def fail_worker(path, *args, **kwargs):
        if path == manifest:
            raise PermissionError("locked")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(services_module.Service, "stop", no_op)
    monkeypatch.setattr(Path, "unlink", fail_worker)

    result = asyncio.run(supervisor.remove("worker", actor_id=42))

    assert "could not be removed" in result
    assert "worker" in supervisor.services


def test_remove_disables_service_before_stopping(service_root, monkeypatch):
    manifest = service_root / "worker.yaml"
    manifest.write_text(yaml.safe_dump({"name": "worker", "command": ["python"], "enabled": True, "owner_id": 42}))
    supervisor = services_module.ServiceSupervisor(None)
    service = services_module.Service(
        {"name": "worker", "command": ["python"], "enabled": True, "owner_id": 42}, manifest
    )
    supervisor.services["worker"] = service

    async def assert_disabled(self):
        assert self.enabled is False

    monkeypatch.setattr(services_module.Service, "stop", assert_disabled)
    asyncio.run(supervisor.remove("worker", actor_id=42))


def test_service_owner_permission_is_rechecked(service_root, monkeypatch):
    service = services_module.Service({
        "name": "worker",
        "command": ["python"],
        "owner_id": 42,
        "guild_id": 10,
    }, service_root / "worker.yaml")
    member = SimpleNamespace(id=42, roles=[])
    guild = SimpleNamespace(
        get_member=lambda user_id: member if user_id == 42 else None,
        fetch_member=None,
    )
    bot = SimpleNamespace(
        engine=object(),
        get_guild=lambda guild_id: guild if guild_id == 10 else None,
        config=SimpleNamespace(resolve_tier=lambda user_id, roles: Tier()),
    )
    supervisor = services_module.ServiceSupervisor(bot)
    monkeypatch.setattr(services_module.moderation, "is_blocked", lambda engine, user_id: (False, None))

    assert asyncio.run(supervisor._owner_authorized(service)) is False


def test_create_persists_service_owner(service_root, monkeypatch):
    supervisor = services_module.ServiceSupervisor(None)

    async def no_op(*args, **kwargs):
        return None

    monkeypatch.setattr(services_module.Service, "start", no_op)
    asyncio.run(supervisor.create("worker", ["python"], owner_id=42, guild_id=10))
    manifest = yaml.safe_load((service_root / "worker.yaml").read_text())

    assert manifest["owner_id"] == 42
    assert manifest["guild_id"] == 10


def test_restart_refuses_revoked_service_owner(service_root, monkeypatch):
    supervisor = services_module.ServiceSupervisor(None)
    service = services_module.Service({
        "name": "worker",
        "command": ["python"],
        "owner_id": 42,
        "guild_id": 10,
    }, service_root / "worker.yaml")
    service.path.write_text(yaml.safe_dump({
        "name": "worker",
        "command": ["python"],
        "owner_id": 42,
        "guild_id": 10,
        "enabled": True,
    }))
    supervisor.services[service.name] = service
    monkeypatch.setattr(supervisor, "_owner_authorized", AsyncMock(return_value=False))
    start = AsyncMock()
    stop = AsyncMock()
    monkeypatch.setattr(service, "start", start)
    monkeypatch.setattr(service, "stop", stop)

    result = asyncio.run(supervisor.restart_service("worker", actor_id=42))

    assert "no longer authorized" in result
    start.assert_not_awaited()
    stop.assert_awaited_once()


def test_service_owner_cannot_be_replaced_or_mutated_by_another_user(service_root, monkeypatch):
    supervisor = services_module.ServiceSupervisor(None)
    service = services_module.Service({
        "name": "worker",
        "command": ["python"],
        "owner_id": 42,
    }, service_root / "worker.yaml")
    supervisor.services[service.name] = service
    stop = AsyncMock()
    monkeypatch.setattr(service, "stop", stop)

    create_result = asyncio.run(supervisor.create("worker", ["other"], owner_id=99))
    stop_result = asyncio.run(supervisor.stop_service("worker", actor_id=99))
    remove_result = asyncio.run(supervisor.remove("worker", actor_id=99))

    assert "another user" in create_result
    assert "another user" in stop_result
    assert "another user" in remove_result
    stop.assert_not_awaited()


def test_service_listing_and_status_only_expose_callers_services(service_root):
    supervisor = services_module.ServiceSupervisor(None)
    supervisor.services['mine'] = services_module.Service({
        'name': 'mine', 'command': ['python'], 'owner_id': 42,
    }, service_root / 'mine.yaml')
    supervisor.services['theirs'] = services_module.Service({
        'name': 'theirs', 'command': ['python'], 'owner_id': 99,
    }, service_root / 'theirs.yaml')

    assert [item['name'] for item in supervisor.list_all(actor_id=42)] == ['mine']
    assert supervisor.status('theirs', actor_id=42) == {'error': "No service named 'theirs'."}


def test_ownerless_legacy_service_is_immutable(service_root, monkeypatch):
    supervisor = services_module.ServiceSupervisor(None)
    service = services_module.Service({
        'name': 'legacy', 'command': ['python'],
    }, service_root / 'legacy.yaml')
    supervisor.services[service.name] = service
    stop = AsyncMock()
    monkeypatch.setattr(service, 'stop', stop)

    assert 'another user' in asyncio.run(supervisor.stop_service('legacy', actor_id=42))
    assert 'another user' in asyncio.run(supervisor.create('legacy', ['new'], owner_id=42))
    stop.assert_not_awaited()


def test_service_mutations_are_serialized(service_root, monkeypatch):
    supervisor = services_module.ServiceSupervisor(None)
    active = 0
    maximum = 0

    async def tracked_create(*args):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0)
        active -= 1
        return 'ok'

    monkeypatch.setattr(supervisor, '_create', tracked_create)

    async def run_both():
        await asyncio.gather(
            supervisor.create('one', ['python'], owner_id=42),
            supervisor.create('two', ['python'], owner_id=42),
        )

    asyncio.run(run_both())
    assert maximum == 1


def test_unmanaged_manifest_cannot_be_overwritten(service_root):
    (service_root / 'worker.yaml').write_text('not: a valid service')
    supervisor = services_module.ServiceSupervisor(None)

    result = asyncio.run(supervisor.create('worker', ['python'], owner_id=42))

    assert 'unmanaged manifest' in result
    assert (service_root / 'worker.yaml').read_text() == 'not: a valid service'


def test_loaded_service_with_conflicting_manifest_cannot_be_overwritten(service_root):
    original = service_root / 'worker.yaml'
    duplicate = service_root / 'worker.json'
    original.write_text(yaml.safe_dump({'name': 'worker', 'command': ['python'], 'owner_id': 42}))
    duplicate.write_text(yaml.safe_dump({'name': 'worker', 'command': ['other'], 'owner_id': 99}))
    supervisor = services_module.ServiceSupervisor(None)
    supervisor.services['worker'] = services_module.Service(
        {'name': 'worker', 'command': ['python'], 'owner_id': 42}, original,
    )

    result = asyncio.run(supervisor.create('worker', ['new'], owner_id=42))

    assert 'conflicting manifests' in result
    assert duplicate.exists()


def test_loaded_service_with_modified_manifest_cannot_be_overwritten(service_root):
    manifest = service_root / 'worker.yaml'
    manifest.write_text(yaml.safe_dump({'name': 'worker', 'command': ['changed'], 'owner_id': 42}))
    supervisor = services_module.ServiceSupervisor(None)
    supervisor.services['worker'] = services_module.Service(
        {'name': 'worker', 'command': ['original'], 'owner_id': 42}, manifest,
    )

    result = asyncio.run(supervisor.create('worker', ['new'], owner_id=42))

    assert 'ownership could not be verified' in result
    assert yaml.safe_load(manifest.read_text())['command'] == ['changed']
