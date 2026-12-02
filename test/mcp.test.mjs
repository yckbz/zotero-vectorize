import test from 'node:test';
import assert from 'node:assert/strict';
import { importTs } from './_helper.mjs';

const { createMcpRequestHandler } = await importTs('src/zotero/mcp/tools.ts');
const { McpController } = await importTs('src/zotero/mcp/controller.ts');
const { startMcpListener } = await importTs('src/zotero/mcp/listener.ts');
const { MCP_CLIENT_NAMES, mcpClientConfig } = await importTs('src/zotero/mcp/clients.ts');

function fixture() {
  const paper = {
    id: 1, key: 'PAPER234', libraryID: 1, deleted: false,
    isRegularItem: () => true,
    getField: (name) => ({ title: 'Hydrogen transport', DOI: '10.1000/test', date: '2023-05-01' })[name] ?? '',
    getCreators: () => [{ firstName: 'Wei', lastName: 'Tu' }],
    getAttachments: () => [10, 11],
  };
  const metadataOnly = {
    ...paper, id: 2, key: 'NOPDF234',
    getField: () => 'Article without a PDF',
    getCreators: () => [{ name: 'Gong Group' }],
    getAttachments: () => [],
    getBestAttachments: async () => [],
  };
  const unindexed = { ...metadataOnly, id: 3, key: 'UNIDX234' };
  const groupPaper = { ...paper, id: 4, libraryID: 6 };
  const pdf = {
    id: 10, key: 'ATTACH23', libraryID: 1, parentItemID: 1,
    isPDFAttachment: () => true,
    getDisplayTitle: () => 'Full text',
    getFilePathAsync: async () => '/pdf',
    attachmentHash: 'revision-1', attachmentModificationTime: 100,
  };
  const supplement = { ...pdf, id: 11, key: 'SUPPLEM2', getDisplayTitle: () => 'Supplement' };
  paper.getBestAttachments = async () => [pdf, supplement];
  const chunk = {
    chunkId: 'ATTACH23#0', attachmentID: 10, attachmentKey: pdf.key,
    pageIndex: 1, text: 'Hydrogen bonds enable proton transport in the interfacial water layer.',
  };
  const hit = (item, bestChunk) => ({
    itemID: item.id, itemKey: item.key, libraryID: item.libraryID, bestChunk, extraHits: [],
  });
  const items = [paper, metadataOnly, unindexed, groupPaper, pdf, supplement];
  const source = { parentItemID: 1, attachmentKey: pdf.key, fileHash: 'revision-1', mtime: 100, status: 'indexed' };
  const prefix = ['', chunk.text, '', 'Evidence on an unindexed appendix page.'];
  const reads = [];
  globalThis.IOUtils = {
    exists: async () => true,
    stat: async () => ({ type: 'regular', lastModified: 100 }),
  };
  globalThis.Zotero = {
    Libraries: { userLibraryID: 1 },
    Items: {
      getAll: async () => items.filter((item) => item.libraryID === 1),
      getAsync: async (ids) => ids.map((id) => items.find((item) => item.id === id)),
      getByLibraryAndKeyAsync: async (lib, key) => items.find((item) => item.key === key && item.libraryID === lib) ?? false,
    },
    PDFWorker: {
      getFullText: async (id, count, isPriority) => {
        reads.push({ id, count, isPriority });
        const pages = prefix.slice(0, count);
        return { text: pages.join('\f').trim(), extractedPages: pages.length, totalPages: prefix.length };
      },
    },
  };
  const searches = [];
  const service = {
    search: async (_query, options) => {
      searches.push(options);
      const hits = [hit(paper, chunk), hit(metadataOnly), hit(groupPaper, chunk)];
      return {
        hits: hits.filter((entry) => options.filterItemIDs.has(entry.itemID)),
        diagnostics: { mode: options.mode, vectorSearchUsed: !options.keywordOnly, lexicalFallbackUsed: false },
      };
    },
    findIndexedSimilarItems: async (itemID, topK, filterItemIDs) => service.searchIndex.getItemById(itemID)
      ? [metadataOnly, groupPaper]
        .filter((item) => item.id !== itemID && filterItemIDs.has(item.id))
        .slice(0, topK)
        .map((item) => ({ item: { itemID: item.id, itemKey: item.key }, score: 0.8 }))
      : null,
    searchIndex: {
      getItemById: (id) => [1, 2].includes(id),
      getItemChunks: (id) => id === 1 ? [chunk] : [],
    },
    store: { getAttachmentState: async () => source },
    getIndexProgress: () => ({ phase: 'incomplete' }),
  };
  return { service, paper, pdf, chunk, prefix, reads, searches };
}

