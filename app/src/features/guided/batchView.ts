import type { Job } from "../../api/contracts.ts";
import { providerBatchActive, terminalBatch } from "./translationView.ts";

const batchCount = (value: unknown): number | undefined =>
  typeof value === "number" && Number.isSafeInteger(value) && value >= 0
    ? value
    : undefined;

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
 * A Batch run's controls, one definition for its run strip and its row in the
 * Runs list: the provider Batches it can cancel, whether one cannot be, its
 * OpenRouter queue of unsent requests, and the collection to retry, by its
 * label.
 */
export function batchControls(job: Job) {
  const batches = job.process?.batches || [];
  const remaining = job.process?.remaining ?? 0;
  return {
    cancellable: batches.filter(
      (batch) =>
        batch.canCancel !== false &&
        providerBatchActive(batch.status) &&
        !["cancelling", "canceling"].includes(batch.status),
    ),
    uncancellable: batches.some(
      (batch) => batch.canCancel === false && providerBatchActive(batch.status),
    ),
    queue:
      batches.some((batch) => batch.provider === "openrouter") && remaining > 0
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
