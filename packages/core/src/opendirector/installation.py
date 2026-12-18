"""Installation resources are read-only; workspace data is stored separately."""
import os
from pathlib import Path
import sys

PACKAGE = Path(__file__).resolve().parent
BUNDLED = PACKAGE / '_bundled'
SOURCE = PACKAGE.parents[3]
SOURCE_ROOT = SOURCE if (SOURCE / 'package.json').is_file() else None
H3_OFFICIAL_PROMPT_SKILL = 'h3-official-prompt-optimization'
H3_IMAGE_PROMPT_SKILL = 'h3-image-prompt-writing'


def default_data_root() -> Path:
    return (Path.home() / '.opendirector').resolve()


def data_root() -> Path:
    explicit = os.environ.get('OPENDIRECTOR_ROOT')
    if explicit:
        return Path(explicit).expanduser().resolve()
    isolated = os.environ.get('OPENDIRECTOR_DESKTOP_DATA')
    if isolated:
        return Path(isolated).expanduser().resolve() / 'workspace'
    return default_data_root()


def legacy_workspace() -> Path | None:
    if os.environ.get('OPENDIRECTOR_ROOT') or os.environ.get('OPENDIRECTOR_DESKTOP_DATA'):
        return None
    if sys.platform == 'darwin':
        parent = Path.home() / 'Library' / 'Application Support'
    elif sys.platform == 'win32':
        appdata = os.environ.get('APPDATA')
        if not appdata:
            return None
        parent = Path(appdata)
    else:
        parent = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    return parent.resolve() / 'OpenDirector' / 'workspace'


def legacy_state_file(repository: Path, filename: str) -> Path | None:
    if repository.resolve() != default_data_root() or (source := legacy_workspace()) is None:
        return None
    path = source / '.opendirector' / filename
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
