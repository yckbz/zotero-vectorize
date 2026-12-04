import type {
  EngineHealthStatus,
  IndexedChunkRecord,
  IndexProgress,
  PluginConfig,
  SearchMode,
  SearchResponse,
  StoreStats,
} from '../types/vectorize.ts';
import type { ZoteroItem } from '../types/zotero.d.ts';
import type { DownloadProgressInfo } from '../engines/local-onnx.ts';
import { createModelDownloadController, LocalOnnxProvider, ONNX_WORKER_RESOURCE } from '../engines/local-onnx.ts';
import { OllamaEmbeddingProvider } from '../engines/ollama.ts';
import { ProviderManager } from '../engines/factory.ts';
import type { EmbeddingProvider } from '../engines/provider.ts';
import { VectorSearchIndex } from '../core/search-engine.ts';
import { extractTopicSuggestionsAsync, type TopicSourceItem } from '../core/topic-suggestions.ts';
import { embeddingSettings, resolveEmbeddingProfile, type EmbeddingProfile } from './embedding-profile.ts';
import { extractItemMetadata, isIndexableRegularItem } from './extractor.ts';
import { rotateBackups } from '../core/compat-json.ts';
import { effectiveHybridWeight, observeConfigChanges, readPluginConfig, writePluginConfig } from './config.ts';
import { VectorStore } from './vector-store.ts';
import { BackgroundIndexer } from './indexer.ts';
import { IndexSync } from './index-sync.ts';
import { getStrings } from './i18n.ts';
import { syncSearchConfig, type SyncHeader } from './sync-snapshot.ts';
import { hasPassageLayout } from '../core/chunker.ts';

const ENGINE_SETTINGS = [
  'engine', 'localModelId', 'localModelDir', 'localMaxSeqLength', 'ollamaUrl', 'ollamaModel',
  'openaiBaseUrl', 'openaiApiKey', 'openaiModel', 'openaiDimensions', 'openaiBatchSize',
] as const satisfies readonly (keyof PluginConfig)[];
const STARTUP_SCAN_DELAY_MS = 3500;

interface SearchOptions {
  mode?: SearchMode;
  filterItemIDs?: Set<number> | null;
  topK?: number;
  /** Ranks by the query words alone, without embedding the query. */
  keywordOnly?: boolean;
  signal?: AbortSignal;
}

interface PendingOllamaModel {
  settings: string;
  retryDelayMs: number;
  timer?: ReturnType<typeof setTimeout>;
  probe?: Promise<void>;
}

interface VerifiedOllamaModel {
  provider: EmbeddingProvider;
  profile: EmbeddingProfile;
}

function passagePageKey(chunk: IndexedChunkRecord): string {
  return `${chunk.attachmentID}:${chunk.attachmentKey}:${chunk.pageIndex}`;
}

/**
 * Whether the shared index can stand in for an item's local passages. A local passage must stay searchable on
 * the same page, including its semantic representation, so local pages missing from a shorter shared index keep
 * the item local. Passages are compared text for text when that comparison means something; different
 * boundaries never match, so other passages are covered by their page instead.
 * - A local passage without a vector adds no semantic signal. Any shared passage with a vector on its page covers
 *   it, even when the page is only partly embedded: the page text stays searchable by its words either way.
 * - A local passage with a vector, cut under another passage layout than the shared index, needs every shared
 *   passage on its page to have a vector. On a partly embedded page its text may sit in a passage that semantic
 *   search cannot reach, while the local item still has its own vectors.
 */
function coversLocalPassages(
  local: readonly IndexedChunkRecord[], shared: readonly IndexedChunkRecord[],
  layout: { chunkSize: number; chunkOverlap: number }
): boolean {
  if (!local.length) return true;

  const passagesByPage = new Map<string, Map<string, boolean>>();
  const embeddedPages = new Set<string>();
  const partlyEmbeddedPages = new Set<string>();
  for (const chunk of shared) {
    const key = passagePageKey(chunk);
    const passages = passagesByPage.get(key) ?? new Map<string, boolean>();
    passages.set(chunk.text, chunk.vector !== null || passages.get(chunk.text) === true);
    passagesByPage.set(key, passages);
    (chunk.vector ? embeddedPages : partlyEmbeddedPages).add(key);
  }
  return local.every((chunk) => {
    const key = passagePageKey(chunk);
    const vectorized = passagesByPage.get(key)?.get(chunk.text);
    if (vectorized !== undefined && (!chunk.vector || vectorized)) return true;
    if (!chunk.vector) return embeddedPages.has(key);
    // Chunks built in memory carry no key and keep the exact comparison.
    const stale = chunk.chunkingKey !== undefined && !hasPassageLayout(chunk.chunkingKey, layout);
    return stale && embeddedPages.has(key) && !partlyEmbeddedPages.has(key);
  });
}

