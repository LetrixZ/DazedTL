# Unity testing uses a copy-only BepInEx probe, never a shipped loader

Unity Mono visual QA tours run a probe installed only into an isolated copy
of the game: a BepInEx plugin (the pinned runtime is downloaded once,
hash-verified, and cached) that snapshots text and executes named steps,
with the earlier merged-assembly probe kept as the install-failure
fallback. A 2026-12 spike on two real Mono games showed the merged probe's
auto-selected bootstrap hook never fires on their title scenes, while the
BepInEx probe enumerated text, clicked through to gameplay, and removed
cleanly in both — so the loader carries the default despite the merged
probe touching no extra files. The shipped translation patch stays a
standalone asset replacement: it must launch and play with the probe and
loader absent, which every tour's clean-copy check re-verifies. Exploration toward those tours runs as a persistent keeper session (game_launch.live_tour): the keeper holds the hidden desktop and the game between agent decisions, steps and responses pass as files in the session directory, and external saves are snapshotted at begin and restored at end, so an interrupted session loses at most the current step.

## Considered Options

- Merged-assembly probe as default: no loader download, but its bootstrap
  depends on a hook component the scene may never instantiate (the spike
  failure above). Kept as fallback.
- MelonLoader: same proxy class as BepInEx with a heavier footprint; the
  spike gave no reason to prefer it.
- Socket or HTTP probe channel: lower latency than the file protocol, but
  needless complexity and exposure for turn-based UI tours; files stay.