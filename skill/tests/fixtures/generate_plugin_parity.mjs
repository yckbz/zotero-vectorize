// Runs the plugin's TypeScript on generated inputs and records what it returns, so the skill's Python ports can
// be checked against the plugin itself (skill/tests/test_plugin_parity.py).
//
// Run from the repository root after changing any of the ported plugin modules:
//   node skill/tests/fixtures/generate_plugin_parity.mjs
// Inputs are generated from a fixed seed and contain no real documents.

import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { importTs } from '../../../test/_helper.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const OUT = path.join(HERE, 'plugin_parity.json');

const chunker = await importTs('src/core/chunker.ts');
const hash = await importTs('src/core/hash.ts');
const lexical = await importTs('src/core/lexical.ts');
const references = await importTs('src/core/reference-passages.ts');
const { VectorSearchIndex } = await importTs('src/core/search-engine.ts');
const provider = await importTs('src/engines/provider.ts');
const compat = await importTs('src/core/compat-json.ts');
const { loadTokenizerFromJson } = await importTs('src/core/tokenizer.ts');
const { resolveEmbeddingProfile } = await importTs('src/zotero/embedding-profile.ts');

// mulberry32: small deterministic PRNG.
let seed = 0x5eed1234;
function random() {
  seed = (seed + 0x6d2b79f5) | 0;
  let t = seed;
  t = Math.imul(t ^ (t >>> 15), t | 1);
  t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
}
const pick = (list) => list[Math.floor(random() * list.length)];
const int = (lo, hi) => lo + Math.floor(random() * (hi - lo + 1));

const EN_WORDS = (
  'the of and model surface energy catalyst adsorption electron density functional theory molecular dynamics ' +
  'simulation potential learning neural network graph training dataset benchmark error accuracy structure ' +
  'reaction barrier transition state solvent interface water oxide metal cluster single atom support charge ' +
  'transfer spectrum band gap phonon lattice strain defect vacancy doping alloy kinetics thermodynamics ' +
  'free sampling enhanced coordinate committor scaffold split overfitting augmentation black-box adapter ' +
  'inference cost annotation large language models fine-tuning retrieval ranking passage query'
).split(' ');
const EN_EXTRAS = [
  '0.66', '3.14159', '1.5e-3', 'Fig. 3', 'Table 2', 'et al.', 'e.g.', 'i.e.', 'doi:10.1021/jacs.3c01234',
  'https://example.org/a/b.html', 'v2.1.0', 'Eq. (4)', 'H2O', 'CO2', 'Pt(111)', 'AUROC', '0.118', '0.031',
  'state-of-the-art', 'MoS2', 'ΔG', 'Schrödinger', 'naïve', 'Hörmann', '±0.02', '10.1103/PhysRevB.54.1703',
];
const ZH_CHARS = '的一是在不了有和人这中大为上个国我以要他时来用们生到作地于出就分对成会可主发年动同工也能下过子说产种面而方后多定行学法所民得经十三之进着等部度家电力里如水化高自二理起小物现实加量都两体制机当使点从业本去把性好应开它合还因由其些然前外天政四日那社义事平形相全表间样与关各重新线内数正心反你明看原又么利比或但质气第向道命此变条只没结解问意建月公无系军很情者最立代想已通并提直题党程展五果料象员革位入常文总次品式活设及管特件长求老头基资边流路级少图山统接知较将组见计别她手角期根论运农指几九区强放决西被干做必战先回则任取据处理府研质';
const ZH_PUNCT = ['。', '，', '；', '！', '？', '、', '：'];
const JA = ['かな', 'カタカナ', 'ひらがな', 'テスト'];

function englishSentence(min = 6, max = 22) {
  const words = [];
  const n = int(min, max);
  for (let i = 0; i < n; i++) words.push(random() < 0.12 ? pick(EN_EXTRAS) : pick(EN_WORDS));
  words[0] = words[0][0].toUpperCase() + words[0].slice(1);
  return words.join(' ') + pick(['.', '.', '.', '?', '!', ';']);
}

