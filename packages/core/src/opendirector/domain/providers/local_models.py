from importlib.resources import files
import json

from pydantic import BaseModel

from opendirector.domain.projects import ProjectError


class CachedWeight(BaseModel):
    modelId: str
    revision: str
    path: str
    bytes: int
    complete: bool
    recipeIds: list[str]
    inUse: bool
    cleanupAvailable: bool


BUSY = frozenset({'preparing', 'downloading', 'starting', 'stopping'})
ERRORS = {
    'local_weights_busy': ('请先移除引用此权重的部署。', 'Remove deployments using these weights first.'),
    'local_weights_changed': ('缓存已变更或无法安全清理，请刷新后检查。', 'The cache changed or cannot be safely cleaned. Refresh and check it.'),
    'local_model_platform': ('本地部署目前需要 macOS 15 及以上的 Apple Silicon Mac 和 Python 3.12。', 'Local deployment currently requires macOS 15 or later on an Apple Silicon Mac and Python 3.12.'),
    'local_model_recipe': ('请选择目录中的本地模型。', 'Choose a local model from the catalog.'),
    'local_model_busy': ('此本地模型正在执行任务，请等待任务完成后再停止。', 'This local model is working. Wait for its requests to finish before stopping it.'),
    'local_model_disk': ('磁盘空间不足，请释放空间后重试。', 'There is not enough disk space. Free space and retry.'),
    'local_model_runtime': ('推理环境准备失败，请查看本地模型日志后重试。', 'The inference environment could not be prepared. Check the local model log and retry.'),
    'local_model_download': ('模型下载未完成，可以重试并继续已有下载。', 'The model download did not finish. Retry to resume the existing download.'),
    'local_model_start': ('模型服务未能就绪，请查看本地模型日志。', 'The model service did not become ready. Check the local model log.'),
    'local_model_stopped': ('本地模型尚未运行，请先在设置中启动。', 'The local model is not running. Start it in Settings first.'),
    'local_model_auth': ('本地模型连接凭证无效，请重新读取模型配置。', 'Local model credentials are invalid. Reload the model configuration.'),
    'local_model_managed': ('请在“本地模型”页面管理这个服务。', 'Manage this service on the Local models page.'),
    'local_model_locked': ('另一个 OpenDirector 实例正在管理本地模型。', 'Another OpenDirector instance is managing local models.'),
    'local_model_state': ('本地模型安装记录无法读取，原文件未覆盖。', 'Local model installation records could not be read. The original file was kept.'),
}


def local_error(code, status=409):
    return ProjectError(ERRORS[code][0], status, code=code)


def load_catalog():
    value = json.loads(files('opendirector.domain').joinpath('local-model-recipes.json').read_text())
    assert value['version'] == 1
    assert len({item['id'] for item in value['models']}) == len(value['models'])
    return value