export class VectorizeService {
  readonly store: VectorStore;
  readonly searchIndex = new VectorSearchIndex();
  readonly providerManager: ProviderManager;
  readonly indexer: BackgroundIndexer;
  readonly indexSync: IndexSync;
  /** The running plugin version Zotero passed to startup(), or an empty string when unknown. */
  readonly version: string;
  private config: PluginConfig;
  private stopConfigObserver: (() => void) | null = null;
  private queryVectorCache = new Map<string, { fp: string; vec: Float32Array }>();
  private indexUpdateListeners = new Set<() => void>();
  /** Counts index changes; library topics computed at an older revision are out of date. */
  private topicRevision = 0;
  /** Library topics, computed on first use after each index change, and the computation in progress. */
  private libraryTopics: { revision: number; topics: string[] } | null = null;
  private libraryTopicsTask: { revision: number; topics: Promise<string[]> } | null = null;
  private initialized = false;
  private shuttingDown = false;
  private maintenance = Promise.resolve();
  private indexReadBarrier = Promise.resolve();
  private indexGeneration = 0;
  private initPromise: Promise<void> | null = null;
  private pendingOllama: PendingOllamaModel | null = null;
  private startupScanAt = 0;
  private modelDownload: {
    controller: AbortController; done: Promise<void>; settings: string; startedActive: boolean;
  } | null = null;

  constructor(options: { rootURI: string; dataDir: string; version?: string }) {
    this.version = options.version ?? '';
    this.config = readPluginConfig();
    this.store = new VectorStore(options.dataDir);
    this.providerManager = new ProviderManager({
      dataDir: options.dataDir,
      workerScriptUrl: `resource://${ONNX_WORKER_RESOURCE}/onnx-worker.mjs`,
    });
    this.indexSync = new IndexSync({
      store: this.store,
      getConfig: () => this.config,
      getProgress: () => this.indexer.getProgress(),
      isWaitingForOllama: () => this.pendingOllama !== null,
      createProvider: (config) => this.providerManager.createProvider(config),
      onUpdate: () => {
        this.indexGeneration++;
        this.notifyIndexUpdated();
      },
      onLocalAvailable: () => {
        if (this.config.engine === 'ollama') {
          void this.scheduleOllamaStartupScan(100).catch((error) => Zotero.logError(error));
        } else {
          this.indexer.scheduleStartupScan(100);
        }
      },
    });
    this.indexer = new BackgroundIndexer({
      getConfig: () => this.getConfig(),
      getProvider: () => this.getProvider(),
      store: this.store,
      searchIndex: this.searchIndex,
      shouldAutoIndex: (libraryID) => this.indexSync.shouldAutoIndex(libraryID),
      onItemIndexed: () => this.notifyIndexUpdated(),
    });
  }

  subscribeIndexUpdates(cb: () => void): () => void {
    this.indexUpdateListeners.add(cb);
    return () => {
      this.indexUpdateListeners.delete(cb);
    };
  }

  private notifyIndexUpdated(): void {
    this.topicRevision++;
    for (const cb of this.indexUpdateListeners) {
      try {
        cb();
      } catch {
        // Ignore UI refresh errors
      }
    }
  }

  getConfig(): PluginConfig {
    return this.config;
  }

  getSearchConfig(): PluginConfig {
    const shared = this.indexSync.active;
    return shared ? syncSearchConfig(shared.manifest, this.config) : this.config;
  }

  updateConfig(partial: Partial<PluginConfig>): PluginConfig {
    const preferences = Object.fromEntries(Object.entries(partial).filter(([key]) =>
      !ENGINE_SETTINGS.some((engineKey) => engineKey === key)
    ));
    const next = writePluginConfig(preferences);
    const engine = Object.fromEntries(ENGINE_SETTINGS.map((key) => [key, this.config[key]]));
    this.config = { ...next, ...engine };
    this.queryVectorCache.clear();
    this.indexSync.onConfigChanged();
    return this.config;
  }

  async getProvider() {
    return this.providerManager.getProvider(this.config);
  }

  async init(): Promise<void> {
    if (this.shuttingDown) throw new Error('Zotero Vectorize is shutting down');
    if (this.initialized) return;
    if (this.initPromise) return this.initPromise;

    this.initPromise = (async () => {
      const config = this.config;
      const ollama = config.engine === 'ollama';
      const early = { profile: null as EmbeddingProfile | null };
      // Use a fast Ollama reply if it arrives during SQLite setup. A slow reply never delays the text index.
      const firstProbe = ollama ? this.identifyOllamaModel(config).then((model) => {
        early.profile = model?.profile ?? null;
        return model;
      }) : undefined;
      await this.store.open();
      const profile = ollama ? early.profile : await resolveEmbeddingProfile(config, await this.getProvider());
      if (profile) await this.store.activateProfile(profile);
      await this.store.loadIntoSearchIndex(this.searchIndex);
      if (ollama) this.startupScanAt = Date.now() + STARTUP_SCAN_DELAY_MS;
      const pending = ollama && !profile && !this.shuttingDown
        ? { settings: embeddingSettings(config), retryDelayMs: 5000 }
        : null;
      this.pendingOllama = pending;

      this.stopConfigObserver = observeConfigChanges((next) => {
        const engine = Object.fromEntries(ENGINE_SETTINGS.map((key) => [key, this.config[key]]));
        this.config = { ...next, ...engine };
        this.queryVectorCache.clear();
        this.indexSync.onConfigChanged();
      });

      this.indexer.startNotifier();
      try {
        this.indexSync.start();
      } catch {
        Zotero.debug?.('Zotero Vectorize could not start optional index sync');
      }
      if (ollama) {
        await this.scheduleOllamaStartupScan();
      } else if (!await this.hasLegacyIndexForActiveModel()) {
        this.indexer.scheduleStartupScan(STARTUP_SCAN_DELAY_MS);
      }
      this.initialized = true;
      if (pending) this.pollOllama(pending, firstProbe);
      this.notifyIndexUpdated();
    })();

    try {
      await this.initPromise;
    } catch (error) {
      this.initPromise = null;
      throw error;
    }
  }

