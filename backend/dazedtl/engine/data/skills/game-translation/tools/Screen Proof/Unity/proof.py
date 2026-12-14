#!/usr/bin/env python3
"""Copy-only Unity Mono screen-proof / Visual QA driver installer and save detector.

    python -I proof.py install <copy> [--dll Assembly-CSharp.dll] [--hook Type::Method]
    python -I proof.py saves <game_or_copy>

Compiles ``VisualQaProbe.cs`` against the copy's own ``Managed/*.dll`` files and
merges the probe type + entry call into the copy's ``Assembly-CSharp.dll`` via
``managed_patch.py inject-probe``. The BepInEx plugin install
(``bepinex-install``, the default) loads the same probe without touching the
game's assemblies; the merged install remains the fallback.
``il2cpp-install`` covers Unity IL2CPP builds instead: it copies the pinned
BepInEx 6 runtime and the prebuilt ``DazedTLVisualQaIl2CppProbe.dll`` (built
from ``VisualQaProbeIl2Cpp.cs``) into an isolated copy. The Mono paths refuse
IL2CPP builds; the IL2CPP path refuses Mono builds.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import secrets
import shutil
import struct
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

HERE = Path(__file__).resolve().parent
PROBE_CS = HERE / "VisualQaProbe.cs"
BEPINEX_ENTRY_CS = HERE / "BepInExProbe.cs"
BEPINEX_VERSION = "5.4.23.4"
BEPINEX_ZIP_NAME = f"BepInEx_win_x64_{BEPINEX_VERSION}.zip"
BEPINEX_URL = (
    "https://github.com/BepInEx/BepInEx/releases/download/"
    f"v{BEPINEX_VERSION}/{BEPINEX_ZIP_NAME}"
)
BEPINEX_ZIP_SHA256 = "F881201B79DA03E513BF97CDF39607FFA7F9E0D31A519B1AEECA8EB60F8309E7"
# IL2CPP: BepInEx 6 bleeding-edge pin. The 6.0.0-pre.2 release's Cpp2IL only
# reads metadata versions 23-29, so games on metadata v31+ (Unity 6000) can
# never generate interop assemblies with it; be.793 handled the versions
# spike-verified 2026-12-14 (v29, v31, v39). The gate below refuses versions
# newer than that proven range rather than promising them.
IL2CPP_PROBE_DLL = HERE / "DazedTLVisualQaIl2CppProbe.dll"
IL2CPP_PROBE_DLL_SHA256 = (
    "FCA3BEC063B917BF77E782E7E437B7F93A7CACE58DAC583F9D5F98FB46778C5A"
)
BEPINEX6_VERSION = "6.0.0-be.793+dbc82f0"
_BEPINEX6_BASE = (
    "https://builds.bepinex.dev/projects/bepinex_be/793/"
    "BepInEx-Unity.IL2CPP-{plat}-x64-6.0.0-be.793%2Bdbc82f0.zip"
)
BEPINEX6_ARTIFACTS = {
    "win": (
        "BepInEx-Unity.IL2CPP-win-x64-6.0.0-be.793.zip",
        _BEPINEX6_BASE.format(plat="win"),
        "5B63D7D0E92A2448CCD13B738FF95FF1CC1026C6D718555D4DF8E6C824953AC4",
    ),
    "linux": (
        "BepInEx-Unity.IL2CPP-linux-x64-6.0.0-be.793.zip",
        _BEPINEX6_BASE.format(plat="linux"),
        "0FCE7375836E5383B7927807679FDBEFC7BF88ED2073EF83A0F8D086CADBAFED",
    ),
}
# Highest global-metadata.dat version the pinned runtime is proven against.
IL2CPP_METADATA_MAX = 39
UNITY_PATCHER_DIR = HERE.parents[1] / "Unity Asset Patcher"
DAZEDTL_BACKEND_PARENT = HERE.parents[5]


def _load_managed_patch():
    spec = importlib.util.spec_from_file_location("_dtl_managed_patch", UNITY_PATCHER_DIR / "managed_patch.py")
    if spec is None or spec.loader is None:
        raise ImportError("Could not load managed_patch.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_dtl_managed_patch"] = mod
    spec.loader.exec_module(mod)
    return mod


def _screen_proof():
    if str(DAZEDTL_BACKEND_PARENT) not in sys.path:
        sys.path.insert(0, str(DAZEDTL_BACKEND_PARENT))
    from dazedtl.translation import screen_proof

    return screen_proof


def _ensure_mono(root: Path) -> Path:
    """Validate *root* is Unity Mono (not IL2CPP) and return its ``*_Data`` folder."""
    if (root / "GameAssembly.dll").is_file() or (root / "GameAssembly.so").is_file():
        raise ValueError("Unity IL2CPP (GameAssembly) is out of scope for copy-only managed probe injection.")
    managed = sorted(root.glob("*_Data/Managed/Assembly-CSharp.dll"))
    if not managed:
        raise FileNotFoundError(f"No *_Data/Managed/Assembly-CSharp.dll found under {root}")
    if len(managed) > 1:
        raise ValueError(f"Multiple *_Data/Managed folders found under {root}")
    return managed[0].parent.parent



    """Render ``VisualQaProbe.cs`` with column headers from ``screen_proof.FILES``."""
    sp = _screen_proof()
    labels_hdr = "\\t".join(sp.label_columns(metrics=True))
    boxes_hdr = "\\t".join(sp.FILES["boxes.tsv"])
    text = PROBE_CS.read_text(encoding="utf-8")
    return text.replace("__LABELS_HEADER__", labels_hdr).replace("__BOXES_HEADER__", boxes_hdr)


def _unity_data_dir(root: Path) -> Path:
    """Return the single ``*_Data`` folder under *root* (Mono or IL2CPP)."""
    datas = sorted(p for p in root.glob("*_Data") if p.is_dir())
    if not datas:
        raise FileNotFoundError(f"No *_Data folder found under {root}")
    if len(datas) > 1:
        raise ValueError(f"Multiple *_Data folders found under {root}")
    return datas[0]


def _binary_arch(path: Path) -> str | None:
    """Return the architecture label of a PE (*.dll) or ELF (*.so) binary.

    ``"x64"``/``"x86"`` for the known machines, ``"machine N"`` for anything
    else, or None when the header cannot be read.
    """
    try:
        with path.open("rb") as handle:
            head = handle.read(0x1000)
    except OSError:
        return None
    try:
        if head[:4] == b"\x7fELF" and len(head) >= 20:
            fmt = ">H" if head[5] == 2 else "<H"
            machine = struct.unpack_from(fmt, head, 18)[0]
            return {62: "x64", 3: "x86"}.get(machine, f"machine {machine}")
        if len(head) < 0x40 or head[:2] != b"MZ":
            return None
        (e_lfanew,) = struct.unpack_from("<I", head, 0x3C)
        if e_lfanew + 6 > len(head) or head[e_lfanew : e_lfanew + 4] != b"PE\x00\x00":
            return None
        machine = struct.unpack_from("<H", head, e_lfanew + 4)[0]
        return {0x8664: "x64", 0x14C: "x86"}.get(machine, f"machine 0x{machine:04X}")
    except struct.error:
        return None


def il2cpp_metadata_version(root: Path) -> int | None:
    """Return the global-metadata.dat version under *root*, or None if unreadable."""
    try:
        data_dir = _unity_data_dir(root)
        meta = data_dir / "il2cpp_data" / "Metadata" / "global-metadata.dat"
        with meta.open("rb") as handle:
            head = handle.read(8)
        if len(head) < 8:
            return None
        magic, version = struct.unpack_from("<II", head, 0)
        if magic != 0xFAB11BAF:
            return None
        return version
    except (OSError, struct.error, ValueError):
        return None


def il2cpp_support_reason(root: Path) -> str | None:
    """Why the pinned IL2CPP probe cannot drive *root*, or None when it can.

    One rule for detection in ``screen_proof_drivers`` and for
    ``il2cpp_install`` here: a Unity IL2CPP build (GameAssembly present) on a
    64-bit executable whose metadata version the pinned BepInEx 6 runtime is
    proven against.
    """
    game_assembly = next(
        (p for p in (root / "GameAssembly.dll", root / "GameAssembly.so") if p.is_file()),
        None,
    )
    if game_assembly is None:
        return "not a Unity IL2CPP build (no GameAssembly)"
    arch = _binary_arch(game_assembly)
    if arch is None:
        return "could not read the GameAssembly architecture"
    if arch != "x64":
        return (
            f"{arch} IL2CPP build; "
            "the copy-only probe supports x64 builds only"
        )
    version = il2cpp_metadata_version(root)
    if version is None:
        return "could not read global-metadata.dat (missing or bad header)"
    if version > IL2CPP_METADATA_MAX:
        return (
            f"global-metadata.dat version {version} is newer than the proven "
            f"maximum {IL2CPP_METADATA_MAX} for the pinned BepInEx 6 runtime"
        )
    return None


def _ensure_il2cpp(root: Path) -> tuple[Path, int]:
    """Validate *root* is a supported Unity IL2CPP build; return (*_Data*, version)."""
    reason = il2cpp_support_reason(root)
    if reason is not None:
        raise ValueError(f"Unity IL2CPP probe unsupported: {reason}.")
    version = il2cpp_metadata_version(root)
    assert version is not None  # il2cpp_support_reason just read it
    return _unity_data_dir(root), version


def render_probe_cs() -> str:
    sp = _screen_proof()
    labels_hdr = "\t".join(sp.label_columns(metrics=True))
    boxes_hdr = "\t".join(sp.FILES["boxes.tsv"])
    text = PROBE_CS.read_text(encoding="utf-8")
    return text.replace("__LABELS_HEADER__", labels_hdr).replace("__BOXES_HEADER__", boxes_hdr)


def _clear_stale_probe_files(copy_root: Path) -> None:
    """Remove protocol files a copied game may carry from an earlier probe run."""
    folder = copy_root / "screen-proof"
    for name in (
        "action.txt",
        "action-ack.txt",
        "action-ack.txt.tmp",
        "probe-req.txt",
        "probe-ack.txt",
        "probe-once.txt",
        "done.txt",
        "labels.tsv",
        "boxes.tsv",
    ):
        (folder / name).unlink(missing_ok=True)

def _write_probe_csproj(build_dir: Path, managed_dir: Path, target_dll_name: str) -> list[str]:
    defines: list[str] = []
    if (managed_dir / "Unity.TextMeshPro.dll").is_file():
        defines.append("HAS_TMPRO")
    if (managed_dir / "UnityEngine.UI.dll").is_file():
        defines.append("HAS_UGUI")

    has_mscorlib = (managed_dir / "mscorlib.dll").is_file()
    excluded = {target_dll_name.casefold(), "visualqaprobe.dll"}
    refs: list[str] = []
    for dll in sorted(managed_dir.glob("*.dll")):
        if dll.name.casefold() in excluded:
            continue
        refs.append(
            f'    <Reference Include="{xml_escape(dll.stem)}">\n'
            f'      <HintPath>{xml_escape(str(dll))}</HintPath>\n'
            "      <Private>false</Private>\n"
            "    </Reference>"
        )

    if has_mscorlib:
        props = (
            "    <TargetFramework>net472</TargetFramework>\n"
            "    <NoStdLib>true</NoStdLib>\n"
            "    <NoConfig>true</NoConfig>\n"
            "    <DisableImplicitFrameworkReferences>true</DisableImplicitFrameworkReferences>\n"
            "    <AddAdditionalExplicitAssemblyReferences>false</AddAdditionalExplicitAssemblyReferences>\n"
        )
    else:
        props = "    <TargetFramework>net8.0</TargetFramework>\n"

    csproj = (
        '<Project Sdk="Microsoft.NET.Sdk">\n'
        "  <PropertyGroup>\n"
        f"{props}"
        "    <AssemblyName>VisualQaProbe</AssemblyName>\n"
        "    <ImplicitUsings>disable</ImplicitUsings>\n"
        "    <Nullable>disable</Nullable>\n"
        "    <LangVersion>7.3</LangVersion>\n"
        f'    <DefineConstants>{";".join(defines)}</DefineConstants>\n'
        "  </PropertyGroup>\n"
        "  <ItemGroup>\n"
        + "\n".join(refs)
        + "\n  </ItemGroup>\n"
        "</Project>\n"
    )
    (build_dir / "VisualQaProbe.csproj").write_text(csproj, encoding="utf-8")
    return defines

def ensure_bepinex(cache_root: Path) -> Path:
    """Return the extracted pinned BepInEx runtime, downloading it once.

    Hash-verified and cached under the managed-patcher cache so later
    installs reuse it offline. Raises on any failure; callers fall back to
    the merged probe.
    """
    version_dir = cache_root / f"bepinex-{BEPINEX_VERSION}"
    winhttp = version_dir / "winhttp.dll"
    core = version_dir / "BepInEx" / "core" / "BepInEx.dll"
    if winhttp.is_file() and core.is_file():
        return version_dir
    cache_root.mkdir(parents=True, exist_ok=True)
    zip_path = cache_root / BEPINEX_ZIP_NAME
    if not zip_path.is_file() or (
        hashlib.sha256(zip_path.read_bytes()).hexdigest().upper() != BEPINEX_ZIP_SHA256
    ):
        with urllib.request.urlopen(BEPINEX_URL, timeout=60) as resp, zip_path.open(
            "wb"
        ) as handle:
            shutil.copyfileobj(resp, handle)
        digest = hashlib.sha256(zip_path.read_bytes()).hexdigest().upper()
        if digest != BEPINEX_ZIP_SHA256:
            zip_path.unlink(missing_ok=True)
            raise RuntimeError("Downloaded BepInEx zip failed its pinned SHA256 check.")
    staging = cache_root / f".bepinex-extract-{secrets.token_hex(4)}"
    staging.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path) as archive:
            archive.extractall(staging)
        if version_dir.exists():
            shutil.rmtree(version_dir)
        staging.rename(version_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    if not winhttp.is_file() or not core.is_file():
        raise RuntimeError("Extracted BepInEx runtime is incomplete.")
    return version_dir


def _write_bepinex_csproj(
    build_dir: Path, managed_dir: Path, bepinex_core_dll: Path
) -> list[str]:
    defines: list[str] = []
    if (managed_dir / "Unity.TextMeshPro.dll").is_file():
        defines.append("HAS_TMPRO")
    if (managed_dir / "UnityEngine.UI.dll").is_file():
        defines.append("HAS_UGUI")
    excluded = {
        "assembly-csharp.dll",
        "assembly-csharp-firstpass.dll",
        "visualqaprobe.dll",
        "visualqabepinex.dll",
        "bepinex.dll",
    }
    refs: list[str] = []
    for dll in sorted(managed_dir.glob("*.dll")):
        if dll.name.casefold() in excluded:
            continue
        refs.append(
            f'    <Reference Include="{xml_escape(dll.stem)}">\n'
            f'      <HintPath>{xml_escape(str(dll))}</HintPath>\n'
            "      <Private>false</Private>\n"
            "    </Reference>"
        )
    refs.append(
        '    <Reference Include="BepInEx">\n'
        f'      <HintPath>{xml_escape(str(bepinex_core_dll))}</HintPath>\n'
        "      <Private>false</Private>\n"
        "    </Reference>"
    )
    if (managed_dir / "mscorlib.dll").is_file():
        props = (
            "    <TargetFramework>net472</TargetFramework>\n"
            "    <NoStdLib>true</NoStdLib>\n"
            "    <NoConfig>true</NoConfig>\n"
            "    <DisableImplicitFrameworkReferences>true</DisableImplicitFrameworkReferences>\n"
            "    <AddAdditionalExplicitAssemblyReferences>false</AddAdditionalExplicitAssemblyReferences>\n"
        )
    else:
        props = "    <TargetFramework>net8.0</TargetFramework>\n"
    csproj = (
        '<Project Sdk="Microsoft.NET.Sdk">\n'
        "  <PropertyGroup>\n"
        f"{props}"
        "    <AssemblyName>VisualQaBepInEx</AssemblyName>\n"
        "    <ImplicitUsings>disable</ImplicitUsings>\n"
        "    <Nullable>disable</Nullable>\n"
        "    <LangVersion>7.3</LangVersion>\n"
        f'    <DefineConstants>{";".join(defines)}</DefineConstants>\n'
        "  </PropertyGroup>\n"
        "  <ItemGroup>\n"
        + "\n".join(refs)
        + "\n  </ItemGroup>\n"
        "</Project>\n"
    )
    (build_dir / "VisualQaBepInEx.csproj").write_text(csproj, encoding="utf-8")
    return defines


def bepinex_install(copy_root: Path) -> dict[str, Any]:
    """Install the BepInEx Visual QA probe into an isolated Unity Mono copy.

    Compiles ``VisualQaProbe.cs`` + ``BepInExProbe.cs`` against the copy's own
    Managed assemblies plus the pinned BepInEx core, copies the loader
    runtime into the copy, and places the plugin under ``BepInEx/plugins``.
    The game's own assemblies are never modified. Windows only for now.
    """
    if os.name != "nt":
        raise RuntimeError(
            "BepInEx probe install is Windows-only for now; use the merged probe."
        )
    data_dir = _ensure_mono(copy_root)
    _clear_stale_probe_files(copy_root)
    managed_dir = data_dir / "Managed"
    managed_patch = _load_managed_patch()
    cache_root = managed_patch.default_cache_dir()
    runtime = ensure_bepinex(cache_root)
    build_dir = cache_root / f"bepinex-probe-build-{secrets.token_hex(4)}"
    build_dir.mkdir(parents=True, exist_ok=True)
    try:
        (build_dir / "VisualQaProbe.cs").write_text(render_probe_cs(), encoding="utf-8")
        (build_dir / "BepInExProbe.cs").write_text(
            BEPINEX_ENTRY_CS.read_text(encoding="utf-8"), encoding="utf-8"
        )
        defines = _write_bepinex_csproj(
            build_dir, managed_dir, runtime / "BepInEx" / "core" / "BepInEx.dll"
        )
        out_dir = build_dir / "out"
        res = subprocess.run(
            [
                "dotnet",
                "build",
                str(build_dir / "VisualQaBepInEx.csproj"),
                "-c",
                "Release",
                "-o",
                str(out_dir),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        plugin_dll = out_dir / "VisualQaBepInEx.dll"
        if res.returncode != 0 or not plugin_dll.is_file():
            raise RuntimeError(
                f"Compiling the BepInEx probe failed:\n{res.stdout}\n{res.stderr}"
            )
        for name in ("winhttp.dll", "doorstop_config.ini", ".doorstop_version"):
            src = runtime / name
            if src.is_file():
                shutil.copy2(src, copy_root / name)
        shutil.copytree(runtime / "BepInEx", copy_root / "BepInEx", dirs_exist_ok=True)
        plugins = copy_root / "BepInEx" / "plugins"
        plugins.mkdir(parents=True, exist_ok=True)
        shutil.copy2(plugin_dll, plugins / "VisualQaBepInEx.dll")
        return {
            "engine": "unity-mono",
            "mechanism": "bepinex",
            "version": BEPINEX_VERSION,
            "defines": defines,
            "dll": "BepInEx/plugins/VisualQaBepInEx.dll",
        }
    finally:
        shutil.rmtree(build_dir, ignore_errors=True)


def install(
    copy_root: Path,
    *,
    dll_key: str = "Assembly-CSharp.dll",
    hook: str | None = None,
) -> dict[str, Any]:
    """Compile ``VisualQaProbe.cs`` against *copy_root* Managed DLLs and merge it into the copy."""
    data_dir = _ensure_mono(copy_root)
    _clear_stale_probe_files(copy_root)
    managed_dir = data_dir / "Managed"
    managed_patch = _load_managed_patch()
    target_dll, _game_root, rel_path = managed_patch.resolve_managed_dll(copy_root, dll_key)

    cache_root = managed_patch.default_cache_dir()
    cache_root.mkdir(parents=True, exist_ok=True)
    build_dir = cache_root / f"probe-build-{secrets.token_hex(4)}"
    build_dir.mkdir(parents=True, exist_ok=True)
    try:
        (build_dir / "VisualQaProbe.cs").write_text(render_probe_cs(), encoding="utf-8")
        defines = _write_probe_csproj(build_dir, managed_dir, target_dll.name)
        out_dir = build_dir / "out"
        res = subprocess.run(
            ["dotnet", "build", str(build_dir / "VisualQaProbe.csproj"), "-c", "Release", "-o", str(out_dir)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        probe_dll = out_dir / "VisualQaProbe.dll"
        if res.returncode != 0 or not probe_dll.is_file():
            raise RuntimeError(f"Compiling VisualQaProbe.cs failed:\n{res.stdout}\n{res.stderr}")

        report_path = build_dir / "probe-report.json"
        exe = managed_patch.ensure_patcher()
        cmd = [str(exe), "injectprobe", str(target_dll), str(probe_dll), str(target_dll), "--report", str(report_path)]
        if hook:
            cmd.extend(["--hook", hook])
        merge_res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=False)
        if merge_res.returncode != 0:
            raise RuntimeError((merge_res.stderr or merge_res.stdout).strip())
        report = json.loads(report_path.read_text(encoding="utf-8"))
        return {
            "engine": "unity-mono",
            "mechanism": "merged",
            "dll": rel_path.as_posix(),
            "defines": defines,
            **report,
        }
    finally:
        shutil.rmtree(build_dir, ignore_errors=True)


def ensure_bepinex6(cache_root: Path, platform_key: str) -> Path:
    """Return the extracted pinned BepInEx 6 IL2CPP runtime for *platform_key*.

    Downloaded once from builds.bepinex.dev, SHA256-verified against the pin
    in ``BEPINEX6_ARTIFACTS``, and cached under the managed-patcher cache.
    """
    zip_name, url, sha256 = BEPINEX6_ARTIFACTS[platform_key]
    version_dir = cache_root / f"bepinex6-{platform_key}-{BEPINEX6_VERSION}"
    winhttp = version_dir / "winhttp.dll"
    libdoorstop = version_dir / "libdoorstop.so"
    core = version_dir / "BepInEx" / "core" / "BepInEx.Core.dll"
    if core.is_file() and (winhttp.is_file() or libdoorstop.is_file()):
        return version_dir
    cache_root.mkdir(parents=True, exist_ok=True)
    zip_path = cache_root / zip_name
    if not zip_path.is_file() or (
        hashlib.sha256(zip_path.read_bytes()).hexdigest().upper() != sha256
    ):
        # builds.bepinex.dev refuses urllib's default User-Agent (403).
        request = urllib.request.Request(
            url, headers={"User-Agent": "DazedTL/1.0 visual-qa probe installer"}
        )
        with urllib.request.urlopen(request, timeout=120) as resp, zip_path.open(
            "wb"
        ) as handle:
            shutil.copyfileobj(resp, handle)
        digest = hashlib.sha256(zip_path.read_bytes()).hexdigest().upper()
        if digest != sha256:
            zip_path.unlink(missing_ok=True)
            raise RuntimeError("Downloaded BepInEx 6 zip failed its pinned SHA256 check.")
    staging = cache_root / f".bepinex6-extract-{secrets.token_hex(4)}"
    staging.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path) as archive:
            archive.extractall(staging)
        if version_dir.exists():
            shutil.rmtree(version_dir)
        staging.rename(version_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    if not core.is_file():
        raise RuntimeError("Extracted BepInEx 6 runtime is incomplete.")
    return version_dir


def il2cpp_install(copy_root: Path) -> dict[str, Any]:
    """Install the BepInEx 6 IL2CPP probe into an isolated Unity IL2CPP copy.

    Copies the pinned BepInEx 6 runtime (loader, bundled .NET, doorstop) into
    the copy and places the prebuilt probe DLL under ``BepInEx/plugins``. The
    game's own files are never modified, and removing the copied runtime
    files restores the untouched game. Interop assemblies are generated by
    BepInEx itself on the copy's first launch. Windows and Linux x64 only.
    """
    _data_dir, metadata_version = _ensure_il2cpp(copy_root)
    if not IL2CPP_PROBE_DLL.is_file():
        raise FileNotFoundError(f"Prebuilt IL2CPP probe DLL not found: {IL2CPP_PROBE_DLL}")
    digest = hashlib.sha256(IL2CPP_PROBE_DLL.read_bytes()).hexdigest().upper()
    if digest != IL2CPP_PROBE_DLL_SHA256:
        raise RuntimeError(
            "Prebuilt IL2CPP probe DLL failed its pinned SHA256 check; "
            "refusing to install an unverified copy-only probe."
        )
    if os.name == "nt":
        platform_key = "win"
    elif sys.platform.startswith("linux"):
        platform_key = "linux"
    else:
        raise RuntimeError(
            f"BepInEx 6 IL2CPP probe install is unsupported on this platform ({sys.platform})."
        )
    _clear_stale_probe_files(copy_root)
    managed_patch = _load_managed_patch()
    cache_root = managed_patch.default_cache_dir()
    runtime = ensure_bepinex6(cache_root, platform_key)
    shutil.copytree(runtime, copy_root, dirs_exist_ok=True)
    if platform_key == "linux":
        runner = copy_root / "run_bepinex.sh"
        if runner.is_file():
            runner.chmod(runner.stat().st_mode | 0o755)
    plugins = copy_root / "BepInEx" / "plugins"
    plugins.mkdir(parents=True, exist_ok=True)
    shutil.copy2(IL2CPP_PROBE_DLL, plugins / "DazedTLVisualQaIl2CppProbe.dll")
    return {
        "engine": "unity-il2cpp",
        "mechanism": "bepinex6",
        "version": BEPINEX6_VERSION,
        "metadata_version": metadata_version,
        "dll": "BepInEx/plugins/DazedTLVisualQaIl2CppProbe.dll",
        "probe_sha256": IL2CPP_PROBE_DLL_SHA256,
    }


def detect_saves(target: Path) -> dict[str, Any]:
    """Read ``*_Data/app.info`` and return external Unity save paths and registry keys."""
    data_dir = _unity_data_dir(target)
    engine = (
        "unity-il2cpp"
        if (target / "GameAssembly.dll").is_file()
        or (target / "GameAssembly.so").is_file()
        else "unity-mono"
    )
    app_info = data_dir / "app.info"
    company = ""
    product = ""
    if app_info.is_file():
        lines = [line.strip() for line in app_info.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
        if len(lines) >= 2:
            company, product = lines[0], lines[1]
        elif len(lines) == 1:
            company, product = "DefaultCompany", lines[0]
    if not company or not product:
        product = product or data_dir.name.removesuffix("_Data")
        company = company or "DefaultCompany"

    if os.name == "nt":
        local_low = Path(os.environ.get("USERPROFILE") or Path.home()) / "AppData" / "LocalLow" / company / product
        reg_key = f"HKCU\\Software\\{company}\\{product}"
        paths = [str(local_low)]
        registry = [reg_key]
        desc = f"{local_low} and {reg_key}"
    else:
        xdg_cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
        unity3d = xdg_cfg / "unity3d" / company / product
        paths = [str(unity3d)]
        registry = []
        desc = str(unity3d)

    return {
        "engine": engine,
        "company": company,
        "product": product,
        "paths": paths,
        "registry": registry,
        "statement": f"{engine} writes persistentDataPath/PlayerPrefs to {desc} (outside the copy), so SaveGuard snapshots and restores it.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_inst = sub.add_parser("install", help="Compile and merge copy-only VisualQaProbe into a Unity Mono copy.")
    p_inst.add_argument("copy", type=Path, help="Isolated copy directory.")
    p_inst.add_argument("--dll", default="Assembly-CSharp.dll", help="Target managed DLL name or relative path.")
    p_inst.add_argument("--hook", default=None, help="Optional Type::Method hook target (defaults to early Awake/Start).")

    p_bep = sub.add_parser("bepinex-install", help="Install the BepInEx Visual QA probe into a Unity Mono copy.")
    p_bep.add_argument("copy", type=Path, help="Isolated copy directory.")

    p_il2 = sub.add_parser("il2cpp-install", help="Install the BepInEx 6 Visual QA probe into a Unity IL2CPP copy.")
    p_il2.add_argument("copy", type=Path, help="Isolated copy directory.")

    p_saves = sub.add_parser("saves", help="Inspect Unity Mono *_Data/app.info external save targets.")
    p_saves.add_argument("target", type=Path, help="Game or copy directory.")

    args = parser.parse_args(argv)
    if args.command == "install":
        res = install(args.copy.resolve(), dll_key=args.dll, hook=args.hook)
    elif args.command == "bepinex-install":
        res = bepinex_install(args.copy.resolve())
    elif args.command == "il2cpp-install":
        res = il2cpp_install(args.copy.resolve())
    else:
        res = detect_saves(args.target.resolve())
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
