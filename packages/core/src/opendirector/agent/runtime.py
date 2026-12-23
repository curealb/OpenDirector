"""Runtime catalog and shared per-turn execution boundary."""
import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import asdict, dataclass, replace
from typing import Literal

from opendirector.agent.context import AgentEvent, RunContext, RuntimeId
from opendirector.agent.gateway import ToolGateway
import opendirector.agent.native as native
import opendirector.agent.jiuwenswarm as jiuwenswarm
from opendirector.agent.tools import AgentTools
from opendirector.agent.process import terminate
from opendirector.application.providers.harness_login import guard_harness_login
from opendirector.domain.projects import ProjectError
from opendirector.domain.agent_runtime import structured_image_transport, supports_ask


@dataclass(frozen=True, kw_only=True)
class RuntimeSpec:
    id: RuntimeId
    label: str
    group: Literal['default', 'harness']
    modelSource: Literal['settings', 'cli']
    modelOverride: bool
    engine: RuntimeId
    supportsSkills: bool = True
    supportsAsk: bool = False
    supportsStructuredImage: bool = False
    structuredImageTransport: str | None = None
    structuredImageTransportVersion: str = 'none'


def _spec(runtime: RuntimeId, label: str, group: Literal['default', 'harness'], model_source: Literal['settings', 'cli'],
          model_override: bool) -> RuntimeSpec:
    transport = structured_image_transport(runtime)
    return RuntimeSpec(
        id=runtime, label=label, group=group, modelSource=model_source, modelOverride=model_override,
        engine=runtime, supportsAsk=supports_ask(runtime),
        supportsStructuredImage=transport is not None,
        structuredImageTransport=transport[0] if transport else None,
        structuredImageTransportVersion=transport[1] if transport else 'none',
    )


RUNTIMES = {
    'default': _spec('default', 'Default', 'default', 'settings', False),
    'opencode': _spec('opencode', 'OpenCode', 'harness', 'cli', True),
    'jiuwenswarm': _spec('jiuwenswarm', 'JiuwenSwarm', 'harness', 'cli', True),
    'deepseek': _spec('deepseek', 'DeepSeek Harness', 'harness', 'cli', True),
    'codex': _spec('codex', 'Codex', 'harness', 'cli', True),
    'claude': _spec('claude', 'Claude Code', 'harness', 'cli', True),
    'pi': _spec('pi', 'Pi', 'harness', 'cli', True),
    'antigravity': _spec('antigravity', 'Antigravity', 'harness', 'cli', True),
    'workbuddy': _spec('workbuddy', 'WorkBuddy Code', 'harness', 'cli', True),
}


def runtime_spec(name: str) -> RuntimeSpec:
    try:
        return RUNTIMES[name]
    except KeyError:
        raise ProjectError('未知 Agent 引擎。') from None


def installation(name: str) -> str | None:
    """The executable serving a runtime, or None when it is not installed.

    Every engine answers through this one seam. Before this, jiuwenswarm was the
    only harness with its own probe, so a caller or a test could patch one seam
    and still get the other one's answer.
    """
    spec = runtime_spec(name)
    if spec.engine == 'jiuwenswarm':
        return jiuwenswarm.executable()
    return native.executable(spec.engine)


def runtime_available(name: str) -> bool:
    return installation(name) is not None


async def runtime_status(name: str, *, probe: bool = True) -> str:
    """One runtime's state. `probe` false reports the cheap catalog state only."""
    if not probe:
        if installation(name) is None:
            return 'not_installed'
        return 'ready' if runtime_spec(name).engine == 'opencode' else 'checking'
    return await runtime_readiness(name)


def runtime_catalog() -> list[dict]:
    return [{**asdict(spec), 'available': runtime_available(spec.id)}
            for spec in RUNTIMES.values()]


_INSTALL_TTL = 30.0
_install_cache: dict[tuple, tuple[float, str | None]] = {}
_install_flights: dict[tuple, asyncio.Task] = {}


async def installation_cached(name: str, *, refresh: bool = False) -> str | None:
    spec = runtime_spec(name)
    target = jiuwenswarm.executable if spec.engine == 'jiuwenswarm' else native.executable
    key = (name, installation, target)
    now = time.monotonic()
    hit = None if refresh else _install_cache.get(key)
    if hit and now - hit[0] < _INSTALL_TTL:
        return hit[1]
    flight_key = (asyncio.get_running_loop(), key)
    flight = _install_flights.get(flight_key)
    if flight is None:
        async def compute() -> str | None:
            value = await asyncio.to_thread(installation, name)
            _install_cache[key] = (time.monotonic(), value)
            return value
        flight = asyncio.create_task(compute())
        _install_flights[flight_key] = flight
        flight.add_done_callback(lambda _: _install_flights.pop(flight_key, None))
    if hit:
        return hit[1]
    try:
        return await asyncio.wait_for(asyncio.shield(flight), 5)
    except TimeoutError:
        return None