  async shutdown(): Promise<void> {
    this.shuttingDown = true;
    this.stopOllamaProbe();
    const download = this.modelDownload;
    download?.controller.abort();
    await this.initPromise?.catch(() => {});
    this.indexSync.dispose();
    if (this.stopConfigObserver) {
      this.stopConfigObserver();
      this.stopConfigObserver = null;
    }
    await this.maintenance;
    await download?.done.catch(() => {});
    await this.indexer.dispose();
    await this.providerManager.dispose();
    await this.store.close();
    this.searchIndex.clear();
    this.queryVectorCache.clear();
    this.topicRevision++;
    this.libraryTopics = null;
    this.libraryTopicsTask = null;
    this.initialized = false;
    this.initPromise = null;
  }

  async getEngineStatus(): Promise<EngineHealthStatus> {
    await this.init();
    await this.indexReadBarrier;
    const provider = await this.getProvider();
    const status = await provider.getStatus();
    if (status.engine === 'ollama' && this.pendingOllama) {
      return {
        ...status, ready: false, neuralAvailable: false,
        statusMessage: getStrings(this.config).ollamaWaitingForModel(status.model),
      };
    }
    return status;
  }

  async getSearchEngineStatus(): Promise<EngineHealthStatus> {
    const shared = this.indexSync.active;
    if (shared) {
      try {
        const status = await shared.provider.getStatus();
        if (status.neuralAvailable) return status;
      } catch { /* The local engine still serves search when the shared provider is unavailable. */ }
    }
    return this.getEngineStatus();
  }

  async testConnection(draft?: PluginConfig): Promise<{ ok: boolean; dimensions: number; message: string }> {
    if (this.config.engine === 'ollama' && (!draft || embeddingSettings(draft) === embeddingSettings(this.config))) {
      await this.init();
    }
    const pending = this.pendingOllama;
    if (pending && (!draft || embeddingSettings(draft) === pending.settings)) {
      await this.verifyPendingOllama();
      if (this.pendingOllama === pending) {
        return {
          ok: false, dimensions: 0,
          message: getStrings(this.config).ollamaWaitingForModel(this.config.ollamaModel),
        };
      }
    }
    if (this.shuttingDown) throw new Error('Zotero Vectorize is shutting down');
    if (!draft) return (await this.getProvider()).testConnection();
    const provider = this.providerManager.createProvider(draft);
    try {
      return await provider.testConnection();
    } finally {
      await provider.dispose();
    }
  }

  async detectOllamaModels(draft = this.config): Promise<string[]> {
    const provider = new OllamaEmbeddingProvider({ baseUrl: draft.ollamaUrl, model: draft.ollamaModel });
    return provider.listModels();
  }

  private stopOllamaProbe(): void {
    const pending = this.pendingOllama;
    this.pendingOllama = null;
    if (pending?.timer !== undefined) clearTimeout(pending.timer);
  }

  private async identifyOllamaModel(config: PluginConfig): Promise<VerifiedOllamaModel | null> {
    try {
      const provider = await this.providerManager.getProvider(config);
      const profile = await resolveEmbeddingProfile(config, provider);
      return profile ? { provider, profile } : null;
    } catch (error) {
      if (!this.shuttingDown) Zotero.logError(error);
      return null;
    }
  }

  private async scheduleOllamaStartupScan(minimumDelay = 0, provider?: EmbeddingProvider): Promise<void> {
    const settings = embeddingSettings(this.config);
    if (await this.hasLegacyIndexForActiveModel() || this.shuttingDown || settings !== embeddingSettings(this.config)) return;
    this.indexer.scheduleStartupScan(Math.max(minimumDelay, this.startupScanAt - Date.now()), provider);
  }

  private pollOllama(pending: PendingOllamaModel, firstProbe?: Promise<VerifiedOllamaModel | null>): void {
    void this.verifyPendingOllama(firstProbe)?.then(() => {
      if (this.pendingOllama !== pending || this.shuttingDown || this.store.activeProfile) return;
      pending.timer = setTimeout(() => {
        pending.timer = undefined;
        this.pollOllama(pending);
      }, pending.retryDelayMs);
      pending.retryDelayMs = Math.min(pending.retryDelayMs * 2, 60_000);
    });
  }

