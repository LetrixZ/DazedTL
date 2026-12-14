"""Engine detection, copy-only driver installation, and external-save helpers.

Bridges ``visual_qa`` and ``screen_proof`` to the copy-only Godot 4, Unity
Mono and Unity IL2CPP drivers in ``tools/Screen Proof/``. Never modifies the
user's real game.
"""

from __future__ import annotations

import importlib.util
import os
import struct
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from dazedtl import system
from dazedtl.game_launch._saves import validate_registry_key, validate_save_path

from . import screen_proof

_SKILLS_TOOLS = (
    Path(__file__).resolve().parents[1]
    / "engine"
    / "data"
    / "skills"
    / "game-translation"
    / "tools"
)
_GODOT_PROOF = _SKILLS_TOOLS / "Screen Proof" / "Godot" / "proof.py"
_UNITY_PROOF = _SKILLS_TOOLS / "Screen Proof" / "Unity" / "proof.py"


def _load_tool(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load driver tool: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_UNITY_PROOF_MOD = None


def _unity_proof_module():
    """Load (once) the Unity Screen Proof tool, which owns Unity detection."""
    global _UNITY_PROOF_MOD
    if _UNITY_PROOF_MOD is None:
        _UNITY_PROOF_MOD = _load_tool("_dtl_sp_unity_proof", _UNITY_PROOF)
    return _UNITY_PROOF_MOD


def _godot_major_from_header(path: Path) -> int | None:
    try:
        size = path.stat().st_size
        if size < 0x60:
            return None
        with system.open_read(path) as handle:
            head = handle.read(0x20)
            if head[:4] == b"GDPC":
                return struct.unpack_from("<I", head, 0x08)[0]
            if size >= 12:
                handle.seek(size - 12)
                pck_size = struct.unpack("<Q", handle.read(8))[0]
                if handle.read(4) == b"GDPC" and 0 < pck_size <= size - 12:
                    handle.seek(size - 12 - pck_size)
                    emb = handle.read(0x20)
                    if emb[:4] == b"GDPC":
                        return struct.unpack_from("<I", emb, 0x08)[0]
    except OSError, struct.error:
        return None
    return None


def is_il2cpp_unity(root: str | Path) -> bool:
    """Whether *root* is a Unity IL2CPP build: its `GameAssembly` stands
    where a Mono game keeps its managed assemblies."""
    base = Path(root)
    return (base / "GameAssembly.dll").is_file() or (base / "GameAssembly.so").is_file()


def il2cpp_probe_reason(root: str | Path) -> str | None:
    """Why the pinned IL2CPP copy-only probe cannot drive *root*, or None.

    The one support rule (x64 build, proven metadata range) lives in the
    Unity proof tool's ``il2cpp_support_reason``; detection here and install
    there both read it, so they can never disagree.
    """
    try:
        return _unity_proof_module().il2cpp_support_reason(Path(root))
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        return f"could not check IL2CPP probe support: {exc}"


def detect_copy_engine(root: str | Path, program_rel: str = "") -> str | None:
    """Detect whether *root* is a supported copy-only probe engine."""
    base = Path(root)
    if not base.is_dir():
        return None

    # Unity IL2CPP (GameAssembly): supported only within the pinned probe's
    # proven range (x64, metadata up to the proven maximum).
    if is_il2cpp_unity(base):
        return "unity-il2cpp" if il2cpp_probe_reason(base) is None else None
    if list(base.glob("*_Data/Managed/Assembly-CSharp.dll")):
        return "unity-mono"

    # Godot 4: sibling <exe>.pck, single top-level .pck, or embedded GDPC footer.
    candidates: list[Path] = []
    if program_rel:
        prog = base / program_rel
        pck = prog.with_suffix(".pck")
        if pck.is_file():
            candidates.append(pck)
        if prog.is_file():
            candidates.append(prog)
    candidates.extend(sorted(base.glob("*.pck")))
    for cand in candidates:
        if _godot_major_from_header(cand) == 4:
            return "godot"
    return None


def detect_save_targets(
    root: str | Path, engine: str, program_rel: str = ""
) -> dict[str, Any]:
    """Inspect *root* metadata to determine external save paths and registry keys."""
    base = Path(root)
    if engine == "godot":
        mod = _load_tool("_dtl_sp_godot_proof", _GODOT_PROOF)
        return mod.detect_saves(base, exe_rel=program_rel or None)
    if engine in ("unity-mono", "unity-il2cpp"):
        return _unity_proof_module().detect_saves(base)
    return {"engine": engine, "paths": [], "registry": [], "statement": ""}


def install_copy_driver(
    copy_root: str | Path,
    program_rel: str = "",
    *,
    engine: str | None = None,
    hook_method: str | None = None,
) -> dict[str, Any]:
    """Install the copy-only Visual QA probe into *copy_root*; never raises."""
    copy_path = Path(copy_root)
    detected = engine or detect_copy_engine(copy_path, program_rel)
    if detected not in ("godot", "unity-mono", "unity-il2cpp"):
        return {
            "engine": detected,
            "installed": False,
            "why": f"Unsupported or unknown engine for copy-only driver: {detected!r}.",
        }
    try:
        if detected == "godot":
            mod = _load_tool("_dtl_sp_godot_proof", _GODOT_PROOF)
            info = mod.install(copy_path, exe_rel=program_rel or None)
        elif detected == "unity-il2cpp":
            info = _unity_proof_module().il2cpp_install(copy_path)
        else:
            mod = _unity_proof_module()
            try:
                info = mod.bepinex_install(copy_path)
            except (OSError, ValueError, RuntimeError, ImportError) as bex:
                try:
                    info = mod.install(copy_path, hook=hook_method)
                except (OSError, ValueError, RuntimeError, ImportError) as exc:
                    return {
                        "engine": detected,
                        "installed": False,
                        "why": (
                            f"BepInEx probe failed: {bex}. "
                            f"Merged probe also failed: {exc}."
                        ),
                    }
                info = {**info, "bepinex_failed": str(bex)}
        return {"engine": detected, "installed": True, "why": "", "info": info}
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        return {"engine": detected, "installed": False, "why": str(exc)}


def _describe_path_state(raw: str | Path) -> str:
    target = validate_save_path(raw)
    if target.is_file():
        st = target.stat()
        return f"file:{st.st_size}:{st.st_mtime_ns}"
    if target.is_dir():
        count = 0
        total_bytes = 0
        max_mtime = 0
        for dirpath, dirnames, filenames in os.walk(target):
            here = Path(dirpath)
            dirnames[:] = [d for d in dirnames if not (here / d).is_symlink()]
            for fname in filenames:
                fpath = here / fname
                if fpath.is_symlink() or not fpath.is_file():
                    continue
                st = fpath.stat()
                count += 1
                total_bytes += st.st_size
                max_mtime = max(max_mtime, st.st_mtime_ns)
        return f"dir:{count}:{total_bytes}:{max_mtime}"
    return "-"


def _describe_registry_state(raw: str) -> str:
    key = validate_registry_key(raw)
    if os.name != "nt":
        return "-"
    import winreg

    subkey = key[len("HKCU\\") :]

    def _walk(sub: str) -> tuple[int, int]:
        try:
            handle = winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub, 0, winreg.KEY_READ)
        except FileNotFoundError:
            return 0, 0
        values = 0
        subkeys = 0
        with handle:
            idx = 0
            while True:
                try:
                    winreg.EnumValue(handle, idx)
                    values += 1
                    idx += 1
                except OSError:
                    break
            idx = 0
            while True:
                try:
                    child = winreg.EnumKey(handle, idx)
                    subkeys += 1
                    cv, cs = _walk(f"{sub}\\{child}")
                    values += cv
                    subkeys += cs
                    idx += 1
                except OSError:
                    break
        return values, subkeys

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ):
            pass
    except FileNotFoundError:
        return "-"
    values, subkeys = _walk(subkey)
    return f"reg:{subkeys}:{values}"


def snapshot_save_states(
    paths: Sequence[str | Path] = (),
    registry_keys: Sequence[str] = (),
) -> dict[str, str]:
    """Record deterministic pre/post state strings for declared external save places."""
    states: dict[str, str] = {}
    for raw in paths:
        states[str(validate_save_path(raw))] = _describe_path_state(raw)
    for raw in registry_keys:
        states[validate_registry_key(raw)] = _describe_registry_state(raw)
    return states


def write_saves_tsv(
    output_dir: str | Path,
    before: dict[str, str],
    after: dict[str, str],
) -> None:
    """Write ``saves.tsv`` using ``screen_proof.FILES`` and ``screen_proof.escape``."""
    cols = screen_proof.FILES["saves.tsv"]
    places = list(dict.fromkeys([*before.keys(), *after.keys()]))
    lines = ["\t".join(cols)]
    for place in places:
        row = {
            "place": place,
            "before": before.get(place, "-"),
            "after": after.get(place, "-"),
        }
        lines.append("\t".join(screen_proof.escape(row[col]) for col in cols))
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    system.write_text(out / "saves.tsv", "\n".join(lines) + "\n")
