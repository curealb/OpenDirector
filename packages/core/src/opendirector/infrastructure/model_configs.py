"""Application-wide model settings. Secrets never leave this store's API."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from filelock import FileLock

from opendirector.domain.projects import ProjectError, identifier
from opendirector.domain.providers import bailian
from opendirector.domain.providers.happywan import validate_connection as validate_happywan_connection
from opendirector.domain.creation.models import STORAGE_KEYS, storage_ready
from opendirector.domain.input_rules import input_rules, model_input_rules
from opendirector.domain.providers.capabilities import agent_input_modalities
from opendirector.domain.providers.local_models import local_error
from opendirector.domain.providers.model_connection import connection_fields, connection_key, model_fields
from opendirector.domain.providers.video_capabilities import check_video_config
from opendirector.domain.creation.harness_sources import HARNESS_CAPABILITIES, HARNESS_CONFIG_KINDS, HARNESS_REQUESTABLE, capability_fingerprint, codex_accepts_images, harness_config
from opendirector.infrastructure.local_projects import child, read_json, write_json
from opendirector.installation import legacy_state_file
from opendirector.local_h3 import moss

MODEL_KINDS = ("agent", "image", "video", "audio", "vision")
LOCAL_CAPABILITIES = ("t2v", "i2v", "flf2v", "r2v")
MOSS_CAPABILITIES = tuple(moss.capabilities(accelerated, profile)
                          for profile in moss.PROFILES for accelerated in (False, True))


def _header_text(value):
    return all(32 < ord(char) < 127 for char in value)


def _validate_local_capabilities(item):
    local = item.get('localCapabilities')
    if item['kind'] == 'image' and item['protocol'] == 'comfyui':
        if item['authMode'] != 'none' or local not in MOSS_CAPABILITIES:
            raise local_error('local_model_managed')
    elif 'localCapabilities' in item and (
            item['protocol'] != 'comfyui' or not isinstance(local, list) or not local
            or any(value not in LOCAL_CAPABILITIES for value in local)):
        raise ProjectError('本地模型能力配置无效。', 409, code='local_h3_capabilities')


def _validate_model(item):
    _validate_local_capabilities(item)
    settings = {key: item[key] for key in ('kind', 'modelId', 'url', 'protocol', 'connectionType',
                                          'videoAdapter', 'videoCapabilities', 'localCapabilities') if key in item}
    settings['nextLabsToken'] = bool(item.get('nextLabsToken'))
    profile = model_input_rules(settings)['profile']
    if item['videoCapabilities'] is not None and profile in {'fasth3-omni', 'vllm-omni-h3'}:
        adapter = 'fasth3' if profile == 'fasth3-omni' else 'minimax_h3'
        check_video_config(item['kind'], 'vllm_omni', adapter, item['videoCapabilities'])


def storage_settings(storage, *, existing=None):
    if not isinstance(storage, dict) or set(storage) - set(STORAGE_KEYS):
        raise ProjectError("对象存储设置无效，请检查 Access Key、Secret Key、Bucket 和 Region。", 409,
                           code="model_storage_invalid")
    merged = {**(existing or {}), **{key: value.strip() for key, value in storage.items()
                                     if isinstance(value, str) and value.strip()}}
    if set(merged) != set(STORAGE_KEYS):
        raise ProjectError("对象存储需要同时填写 Access Key、Secret Key、Bucket 和 Region。", 409,
                           code="model_storage_incomplete")
    if not all(_header_text(merged[key]) for key in ('accessKey', 'bucket', 'region')):
        raise ProjectError("Access Key、Bucket 和 Region 只能包含可打印的 ASCII 字符。", 409,
                           code="model_storage_invalid")
    return merged


def _deployment_capabilities(previous, updated, capabilities):
    if (isinstance(capabilities, dict) and capabilities.get('timelineGuides') and previous
            and (previous.get('videoCapabilities') or {}).get('timelineGuides')
            and any(previous[key] != updated[key] for key in (
                'url', 'kind', 'modelId', 'protocol', 'videoAdapter', 'connectionType', 'authMode', 'proxyMode'))):
        return {key: value for key, value in capabilities.items() if key != 'timelineGuides'}
    return capabilities


class ModelConfigs:
    def __init__(self, repository: Path):
        self.repository = repository.resolve()
        self.directory = self.repository / ".opendirector"
        if self.directory.is_symlink():
            raise ProjectError("模型配置目录不能是符号链接。", 409)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            self.directory.chmod(0o700)
        self.path = child(self.directory, "models.json")
        self.harness_path = self.directory / 'harness-generation.json'
        self.lock = FileLock(self.directory / "models.lock", timeout=15)
        self.local_deployment = lambda config_id: None
        self.running_check = lambda config_id: None

    def _read_store(self) -> tuple[list[dict], dict]:
        path = self.path
        if not path.exists() and not path.is_symlink():
            path = legacy_state_file(self.repository, 'models.json')
            if path is None:
                return [], {}
        if os.name == 'posix' and path == self.path and not path.is_symlink():
            path.chmod(0o600)
        return self._read_document(path)

    def _read(self) -> list[dict]:
        return self._read_store()[0]

    @staticmethod
    def _read_path(path: Path) -> list[dict]:
        return ModelConfigs._read_document(path)[0]

    @staticmethod
    def _read_document(path: Path) -> tuple[list[dict], dict]:
        try:
            value = read_json(path)
            if value["version"] != 1 or not isinstance(value["models"], list):
                raise ValueError()
            requests = value.get('connectionRequests', {})
            if not isinstance(requests, dict) or any(not isinstance(item, dict) for item in requests.values()):
                raise ValueError()
            services = value.get('services', {})
            if not isinstance(services, dict) or any(not {'url', 'apiKey', 'connectionType', 'authMode'} <= set(service)
                    or set(service) - {'url', 'apiKey', 'connectionType', 'authMode', 'capabilityAutoCheck', 'storage'} for service in services.values()):
                raise ValueError()
            for item in value['models']:
                if 'providerId' in item:
                    identifier(item['providerId'])
                    item.update(services[item['providerId']])
            seen = set()
            for item in value["models"]:
                if not {'id', 'kind', 'url', 'modelId', 'apiKey'} <= set(item) or set(item) - {'id', 'kind', 'url', 'modelId', 'apiKey', 'connectionType', 'protocol', 'authMode', 'proxyMode', 'videoAdapter', 'videoCapabilities', 'providerId', 'inputModalities', 'capabilityAutoCheck', 'storage', 'localCapabilities', 'nextLabsToken'}:
                    raise ValueError()
                if 'capabilityAutoCheck' in item and type(item['capabilityAutoCheck']) is not bool:
                    raise ValueError()
                identifier(item["id"])
                if 'storage' in item:
                    storage_settings(item['storage'])
                if item["id"] in seen or item["kind"] not in MODEL_KINDS:
                    raise ValueError()
                seen.add(item["id"])
                fields = model_fields(item["url"], item["modelId"], item["apiKey"])
                item.update(connection_fields(item['kind'], item.get('connectionType', 'api'), item.get('protocol'), item.get('authMode'), item.get('proxyMode')))
                # Old /videos entries used the FastH3 request shape for every name.
                # Pin that adapter while new configurations use explicit detection.
                if 'videoAdapter' not in item:
                    item['videoAdapter'] = ('minimax_h3' if item['modelId'].rsplit('/', 1)[-1].lower() == 'minimax-h3'
                                            else 'fasth3') if item['kind'] == 'video' and item['protocol'] == 'vllm_omni' else 'auto'
                ModelConfigs._upload_token(item, None, item.get('nextLabsToken'))
                item['inputModalities'] = agent_input_modalities(item['kind'], item.get('inputModalities'))
                item['videoCapabilities'] = check_video_config(item['kind'], item['protocol'], item['videoAdapter'], item.get('videoCapabilities'), item['modelId'])
                _validate_local_capabilities(item)
                if item['authMode'] == 'bearer' and not fields['apiKey']:
                    raise ValueError()
            return value["models"], requests
        except (ValueError, TypeError, KeyError, AttributeError, ProjectError):
            raise ProjectError("模型配置文件无法读取，请检查 .opendirector/models.json；原文件未覆盖。", 409) from None

    def _configured(self, item: dict) -> dict:
        deployment = self.local_deployment(item['id']) if item['kind'] == 'audio' else None
        return {**item, 'localRecipeId': deployment['recipeId']} if deployment else item

    @staticmethod
    def _public(item: dict) -> dict:
        storage = item.get('storage') or {}
        return {**({'providerId': item['providerId']} if 'providerId' in item else {}),
                **({'capabilityAutoCheck': item['capabilityAutoCheck']} if 'capabilityAutoCheck' in item else {}),
                **{key: item[key] for key in ("id", "kind", "url", "modelId", "connectionType", "protocol", "authMode", "proxyMode", "videoAdapter", "videoCapabilities", "inputModalities")},
                **({'localCapabilities': item['localCapabilities']} if 'localCapabilities' in item else {}),
                'storageReady': storage_ready(storage),
                'inputRules': input_rules(item)}

    def _harness_connections(self):
        try:
            if not self.harness_path.exists() and not self.harness_path.is_symlink():
                return {}
            saved = read_json(self.harness_path)
            if not isinstance(saved, dict):
                raise ValueError()
            for runtime, value in list(saved.items()):
                if runtime not in HARNESS_CAPABILITIES:
                    raise ValueError()
                if isinstance(value, list):
                    if not value:
                        del saved[runtime]
                        continue
                    value = saved[runtime] = {'capabilities': value, 'verified': value}
                if isinstance(value, dict) and set(value) == {'capabilities', 'verified', 'executable'}:
                    value = saved[runtime] = {'capabilities': value['capabilities'],
                                              'verified': [] if value['executable'] else value['verified']}
                if (not isinstance(value, dict) or set(value) - {'capabilities', 'verified', 'revisions', 'fingerprints', 'imageInputs'}
                        or not isinstance(value.get('capabilities'), list) or not isinstance(value.get('verified'), list)
                        or any(kind not in HARNESS_REQUESTABLE for kind in value['capabilities'])
                        or any(kind not in HARNESS_CAPABILITIES[runtime] or kind not in value['capabilities']
                               for kind in value['verified'])):
                    raise ValueError()
                revisions = value.setdefault('revisions', {})
                if not isinstance(revisions, dict) or any(kind not in value['capabilities'] or not isinstance(revision, str)
                        or not revision for kind, revision in revisions.items()):
                    raise ValueError()
                fingerprints = value.setdefault('fingerprints', {})
                if not isinstance(fingerprints, dict) or any(
                        kind not in value['verified'] or not isinstance(fingerprint, str) or not fingerprint
                        for kind, fingerprint in fingerprints.items()):
                    raise ValueError()
                images = value.setdefault('imageInputs', [])
                if not isinstance(images, list) or any(runtime != 'codex' or kind not in fingerprints for kind in images):
                    raise ValueError()
            return saved
        except (OSError, ValueError, TypeError, ProjectError):
            raise ProjectError('无法读取 Harness 能力设置。', 409, code='harness_settings') from None

    @staticmethod
    def _verified_harness_configs(connections, active_harness=None, environment=None):
        return [{**harness_config(runtime, kind, codex_images=(
                    codex_accepts_images(environment) if environment is not None else kind in value['imageInputs'])),
                 'verificationFingerprint': fingerprint, 'capabilityRevision': value['revisions'].get(kind)}
                for runtime, value in connections.items() if active_harness is None or runtime == active_harness
                for kind, fingerprint in value['fingerprints'].items()]

    def _optional_harness_connections(self, runtime):
        if runtime is not None and not HARNESS_CAPABILITIES.get(runtime):
            return {}
        with self.lock:
            try:
                connections = self._harness_connections()
            except ProjectError as error:
                if error.code != 'harness_settings':
                    raise
                return {}
        return {name: value for name, value in connections.items() if runtime is None or name == runtime}

    def verified_harness_configs(self, runtime, environment=None):
        return self._verified_harness_configs(self._optional_harness_connections(runtime), runtime, environment)

    def harness_verification_snapshot(self, runtime):
        return {(name, kind): (revision, value['fingerprints'].get(kind))
                for name, value in self._optional_harness_connections(runtime).items()
                for kind, revision in value['revisions'].items() if kind in HARNESS_CAPABILITIES[name]}

    def harness_sources(self, *, runtime=None, environment=None):
        return [self._public(item) for item in self.verified_harness_configs(runtime, environment)
                if environment is None or item['verificationFingerprint'] == capability_fingerprint(environment, item['kind'])]

    def harness_catalog(self, *, runtime=None, environment=None):
        with self.lock:
            connections = self._harness_connections()
            if runtime in connections:
                value = connections[runtime]
                value['fingerprints'] = {kind: fingerprint for kind, fingerprint in value['fingerprints'].items()
                                         if fingerprint == capability_fingerprint(environment or {}, kind)}
            return {'adapters': HARNESS_CAPABILITIES,
                    'connections': [{'runtime': name, 'capabilities': value['capabilities'],
                                     'verified': list(value['fingerprints'])}
                                    for name, value in connections.items()],
                    'models': [self._public(item) for item in self._verified_harness_configs(connections, runtime, environment)]}

    def save_harness_capabilities(self, runtime, capabilities):
        with self.lock:
            connections = self._harness_connections()
            previous = connections.get(runtime, {})
            revisions = previous.get('revisions', {})
            selected = [kind for kind in HARNESS_REQUESTABLE if kind in capabilities]
            connections[runtime] = {'capabilities': selected,
                                    'verified': [kind for kind in previous.get('verified', ()) if kind in selected],
                                    'imageInputs': [kind for kind in previous.get('imageInputs', ()) if kind in selected],
                                    'fingerprints': {kind: fingerprint for kind, fingerprint in previous.get('fingerprints', {}).items()
                                                     if kind in selected},
                                    'revisions': {kind: revisions.get(kind) or uuid4().hex for kind in selected}}
            write_json(self.harness_path, connections)

    @staticmethod
    def _clear_harness_verification(connection, kind):
        connection['fingerprints'].pop(kind, None)
        connection['imageInputs'] = [key for key in connection['imageInputs'] if key != kind]
        if kind in connection['verified']:
            connection['verified'].remove(kind)
        connection['revisions'].pop(kind, None)

    def expire_harness_verifications(self, previous, runtimes):
        if not previous or not runtimes:
            return
        with self.lock:
            connections = self._harness_connections()
            changed = False
            for (runtime, kind), expected in previous.items():
                connection = connections.get(runtime)
                if (runtime in runtimes and connection
                        and (connection['revisions'].get(kind), connection['fingerprints'].get(kind)) == expected):
                    self._clear_harness_verification(connection, kind)
                    changed = True
            if changed:
                write_json(self.harness_path, connections)

    def harness_for_verification(self, runtime, kind, *, expected_revision=None, fingerprint=None, force=False):
        with self.lock:
            connections = self._harness_connections()
            connection = connections.get(runtime)
            revision = connection['revisions'].get(kind) if connection else None
            if expected_revision is not None and revision != expected_revision:
                raise ProjectError('Harness 配置已变化，请重新验证。', 409, code='harness_settings_changed')
            if not connection or kind not in connection['capabilities']:
                raise ProjectError('请先保存这项 Harness 能力。', 409, code='harness_save_first')
            if not force and fingerprint is not None:
                if connection['fingerprints'].get(kind) == fingerprint:
                    return None
                force = kind in connection['fingerprints']
            if revision is None or force:
                self._clear_harness_verification(connection, kind)
                connection['revisions'][kind] = uuid4().hex
                write_json(self.harness_path, connections)
            return harness_config(runtime, kind), connection['revisions'][kind]

    def mark_harness_verified(self, runtime, kind, revision: str, fingerprint: str, *, input_modalities=()):
        with self.lock:
            connections = self._harness_connections()
            connection = connections.get(runtime)
            if not connection or not revision or connection['revisions'].get(kind) != revision:
                raise ProjectError('Harness 配置已变化，请重新验证。', 409, code='harness_settings_changed')
            if kind not in connection['verified']:
                connection['verified'].append(kind)
            connection['fingerprints'][kind] = fingerprint
            connection['imageInputs'] = [key for key in connection['imageInputs'] if key != kind]
            if runtime == 'codex' and 'image' in input_modalities:
                connection['imageInputs'].append(kind)
            write_json(self.harness_path, connections)

    def list(self) -> list[dict]:
        with self.lock:
            return [self._public(self._configured(item)) for item in self._read()]

    def catalog_snapshot(self) -> list[tuple[dict, dict]]:
        """Public rows and their private identities from one locked read.

        Callers may project in-memory observations after releasing this lock;
        no provider request belongs in the configuration transaction.
        """
        with self.lock:
            return [(self._public(item), item) for item in map(self._configured, self._read())]

    def agent(self, config_id: str) -> dict:
        """Resolve a private credential snapshot for a backend call only."""
        return self.resolve(config_id, "agent", include_harness=False)

    def resolve(self, config_id: str, kind: str, *, include_harness=True, require_running=False, active_harness=None) -> dict:
        with self.lock:
            item = next((item for item in self._read() if item["id"] == config_id and item["kind"] == kind), None)
            if item is None and include_harness and HARNESS_CONFIG_KINDS.get(config_id) == kind:
                sources = self._verified_harness_configs(self._harness_connections(), active_harness)
                item = next((item for item in sources if item['id'] == config_id), None)
            if item is None:
                raise ProjectError("所选模型不存在或类别不符，请在设置中配置并重新选择。", 409)
            result = self._configured(item)
        if require_running:
            result.update(self.running_check(config_id) or {})
        return result

    @staticmethod
    def _upload_token(item, existing, supplied):
        if item['protocol'] != 'opendev_magi':
            return
        token = supplied if supplied is not None else (existing or {}).get('nextLabsToken', '')
        if not isinstance(token, str) or len(token) > 8192 or any(char.isspace() or ord(char) < 32 for char in token):
            raise ProjectError('NextLabs 上传令牌格式无效。', 422, code='nextlabs_token')
        if token:
            item['nextLabsToken'] = token

    def add_checked(self, config: dict, source: dict | None) -> dict:
        with self.lock:
            models = self._read()
            if source and source not in models:
                raise ProjectError('检测期间服务配置已变化，请刷新后重试。', 409, code='tool_connection_changed')
            service = source if source and source['protocol'] == config['protocol'] else None
            return self.save_many(config['kind'], config['url'], [config['modelId']], config['apiKey'],
                                  service['id'] if service else None, append_only=True,
                                  connection_type=config['connectionType'], protocol=config['protocol'],
                                  auth_mode=config['authMode'], proxy_mode=config['proxyMode'],
                                  capability_auto_check=source.get('capabilityAutoCheck') if source else None)[0]

    def save(self, kind: str, url: str, model_id: str, api_key: str, config_id: str | None = None, *, connection_type='api', protocol=None, auth_mode=None, proxy_mode=None, video_adapter=None, video_capabilities=None, capabilities_supplied=False, input_modalities=None, capability_auto_check=None, next_labs_token=None, local_capabilities=None, _create=False) -> dict:
        if capability_auto_check is not None and type(capability_auto_check) is not bool:
            raise ProjectError('自动能力检查设置必须为布尔值。')
        if kind not in MODEL_KINDS:
            raise ProjectError("无效的模型类别。")
        fields = model_fields(url, model_id, api_key)
        connection = connection_fields(kind, connection_type, protocol, auth_mode, proxy_mode)
        if connection['protocol'] == 'happywan_video':
            validate_happywan_connection({**fields, **connection})
        if connection['protocol'] in {'bailian_image', 'bailian_audio'}:
            bailian.validate_connection(kind, {**fields, **connection})
        with self.lock:
            models = self._read()
            existing = next((item for item in models if item["id"] == config_id), None)
            if proxy_mode is None and existing:
                connection['proxyMode'] = existing['proxyMode']
            if config_id and not existing and not _create:
                raise ProjectError("模型配置已被删除，请重新加载。", 404)
            # An old standalone SAM entry may be edited through either media
            # category without replacing its identity or credential.
            legacy_segmentation = existing and existing['kind'] == 'vision' and kind in {'image', 'video'}
            if existing and existing["kind"] != kind and not legacy_segmentation:
                raise ProjectError("不能修改模型所属类别。")
            fields['apiKey'] = connection_key(fields['url'], fields['apiKey'], connection['authMode'], existing)
            item = {'id': config_id or str(uuid4()), 'kind': kind, **fields, **connection}
            self._upload_token(item, existing, next_labs_token)
            auto_check = capability_auto_check if capability_auto_check is not None else (existing or {}).get('capabilityAutoCheck')
            if auto_check is not None:
                item['capabilityAutoCheck'] = auto_check
            item['inputModalities'] = agent_input_modalities(kind, input_modalities if input_modalities is not None else (existing or {}).get('inputModalities'))
            item['videoAdapter'] = video_adapter if video_adapter is not None else (existing or {}).get('videoAdapter', 'auto')
            raw = video_capabilities if capabilities_supplied or video_capabilities is not None else (existing or {}).get('videoCapabilities')
            if existing and 'storage' in existing:
                item['storage'] = existing['storage']
            caps = _deployment_capabilities(existing, item, raw)
            item['videoCapabilities'] = check_video_config(kind, connection['protocol'], item['videoAdapter'], caps, item['modelId'])
            local = local_capabilities if local_capabilities is not None else (existing or {}).get('localCapabilities')
            if local is not None:
                if not isinstance(local, (list, tuple)) or not all(isinstance(value, str) for value in local):
                    raise ProjectError('本地模型能力配置无效。', 409, code='local_h3_capabilities')
                item['localCapabilities'] = list(dict.fromkeys(local))
            _validate_model(item)
            if existing:
                models[models.index(existing)] = item
            else:
                models.append(item)
            if existing and 'providerId' in existing:
                item['providerId'] = existing['providerId']
                for peer in models:
                    if peer is not item and peer.get('providerId') == item['providerId']:
                        updated = {**peer, **{key: item[key] for key in ('url', 'apiKey', 'connectionType', 'authMode', 'proxyMode')}}
                        updated['videoCapabilities'] = _deployment_capabilities(peer, updated, peer['videoCapabilities'])
                        peer.update(updated)
                        if 'storage' in item:
                            peer['storage'] = item['storage']
                        if auto_check is not None:
                            peer['capabilityAutoCheck'] = auto_check
            self._write(models)
            return self._public(item)

    def storage(self, config_id: str) -> dict:
        with self.lock:
            item = next((item for item in self._read() if item["id"] == config_id), None)
            if item is None:
                raise ProjectError("模型配置已被删除，请重新加载。", 404)
            values = item.get("storage") or {}
            return {'bucket': values.get('bucket'), 'region': values.get('region'),
                    'configured': set(values) == set(STORAGE_KEYS)}

    def save_storage(self, config_id: str, storage: dict) -> dict:
        with self.lock:
            models = self._read()
            existing = next((item for item in models if item["id"] == config_id), None)
            if existing is None:
                raise ProjectError("模型配置已被删除，请重新加载。", 404)
            values = storage_settings(storage, existing=existing.get('storage'))
            provider = existing.get('providerId')
            for item in models:
                if item is existing or (provider and item.get('providerId') == provider):
                    item['storage'] = dict(values)
            self._write(models)
            return {'bucket': values['bucket'], 'region': values['region'], 'configured': True}

    def delete(self, config_id: str) -> None:
        with self.lock:
            models = self._read()
            remaining = [item for item in models if item["id"] != config_id]
            if len(remaining) == len(models):
                raise ProjectError("模型配置已被删除，请重新加载。", 404)
            self._write(remaining)

    def adopt_legacy(self, path: Path) -> None:
        with self.lock:
            if not self.path.exists() and not self.path.is_symlink():
                self._write(self._read_path(path))
                return
            models = self._read()
            ids = {item['id'] for item in models}
            providers = {item['providerId'] for item in models if 'providerId' in item}
            additions = [item for item in self._read_path(path) if item['id'] not in ids]
            for item in additions:
                if item.get('providerId') in providers:
                    item['providerId'] = str(uuid5(NAMESPACE_URL, f'opendirector:legacy-service:{item["providerId"]}'))
            if additions:
                self._write(models + additions)

    def _write(self, models: list[dict], requests: dict | None = None) -> None:
        services = {}
        stored = []
        for model in models:
            item = dict(model)
            if 'providerId' in item:
                keys = ('url', 'apiKey', 'connectionType', 'authMode') + (('storage',) if 'storage' in item else ())
                services[item['providerId']] = {key: item.pop(key) for key in keys}
                if 'capabilityAutoCheck' in item:
                    services[item['providerId']]['capabilityAutoCheck'] = item.pop('capabilityAutoCheck')
            stored.append(item)
        if requests is None and self.path.exists() and not self.path.is_symlink():
            existing = read_json(self.path).get('connectionRequests', {})
            if isinstance(existing, dict):
                requests = existing
        value = {'version': 1, 'models': stored, 'services': services}
        if requests:
            value['connectionRequests'] = requests
        write_json(self.path, value)

    def _apply_many(self, models: list[dict], kind: str, url: str, model_ids: list[str], api_key: str,
                    config_id: str | None = None, *, connection_type='api', protocol=None,
                    auth_mode=None, proxy_mode=None, video_adapter=None, video_capabilities=None,
                    input_modalities=None, model_options=None, capabilities_supplied=False,
                    capability_auto_check=None, provider_id=None, storage=None, next_labs_token=None,
                    append_only=False) -> tuple[list[dict], list[dict]]:
        if capability_auto_check is not None and type(capability_auto_check) is not bool:
            raise ProjectError('自动能力检查设置必须为布尔值。')
        if kind not in MODEL_KINDS or not 1 <= len(model_ids) <= 200:
            raise ProjectError('请选择 1—200 个模型。')
        if len(model_ids) > 1 and isinstance(video_capabilities, dict) and video_capabilities.get('timelineGuides'):
            raise ProjectError('请为单个 FastH3 模型配置导帧能力。', 422, code='h3_timeline_guides_single_model')
        model_options = model_options or {}
        if set(model_options) - set(model_ids):
            raise ProjectError('模型能力配置必须属于本次选择的模型。')
        connection = connection_fields(kind, connection_type, protocol, auth_mode, proxy_mode)
        fields = [model_fields(url, model_id, api_key) for model_id in model_ids]
        if connection['protocol'] == 'happywan_video':
            for field in fields:
                validate_happywan_connection({**field, **connection})
        if connection['protocol'] in {'bailian_image', 'bailian_audio'}:
            for field in fields:
                bailian.validate_connection(kind, {**field, **connection})
        if len({item['modelId'] for item in fields}) != len(fields):
            raise ProjectError('模型列表不能重复。')
        existing = next((item for item in models if item['id'] == config_id), None)
        if proxy_mode is None and existing:
            connection['proxyMode'] = existing['proxyMode']
        if config_id and not existing:
            raise ProjectError('模型配置已被删除，请重新加载。', 404)
        legacy_segmentation = existing and existing['kind'] == 'vision' and kind in {'image', 'video'}
        if existing and existing['kind'] != kind and not legacy_segmentation:
            raise ProjectError('不能修改模型所属类别。')
        key = connection_key(fields[0]['url'], fields[0]['apiKey'], connection['authMode'], existing)
        if append_only:
            identity = {'kind': kind, 'url': fields[0]['url'], 'apiKey': key, **connection}
            if not existing:
                requested = {field['modelId'] for field in fields}
                existing = next((item for item in models if item['modelId'] in requested and
                                 all(item.get(k) == v for k, v in identity.items())), None)
            if existing:
                if any(existing.get(k) != v for k, v in identity.items()):
                    raise ProjectError('此操作只能添加模型，请在设置中修改服务连接。', 409, code='model_append_conflict')
                capability_auto_check = existing.get('capabilityAutoCheck')
                storage = None
        provider_id = provider_id or (existing.get('providerId', existing['id']) if existing else str(uuid4()))
        auto_check = capability_auto_check if capability_auto_check is not None else (existing or {}).get('capabilityAutoCheck')
        previous = [item for item in models
                    if (item.get('providerId') == provider_id and (item['kind'] == kind or (legacy_segmentation and item['id'] == config_id)))
                    or item['id'] == config_id]
        # Storage belongs to the provider account, so rebuilding the model
        # rows must carry it forward. A partial update (the UI never reads
        # the keys back) merges into the stored account in this same write.
        inherited_storage = next(
            (item['storage'] for item in models
             if (item.get('providerId') == provider_id or item['id'] == config_id) and item.get('storage')),
            None,
        )
        storage_values = storage_settings(storage, existing=inherited_storage) if storage is not None else inherited_storage
        peers = {item['modelId']: item for item in previous}
        saved = []
        for field in fields:
            old = peers.get(field['modelId'])
            if append_only and old:
                saved.append(old)
                continue
            if not append_only and old is None and len(previous) == 1 and len(fields) == 1:
                old = existing
            item = {'id': old['id'] if old else str(uuid4()), 'kind': kind, **field, **connection,
                    'apiKey': key, 'providerId': provider_id, 'videoAdapter': video_adapter or 'auto'}
            self._upload_token(item, old or existing, next_labs_token)
            if auto_check is not None:
                item['capabilityAutoCheck'] = auto_check
            if storage_values is not None:
                item['storage'] = dict(storage_values)
            options = model_options.get(field['modelId'], {})
            item['videoAdapter'] = options.get('videoAdapter') or video_adapter or (old or {}).get('videoAdapter', 'auto')
            modalities = options.get('inputModalities', input_modalities if input_modalities is not None else (old or {}).get('inputModalities'))
            item['inputModalities'] = agent_input_modalities(kind, modalities)
            caps = options.get('videoCapabilities', video_capabilities if capabilities_supplied or video_capabilities is not None else (old or {}).get('videoCapabilities'))
            caps = _deployment_capabilities(old, item, caps)
            item['videoCapabilities'] = check_video_config(kind, connection['protocol'], item['videoAdapter'], caps, item['modelId'])
            _validate_model(item)
            saved.append(item)
        if append_only:
            additions = [item for item in saved if item['modelId'] not in peers]
            if additions:
                if existing:
                    existing['providerId'] = provider_id
                return models + additions, [self._public(item) for item in saved]
            return models, [self._public(item) for item in saved]
        remaining = [item for item in models if item not in previous]
        for item in remaining:
            if item.get('providerId') == provider_id:
                item.update(url=fields[0]['url'], apiKey=key, connectionType=connection['connectionType'], authMode=connection['authMode'], proxyMode=connection['proxyMode'])
                if auto_check is not None:
                    item['capabilityAutoCheck'] = auto_check
                if storage_values is not None:
                    item['storage'] = dict(storage_values)
        return remaining + saved, [self._public(item) for item in saved]

    def save_many(self, kind: str, url: str, model_ids: list[str], api_key: str,
                  config_id: str | None = None, *, connection_type='api', protocol=None,
                  auth_mode=None, proxy_mode=None, video_adapter=None, video_capabilities=None,
                  input_modalities=None, model_options=None, capabilities_supplied=False,
                  capability_auto_check=None, provider_id=None, storage=None, next_labs_token=None,
                  append_only=False) -> list[dict]:
        with self.lock:
            models = self._read()
            updated, saved = self._apply_many(
                models, kind, url, model_ids, api_key, config_id,
                connection_type=connection_type, protocol=protocol, auth_mode=auth_mode,
                proxy_mode=proxy_mode, video_adapter=video_adapter,
                video_capabilities=video_capabilities, input_modalities=input_modalities,
                model_options=model_options, capabilities_supplied=capabilities_supplied,
                capability_auto_check=capability_auto_check, provider_id=provider_id,
                storage=storage, next_labs_token=next_labs_token, append_only=append_only)
            if updated is not models:
                self._write(updated)
            return saved

    def save_connection(self, url: str, api_key: str, entries: list[dict], *, connection_type='api', auth_mode=None,
                         proxy_mode=None, capability_auto_check=None, provider_id=None, request_id=None,
                         previous_request_id=None) -> dict:
        if not 1 <= len(entries) <= len(MODEL_KINDS):
            raise ProjectError('请选择 1—5 个模态。')
        if len({entry['kind'] for entry in entries}) != len(entries):
            raise ProjectError('同一连接中每个模态只能出现一次。')
        if capability_auto_check is not None and type(capability_auto_check) is not bool:
            raise ProjectError('自动能力检查设置必须为布尔值。')
        fields = model_fields(url, 'connection', api_key)
        url, api_key = fields['url'], fields['apiKey']
        auth_mode = auth_mode or ('none' if connection_type == 'self_hosted' else 'bearer')
        proxy_mode = 'system' if proxy_mode is None else proxy_mode
        fingerprint = hashlib.pbkdf2_hmac(
            'sha256', json.dumps({
                'url': url, 'apiKey': api_key, 'entries': entries, 'connectionType': connection_type,
                'authMode': auth_mode, 'proxyMode': proxy_mode, 'capabilityAutoCheck': capability_auto_check,
                'providerId': str(provider_id) if provider_id else None,
                'previousRequestId': str(previous_request_id) if previous_request_id else None,
            }, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode(),
            b'opendirector:connection-request:v1', 100_000).hex()
        with self.lock:
            models, requests = self._read_store()
            if request_id:
                recorded = requests.get(str(request_id))
                if recorded is not None:
                    if recorded.get('fingerprint') != fingerprint:
                        raise ProjectError('这次提交的内容已更改，请重新保存。', 409, code='connection_request_conflict')
                    return recorded['receipt']
            reused = next((item for item in models if provider_id and item.get('providerId') == str(provider_id)), None)
            if provider_id and reused is None:
                raise ProjectError('连接已被删除，请重新加载。', 404)
            previous = requests.get(str(previous_request_id)) if previous_request_id else None
            prior_provider = (previous or {}).get('receipt', {}).get('providerId')
            replace_provider = None
            if provider_id:
                shared = str(provider_id)
                if previous_request_id and prior_provider == shared:
                    replace_provider = shared
            elif prior_provider and previous.get('url') == url and any(
                    item.get('providerId') == prior_provider for item in models):
                shared = prior_provider
                replace_provider = shared
            elif request_id:
                shared = str(uuid5(NAMESPACE_URL, f'opendirector:connection-save:{request_id}'))
            else:
                shared = str(uuid4())
            saved, rejected = [], []
            for entry in entries:
                try:
                    models, entry_saved = self._apply_many(
                        models, entry['kind'], url, entry['modelIds'], api_key, provider_id=shared,
                        connection_type=connection_type, protocol=entry.get('protocol'),
                        auth_mode=auth_mode, proxy_mode=proxy_mode,
                        model_options=entry.get('modelOptions'),
                        capability_auto_check=capability_auto_check)
                    saved.extend(entry_saved)
                except ProjectError as error:
                    rejected.append({'kind': entry['kind'], 'code': getattr(error, 'code', None) or 'connection_entry_invalid',
                                     'message': str(error)})
            if not saved:
                raise ProjectError('这个连接没有保存任何模型。', 400, code='connection_entries_rejected')
            if replace_provider:
                submitted_kinds = {entry['kind'] for entry in entries}
                models = [item for item in models if item.get('providerId') != replace_provider
                          or item['kind'] in submitted_kinds]
            peers = [item for item in models if item.get('providerId') == shared]
            receipt = {'providerId': shared, 'saved': saved, 'rejected': rejected, 'kinds': sorted({item['kind'] for item in peers})}
            if request_id:
                requests[str(request_id)] = {'fingerprint': fingerprint, 'url': url, 'receipt': receipt}
            self._write(models, requests if request_id else None)
        return receipt

    def delete_service(self, config_id: str) -> None:
        with self.lock:
            models = self._read()
            existing = next((item for item in models if item['id'] == config_id), None)
            if existing is None:
                raise ProjectError('服务配置已被删除，请重新加载。', 404)
            provider_id = existing.get('providerId')
            remaining = [item for item in models if item['id'] != config_id
                         and not (provider_id and item.get('providerId') == provider_id and item['kind'] == existing['kind'])]
            self._write(remaining)
