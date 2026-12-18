"""Resolve the inference account's model cache before isolating worker environments."""
import os
from pathlib import Path


def huggingface_paths() -> tuple[Path, Path]:
    cache_home = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache')
    home = Path(os.environ.get('HF_HOME') or cache_home / 'huggingface').expanduser().absolute()
    hub = Path(os.environ.get('HF_HUB_CACHE') or home / 'hub').expanduser().absolute()
    return home, hub
