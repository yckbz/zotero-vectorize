import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { importTs } from './_helper.mjs';
import { SqliteConnection } from './_sqlite.mjs';

const { extractTopicSuggestions, extractTopicSuggestionsAsync, pickTopicSuggestions } =
  await importTs('src/core/topic-suggestions.ts');

const item = (title, tags = [], itemType = 'journalArticle') => ({ title, tags, itemType });
/** Items that each mention one filler topic, so the library is large enough for the share and count rules. */
const filler = (count) => Array.from({ length: count }, (_, i) => item(`Unrelated topic number${i} entry${i}`));

test('recurring title phrases are ranked by the number of items that contain them', () => {
  const items = [
    item('Oxygen reduction on iron sites'),
    item('Tuning oxygen reduction with nitrogen dopants'),
    item('Oxygen Reduction Reaction kinetics of cobalt'),
    item('Machine learning potentials for water'),
    item('Machine learning of reaction barriers'),
    item('A novel approach to the study of oxygen reduction'),
  ];
  assert.deepEqual(extractTopicSuggestions(items), ['oxygen reduction', 'machine learning']);
});

test('function words, boilerplate and numbers never start or end a topic', () => {
  const items = [
    item('Insight into the density of states of graphene 2024'),
    item('Novel insight into the density of states of silicene 2024'),
    item('Recent advances in the density of states of germanene 2024'),
  ];
  const topics = extractTopicSuggestions(items);
  assert.ok(topics.includes('density of states'), topics.join(', '));
  for (const topic of topics) {
    assert.doesNotMatch(topic, /^(?:the|of|into|insight|novel|recent|advances)\b|\b(?:the|of|into|2024)$/i, topic);
  }
});

test('fragments of longer phrases and near repeats of a higher ranked topic are dropped', () => {
  const items = [
    item('Oxygen reduction reaction on iron'),
    item('Oxygen reduction reaction on cobalt'),
    item('Oxygen reduction reaction on nickel'),
    item('CO2 reduction reaction on copper'),
    item('CO2 reduction reaction on silver'),
    item('Electrochemical CO2 reduction on gold'),
  ];
  const topics = extractTopicSuggestions(items);
  assert.ok(!topics.some((topic) => /^reduction reaction$/i.test(topic)), topics.join(', '));
  assert.ok(topics.includes('CO2 reduction'), topics.join(', '));
  assert.ok(!topics.includes('Electrochemical CO2 reduction'), topics.join(', '));
  assert.equal(topics.filter((topic) => /^oxygen reduction/i.test(topic)).length, 1, topics.join(', '));
});

test('the page suffixes of saved web pages do not become topics', () => {
  const items = [
    item('Spin crossover in cobalt catalysts | ACS Catalysis', [], 'webpage'),
    item('Spin crossover in iron catalysts | ACS Catalysis', [], 'webpage'),
    item('Defects in carbon - Zhu - 2020 - Advanced Functional Materials - Wiley Online Library', [], 'webpage'),
    item('Defects in graphene - Li - 2021 - Angewandte Chemie - Wiley Online Library', [], 'webpage'),
    item('Spin crossover dynamics', [], 'journalArticle'),
  ];
  const topics = extractTopicSuggestions(items);
  assert.deepEqual(topics, ['spin crossover']);
});

test('tags count as topics, except reading-status tags and tags on most of the library', () => {
  const items = [
    ...filler(20),
    ...Array.from({ length: 12 }, () => item('Unnamed', ['/unread', 'unread', '已读', '#todo', 'Everywhere'])),
    item('A', ['Electrocatalysis']),
    item('B', ['electrocatalysis']),
    item('C', ['Electrocatalysis']),
    item('D', ['电催化']),
    item('E', ['电催化']),
    item('F', ['电催化']),
  ];
  for (const it of items.slice(0, 14)) it.tags = [...it.tags, 'Everywhere'];
  const topics = extractTopicSuggestions(items);
  assert.deepEqual(topics.sort(), ['electrocatalysis', '电催化'].sort());
});

test('Chinese titles are not split into phrases', () => {
  const items = [item('电催化二氧化碳还原研究'), item('电催化二氧化碳还原机理'), item('电催化二氧化碳还原综述')];
  assert.deepEqual(extractTopicSuggestions(items), []);
});

