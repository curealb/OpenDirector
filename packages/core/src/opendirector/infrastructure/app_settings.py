"""Locked, atomic storage for application preferences; invalid files are retained."""

import os
from pathlib import Path
import re

from filelock import FileLock

from opendirector.domain.projects import ProjectError
from opendirector.domain.settings import DEFAULT_VIDEO_LIMIT_MIB, GeneralSettingsPatch, SettingsRecord
from opendirector.infrastructure.local_projects import child, read_json, write_json
from opendirector.installation import legacy_state_file


def default_video_limit_mib():
    value = os.environ.get('OPENDIRECTOR_GENERATED_VIDEO_MAX_MIB', '')
    if re.fullmatch(r'[0-9]{1,4}', value) and 1 <= int(value) <= 1024:
        return int(value)
    return DEFAULT_VIDEO_LIMIT_MIB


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
            if not isinstance(value, dict) or 'removeWatermark' not in value or value.get('version') != 1:
                raise ValueError()
            return SettingsRecord.model_validate(value)
        except (ValueError, TypeError, ProjectError):
            raise ProjectError('应用设置文件无法读取，请检查 .opendirector/settings.json；原文件未覆盖。', 409) from None

    def adopt_legacy(self, path: Path) -> None:
        with self.lock:
            if not self.path.exists() and not self.path.is_symlink():
                write_json(self.path, self._read_path(path).model_dump(exclude_none=True))

    @staticmethod
    def _public(record):
        return {'removeWatermark': record.removeWatermark,
                'generatedVideoMaxMiB': record.generatedVideoMaxMiB or default_video_limit_mib()}

    def get(self):
        with self.lock:
            return self._public(self._read())

    def generated_video_limit_mib(self):
        return self.get()['generatedVideoMaxMiB']

    def update(self, value):
        patch = GeneralSettingsPatch.model_validate(value)
        with self.lock:
            record = self._read().model_copy(update=patch.model_dump(exclude_unset=True))
            write_json(self.path, record.model_dump(exclude_none=True))
            return self._public(record)
