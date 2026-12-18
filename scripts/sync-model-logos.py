"""Refresh bundled Hugging Face publisher avatars when the local catalog changes."""
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "packages/core/src/opendirector/domain/local-model-recipes.json"
OUTPUT = ROOT / "apps/web/src/assets/huggingface"


def sync(owner: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", owner):
        raise ValueError(f"Invalid publisher: {owner}")
    with urlopen(f"https://huggingface.co/api/organizations/{owner}/overview", timeout=20) as response:
        url = json.load(response)["avatarUrl"]
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "cdn-avatars.huggingface.co":
        raise ValueError("Unexpected avatar origin")
    with urlopen(url, timeout=20) as response:
        image = response.read(512 * 1024 + 1)
    if len(image) > 512 * 1024 or image[:4] != b"RIFF" or image[8:12] != b"WEBP":
        raise ValueError("Expected a WebP avatar up to 512 KiB")
    (OUTPUT / f"{owner.lower()}.webp").write_bytes(image)
    print(owner, url)


if __name__ == "__main__":
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    owners = {model["modelId"].split("/")[0] for model in catalog["models"]
              if re.fullmatch(r"[\w-]+/[\w.-]+", model["modelId"], re.ASCII)}
    aliases = ROOT / "apps/web/src/features/providers/modelRepositories.json"
    owners.update(repo.split("/")[0] for repo in json.loads(aliases.read_text(encoding='utf-8')).values())
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for owner in sorted(owners):
        sync(owner)
