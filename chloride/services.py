from pathlib import Path
from typing import Optional
from collections import deque
import os, asyncio, time, logging, re
import discord
import yaml

from . import moderation

logger = logging.getLogger(__name__)

SERVICES = Path('/workspace/services')
CRASH_LOOP_COUNT = 3
CRASH_LOOP_WINDOW = 60 # seconds
SERVICE_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')

# if a service crashes {CRASH_LOOP_COUNT} times within {CRASH_LOOP_WINDOW} seconds, it is deemed as buggy and does not deserve any more restarts


def _validate_name(name: str) -> str:
    if not isinstance(name, str) or not SERVICE_NAME_RE.fullmatch(name):
        raise ValueError("Service name must be a 1-64 character ASCII identifier.")
    return name


def _validate_command(command) -> list[str]:
    if not isinstance(command, list) or not command:
        raise ValueError("Service command must be a non-empty list of strings.")
    if any(not isinstance(part, str) for part in command) or not command[0]:
        raise ValueError("Service command must be a non-empty list of strings.")
    return command


def _validate_cwd(cwd: Optional[str]) -> str:
    if cwd is not None and (not isinstance(cwd, str) or not cwd.strip()):
        raise ValueError("Service cwd must be a non-empty string.")

    workspace = SERVICES.parent.resolve()
    candidate = Path(cwd) if cwd is not None else SERVICES
    if not candidate.is_absolute():
        candidate = workspace / candidate

    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("Service cwd must be an existing directory inside /workspace.") from exc
    if not resolved.is_dir() or not resolved.is_relative_to(workspace):
        raise ValueError("Service cwd must be an existing directory inside /workspace.")
    return str(resolved)


class Service:
    def __init__(self, manifest: dict, path: Path):
        if not isinstance(manifest, dict):
            raise ValueError("Service manifest must be a mapping.")
        if not isinstance(manifest.get('env', {}), dict):
            raise ValueError("Service env must be a mapping.")
        if not isinstance(manifest.get('enabled', True), bool) or not isinstance(manifest.get('autorestart', True), bool):
            raise ValueError("Service enabled and autorestart values must be booleans.")

        self.path: Path = path
        self.name: str = _validate_name(manifest.get('name'))
        self.command: list[str] = _validate_command(manifest.get('command'))
        self.cwd: str = _validate_cwd(manifest.get('cwd'))
        self.env: dict = manifest.get('env') or {}
        self.enabled: bool = manifest.get('enabled', True)
        self.autorestart: bool = manifest.get('autorestart', True)
        self.owner_id: Optional[int] = manifest.get('owner_id')
        self.guild_id: Optional[int] = manifest.get('guild_id')
        if self.owner_id is not None and not isinstance(self.owner_id, int):
            raise ValueError("Service owner_id must be an integer.")
        if self.guild_id is not None and not isinstance(self.guild_id, int):
            raise ValueError("Service guild_id must be an integer.")

        self.process: Optional[asyncio.subprocess.Process] = None
        self.log_path: Path = SERVICES / f"{self.name}.log"
        self.lifetimes: deque = deque(maxlen=CRASH_LOOP_COUNT)
        self.crash_looped: bool = False
        self._started: Optional[float] = None

    async def start(self):
        SERVICES.mkdir(parents=True, exist_ok=True)
        env = { **os.environ, **{ str(k): str(v) for k, v in self.env.items() } }
        self._started = time.time()
        self.crash_looped = False

        try:
            with self.log_path.open('ab') as log_file:
                self.process = await asyncio.create_subprocess_exec(
                    *self.command, cwd=self.cwd, env=env,
                    stdout=log_file, stderr=asyncio.subprocess.STDOUT)

            logger.info("Service %s started (pid %s)", self.name, self.process.pid)

        except Exception:
            logger.exception("Failed to start service %s", self.name)
            self.process = None
            self._started = None

    def is_running(self) -> bool:
        return self.process is not None and self.process.returncode is None

    async def stop(self):
        process = self.process
        try:
            if process is not None and process.returncode is None:
                try:
                    process.terminate()
                    await asyncio.wait_for(process.wait(), timeout=10)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()
                except ProcessLookupError:
                    pass
        finally:
            self.process = None
            self._started = None

    def status(self) -> dict:
        tail = ''

        if self.log_path.exists():
            try: tail = self.log_path.read_text(errors='replace')[-1500:]
            except Exception: pass

        return {
            'name': self.name, 'command': self.command, 'enabled': self.enabled,
            'running': self.is_running(),
            'pid': self.process.pid if self.is_running() else None,
            'returncode': self.process.returncode if self.process else None,
            'crash_looped': self.crash_looped,
            'uptime_s': round(time.time() - self._started, 1) if (self._started and self.is_running()) else None,
            'log_tail': tail,
        }


