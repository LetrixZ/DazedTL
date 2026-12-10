# Godot (`*.pck`, embedded PCK `.exe`)

## Detection & PCK unpacking (`tools/C++/Godot/`)

- **Indicators:** a sibling `.pck` archive alongside the `.exe`, or a standalone executable with a trailing `GDPC` PCK section.
- **Existing PCK / scene / GDC tools in `tools/C++/Godot/`:**
  - `unpack_godot_pck.py` & `pack_godot_pck.py`: extract all packed files + manifest (`GDPC` v1/v2) and rebuild `.pck` cleanly from a base dump plus an overlay directory.
  - `extract_japanese_texts.py` & `inject_japanese_texts.py`: extract and inject scene/script/Markdown text across unpacked Godot projects.
  - `patch_gdc_constants.py`, `patch_hardcoded_scene_text.py`, `patch_godot_cache_disable_exe.py`: compiled GDScript (`.gdc`) constant patching and runtime exe cache handling when source `.gd` files were compiled to bytecode.
- **External recovery (`gdre_tools`):** when scripts are encrypted or stripped inside a binary `.pck`, use `tools/C++/Godot/godot_dialogue_tool.py recover <game.pck> <out_dir>` (wraps `gdre_tools --headless --recover`).

## Dialogue & localization pipelines

- **Godot Localization CSV / `.po`:** check `project.godot` for `locale/translations` (`*.translation` compiled from CSV or `.po`). Standard GNU `.po`/`.mo` catalogs can also use `tools/Text QA and Glossary/gettext_tool.py`.
- **Dialogic & Dialogue Manager (`godot_dialogue_tool.py`):**
  - `godot_dialogue_tool.py extract <root> <out.json>` handles Dialogic 2 timelines (`.dtl`), Dialogic 1 JSON timelines (`events[]` with `dialogic_001`/`010`/`011`), and Dialogue Manager `.dialogue` files.
  - `godot_dialogue_tool.py patch <root> <translations.json>` patches translated lines back while preserving `[if ...]` conditions, Dialogic event syntax, speakers, choices, and BBCode tags (`[b]`, `[color=...]`, `[shake]`, `[wait]`).

## Asset & delivery checks

- **`.import` & `.ctex` / `.stex`:** Godot 3/4 compiles PNG/TTF assets into `.import/*.stex` or `.godot/imported/*.ctex` inside the PCK. Loose replacement PNGs are ignored at runtime unless `.ctex`/`.stex` headers match or a rebuilt PCK overrides the imported resource.
- **Bytecode & BBCode parity:** keep RichTextLabel BBCode tags balanced, verify font fallback for target script glyphs in theme `.tres` resources, and test rebuilt `.pck` overlays from a cold start.
- **Visual QA / screen proof:** Godot 4 uses the copy-only PCK autoload driver (`tools/Screen Proof/Godot/proof.py`); see `references/screen-proof.md` (`### Godot 4`).