const text = (result) => result.content[0].text;

function client(handler) {
  let id = 0;
  async function rpc(method, params, modern = false, signal) {
    const headers = {
      'Content-Type': 'application/json',
      Accept: 'application/json, text/event-stream',
      'MCP-Protocol-Version': modern ? '2026-07-28' : '2025-11-25',
    };
    if (modern) {
      headers['Mcp-Method'] = method;
      if (method === 'tools/call') headers['Mcp-Name'] = params.name;
      params = { ...params, _meta: {
        'io.modelcontextprotocol/protocolVersion': '2026-07-28',
        'io.modelcontextprotocol/clientInfo': { name: 'test', version: '1.0' },
        'io.modelcontextprotocol/clientCapabilities': {},
      } };
    }
    const requestID = ++id;
    const response = await handler.fetch(new Request('http://127.0.0.1:23124/mcp', {
      method: 'POST', headers, signal,
      body: JSON.stringify({ jsonrpc: '2.0', id: requestID, method, params }),
    }));
    assert.equal(response.status, 200);
    if (response.headers.get('Content-Type').startsWith('text/event-stream')) {
      const events = (await response.text()).split('\n').filter((line) => line.startsWith('data: '));
      const reply = events.map((line) => JSON.parse(line.slice(6))).find((event) => event.id === requestID);
      return reply.result;
    }
    return (await response.json()).result;
  }
  return { rpc, call: (name, args, modern, signal) => rpc('tools/call', { name, arguments: args }, modern, signal) };
}

test('MCP lists three read-only tools with usage instructions and returns papers with current passages', async (t) => {
  const { service, searches } = fixture();
  const handler = createMcpRequestHandler(service, '1.0.2', 32_768);
  t.after(() => handler.close());
  const api = client(handler);

  const initial = await api.rpc('initialize', {
    protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'test', version: '1.0' },
  });
  assert.equal(initial.serverInfo.name, 'zotero-vectorize');
  assert.match(initial.instructions, /search_papers.*get_fulltext/s);
  for (const modern of [false, true]) {
    const { tools } = await api.rpc('tools/list', {}, modern);
    assert.deepEqual(tools.map((tool) => tool.name).sort(), ['find_related_papers', 'get_fulltext', 'search_papers']);
    assert.ok(tools.every((tool) => tool.annotations.readOnlyHint));
  }

  const { structuredContent: found } = await api.call('search_papers', { query: '界面水' }, true);
  assert.deepEqual(found.papers.map((item) => [item.item_key, item.has_pdf]), [['PAPER234', true], ['NOPDF234', false]]);
  assert.equal(found.papers[0].doi, '10.1000/test');
  assert.deepEqual(found.papers[0].passages, [{
    page: 2,
    excerpt: 'Hydrogen bonds enable proton transport in the interfacial water layer.',
    zotero_url: 'zotero://open-pdf/library/items/ATTACH23?page=2',
  }]);
  assert.deepEqual(found.papers[1].passages, []);
  assert.deepEqual(found.papers.map((item) => item.matched_in), [[], []]);
  assert.deepEqual(found.search, {
    match: 'hybrid', semantic_used: true, library_papers: 3, indexed_papers: 2, index_phase: 'incomplete',
  });
  assert.deepEqual([...searches[0].filterItemIDs].sort(), [1, 2, 3]);
  assert.deepEqual([searches[0].mode, searches[0].keywordOnly, searches[0].topK], ['hybrid', false, 8]);

  const { structuredContent: keyword } = await api.call('search_papers', { query: 'H2O', match: 'keyword', limit: 3 });
  assert.equal(keyword.search.match, 'keyword');
  assert.deepEqual([searches[1].keywordOnly, searches[1].topK], [true, 3]);
  assert.equal((await api.call('search_papers', { query: 'probe', mode: 'fulltext' })).isError, true);
});

