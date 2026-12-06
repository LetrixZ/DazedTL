# Unity Visual QA Probe (BepInEx 5 / 6)

Optional lightweight BepInEx probe for Unity games during `visual-qa tour`.
Not needed for standalone asset patches unless the assistant wants exact `TMP_Text` / `UnityEngine.UI.Text` truncation and bounding-box telemetry in addition to pixel analysis.

## How it works

1. On each `shot` step, `visual-qa tour` writes the current screen ID to `<copy>/screen-proof/probe-req.txt`.
2. `VisualQaProbe.cs` watches `probe-req.txt`, enumerates active `TMP_Text` and `UnityEngine.UI.Text` components in active canvases, appends their screen-space bounds and truncation/overflow state to `screen-proof/labels.tsv` and `screen-proof/boxes.tsv`, and writes the screen ID to `screen-proof/probe-ack.txt`.
3. `visual_qa.py` reads `labels.tsv` / `boxes.tsv` and merges any `wide`, `overlap`, `below-screen`, or `truncated` faults into `.dazedtl/visual-qa/report.json`.
