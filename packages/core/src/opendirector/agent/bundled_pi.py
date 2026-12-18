"""Per-turn Pi catalog for the desktop host's authenticated model gateway."""
import json
from pathlib import Path


def configure(directory: Path, env: dict[str, str], *, model: str, model_url: str,
              token: str, input_modalities: list[str]) -> str:
    provider = {
        'api': 'openai-completions',
        'baseUrl': model_url,
        'apiKey': '$OPENDIRECTOR_MODEL_KEY',
        'compat': {'supportsStore': False, 'supportsReasoningEffort': False},
        'models': [{
            'id': 'configured',
            'name': model,
            'input': ['text', 'image'] if 'image' in input_modalities else ['text'],
        }],
    }
    (directory / 'models.json').write_text(
        json.dumps({'providers': {'opendirector': provider}}), encoding='utf-8')
    env.update(PI_CODING_AGENT_DIR=str(directory), PI_OFFLINE='1', OPENDIRECTOR_MODEL_KEY=token)
    return 'opendirector/configured'