  private verifyPendingOllama(firstProbe?: Promise<VerifiedOllamaModel | null>): Promise<void> | undefined {
    const pending = this.pendingOllama;
    if (!pending || this.shuttingDown) return;
    if (pending.probe) return pending.probe;

    const config = this.config;
    const stillPending = () => !this.shuttingDown && this.pendingOllama === pending &&
      this.store.activeProfile === null && embeddingSettings(this.config) === pending.settings;
    pending.probe = (async () => {
      const verified = await (firstProbe ?? this.identifyOllamaModel(config));
      if (!verified || !stillPending()) return;
      const { profile, provider } = verified;
      await this.withIndexMaintenance(async () => {
        if (!stillPending()) return;
        const { items, chunks } = await this.store.loadAll(profile.id);
        if (!stillPending()) return;
        await this.store.activateProfile(profile);
        this.searchIndex.loadAll(items, chunks);
        this.queryVectorCache.clear();
        this.stopOllamaProbe();
        this.notifyIndexUpdated();
        if (this.shuttingDown) return;
        this.indexSync.onOllamaAvailable();
        await this.scheduleOllamaStartupScan(0, provider);
      }, stillPending, { keepReadsDuringDrain: true });
    })().catch((error: unknown) => {
      if (!this.shuttingDown) Zotero.logError(error);
    }).finally(() => {
      pending.probe = undefined;
    });
    return pending.probe;
  }

  async downloadLocalModel(onProgress?: (p: DownloadProgressInfo) => void, draft?: PluginConfig): Promise<void> {
    if (this.shuttingDown) throw new Error('Zotero Vectorize is shutting down');
    if (this.modelDownload) throw new Error('A model download is already in progress');
    const target = { ...(draft ?? this.config) };
    if (target.engine !== 'local-onnx') throw new Error('Selected engine is not Local ONNX');
    const controller = createModelDownloadController();
    const done = this.runModelDownload(target, controller, onProgress).finally(() => {
      this.modelDownload = null;
    });
    const settings = embeddingSettings(target);
    this.modelDownload = { controller, done, settings, startedActive: settings === embeddingSettings(this.config) };
    return done;
  }

  private async runModelDownload(
    target: PluginConfig, controller: AbortController, onProgress?: (p: DownloadProgressInfo) => void
  ): Promise<void> {
    const targetsActiveModel = () => embeddingSettings(target) === embeddingSettings(this.config);
    await this.init();
    const { signal } = controller;
    signal.throwIfAborted();
    const provider = this.providerManager.createProvider(target);
    let adopted = false;
    try {
      if (!(provider instanceof LocalOnnxProvider)) throw new Error('Selected engine is not Local ONNX');
      await provider.prepareModelDownload(target.localMirror, onProgress, controller);
      const profile = await resolveEmbeddingProfile(target, provider, (await provider.getStatus()).dimensions);
      signal.throwIfAborted();
      if (!profile) throw new Error('Could not identify the downloaded model');
      await this.withIndexMaintenance(async () => {
        signal.throwIfAborted();
        if (!targetsActiveModel()) {
          await provider.commitModelDownload(signal);
          return;
        }
        const { items, chunks } = await this.store.loadAll(profile.id);
        await provider.commitModelDownload(signal, () => this.store.activateProfile(profile));
        await this.providerManager.activateProvider(this.config, provider);
        adopted = true;
        this.searchIndex.loadAll(items, chunks);
        this.queryVectorCache.clear();
        this.notifyIndexUpdated();
      }, () => !signal.aborted && targetsActiveModel());
      if (adopted && !signal.aborted && targetsActiveModel()) {
        this.indexer.requestModelBackfill(provider);
        this.indexSync.onConfigChanged();
      }
    } finally {
      if (!adopted) await provider.dispose();
    }
  }

  private withIndexMaintenance<T>(
    operation: () => Promise<T>,
    affectsActiveIndex = () => true,
    { keepReadsDuringDrain = false } = {}
  ): Promise<T> {
    const run = this.maintenance.then(() => {
      if (!affectsActiveIndex()) return operation();
      return this.indexer.withWritesSuspended(async () => {
        if (keepReadsDuringDrain) {
          // Reads can use the old index while an in-flight PDF or SQLite write drains.
          this.indexReadBarrier = Promise.all([this.indexReadBarrier, settled]).then(() => undefined);
        }
        this.indexGeneration++;
        return operation();
      });
    });
    const settled = run.then(() => undefined, () => undefined);
    this.maintenance = settled;
    if (!keepReadsDuringDrain) this.indexReadBarrier = settled;
    return run;
  }

  private async reloadIndex(): Promise<void> {
    await this.store.loadIntoSearchIndex(this.searchIndex);
    this.queryVectorCache.clear();
    this.notifyIndexUpdated();
  }

