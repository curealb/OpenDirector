"""Locked, atomic storage for application preferences; invalid files are retained."""

from pathlib import Path

from filelock import FileLock

from opendirector.domain.projects import ProjectError
from opendirector.domain.settings import GeneralSettingsPatch, SettingsRecord
from opendirector.infrastructure.local_projects import child, read_json, write_json
from opendirector.installation import legacy_state_file


class AppSettings:
    def __init__(self, repository: Path):
        self.repository = repository.resolve()
        directory = self.repository / '.opendirector'
        if directory.is_symlink():
            raise ProjectError('应用设置目录不能是符号链接。', 409)
        directory.mkdir(parents=True, exist_ok=True)
        self.path = child(directory, 'settings.json')
        self.lock = FileLock(directory / 'settings.lock', timeout=15)

    def _read(self):
        path = self.path
        if not path.exists() and not path.is_symlink():
            path = legacy_state_file(self.repository, 'settings.json')
            if path is None:
                return SettingsRecord()
        return self._read_path(path)

    @staticmethod
    def _read_path(path: Path) -> SettingsRecord:
        try:
            value = read_json(path)
            if not isinstance(value, dict) or set(value) != {'version', 'removeWatermark'} or value.get('version') != 1:
                raise ValueError()
            return SettingsRecord.model_validate(value)
        except (ValueError, TypeError, ProjectError):
            raise ProjectError('应用设置文件无法读取，请检查 .opendirector/settings.json；原文件未覆盖。', 409) from None

    def adopt_legacy(self, path: Path) -> None:
        with self.lock:
            if not self.path.exists() and not self.path.is_symlink():
                write_json(self.path, self._read_path(path).model_dump())

    def get(self):
        with self.lock:
            return self._read().model_dump(exclude={'version'})

    def update(self, value):
        patch = GeneralSettingsPatch.model_validate(value)
        with self.lock:
            record = self._read().model_copy(update=patch.model_dump())
            write_json(self.path, record.model_dump())
            return record.model_dump(exclude={'version'})
