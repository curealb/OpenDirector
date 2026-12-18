"""Read-only, recipe-scoped log windows. File names never come from the client."""
import json
import logging
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from uuid import uuid4

WINDOW = 64 * 1024
ANSI = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|$))')
SECRET = re.compile(
    r'(?i)(?:authorization|bearer\s+|basic\s+|cookie|password|passwd|secret|credential|'
    r'(?:api|access|private|auth|session)[_ -]?key|token["\x27\s:=]|signature[=:]|'
    r'-----\w+ .*PRIVATE KEY|^[A-Za-z0-9+/=]{40,}$|[a-f0-9]{64}|(?:hf_|sk-|gh[pousr]_)[\w-]{8,}|eyJ[\w-]+\.[\w-]+\.)')
URL = re.compile(r'(?i)(?:https?|socks5)://[^\s"\x27]+')
HOME = re.compile(r'(?i)(?:/Users/|/home/|[A-Z]:\\Users\\)[^/\\\s]+')
LEVEL = re.compile(r'(?i)\b(error|fatal|failed|failure|exception|traceback|critical|warn(?:ing)?)\b|'
                   r'no module named|out of memory|no space left|permission denied|\b\w{1,80}Error:')


def sanitize(line):
    line = ANSI.sub('', line)
    line = ''.join(c for c in line if c.isprintable() or c == '\t')
    if SECRET.search(line):
        return '[REDACTED]'
    return HOME.sub('~', URL.sub('[URL]', line))[:4096]


def now():
    return int(time.time() * 1000)


class DeploymentLogs:
    def __init__(self, directory, recipe, *, comfy=False):
        if not re.fullmatch(r'[\w.-]+', recipe):
            raise ValueError('Invalid recipe')
        self.directory = Path(directory)
        self.index = self.directory / (recipe + '.runs.json')
        self.model = 'comfyui.log' if comfy else recipe + '.log'
        self.runtime = self.model if comfy else 'runtime.log'

    def _file(self, name):
        path = self.directory / name
        if self.directory.is_symlink() or path.is_symlink():
            raise OSError('Unsafe log')
        if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
            raise OSError('Invalid log')
        return path

    def _history(self):
        index = self._file(self.index.name)
        if not index.exists():
            return []
        if index.stat().st_size > 256 * 1024:
            raise ValueError('Invalid log index')
        runs = json.loads(index.read_text('utf-8'))
        if not isinstance(runs, list) or len(runs) > 30:
            raise ValueError('Invalid attempts')
        for run in runs:
            if not isinstance(run, dict) or not re.fullmatch('[a-f0-9]{32}', run['id']):
                raise ValueError('Invalid attempt')
            if not isinstance(run['parts'], list) or len(run['parts']) > 8:
                raise ValueError('Invalid stages')
            for part in run['parts']:
                if not isinstance(part, dict) or part['phase'] not in (
                        'waiting', 'environment', 'download', 'start', 'check', 'register', 'service'):
                    raise ValueError('Invalid stage')
                if not isinstance(part['start'], int) or part['start'] < 0:
                    raise ValueError('Invalid offset')
        return runs

    def _name(self, phase):
        return self.runtime if phase == 'environment' else self.model

    def _size(self, phase):
        path = self._file(self._name(phase))
        return path.stat().st_size if path.exists() else 0

    def mark(self, phase, *, begin=False, error=None):
        """Only called on lifecycle transitions. Logging must not fail a deployment."""
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            runs = self._history()
            if begin:
                if runs and not runs[0].get('finished'):
                    old = runs[0]
                    if old['parts']:
                        last = old['parts'][-1]
                        last['end'] = self._size(last['phase'])
                    old.update(finished=now(), error='interrupted')
                runs.insert(0, dict(id=uuid4().hex, started=now(), parts=[]))
            if not runs or runs[0].get('finished'):
                return
            run = runs[0]
            parts = run['parts']
            if parts:
                last = parts[-1]
                if phase == last['phase']:
                    return
                last['end'] = self._size(last['phase'])
                if last['end'] > last['start']:
                    last['modified'] = int(self._file(self._name(last['phase'])).stat().st_mtime * 1000)
            if phase in ('failed', 'stopped'):
                run.update(finished=now(), error=error)
            else:
                parts.append(dict(phase=phase, start=self._size(phase), time=now()))
            with tempfile.NamedTemporaryFile(dir=self.directory, delete=False, mode='w') as f:
                json.dump(runs[:30], f)
            try:
                os.replace(f.name, self.index)
            finally:
                Path(f.name).unlink(missing_ok=True)
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            logging.getLogger(__name__).warning('Unable to record log boundary', exc_info=True)

    def _window(self, part, cursor):
        phase = part['phase']
        path = self._file(self._name(phase))
        result = dict(phase=phase, file=path.name, time=part.get('time'), rows=[], cursor=0, append=False)
        if not path.exists():
            return result
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0)
        with os.fdopen(os.open(path, flags), 'rb') as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError('Invalid log')
            end = min(info.st_size, part.get('end', info.st_size))
            start = part['start']
            if end < start:
                return dict(result, truncated=True)
            pos = max(start, end - WINDOW)
            if pos <= cursor <= end:
                pos = cursor
                result['append'] = True
            if pos > start:
                f.seek(pos - 1)
                boundary = f.read(1) in (b'\n', b'\r')
                if not boundary:
                    result['append'] = False
                    pos = max(start, end - WINDOW)
                    f.seek(max(0, pos - 1))
                    if pos > start and f.read(1) not in (b'\n', b'\r'):
                        f.readline(end - pos)
                        pos = f.tell()
            f.seek(pos)
            raw = f.read(end - pos)
        complete = max(raw.rfind(b'\n'), raw.rfind(b'\r')) + 1
        if 'end' in part or not part.get('time'):
            complete = len(raw)
        lines = raw[:complete].decode('utf-8', 'replace').splitlines()
        rows = []
        for line in lines[-800:]:
            text = sanitize(line)
            if not text or text.startswith('{"childPid":'):
                continue
            match = LEVEL.search(text)
            level = 'info' if not match else 'warn' if match[0].lower().startswith('warn') else 'error'
            rows.append([level, text])
        return dict(result, rows=rows, cursor=pos + complete, modified=part.get('modified', int(info.st_mtime * 1000)) if end > start else None,
                    truncated=len(lines) > 800 or any(len(line) > 4096 for line in lines) or (not result['append'] and pos > start))

    def read(self, attempt='', cursors=(), previous=''):
        try:
            runs = self._history()
            options = [dict(id=r['id'], started=r['started'], finished=r.get('finished'),
                            error=r.get('error')) for r in runs]
            for key, phase in [('model', 'service'), ('shared', 'environment')]:
                if key == 'shared' and self.runtime == self.model:
                    continue
                if self._size(phase):
                    options.append(dict(id=key))
            if not options:
                return dict(options=[], parts=[])
            selected = attempt or options[0]['id']
            if previous and selected != previous:
                cursors = ()
            run = next((r for r in runs if r['id'] == selected), None)
            if run:
                parts = run['parts']
            elif selected in ('shared', 'model'):
                parts = [dict(phase='environment' if selected == 'shared' else 'service', start=0)]
            else:
                return dict(options=options, parts=[], unavailable=True)
            return dict(options=options, selected=selected, parts=[
                self._window(part, cursors[i] if i < len(cursors) else -1)
                for i, part in enumerate(parts)])
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            return dict(options=[], parts=[], unavailable=True)
