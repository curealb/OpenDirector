from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath
import re
from typing import Any

from opendirector.installation import SOURCE_ROOT, builtin_skills, data_root

logger = logging.getLogger(__name__)

MAX_SKILL_FILE_BYTES = 65536
_FRONTMATTER_RE = re.compile(r"^---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.S)
_NAME_LINE_RE = re.compile(r"^name\s*:\s*(.+?)\s*$", re.M)
_DESC_LINE_RE = re.compile(r"^description\s*:\s*(.+?)\s*$", re.M)
_ALLOWED_EXTS = frozenset({".md", ".txt", ".json"})


def _unquote(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        return val[1:-1].strip()
    return val


def _parse_frontmatter(text: str, fallback_name: str) -> tuple[str, str]:
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return fallback_name, ""
    header = match.group(1)
    name_m = _NAME_LINE_RE.search(header)
    desc_m = _DESC_LINE_RE.search(header)
    name = _unquote(name_m.group(1)) if name_m else fallback_name
    desc = _unquote(desc_m.group(1)) if desc_m else ""
    return (name or fallback_name), desc


def motion_skills_roots() -> list[tuple[str, Path]]:
    candidates: list[tuple[str, Path]] = []
    seen: set[Path] = set()

    def add(label: str, path: Path | None) -> None:
        if path is None:
            return
        resolved = path.resolve()
        if resolved in seen:
            return
        seen.add(resolved)
        candidates.append((label, resolved))

    add("user", data_root() / ".opendirector" / "motion-skills")
    if SOURCE_ROOT is not None:
        add("workspace", SOURCE_ROOT / ".opendirector" / "motion-skills")
        add("builtin", SOURCE_ROOT / "packages" / "agent" / "motion-skills")
    else:
        add("builtin", builtin_skills().parent / "motion-skills")
    return candidates


def motion_skills_directory_hint() -> str | None:
    for source, path in motion_skills_roots():
        if source in {"user", "workspace"} and path.is_dir():
            return str(path)
    return None


def motion_skills_catalog() -> dict[str, Any]:
    payload: dict[str, Any] = {
        "skills": public_motion_skills(),
        "readCommand": "opendirector motion skill-read <name> [--file <relative-path>]",
    }
    override_dir = motion_skills_directory_hint()
    if override_dir is not None:
        payload["skillsDir"] = override_dir
    return payload


def _scan_skill_dir(skill_dir: Path, source: str) -> dict[str, Any] | None:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return None
    try:
        if skill_md.stat().st_size > MAX_SKILL_FILE_BYTES:
            return None
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    name, description = _parse_frontmatter(text, skill_dir.name)
    extra_files: list[str] = []
    try:
        for child in sorted(skill_dir.rglob("*")):
            if not child.is_file() or child == skill_md:
                continue
            if child.suffix.lower() not in _ALLOWED_EXTS:
                continue
            if child.stat().st_size > MAX_SKILL_FILE_BYTES:
                continue
            rel = child.relative_to(skill_dir).as_posix()
            if not rel.startswith("."):
                extra_files.append(rel)
            if len(extra_files) >= 16:
                break
    except OSError:
        pass
    return {
        "name": name,
        "description": description,
        "source": source,
        "dirPath": str(skill_dir.resolve()),
        "filePath": str(skill_md.resolve()),
        "files": extra_files,
    }


def discover_motion_skills() -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for source, root in motion_skills_roots():
        if not root.is_dir():
            continue
        try:
            subdirs = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            continue
        for sub in subdirs:
            item = _scan_skill_dir(sub, source)
            if item and item["name"] not in seen_names:
                seen_names.add(item["name"])
                found.append(item)

    return found


def public_motion_skills() -> list[dict[str, Any]]:
    return [
        {
            "name": item["name"],
            "description": item["description"],
            "source": item["source"],
            "files": item["files"],
        }
        for item in discover_motion_skills()
    ]


def read_motion_skill(name: str, relative_file: str | None = None) -> dict[str, Any]:
    target_name = (name or "").strip()
    if not target_name:
        return {"ok": False, "error": "Skill name is required."}

    catalog = discover_motion_skills()
    matched = next((item for item in catalog if item["name"] == target_name), None)
    if matched is None:
        matched = next((item for item in catalog if item["name"].lower() == target_name.lower()), None)
    if matched is None:
        available = [item["name"] for item in catalog]
        return {
            "ok": False,
            "error": f"Skill '{target_name}' not found. Available skills: {', '.join(available) or 'none'}.",
        }

    skill_dir = Path(matched["dirPath"]).resolve()
    rel = (relative_file or "SKILL.md").strip().replace("\\", "/")
    if not rel:
        rel = "SKILL.md"
    if "\x00" in rel or PurePosixPath(rel).is_absolute() or ".." in PurePosixPath(rel).parts or ":" in rel:
        return {"ok": False, "error": "Invalid skill file path (use a relative path inside the skill directory)."}
    target_path = (skill_dir / rel).resolve()
    if not target_path.is_relative_to(skill_dir):
        return {"ok": False, "error": "Invalid skill file path (outside skill directory)."}
    if not target_path.is_file():
        return {
            "ok": False,
            "error": f"File '{rel}' not found in skill '{matched['name']}'. Available files: {', '.join(['SKILL.md', *matched['files']])}.",
        }
    if target_path.suffix.lower() not in _ALLOWED_EXTS:
        return {"ok": False, "error": f"Unsupported file extension '{target_path.suffix}'."}
    try:
        size = target_path.stat().st_size
        if size > MAX_SKILL_FILE_BYTES:
            return {"ok": False, "error": f"Skill file '{rel}' exceeds {MAX_SKILL_FILE_BYTES} bytes."}
        with target_path.open("rb") as stream:
            raw = stream.read(MAX_SKILL_FILE_BYTES + 1)
        if len(raw) > MAX_SKILL_FILE_BYTES:
            return {"ok": False, "error": f"Skill file '{rel}' exceeds {MAX_SKILL_FILE_BYTES} bytes."}
        content = raw.decode("utf-8-sig", errors="replace")
    except OSError as exc:
        logger.warning("motion_skills.read_failed: %s", exc)
        return {"ok": False, "error": "Failed to read skill file."}

    return {
        "ok": True,
        "name": matched["name"],
        "source": matched["source"],
        "file": target_path.relative_to(skill_dir).as_posix(),
        "files": matched["files"],
        "content": content,
    }


def get_motion_skill_or_raise(name: str, relative_file: str | None = None) -> dict[str, Any]:
    from opendirector.domain.projects import ProjectError
    from opendirector.domain.creation.contract_messages import contract_text

    result = read_motion_skill(name, relative_file)
    if result.get("ok"):
        return result
    detail = str(result.get("error") or "Motion skill read failed.")
    code = "motion_skill_not_found" if "not found" in detail.lower() else "motion_skill_invalid"
    raise ProjectError(contract_text(code, name=name, file=relative_file or "SKILL.md"),
                       404 if code == "motion_skill_not_found" else 422, code=code)
