import assert from "node:assert/strict";
import { test } from "node:test";
import type { VisualQaState } from "../app/src/api/contracts.ts";
import {
  groupVisualQaFindings,
  visualQaDisplayState,
  visualQaSummary,
} from "../app/src/features/translation/visualQaView.ts";

function baseState(overrides: Partial<VisualQaState> = {}): VisualQaState {
  return {
    exists: true,
    unreadable: false,
    running: false,
    current: true,
    settled: true,
    updatedAt: "2026-12-06T12:00:00Z",
    isolation: "snapshot",
    hook: "cdp",
    screens: [
      {
        id: "title",
        label: "Title",
        buildCapture: "title.png",
        originalCapture: "title.original.png",
        width: 1280,
        height: 720,
        autoFaults: 0,
        reviewed: true,
      },
    ],
    findings: [],
    gaps: [],
    reportPath: ".dazedtl/visual-qa/report.json",
    openBlocking: 0,
    openMinor: 0,
    ...overrides,
  };
}

test("visualQaDisplayState maps running, unreadable, outdated, blocking, and done states", () => {
  assert.equal(visualQaDisplayState(baseState(), true), "working");
  assert.equal(
    visualQaDisplayState(baseState({ unreadable: true }), false),
    "blocked",
  );
  assert.equal(
    visualQaDisplayState(baseState({ exists: false }), false),
    "not_started",
  );
  assert.equal(
    visualQaDisplayState(baseState({ current: false }), false),
    "outdated",
  );
  assert.equal(
    visualQaDisplayState(baseState({ openBlocking: 2, settled: false }), false),
    "needs_review",
  );
  assert.equal(visualQaDisplayState(baseState(), false), "done");
});

test("visualQaSummary and groupVisualQaFindings format screen count, hook, isolation, and groups", () => {
  assert.equal(
    visualQaSummary(baseState()),
    "1 screen checked · CDP hook · SaveGuard snapshot",
  );
  const groups = groupVisualQaFindings([
    {
      id: "1",
      kind: "overflow",
      severity: "blocking",
      screen: "title",
      capture: "title.png",
      description: "Clipped",
      fix: "text-qa",
      unitIds: [],
      source: "auto:border-clip",
      status: "open",
      resolution: null,
    },
    {
      id: "2",
      kind: "layout",
      severity: "minor",
      screen: "title",
      capture: null,
      description: "Kerning",
      fix: "game",
      unitIds: [],
      source: "vision",
      status: "open",
      resolution: null,
    },
  ]);
  assert.deepEqual(
    groups.map((g) => g.kind),
    ["overflow", "layout"],
  );
});
