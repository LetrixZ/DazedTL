"""Recover and cross-reference Unity IL2CPP code strings with Cpp2IL / Il2CppDumper outputs.

Combines:
1. Optional ``Cpp2IL`` invocation (``tools/.NET/Cpp2IL/Cpp2IL.exe`` or ``--cpp2il``)
   to recover managed assemblies from ``GameAssembly.dll`` + ``global-metadata.dat``.
2. Correlation of ``Il2CppDumper``'s ``stringliteral.json`` and ``script.json``
   (``ScriptMetadata`` / ``ScriptMethod``) so Japanese string literals are paired
   with their referencing type/method context instead of appearing as contextless
   raw runs — catching framework false positives such as ``System.Globalization``.

Subcommands:
    inspect <game_dir>
    recover <game_dir> --out <work_dir> [--cpp2il <exe>] [--il2cppdumper <exe>]
    correlate --literals <stringliteral.json> [--script <script.json>] [--all] [--out <out.json>]
"""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

JP_TEXT_RE = re.compile(
    r"[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF"
    r"\u3001-\u3006\u3008-\u303F"
    r"\uFF01-\uFF5D\uFF5F-\uFF9F"
    r"\u2025\u2026\u22EF"
    r"\u2500\u2501]"
)

TOOLS_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CPP2IL = TOOLS_ROOT / ".NET" / "Cpp2IL" / "Cpp2IL.exe"
DEFAULT_DUMPER = TOOLS_ROOT / ".NET" / "Il2CppDumper-win-v6.7.46" / "Il2CppDumper.exe"
DEFAULT_MANUALREG_DUMPER = (
    TOOLS_ROOT / ".NET" / "Il2CppDumper-ManualReg" / "Il2CppDumper" / "bin" / "Release" / "net8.0" / "Il2CppDumper.exe"
)


def _ensure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "buffer") and getattr(sys.stdout, "encoding", "").lower() != "utf-8":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "buffer") and getattr(sys.stderr, "encoding", "").lower() != "utf-8":
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Pure, hermetic helpers
# ---------------------------------------------------------------------------


def detect_il2cpp_paths(game_dir: Path) -> dict[str, str]:
    """Locate ``GameAssembly`` and ``global-metadata.dat`` inside *game_dir*."""
    root = game_dir.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Game directory not found: {root}")
    data_dirs = sorted(p for p in root.iterdir() if p.is_dir() and p.name.endswith("_Data"))
    if not data_dirs:
        raise FileNotFoundError(f"No *_Data directory found under {root}")
    data_dir = data_dirs[0]

    assembly = None
    for name in ("GameAssembly.dll", "GameAssembly.so", "UserAssembly.dll"):
        cand = root / name
        if cand.is_file():
            assembly = cand
            break
    if assembly is None:
        raise FileNotFoundError(f"No GameAssembly binary found under {root}")

    meta = data_dir / "il2cpp_data" / "Metadata" / "global-metadata.dat"
    if not meta.is_file():
        raise FileNotFoundError(f"global-metadata.dat not found at {meta}")

    return {
        "game_dir": str(root),
        "data_dir": data_dir.relative_to(root).as_posix(),
        "assembly": assembly.relative_to(root).as_posix(),
        "metadata": meta.relative_to(root).as_posix(),
    }


def _address_key(raw: Any) -> int | None:
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        try:
            return int(text, 16) if text.lower().startswith("0x") else int(text)
        except ValueError:
            return None
    return None


def correlate_il2cpp_literals(
    literals: list[dict[str, Any]],
    script_data: dict[str, Any] | None = None,
    *,
    jp_only: bool = True,
) -> list[dict[str, Any]]:
    """Pair ``stringliteral.json`` entries with matching ``script.json`` metadata/methods."""
    meta_by_name: dict[str, list[dict[str, Any]]] = {}
    meta_by_addr: dict[int, list[dict[str, Any]]] = {}
    if isinstance(script_data, dict):
        for bucket in ("ScriptString", "ScriptMetadata", "ScriptMetadataMethod", "ScriptMethod"):
            rows = script_data.get(bucket)
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                addr = _address_key(row.get("Address"))
                info = {
                    "kind": bucket,
                    "name": row.get("Name") or "",
                    "method": row.get("MethodAddress"),
                    "address": f"0x{addr:x}" if addr is not None else None,
                }
                if addr is not None:
                    meta_by_addr.setdefault(addr, []).append(info)
                val = row.get("Value")
                if isinstance(val, str) and val:
                    meta_by_name.setdefault(val, []).append(info)

    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in literals:
        if not isinstance(row, dict):
            continue
        val = row.get("value")
        if not isinstance(val, str) or not val:
            continue
        if jp_only and not JP_TEXT_RE.search(val):
            continue
        if val in seen:
            continue
        seen.add(val)

        addr = _address_key(row.get("address"))
        refs: list[dict[str, Any]] = []
        if addr is not None and addr in meta_by_addr:
            refs.extend(meta_by_addr[addr])
        if val in meta_by_name:
            for item in meta_by_name[val]:
                if item not in refs:
                    refs.append(item)

        results.append(
            {
                "text": val,
                "address": f"0x{addr:x}" if addr is not None else row.get("address"),
                "refs": refs,
            }
        )
    return results


