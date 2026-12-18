from pathlib import Path
from uuid import UUID

from opendirector.infrastructure.local_projects import read_json


def project_dir(source, project_id: UUID | str) -> Path:
    if isinstance(source, (Path, str)):
        path = Path(source)
        root = path / 'projects' if (path / 'projects').is_dir() else path
    else:
        root = Path(source.root)
    target = str(project_id)
    if root.is_dir():
        for entry in sorted(root.iterdir()):
            if entry.name.startswith('.opendirector-') or entry.is_symlink() or not entry.is_dir():
                continue
            manifest = entry / 'project.json'
            try:
                data = read_json(manifest)
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and str(data.get('id')) == target:
                return entry
    raise FileNotFoundError(f'Project directory not found for {target} under {root}')