function chineseSentence(min = 8, max = 40) {
  let out = '';
  const n = int(min, max);
  for (let i = 0; i < n; i++) {
    out += ZH_CHARS[int(0, ZH_CHARS.length - 1)];
    if (random() < 0.08) out += pick(['DFT', 'GNN', '0.5', 'H2O', 'BBox-Adapter', ' AUROC ']);
    if (random() < 0.06) out += pick(JA);
    if (random() < 0.07) out += pick(ZH_PUNCT.slice(1));
  }
  return out + pick(['。', '。', '！', '？', '；']);
}

function wrapLines(text, width) {
  const lines = [];
  let line = '';
  for (const word of text.split(' ')) {
    if (line && line.length + word.length + 1 > width) {
      lines.push(line);
      line = word;
    } else {
      line = line ? `${line} ${word}` : word;
    }
  }
  if (line) lines.push(line);
  return lines.join('\n');
}

function rawPage(kind) {
  const paragraphs = [];
  const count = int(1, 5);
  for (let p = 0; p < count; p++) {
    const sentences = [];
    const n = int(1, 6);
    for (let s = 0; s < n; s++) {
      if (kind === 'zh') sentences.push(chineseSentence());
      else if (kind === 'mixed') sentences.push(random() < 0.5 ? chineseSentence() : englishSentence());
      else sentences.push(englishSentence());
    }
    let paragraph = sentences.join(kind === 'zh' ? '' : ' ');
    if (random() < 0.5) paragraph = wrapLines(paragraph, int(40, 90));
    if (random() < 0.15) paragraph = paragraph.replace(/ (\w{3,})(\w{3,}) /, ' $1-\n$2 ');
    if (random() < 0.1) paragraph = paragraph.replace('fi', '\uFB01').replace('ff', '\uFB00');
    if (random() < 0.1) paragraph = `  \t${paragraph}\u00A0 \u00AD`;
    if (random() < 0.1) paragraph = paragraph.replace(/\n/g, '\r\n');
    paragraphs.push(paragraph);
  }
  if (random() < 0.2) paragraphs.push(String(int(1, 300)));
  if (random() < 0.1) paragraphs.push(pick(EN_EXTRAS).repeat(int(30, 120)).replace(/ /g, ''));
  return paragraphs.join(pick(['\n\n', '\n\n\n', '\n \n', '\n\n\n\n']));
}

// --- Text normalization, snippets and chunking ---------------------------------------------------------------
const normalize = [];
for (let i = 0; i < 24; i++) {
  const raw = rawPage(pick(['en', 'zh', 'mixed']));
  normalize.push({ raw, expected: chunker.normalizePdfPageText(raw) });
}
normalize.push({ raw: '', expected: chunker.normalizePdfPageText('') });
normalize.push({ raw: ' \n\n \t ', expected: chunker.normalizePdfPageText(' \n\n \t ') });

const snippets = [];
for (let i = 0; i < 30; i++) {
  const text = rawPage(pick(['en', 'zh', 'mixed']));
  const maxChars = pick([60, 120, 280, 650, 1600]);
  snippets.push({ text, max_chars: maxChars, expected: chunker.buildSnippet(text, maxChars) });
}