# ---------------------------------------------------------------------------
# CLI commands
# ---------------------------------------------------------------------------


def cmd_inspect(args: argparse.Namespace) -> int:
    info = detect_il2cpp_paths(Path(args.game_dir))
    info["cpp2il_present"] = DEFAULT_CPP2IL.is_file()
    info["il2cppdumper_present"] = DEFAULT_DUMPER.is_file() or DEFAULT_MANUALREG_DUMPER.is_file()
    print(json.dumps(info, indent=2, ensure_ascii=False))
    return 0


def cmd_correlate(args: argparse.Namespace) -> int:
    literals = json.loads(Path(args.literals).resolve().read_text(encoding="utf-8-sig"))
    if not isinstance(literals, list):
        raise ValueError("stringliteral.json must contain a JSON list.")
    script_data = None
    if args.script:
        script_data = json.loads(Path(args.script).resolve().read_text(encoding="utf-8-sig"))
    rows = correlate_il2cpp_literals(literals, script_data, jp_only=not args.all)
    payload = json.dumps(rows, indent=2, ensure_ascii=False)
    if args.out:
        out_path = Path(args.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(payload + "\n", encoding="utf-8")
        print(f"Wrote {len(rows)} IL2CPP literal record(s) -> {out_path}")
    else:
        print(payload)
    return 0


def cmd_recover(args: argparse.Namespace) -> int:
    info = detect_il2cpp_paths(Path(args.game_dir))
    game_dir = Path(info["game_dir"])
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    cpp2il = Path(args.cpp2il).resolve() if args.cpp2il else DEFAULT_CPP2IL
    dumper = (
        Path(args.il2cppdumper).resolve()
        if args.il2cppdumper
        else (DEFAULT_MANUALREG_DUMPER if DEFAULT_MANUALREG_DUMPER.is_file() else DEFAULT_DUMPER)
    )

    if cpp2il.is_file():
        cpp_out = out_dir / "cpp2il"
        cpp_out.mkdir(parents=True, exist_ok=True)
        res = subprocess.run(
            [str(cpp2il), "--game-path", str(game_dir), "--output-root", str(cpp_out)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Cpp2IL failed ({res.returncode}):\n{res.stdout}\n{res.stderr}")
        print(f"Cpp2IL recovered assemblies -> {cpp_out}")
    else:
        print(f"Cpp2IL not found at {cpp2il}; skipping assembly recovery.")

    if dumper.is_file():
        dump_out = out_dir / "il2cppdumper"
        dump_out.mkdir(parents=True, exist_ok=True)
        res = subprocess.run(
            [
                str(dumper),
                str(game_dir / info["assembly"]),
                str(game_dir / info["metadata"]),
                str(dump_out),
            ],
            input="\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Il2CppDumper failed ({res.returncode}):\n{res.stdout}\n{res.stderr}")
        lit_path = dump_out / "stringliteral.json"
        scr_path = dump_out / "script.json"
        if lit_path.is_file():
            literals = json.loads(lit_path.read_text(encoding="utf-8-sig"))
            script_data = json.loads(scr_path.read_text(encoding="utf-8-sig")) if scr_path.is_file() else None
            correlated = correlate_il2cpp_literals(literals, script_data, jp_only=True)
            out_json = out_dir / "il2cpp_string_map.json"
            out_json.write_text(json.dumps(correlated, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"Wrote {len(correlated)} correlated JP literals -> {out_json}")
    else:
        print(f"Il2CppDumper not found at {dumper}; skipping metadata dump.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="Inspect IL2CPP binary/metadata paths and available dumpers")
    p_inspect.add_argument("game_dir")

    p_rec = sub.add_parser("recover", help="Run Cpp2IL / Il2CppDumper and correlate Japanese literals")
    p_rec.add_argument("game_dir")
    p_rec.add_argument("--out", required=True)
    p_rec.add_argument("--cpp2il")
    p_rec.add_argument("--il2cppdumper")

    p_cor = sub.add_parser("correlate", help="Correlate stringliteral.json with script.json")
    p_cor.add_argument("--literals", required=True)
    p_cor.add_argument("--script")
    p_cor.add_argument("--all", action="store_true", help="Include non-Japanese literals")
    p_cor.add_argument("--out")
    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    args = build_parser().parse_args(argv)
    if args.command == "inspect":
        return cmd_inspect(args)
    if args.command == "recover":
        return cmd_recover(args)
    if args.command == "correlate":
        return cmd_correlate(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
