import type {
  ActivityJob,
  AssistantTaskKind,
  Job,
  ProjectActivity,
  TranslationJob,
  WorkspaceSnapshot,
} from "../api/contracts.ts";
import {
  type AssistantSources,
  assistantSources,
  assistantTaskTitles,
  copiedTaskStandings,
} from "../features/assistant/assistantTasks.ts";
import {
  historyMode,
  historyOutcome,
  historyPhase,
} from "../features/guided/historyView.ts";
import {
  approvableQuote,
  attemptJobs,
  estimateOutdated,
} from "../features/translation/apiRun.ts";
import { finalCheckOpen } from "../features/guided/qaView.ts";
import {
  assistantRunState,
  stopLine,
} from "../features/translation/assistantPhases.ts";
import { displayLabels } from "../ui/displayStatus.ts";
import { sentence } from "../ui/displayText.ts";
import { launchLook } from "../features/translation/launchLooks.ts";

/** Work that ends sooner than this ended while the user was watching. */
export const WATCHED_MS = 10_000;
/** A step that starts this soon after another, such as Set up's next, continues its work. */
export const FOLLOW_MS = 4_000;

/** Something to come back to the window for, in one open or background game. */
export interface WorkAlert {
  /** Deterministic key for cross-tab/phone deduplication. */
  key?: string;
  /** The game's name. */
  title: string;
  /** What happened, what needs the user first. */
  lines: string[];
}

type Phase = "working" | "waiting" | "ended";

/** App work the user started and may be waiting on. */
interface Work {
  id: string;
  phase: Phase;
  created?: string;
  /** "Back up original game · Finished", or for a run, what it waits for. */
  text: string;
  failed: boolean;
  /** Waiting is the user's turn; work another line covers says nothing. */
  silentWait?: boolean;
}

/** Work whose turn is the user's: it waits, and nothing else covers why. */
const userTurn = (item: Work) => item.phase === "waiting" && !item.silentWait;

/** A Guided run or estimate in the words the Runs list uses. */
function guidedRun(job: Job): Work {
  const outcome = historyOutcome(job);
  return {
    id: job.id,
    // Waiting runs wait for a cost or name approval.
    phase:
      job.status === "waiting"
        ? "waiting"
        : ["ready", "running"].includes(job.status)
          ? "working"
          : "ended",
    created: job.created,
    text:
      job.mode === "estimate"
        ? `${historyPhase(job)} · ${outcome.label}`
        : `${historyPhase(job)} · ${historyMode(job)} · ${outcome.label}`,
    failed: ["failed", "stopped", "canceled", "missing", "review"].includes(
      outcome.kind,
    ),
  };
}

/**
 * A step or app-held run. A held run waits at its provider while "waiting"
 * and for the user's approval while "ready", which the estimate line says.
 */
function operation(job: {
  id: string;
  label?: string;
  status: string;
  created?: string;
}): Work {
  return {
    id: job.id,
    phase: ["running", "waiting"].includes(job.status)
      ? "working"
      : job.status === "ready"
        ? "waiting"
        : "ended",
    created: job.created,
    text: `${job.label || "Work"} · ${
      job.status === "complete" ? "Finished" : sentence(job.status)
    }`,
    failed: job.status !== "complete",
    silentWait: true,
  };
}

/**
 * The open game's work that the user starts and then waits for. In Guided
 * and Manual that is every run and step; an Assistant-led game's helper
 * steps are its assistant's, so only API runs and Start over count there.
 */
function userWork(snapshot: WorkspaceSnapshot, projectId: string): Work[] {
  const method = snapshot.application.project?.method;
  const translation =
    snapshot.translation?.projectId === projectId ? snapshot.translation : null;
  // A look at the game is the assistant's tool, which no screen shows, so
  // it is no work to call the user back for, whether it ended or gave way.
  const jobs: TranslationJob[] = (translation?.jobs || []).filter(
    (job) => !launchLook(job),
  );
  if (method === "len")
    return jobs
      .filter((job) =>
        job.kind === "translation"
          ? job.mode !== "agent"
          : job.action === "start_over",
      )
      .map(operation);
  if (method === "manual") return jobs.map(operation);
  if (method !== "guided") return [];
  const guided =
    snapshot.guided?.projectId === projectId ? snapshot.guided : null;
  const runs = new Map<string, Job>();
  for (const job of [
    guided?.run,
    ...(guided?.runs || []),
    ...Object.values(guided?.estimates || {}).map((value) => value?.job),
    ...Object.values(guided?.phaseRuns || {}),
  ])
    if (job) runs.set(job.id, job);
  return [
    ...jobs.map(operation),
    ...(guided?.operations || []).map(operation),
    ...[...runs.values()].map(guidedRun),
  ];
}

