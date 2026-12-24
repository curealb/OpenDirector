"""Installation resources are read-only; workspace data is stored separately."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from functools import cache
import hashlib
import json
import os
from pathlib import Path
import sys

from opendirector.workspace_directories import WorkspaceDirectories, check_writable

PACKAGE = Path(__file__).resolve().parent
BUNDLED = PACKAGE / '_bundled'
SOURCE = PACKAGE.parents[3]
SOURCE_ROOT = SOURCE if (SOURCE / 'package.json').is_file() else None
H3_OFFICIAL_PROMPT_SKILL = 'h3-official-prompt-optimization'
H3_IMAGE_PROMPT_SKILL = 'h3-image-prompt-writing'


def default_data_root() -> Path:
    return (Path.home() / '.opendirector').resolve()


FOLDER_FILES = {'OPENDIRECTOR_ROOT': 'project-location.json', 'HF_HOME': '.opendirector-hf-home.json'}


@dataclass(frozen=True)
class Location:
    path: Path
    source: str


@dataclass(frozen=True)
class Paths:
    workspace: Location
    home: Location
    hub: Location

    def resolve(self, workspace: Path | None, home: Path | None) -> 'Paths':
        return Paths(Location(workspace, 'user') if workspace else self.workspace,
                     Location(home, 'user') if home else self.home,
                     Location(home / 'hub', 'user') if home else self.hub)


@dataclass(frozen=True)
class FolderSnapshot:
    base: Path
    repository: Path
    defaults: Paths
    active: Paths
    unavailable: dict[str, str]

    def file(self, key: str) -> Path:
        return self.base / FOLDER_FILES[key]

    def pending(self) -> Paths:
        return self.defaults.resolve(read_folder_choice(self.file('OPENDIRECTOR_ROOT')),
                                     read_folder_choice(self.file('HF_HOME')))

    def serialize(self) -> str:
        return json.dumps(asdict(self), default=str)

    @classmethod
    def parse(cls, payload: str) -> 'FolderSnapshot':
        def paths(items):
            return Paths(**{name: Location(Path(value['path']), value['source']) for name, value in items.items()})
        data = json.loads(payload)
        return cls(Path(data['base']), Path(data['repository']), paths(data['defaults']), paths(data['active']), data['unavailable'])


def checked_folder(key: str, value: str) -> Path:
    root = Path(value)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError
    root = root.resolve(strict=True)
    children = ('projects', '.opendirector') if key == 'OPENDIRECTOR_ROOT' else ('hub',)
    for directory in (root, *(root / name for name in children)):
        if directory != root and not os.path.lexists(directory):
            continue
        if key == 'OPENDIRECTOR_ROOT' and directory.is_symlink():
            raise ValueError(directory)
        check_writable(directory)
    if key == 'OPENDIRECTOR_ROOT':
        WorkspaceDirectories(root).check_inference()
        catalog = root / '.opendirector/catalog.sqlite3'
        if os.path.lexists(catalog) and (catalog.is_symlink() or not catalog.is_file()):
            raise ValueError(catalog)
    return root


def preference_bytes(file: Path) -> bytes | None:
    try:
        return file.read_bytes()
    except FileNotFoundError:
        return None


def decode_choice(raw: bytes | None, *, project: bool) -> Path | None:
    if raw is None:
        return None
    value = json.loads(raw)
    if value is None:
        return None
    if isinstance(value, dict):
        value = value['initialize' if project else 'root']
    root = Path(value)
    if not root.is_absolute() or '\x00' in str(root):
        raise ValueError(root)
    return root


def read_folder_choice(file: Path) -> Path | None:
    return decode_choice(preference_bytes(file), project=file.name == FOLDER_FILES['OPENDIRECTOR_ROOT'])


def preference_token(raw: bytes | None) -> str:
    return 'missing' if raw is None else hashlib.sha256(raw).hexdigest()


@cache
def startup_choice(key: str, file: Path, default_workspace: Path | None = None) -> tuple[Path | None, str | None]:
    raw = preference_bytes(file)
    try:
        root = decode_choice(raw, project=key == 'OPENDIRECTOR_ROOT')
        if root is None:
            if default_workspace is not None:
                WorkspaceDirectories(default_workspace).check_inference()
            return None, None
        root = checked_folder(key, str(root))
        if key == 'OPENDIRECTOR_ROOT' and isinstance(json.loads(raw), str):
            if not (root / '.opendirector/catalog.sqlite3').is_file():
                raise ValueError(root)
        return root, None
    except (KeyError, ValueError, TypeError, RuntimeError, OSError):
        pass
    return None, preference_token(raw)


def automatic_paths() -> tuple[Path, Paths]:
    explicit = os.environ.get('OPENDIRECTOR_ROOT')
    isolated = os.environ.get('OPENDIRECTOR_DESKTOP_DATA')
    if explicit:
        workspace = Location(Path(explicit).expanduser().resolve(), 'OPENDIRECTOR_ROOT')
    elif isolated:
        workspace = Location(Path(isolated).expanduser().resolve() / 'workspace', 'OPENDIRECTOR_DESKTOP_DATA')
    else:
        workspace = Location(default_data_root(), 'default')
    repository = workspace.path
    if project_home := os.environ.get('OPENDIRECTOR_PROJECT_HOME'):
        workspace = Location(Path(project_home).expanduser().resolve(), 'OPENDIRECTOR_PROJECT_HOME')
    cache = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache')
    home = Path(os.environ.get('HF_HOME') or cache / 'huggingface').expanduser().absolute()
    hub = Path(os.environ.get('HF_HUB_CACHE') or home / 'hub').expanduser().absolute()
    source = 'HF_HOME' if os.environ.get('HF_HOME') else 'XDG_CACHE_HOME' if os.environ.get('XDG_CACHE_HOME') else 'default'
    return repository, Paths(workspace, Location(home, source), Location(hub, 'HF_HUB_CACHE' if os.environ.get('HF_HUB_CACHE') else source))


def preference_directory() -> Path:
    if isolated := os.environ.get('OPENDIRECTOR_DESKTOP_DATA'):
        return Path(isolated).expanduser().absolute()
    if sys.platform == 'darwin':
        parent = Path.home() / 'Library' / 'Application Support'
    elif sys.platform == 'win32':
        parent = Path(os.environ.get('APPDATA') or Path.home() / 'AppData' / 'Roaming')
    else:
        parent = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    return parent.absolute() / 'OpenDirector'


_host_folders: FolderSnapshot | None = None


_scope: ContextVar[FolderSnapshot | None] = ContextVar('folder_snapshot', default=None)


@contextmanager
def folder_scope(snapshot: FolderSnapshot):
    token = _scope.set(snapshot)
    try:
        yield
    finally:
        _scope.reset(token)


def publish_folders(snapshot: FolderSnapshot) -> None:
    global _host_folders
    startup_choice.cache_clear()
    if _host_folders is not None:
        _host_folders = snapshot


def folders() -> FolderSnapshot:
    if scoped := _scope.get():
        return scoped
    if _host_folders is not None:
        return _host_folders
    base = preference_directory()
    repository, defaults = automatic_paths()
    choices = {key: startup_choice(key, base / name, defaults.workspace.path if key == 'OPENDIRECTOR_ROOT' else None)
               for key, name in FOLDER_FILES.items()}
    active = defaults.resolve(choices['OPENDIRECTOR_ROOT'][0], choices['HF_HOME'][0])
    return FolderSnapshot(base, repository, defaults, active, {key: token for key, (_, token) in choices.items() if token})


def initialize_folders(payload: str | None = None) -> FolderSnapshot:
    global _host_folders
    _host_folders = FolderSnapshot.parse(payload) if payload else folders()
    configuration = WorkspaceDirectories(_host_folders.repository)
    try:
        configuration.check_configuration()
    except (OSError, ValueError):
        _host_folders = replace(_host_folders, unavailable={'APP_CONFIG': str(configuration.state)})
    return _host_folders


def data_root() -> Path:
    snapshot = folders()
    if 'OPENDIRECTOR_ROOT' in snapshot.unavailable:
        raise NotADirectoryError(snapshot.file('OPENDIRECTOR_ROOT'))
    return snapshot.repository


def legacy_workspace() -> Path | None:
    startup = folders()
    if startup.active.workspace.source != 'default' or startup.unavailable:
        return None
    return startup.base / 'workspace'


def legacy_state_file(repository: Path, filename: str) -> Path | None:
    if repository.resolve() != default_data_root():
        return None
    if os.environ.get('OPENDIRECTOR_ROOT') or os.environ.get('OPENDIRECTOR_DESKTOP_DATA'):
        return None
    path = folders().base / 'workspace' / '.opendirector' / filename
    return path if not path.is_symlink() and path.parent.resolve() == path.parent and path.is_file() else None


def web_root() -> Path:
    return SOURCE_ROOT / 'dist' if SOURCE_ROOT else BUNDLED / 'web'


def builtin_skills() -> Path:
    return SOURCE_ROOT / 'packages/agent/skills' if SOURCE_ROOT else BUNDLED / 'skills'


def h3_image_prompt_guidance(*, editing: bool) -> str:
    skill = builtin_skills() / H3_IMAGE_PROMPT_SKILL
    guide = 'image-editing.md' if editing else 'text-to-image.md'
    return '\n\n'.join(file.read_text(encoding='utf-8') for file in (
        skill / 'SKILL.md', skill / 'references' / guide,
    ))


def default_timeline_font() -> Path:
    return (SOURCE_ROOT / 'apps/web/public/fonts' if SOURCE_ROOT else web_root() / 'fonts') / 'NotoSansCJKsc-Regular.otf'
