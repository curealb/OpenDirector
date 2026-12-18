"""Discover skills from the approved project, workspace and bundled roots."""
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from opendirector.agent.native import BUNDLED_INSTALL_ERROR, bundled_engine, executable
from opendirector.agent.process import terminate
from opendirector.installation import builtin_skills
from opendirector.domain.projects import ProjectError


def _desktop_skills(roots: list[Path], directory: Path) -> list[dict[str, str]]:
    found = {}
    for root in roots:
        source = ('builtin' if root == builtin_skills() else
                  'project' if root == directory / '.opendirector/skills' else 'workspace')
        for path in sorted(root.rglob('SKILL.md')):
            if path.is_symlink() or not path.is_file() or path.resolve() != path or path.stat().st_size > 65536:
                continue
            try:
                lines = path.read_text(encoding='utf-8-sig').splitlines()
                if not lines or lines[0] != '---':
                    continue
                metadata = yaml.safe_load('\n'.join(lines[1:lines.index('---', 1)]))
            except (ValueError, yaml.YAMLError, RecursionError):
                continue
            if not isinstance(metadata, dict):
                continue
            name, description = metadata.get('name'), metadata.get('description')
            if (not isinstance(name, str) or not name.strip() or name in {'.', '..'}
                    or '/' in name or '\\' in name or '\0' in name or not isinstance(description, str)):
                continue
            found.setdefault(name, dict(name=name, description=description, filePath=str(path), source=source))
    return list(found.values())


async def skills(repository: Path, directory: Path) -> list[dict[str, str]]:
    binary = executable('default')
    if binary is None:
        raise ProjectError(BUNDLED_INSTALL_ERROR, 503, code='agent_dependency_unavailable')
    roots = [path.resolve() for path in [directory / '.opendirector/skills',
        repository / '.opendirector/skills', builtin_skills()] if path.is_dir()]
    if bundled_engine() == 'pi':
        return await asyncio.to_thread(_desktop_skills, roots, directory)
    with TemporaryDirectory(prefix='od-skills-') as temporary:
        env = {**os.environ, 'XDG_CONFIG_HOME': temporary,
               'OPENCODE_DISABLE_EXTERNAL_SKILLS': '1', 'OPENCODE_DISABLE_CLAUDE_CODE_SKILLS': '1',
               'OPENCODE_CONFIG_CONTENT': json.dumps({'skills': {'paths': list(map(str, roots))}})}
        try:
            process = await asyncio.create_subprocess_exec(binary, 'debug', 'skill', '--pure',
                cwd=temporary, env=env, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except OSError as error:
            raise ProjectError(BUNDLED_INSTALL_ERROR, 503, code='agent_dependency_unavailable') from error
        try:
            data, _ = await asyncio.wait_for(process.communicate(), 20)
            if process.returncode:
                raise ProjectError(BUNDLED_INSTALL_ERROR, 503, code='agent_dependency_unavailable')
            try:
                catalog = json.loads(data)
            except json.JSONDecodeError:
                raise ProjectError("OpenCode 返回了无效的技能目录，请检查 CLI 版本。", 503) from None
            found = []
            for item in catalog:
                path = Path(item['location']).resolve()
                if any(path.is_relative_to(root) for root in roots) and path.is_file() and path.stat().st_size <= 65536:
                    source = 'builtin' if path.is_relative_to(builtin_skills()) else 'project' if path.is_relative_to(directory / '.opendirector/skills') else 'workspace'
                    found.append({'name': item['name'], 'description': item['description'], 'filePath': str(path), 'source': source})
            return found
        finally:
            await terminate(process)