test('search_papers says where the query words occur and narrows by author and year', async (t) => {
  const { service, searches } = fixture();
  const handler = createMcpRequestHandler(service, '1.0.2', 32_768);
  t.after(() => handler.close());
  const api = client(handler);
  const search = async (args) => (await api.call('search_papers', { query: 'hydrogen', ...args })).structuredContent;
  const scope = () => [...searches.at(-1).filterItemIDs].sort();

  // A title lookup tells the paper itself from papers whose text only mentions it, such as in a reference list.
  const titled = await search({ query: 'Hydrogen transport', match: 'keyword' });
  assert.deepEqual(titled.papers.map((item) => [item.item_key, item.matched_in]),
    [['PAPER234', ['title', 'fulltext']], ['NOPDF234', []]]);
  const cited = await search({ query: 'proton transport in interfacial water' });
  assert.deepEqual(cited.papers[0].matched_in, ['fulltext']);
  assert.deepEqual((await search({ query: 'Gong' })).papers[1].matched_in, ['authors']);

  const byAuthor = await search({ author: 'TU' });
  assert.deepEqual([scope(), byAuthor.search.papers_matching_filters], [[1], 1]);
  await search({ author: 'gong' });
  assert.deepEqual(scope(), [2, 3]);
  const recent = await search({ year_from: 2023, year_to: 2023 });
  assert.deepEqual([scope(), recent.search.papers_matching_filters], [[1], 1]);
  const older = await search({ year_to: 2022 });
  assert.deepEqual([older.papers, older.search.papers_matching_filters, older.search.library_papers], [[], 0, 3]);
  const reversed = await api.call('search_papers', { query: 'hydrogen', year_from: 2024, year_to: 2020 });
  assert.deepEqual([reversed.isError, text(reversed)], [true, 'year_from is after year_to.']);
});

test('Search drops passages whose PDF changed after indexing, for local and shared indexes', async (t) => {
  const { service, pdf, chunk } = fixture();
  const handler = createMcpRequestHandler(service, '1.0.2', 32_768);
  t.after(() => handler.close());
  const api = client(handler);
  const passages = async () => (await api.call('search_papers', { query: 'hydrogen' })).structuredContent.papers[0].passages;

  pdf.attachmentHash = 'revision-2';
  assert.deepEqual(await passages(), []);

  // Shared passages carry the file revision they were cut from; a missing file is compared with the synced one.
  chunk.sourceFileHash = 'revision-2';
  service.searchIndex.getItemChunks = () => [];
  service.indexSync = { active: { index: { getItemById: () => true, getItemChunks: () => [chunk] } } };
  assert.equal((await passages())[0].page, 2);
  pdf.attachmentHash = 'revision-3';
  assert.deepEqual(await passages(), []);
  pdf.getFilePathAsync = async () => false;
  pdf.attachmentSyncedHash = 'revision-2';
  assert.equal((await passages())[0].page, 2);
});

test('get_fulltext returns page-marked text, continues from a start page and reads PDFs ahead of indexing', async (t) => {
  const { service, paper, prefix, reads } = fixture();
  const handler = createMcpRequestHandler(service, '1.0.2', 32_768);
  t.after(() => handler.close());
  const api = client(handler);

  const whole = text(await api.call('get_fulltext', { item_key: paper.key }, true));
  assert.equal(whole, [
    'title: Hydrogen transport',
    'item_key: PAPER234',
    'attachment_key: ATTACH23',
    'other_pdfs: SUPPLEM2 (Supplement)',
    'pages: 1-4 of 4',
    '',
    '--- Page 1 (zotero://open-pdf/library/items/ATTACH23?page=1) ---',
    '[No extractable text on this page]',
    '',
    `--- Page 2 (zotero://open-pdf/library/items/ATTACH23?page=2) ---\n${prefix[1]}`,
    '',
    '--- Page 3 (zotero://open-pdf/library/items/ATTACH23?page=3) ---',
    '[No extractable text on this page]',
    '',
    `--- Page 4 (zotero://open-pdf/library/items/ATTACH23?page=4) ---\n${prefix[3]}`,
  ].join('\n'));
  assert.equal(reads[0].count, 64);
  assert.ok(reads.every((read) => read.isPriority === true));

  // Pages without text are marked, and a blank opening range still points to the pages after it.
  const cover = text(await api.call('get_fulltext', { item_key: paper.key, max_pages: 1 }));
  assert.match(cover, /^pages: 1-1 of 4\nnext_start_page: 2\n\n--- Page 1 .*---\n\[No extractable text on this page\]$/m);

  const middle = text(await api.call('get_fulltext', { item_key: paper.key, start_page: 2, max_pages: 2 }));
  assert.match(middle, /^pages: 2-3 of 4\nnext_start_page: 4$/m);
  assert.doesNotMatch(middle, /Page 1 |Page 4 /);

  const supplement = text(await api.call('get_fulltext', { item_key: paper.key, attachment_key: 'SUPPLEM2' }));
  assert.match(supplement, /attachment_key: SUPPLEM2\nother_pdfs: ATTACH23 \(Full text\)/);
  assert.equal(reads.at(-1).id, 11);

  const readCount = reads.length;
  const located = text(await api.call('get_fulltext', { item_key: paper.key, output: 'file_path' }));
  assert.match(located, /attachment_key: ATTACH23\n.*\nfile_path: \/pdf$/);
  assert.equal(reads.length, readCount, 'A file path needs no text extraction');

  const beyond = await api.call('get_fulltext', { item_key: paper.key, start_page: 5 });
  assert.deepEqual([beyond.isError, text(beyond)], [true, 'start_page is after the last page (4).']);
  assert.equal((await api.call('get_fulltext', { item_key: paper.key, max_pages: 65 })).isError, true);
});

