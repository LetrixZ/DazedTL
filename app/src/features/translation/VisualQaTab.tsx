import { useEffect, useState, type ReactNode } from "react";
import { api } from "../../api/client";
import type {
  TranslationJob,
  VisualQaScreen,
  VisualQaState,
} from "../../api/contracts";
import type { useAction } from "../../state/useAction";
import { ActionBar } from "../../ui/ActionBar";
import { ActionControl } from "../../ui/ActionControl";
import { ActionList, ActionRow } from "../../ui/ActionList";
import { Button } from "../../ui/Button";
import { Modal } from "../../ui/Modal";
import { PageBody } from "../../ui/PageLayout";
import { StatusPanel } from "../../ui/StatusPanel";
import {
  groupVisualQaFindings,
  visualQaDisplayState,
  visualQaSummary,
} from "./visualQaView";

export function VisualQaTab({
  projectId,
  visualQa,
  job,
  action,
  disabled,
  copy,
}: {
  projectId: string;
  visualQa: VisualQaState;
  job?: TranslationJob;
  action: ReturnType<typeof useAction>;
  disabled: boolean;
  copy: ReactNode;
}) {
  const running = job?.status === "running" || visualQa.running;
  const displayState = visualQaDisplayState(visualQa, running);
  const groups = groupVisualQaFindings(visualQa.findings);
  const [selectedScreen, setSelectedScreen] = useState<VisualQaScreen | null>(
    null,
  );
  const [compareSideBySide, setCompareSideBySide] = useState(true);
  const [captureState, setCaptureState] = useState<{
    screenId: string;
    buildUrl: string | null;
    origUrl: string | null;
    error: string;
  } | null>(null);

  useEffect(() => {
    if (!selectedScreen) return;
    let cancelled = false;
    const screenId = selectedScreen.id;
    const load = async () => {
      try {
        const buildRes = selectedScreen.buildCapture
          ? await api.translation.visualQaCapture(
              projectId,
              selectedScreen.buildCapture,
            )
          : null;
        const origRes = selectedScreen.originalCapture
          ? await api.translation.visualQaCapture(
              projectId,
              selectedScreen.originalCapture,
            )
          : null;
        if (!cancelled) {
          setCaptureState({
            screenId,
            buildUrl: buildRes?.url ?? null,
            origUrl: origRes?.url ?? null,
            error: "",
          });
        }
      } catch (err) {
        if (!cancelled) {
          setCaptureState({
            screenId,
            buildUrl: null,
            origUrl: null,
            error:
              err instanceof Error ? err.message : "Could not load capture.",
          });
        }
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [projectId, selectedScreen]);

  const activeCapture =
    selectedScreen && captureState?.screenId === selectedScreen.id
      ? captureState
      : null;
  const buildUrl = activeCapture?.buildUrl ?? null;
  const origUrl = activeCapture?.origUrl ?? null;
  const captureError = activeCapture?.error ?? "";

  const feedback = (key: string, pendingText: string) => ({
    feedbackKey: key,
    pending: action.busy && action.key === key,
    pendingText,
    error: action.key === key ? action.error : "",
    notice: action.key === key ? action.notice : "",
  });

  const openCaptureForScreen = (screenId: string) => {
    const found =
      visualQa.screens.find((s) => s.id === screenId) ||
      visualQa.screens[0] ||
      null;
    setSelectedScreen(found);
  };

  return (
    <>
      <PageBody>
        <StatusPanel
          title="Visual QA"
          state={displayState}
          progress={
            running
              ? job?.message || "Running tour…"
              : visualQaSummary(visualQa)
          }
          description={
            visualQa.unreadable
              ? "The Visual QA report could not be read. Re-run the tour."
              : !visualQa.current
                ? "The game files changed since this tour. Re-run the tour."
                : visualQa.openBlocking > 0
                  ? `${visualQa.openBlocking} blocking finding${visualQa.openBlocking === 1 ? "" : "s"} open.`
                  : "All captured screens settled with zero open blocking findings."
          }
        />

        {groups.map((group) => (
          <section key={group.kind}>
            <h4>{group.label}</h4>
            <ActionList>
              {group.items.map((item) => (
                <ActionRow
                  key={item.id}
                  title={`${item.screen}: ${item.description}`}
                  description={`${item.severity} · fix via ${item.fix} · ${item.status}${
                    item.unitIds.length
                      ? ` · ${item.unitIds.length} unit${item.unitIds.length === 1 ? "" : "s"}`
                      : ""
                  }`}
                >
                  {item.capture && (
                    <Button
                      variant="default"
                      onClick={() => openCaptureForScreen(item.screen)}
                    >
                      View capture
                    </Button>
                  )}
                </ActionRow>
              ))}
            </ActionList>
          </section>
        ))}

        {visualQa.screens.length > 0 && (
          <section>
            <h4>Captured screens</h4>
            <ActionList>
              {visualQa.screens.map((scr) => (
                <ActionRow
                  key={scr.id}
                  title={scr.label}
                  description={`${scr.width} × ${scr.height} · ${scr.autoFaults} auto fault${
                    scr.autoFaults === 1 ? "" : "s"
                  }${scr.originalCapture ? " · original compared" : ""}`}
                >
                  <Button
                    variant="default"
                    onClick={() => setSelectedScreen(scr)}
                  >
                    View capture
                  </Button>
                </ActionRow>
              ))}
            </ActionList>
          </section>
        )}

        {visualQa.gaps.length > 0 && (
          <section>
            <h4>Coverage &amp; gaps</h4>
            <ActionList>
              {visualQa.gaps.map((gap, idx) => (
                <ActionRow key={idx} title={gap} />
              ))}
            </ActionList>
          </section>
        )}
      </PageBody>

      <ActionBar feedback={null}>
        {running ? (
          <ActionControl
            label="Stop tour"
            disabled={action.busy}
            {...feedback("visual-qa-stop", "Stopping…")}
            onClick={() =>
              action.run(() => api.stop(projectId), "", "visual-qa-stop")
            }
          />
        ) : (
          <ActionControl
            label="Run tour again"
            disabled={disabled}
            {...feedback("visual-qa-rerun", "Starting…")}
            onClick={() =>
              action.run(
                () => api.translation.visualQa(projectId, "rerun"),
                "",
                "visual-qa-rerun",
              )
            }
          />
        )}
        {copy}
      </ActionBar>

      {selectedScreen && (
        <Modal
          label={selectedScreen.label}
          size="lg"
          onDismiss={() => setSelectedScreen(null)}
        >
          <div className="dialog-header">
            <h3>{selectedScreen.label}</h3>
            {selectedScreen.originalCapture && (
              <Button
                variant="default"
                onClick={() => setCompareSideBySide((v) => !v)}
              >
                {compareSideBySide ? "Build only" : "Side-by-side"}
              </Button>
            )}
          </div>
          <div className="dialog-body">
            {captureError && <p>{captureError}</p>}
            <div className="capture-compare">
              {buildUrl && (
                <div>
                  <p>Build</p>
                  <img src={buildUrl} alt={`${selectedScreen.label} build`} />
                </div>
              )}
              {compareSideBySide && origUrl && (
                <div>
                  <p>Original</p>
                  <img src={origUrl} alt={`${selectedScreen.label} original`} />
                </div>
              )}
            </div>
          </div>
          <div className="dialog-footer">
            <Button
              variant="default"
              onClick={() => setSelectedScreen(null)}
              data-autofocus
            >
              Close
            </Button>
          </div>
        </Modal>
      )}
    </>
  );
}
