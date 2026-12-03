import test from 'node:test';
import assert from 'node:assert/strict';
import { importTs } from './_helper.mjs';

const chunker = await importTs('src/core/chunker.ts');

test('splitPdfPagesFromFulltext preserves exact 0-based pageIndex across blank pages', () => {
  const raw = [
    'Introduction to atten-\ntion mechanisms and \uFB01ltering.',
    '   \n\n  ', // Blank / scanned page index 1
    '', // Empty page index 2
    'Page four discusses sparse \uFB02ow and e\uFB03ciency in detail.',
  ].join('\f');

  const pages = chunker.splitPdfPagesFromFulltext(raw);
  assert.equal(pages.length, 2);
  assert.equal(pages[0].pageIndex, 0);
  assert.equal(pages[0].pageLabel, '1');
  assert.match(pages[0].text, /attention mechanisms and filtering/);

  // Page 4 (0-based index 3) MUST remain pageIndex=3, never shifted to 1!
  assert.equal(pages[1].pageIndex, 3);
  assert.equal(pages[1].pageLabel, '4');
  assert.match(pages[1].text, /sparse flow and efficiency/);
});

test('chunkDocumentPages chunks paragraphs with overlap, exact pageIndex, and filters noise', () => {
  const pages = [
    { pageIndex: 0, pageLabel: '1', text: '12' }, // pure page number noise
    {
      pageIndex: 4,
      pageLabel: '5',
      text: [
        'Sparse attention reduces quadratic complexity in long-context transformers by restricting key-value interactions across distant sequence tokens.',
        'Experiments across multiple academic benchmarks confirm significant throughput gains without sacrificing reasoning accuracy on downstream evaluation tasks.',
        'Further ablation studies demonstrate that block-sparse routing preserves retrieval precision across 128k token windows.',
      ].join('\n\n'),
    },
  ];

  const chunks = chunker.chunkDocumentPages(pages, {
    itemID: 10,
    itemKey: 'ITEM10',
    attachmentID: 20,
    attachmentKey: 'ATT20',
    attachmentTitle: 'paper.pdf',
    chunkSize: 220,
    chunkOverlap: 60,
  });

  assert.ok(chunks.length >= 2, `Expected >= 2 chunks, got ${chunks.length}`);
  for (let i = 0; i < chunks.length; i++) {
    assert.equal(chunks[i].pageIndex, 4);
    assert.equal(chunks[i].pageLabel, '5');
    assert.equal(chunks[i].chunkId, `ATT20#${i}`);
    assert.ok(chunks[i].text.length >= 25);
    assert.ok(chunks[i].snippet.length > 0);
  }
});

test('chunkDocumentPages handles oversized sentences and surrogate pairs without splitting UTF-16 pairs', () => {
  const longText = '🧪'.repeat(20) + ' ' + 'word '.repeat(120);
  const chunks = chunker.chunkDocumentPages(
    [{ pageIndex: 0, pageLabel: '1', text: longText }],
    {
      itemID: 1,
      itemKey: 'K1',
      attachmentID: 2,
      attachmentKey: 'A2',
      attachmentTitle: 'emoji.pdf',
      chunkSize: 180,
      chunkOverlap: 30,
    }
  );
  assert.ok(chunks.length >= 2);
  for (const c of chunks) {
    // Ensure no unpaired surrogate code units
    assert.equal(c.text, c.text.toWellFormed ? c.text.toWellFormed() : c.text);
  }
});

test('chunk size includes overlap and a short final paragraph', () => {
  const blocks = [
    'diffusion '.repeat(19).trim(),
    'conductivity '.repeat(13).trim(),
    'Final results remain reproducible.',
  ];
  const chunks = chunker.chunkDocumentPages(
    [{ pageIndex: 0, pageLabel: '1', text: blocks.join('\n\n') }],
    { itemID: 1, itemKey: 'K1', attachmentID: 2, attachmentKey: 'A2',
      attachmentTitle: 'bounds.pdf', chunkSize: 180, chunkOverlap: 40 }
  );
  const page = blocks.join(' ');
  assert.ok(chunks.length > 1);
  for (const c of chunks) {
    assert.ok(c.text.length <= 180);
    assert.equal(c.text, page.slice(c.charStart, c.charEnd));
  }
  assert.ok(chunks.some((c) => c.text.endsWith(blocks.at(-1))));
});

test('buildSnippet truncates cleanly with ellipsis', () => {
  const s = chunker.buildSnippet('Alpha beta gamma delta epsilon zeta eta theta iota kappa lambda.', 30);
  assert.ok(s.endsWith('…'));
  assert.ok(s.length <= 32);
});

const opts = (chunkSize, chunkOverlap) => ({ itemID: 1, itemKey: 'K1', attachmentID: 2, attachmentKey: 'A2',
  attachmentTitle: 'numbers.pdf', chunkSize, chunkOverlap });

// Long single-paragraph text full of dotted tokens, as Zotero's PDF worker returns most pages.
const NUMERIC_PARAGRAPH = Array.from({ length: 40 }, (_, i) =>
  `Run ${i} gave 0.${66 + i} eV and ${99 - i}.2% yield (R2 = 0.86), see https://doi.org/10.1021/acs.jpca.5b0${i} ` +
  `and v1.2.${i}; e.g. Fig.${i} shows p<0.05;the rest... was fine!Really. Schrödinger-type ${i}.`
).join(' ');

