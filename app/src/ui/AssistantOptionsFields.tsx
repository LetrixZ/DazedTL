import type { TranslationOptions } from "../api/contracts";
import { FieldRow } from "./FieldRow";

export type AssistantContext = TranslationOptions["assistant_context"];
export type AssistantParallelism = TranslationOptions["assistant_parallelism"];

/**
 * Per-project assistant context budget and subagent parallelism choices,
 * shared by Assistant-led Options and Guided Context.
 */
export function AssistantOptionsFields({
  idPrefix,
  context,
  parallelism,
  disabled = false,
  onContextChange,
  onParallelismChange,
}: {
  idPrefix: string;
  context: AssistantContext;
  parallelism: AssistantParallelism;
  disabled?: boolean;
  onContextChange: (value: AssistantContext) => void;
  onParallelismChange: (value: AssistantParallelism) => void;
}) {
  return (
    <>
      <FieldRow
        id={`${idPrefix}-assistant-context`}
        label="Assistant context"
        help="Compact uses smaller Text QA bundles, shorter worker runs, and smaller Assistant-only batches to fit models with under 100k context."
      >
        {(props) => (
          <select
            {...props}
            value={context}
            disabled={disabled}
            onChange={(event) =>
              onContextChange(event.target.value as AssistantContext)
            }
          >
            <option value="standard">Standard (200k+)</option>
            <option value="compact">Compact (&lt; 100k)</option>
          </select>
        )}
      </FieldRow>
      <FieldRow
        id={`${idPrefix}-assistant-parallelism`}
        label="Subagent parallelism"
        help="Sequential runs one subagent at a time across investigation, translation, images, and Text QA for consumer hardware."
      >
        {(props) => (
          <select
            {...props}
            value={parallelism}
            disabled={disabled}
            onChange={(event) =>
              onParallelismChange(event.target.value as AssistantParallelism)
            }
          >
            <option value="parallel">Parallel</option>
            <option value="sequential">Sequential (1 at a time)</option>
          </select>
        )}
      </FieldRow>
    </>
  );
}
