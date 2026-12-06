import type { VisualQaFinding, VisualQaState } from "../../api/contracts";
import type { DisplayState } from "../../ui/displayStatus";

export type VisualQaGroup = {
  kind: VisualQaFinding["kind"];
  label: string;
  items: VisualQaFinding[];
};

const KIND_ORDER: { kind: VisualQaFinding["kind"]; label: string }[] = [
  { kind: "overflow", label: "Overflow & clipping" },
  { kind: "overlap", label: "Overlapping text" },
  { kind: "untranslated", label: "Untranslated text" },
  { kind: "layout", label: "Layout & rendering" },
];

export function visualQaDisplayState(
  visualQa: VisualQaState,
  running: boolean,
): DisplayState {
  if (running || visualQa.running) return "working";
  if (visualQa.unreadable) return "blocked";
  if (!visualQa.exists) return "not_started";
  if (!visualQa.current) return "outdated";
  if (visualQa.openBlocking > 0) return "needs_review";
  if (visualQa.settled) return "done";
  return "waiting";
}

export function visualQaSummary(visualQa: VisualQaState): string {
  const screenCount = visualQa.screens.length;
  const parts = [
    `${screenCount} screen${screenCount === 1 ? "" : "s"} checked`,
  ];
  if (visualQa.hook && visualQa.hook !== "none") {
    parts.push(`${visualQa.hook.toUpperCase()} hook`);
  }
  if (visualQa.isolation === "snapshot") parts.push("SaveGuard snapshot");
  else if (visualQa.isolation === "own-home") parts.push("isolated home");
  else if (visualQa.isolation === "inside") parts.push("saves inside folder");
  return parts.join(" · ");
}

export function groupVisualQaFindings(
  findings: VisualQaFinding[],
): VisualQaGroup[] {
  return KIND_ORDER.map(({ kind, label }) => ({
    kind,
    label,
    items: findings.filter((item) => item.kind === kind),
  })).filter((group) => group.items.length > 0);
}