test('small libraries need two items for a topic, larger ones three, and an empty one has none', () => {
  assert.deepEqual(extractTopicSuggestions([]), []);
  assert.deepEqual(extractTopicSuggestions([item('Graphene oxide films'), item('Graphene oxide sheets')]), ['graphene oxide']);
  const large = [...filler(40), item('Graphene oxide films'), item('Graphene oxide sheets')];
  assert.deepEqual(extractTopicSuggestions(large).filter((topic) => /graphene/i.test(topic)), []);
});

test('topics are shown in lower case, except capitals the library always keeps', () => {
  const items = [
    item('CO2 Reduction on Copper'),
    item('Selective CO2 reduction to ethanol'),
    item('co2 reduction', ['co2 reduction']),
    item('Monte Carlo sampling of adsorbates'),
    item('Kinetic Monte Carlo study of alloys'),
    item('Spin Crossover in Cobalt Complexes'),
    item('Tuning the Spin Crossover of Iron'),
  ];
  assert.deepEqual(extractTopicSuggestions(items), ['CO2 reduction', 'Monte Carlo', 'Spin Crossover']);
});

test('a capital at the start of a title is not kept', () => {
  const items = [item('Machine learning of barriers'), item('Machine learning for water'), item('Graphene oxide'), item('Graphene oxide films')];
  assert.deepEqual(extractTopicSuggestions(items).sort(), ['graphene oxide', 'machine learning']);
});

test('markup and plural forms do not split a topic', () => {
  const items = [
    item('CO<sub>2</sub> electroreduction on single-atom catalysts'),
    item('Single atom catalyst for CO<sub>2</sub> electroreduction'),
    item('Single‐atom catalysts in CO2 electroreduction'),
  ];
  const topics = extractTopicSuggestions(items);
  assert.equal(topics.length, 2, topics.join(', '));
  assert.ok(topics.some((topic) => /^CO2 electroreduction$/i.test(topic)), topics.join(', '));
  assert.ok(topics.some((topic) => /^single.atom catalysts?$/i.test(topic)), topics.join(', '));
});

test('hyphenated words and Latin pairs stay whole', () => {
  const topics = extractTopicSuggestions([
    item('First-principles calculations of oxides'),
    item('First-principles calculations for alloys'),
    item('Surface energies from first-principles calculations'),
    item('In situ Raman spectroscopy of copper'),
    item('Operando and in situ Raman spectroscopy of nickel'),
    item('In situ Raman spectroscopy during CO2 reduction'),
  ]);
  assert.deepEqual(topics.sort(), ['first-principles calculations', 'in situ Raman spectroscopy'].sort());
});

test('field terms are not mistaken for title boilerplate', () => {
  const topics = extractTopicSuggestions([
    item('Anomalous Hall effect in magnets'), item('Hall effect sensors'), item('Hall effect in graphene'),
    item('The finite element method for plates'), item('A finite element method for fluids'), item('Mixed finite element method'),
  ]);
  assert.deepEqual(topics.sort(), ['finite element method', 'Hall effect'].sort());
});

test('phrases do not cross "and", and quality modifiers are no topic alone', () => {
  const topics = extractTopicSuggestions([
    item('Batteries and fuel cells for vehicles'), item('Batteries and fuel cells in grids'), item('Batteries and fuel cells compared'),
    item('High-performance catalysts'), item('High-performance membranes'), item('High-performance anodes'),
  ]);
  assert.deepEqual(topics, ['fuel cells']);
});

test('function words in capitals are acronyms, and element symbols are not articles', () => {
  const topics = extractTopicSuggestions([
    item('IT governance in hospitals'), item('IT governance for universities'), item('Measuring IT governance'),
    item('Au nanoparticles on titania'), item('Au nanoparticles for sensing'), item('Supported Au nanoparticles'),
    item('Catalyse pour la chimie'), item('Méthodes pour la chimie'), item('Outils pour la chimie'),
  ]);
  assert.deepEqual(topics.sort(), ['Au nanoparticles', 'IT governance'].sort());
});

test('all-capitals titles are read like any other title', () => {
  const topics = extractTopicSuggestions([
    item('THE ROLE OF ZEOLITE CATALYSTS IN CRACKING'), item('Zeolite catalysts for cracking'), item('ZEOLITE CATALYSTS'),
  ]);
  assert.deepEqual(topics, ['zeolite catalysts']);
});