  async applyEmbeddingConfig(draft: PluginConfig, discardPrevious: boolean): Promise<void> {
    await this.init();
    const changes = Object.fromEntries(ENGINE_SETTINGS.map((key) => [key, draft[key]])) as Partial<PluginConfig>;
    const provider = this.providerManager.createProvider(draft);
    try {
      const status = await provider.testConnection();
      if (!status.ok) throw new Error(status.message);
      const profile = await resolveEmbeddingProfile(draft, provider, status.dimensions);
      if (!profile) throw new Error('Could not identify the selected embedding model');
      if (this.shuttingDown) throw new Error('Zotero Vectorize is shutting down');
      await this.withIndexMaintenance(async () => {
        if (this.shuttingDown) throw new Error('Zotero Vectorize is shutting down');
        const previous = this.store.activeProfile?.id;
        const saved = writePluginConfig(changes);
        try {
          if (ENGINE_SETTINGS.some((key) => saved[key] !== draft[key])) throw new Error('Could not save embedding settings');
          await this.store.activateProfile(profile, discardPrevious ? previous : undefined);
        } catch (error) {
          writePluginConfig(this.config);
          throw error;
        }
        this.config = { ...this.config, ...changes };
        this.stopOllamaProbe();
        const download = this.modelDownload;
        if (download?.startedActive && download.settings !== embeddingSettings(this.config)) download.controller.abort();
        await this.providerManager.dispose();
        await this.reloadIndex();
      });
    } finally {
      await provider.dispose();
    }
    this.indexSync.onConfigChanged();
    if (!await this.hasLegacyIndexForActiveModel()) void this.indexer.startLibraryScan(false, true);
  }

  async listEmbeddingProfiles() {
    await this.init();
    await this.indexReadBarrier;
    return this.store.listProfiles();
  }

  private async hasLegacyIndexForActiveModel(): Promise<boolean> {
    const profiles = await this.store.listProfiles();
    const active = profiles.find((entry) => entry.active);
    if (!active && this.pendingOllama) {
      return profiles.some((entry) => entry.provenance === 'legacy' && entry.engine === 'ollama' &&
        entry.model === this.config.ollamaModel.trim());
    }
    return Boolean(active && !active.items && !active.chunks && profiles.some((entry) =>
      entry.provenance === 'legacy' && entry.engine === active.engine && entry.model === active.model));
  }

  async reuseLegacyIndex(id: string): Promise<void> {
    await this.init();
    await this.withIndexMaintenance(async () => {
      const active = this.store.activeProfile;
      if (!active) throw new Error('Configure the embedding model before reusing its legacy index');
      const provider = await this.getProvider();
      const vector = await provider.embedQuery('semantic search health check');
      await this.store.reuseLegacyProfile(id, active.id, vector.length);
      await this.reloadIndex();
    });
    void this.startIndexing(false);
  }

  async deleteEmbeddingProfile(id: string): Promise<void> {
    await this.init();
    const active = () => this.store.activeProfile?.id === id;
    await this.withIndexMaintenance(async () => {
      await this.store.deleteProfile(id);
      if (active()) await this.reloadIndex();
    }, active);
  }

  private async embedQueryCached(query: string, config: PluginConfig, signal?: AbortSignal, sharedProvider?: EmbeddingProvider): Promise<{
    vec: Float32Array | null;
    fp: string;
    engineLabel: string;
    errorNote?: string;
  }> {
    const generation = this.indexGeneration;
    const provider = sharedProvider ?? await this.providerManager.getProvider(config);
    signal?.throwIfAborted();
    const status = await provider.getStatus();
    signal?.throwIfAborted();
    const engineLabel = status.statusMessage || `${provider.engine} · ${provider.model}`;

    if (!status.neuralAvailable) {
      return {
        vec: null,
        fp: provider.getModelFingerprint(),
        engineLabel,
        ...(sharedProvider ? { errorNote: 'Shared embedding model is unavailable' } : {}),
      };
    }

    const cacheKey = `${provider.engine}:${provider.model}:${query}`;
    const cached = sharedProvider ? undefined : this.queryVectorCache.get(cacheKey);
    if (cached) {
      return { vec: cached.vec, fp: cached.fp, engineLabel };
    }

    try {
      const vec = await provider.embedQuery(query);
      const fp = provider.getModelFingerprint(vec.length);
      if (!sharedProvider && config === this.config && generation === this.indexGeneration && !signal?.aborted) {
        if (this.queryVectorCache.size >= 64) {
          const firstKey = this.queryVectorCache.keys().next().value;
          if (firstKey !== undefined) this.queryVectorCache.delete(firstKey);
        }
        this.queryVectorCache.set(cacheKey, { fp, vec });
      }
      return { vec, fp, engineLabel };
    } catch (err: any) {
      return {
        vec: null,
        fp: provider.getModelFingerprint(),
        engineLabel,
        errorNote: err?.message || String(err),
      };
    }
  }

  private selectSearchSources(
    shared: { index: VectorSearchIndex; manifest: SyncHeader }, mode: SearchMode, scope?: ReadonlySet<number> | null
  ) {
    const sharedIDs = new Set<number>();
    const localIDs = new Set<number>();
    let indexedChunks = 0;
    for (const item of shared.index.getAllItems()) {
      const local = this.searchIndex.getItemById(item.itemID);
      if (local && mode !== 'fulltext' && local.vector && !item.vector) continue;
      const chunks = shared.index.getItemChunks(item.itemID);
      if (mode !== 'metadata' &&
          !coversLocalPassages(this.searchIndex.getItemChunks(item.itemID), chunks, shared.manifest)) continue;
      sharedIDs.add(item.itemID);
      indexedChunks += chunks.length;
    }
    for (const { itemID } of this.searchIndex.getAllItems()) {
      if (sharedIDs.has(itemID)) continue;
      localIDs.add(itemID);
      indexedChunks += this.searchIndex.getItemChunks(itemID).length;
    }
    // Coverage describes the indexed library, even when the query is scoped to a collection.
    const coverage = { indexedItems: sharedIDs.size + localIDs.size, indexedChunks };
    if (scope) {
      for (const ids of [sharedIDs, localIDs]) {
        for (const id of ids) if (!scope.has(id)) ids.delete(id);
      }
    }
    return { sharedIDs, localIDs, coverage };
  }