const LAYOUTS = [[1024, 128], [180, 0], [300, 200], [500, 64], [2000, 600], [700, 0]];
const chunking = [];
for (let i = 0; i < 30; i++) {
  const kind = pick(['en', 'zh', 'mixed']);
  const rawPages = [];
  const pageCount = int(1, 4);
  for (let p = 0; p < pageCount; p++) rawPages.push(random() < 0.12 ? ' \n ' : rawPage(kind));
  const firstPageIndex = random() < 0.2 ? int(1, 4) : 0;
  const [chunkSize, chunkOverlap] = LAYOUTS[i % LAYOUTS.length];
  const pages = chunker.splitPdfPagesFromFulltext(rawPages.join('\f'), firstPageIndex);
  const chunks = chunker.chunkDocumentPages(pages, {
    itemID: 1, itemKey: 'ITEMKEY1', attachmentID: 2, attachmentKey: 'ATTKEY01', attachmentTitle: 'Full Text PDF',
    chunkSize, chunkOverlap,
  });
  chunking.push({
    raw_pages: rawPages,
    first_page_index: firstPageIndex,
    chunk_size: chunkSize,
    chunk_overlap: chunkOverlap,
    expected_pages: pages.map((page) => ({ page_index: page.pageIndex, page_label: page.pageLabel, text: page.text })),
    expected_chunks: chunks.map((chunk) => ({
      chunk_id: chunk.chunkId, chunk_index: chunk.chunkIndex, page_index: chunk.pageIndex, page_label: chunk.pageLabel,
      char_start: chunk.charStart, char_end: chunk.charEnd, text: chunk.text, snippet: chunk.snippet,
    })),
  });
}

// --- Metadata text and hashes ---------------------------------------------------------------------------------
const metadata = [];
const TAG_POOL = ['DFT', 'catalysis', '机器学习', ' spaced ', 'Ω-tag', 'zeta', 'Alpha', 'alpha', 'é', 'ü', '中文标签', 'ML/AI'];
for (let i = 0; i < 40; i++) {
  const tags = [];
  for (let t = int(0, 5); t > 0; t--) tags.push(pick(TAG_POOL));
  const fields = {
    title: random() < 0.9 ? (random() < 0.5 ? englishSentence(3, 12) : chineseSentence(6, 20)) : '',
    creators: random() < 0.85 ? ['Ada Lovelace', '张三', 'Hörmann N. G.', 'Smith'].slice(0, int(1, 4)).join(', ') : '',
    year: random() < 0.8 ? String(int(1950, 2026)) : '',
    publicationTitle: random() < 0.7 ? pick(['J. Am. Chem. Soc.', 'Nature', '物理化学学报', '']) : '',
    doi: random() < 0.6 ? `10.${int(1000, 9999)}/${int(1, 999999)}` : '',
    tags: [...new Set(tags.map((tag) => tag.trim()).filter(Boolean))],
    abstractNote: random() < 0.7 ? (random() < 0.5 ? englishSentence(20, 60) : chineseSentence(30, 120)) : '',
  };
  if (random() < 0.2) fields.title = `  ${fields.title}\u3000`;
  metadata.push({
    fields,
    expected_text: chunker.composeMetadataText({ ...fields, itemID: 1, itemKey: 'K', libraryID: 1, itemType: 'journalArticle', url: '', dateModified: '' }),
    expected_hash: hash.hashMetadataFields(fields),
  });
}
const fnv = ['', 'a', 'hello 世界', 'Ωmega', '\u0100\u00FF\u0101', 'x'.repeat(300), 'emoji \uD83D\uDE00 end'].map((text) => ({
  text, expected: hash.fnv1a64(text),
}));
const fingerprints = [['local-onnx', 'Xenova/paraphrase-multilingual-MiniLM-L12-v2', 384], ['openai', ' m ', 0], ['', '', 5]]
  .map(([engine, model, dim]) => ({ engine, model, dim, expected: hash.buildModelFingerprint(engine, model, dim) }));