const DOMAINS = {
  medicine: [
    'Statins and stroke risk: a systematic review and meta-analysis',
    'Exercise for depression: a systematic review and meta-analysis',
    'Vitamin D supplementation and fractures: a systematic review and meta-analysis',
    'Long COVID-19 symptoms in a cohort of adults',
    'COVID-19 vaccination and myocarditis',
    'Hospital mortality during the COVID-19 pandemic',
    'A randomized controlled trial of mindfulness for anxiety',
    'Metformin in type 2 diabetes: a randomized controlled trial',
    'Randomized controlled trial of early mobilisation after surgery',
    'Side effects of SGLT2 inhibitors in type 2 diabetes',
  ],
  ai: [
    'Large language models are few-shot learners',
    'Evaluating large language models on code',
    'Large language models as tool-using agents',
    'Retrieval-augmented generation for knowledge-intensive tasks',
    'Improving retrieval-augmented generation with reranking',
    'Benchmarking retrieval-augmented generation in medicine',
    'Deep reinforcement learning from human feedback',
    'Offline reinforcement learning with value regularization',
    'Reinforcement learning for robot locomotion',
    'A novel approach to graph neural networks',
  ],
  physics: [
    'Quantum Hall effect in graphene',
    'Anomalous Hall effect in magnetic topological insulators',
    'Spin Hall effect of light',
    'Bose–Einstein condensates in optical lattices',
    'Vortices in rotating Bose–Einstein condensates',
    'Dipolar Bose–Einstein condensates',
    'In situ observation of domain walls',
    'In situ imaging of crack growth',
    'In situ TEM of lithium dendrites',
    'High-entropy alloys with high strength',
  ],
  social: [
    'Land use change and smallholder livelihoods',
    'Urban land use and commuting',
    'Land use policy in peri-urban China',
    'Rational choice theory and voting',
    'Rational choice theory in criminology',
    'Rational choice theory revisited',
    'A case study of informal settlements',
    'Social capital and trust in rural communities',
    'Social capital in online networks',
    'Recent advances in social capital research',
  ],
  german: [
    'Die Rolle der Katalyse in der chemischen Industrie',
    'Künstliche Intelligenz in der Medizin',
    'Künstliche Intelligenz und Ethik in der Pflege',
    'Grenzen der Künstlichen Intelligenz',
    'Künstliche Intelligenz für die Verwaltung',
    'Über die Geschichte der Katalyse in der Praxis',
    'Klimawandel und Landwirtschaft in der Schweiz',
    'Folgen des Klimawandels für die Landwirtschaft',
    'Anpassung an den Klimawandel in der Landwirtschaft',
  ],
  french: [
    "Apprentissage automatique pour la chimie",
    "L'apprentissage automatique pour la santé",
    "Apprentissage automatique et éthique dans les hôpitaux",
    "La transition énergétique en France",
    "Les enjeux de la transition énergétique",
    "Financer la transition énergétique dans les villes",
    "Nanoparticules d'Au pour la catalyse",
    "Synthèse de nanoparticules d'Au et d'Ag",
    "Nanoparticules d'Au sur silice",
  ],
};

const EXPECTED = {
  medicine: ['COVID-19', 'meta-analysis', 'randomized controlled trial', 'systematic review', 'type 2 diabetes'],
  ai: ['large language models', 'reinforcement learning', 'retrieval-augmented generation'],
  physics: ['Bose–Einstein condensates', 'Hall effect', 'in situ'],
  social: ['land use', 'rational choice theory', 'social capital'],
  german: ['Künstliche Intelligenz'],
  french: ['apprentissage automatique', "nanoparticules d'Au", 'transition énergétique'],
};
// "in" may start a Latin pair ("in situ").
const EDGE_FUNCTION_WORDS = /^(?:in(?! (?:situ|vivo|vitro|silico|operando)\b)|a|an|the|of|on|for|and|or|der|die|das|und|la|le|les|de|du|des|pour|et|el|los|di|il)\b|\b(?:a|an|the|of|in|on|for|and|or|der|die|das|und|la|le|les|de|du|des|pour|et|el|los|di|il)$/;

