import { useEffect, useState } from "react";
import { ChevronDown } from "lucide-react";
import { api } from "../../api/client";
import { messageOf } from "../../api/errors";
import type { ModelOptions, Settings } from "../../api/contracts";
import { useApplication } from "../../app/ApplicationProvider";
import { useAction } from "../../state/useAction";
import { Button } from "../../ui/Button";
import { DialogBody, DialogHeader } from "../../ui/Dialog";
import { Feedback } from "../../ui/Feedback";
import { Menu, MenuItem, MenuSearch, MenuSeparator } from "../../ui/Menu";
import { Modal } from "../../ui/Modal";
import ModelOptionsEditor from "./ModelOptionsEditor";
import { noModelList, searchModels, typedChoice } from "./modelSearch";
import { settingsSaved } from "./settingsChanges";

/** Switches the active connection in place. */
export async function saveConnection(connectionId: string) {
  const current = await api.settings();
  if (current.draft)
    throw new Error(
      "Save or discard your Settings changes before switching connections.",
    );
  await api.selectConnection(current.revision, connectionId);
  settingsSaved();
}

/** Saves another model as the active connection's. */
export async function saveModel(next: string) {
  const current = await api.settings();
  if (current.draft)
    throw new Error(
      "Save or discard your Settings changes before switching models.",
    );
  // Pages compare a saved estimate with prices DazedTL has already looked
  // up, so look them up before the switch shows there. A model without a
  // price still switches; its estimate then reads outdated.
  if (current.activeConnectionId)
    await api
      .modelDefaults(current.activeConnectionId, next)
      .catch(() => undefined);
  await api.saveSettings({
    ...current,
    values: { ...current.values, model: next },
  });
  settingsSaved();
}

function ModelSettingsDialog({ onClose }: { onClose: () => void }) {
  const application = useApplication();
  const action = useAction({ observer: application });
  const [config, setConfig] = useState<Settings | null>(null);
  const [loadError, setLoadError] = useState("");
  useEffect(() => {
    let active = true;
    api.settings().then(
      (next) => {
        if (active) setConfig(next);
      },
      (error: unknown) => {
        if (active) setLoadError(messageOf(error));
      },
    );
    return () => {
      active = false;
    };
  }, []);
  const active = config?.connections.find(
    (item) => item.id === config.activeConnectionId,
  );
  const save = () =>
    action.run(async () => {
      if (!config) return;
      if (config.draft)
        throw new Error(
          "Save or discard your Settings changes before saving model settings.",
        );
      await api.saveSettings(config);
      settingsSaved();
      onClose();
    });
  return (
    <Modal label="Model settings" onDismiss={onClose}>
      <DialogHeader title="Model settings" onClose={onClose} />
      <DialogBody>
        {!config ? (
          <p className="muted" role="status">
            {loadError || "Loading model settings…"}
          </p>
        ) : config.draft ? (
          <p className="muted">
            Settings has unsaved changes. Save or discard them in Settings
            first.
          </p>
        ) : (
          <ModelOptionsEditor
            config={config}
            connection={active}
            edit={(model: string, options: ModelOptions) =>
              setConfig((prev) =>
                prev
                  ? {
                      ...prev,
                      modelOptions: { ...prev.modelOptions, [model]: options },
                    }
                  : prev,
              )
            }
          />
        )}
        <Feedback error={action.error} />
      </DialogBody>
      <div className="dialog-actions">
        <Button variant="quiet" disabled={action.busy} onClick={onClose}>
          Cancel
        </Button>
        <Button
          variant="primary"
          disabled={!config || !!config.draft || action.busy}
          onClick={() => void save()}
        >
          {action.busy ? "Saving…" : "Save"}
        </Button>
      </div>
    </Modal>
  );
}

/**
 * Switches the active connection in place, without leaving the project.
 */
export function ConnectionMenu({
  connection,
  disabled = false,
  manage,
}: {
  connection: string;
  disabled?: boolean;
  manage?: () => void;
}) {
  const application = useApplication();
  const action = useAction({ observer: application });
  const [settings, setSettings] = useState<Settings | null>(null);
  const [loadError, setLoadError] = useState("");
  const load = () => {
    setLoadError("");
    api
      .settings()
      .then(setSettings, (error: unknown) => setLoadError(messageOf(error)));
  };
  const pending = !!settings?.draft;
  const choose = (id: string) =>
    void action.run(() => saveConnection(id), "", "connection");
  return (
    <>
      <Menu
        variant="link"
        label="API connection"
        align="start"
        title="Choose an API connection"
        disabled={disabled || action.busy}
        onOpen={load}
        trigger={
          <>
            {connection || "Choose a connection"}
            <ChevronDown size={14} aria-hidden="true" />
          </>
        }
      >
        {!settings ? (
          <p className="menu-note" role="status">
            {loadError || "Loading connections…"}
          </p>
        ) : pending ? (
          <p className="menu-note">
            Settings has unsaved changes. Save or discard them to switch
            connections here.
          </p>
        ) : (
          settings.connections.map((item) => (
            <MenuItem
              key={item.id}
              current={item.id === settings.activeConnectionId}
              disabled={item.needsSetup}
              onSelect={() => choose(item.id)}
            >
              {item.name}
              {item.needsSetup ? " (needs setup)" : ""}
            </MenuItem>
          ))
        )}
        {manage && (
          <>
            <MenuSeparator />
            <MenuItem onSelect={manage}>Manage connections…</MenuItem>
          </>
        )}
      </Menu>
      {action.key === "connection" && (
        <Feedback
          loading={action.busy}
          loadingText="Switching connection…"
          notice="Connection selected"
          error={action.error}
        />
      )}
    </>
  );
}

