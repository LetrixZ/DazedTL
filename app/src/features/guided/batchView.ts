import type { Job, RunProcess } from "../../api/contracts.ts";
import {
  activeRun,
  terminalBatch,
  providerBatchActive,
} from "./translationView.ts";
export { terminalBatch, providerBatchActive } from "./translationView.ts";

export type ProviderBatch = NonNullable<RunProcess["batches"]>[number];
export const batchCount = (value: unknown): number | undefined =>
  typeof value === "number" && Number.isSafeInteger(value) && value >= 0
    ? value
    : undefined;
export function batchProgress(batch: ProviderBatch) {
  const total = batchCount(batch.total ?? batch.counts.total);
  const counts = ["succeeded", "errored", "canceled", "expired"].map((key) =>
    batchCount(batch.counts[key]),
  );
  const counted = counts.reduce<number>((sum, value) => sum + (value ?? 0), 0);
  // Known outcomes can exhaust the total even when older receipts omit zero counts.
  const finished =
    counts.every((value) => value !== undefined) || counted === total
      ? counted
      : undefined;
  return {
    total,
    finished:
      total != null && finished != null && finished <= total
        ? finished
        : undefined,
  };
}
export function batchInProgress(job: Job) {
  const batches = job.process?.batches || [];
  // A stopped local worker does not stop provider work. Conversely, recovery
  // guards and stale polling phases do not make terminal failures active.
  if (batches.some((batch) => providerBatchActive(batch.status))) return true;
  const monitor = job.process?.monitoring?.state;
  if (monitor && ["error", "save_error", "blocked"].includes(monitor))
    return false;
  const collectable = batches.some(
    (batch) =>
      (batchCount(batch.counts.succeeded) || 0) > 0 ||
      (batch.counts.succeeded == null &&
        ["completed", "ended"].includes(batch.status)),
  );
  if (monitor === "collecting" && collectable) return true;
  if (activeRun(job) && !job.approval) {
    if (job.phase === "poll_capacity") return true;
    if (job.phase === "consume")
      return (job.process?.received || 0) > 0 || collectable;
    if (job.phase === "submit")
      return (
        !batches.length ||
        batches.every((batch) => batchOutcome(batch, job).successful)
      );
    if (
      job.phase?.startsWith("poll") &&
      batches.length &&
      batches.every((batch) => batchOutcome(batch, job).successful)
    )
      return true;
  }
  return (
    monitor === "monitoring" &&
    collectable &&
    batches.every((batch) => terminalBatch(batch.status))
  );
}
export function canRetrySaving(job: Job) {
  return (
    job.mode === "batch" &&
    !!job.process?.resultsCollected &&
    (job.process.received ?? 0) > 0 &&
    job.process?.monitoring?.state === "save_error" &&
    !job.process.remaining &&
    ["failed", "stopped", "interrupted", "canceled"].includes(job.status)
  );
}

/**
 * Whether a Batch run offers accepting its results so far: some ended Batch
 * returned translations, and something is left out, such as a Batch still
 * working, requests not sent or failed ones, as when its results were
 * collected before every request was sent, or when saving them failed only on
 * requests the provider ended with an error. The rest keeps its source text
 * for a later run.
 */
export function canAcceptResults(job: Job) {
  const process = job.process;
  if (
    job.mode !== "batch" ||
    job.status === "complete" ||
    job.temporary ||
    !process ||
    process.resultsAccepted
  )
    return false;
  // The server reads which failed requests a failed save can leave out.
  if (process.providerFailed) return true;
  // Collected results still leave unsent requests, which only accepting lets
  // the run save without.
  if (process.resultsCollected && !process.remaining) return false;
  const batches = (process.batches || []).filter(
    (batch) => !batch.clarification,
  );
  const ended = batches.filter((batch) => terminalBatch(batch.status));
  const returned = ended.some(
    (batch) => (batchCount(batch.counts.succeeded) || 0) > 0,
  );
  const failed = ended.some((batch) =>
    ["errored", "expired", "canceled"].some(
      (key) => (batchCount(batch.counts[key]) || 0) > 0,
    ),
  );
  return (
    returned &&
    (ended.length < batches.length || (process.remaining || 0) > 0 || failed)
  );
}