test('libraries from other fields and languages get their own topics and no fragments', () => {
  for (const [field, titles] of Object.entries(DOMAINS)) {
    const topics = extractTopicSuggestions(titles.map((title) => item(title)));
    assert.deepEqual([...topics].sort(), [...EXPECTED[field]].sort(), field);
    for (const topic of topics) {
      assert.doesNotMatch(topic, EDGE_FUNCTION_WORDS, `${field}: ${topic}`);
      assert.doesNotMatch(topic, / (?:and|und|et|y) /, `${field}: ${topic}`);
      assert.doesNotMatch(topic, /^(?:novel|recent|advances|approach|case|revisited)\b/i, `${field}: ${topic}`);
    }
  }
});

test('the time-sliced computation gives the same topics and lets other work run in between', async () => {
  for (const titles of Object.values(DOMAINS)) {
    const items = titles.map((title) => item(title));
    assert.deepEqual(await extractTopicSuggestionsAsync(items), extractTopicSuggestions(items));
  }
  const large = Array.from({ length: 6000 }, (_, i) => item(`${['Graphene oxide films', 'Perovskite solar cells', 'Lithium metal anodes'][i % 3]} sample${i}`));
  let ranBetween = false;
  setTimeout(() => { ranBetween = true; }, 0);
  const pending = extractTopicSuggestionsAsync(large);
  assert.equal(ranBetween, false);
  const topics = await pending;
  assert.equal(ranBetween, true);
  assert.deepEqual(topics, extractTopicSuggestions(large));
});

test('the limit caps the number of topics', () => {
  const items = ['alpha beta', 'gamma delta', 'epsilon zeta'].flatMap((phrase) =>
    [item(`${phrase} one`), item(`${phrase} two`)]);
  assert.equal(extractTopicSuggestions(items, { limit: 2 }).length, 2);
  assert.deepEqual(extractTopicSuggestions(items, { limit: 0 }), []);
});

test('picked topics are a random subset shown in ranked order', () => {
  const topics = ['a', 'b', 'c', 'd', 'e'];
  let seed = 7;
  const random = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
  for (let round = 0; round < 20; round++) {
    const picked = pickTopicSuggestions(topics, 3, random);
    assert.equal(picked.length, 3);
    assert.deepEqual(picked, [...picked].sort());
  }
  assert.deepEqual(pickTopicSuggestions(['x', 'y'], 3), ['x', 'y']);
  assert.deepEqual(pickTopicSuggestions(topics, 0), []);
  assert.deepEqual(pickTopicSuggestions([], 3), []);
});

async function setupService(t) {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'zv-topics-'));
  const prefs = new Map([
    ['extensions.zotero-vectorize.engine', 'openai'],
    ['extensions.zotero-vectorize.autoIndexOnStartup', false],
    ['extensions.zotero-vectorize.autoIndexOnChange', false],
  ]);
  globalThis.PathUtils = { join: path.join, parent: path.dirname };
  globalThis.IOUtils = {
    makeDirectory: (file) => fs.mkdir(file, { recursive: true }),
    exists: (file) => fs.access(file).then(() => true, () => false),
  };
  globalThis.Zotero = {
    DBConnection: SqliteConnection,
    Prefs: { get: (key) => prefs.get(key), set: (key, value) => prefs.set(key, value), registerObserver: () => 1, unregisterObserver: () => {} },
    Items: { getAll: async () => [], getAsync: async () => null, get: () => null },
    Libraries: { getAll: () => [{ libraryID: 1, libraryType: 'user' }] },
    Notifier: { registerObserver: () => 1, unregisterObserver: () => {} },
    locale: 'en-US', logError() {},
  };
  const { VectorizeService } = await importTs('src/zotero/service.ts');
  const { VectorSearchIndex } = await importTs('src/core/search-engine.ts');
  const svc = new VectorizeService({ rootURI: 'file:///fixture/', dataDir: root });
  svc.providerManager.createProvider = (config) => ({
    engine: config.engine, model: 'fixture',
    getModelRevision: async () => null,
    getModelFingerprint: (dim = 2) => `openai:fixture:${dim}`,
    getPassageBatchSize: () => 16,
    getStatus: async () => ({ engine: 'openai', model: 'fixture', modelFingerprint: 'openai:fixture:2', dimensions: 2, neuralAvailable: true }),
    testConnection: async () => ({ ok: true, dimensions: 2 }),
    embedQuery: async () => new Float32Array([1, 0]),
    embedPassages: async (texts) => texts.map(() => new Float32Array([1, 0])),
    dispose: async () => {},
  });
  t.after(async () => {
    await svc.shutdown();
    delete globalThis.PathUtils;
    delete globalThis.IOUtils;
    delete globalThis.Zotero;
    await fs.rm(root, { recursive: true, force: true });
  });

  const record = (itemID, title) => ({
    itemID, itemKey: 'K' + itemID, libraryID: 1, itemType: 'journalArticle', title, creators: '', year: '',
    publicationTitle: '', doi: '', url: '', tags: [], abstractNote: '', metadataHash: String(itemID),
    vector: null, dim: 0, modelFingerprint: '', updatedAt: 0,
  });
  await svc.init();
  return { svc, record, VectorSearchIndex };
}

