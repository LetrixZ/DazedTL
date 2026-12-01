import {
  createContext,
  useContext,
  useEffect,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { api } from "../api/client";
import { onMutation } from "../api/transport";
import { ApplicationStore } from "./applicationStore";
import { notify } from "./notifications";
import { WorkAlerts } from "./workAlerts";
import { flushDrafts } from "../state/leaveGuards";

const TAB_PROJECT_KEY = "dazedtl:tab-project";

function initialTabProject(): string | undefined {
  if (!window.dazedtl.web) return undefined;
  const fromUrl = new URLSearchParams(location.search).get("project");
  if (fromUrl) return fromUrl;
  return sessionStorage.getItem(TAB_PROJECT_KEY) || undefined;
}

function syncTabProject(projectId: string | null) {
  if (!window.dazedtl.web) return;
  if (projectId) sessionStorage.setItem(TAB_PROJECT_KEY, projectId);
  else sessionStorage.removeItem(TAB_PROJECT_KEY);
  const url = new URL(location.href);
  if (projectId) url.searchParams.set("project", projectId);
  else url.searchParams.delete("project");
  const next = url.pathname + url.search + url.hash;
  if (next !== location.pathname + location.search + location.hash)
    history.replaceState(null, "", next);
}

const Context = createContext<ApplicationStore | null>(null);
export function ApplicationProvider({ children }: { children: ReactNode }) {
  const [store] = useState(
    () =>
      new ApplicationStore({
        snapshot: api.snapshot,
        onMutation,
        onStopped: (handler) => window.dazedtl.onStopped(handler),
        onFocus: (handler) => {
          const visible = () => {
            if (document.visibilityState === "visible") handler();
          };
          window.addEventListener("focus", handler);
          document.addEventListener("visibilitychange", visible);
          return () => {
            window.removeEventListener("focus", handler);
            document.removeEventListener("visibilitychange", visible);
          };
        },
        recheck: api.recheck,
        navigationStorage: {
          getItem: (key) => window.localStorage.getItem(key),
          setItem: (key, value) => window.localStorage.setItem(key, value),
        },
        initialProjectId: initialTabProject(),
        onProjectPin: syncTabProject,
      }),
  );
  // Observations reach the alerts as they arrive, whether or not the window
  // is drawing.
  useEffect(() => {
    const alerts = new WorkAlerts();
    return store.subscribe(() => {
      const { snapshot } = store.getSnapshot();
      if (!snapshot) return;
      for (const alert of alerts.observeAll(snapshot, Date.now()))
        notify(alert).catch(() => undefined);
    });
  }, [store]);
  useEffect(() => {
    store.start();
    const close = window.dazedtl.onClose(
      async () => {
        document.body.inert = true;
        await flushDrafts();
      },
      () => {
        document.body.inert = false;
      },
    );
    return () => {
      close();
      document.body.inert = false;
      store.stop();
    };
  }, [store]);
  return <Context.Provider value={store}>{children}</Context.Provider>;
}
export function useApplication() {
  const store = useContext(Context);
  if (!store) throw new Error("ApplicationProvider is required.");
  const value = useSyncExternalStore(store.subscribe, store.getSnapshot);
  return {
    ...value,
    refresh: store.refresh,
    mark: store.mark,
    settle: store.settle,
    navigate: store.navigate,
    navigateGuided: store.navigateGuided,
    pinProject: store.pinProject,
    clearError: store.clearError,
  };
}
