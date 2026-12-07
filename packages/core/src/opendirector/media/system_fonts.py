from __future__ import annotations

import ctypes
from functools import lru_cache
import platform
import subprocess
from typing import Literal

FontCategory = Literal["cjk", "serif", "sans", "mono", "display"]

_CJK_HINTS = (
    "pingfang",
    "songti",
    "kaiti",
    "heiti",
    "yuanti",
    "hiragino",
    "stsong",
    "stkaiti",
    "stheiti",
    "stfangsong",
    "baoli",
    "wawati",
    "xingkai",
    "hannotate",
    "hanzi",
    "lisu",
    "lanting",
    "weibei",
    "yahei",
    "simsun",
    "simhei",
    "fangsong",
    "source han",
    "noto sans cjk",
    "noto serif cjk",
    "noto sans sc",
    "noto serif sc",
    "sarasa",
    "lxgw",
    "alibaba",
    "harmonyos",
    "mi sans",
    "apple sd",
    "yu gothic",
    "yu mincho",
    "meiryo",
    "malgun",
)
_MONO_HINTS = ("mono", "code", "menlo", "monaco", "courier", "consolas", "andale", "inconsolata", "hack", "fira")
_SERIF_HINTS = (
    "serif",
    "georgia",
    "didot",
    "baskerville",
    "bodoni",
    "palatino",
    "times",
    "garamond",
    "caslon",
    "hoefler",
    "cochin",
    "charter",
    "iowan",
    "athelas",
    "cambria",
    "bookman",
    "rockwell",
    "american typewriter",
    "new york",
    "superclarendon",
)
_DISPLAY_HINTS = (
    "roundhand",
    "chancery",
    "zapfino",
    "script",
    "brush",
    "hand",
    "chalk",
    "marker",
    "copperplate",
    "impact",
    "papyrus",
    "phosphate",
    "signpainter",
    "savoye",
    "herculanum",
    "bradley",
    "noteworthy",
    "trattatello",
    "luminari",
    "party",
    "academy engraved",
)

_PRIORITY_ORDER = [
    "PingFang SC",
    "Songti SC",
    "Kaiti SC",
    "Heiti SC",
    "Hiragino Sans GB",
    "Yuanti SC",
    "Xingkai SC",
    "Microsoft YaHei",
    "SimSun",
    "KaiTi",
    "Noto Sans SC",
    "Noto Serif SC",
    "Georgia",
    "Didot",
    "Baskerville",
    "Bodoni 72",
    "Palatino",
    "Times New Roman",
    "Hoefler Text",
    "Snell Roundhand",
    "Apple Chancery",
    "Zapfino",
    "Savoye LET",
    "Futura",
    "Avenir Next",
    "Helvetica Neue",
    "Optima",
    "Gill Sans",
    "SF Pro Display",
    "Inter",
    "Copperplate",
    "Impact",
    "Menlo",
    "Monaco",
    "Courier New",
]
_PRIORITY_INDEX = {name.lower(): idx for idx, name in enumerate(_PRIORITY_ORDER)}


def _classify_font(family: str) -> FontCategory:
    low = family.lower()
    if any(k in low for k in _CJK_HINTS) or any("\u4e00" <= ch <= "\u9fff" for ch in family):
        return "cjk"
    if any(k in low for k in _MONO_HINTS):
        return "mono"
    if any(k in low for k in _DISPLAY_HINTS):
        return "display"
    if any(k in low for k in _SERIF_HINTS):
        return "serif"
    return "sans"


def _enumerate_macos_coretext() -> list[str]:
    ct = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreText.framework/CoreText")
    cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    ct.CTFontManagerCopyAvailableFontFamilyNames.restype = ctypes.c_void_p
    cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
    cf.CFArrayGetCount.restype = ctypes.c_long
    cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
    cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
    cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFStringGetCString.restype = ctypes.c_bool
    cf.CFRelease.argtypes = [ctypes.c_void_p]

    arr = ct.CTFontManagerCopyAvailableFontFamilyNames()
    if not arr:
        return []
    try:
        count = cf.CFArrayGetCount(arr)
        buf = ctypes.create_string_buffer(512)
        names: list[str] = []
        for idx in range(count):
            ref = cf.CFArrayGetValueAtIndex(arr, idx)
            if ref and cf.CFStringGetCString(ref, buf, 512, 0x08000100):
                text = buf.value.decode("utf-8", errors="ignore").strip()
                if text and not text.startswith("."):
                    names.append(text)
        return names
    finally:
        cf.CFRelease(arr)


def _enumerate_fc_list() -> list[str]:
    proc = subprocess.run(
        ["fc-list", ":", "family"],
        capture_output=True,
        text=True,
        timeout=3,
        check=False,
    )
    if proc.returncode != 0:
        return []
    out: list[str] = []
    for line in proc.stdout.splitlines():
        for part in line.split(","):
            name = part.strip()
            if name and not name.startswith("."):
                out.append(name)
    return out


def _enumerate_windows_registry() -> list[str]:
    import winreg  # type: ignore[import-not-found]

    names: list[str] = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts") as key:
                idx = 0
                while True:
                    try:
                        raw_name, _, _ = winreg.EnumValue(key, idx)
                        idx += 1
                    except OSError:
                        break
                    clean = str(raw_name).split("(")[0].strip()
                    for suffix in (" Bold Italic", " Bold", " Italic", " Regular", " Light", " Medium", " Semibold"):
                        if clean.endswith(suffix):
                            clean = clean[: -len(suffix)].strip()
                    if clean and not clean.startswith("@"):
                        names.append(clean)
        except OSError:
            continue
    return names


def _is_safe_family(name: str) -> bool:
    if not name or len(name) > 120:
        return False
    return not any(ch in name for ch in ('"', "'", ";", "{", "}", "\n", "\r", "\t")) and all(ord(ch) >= 32 for ch in name)


@lru_cache(maxsize=1)
def list_local_system_fonts() -> tuple[dict[str, str], ...]:
    raw: list[str] = []
    sys_name = platform.system()
    try:
        if sys_name == "Darwin":
            raw = _enumerate_macos_coretext()
        elif sys_name == "Windows":
            raw = _enumerate_windows_registry()
        else:
            raw = _enumerate_fc_list()
    except Exception:
        raw = []

    if not raw:
        try:
            raw = _enumerate_fc_list()
        except Exception:
            raw = []

    seen: dict[str, str] = {}
    for name in raw:
        cleaned = name.strip()
        if not _is_safe_family(cleaned):
            continue
        low = cleaned.lower()
        if low not in seen:
            seen[low] = cleaned

    ordered = sorted(
        seen.values(),
        key=lambda f: (
            0 if f.lower() in _PRIORITY_INDEX else 1,
            _PRIORITY_INDEX.get(f.lower(), 9999),
            f.lower(),
        ),
    )
    return tuple({"family": fam, "category": _classify_font(fam)} for fam in ordered)