// --- Reference lists ------------------------------------------------------------------------------------------
const SURNAMES = ['Smith', 'Chan', 'Liu', 'Zhang', 'Hörmann', 'Martínez', 'Bolhuis', 'Nørskov', 'Peterson', 'Ringe', "O'Brien"];
const JOURNALS = ['J. Am. Chem. Soc.', 'Phys. Rev. Lett.', 'Nat. Commun.', 'ACS Catal.', 'Angew. Chem. Int. Ed.', 'Adv. Mater.'];
function author(style) {
  const last = pick(SURNAMES);
  const initials = Array.from({ length: int(1, 2) }, () => String.fromCharCode(65 + int(0, 25)) + '.').join(' ');
  return style === 'initials-first' ? `${initials} ${last}` : style === 'vancouver' ? `${last} ${initials.replace(/[. ]/g, '')}` : `${last}, ${initials}`;
}
function referenceEntry(style, n) {
  const year = int(1960, 2025);
  const authors = Array.from({ length: int(1, 5) }, () => author(style === 'elsevier' ? 'initials-first' : style === 'vancouver' ? 'vancouver' : 'last-first'));
  const title = englishSentence(4, 10).replace(/[.?!;]$/, '');
  switch (style) {
    case 'acs': return `(${n}) ${authors.join('; ')}. ${title}. ${pick(JOURNALS)} ${year}, ${int(1, 150)}, ${int(1, 30000)}−${int(1, 30000)}.`;
    case 'nature': return `${n}. ${authors.join(', ')} & ${author('last-first')} ${title}. ${pick(JOURNALS)} ${int(1, 150)}, ${int(1, 30000)} (${year}).`;
    case 'elsevier': return `[${n}] ${authors.join(', ')}, ${title}, ${pick(JOURNALS)} ${int(1, 150)} (${year}) ${int(1, 30000)}–${int(1, 30000)}.`;
    case 'wiley': return `[${n}] ${authors.join(', ')}, ${title}, ${pick(JOURNALS)} ${int(1, 40)} (${year}): ${int(1000, 30000)}.`;
    default: return `${n}. ${authors.join(', ')}. ${title}. ${pick(JOURNALS)}. ${year};${int(1, 90)}(${int(1, 12)}):${int(1, 900)}-${int(900, 990)}.`;
  }
}
const referencePassages = [];
for (let i = 0; i < 70; i++) {
  const style = pick(['acs', 'nature', 'elsevier', 'wiley', 'vancouver']);
  const parts = [];
  for (let n = int(1, 8); n > 0; n--) parts.push(referenceEntry(style, int(1, 120)));
  if (random() < 0.3) parts.splice(int(0, parts.length), 0, englishSentence(10, 25));
  if (random() < 0.15) parts.push(chineseSentence());
  const text = random() < 0.25 ? englishSentence(10, 30) + ' ' + englishSentence(10, 30) : parts.join(' ');
  referencePassages.push({ text, expected: references.isBibliographyPassage(text) });
}

// --- Lexical matching -----------------------------------------------------------------------------------------
const tokenize = [];
for (let i = 0; i < 40; i++) {
  const text = pick([englishSentence(4, 30), chineseSentence(4, 60), `${englishSentence()} ${chineseSentence()}`,
    'CO₂ H₂O x² ACS AUROC v2.1.0 state-of-the-art 小样本分子性质预测 的了 目的 基于研究方法']);
  tokenize.push({ text, expected: lexical.tokenizeForLexical(text) });
}
const lexicalScores = [];
const QUERIES = ['小样本 分子 防过拟合', 'black-box adapter inference cost', 'BBox-Adapter', 'catalist adsorbtion', 'CO2 reduction',
  'CO₂', 'H2O', 'AUROC 0.118', 'density functional theory', 'scaffold split', '分子动力学 势函数', 'Pt(111)', 'x'];
for (let i = 0; i < 60; i++) {
  const query = pick(QUERIES);
  const fields = { title: pick([englishSentence(3, 10), chineseSentence(5, 20), 'BBox-Adapter: Lightweight Adapting for Black-Box LLMs']),
    meta: `${pick(['Ada Lovelace', '张三'])} ${int(1990, 2025)} ${pick(JOURNALS)}`, body: random() < 0.5 ? englishSentence(20, 60) : chineseSentence(20, 80) };
  const normalizeNotation = random() < 0.3;
  lexicalScores.push({ query, fields, normalize_notation: normalizeNotation,
    expected: lexical.scoreLexicalText(query, fields, normalizeNotation) });
}