test('get_fulltext explains why a paper cannot be read', async (t) => {
  const { service, paper, pdf, prefix } = fixture();
  const handler = createMcpRequestHandler(service, '1.0.2', 32_768);
  t.after(() => handler.close());
  const api = client(handler);
  const failure = async (args) => {
    const result = await api.call('get_fulltext', { item_key: paper.key, ...args });
    assert.equal(result.isError, true);
    return text(result);
  };

  assert.match(await failure({ item_key: 'UNKNOWN2' }), /No paper with this item_key/);
  assert.match(await failure({ item_key: 'NOPDF234' }), /no PDF\./);
  assert.match(await failure({ attachment_key: 'UNKNOWN2' }), /no PDF with this attachment_key/);

  const read = Zotero.PDFWorker.getFullText;
  Zotero.PDFWorker.getFullText = async (...args) => {
    pdf.attachmentHash = 'revision-2';
    return read(...args);
  };
  assert.match(await failure({}), /changed while it was read/);
  pdf.attachmentHash = 'revision-1';
  Zotero.PDFWorker.getFullText = async (...args) => {
    pdf.parentItemID = 2;
    return read(...args);
  };
  assert.match(await failure({}), /moved or removed from this paper/);
  pdf.parentItemID = 1;
  const locate = pdf.getFilePathAsync;
  Zotero.PDFWorker.getFullText = async (...args) => {
    pdf.getFilePathAsync = async () => false;
    return read(...args);
  };
  assert.match(await failure({}), /not on this computer/);
  pdf.getFilePathAsync = locate;
  Zotero.PDFWorker.getFullText = read;

  // A PDF moved to another item is no longer this paper's; the remaining PDF becomes the default.
  pdf.parentItemID = 2;
  const remaining = text(await api.call('get_fulltext', { item_key: paper.key }));
  assert.match(remaining, /^attachment_key: SUPPLEM2\npages: 1-4 of 4$/m);
  pdf.parentItemID = 1;

  prefix.fill('');
  assert.match(await failure({}), /no text layer/);
  pdf.getFilePathAsync = async () => false;
  assert.match(await failure({}), /not on this computer/);
});

test('find_related_papers returns similar papers from My Library only', async (t) => {
  const { service, paper } = fixture();
  const handler = createMcpRequestHandler(service, '1.0.2', 32_768);
  t.after(() => handler.close());
  const api = client(handler);

  const { structuredContent } = await api.call('find_related_papers', { item_key: paper.key }, true);
  assert.deepEqual(structuredContent.papers.map((item) => [item.item_key, item.has_pdf]), [['NOPDF234', false]]);
  const unindexed = await api.call('find_related_papers', { item_key: 'UNIDX234' });
  assert.deepEqual([unindexed.isError, text(unindexed)], [true, 'This paper is not in the search index yet.']);
});