  async search(query: string, options?: SearchOptions): Promise<SearchResponse> {
    await this.init();
    options?.signal?.throwIfAborted();
    const clean = (query || '').trim();
    await this.indexReadBarrier;
    const generation = this.indexGeneration;
    options?.signal?.throwIfAborted();
    const shared = this.indexSync.active;
    let response: SearchResponse | undefined;
    if (shared) {
      const config = syncSearchConfig(shared.manifest, this.config);
      const mode = options?.mode ?? config.defaultSearchMode;
      const { sharedIDs, localIDs, coverage } = this.selectSearchSources(shared, mode, options?.filterItemIDs);
      if (sharedIDs.size) {
        const sharedOptions = { ...options, mode,
          topK: options?.topK ?? config.maxResults, filterItemIDs: sharedIDs };
        let remote: SearchResponse | undefined;
        try {
          if (shared.manifest.engine !== 'ollama' || !clean || options?.keywordOnly || effectiveHybridWeight(config) === 0 ||
              !shared.index.hasVectors(mode) ||
              (await shared.provider.getModelRevision?.(true)) === shared.manifest.revision) {
            remote = await this.searchIndexWithConfig(clean, sharedOptions, shared.index, config, shared.provider);
          }
        } catch {
          options?.signal?.throwIfAborted();
        }
        if (remote && !remote.diagnostics.mismatchWarning && !remote.diagnostics.engineError) {
          if (localIDs.size) {
            const local = await this.searchIndexWithConfig(clean, { ...sharedOptions, filterItemIDs: localIDs }, this.searchIndex, this.config);
            remote.hits = [...remote.hits, ...local.hits].sort((a, b) =>
              b.score - a.score || b.semanticScore - a.semanticScore || b.lexicalScore - a.lexicalScore).slice(0, sharedOptions.topK);
            remote.diagnostics.vectorSearchUsed ||= local.diagnostics.vectorSearchUsed;
            remote.diagnostics.lexicalFallbackUsed ||= local.diagnostics.lexicalFallbackUsed;
          }
          response = remote;
        }
      } else {
        response = await this.searchIndexWithConfig(clean, { ...options, mode }, this.searchIndex, this.config);
      }
      if (response) {
        response.diagnostics.totalIndexedItems = coverage.indexedItems;
        response.diagnostics.totalIndexedChunks = coverage.indexedChunks;
      }
    }
    response ??= await this.searchIndexWithConfig(clean, options, this.searchIndex, this.config);
    return generation === this.indexGeneration ? response : this.search(query, options);
  }

  private async searchIndexWithConfig(
    query: string, options: SearchOptions | undefined, index: VectorSearchIndex, config: PluginConfig, provider?: EmbeddingProvider
  ): Promise<SearchResponse> {
    const mode = options?.mode ?? config.defaultSearchMode;
    const alpha = options?.keywordOnly ? 0 : effectiveHybridWeight(config);
    const { vec, fp, engineLabel, errorNote } = query && alpha > 0 && index.hasVectors(mode)
      ? await this.embedQueryCached(query, config, options?.signal, provider)
      : { vec: null, fp: '', engineLabel: 'Lexical', errorNote: undefined };
    const response = await index.searchAsync({
      query,
      queryVector: vec,
      activeModelFingerprint: fp,
      engineLabel,
      mode,
      topK: options?.topK ?? config.maxResults,
      hybridAlpha: alpha,
      normalizeNotation: config.normalizeNotation,
      skipReferencePassages: config.skipReferencePassages,
      filterItemIDs: options?.filterItemIDs,
    }, options?.signal);
    if (errorNote && !response.diagnostics.mismatchWarning) response.diagnostics.engineError = errorNote;
    return response;
  }

  findSimilarItems(itemID: number, topK = 5, filterItemIDs?: Set<number>) {
    const shared = this.indexSync.active;
    const sharedItem = shared?.index.getItemById(itemID);
    if (shared && sharedItem && (sharedItem.vector || !this.searchIndex.getItemById(itemID)?.vector)) {
      return shared.index.findSimilarItems(itemID, { topK, filterItemIDs, normalizeNotation: shared.manifest.normalizeNotation });
    }
    return this.searchIndex.findSimilarItems(itemID, { topK, filterItemIDs, normalizeNotation: this.config.normalizeNotation });
  }

  /** Similar items once the index is loaded and readable, or null when the item is not indexed. */
  async findIndexedSimilarItems(itemID: number, topK: number, filterItemIDs?: Set<number>) {
    await this.init();
    await this.indexReadBarrier;
    if (!this.indexSync.active?.index.getItemById(itemID) && !this.searchIndex.getItemById(itemID)) return null;
    return this.findSimilarItems(itemID, topK, filterItemIDs);
  }