// --- Hybrid search --------------------------------------------------------------------------------------------
const DIM = 8;
// Multiples of 1/1024 are exact in float32, so both sides start from identical vectors.
const vector = () => Array.from({ length: DIM }, () => int(-1024, 1024) / 1024);
const items = [];
const chunks = [];
for (let i = 0; i < 30; i++) {
  const key = `ITEM${String(i).padStart(4, '0')}`;
  const zh = random() < 0.3;
  items.push({
    itemID: i + 1, itemKey: key, libraryID: 1, itemType: 'journalArticle',
    title: zh ? chineseSentence(6, 18) : englishSentence(4, 12), creators: pick(['Ada Lovelace', '张三, 李四', 'Vance, J.']),
    year: String(int(2000, 2025)), publicationTitle: pick(JOURNALS), doi: '', url: '', tags: random() < 0.3 ? ['DFT'] : [],
    abstractNote: random() < 0.8 ? (zh ? chineseSentence(30, 90) : englishSentence(30, 80)) : '',
    metadataHash: 'h', vector: random() < 0.9 ? vector() : null, modelFingerprint: 'local-onnx:test:8', updatedAt: 0,
  });
  for (let c = int(0, 4); c > 0; c--) {
    const text = random() < 0.15 ? Array.from({ length: 6 }, (_, n) => referenceEntry('acs', n + 1)).join(' ')
      : zh ? chineseSentence(40, 160) : `${englishSentence(20, 60)} ${englishSentence(10, 40)}`;
    chunks.push({
      chunkId: `${i + 100}:ATT${i}#${chunks.length}`, itemID: i + 1, itemKey: key, attachmentID: i + 100, attachmentKey: `ATT${i}`,
      attachmentTitle: 'PDF', chunkIndex: chunks.length, pageIndex: int(0, 20), pageLabel: '', charStart: 0, charEnd: text.length,
      text, snippet: chunker.buildSnippet(text), vector: random() < 0.95 ? vector() : null, modelFingerprint: 'local-onnx:test:8', updatedAt: 0,
    });
  }
}
const index = new VectorSearchIndex();
index.loadAll(
  items.map((item) => ({ ...item, vector: item.vector && new Float32Array(item.vector), dim: item.vector ? DIM : 0 })),
  chunks.map((chunk) => ({ ...chunk, vector: chunk.vector && new Float32Array(chunk.vector), dim: chunk.vector ? DIM : 0 })),
);
const searches = [];
for (let i = 0; i < 36; i++) {
  const query = pick([...QUERIES, englishSentence(2, 5), chineseSentence(2, 6)]);
  const queryVector = random() < 0.85 ? vector() : null;
  const alpha = pick([0, 0.35, 0.5, 0.85, 1]);
  const skip = random() < 0.4;
  const filter = random() < 0.25 ? items.filter(() => random() < 0.5).map((item) => item.itemKey) : null;
  const filterIDs = filter && new Set(items.filter((item) => filter.includes(item.itemKey)).map((item) => item.itemID));
  const topK = pick([5, 8, 12, 40]);
  const normalizeNotation = random() < 0.2;
  const response = index.search({
    query, queryVector: queryVector && new Float32Array(queryVector), activeModelFingerprint: 'local-onnx:test:8', engineLabel: 'test',
    mode: 'hybrid', topK, hybridAlpha: alpha, normalizeNotation, skipReferencePassages: skip, filterItemIDs: filterIDs,
  });
  searches.push({
    query, query_vector: queryVector, alpha, skip_reference_passages: skip, filter_keys: filter, top_k: topK,
    normalize_notation: normalizeNotation,
    expected: {
      vector_search_used: response.diagnostics.vectorSearchUsed,
      lexical_fallback_used: response.diagnostics.lexicalFallbackUsed,
      hits: response.hits.map((hit) => ({
        item_key: hit.itemKey, score: hit.score, semantic_score: hit.semanticScore, lexical_score: hit.lexicalScore,
        cross_lingual: hit.crossLingualMatched, best_chunk: hit.bestChunk?.chunkId ?? null,
        extra_chunks: hit.extraHits.map((extra) => extra.chunkId), extra_hits_count: hit.extraHitsCount,
      })),
    },
  });
}
const similar = items.slice(0, 12).map((item) => ({
  item_key: item.itemKey,
  expected: index.findSimilarItems(item.itemID, { topK: 6 }).map(({ item: found, score }) => ({ item_key: found.itemKey, score })),
}));

