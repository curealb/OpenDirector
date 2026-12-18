from __future__ import annotations

from collections.abc import Iterator
import logging
from pathlib import Path, PurePosixPath
import re
from stat import S_ISDIR, S_ISREG
from typing import Any

from opendirector.domain.creation.contract_messages import contract_text
from opendirector.domain.projects import ProjectError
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
    try:
        if not S_ISDIR(skill_dir.stat().st_mode):
            return None
        manifest = skill_md.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not S_ISREG(manifest.st_mode) or manifest.st_size > MAX_SKILL_FILE_BYTES:
        return None
    text = skill_md.read_text(encoding="utf-8", errors="replace")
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


def _iter_motion_skills(roots: list[tuple[str, Path]]) -> Iterator[tuple[str, dict[str, Any] | OSError]]:
    seen_names: set[str] = set()
    for source, root in roots:
        try:
            if not S_ISDIR(root.stat().st_mode):
                continue
            entries = sorted(p for p in root.iterdir() if not p.name.startswith("."))
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            yield source, exc
            continue
        for entry in entries:
            try:
                item = _scan_skill_dir(entry, source)
            except OSError as exc:
                yield source, exc
                continue
            if item and item["name"] not in seen_names:
                seen_names.add(item["name"])
                yield source, item


def discover_motion_skills() -> list[dict[str, Any]]:
    return [item for _, item in _iter_motion_skills(motion_skills_roots()) if not isinstance(item, OSError)]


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


class MotionSkillInputError(ProjectError):
    pass


def _read_motion_skill(name: str, relative_file: str | None, *, raise_errors: bool) -> dict[str, Any]:
    def reject(detail: str, error_type: type[ProjectError] = MotionSkillInputError) -> dict[str, Any]:
        if not raise_errors:
            return {"ok": False, "error": detail}
        code = "motion_skill_not_found" if "not found" in detail.lower() else "motion_skill_invalid"
        raise error_type(contract_text(code, name=name, file=relative_file or "SKILL.md"),
                         404 if code == "motion_skill_not_found" else 422, code=code)

    def read_failed(exc: OSError) -> dict[str, Any]:
        logger.warning("motion_skills.read_failed: %s", exc)
        return reject("Failed to read skill file.", ProjectError)

    target_name = (name or "").strip()
    if not target_name:
        return reject("Skill name is required.")
    try:
        roots = motion_skills_roots()
    except OSError as exc:
        return read_failed(exc)

    matched = None
    available: list[str] = []
    first_failure: tuple[str, OSError] | None = None
    for source, item in _iter_motion_skills(roots):
        if isinstance(item, OSError):
            if first_failure is None:
                first_failure = source, item
            continue
        if item["name"] == target_name:
            if first_failure is not None and first_failure[0] != source:
                return read_failed(first_failure[1])
            matched = item
            break
        available.append(item["name"])
        if matched is None and item["name"].lower() == target_name.lower():
            matched = item
    else:
        if first_failure is not None:
            return read_failed(first_failure[1])
    if matched is None:
        return reject(f"Skill '{target_name}' not found. Available skills: {', '.join(available) or 'none'}.")

    skill_dir = Path(matched["dirPath"])
    rel = (relative_file or "SKILL.md").strip().replace("\\", "/")
    if not rel:
        rel = "SKILL.md"
    if "\x00" in rel or PurePosixPath(rel).is_absolute() or ".." in PurePosixPath(rel).parts or ":" in rel:
        return reject("Invalid skill file path (use a relative path inside the skill directory).")
    try:
        target_path = (skill_dir / rel).resolve()
        if not target_path.is_relative_to(skill_dir):
            return reject("Invalid skill file path (outside skill directory).")
        try:
            info = target_path.stat()
        except (FileNotFoundError, NotADirectoryError):
            info = None
        if info is None or not S_ISREG(info.st_mode):
            return reject(f"File '{rel}' not found in skill '{matched['name']}'. Available files: {', '.join(['SKILL.md', *matched['files']])}.")
        if target_path.suffix.lower() not in _ALLOWED_EXTS:
            return reject(f"Unsupported file extension '{target_path.suffix}'.")
        if info.st_size > MAX_SKILL_FILE_BYTES:
            return reject(f"Skill file '{rel}' exceeds {MAX_SKILL_FILE_BYTES} bytes.")
        with target_path.open("rb") as stream:
            raw = stream.read(MAX_SKILL_FILE_BYTES + 1)
        if len(raw) > MAX_SKILL_FILE_BYTES:
            return reject(f"Skill file '{rel}' exceeds {MAX_SKILL_FILE_BYTES} bytes.")
        content = raw.decode("utf-8-sig", errors="replace")
    except OSError as exc:
        return read_failed(exc)

    return {
        "ok": True,
        "name": matched["name"],
        "source": matched["source"],
        "file": target_path.relative_to(skill_dir).as_posix(),
        "files": matched["files"],
        "content": content,
    }


def read_motion_skill(name: str, relative_file: str | None = None) -> dict[str, Any]:
    return _read_motion_skill(name, relative_file, raise_errors=False)


def get_motion_skill_or_raise(name: str, relative_file: str | None = None) -> dict[str, Any]:
    return _read_motion_skill(name, relative_file, raise_errors=True)