  getIndexProgress(): IndexProgress {
    return this.indexer.getProgress();
  }

  subscribeProgress(cb: (p: IndexProgress) => void): () => void {
    return this.indexer.subscribeProgress(cb);
  }

  async startIndexing(forceRebuild = false): Promise<void> {
    await this.init();
    await this.verifyPendingOllama();
    await this.maintenance;
    return this.indexer.startLibraryScan(forceRebuild);
  }

  async indexItems(itemIDs: number[], force = true): Promise<void> {
    await this.init();
    await this.verifyPendingOllama();
    await this.maintenance;
    return this.indexer.indexItemOrAttachmentIds(itemIDs, force);
  }

  async clearIndex(): Promise<void> {
    await this.init();
    await this.withIndexMaintenance(async () => {
      await this.store.clearAll();
      this.indexer.forgetLateReads();
      await this.reloadIndex();
    });
  }

  async getStats(activeModel?: Pick<EngineHealthStatus, 'modelFingerprint' | 'dimensions'>): Promise<StoreStats> {
    await this.init();
    await this.indexReadBarrier;
    return this.store.getStats(activeModel);
  }

  async getSearchCoverage(): Promise<Pick<StoreStats, 'indexedItems' | 'indexedChunks'>> {
    await this.init();
    await this.indexReadBarrier;
    const shared = this.indexSync.active;
    if (!shared) return this.getStats();
    // The summary includes searchable PDF passages even when the default mode is metadata-only.
    const mode = shared.manifest.defaultSearchMode === 'fulltext' ? 'fulltext' : 'hybrid';
    return this.selectSearchSources(shared, mode).coverage;
  }

  /**
   * Recurring topics of the searchable items, local and shared alike, used as example queries. With `scope`,
   * only those items count, as in a search limited to a collection. Topics are computed in time slices over a
   * snapshot of the index. Library topics are cached until the index changes and concurrent requests share one
   * computation; scoped topics cover a collection and are computed each time.
   */
  async getTopicSuggestions(scope?: ReadonlySet<number> | null): Promise<string[]> {
    await this.init();
    await this.indexReadBarrier;
    if (scope) return extractTopicSuggestionsAsync(this.topicSourceItems(scope));

    const revision = this.topicRevision;
    if (this.libraryTopics?.revision === revision) return this.libraryTopics.topics;
    if (this.libraryTopicsTask?.revision !== revision) {
      const topics = extractTopicSuggestionsAsync(this.topicSourceItems(null)).then((result) => {
        // An index change during the computation leaves the result uncached.
        if (revision === this.topicRevision) this.libraryTopics = { revision, topics: result };
        return result;
      });
      const task = { revision, topics };
      this.libraryTopicsTask = task;
      const settle = () => {
        if (this.libraryTopicsTask === task) this.libraryTopicsTask = null;
      };
      topics.then(settle, settle);
    }
    return this.libraryTopicsTask!.topics;
  }

  /** One record per item, local or shared, optionally limited to `scope`. */
  private topicSourceItems(scope: ReadonlySet<number> | null): TopicSourceItem[] {
    const items = new Map<number, TopicSourceItem>();
    for (const item of this.indexSync.active?.index.getAllItems() ?? []) items.set(item.itemID, item);
    for (const item of this.searchIndex.getAllItems()) items.set(item.itemID, item);
    return [...items].filter(([itemID]) => !scope || scope.has(itemID)).map(([, item]) => item);
  }

  async exportCompatJsonToFolder(folderPath: string, profileID?: string): Promise<{ items: number; chunks: number; files: string[] }> {
    await this.init();
    const bundle = await this.store.readCommitted(async () => {
      const profiles = await this.store.listProfiles();
      const profile = profiles.find((entry) => profileID ? entry.id === profileID : entry.active);
      if (!profile || !(profile.items || profile.chunks)) throw new Error('The selected model index has no vectors');
      return this.store.exportCompatBundle(profile);
    });

    await IOUtils.makeDirectory(folderPath, { ignoreExisting: true, createAncestors: true });
    const io = {
      exists: (p: string) => IOUtils.exists(p),
      copy: (s: string, d: string) => IOUtils.copy(s, d),
      remove: (p: string) => IOUtils.remove(p, { ignoreAbsent: true }),
    };

    const metaPath = PathUtils.join(folderPath, 'metadata_vectors.json');
    const fullPath = PathUtils.join(folderPath, 'fulltext_vectors.json');
    const storeMetaPath = PathUtils.join(folderPath, 'vector_store_metadata.json');

    await rotateBackups(io, metaPath, 2);
    await rotateBackups(io, fullPath, 2);
    await rotateBackups(io, storeMetaPath, 2);

    await IOUtils.writeUTF8(metaPath, JSON.stringify(bundle.metadataVectors, null, 2));
    await IOUtils.writeUTF8(fullPath, JSON.stringify(bundle.fulltextVectors, null, 2));
    await IOUtils.writeUTF8(storeMetaPath, JSON.stringify(bundle.storeMetadata, null, 2));

    return {
      items: bundle.metadataVectors.length,
      chunks: bundle.fulltextVectors.length,
      files: [metaPath, fullPath, storeMetaPath],
    };
  }