// --- Model input formatting -----------------------------------------------------------------------------------
const formatting = [];
for (const model of ['Xenova/multilingual-e5-small', 'Xenova/bge-small-zh-v1.5', 'BAAI/bge-small-en-v1.5', 'nomic-embed-text',
  'qwen3-embedding', 'Xenova/paraphrase-multilingual-MiniLM-L12-v2']) {
  for (const role of ['query', 'passage']) {
    for (const text of ['  hello world ', 'query: already prefixed', '', 'Instruct: x']) {
      formatting.push({ model, role, text, expected: provider.formatTextForModel(text, role, model) });
    }
  }
}

// --- Tokenizers ------------------------------------------------------------------------------------------------
// Small tokenizer.json files that reach every model type and normalizer the plugin reads.
const WORDPIECE_VOCAB = ['[PAD]', '[UNK]', '[CLS]', '[SEP]', 'the', 'model', 'surface', 'energy', 'cat', '##aly', '##st',
  '##s', 'un', '##know', '##n', 'resume', 'cafe', '.', ',', '(', ')', '-', '中', '文', '学', 'a', '##b', '##c', 'h2o', '##2'];
const BPE_VOCAB = {};
const BPE_MERGES = [];
{
  const bytes = [];
  for (let i = 33; i <= 126; i++) bytes.push(String.fromCharCode(i));
  for (let i = 161; i <= 172; i++) bytes.push(String.fromCharCode(i));
  for (let i = 174; i <= 255; i++) bytes.push(String.fromCharCode(i));
  for (let i = 256; i < 324; i++) bytes.push(String.fromCharCode(i));
  ['<s>', '<pad>', '</s>', '<unk>', ...bytes].forEach((token, index) => { BPE_VOCAB[token] = index; });
  for (const [a, b] of [['t', 'h'], ['th', 'e'], ['Ġ', 'm'], ['Ġm', 'o'], ['Ġmo', 'd'], ['e', 'l'], ['Ġmod', 'el'], ['Ġ', 'the'],
    ['e', 'r'], ['g', 'y'], ['er', 'gy'], ['Ġ', 'e'], ['Ġe', 'n'], ['Ġen', 'ergy'], ['ä', '¸'], ['å', 'Ń']]) {
    BPE_MERGES.push(`${a} ${b}`);
    BPE_VOCAB[a + b] ??= Object.keys(BPE_VOCAB).length;
  }
}
const UNIGRAM_VOCAB = [['<s>', 0], ['<pad>', 0], ['</s>', 0], ['<unk>', 0], ['▁', -2], ['▁the', -3], ['▁model', -6],
  ['▁mod', -7], ['el', -5], ['e', -4], ['l', -4], ['m', -4], ['o', -4], ['d', -4], ['s', -3.5], ['▁surface', -8],
  ['▁energ', -8], ['y', -4], ['▁cat', -6], ['aly', -7], ['st', -5], ['▁中文', -9], ['中', -6], ['文', -6],
  ['▁x', -5], ['x', -5], ['▁H', -6], ['2', -5], ['O', -6], ['▁(', -4], [')', -4], ['▁-', -4], [',', -3],
  ['.', -3], ['▁fi', -6], ['fi', -6], ['▁caf', -8], ['é', -6], ['▁resume', -7], ['bad', null]];