/** One thing a project waits on, and whether it only reports work that ended. */
interface Need {
  /** What notifications say about it. */
  text: string;
  /** Only an outcome to report, with nothing to do: the tab's mark leaves it out. */
  outcome?: boolean;
}

/** What waits on the user while nobody in the app works on it, by key. */
function needs(snapshot: WorkspaceSnapshot, projectId: string) {
  const found = new Map<string, Need>();
  const translation =
    snapshot.translation?.projectId === projectId ? snapshot.translation : null;
  if (snapshot.application.project?.method === "len" && translation) {
    const progress = translation.progress;
    const guided =
      snapshot.guided?.projectId === projectId ? snapshot.guided : null;
    const stop = translation.assistantStopped;
    const state = assistantRunState(
      progress,
      true,
      !!guided && finalCheckOpen(guided),
      stop,
    );
    if (stop)
      found.set(`stopped:${stop.phase}:${stop.reason}`, {
        text: stopLine(stop),
      });
    else if (state === "blocked")
      found.set(`blocked:${progress!.blocker}`, {
        text: `Your assistant needs you: ${progress!.blocker}`,
      });
    if (state === "done")
      found.set("done", {
        text: "Your assistant finished the translation",
        outcome: true,
      });
  }
  // An estimate waiting for its approval is the user's turn whichever method
  // holds it, as a background project's summary already reports it.
  if (translation)
    for (const job of attemptJobs(translation))
      if (job.kind === "translation" && approvableQuote(job))
        if (!estimateOutdated(job))
          found.set(`quote:${job.id}`, {
            text: "An API estimate waits for your approval",
          });
  const qa =
    snapshot.guided?.projectId === projectId
      ? snapshot.guided.readiness.qa
      : null;
  if (qa?.current && !qa.applied)
    for (const question of qa.questions)
      if (!question.choice) found.set(`qa:${question.id}`, { text: "" });
  return found;
}

function activityOperation(job: ActivityJob): Work {
  return {
    id: job.id,
    phase: ["running", "waiting"].includes(job.status)
      ? "working"
      : job.status === "ready"
        ? "waiting"
        : "ended",
    created: job.created,
    text: `${job.label || "Work"} · ${
      job.status === "complete" ? "Finished" : sentence(job.status)
    }`,
    failed: job.status !== "complete",
    silentWait: job.kind !== "guided",
  };
}

function activityWork(entry: ProjectActivity): Work[] {
  if (entry.method === "len")
    return entry.jobs
      .filter((job) =>
        job.kind === "translation"
          ? job.mode !== "agent"
          : job.action === "start_over",
      )
      .map(activityOperation);
  if (entry.method === "manual" || entry.method === "guided")
    return entry.jobs.map(activityOperation);
  return [];
}

function activityNeeds(entry: ProjectActivity) {
  const found = new Map<string, Need>();
  if (entry.method === "len" && entry.progress) {
    if (entry.progress.blocker)
      found.set(`blocked:${entry.progress.blocker}`, {
        text: `Your assistant needs you: ${entry.progress.blocker}`,
      });
    else if (entry.progress.done)
      found.set("done", {
        text: "Your assistant finished the translation",
        outcome: true,
      });
  }
  for (const job of entry.jobs) {
    if (job.awaitingQuote)
      found.set(`quote:${job.id}`, {
        text: "An API estimate waits for your approval",
      });
  }
  return found;
}

/**
 * Whether the open project waits on the user right now, which marks its tab:
 * what alerts call the user back for, less work that only ended, since that
 * leaves nothing to do and would keep the mark lit. A run that waits for a
 * cost or name approval counts, as the alert for it would.
 */
export function waitsOnUser(snapshot: WorkspaceSnapshot): boolean {
  const project = snapshot.application.project;
  if (!project?.available) return false;
  for (const need of needs(snapshot, project.id).values())
    if (!need.outcome) return true;
  return userWork(snapshot, project.id).some(userTurn);
}

/** How a stretch of work ended: its problems, then the step it ended with. */
function outcome(ended: Work[]) {
  const lines = ended.filter((item) => item.failed).map((item) => item.text);
  const final = ended.at(-1);
  if (final && !final.failed) lines.push(final.text);
  return lines;
}

class ProjectAlertTracker {
  phases = new Map<string, Phase>();
  stretch: { since: number; last: number; ended: Work[] } | null = null;
  needs = new Set<string>();
  copied = new Map<AssistantTaskKind, string>();