/** Items whose titles repeat three topics in equal shares, below the share that describes the whole library. */
const threeTopics = (record, count, first = 'Graphene oxide films') =>
  Array.from({ length: count }, (_, i) =>
    record(i + 1, `${[first, 'Perovskite solar cells', 'Lithium metal anodes'][i % 3]} sample${i}`));

test('the service suggests topics of local and shared items and recomputes them after an index update', async (t) => {
  const { svc, record, VectorSearchIndex } = await setupService(t);
  assert.deepEqual(await svc.getTopicSuggestions(), []);

  const shared = new VectorSearchIndex();
  shared.loadAll([record(1, 'Graphene oxide films'), record(3, 'Graphene oxide membranes')], []);
  Object.defineProperty(svc.indexSync, 'active', { configurable: true, get: () => ({ index: shared, manifest: {} }) });
  svc.searchIndex.upsertItem(record(1, 'Graphene oxide films'));
  svc.searchIndex.upsertItem(record(2, 'Perovskite solar cells'));
  // The cached result stays until the index reports a change.
  assert.deepEqual(await svc.getTopicSuggestions(), []);
  svc.notifyIndexUpdated();
  // Item 1 is counted once although both indexes hold it; item 3 only exists in the shared index.
  assert.deepEqual(await svc.getTopicSuggestions(), ['graphene oxide']);
});

test('topics limited to a collection come from its items only', async (t) => {
  const { svc, record } = await setupService(t);
  svc.searchIndex.loadAll([
    record(1, 'Graphene oxide films'), record(2, 'Graphene oxide membranes'),
    record(3, 'Perovskite solar cells'), record(4, 'Perovskite solar modules'),
  ], []);
  svc.notifyIndexUpdated();
  assert.deepEqual((await svc.getTopicSuggestions()).sort(), ['graphene oxide', 'perovskite solar']);
  assert.deepEqual(await svc.getTopicSuggestions(new Set([3, 4])), ['perovskite solar']);
  assert.deepEqual(await svc.getTopicSuggestions(new Set()), []);
  // A scoped request leaves the library topics as they were.
  assert.deepEqual((await svc.getTopicSuggestions()).sort(), ['graphene oxide', 'perovskite solar']);
});

test('library topics computed while the index changes are returned but not cached', async (t) => {
  const { svc, record } = await setupService(t);
  svc.searchIndex.loadAll(threeTopics(record, 3000), []);
  svc.notifyIndexUpdated();
  const pending = svc.getTopicSuggestions();
  // The computation yields to the event loop; the index changes in between.
  await new Promise((resolve) => setTimeout(resolve, 0));
  svc.searchIndex.loadAll(threeTopics(record, 3000, 'Zeolite catalysts'), []);
  svc.notifyIndexUpdated();
  assert.ok((await pending).includes('graphene oxide films'));
  const current = await svc.getTopicSuggestions();
  assert.ok(current.includes('zeolite catalysts'), current.join(', '));
  assert.ok(!current.includes('graphene oxide films'), current.join(', '));
});

test('concurrent requests for library topics share one computation', async (t) => {
  const { svc, record } = await setupService(t);
  svc.searchIndex.loadAll(threeTopics(record, 600), []);
  svc.notifyIndexUpdated();
  const [first, second] = await Promise.all([svc.getTopicSuggestions(), svc.getTopicSuggestions()]);
  assert.equal(first, second);
  assert.equal(await svc.getTopicSuggestions(), first);
});