test('long paragraphs keep decimals, DOIs, URLs and ellipses intact', () => {
  for (const [size, overlap] of [[1024, 256], [400, 80], [220, 60]]) {
    const chunks = chunker.chunkDocumentPages([{ pageIndex: 0, pageLabel: '1', text: NUMERIC_PARAGRAPH }], opts(size, overlap));
    assert.ok(chunks.length > 2);
    for (const c of chunks) {
      assert.equal(c.text, NUMERIC_PARAGRAPH.slice(c.charStart, c.charEnd));
      assert.doesNotMatch(c.text, /\d\. \d|doi\. org|\.\s\.|e\. g\./);
    }
    assert.ok(chunks.some((c) => c.text.includes('0.66 eV and 99.2% yield')));
    assert.ok(chunks.some((c) => c.text.includes('https://doi.org/10.1021/acs.jpca.5b00')));
  }
});

test('overlaps start at a word boundary instead of inside a token', () => {
  for (const [size, overlap] of [[1024, 256], [400, 80], [300, 97], [220, 60]]) {
    const chunks = chunker.chunkDocumentPages([{ pageIndex: 0, pageLabel: '1', text: NUMERIC_PARAGRAPH }], opts(size, overlap));
    for (const c of chunks) {
      assert.ok(c.charStart === 0 || NUMERIC_PARAGRAPH[c.charStart - 1] === ' ',
        `chunk starts mid-token: …${NUMERIC_PARAGRAPH.slice(c.charStart - 10, c.charStart)}|${c.text.slice(0, 10)}`);
    }
  }
});

test('Chinese sentences are rejoined without inserted spaces and still overlap', () => {
  const sentence = (i) => `第${i}组实验结果表明催化剂的过电位降低了零点二伏特，选择性明显提升。是否显著？是的；`;
  const text = Array.from({ length: 60 }, (_, i) => sentence(i)).join('');
  const chunks = chunker.chunkDocumentPages([{ pageIndex: 0, pageLabel: '1', text }], opts(400, 80));
  assert.ok(chunks.length > 2);
  for (const c of chunks) {
    // Segments of one paragraph are still joined by a space, at most once per segment boundary.
    assert.ok((c.text.match(/ /g) || []).length <= 2, c.text);
    assert.ok(text.includes(c.text.replace(/ /g, '')));
  }
  for (let i = 1; i < chunks.length; i++) {
    // Long enough to include a sentence number, so it can only match the overlap itself.
    assert.ok(chunks[i - 1].text.replace(/ /g, '').includes(chunks[i].text.replace(/ /g, '').slice(0, 60)));
  }
});

test('Latin tokens inside Chinese text are not cut, and the overlap is kept', () => {
  const text = Array.from({ length: 60 }, (_, i) =>
    `第${i}组使用Pt/C催化剂在0.${i}V下测得电流密度为12.5mA/cm2，选择性明显提升。`).join('');
  const chunks = chunker.chunkDocumentPages([{ pageIndex: 0, pageLabel: '1', text }], opts(400, 80));
  assert.ok(chunks.length > 2);
  const latin = /[A-Za-z0-9./]/;
  for (let i = 1; i < chunks.length; i++) {
    const head = chunks[i].text.slice(0, 40);
    const at = chunks[i - 1].text.lastIndexOf(head);
    assert.ok(at > 0, `overlap lost before chunk ${i}`);
    assert.ok(!(latin.test(chunks[i - 1].text[at - 1]) && latin.test(head[0])), `chunk ${i} starts mid-token: ${head}`);
  }
});

test('buildSnippet never cuts at a decimal point but keeps a sentence-ending period', () => {
  const lead = 'word '.repeat(10);
  const decimal = `${lead}gap 0.66 eV and more text after the value`;
  const at = decimal.indexOf('0.66');
  assert.equal(chunker.buildSnippet(decimal, at + 2), `${lead}gap…`);

  const sentence = `${lead}end. next sentence continues for a while`;
  assert.equal(chunker.buildSnippet(sentence, sentence.indexOf('.')), `${lead}end.…`);
});

test('chunkingKeyFor carries the chunker version', () => {
  assert.equal(chunker.CHUNKER_VERSION, 2);
  assert.equal(chunker.chunkingKeyFor({ chunkSize: 1024, chunkOverlap: 256, maxPdfPages: 64 }), '2:1024:256:64');
});

test('hasPassageLayout compares passage boundaries and ignores the page limit', () => {
  const layout = { chunkSize: 1024, chunkOverlap: 256 };
  assert.equal(chunker.hasPassageLayout('2:1024:256:64', layout), true);
  assert.equal(chunker.hasPassageLayout('2:1024:256:0', layout), true);
  assert.equal(chunker.hasPassageLayout('1:1024:256:64', layout), false);
  assert.equal(chunker.hasPassageLayout('2:1024:128:64', layout), false);
  assert.equal(chunker.hasPassageLayout('', layout), false);
});