  async importCompatJsonFromFolder(folderPath: string): Promise<{
    importedItems: number;
    importedChunks: number;
    skippedItems: number;
    skippedChunks: number;
    warnings: string[];
  }> {
    await this.init();
    const metaPath = PathUtils.join(folderPath, 'metadata_vectors.json');
    const fullPath = PathUtils.join(folderPath, 'fulltext_vectors.json');
    const primaryStoreMetaPath = PathUtils.join(folderPath, 'vector_store_metadata.json');
    const legacyStoreMetaPath = PathUtils.join(folderPath, 'store_metadata.json');

    const [hasMetadata, hasFulltext] = await Promise.all([IOUtils.exists(metaPath), IOUtils.exists(fullPath)]);
    if (!hasMetadata && !hasFulltext) throw new Error('No vector JSON files were found in the selected folder');
    const metadataJson = hasMetadata ? await IOUtils.readJSON(metaPath) : [];
    const fulltextJson = hasFulltext ? await IOUtils.readJSON(fullPath) : [];
    const storeMetaJson = (await IOUtils.exists(primaryStoreMetaPath))
      ? await IOUtils.readJSON(primaryStoreMetaPath)
      : (await IOUtils.exists(legacyStoreMetaPath))
      ? await IOUtils.readJSON(legacyStoreMetaPath)
      : {};

    const libraryItems = await this.getLibraryItems();
    const byID = new Map(libraryItems.map((item) => [item.id, item]));
    const byKey = new Map<string, ZoteroItem[]>();
    for (const item of libraryItems) {
      if (!isIndexableRegularItem(item)) continue;
      const matches = byKey.get(item.key) ?? [];
      matches.push(item);
      byKey.set(item.key, matches);
    }
    const parsed = await this.withIndexMaintenance(async () => {
      const result = await this.store.importCompatBundle(
        { metadataJson, fulltextJson, storeMetaJson },
        (itemKey, id, libraryID) => {
          const candidates = itemKey ? (byKey.get(itemKey) ?? []) : [id ? byID.get(id) : undefined];
          const matches = candidates.filter((item): item is ZoteroItem =>
            isIndexableRegularItem(item) && (!libraryID || item.libraryID === libraryID)
          );
          if (matches.length !== 1) return null;
          const item = matches[0];
          return { itemID: item.id, libraryID: item.libraryID, itemKey: item.key, metadataHash: extractItemMetadata(item).metadataHash };
        },
        (key, parentID, id) => {
          const parent = byID.get(parentID);
          if (!parent) return 0;
          const attachments = (parent.getAttachments?.(false) ?? []).map((attachmentID) => byID.get(attachmentID))
            .filter((item): item is ZoteroItem => Boolean(item?.isPDFAttachment?.() && item.parentItemID === parentID));
          const match = key ? attachments.find((item) => item.key === key || item.attachmentFilename === key)
            : attachments.find((item) => item.id === id);
          const resolved = match ?? (!key && !id && attachments.length === 1 ? attachments[0] : undefined);
          return resolved ? { attachmentID: resolved.id, attachmentKey: resolved.key } : 0;
        }
      );
      await this.reloadIndex();
      return result;
    });

    return {
      importedItems: parsed.importedItems,
      importedChunks: parsed.importedChunks,
      skippedItems: parsed.skippedItems,
      skippedChunks: parsed.skippedChunks,
      warnings: parsed.warnings,
    };
  }

  private async getLibraryItems(): Promise<ZoteroItem[]> {
    const items: ZoteroItem[] = [];
    for (const library of Zotero.Libraries.getAll()) {
      if (library.libraryType !== 'feed') {
        items.push(...(await Zotero.Items.getAll(library.libraryID, false, false)).filter((item) => !item.deleted));
      }
    }
    return items;
  }

  async exportNativeIndex(path: string): Promise<void> {
    await this.init();
    await this.store.exportSnapshot(path);
  }

  async restoreNativeIndex(path: string): Promise<void> {
    await this.init();
    await this.withIndexMaintenance(async () => {
      const byID = new Map((await this.getLibraryItems()).map((item) => [item.id, item]));
      await this.store.restoreSnapshot(path, (items, attachments) => {
        let matches = 0;
        for (const row of items) {
          const item = byID.get(row.item_id);
          if (!item) continue;
          if (!isIndexableRegularItem(item) || item.key !== row.item_key || item.libraryID !== row.library_id) {
            throw new Error('Snapshot Zotero item IDs do not match this library');
          }
          matches++;
        }
        for (const row of attachments) {
          const item = byID.get(row.attachment_id);
          if (!item) continue;
          if (!item.isPDFAttachment() || item.key !== row.attachment_key || item.parentItemID !== row.parent_item_id) {
            throw new Error('Snapshot Zotero attachment IDs do not match this library');
          }
          matches++;
        }
        if ((items.length || attachments.length) && !matches) {
          throw new Error('Snapshot contains no items from this Zotero library');
        }
      });
      this.indexer.forgetLateReads();
      await this.reloadIndex();
    });
    if (!await this.hasLegacyIndexForActiveModel()) void this.startIndexing(false);
  }

}
