"""Exercise the installed Host's recovery paths with readable, unwritable state."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from opendirector import installation
from opendirector_api.main import create_app


@contextmanager
def read_only(path):
    path.mkdir(parents=True, exist_ok=True)
    if os.name == 'nt':
        sid = subprocess.check_output(['whoami', '/user', '/fo', 'csv', '/nh']).decode(
            'ascii', errors='replace').strip().split(',')[-1].strip('"')
        subprocess.run(['icacls', path, '/deny', f'*{sid}:(WD,AD)'], check=True)
    else:
        path.chmod(0o500)
    try:
        assert not list(path.iterdir())
        yield
        assert not list(path.iterdir())
        try:
            (path / 'unexpected').touch()
        except PermissionError:
            pass
        else:
            raise AssertionError('The Host changed directory permissions')
    finally:
        if os.name == 'nt':
            subprocess.run(['icacls', path, '/remove:d', '*' + sid], check=True)
        else:
            path.chmod(0o700)


def start():
    installation.startup_choice.cache_clear()
    installation._host_folders = None
    installation.initialize_folders()
    return TestClient(create_app(), headers={'X-OpenDirector-Request': '1'})


with TemporaryDirectory() as temp:
    base = Path(temp).resolve()
    fixed, default, selected = base / 'fixed', base / 'default', base / 'selected'
    os.environ.update(OPENDIRECTOR_DESKTOP_DATA=temp, OPENDIRECTOR_ROOT=str(fixed),
                      OPENDIRECTOR_PROJECT_HOME=str(default))
    os.environ.pop('OPENDIRECTOR_LOCAL_MODELS_ROOT', None)
    url = '/api/settings/folders'
    key = 'OPENDIRECTOR_ROOT'
    state = fixed / '.opendirector'
    with read_only(state), start() as client:
        assert client.get(url + '/unavailable').json() == {'APP_CONFIG': str(state)}
    choice = base / 'project-location.json'
    choice.write_text(json.dumps({'initialize': str(selected)}))
    with (read_only(selected / '.opendirector/local-inference'),
          read_only(default / '.opendirector/local-inference/logs'), start() as client):
        token = client.get(url + '/unavailable').json()[key]
        for path in (str(selected), None, str(fixed)):
            result = client.put(url, json={'key': key, 'path': path}, headers={'If-Match': token})
            assert result.status_code == (200 if path == str(fixed) else 422), result.text
    with start() as client:
        assert client.app.state.project_store.root == fixed / 'projects'