test('MCP searches wait in order, skip a cancelled request and advance after a failed search', { timeout: 5000 }, async (t) => {
  const { service } = fixture();
  const handler = createMcpRequestHandler(service, '1.0.2', 32_768);
  t.after(() => handler.close());
  const api = client(handler);
  const originalSearch = service.search;
  const started = [];
  const gates = new Map();
  service.search = async (query, options) => {
    started.push(query);
    await new Promise((resolve, reject) => gates.set(query, { resolve, reject }));
    return originalSearch(query, options);
  };
  const controller = new AbortController();
  const call = (query, signal) => api.call('search_papers', { query }, true, signal);
  const nextTurn = () => new Promise(setImmediate);

  const first = call('first');
  const second = call('second');
  await nextTurn();
  assert.deepEqual(started, ['first', 'second']);

  const cancelled = call('cancelled', controller.signal).catch((error) => error);
  const fourth = call('fourth');
  const fifth = call('fifth');
  const sixth = call('sixth');
  await nextTurn();
  assert.deepEqual(started, ['first', 'second']);
  controller.abort();
  const cancelledResult = await cancelled;
  assert.ok(cancelledResult instanceof Error || cancelledResult?.isError);

  gates.get('second').reject(new Error('search failed'));
  assert.equal((await second).isError, true);
  await nextTurn();
  assert.deepEqual(started, ['first', 'second', 'fourth']);

  gates.get('fourth').resolve();
  assert.ok((await fourth).structuredContent);
  await nextTurn();
  assert.deepEqual(started, ['first', 'second', 'fourth', 'fifth']);

  gates.get('first').resolve();
  assert.ok((await first).structuredContent);
  await nextTurn();
  assert.deepEqual(started, ['first', 'second', 'fourth', 'fifth', 'sixth']);

  gates.get('fifth').resolve();
  gates.get('sixth').resolve();
  assert.ok((await fifth).structuredContent);
  assert.ok((await sixth).structuredContent);
});

test('A second PDF read waits for the first while search continues independently', { timeout: 5000 }, async (t) => {
  const { service, paper } = fixture();
  const handler = createMcpRequestHandler(service, '1.0.2', 32_768);
  t.after(() => handler.close());
  const api = client(handler);
  const originalRead = Zotero.PDFWorker.getFullText;
  let release;
  const pending = new Promise((resolve) => { release = resolve; });
  let started;
  const reading = new Promise((resolve) => { started = resolve; });
  const calls = [];
  Zotero.PDFWorker.getFullText = async (...args) => {
    calls.push(args[1]);
    started();
    await pending;
    return originalRead(...args);
  };
  const args = { item_key: paper.key, start_page: 2, max_pages: 1 };
  const first = api.call('get_fulltext', args);
  await reading;
  let secondFinished = false;
  const second = api.call('get_fulltext', { ...args, start_page: 4 }).finally(() => { secondFinished = true; });
  try {
    const search = await api.call('search_papers', { query: 'hydrogen' });
    assert.equal(search.structuredContent.papers[0].item_key, paper.key);
    assert.deepEqual(calls, [2]);
    assert.equal(secondFinished, false);
  } finally {
    release();
  }
  assert.match(text(await first), /^pages: 2-2 of 4$/m);
  assert.match(text(await second), /^pages: 4-4 of 4$/m);
});

test('Closing the HTTP socket aborts the tool and clears the disconnect watcher', { timeout: 5000 }, async (t) => {
  const globals = { Services: globalThis.Services, Components: globalThis.Components, ChromeUtils: globalThis.ChromeUtils };
  const { service } = fixture();
  let handle;
  class HttpServer {
    registerPathHandler(_path, callback) { handle = callback; }
    start() {}
    stop(callback) { callback(); }
  }
  const mainThread = {};
  globalThis.Services = { appShell: { get hiddenDOMWindow() { throw new Error('NS_ERROR_FAILURE: no hidden window on Windows/Linux'); } }, tm: { mainThread } };
  globalThis.Components = { interfaces: { nsIAsyncInputStream: { WAIT_CLOSURE_ONLY: 1 } } };
  globalThis.ChromeUtils = { importESModule: (uri) => uri.endsWith('httpd.sys.mjs')
    ? { HttpServer }
    : { NetUtil: { readInputStreamToString: (stream) => stream.body } },
  };
  let started;
  const searchStarted = new Promise((resolve) => { started = resolve; });
  service.search = async (_query, { signal }) => {
    started(signal);
    await new Promise((resolve) => signal.addEventListener('abort', resolve, { once: true }));
    signal.throwIfAborted();
  };

  const stop = startMcpListener(service, '1.0.2', 23124, 'fixture-token');
  t.after(async () => {
    try {
      await stop();
    } finally {
      Object.assign(globalThis, globals);
    }
  });
  const body = JSON.stringify({
    jsonrpc: '2.0', id: 1, method: 'tools/call',
    params: { name: 'search_papers', arguments: { query: 'hydrogen' } },
  });
  const headers = new Headers({
    Host: '127.0.0.1:23124', Authorization: 'Bearer fixture-token',
    'Content-Type': 'application/json', Accept: 'application/json, text/event-stream',
    'MCP-Protocol-Version': '2025-11-25',
  });
  const statusLines = [];
  let watcher;
  let finish;
  const finished = new Promise((resolve) => { finish = resolve; });
  handle({
    method: 'POST', httpVersion: '1.1',
    hasHeader: (name) => headers.has(name), getHeader: (name) => headers.get(name),
    bodyInputStream: { body, available: () => body.length },
  }, {
    _connection: { input: { asyncWait: (callback, flags, _count, target) => {
      if (callback) {
        assert.equal(flags, 1);
        assert.equal(target, mainThread);
      }
      watcher = callback;
    } } },
    processAsync() {},
    setStatusLine: (_version, status) => statusLines.push(status),
    finish,
  });
  const signal = await searchStarted;
  watcher.onInputStreamReady();
  await finished;
  assert.equal(signal.aborted, true);
  assert.equal(watcher, null);
  assert.deepEqual(statusLines, []);
});