/**
 * Changes the active connection's model in place, so changing models mid-task
 * does not mean leaving the task. The list comes from the connection's last
 * check, and a typed model ID is accepted for models it does not list.
 */
export function ModelMenu({
  model,
  connection,
  disabled = false,
  manage,
  switchTo,
}: {
  model: string;
  connection: string;
  disabled?: boolean;
  /** Opens Settings; absent when the menu already sits there. */
  manage?: () => void;
  /** Switches in place of saveModel, for work the switch must wrap. */
  switchTo?: (model: string) => Promise<void>;
}) {
  const application = useApplication();
  const action = useAction({ observer: application });
  const [settings, setSettings] = useState<Settings | null>(null);
  const [loadError, setLoadError] = useState("");
  const [query, setQuery] = useState("");
  const [optionsOpen, setOptionsOpen] = useState(false);
  const load = () => {
    setLoadError("");
    setQuery("");
    api
      .settings()
      .then(setSettings, (error: unknown) => setLoadError(messageOf(error)));
  };
  const active = settings?.connections.find(
    (item) => item.id === settings.activeConnectionId,
  );
  const models = active?.models ?? [];
  const { typed, matches, custom } = searchModels(models, query);
  // Pending Settings edits stay theirs; the menu never overwrites them.
  const pending = !!settings?.draft;
  const choose = (next: string) =>
    void action.run(() => (switchTo ?? saveModel)(next), "", "model");
  return (
    <>
      <Menu
        variant="link"
        label="Translation model"
        align="start"
        title={`${connection} · choose a model`}
        disabled={disabled || action.busy}
        onOpen={load}
        trigger={
          <>
            {model || "Choose a model"}
            <ChevronDown size={14} aria-hidden="true" />
          </>
        }
      >
        {!settings ? (
          <p className="menu-note" role="status">
            {loadError || "Loading models…"}
          </p>
        ) : pending ? (
          <p className="menu-note">
            Settings has unsaved changes. Save or discard them to switch models
            here.
          </p>
        ) : (
          <>
            {/* The search doubles as entry for a model ID the list lacks. */}
            <MenuSearch
              label="Search or enter a model ID"
              placeholder="Search or enter a model ID…"
              value={query}
              onChange={setQuery}
              // Enter takes the one match, or the typed ID when nothing
              // matches; with several matches, arrows choose among them.
              onSubmit={
                models.includes(typed) || matches.length === 1
                  ? () => choose(models.includes(typed) ? typed : matches[0])
                  : !matches.length
                    ? () => choose(typed)
                    : undefined
              }
            />
            {matches.map((item) => (
              <MenuItem
                key={item}
                current={item === model}
                onSelect={() => choose(item)}
              >
                {item}
              </MenuItem>
            ))}
            {custom && (
              <MenuItem onSelect={() => choose(custom)}>
                {typedChoice(custom)}
              </MenuItem>
            )}
            {!models.length && !typed && (
              <p className="menu-note">
                {noModelList(active?.name || "this connection")}
              </p>
            )}
          </>
        )}
        {manage && (
          <>
            {settings &&
              !pending &&
              !switchTo &&
              settings.connections.length > 1 && (
                <>
                  <MenuSeparator />
                  {settings.connections.map((item) => (
                    <MenuItem
                      key={item.id}
                      current={item.id === settings.activeConnectionId}
                      disabled={item.needsSetup}
                      onSelect={() =>
                        void action.run(
                          () => saveConnection(item.id),
                          "",
                          "model",
                        )
                      }
                    >
                      Connection: {item.name}
                    </MenuItem>
                  ))}
                </>
              )}
            <MenuSeparator />
            <MenuItem onSelect={() => setOptionsOpen(true)}>
              Model settings…
            </MenuItem>
            <MenuItem onSelect={manage}>Manage connections…</MenuItem>
          </>
        )}
      </Menu>
      {manage && optionsOpen && (
        <ModelSettingsDialog onClose={() => setOptionsOpen(false)} />
      )}
      {action.key === "model" && (
        <Feedback
          loading={action.busy}
          loadingText="Switching model…"
          notice="Saved as your default model"
          error={action.error}
        />
      )}
    </>
  );
}