class ServiceSupervisor:
    def __init__(self, bot):
        self.bot = bot
        self.services: dict[str, Service] = {}
        self._watchdog_task: Optional[asyncio.Task] = None
        self._mutation_lock = asyncio.Lock()

    def _manifest_path(self, name: str) -> Path:
        return SERVICES / f"{_validate_name(name)}.yaml"

    def _manifest_paths(self, name: str) -> list[Path]:
        name = _validate_name(name)
        return [SERVICES / f"{name}{suffix}" for suffix in ('.yaml', '.yml', '.json')]

    def load_manifests(self):
        SERVICES.mkdir(parents=True, exist_ok=True)
        self.services.clear()
        files = sorted(list(SERVICES.glob('*.yaml')) + list(SERVICES.glob('*.yml')) + list(SERVICES.glob('*.json')))
        duplicate_stems = {f.stem for f in files if sum(other.stem == f.stem for other in files) > 1}
        for name in sorted(duplicate_stems):
            logger.error("Ignoring service %s because multiple manifests use that name", name)
        for f in files:
            if f.stem in duplicate_stems:
                continue
            try:
                data = yaml.safe_load(f.read_text())  # yaml parses JSON too
                if not isinstance(data, dict):
                    raise ValueError("Service manifest must be a mapping.")
                _validate_name(f.stem)
                if data.get('name') != f.stem:
                    raise ValueError("Service manifest name must match its filename.")
                svc = Service(data, f)
                self.services[svc.name] = svc
            except Exception:
                logger.exception("Failed to load service manifest %s", f)

    async def start_all(self):
        self.load_manifests()
        for svc in self.services.values():
            if svc.enabled and await self._owner_authorized(svc):
                await svc.start()
        if self._watchdog_task is None:
            self._watchdog_task = asyncio.create_task(self._watchdog())

    async def _watchdog(self):
        while True:
            await asyncio.sleep(5)
            for svc in list(self.services.values()):
                async with self._mutation_lock:
                    if self.services.get(svc.name) is svc:
                        await self._check_service(svc)

    async def _check_service(self, svc: Service):
        if not svc.enabled or svc.crash_looped:
            return
        if not await self._owner_authorized(svc):
            if svc.is_running():
                await svc.stop()
            return

        if svc.process is None:
            svc.lifetimes.append(0)
            if len(svc.lifetimes) == CRASH_LOOP_COUNT:
                svc.crash_looped = True
                logger.warning("Service %s repeatedly failed to start; pausing retries.", svc.name)
                return
            await svc.start()
            return

        if not svc.is_running():
            lifetime = time.time() - (svc._started or time.time())
            svc.lifetimes.append(lifetime)

            if len(svc.lifetimes) == CRASH_LOOP_COUNT and all(t < CRASH_LOOP_WINDOW for t in svc.lifetimes):
                svc.crash_looped = True
                logger.warning("Service %s crash-looping; not restarting until reboot or restart_service.", svc.name)
                return

            if svc.autorestart:
                logger.info("Service %s died (%.1fs); restarting.", svc.name, lifetime)
                await svc.start()

    def _write_manifest(self, path: Path, data: dict):
        SERVICES.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + '.tmp')
        temporary.write_text(yaml.safe_dump(data, sort_keys=False))
        temporary.replace(path)

    async def _owner_authorized(self, svc: Service) -> bool:
        if self.bot is None or svc.owner_id is None:
            return False
        if moderation.is_blocked(self.bot.engine, svc.owner_id)[0]:
            return False

        roles = []
        if svc.guild_id is not None:
            guild = self.bot.get_guild(svc.guild_id)
            if guild is None:
                return False
            member = guild.get_member(svc.owner_id)
            if member is None:
                try:
                    member = await guild.fetch_member(svc.owner_id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    return False
            roles = [role.id for role in member.roles]
        tier = self.bot.config.resolve_tier(svc.owner_id, roles)
        return tier.can_use_tool('create_service')

    async def create(self, name: str, command: list[str], cwd: Optional[str] = None, env: Optional[dict[str, str]] = None, autorestart: bool = True, owner_id: Optional[int] = None, guild_id: Optional[int] = None) -> str:
        async with self._mutation_lock:
            return await self._create(name, command, cwd, env, autorestart, owner_id, guild_id)

    async def _create(self, name: str, command: list[str], cwd: Optional[str], env: Optional[dict[str, str]], autorestart: bool, owner_id: Optional[int], guild_id: Optional[int]) -> str:
        if owner_id is None:
            return "A verified owner is required to create a service."
        path = self._manifest_path(name)
        SERVICES.mkdir(parents=True, exist_ok=True)
        existing_service = self.services.get(name)
        existing_paths = [existing for existing in self._manifest_paths(name) if existing.exists()]
        if existing_service is None and existing_paths:
            return f"Service '{name}' has an unmanaged manifest and cannot be replaced automatically."
        if existing_service and existing_service.owner_id != owner_id:
            return f"Service '{name}' belongs to another user and cannot be replaced."
        if existing_service and existing_paths:
            if len(existing_paths) != 1 or existing_paths[0].resolve() != existing_service.path.resolve():
                return f"Service '{name}' has conflicting manifests and cannot be replaced automatically."
            try:
                persisted = yaml.safe_load(existing_paths[0].read_text())
                persisted_service = Service(persisted, existing_paths[0])
                unchanged = all(
                    getattr(persisted_service, field) == getattr(existing_service, field)
                    for field in ('name', 'command', 'cwd', 'env', 'enabled', 'autorestart', 'owner_id', 'guild_id')
                )
            except (OSError, yaml.YAMLError, ValueError, TypeError):
                unchanged = False
            if not unchanged:
                return f"Service '{name}' manifest ownership could not be verified."
        manifest = {
            'name': name, 'command': command,
            'cwd': str(SERVICES) if cwd is None else cwd,
            'env': {} if env is None else env,
            'enabled': True, 'autorestart': autorestart,
            'owner_id': owner_id, 'guild_id': guild_id,
        }
        svc = Service(manifest, path)

        if existing_service:
            await existing_service.stop()
        for existing in existing_paths:
            existing.unlink(missing_ok=True)
        self._write_manifest(path, manifest)

        self.services[name] = svc
        await svc.start()
        if not svc.is_running():
            logger.warning("Service creation failed owner=%s guild=%s service=%s", owner_id, guild_id, name)
            return f"Service '{name}' was created but failed to start. Check its status and logs."
        logger.info("Service created owner=%s guild=%s service=%s", owner_id, guild_id, name)
        return f"Service '{name}' created and started."

    def _patch_enabled(self, svc: Service, enabled: bool):
        try:
            data = yaml.safe_load(svc.path.read_text()); data['enabled'] = enabled
            self._write_manifest(svc.path, data)
        except Exception:
            logger.exception("Failed to update manifest for %s", svc.name)

    @staticmethod
    def _caller_owns(svc: Service, actor_id: Optional[int]) -> bool:
        return actor_id is not None and svc.owner_id == actor_id

    async def stop_service(self, name, actor_id: Optional[int] = None) -> str:
        async with self._mutation_lock:
            return await self._stop_service(name, actor_id)

    async def _stop_service(self, name, actor_id: Optional[int]) -> str:
        svc = self.services.get(name)
        if not svc: return f"No service named '{name}'."
        if not self._caller_owns(svc, actor_id):
            return f"Service '{name}' belongs to another user."

        svc.enabled = False; self._patch_enabled(svc, False)
        await svc.stop()
        logger.info("Service stopped actor=%s owner=%s service=%s", actor_id, svc.owner_id, name)
        return f"Service '{name}' stopped."

    async def restart_service(self, name, actor_id: Optional[int] = None) -> str:
        async with self._mutation_lock:
            return await self._restart_service(name, actor_id)

    async def _restart_service(self, name, actor_id: Optional[int]) -> str:
        svc = self.services.get(name)
        if not svc: return f"No service named '{name}'."
        if not self._caller_owns(svc, actor_id):
            return f"Service '{name}' belongs to another user."
        if not await self._owner_authorized(svc):
            svc.enabled = False
            self._patch_enabled(svc, False)
            await svc.stop()
            return f"Service '{name}' cannot restart because its owner is no longer authorized."

        svc.enabled = True; svc.crash_looped = False; svc.lifetimes.clear()
        self._patch_enabled(svc, True)
        await svc.stop(); await svc.start()
        logger.info("Service restarted actor=%s owner=%s service=%s", actor_id, svc.owner_id, name)
        return f"Service '{name}' restarted."

    async def remove(self, name, actor_id: Optional[int] = None) -> str:
        async with self._mutation_lock:
            return await self._remove(name, actor_id)

    async def _remove(self, name, actor_id: Optional[int]) -> str:
        svc = self.services.get(name)
        if not svc: return f"No service named '{name}'."
        if not self._caller_owns(svc, actor_id):
            return f"Service '{name}' belongs to another user."

        svc.enabled = False
        self._patch_enabled(svc, False)
        await svc.stop()
        failed = []
        for path in self._manifest_paths(name):
            try: path.unlink(missing_ok=True)
            except OSError:
                failed.append(path.name)
                logger.exception("Failed to remove service manifest %s", path)
        if failed:
            return f"Service '{name}' was stopped, but these manifests could not be removed: {', '.join(failed)}."
        self.services.pop(name, None)
        logger.info("Service removed actor=%s owner=%s service=%s", actor_id, svc.owner_id, name)
        return f"Service '{name}' removed."

    def list_all(self, actor_id: Optional[int] = None) -> list[dict]:
        return [s.status() for s in self.services.values() if self._caller_owns(s, actor_id)]

    def status(self, name, actor_id: Optional[int] = None) -> dict:
        svc = self.services.get(name)
        if not svc or not self._caller_owns(svc, actor_id):
            return {'error': f"No service named '{name}'."}
        return svc.status()
