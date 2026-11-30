// Zotero's plugin sandbox exposes fetch (with Request/Response/Headers) and crypto, but not
// AbortController, AbortSignal, or ReadableStream. Model downloads and the MCP SDK need all of them.
//
// Do not read these from Services.appShell.hiddenDOMWindow: since Zotero 8 (Firefox 140) the hidden
// window only exists on macOS, and reading it on Windows/Linux throws NS_ERROR_FAILURE.

const WEB_GLOBALS = ['fetch', 'Request', 'Response', 'Headers', 'crypto', 'AbortController', 'ReadableStream'] as const;
type WebGlobal = (typeof WEB_GLOBALS)[number];

// Names accepted by Cu.importGlobalProperties(); "fetch" also defines Request, Response, and Headers.
const IMPORT_NAMES: Record<WebGlobal, string> = {
  fetch: 'fetch',
  Request: 'fetch',
  Response: 'fetch',
  Headers: 'fetch',
  crypto: 'crypto',
  AbortController: 'AbortController',
  ReadableStream: 'ReadableStream',
};

export interface WebGlobalsDeps {
  /** Defines the named globals on the calling sandbox, like Cu.importGlobalProperties(). */
  importGlobalProperties?: (names: string[]) => void;
  /** Returns a window to copy any still-missing globals from, or null. */
  getFallbackWindow?: () => any;
}

function defaultImportGlobalProperties(names: string[]): void {
  Components.utils.importGlobalProperties(names);
}

function defaultFallbackWindow(): any {
  try {
    const win = Zotero.getMainWindow?.();
    if (win) return win;
  } catch { /* fall through */ }
  try {
    // Only macOS still has a hidden window; elsewhere this throws NS_ERROR_FAILURE.
    return Services.appShell.hiddenDOMWindow;
  } catch {
    return null;
  }
}

/**
 * Makes the web platform globals this plugin relies on available on `scope` (the plugin sandbox).
 * Safe to call more than once. Returns the names that are still unavailable.
 */
export function installWebGlobals(scope: any = globalThis, deps: WebGlobalsDeps = {}): string[] {
  // Check presence with `in` rather than reading: some runtimes define these as lazy getters.
  const missing = () => WEB_GLOBALS.filter((name) => !(name in scope));

  let names: string[] = missing();
  if (names.length) {
    try {
      (deps.importGlobalProperties ?? defaultImportGlobalProperties)([...new Set(names.map((n) => IMPORT_NAMES[n as WebGlobal]))]);
    } catch { /* fall back to a window below */ }
    names = missing();
  }

  if (names.length) {
    const win = (deps.getFallbackWindow ?? defaultFallbackWindow)();
    if (win) {
      for (const name of names) {
        if (win[name] !== undefined) scope[name] = win[name];
      }
    }
    names = missing();
  }

  // AbortSignal cannot be imported on its own, but every controller carries one.
  if (!('AbortSignal' in scope) && typeof scope.AbortController === 'function') {
    try {
      scope.AbortSignal = new scope.AbortController().signal.constructor;
    } catch { /* reported below */ }
  }
  if (!('AbortSignal' in scope)) names.push('AbortSignal');
  return names;
}
