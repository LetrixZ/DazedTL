# Unity Copy-Only Visual QA Probes (Mono and IL2CPP)

Copy-only Visual QA driver for Unity games during `visual-qa tour`. For Mono games the default mechanism is a BepInEx 5 plugin (`proof.py bepinex-install`, pinned runtime downloaded once and cached) that leaves the game's assemblies untouched; the merged-DLL install below remains the fallback. For IL2CPP games, `proof.py il2cpp-install` copies the pinned BepInEx 6 runtime (be.793) and the prebuilt `DazedTLVisualQaIl2CppProbe.dll` (built from `VisualQaProbeIl2Cpp.cs`; rebuild it against a game's generated `BepInEx/interop` assemblies and re-pin its SHA256 in `proof.py` when the source changes) into the copy — 64-bit builds with metadata v39 or older only. No mechanism is ever shipped with a translation patch.

## How it works

1. `tools/Screen Proof/Unity/proof.py install <copy>` compiles `VisualQaProbe.cs` against the copy's own `*_Data/Managed/*.dll` files and merges the `DazedTL.VisualQa` types + one `EnsureInstalled()` call into an early `Awake()`/`Start()` in the copy's `Assembly-CSharp.dll` via `tools/Unity Asset Patcher/managed_patch.py inject-probe`.
2. On each `shot` step, `visual-qa tour` writes the current screen ID to `<copy>/screen-proof/probe-req.txt`.
3. `VisualQaProbeBehaviour` polls `probe-req.txt`, enumerates active `TMP_Text` and `UnityEngine.UI.Text` components, appends screen-space bounds, `scrollWidth`, and truncation/overflow state to `screen-proof/labels.tsv` and `screen-proof/boxes.tsv`, and writes the screen ID to `screen-proof/probe-ack.txt`.
4. `visual_qa.py` reads `labels.tsv` / `boxes.tsv` via `screen_proof._table` and merges any `overflow`, `overlap`, `below-screen`, or `untranslated` faults into `.dazedtl/visual-qa/report.json`.

Probe action steps (`probe_click`, `probe_advance`) write `action.txt` (`<id>\t<verb>\t<arg>`: `click_path`, `click_text`, or `advance`) and wait for the matching `action-ack.txt`. The IL2CPP probe speaks the same protocol and verbs, plus `set`, `click_at`, `lists` and `scroll_at` at Mono parity; `click_at`/`scroll_at` ratios are bottom-origin, as in the Mono probe.