async def runtime_catalog_cached() -> list[dict]:
    specs = list(RUNTIMES.values())
    executables = await asyncio.gather(*(installation_cached(spec.id) for spec in specs))
    return [{**asdict(spec), 'available': exe is not None}
            for spec, exe in zip(specs, executables)]


async def runtime_readiness(engine: str, *, account_identity: dict | None = None) -> str:
    """Probe one engine. Installation is decided once, by `installation`."""
    executable = await installation_cached(engine, refresh=engine == 'deepseek')
    if executable is None:
        return 'not_installed'
    if engine == 'deepseek':
        from opendirector.agent.deepseek import model_choices
        try:
            return 'ready' if await model_choices(binary=executable) else 'needs_configuration'
        except ProjectError as error:
            return 'needs_login' if error.status == 401 else 'unknown'
        except OSError:
            return 'unknown'
    if engine == 'jiuwenswarm':
        return await jiuwenswarm.readiness(executable)
    if engine == 'pi':
        from opendirector.agent.pi import readiness
        return await readiness(executable)
    if engine == 'antigravity':
        from opendirector.agent.antigravity import readiness as antigravity_readiness
        return await antigravity_readiness(executable)
    if engine == 'opencode':
        return 'ready' if await native.git_available() else 'unknown'
    if engine == 'default':
        if native.bundled_engine() == 'opencode' and not await native.git_available():
            return 'unknown'
        args, env = native.version_command(str(executable))
    else:
        probe = (['login', 'status'] if engine == 'codex'
                 else ['-p', '--max-turns', '0', '--output-format', 'json', '--no-session-persistence', 'ping'] if engine == 'workbuddy'
                 else ['auth', 'status', '--json'])
        args = [str(executable), *probe]
        env = None
    try:
        process = await asyncio.create_subprocess_exec(
            *args, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, start_new_session=True)
    except OSError:
        return 'unknown'
    try:
        output, error = await asyncio.wait_for(process.communicate(), 30 if engine == 'workbuddy' else 5)
        if engine == 'default':
            return 'ready' if process.returncode == 0 and output.strip() else 'unknown'
        if engine == 'claude':
            try:
                status = json.loads(output)
                logged_in = status['loggedIn']
            except (ValueError, KeyError, TypeError):
                return 'unknown'
            if logged_in is True and account_identity is not None:
                account_identity.update({key: status[key] for key in
                    ('authMethod', 'apiProvider', 'configDirectory', 'userId', 'email', 'orgId', 'organizationId')
                    if isinstance(status.get(key), str) and status[key]})
            return 'ready' if logged_in is True else 'needs_login'
        if engine == 'workbuddy':
            text = (output + error).decode('utf-8', 'replace')
            if 'Authentication required' in text:
                return 'needs_login'
            return 'ready' if process.returncode == 0 else 'unknown'
        return 'ready' if process.returncode == 0 else 'needs_login'
    except TimeoutError:
        return 'unknown'
    finally:
        await terminate(process, group=True)


async def configured_runtimes() -> list[dict]:
    engines = tuple(RUNTIMES)
    states = dict(zip(engines, await asyncio.gather(*(runtime_readiness(engine) for engine in engines))))
    return [{**item, 'status': states[item['engine']]} for item in await runtime_catalog_cached()]


async def resolve_runtime_model(runtime: str, model: str | None) -> str | None:
    if runtime != 'codex' or model:
        return model
    # Codex launch isolates user config; carry only the resolved default model.
    from opendirector.agent.catalog import codex_default_choice
    return (await codex_default_choice()).get('id')


class AgentRuntimes:
    def __init__(self, projects, generation, configs, provider=None):
        self.business = AgentTools(projects, generation, configs, provider)
        self.adapter = native.NativeRuntime(provider)
        self.jiuwenswarm = jiuwenswarm.JiuwenSwarmRuntime()

    async def stream(self, run: RunContext) -> AsyncIterator[AgentEvent]:
        runtime_spec(run.runtime)
        follows_cli_default = run.runtime == 'codex' and not run.runtime_model
        if follows_cli_default:
            run = replace(run, runtime_model=await resolve_runtime_model(run.runtime, run.runtime_model))
            if run.runtime_model:
                yield {'type': 'model', 'model': run.runtime_model}
        gateway = ToolGateway(self.business, run, follows_cli_default=follows_cli_default)
        try:
            adapter = self.jiuwenswarm if run.runtime == 'jiuwenswarm' else self.adapter
            async with (guard_harness_login(self.business.configs, run.runtime),
                        aclosing(adapter.stream(run, gateway)) as stream):
                async for event in stream:
                    yield event
        finally:
            await gateway.close()