const TOKENIZER_CONFIGS = {
  wordpiece: {
    normalizer: { type: 'BertNormalizer', clean_text: true, handle_chinese_chars: true, strip_accents: null, lowercase: true },
    pre_tokenizer: { type: 'BertPreTokenizer' },
    post_processor: { type: 'TemplateProcessing', special_tokens: { '[CLS]': { id: '[CLS]', ids: [2] }, '[SEP]': { id: '[SEP]', ids: [3] } } },
    model: { type: 'WordPiece', unk_token: '[UNK]', continuing_subword_prefix: '##', max_input_chars_per_word: 12,
      vocab: Object.fromEntries(WORDPIECE_VOCAB.map((token, index) => [token, index])) },
  },
  bpe_byte_level: {
    normalizer: null,
    pre_tokenizer: { type: 'ByteLevel', add_prefix_space: false, trim_offsets: true },
    post_processor: { type: 'RobertaProcessing', sep: ['</s>', 2], cls: ['<s>', 0] },
    model: { type: 'BPE', vocab: BPE_VOCAB, merges: BPE_MERGES },
  },
  bpe_plain: {
    normalizer: { type: 'Sequence', normalizers: [{ type: 'NFD' }, { type: 'Lowercase' }, { type: 'StripAccents' }] },
    pre_tokenizer: { type: 'Whitespace' },
    model: { type: 'BPE', vocab: { '[UNK]': 0, '[CLS]': 1, '[SEP]': 2, t: 3, h: 4, e: 5, th: 6, the: 7, m: 8, o: 9, d: 10, l: 11,
      mo: 12, mod: 13, model: 14, el: 15, c: 16, a: 17, f: 18, caf: 19, cafe: 20, ca: 21 },
    merges: [['t', 'h'], ['th', 'e'], ['m', 'o'], ['mo', 'd'], ['e', 'l'], ['mod', 'el'], ['c', 'a'], ['ca', 'f'], ['caf', 'e']] },
  },
  unigram: {
    normalizer: { type: 'Sequence', normalizers: [
      { type: 'Replace', pattern: { String: '``' }, content: '"' },
      { type: 'Replace', pattern: { Regex: ' {2,}' }, content: ' ' },
      { type: 'Replace', pattern: { Regex: '(\\d)x(\\d)' }, content: '$1 x $2' },
      { type: 'NFKC' }] },
    pre_tokenizer: { type: 'Metaspace', replacement: '▁', prepend_scheme: 'never' },
    post_processor: { type: 'TemplateProcessing', special_tokens: { '<s>': { id: '<s>', ids: [0] }, '</s>': { id: '</s>', ids: [2] } } },
    added_tokens: [{ id: 41, content: '<mask>', special: true }, { id: 'bad', content: '<bad>' }],
    model: { type: 'Unigram', unk_id: 3, vocab: UNIGRAM_VOCAB },
  },
  unigram_inferred_metaspace: {
    model: { vocab: UNIGRAM_VOCAB },
  },
};
const TOKENIZER_TEXTS = [
  'The model surface energy catalysts.', 'Unknown résumé CAFÉ café', '中文学习 中 文', 'H2O (x-ray), h2o.', '  the   model  ',
  'catalyst-catalysts,(the)', 'abc abcbcb ab', 'supercalifragilistic word', '\u0001control\u007f chars\uFFFD', '',
  ' \t\n ', 'emoji 😀 test', '``quoted`` 3x4 grid', 'ﬁ ligature ｆｕｌｌ', 'the the the the the the the the the the',
  englishSentence(10, 30), chineseSentence(10, 30), `${englishSentence()} ${chineseSentence()}`,
];
const tokenizers = Object.entries(TOKENIZER_CONFIGS).map(([name, config]) => {
  const tokenizer = loadTokenizerFromJson(JSON.stringify(config));
  return {
    name, config,
    cases: TOKENIZER_TEXTS.flatMap((text) => [8, 12, 512].map((maxLength) => ({
      text, max_length: maxLength, expected: tokenizer.encodeSingle(text, maxLength),
    }))),
    batch: (() => {
      const encoded = tokenizer.encodeBatch(TOKENIZER_TEXTS.slice(0, 4), 16);
      return { texts: TOKENIZER_TEXTS.slice(0, 4), max_length: 16, seq_length: encoded.seqLength,
        input_ids: Array.from(encoded.inputIds, Number), attention_mask: Array.from(encoded.attentionMask, Number) };
    })(),
  };
});

