import assert from 'node:assert/strict';
import test from 'node:test';
import { importTs } from './_helper.mjs';

const { installWebGlobals } = await importTs('src/zotero/web-globals.ts');
const { LocalOnnxProvider, createModelDownloadController } = await importTs('src/engines/local-onnx.ts');

const throwingHiddenWindow = {
  appShell: {
    get hiddenDOMWindow() {
      throw new Error('Component returned failure code: 0x80004005 (NS_ERROR_FAILURE) [nsIAppShellService.hiddenDOMWindow]');
    },
  },
};

// What Zotero's plugin sandbox provides through wantGlobalProperties (see Zotero's xpcom/plugins.js).
function zoteroSandboxScope() {
  const { fetch, Request, Response, Headers, crypto } = globalThis;
  return { fetch, Request, Response, Headers, crypto };
}

test('installWebGlobals imports AbortController and ReadableStream without touching any window', () => {
  const scope = zoteroSandboxScope();
  const imported = [];
  const missing = installWebGlobals(scope, {
    importGlobalProperties(names) {
      imported.push(...names);
      for (const name of names) scope[name] = globalThis[name];
    },
    getFallbackWindow() {
      throw new Error('should not need a window');
    },
  });
  assert.deepEqual(missing, []);
  assert.deepEqual(imported.sort(), ['AbortController', 'ReadableStream']);
  assert.equal(scope.AbortController, AbortController);
  assert.equal(scope.AbortSignal, AbortSignal);
  assert.ok(scope.AbortSignal.abort().aborted);
});

test('installWebGlobals is a no-op when every global already exists', () => {
  const scope = { ...zoteroSandboxScope(), AbortController, AbortSignal, ReadableStream };
  const missing = installWebGlobals(scope, {
    importGlobalProperties() { throw new Error('should not import'); },
    getFallbackWindow() { throw new Error('should not need a window'); },
  });
  assert.deepEqual(missing, []);
});

test('installWebGlobals falls back to the main window when import is unavailable', () => {
  const scope = zoteroSandboxScope();
  const mainWindow = { AbortController, ReadableStream };
  const missing = installWebGlobals(scope, {
    importGlobalProperties() { throw new Error('unsupported'); },
    getFallbackWindow: () => mainWindow,
  });
  assert.deepEqual(missing, []);
  assert.equal(scope.AbortController, AbortController);
  assert.equal(scope.AbortSignal, AbortSignal);
});

test('installWebGlobals survives a throwing hidden window and reports what is missing', (t) => {
  const saved = { Services: globalThis.Services, Zotero: globalThis.Zotero, Components: globalThis.Components };
  t.after(() => Object.assign(globalThis, saved));
  globalThis.Services = throwingHiddenWindow;
  globalThis.Zotero = { getMainWindow: () => null };
  globalThis.Components = { utils: { importGlobalProperties() { throw new Error('unsupported'); } } };

  const scope = zoteroSandboxScope();
  const missing = installWebGlobals(scope);
  assert.deepEqual(missing.sort(), ['AbortController', 'AbortSignal', 'ReadableStream']);
});

test('LocalOnnxProvider does not read the hidden window when constructed or downloading', async (t) => {
  const saved = globalThis.Services;
  t.after(() => { globalThis.Services = saved; });
  globalThis.Services = throwingHiddenWindow;

  const provider = new LocalOnnxProvider({
    dataDir: '/tmp/zv-test',
    workerScriptUrl: 'resource://zotero-vectorize-workers/onnx-worker.mjs',
    fs: {
      exists: async () => false,
      readBytes: async () => new Uint8Array(),
      readUTF8: async () => '',
      writeBytes: async () => {},
      writeUTF8: async () => {},
      makeDir: async () => {},
      move: async () => {},
      remove: async () => {},
      join: (...parts) => parts.join('/'),
    },
  });
  assert.equal(provider.engine, 'local-onnx');
  const controller = createModelDownloadController();
  assert.equal(controller.signal.aborted, false);
});
