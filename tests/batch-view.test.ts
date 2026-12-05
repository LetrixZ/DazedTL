import assert from "node:assert/strict";
import test from "node:test";
import type { Job } from "../app/src/api/contracts.ts";
import {
  canAcceptResults,
  canRetrySaving,
  canReapplyRun,
} from "../app/src/features/guided/batchView.ts";

test("interrupted Batch work stays recoverable and only intact output reapplies", () => {
  const batch = {
    id: "provider",
    status: "in_progress",
    total: 10,
    counts: {},
  };
  const paused = {
    id: "run",
    mode: "batch",
    status: "stopped",
    phase: "poll_status",
    process: { batches: [batch], retryBlocked: true, errors: [] },
  } as Job;
  const completed = {
    ...paused,
    id: "finished",
    status: "complete",
    process: {
      ...paused.process!,
      retryBlocked: false,
      batches: [{ ...batch, status: "completed" }],
    },
  };
  const saved = {
    ...completed,
    outputs: { "Items.json": "retained" },
    outputsAvailable: true,
  };
  assert.equal(canReapplyRun(saved), true);
  assert.equal(canReapplyRun({ ...saved, mode: "translate" }), true);
  for (const unavailable of [
    { ...saved, status: "running" },
    { ...saved, outputsAvailable: false },
    { ...saved, outputs: {} },
    { ...saved, temporary: true },
    { ...saved, mode: "estimate" },
  ]) {
    assert.equal(canReapplyRun(unavailable), false);
  }
  assert.equal(canRetrySaving(paused), false);
  const collected = {
    ...paused,
    process: {
      ...paused.process!,
      resultsCollected: true,
      received: 1,
      monitoring: {
        state: "save_error" as const,
        message: "Local processing failed",
      },
      batches: [{ ...batch, status: "cancelled" }],
    },
  };
  assert.equal(canRetrySaving(collected), true);
  assert.equal(
    canRetrySaving({
      ...collected,
      process: { ...collected.process, remaining: 445 },
    }),
    false,
  );
  assert.equal(
    canRetrySaving({
      ...collected,
      process: { ...collected.process, received: 0 },
    }),
    false,
  );
  assert.equal(canRetrySaving({ ...collected, status: "running" }), false);
  assert.equal(
    canRetrySaving({
      ...collected,
      process: { ...collected.process, resultsCollected: false },
    }),
    false,
  );
  assert.equal(
    canRetrySaving({
      ...collected,
      process: {
        ...collected.process,
        monitoring: { state: "monitoring", message: "" },
      },
    }),
    false,
  );
});

test("A Batch run offers accepting its results only when some finished and some did not", () => {
  const done = {
    id: "done",
    status: "completed",
    total: 2,
    counts: { succeeded: 2 },
  };
  const busy = { id: "busy", status: "in_progress", total: 3, counts: {} };
  const run = (batches: (typeof done)[], extra = {}) =>
    ({
      id: "run",
      mode: "batch",
      status: "running",
      process: { batches, errors: [], ...extra },
    }) as unknown as Job;
  assert.equal(canAcceptResults(run([done, busy])), true);
  // Every Batch ended with every request translated: the run saves itself.
  assert.equal(canAcceptResults(run([done])), false);
  // Requests never sent, or failed ones, are left out too.
  assert.equal(canAcceptResults(run([done], { remaining: 4 })), true);
  assert.equal(
    canAcceptResults(run([{ ...done, counts: { succeeded: 1, errored: 1 } }])),
    true,
  );
  // Nothing finished yet, or already accepted or collected.
  assert.equal(canAcceptResults(run([busy])), false);
  assert.equal(
    canAcceptResults(run([done, busy], { resultsAccepted: true })),
    false,
  );
  assert.equal(
    canAcceptResults(run([done, busy], { resultsCollected: true })),
    false,
  );
  // Results collected before every request was sent wait for accepting.
  assert.equal(
    canAcceptResults(run([done], { resultsCollected: true, remaining: 4 })),
    true,
  );
  // A save that failed only on requests the provider ended with an error
  // saves the rest once accepted; a complete run never offers it.
  const failedSave = { resultsCollected: true, providerFailed: 1 };
  assert.equal(
    canAcceptResults({ ...run([done], failedSave), status: "failed" }),
    true,
  );
  assert.equal(
    canAcceptResults({ ...run([done], failedSave), status: "complete" }),
    false,
  );
  assert.equal(
    canAcceptResults(
      run([done], { ...failedSave, providerFailed: 0, remaining: 0 }),
    ),
    false,
  );
});
