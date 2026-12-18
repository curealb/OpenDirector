"""Bounded fallback discovery for external harnesses outside the server PATH."""
import os
from pathlib import Path
import shutil
import sys
from collections.abc import Iterator, Mapping


def _newest(root: Path, pattern: str) -> list[Path]:
    try:
        return sorted(root.glob(pattern), key=lambda p: (p.stat().st_mtime_ns, str(p)), reverse=True)
    except OSError:
        return []


def _windows_desktop_codex(home: Path, env: Mapping[str, str]) -> Iterator[Path]:
    local = Path(env.get('LOCALAPPDATA') or home / 'AppData/Local')
    for base in dict.fromkeys((local, home / 'AppData/Local')):
        yield from _newest(base / 'OpenAI/Codex/bin', '*/codex.exe')


def codex_candidates(home: Path, platform: str, env: Mapping[str, str]) -> Iterator[Path]:
    if platform == 'win32':
        yield from _windows_desktop_codex(home, env)
    yield from common_candidates('codex', home, platform, env)
    if platform == 'darwin':
        for apps in (home / 'Applications', Path('/Applications')):
            yield apps / 'Codex.app/Contents/Resources/codex'


def workbuddy_candidates(home: Path, platform: str, env: Mapping[str, str]) -> Iterator[Path]:
    if platform == 'darwin':
        for apps in (home / 'Applications', Path('/Applications')):
            for app in ('WorkBuddy AI.app', 'WorkBuddy.app'):
                yield apps / app / 'Contents/Resources/app.asar.unpacked/cli/bin/codebuddy'
    if platform == 'win32':
        local = Path(env.get('LOCALAPPDATA') or home / 'AppData/Local')
        bases = (local / 'Programs', Path(env.get('ProgramFiles') or 'C:\\Program Files'),
                 Path(env.get('ProgramFiles(x86)') or 'C:\\Program Files (x86)'))
        for base in bases:
            for app in base.glob('WorkBuddy*'):
                yield app / 'resources/app.asar.unpacked/cli/bin/codebuddy.exe'
                yield app / 'resources/app.asar.unpacked/cli/bin/codebuddy.cmd'
    yield from common_candidates('codebuddy', home, platform, env)
    yield from common_candidates('cbc', home, platform, env)


def common_candidates(name: str, home: Path, platform: str, env: Mapping[str, str]) -> Iterator[Path]:
    """Only inspect known bin directories and bounded version-manager layouts."""
    bins = [home / '.local/bin', home / '.bun/bin', home / '.volta/bin']
    if name == 'opencode':
        bins.insert(0, home / '.opencode/bin')
    elif name == 'pi':
        bins.insert(0, home / '.pi/agent/bin')
    elif name == 'agy':
        bins.insert(0, home / '.gemini/bin')
    elif name == 'claude':
        bins.append(home / '.claude/local')
    for key in ('PIPX_BIN_DIR', 'UV_TOOL_BIN_DIR'):
        if value := env.get(key):
            bins.append(Path(value).expanduser())
    if platform == 'win32':
        local = Path(env.get('LOCALAPPDATA') or home / 'AppData/Local')
        roaming = Path(env.get('APPDATA') or home / 'AppData/Roaming')
        bins.extend((home / 'scoop/shims', roaming / 'npm', home / 'AppData/Roaming/npm'))
        if prefix := env.get('NPM_CONFIG_PREFIX'):
            bins.append(Path(prefix))
        if nvm := env.get('NVM_HOME'):
            bins.extend(_newest(Path(nvm), 'v*'))
        if name in {'dsh', 'jiuwenswarm-process'}:
            bins.append(Path(sys.executable).parent)
            for base in dict.fromkeys((roaming, home / 'AppData/Roaming')):
                bins.extend(_newest(base / 'Python', 'Python*/Scripts'))
            for base in dict.fromkeys((local, home / 'AppData/Local')):
                bins.extend(_newest(base / 'Programs/Python', 'Python*/Scripts'))
        suffixes = ('.exe', '.cmd', '.bat')
    else:
        bins.append(home / '.npm-global/bin')
        if prefix := env.get('NPM_CONFIG_PREFIX'):
            bins.append(Path(prefix) / 'bin')
        nvm = Path(env.get('NVM_DIR') or home / '.nvm')
        bins.extend(_newest(nvm, 'versions/node/*/bin'))
        bins.extend((Path('/usr/local/bin'), Path('/usr/bin')))
        if platform == 'darwin':
            bins.append(Path('/opt/homebrew/bin'))
            if name in {'dsh', 'jiuwenswarm-process'}:
                bins.extend(_newest(home / 'Library/Python', '*/bin'))
        if name in {'dsh', 'jiuwenswarm-process'}:
            bins.append(Path(sys.executable).parent)
        suffixes = ('',)
    for directory in bins:
        for suffix in suffixes:
            yield directory / (name + suffix)


def cli_executable(name: str) -> str | None:
    for alias in (('codebuddy', 'cbc') if name == 'codebuddy' else (name,)):
        if path := shutil.which(alias):
            launcher = Path(path)
            if (alias == 'codex' and sys.platform == 'win32'
                    and launcher.suffix.lower() in {'.cmd', '.bat'}
                    and (launcher.parent / 'node_modules/@openai/codex/bin/codex.js').is_file()):
                for desktop in _windows_desktop_codex(Path.home(), os.environ):
                    if desktop.is_file() and os.access(desktop, os.X_OK):
                        return str(desktop)
            return path
    # Names are internal command IDs, never shell input or user-provided paths.
    if name not in {'codex', 'claude', 'opencode', 'dsh', 'jiuwenswarm-process', 'pi', 'agy', 'codebuddy'}:
        return None
    candidates = (codex_candidates(Path.home(), sys.platform, os.environ) if name == 'codex'
        else workbuddy_candidates(Path.home(), sys.platform, os.environ) if name == 'codebuddy'
        else common_candidates(name, Path.home(), sys.platform, os.environ))
    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        except OSError:
            continue
    return None
