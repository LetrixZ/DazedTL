# Unity IL2CPP testing uses a copy-only BepInEx 6 probe, never a shipped loader

Unity IL2CPP visual QA tours run a probe installed only into an isolated copy
of the game: a BepInEx 6 plugin (the pinned bleeding-edge runtime is
downloaded once, hash-verified, and cached) that snapshots text and executes
named steps, with the same file protocol and verbs as the Unity Mono probe.
A 2026-12 spike on three real IL2CPP games (Unity 2022.3/metadata v29,
6000.0/v31 and 6000.3/v39) showed BepInEx 6 generating interop assemblies on
a copy's first launch, the probe enumerating TMP text and clicking through
title screens, and the game launching clean again once the copied loader
files were removed — so the loader carries IL2CPP testing despite needing a
pinned bleeding-edge build. The shipped translation patch stays a standalone
asset/metadata replacement: it must launch and play with the probe and
loader absent.

## Considered Options

- The 6.0.0-pre.2 release as the pin: its Cpp2IL reads only metadata 23-29,
  so v31+ games (Unity 6000) can never generate interop assemblies. The pin
  is build 793 instead; the metadata gate accepts versions up to the proven
  maximum (39) and anything newer falls down to hidden-desktop captures as
  a named gap.
- Compiling the probe per game against its generated interop assemblies:
  needs a generation launch before the tour can start. One prebuilt DLL
  (built once against generated interop assemblies, SHA256-pinned in
  `proof.py`) ran unchanged on all three spike games across Unity
  2022-6000, so installs copy it instead of compiling.
- Capture-only tours for IL2CPP (the previous behaviour): hidden-desktop
  captures can be blank on some desktops, so on-screen fitting stayed
  unverifiable. It remains the fallback when the probe is unsupported
  (32-bit builds, newer metadata) or fails to load, with every fall-down
  recorded as a gap.