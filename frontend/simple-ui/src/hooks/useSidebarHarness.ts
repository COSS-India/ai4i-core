import { useCallback, useSyncExternalStore } from "react";

/**
 * Harness mode: on, the sidebar shows only the Harness section (Agents, Tools,
 * Skills), and is the default; off, it shows every other section and hides Harness.
 */
export const SIDEBAR_HARNESS_STORAGE_KEY = "ai4i.sidebarHarnessMode";

const listeners = new Set<() => void>();
/** Used when localStorage is unavailable, so the switch still works for this page. */
let memoryOn = true;

function readHarnessOn(): boolean {
  try {
    // On unless the user has turned it off.
    return window.localStorage.getItem(SIDEBAR_HARNESS_STORAGE_KEY) !== "false";
  } catch {
    return memoryOn;
  }
}

function subscribe(onChange: () => void): () => void {
  listeners.add(onChange);
  // Other tabs changing the setting.
  window.addEventListener("storage", onChange);
  return () => {
    listeners.delete(onChange);
    window.removeEventListener("storage", onChange);
  };
}

/** Persist whether the sidebar is in Harness mode. */
export function useSidebarHarness() {
  // The server render always uses the default (on); the stored value applies after hydration.
  const harnessOn = useSyncExternalStore(subscribe, readHarnessOn, () => true);

  const toggleHarness = useCallback(() => {
    const next = !readHarnessOn();
    memoryOn = next;
    try {
      window.localStorage.setItem(SIDEBAR_HARNESS_STORAGE_KEY, String(next));
    } catch {
      /* ignore quota / private mode */
    }
    listeners.forEach((notify) => notify());
  }, []);

  return { harnessOn, toggleHarness };
}
