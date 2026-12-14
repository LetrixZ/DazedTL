# Unity Mono Copy-Only Visual QA Probe

Copy-only Visual QA driver for Unity Mono games during `visual-qa tour`. The default mechanism is a BepInEx plugin (`proof.py bepinex-install`, pinned runtime downloaded once and cached) that leaves the game's assemblies untouched; the merged-DLL install below remains the fallback. Neither mechanism is ever shipped with a translation patch.

## How it works

1. `tools/Screen Proof/Unity/proof.py install <copy>` compiles `VisualQaProbe.cs` against the copy's own `*_Data/Managed/*.dll` files and merges the `DazedTL.VisualQa` types + one `EnsureInstalled()` call into an early `Awake()`/`Start()` in the copy's `Assembly-CSharp.dll` via `tools/Unity Asset Patcher/managed_patch.py inject-probe`.
2. On each `shot` step, `visual-qa tour` writes the current screen ID to `<copy>/screen-proof/probe-req.txt`.
3. `VisualQaProbeBehaviour` polls `probe-req.txt`, enumerates active `TMP_Text` and `UnityEngine.UI.Text` components, appends screen-space bounds, `scrollWidth`, and truncation/overflow state to `screen-proof/labels.tsv` and `screen-proof/boxes.tsv`, and writes the screen ID to `screen-proof/probe-ack.txt`.
4. `visual_qa.py` reads `labels.tsv` / `boxes.tsv` via `screen_proof._table` and merges any `overflow`, `overlap`, `below-screen`, or `untranslated` faults into `.dazedtl/visual-qa/report.json`.

Probe action steps (`probe_click`, `probe_advance`) write `action.txt` (`<id>\t<verb>\t<arg>`: `click_path`, `click_text`, or `advance`) and wait for the matching `action-ack.txt`.