const profiles = [];
for (const [model, maxSeqLength, revision] of [['Xenova/paraphrase-multilingual-MiniLM-L12-v2', 512, 'a:b'],
  ['Xenova/bge-small-zh-v1.5', 256, '0123456789abcdef0123456789abcdef:fedcba9876543210fedcba9876543210'], ['model/中文', 64, 'x']]) {
  const profile = await resolveEmbeddingProfile(
    { engine: 'local-onnx', localModelId: model, localModelDir: '/anywhere', localMaxSeqLength: maxSeqLength },
    { engine: 'local-onnx', model, getModelRevision: async () => revision },
  );
  profiles.push({ model, max_seq_length: maxSeqLength, revision, expected: profile.id });
}

// --- A small index exported by the plugin -------------------------------------------------------------------------
const exported = compat.serializeVectorStoreJson({
  items: items.slice(0, 3).map((item) => ({ ...item, vector: new Float32Array(item.vector ?? vector()), dim: DIM })),
  chunks: chunks.filter((chunk) => chunk.vector && ['ITEM0000', 'ITEM0001', 'ITEM0002'].includes(chunk.itemKey))
    .map((chunk) => ({ ...chunk, vector: new Float32Array(chunk.vector), dim: DIM })),
  engine: 'local-onnx', model: 'Xenova/paraphrase-multilingual-MiniLM-L12-v2', modelFingerprint: 'local-onnx:Xenova/paraphrase-multilingual-MiniLM-L12-v2:8',
  dimension: DIM, createdAt: '2026-01-01T00:00:00.000Z',
});
exported.storeMetadata.updated_at = '2026-01-01T00:00:00.000Z';
for (const entry of exported.metadataVectors) entry.updated_at = '2026-01-01T00:00:00.000Z';

const fixture = {
  generated_by: 'skill/tests/fixtures/generate_plugin_parity.mjs',
  constants: {
    chunker_version: chunker.CHUNKER_VERSION,
    default_chunk_size: chunker.DEFAULT_PDF_CHUNK_SIZE,
    default_chunk_overlap: chunker.DEFAULT_PDF_CHUNK_OVERLAP,
    passage_layout: chunker.passageLayoutFor({ chunkSize: 1024, chunkOverlap: 128 }),
    chunking_key: chunker.chunkingKeyFor({ chunkSize: 1024, chunkOverlap: 128, maxPdfPages: 64 }),
    model_presets: provider.MODEL_PRESETS.filter((preset) => preset.engine === 'local-onnx').map((preset) => ({
      id: preset.id, dimensions: preset.dimensions, onnx_file: preset.onnxFile, pooling: preset.poolingMode,
      max_seq_length: preset.maxSeqLength,
    })),
  },
  normalize, snippets, chunking, metadata, fnv, fingerprints, reference_passages: referencePassages,
  tokenize, lexical_scores: lexicalScores, search: { items, chunks, searches, similar }, formatting, tokenizers, profiles,
  compat_export: exported,
};
await fs.writeFile(OUT, JSON.stringify(fixture) + '\n');
console.log(`Wrote ${path.relative(process.cwd(), OUT)}`);