/**
 * A Batch run's controls, one definition for the run strip and the run
 * inspector: the provider Batches of *batches* it can cancel, whether one
 * cannot be, its OpenRouter queue of unsent requests, and the collection to
 * retry, by its label.
 */
export function batchControls(
  job: Job,
  batches: readonly ProviderBatch[] = job.process?.batches || [],
) {
  const pending = (batch: ProviderBatch) => batchOutcome(batch, job).pending;
  const remaining = job.process?.remaining ?? 0;
  return {
    cancellable: batches.filter(
      (batch) =>
        batch.canCancel !== false &&
        pending(batch) &&
        !["cancelling", "canceling"].includes(batch.status),
    ),
    uncancellable: batches.some(
      (batch) => batch.canCancel === false && pending(batch),
    ),
    queue:
      job.process?.batches?.some((batch) => batch.provider === "openrouter") &&
      remaining > 0
        ? {
            remaining,
            stopped: !!job.process?.queueStopped,
            canContinue: !!job.process?.queueCanContinue,
          }
        : null,
    collect: job.process?.resultsUnavailable
      ? "Retry collection"
      : canRetrySaving(job)
        ? "Retry saving results"
        : null,
  };
}
/** A complete Batch or Live run whose saved output is still intact. */
export function canReapplyRun(job: Job) {
  return (
    ["batch", "translate"].includes(job.mode || "") &&
    job.status === "complete" &&
    !job.temporary &&
    job.outputsAvailable === true &&
    Object.keys(job.outputs || {}).length > 0
  );
}
const statuses: Record<string, string> = {
  validating: "Checking requests",
  in_progress: "Translating",
  finalizing: "Preparing results",
  cancelling: "Canceling",
  canceling: "Canceling",
  completed: "Completed",
  ended: "Completed",
  cancelled: "Canceled",
  canceled: "Canceled",
  failed: "Failed",
  expired: "Expired",
  abandoned: "Not collected",
  unknown: "Status unavailable",
};
export const batchStatus = (status: string) =>
  statuses[status] || status.replaceAll("_", " ");

export function batchOutcome(batch: ProviderBatch, job: Job) {
  const progress = batchProgress(batch),
    succeeded = batchCount(batch.counts.succeeded);
  const failures = (
    [
      ["errored", "failed"],
      ["canceled", "canceled"],
      ["expired", "expired"],
    ] as const
  )
    .filter(([key]) => (batchCount(batch.counts[key]) || 0) > 0)
    .map(([key, label]) => `${batch.counts[key]!.toLocaleString()} ${label}`);
  const terminal = terminalBatch(batch.status);
  const hasResults =
    (succeeded || 0) > 0 ||
    (succeeded == null && ["completed", "ended"].includes(batch.status));
  const consuming =
    terminal && hasResults && activeRun(job) && job.phase === "consume";
  const collecting =
    terminal && hasResults && job.process?.monitoring?.state === "collecting";
  let label =
    terminal && failures.length
      ? succeeded
        ? "Partial"
        : batch.counts.errored
          ? "Failed"
          : batch.counts.canceled
            ? "Canceled"
            : "Expired"
      : batchStatus(batch.status);
  if (consuming || collecting)
    label = consuming ? "Saving results" : "Receiving results";
  const uniform =
    terminal &&
    progress.total != null &&
    (succeeded === progress.total ||
      (succeeded === 0 && failures.length === 1));
  const summary = uniform
    ? `${progress.total!.toLocaleString()} ${progress.total === 1 ? "request" : "requests"}`
    : [
        succeeded != null && (succeeded > 0 || !failures.length)
          ? `${succeeded.toLocaleString()}${progress.total != null ? `/${progress.total.toLocaleString()}` : ""} succeeded`
          : "",
        ...failures,
      ]
        .filter(Boolean)
        .join(" · ") ||
      (progress.total != null
        ? `${progress.total.toLocaleString()} requests`
        : "Counts unavailable");
  const providerActive = providerBatchActive(batch.status);
  const active = providerActive || consuming || collecting;
  const failed =
    terminal &&
    (failures.length > 0 || !["completed", "ended"].includes(batch.status));
  const successful =
    terminal &&
    !active &&
    !failed &&
    progress.total != null &&
    succeeded === progress.total;
  return {
    label,
    summary,
    progress,
    pending: providerActive,
    active,
    failed,
    successful,
  };
}
