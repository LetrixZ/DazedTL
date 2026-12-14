# Glossary

**Probe** — A copy-only, in-game component installed only into an isolated
test copy of a game. It snapshots visible text and user-interface controls
and executes named steps. It is never part of a shipped translation patch.

**Snapshot** — One enumeration, at one moment, of a game's visible text and
controls, with where each sits on screen.

**Explore** — An agent-driven discovery pass that plays a game through a
probe, deciding each next step from fresh snapshots, and records how to
reach each screen for later reference.

**Tour** — A deterministic replay of recorded steps against a copy of a
game, producing captures and probe snapshots as evidence.

**Play notes** — The per-project record an exploration leaves behind: the
route to each screen, the choices and gates on the way, anything only a
shortcut could reach, and the screens and text that stayed out of reach.

**Shortcut** — A flagged step that reaches a screen by jumping (such as
loading a scene directly) instead of playing there. A shortcut is recorded
as one, so coverage never claims it was played.

**Playtest** — In this repository, the RPG Maker harness of that name.
For other engines, say visual QA tour, exploration, or replay.