test('MCP is lazy by default and waits for the port to close before reopening', async (t) => {
  const originalZotero = globalThis.Zotero;
  const originalServices = globalThis.Services;
  t.after(() => {
    globalThis.Zotero = originalZotero;
    globalThis.Services = originalServices;
    delete globalThis.ZoteroVectorizeMcpModule;
  });

  const prefs = new Map();
  const events = [];
  let closeStarted;
  const closing = new Promise((resolve) => { closeStarted = resolve; });
  let release;
  const released = new Promise((resolve) => { release = resolve; });
  globalThis.Zotero = {
    Prefs: { get: (key) => prefs.get(key), set: (key, value) => prefs.set(key, value) },
    logError: (error) => { throw error; },
  };
  globalThis.Services = { scriptloader: { loadSubScript: (_uri, scope) => {
    events.push('load');
    scope.ZoteroVectorizeMcpModule = { startMcpListener: (_service, _version, _port, token) => {
      assert.match(token, /^[a-f0-9]{64}$/);
      events.push('start');
      return async () => {
        events.push('close');
        closeStarted();
        await released;
        events.push('released');
      };
    } };
  } } };
  const mcp = new McpController({}, '1.0.2', 'file:///zotero-vectorize/');
  mcp.restore();
  assert.deepEqual(events, []);
  await mcp.setEnabled(true);
  const disable = mcp.setEnabled(false);
  const enable = mcp.setEnabled(true);
  await closing;
  try {
    assert.deepEqual(events, ['load', 'start', 'close']);
  } finally {
    release();
  }
  await Promise.all([disable, enable]);
  assert.deepEqual(events, ['load', 'start', 'close', 'released', 'start']);
  assert.equal(mcp.getState().running, true);
  await mcp.dispose();
  assert.equal(mcp.getState().running, false);
});

test('Each agent client gets a configuration in its own format with the endpoint and token', () => {
  const url = 'http://127.0.0.1:23124/mcp';
  const token = 'a'.repeat(64);
  const config = Object.fromEntries(Object.keys(MCP_CLIENT_NAMES).map((client) => [client, mcpClientConfig(client, url, token)]));
  assert.deepEqual(Object.keys(config), ['codex', 'claude-code', 'claude-desktop', 'dsh']);
  assert.equal(config.codex, `[mcp_servers.zotero_vectorize]\nurl = "${url}"\nhttp_headers = { Authorization = "Bearer ${token}" }\n`);
  assert.equal(config['claude-code'],
    `claude mcp add --transport http --scope user zotero-vectorize ${url} --header "Authorization: Bearer ${token}"\n`);
  assert.deepEqual(JSON.parse(config['claude-desktop']), { mcpServers: { 'zotero-vectorize': {
    command: 'npx',
    args: ['-y', 'mcp-remote', url, '--header', 'Authorization:${AUTH_HEADER}'],
    env: { AUTH_HEADER: `Bearer ${token}` },
  } } });
  assert.equal(config.dsh, [
    '- id: mcp-zotero-vectorize',
    "  name: '@deepseek-ai/dsh-mcp-client'",
    '  config:',
    '    serverName: zotero-vectorize',
    '    transport: streamable-http',
    `    url: ${url}`,
    '    headers:',
    `      Authorization: 'Bearer ${token}'`,
    '',
  ].join('\n'));
});