  observe(
    fresh: boolean,
    projectId: string,
    title: string,
    items: Work[],
    found: Map<string, Need>,
    sources: AssistantSources,
    now: number,
  ): WorkAlert | null {
    const first: string[] = [];
    const last: string[] = [];
    const triggerKeys: string[] = [];

    const working = items.filter((item) => item.phase === "working");
    let turn = false;
    for (const item of items) {
      if (this.phases.get(item.id) !== "working" || !this.stretch) continue;
      if (item.phase === "ended") {
        // It ran until it was seen to end.
        this.stretch.ended.push(item);
        this.stretch.last = now;
      } else if (userTurn(item) && now - this.stretch.since >= WATCHED_MS) {
        first.push(item.text);
        triggerKeys.push(`wait:${item.id}`);
        turn = true;
      }
    }
    this.phases = new Map(items.map((item) => [item.id, item.phase]));
    // Waiting is the user's turn; what follows an approval is new work.
    if (turn) this.stretch = null;
    if (working.length) {
      // Work running when a game is first observed started when it was made.
      const made = fresh
        ? working
            .map((item) => Date.parse(item.created || ""))
            .filter((time) => !Number.isNaN(time))
        : [];
      this.stretch ??= { since: Math.min(now, ...made), last: now, ended: [] };
      this.stretch.last = now;
    } else if (this.stretch && now - this.stretch.last >= FOLLOW_MS) {
      if (this.stretch.last - this.stretch.since >= WATCHED_MS) {
        last.push(...outcome(this.stretch.ended));
        for (const item of this.stretch.ended)
          triggerKeys.push(`end:${item.id}`);
      }
      this.stretch = null;
    }

    const questions = [...found.keys()].filter(
      (key) => key.startsWith("qa:") && !this.needs.has(key),
    ).length;
    if (!fresh) {
      for (const [key, need] of found)
        if (need.text && !this.needs.has(key)) {
          first.push(need.text);
          triggerKeys.push(`need:${key}`);
        }
      if (questions) {
        first.push(
          `Text QA has ${questions.toLocaleString()} new ${
            questions === 1 ? "question" : "questions"
          } for you`,
        );
        triggerKeys.push(`qa:${questions}`);
      }
    }
    this.needs = new Set(found.keys());

    const copied = new Map<AssistantTaskKind, string>();
    for (const task of copiedTaskStandings(sources)) {
      if (task.state === "waiting") {
        copied.set(task.kind, task.copiedAt);
        continue;
      }
      // Text QA's questions have their own line.
      if (
        this.copied.get(task.kind) !== task.copiedAt ||
        task.state === "idle" ||
        (task.kind === "qa" && task.state === "needs_review")
      )
        continue;
      const label = assistantTaskTitles[task.kind];
      if (task.state === "finished")
        last.push(`Your assistant finished ${label}`);
      else first.push(`${label} · ${task.detail || displayLabels[task.state]}`);
      triggerKeys.push(`task:${task.kind}:${task.state}:${task.copiedAt}`);
    }
    this.copied = copied;

    const lines = [...first, ...last];
    return lines.length
      ? { key: `${projectId}:${triggerKeys.join(",")}`, title, lines }
      : null;
  }
}

/**
 * Watches observations for moments the user would come back for across the
 * open project and any active background projects.
 */
export class WorkAlerts {
  private trackers = new Map<string, ProjectAlertTracker>();

  observe(snapshot: WorkspaceSnapshot, now: number): WorkAlert | null {
    const all = this.observeAll(snapshot, now);
    if (!all.length) return null;
    return { title: all[0].title, lines: all[0].lines };
  }

  observeAll(snapshot: WorkspaceSnapshot, now: number): WorkAlert[] {
    const seen = new Set<string>();
    const alerts: WorkAlert[] = [];

    const project = snapshot.application.project;
    if (project?.available) {
      seen.add(project.id);
      let tracker = this.trackers.get(project.id);
      const fresh = !tracker;
      if (!tracker) {
        tracker = new ProjectAlertTracker();
        this.trackers.set(project.id, tracker);
      }
      const alert = tracker.observe(
        fresh,
        project.id,
        project.name,
        userWork(snapshot, project.id),
        needs(snapshot, project.id),
        assistantSources(snapshot)!,
        now,
      );
      if (alert) alerts.push(alert);
    }

    for (const entry of snapshot.application.activity ?? []) {
      if (seen.has(entry.projectId)) continue;
      seen.add(entry.projectId);
      let tracker = this.trackers.get(entry.projectId);
      const fresh = !tracker;
      if (!tracker) {
        tracker = new ProjectAlertTracker();
        this.trackers.set(entry.projectId, tracker);
      }
      const alert = tracker.observe(
        fresh,
        entry.projectId,
        entry.name,
        activityWork(entry),
        activityNeeds(entry),
        { records: entry.assistantTasks },
        now,
      );
      if (alert) alerts.push(alert);
    }

    for (const id of this.trackers.keys()) {
      if (!seen.has(id)) this.trackers.delete(id);
    }
    return alerts;
  }
}
