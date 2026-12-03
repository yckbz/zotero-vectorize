import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import { importTs } from './_helper.mjs';

const { isBibliographyPassage } = await importTs('src/core/reference-passages.ts');
const { VectorSearchIndex } = await importTs('src/core/search-engine.ts');
const { DEFAULT_CONFIG } = await importTs('src/zotero/config.ts');
const { syncHeader, syncSearchConfig } = await importTs('src/zotero/sync-snapshot.ts');

const ACS_LIST = [
  '(12) Smith, J.; Chan, A. B.; Liu, C. Machine Learning Potentials for Confined Water. J. Am. Chem. Soc. 2021, 143, 12264−12270.',
  '(13) Zhang, L.; Han, J.; Wang, H.; Car, R.; E, W. Deep Potential Molecular Dynamics. Phys. Rev. Lett. 2018, 120, 143001.',
  '(14) Ringe, S.; Hörmann, N. G.; Oberhofer, H.; Reuter, K. Implicit Solvation Methods for Catalysis. Chem. Rev. 2022, 122, 10777−10820.',
  '(15) Chen, X.; Peng, M.; Xiao, D.; Liu, H.; Ma, D. Fully Exposed Metal Clusters in Alkane Dehydrogenation. ACS Catal. 2022, 12, 12720.',
  '(16) Resta, R.; Vanderbilt, D. Theory of Polarization: A Modern Approach. Top. Appl. Phys. 2007, 105, 31−68.',
  '(17) Luan, D.; Xiao, J. Adaptive Electric Fields Embedded Electrochemical Barrier Calculations. J. Phys. Chem. Lett. 2023, 14, 685−693.',
].join(' ');
const NATURE_LIST = [
  '26. Lazzeri, G., Jung, H., Bolhuis, P. G. & Covino, R. Molecular free energies from deep learning. J. Chem. Theory Comput. 19, 9060–9076 (2023).',
  '27. Chen, Y., Hoskins, J., Khoo, Y. & Lindsey, M. Committor functions via tensor networks. J. Comput. Phys. 472, 111646 (2023).',
  '28. Schubert, E. & Lenssen, L. Fast k-medoids clustering in rust and Python. J. Open Source Softw. 7, 4183 (2022).',
  '29. Bolhuis, P. G., Dellago, C. & Chandler, D. Reaction coordinates of biomolecular isomerization. Proc. Natl Acad. Sci. USA 97, 5877–5882 (2000).',
  '30. Raucci, U., Sanchez, D. M., Martínez, T. J. & Parrinello, M. Enhanced sampling aided design of molecular photoswitches. J. Am. Chem. Soc. 144, 19265–19271 (2022).',
].join(' ');
const ELSEVIER_LIST = [
  '[14] G. Ye, S. Liu, K. Huang, S. Wang, Domain-confined etching strategy for defective carbon, Adv. Mater. 33 (2021) 2103133.',
  '[15] W. Zhang, J. Zeng, H. Liu, Z. Shi, CoxNi1−x nanoalloys on N-doped carbon nanofibers, Angew. Chem. Int. Ed. 57 (2018) 15476–15480.',
  '[16] W. Zhu, R. Michalsky, O. Metin, H. Lv, S. Guo, Monodisperse Au nanoparticles for CO2 reduction, J. Am. Chem. Soc. 135 (2013) 16833–16836.',
  '[17] A.A. Peterson, J.K. Nørskov, Activity descriptors for CO2 electroreduction to methane, J. Phys. Chem. Lett. 3 (2012) 251–258.',
  '[18] K. Chan, C. Tsai, H.A. Hansen, J.K. Nørskov, Molybdenum sulfides as catalysts for CO2 reduction, ChemCatChem 6 (2014) 1899–1905.',
].join(' ');
// Nature and APS lists with article numbers instead of page ranges, and an AIP endnote list without spaces.
const ARTICLE_NUMBER_LIST = [
  '28. Hartwigsen, C., Goedecker, S. & Hutter, J. Relativistic separable dual-space Gaussian pseudopotentials. Phys. Rev. B 58, 3641 (1998).',
  '29. Ringe, S. et al. Double layer charging driven carbon dioxide adsorption limits electrocatalysis. Nat. Commun. 11, 33 (2020).',
  '30. Grimme, S., Antony, J., Ehrlich, S. & Krieg, H. A consistent and accurate ab initio parametrization. J. Chem. Phys. 132, 154104 (2010).',
  '31. Cheng, T., Xiao, H. & Goddard, W. A. Full atomistic reaction mechanism with kinetics for CO reduction. Proc. Natl Acad. Sci. USA 114, 1795 (2017).',
  '32. Zhang, Y. & Jiang, B. Universal machine learning for the response of atomistic systems. Phys. Rev. B 107, L041104 (2023).',
].join(' ');
const AIP_ENDNOTES = '4W. H. Miller,J. Chem. Phys. 61, 1823 (1974). 5W. H. Miller, S. D. Schwartz, and J. W. Tromp,J. Chem. Phys. 79, ' +
  '4889 (1983). 14O. O. Mesele and W. H. Thompson,J. Chem. Phys. 145, 134107 (2016). 15Y. S. Lin, P. A. Pieniazek, M. Yang, and ' +
  'J. L. Skinner,J. Chem. Phys. 132, 174505 (2010). 16H. J. Bakker and J. L. Skinner,Chem. Rev. 110, 1498 (2010).';
const WILEY_LIST = [
  '47. C. Yang, C. Wu, W. Xie, D. Xie, and P. Hu, “General Reactive Element-Based Machine Learning Potentials,” Nature Catalysis 8 (2025): 891–900.',
  '48. J. D. Bjerregaard, M. Votsmeier, and H. Grönbeck, “Influence of Aluminium Distribution on Diffusion in Cu-CHA,” Chemical Science 13 (2022): 10238–10250.',
  '49. Z. Zhang, B. Zandkarimi, and A. N. Alexandrova, “Ensembles of Metastable States Govern Heterogeneous Catalysis,” Accounts of Chemical Research 53 (2020): 447–458.',
  '50. L. Zhang, J. Han, H. Wang, R. Car, and W. E, “Deep Potential Molecular Dynamics,” Physical Review Letters 120 (2018): 143001.',
].join(' ');
const BODY_WITH_CITATIONS =
  'Machine learning potentials have been applied to water at metal interfaces (12, 13). Recently, Smith et al. ' +
  'reported that the free energy barrier of the Volmer step decreases from 1.27 eV to 0.66 eV when K+ cations ' +
  'accumulate near the surface [14–16], in line with earlier work by Zhang and co-workers (Zhang et al., 2021). ' +
  'In 2022 and 2023 these simulations were extended to 1 ns trajectories with 512 water molecules, and the ' +
  'resulting interfacial structure agrees with spectroscopy reported in 2019 and 2020 within 0.1 Å.';
const TABLE_WITH_JOURNAL_HEADER =
  'Table 1. Reaction Free Energies (eV) 0.35 0.15 −0.02 0.00 0.33 0.15 Volmer step 0.97 0.96 0.30 0.29 1.27 1.25 ' +
  'Heyrovsky step 0.79 0.57 0.04 0.23 0.83 0.80 aThe unit is eV. Journal of the American Chemical Society ' +
  'pubs.acs.org/JACS Article https://doi.org/10.1021/jacs.3c01234 J. Am. Chem. Soc. 2023, 145, 12345−12356';
const CHINESE_BODY =
  '近年来，机器学习势函数在材料模拟领域得到了广泛关注[1-3]。张等人[4]于2020年提出了基于图神经网络的势函数，' +
  '随后李等[5,6]在2021年将其推广到电催化体系。与传统密度泛函理论相比，该方法的计算效率提高了2~3个数量级[7]。' +
  '然而，2022年以来的研究表明[8-10]，模型在外推区域的误差仍然较大。';
const GBT_CHINESE_LIST = Array.from({ length: 8 }, (_, i) =>
  `[${i + 1}] 张三, 李四, 王五. 二维受限水的相变行为研究[J]. 物理学报, ${2012 + i}, 69(3): 036801.`).join(' ');

test('Bibliography entries in common Western styles are recognized', () => {
  assert.equal(isBibliographyPassage(ACS_LIST), true);
  assert.equal(isBibliographyPassage(NATURE_LIST), true);
  assert.equal(isBibliographyPassage(ELSEVIER_LIST), true);
  // A page tail that holds a single entry is still part of the list.
  assert.equal(isBibliographyPassage(ACS_LIST.slice(0, 125)), true);
  // Article numbers without a page range ("58, 3641 (1998)") and Wiley tails ("8 (2025): 891").
  assert.equal(isBibliographyPassage(ARTICLE_NUMBER_LIST), true);
  assert.equal(isBibliographyPassage(AIP_ENDNOTES), true);
  assert.equal(isBibliographyPassage(WILEY_LIST), true);
});

test('Prose, tables and Chinese text are never treated as a bibliography', () => {
  assert.equal(isBibliographyPassage(''), false);
  assert.equal(isBibliographyPassage(BODY_WITH_CITATIONS), false);
  // A journal running header next to a table once looked like a citation to a looser rule.
  assert.equal(isBibliographyPassage(TABLE_WITH_JOURNAL_HEADER), false);
  assert.equal(isBibliographyPassage(CHINESE_BODY), false);
  // Prose that cites a paper inline, even in a short page tail, is not a bibliography.
  assert.equal(isBibliographyPassage('As shown previously (Smith, J.; Chan, A. B. J. Am. Chem. Soc. 2021, 143, 12264), ' +
    'the barrier decreases with cation concentration in alkaline media.'), false);
  // Prose that cites in journal style, and number tables shaped like article-number or Wiley tails.
  assert.equal(isBibliographyPassage('The water dissociation barrier agrees with the value in Phys. Rev. Lett. 119, 016801 ' +
    '(2017) and with Nature 521, 436 (2015), while Cheng et al. reported a lower barrier in 2017. Our 2023 simulations ' +
    'use 512 water molecules, 3 ns trajectories and the revPBE-D3 functional, as in the earlier 2019 benchmark.'), false);
  assert.equal(isBibliographyPassage('Table 3. Catalyst batches. A 12, 340 (2019); B 15, 410 (2020); C 18, 520 (2021); ' +
    'D 21, 610 (2022). Turnover 4 (2020): 118, 5 (2021): 131, 6 (2022): 147, measured at 300 K and pH 13.'), false);
  // Where the body text ends and an article-number list starts, the passage keeps the body text searchable.
  assert.equal(isBibliographyPassage('When a strain is applied, the local minimum shifts from the center as shown in ' +
    'fig. S6, which indicates that asymmetric structures supersede the symmetric one. We use spline interpolation to find ' +
    'the minimum energy point. REFERENCES AND NOTES ' + ARTICLE_NUMBER_LIST), false);
  // Endnotes that explain a point in prose stay searchable even inside an article-number list.
  assert.equal(isBibliographyPassage(AIP_ENDNOTES + ' 22It can be shown that the inertial dynamics give an initial ' +
    'decay. However, it is more convenient to fit this component as an exponential decay, which does not affect the ' +
    'values obtained for the reorientation times. ' + AIP_ENDNOTES), false);
  // GB/T 7714 entries have no Latin initials: they stay searchable, as before this rule existed.
  assert.equal(isBibliographyPassage(GBT_CHINESE_LIST), false);
});

const TITLE = 'Machine Learning Potentials for Confined Water';
function item(itemID, title, vector = null) {
  return {
    itemID, itemKey: `ITEM${itemID}`, libraryID: 1, itemType: 'journalArticle', title, creators: 'A. Author',
    year: '2021', publicationTitle: 'Journal', doi: '', url: '', tags: [], abstractNote: '', metadataHash: `h${itemID}`,
    vector, dim: vector ? vector.length : 0, modelFingerprint: vector ? 'test-model' : '', updatedAt: 1,
  };
}
function chunk(itemID, chunkIndex, text, vector = null) {
  return {
    chunkId: `ATT${itemID}#${chunkIndex}`, itemID, itemKey: `ITEM${itemID}`, attachmentID: itemID * 10,
    attachmentKey: `ATT${itemID}`, attachmentTitle: 'PDF', chunkIndex, pageIndex: chunkIndex, pageLabel: String(chunkIndex + 1),
    charStart: 0, charEnd: text.length, text, snippet: text.slice(0, 280),
    vector, dim: vector ? vector.length : 0, modelFingerprint: vector ? 'test-model' : '', updatedAt: 1,
  };
}

// Paper 1 is the cited paper. Paper 2 cites it in its reference list and studies something else in its body.
const CITING_BODY = 'We study oxygen reduction on platinum electrodes with explicit solvation and fixed electrode charge ' +
  'molecular dynamics, focusing on adsorbate coverage and the role of interfacial solvent orientation under strong bias.';
function buildIndex(withVectors) {
  const v = (x, y, z) => (withVectors ? new Float32Array([x, y, z]) : null);
  const index = new VectorSearchIndex();
  index.loadAll(
    [item(1, TITLE, v(1, 0, 0)), item(2, 'Oxygen Reduction on Platinum with Explicit Solvation', v(0, 1, 0))],
    [
      chunk(1, 0, `${TITLE}. We train deep potentials for water confined in graphene nanochannels and compare phases.`, v(0.9, 0.1, 0)),
      chunk(2, 0, CITING_BODY, v(0, 1, 0)),
      chunk(2, 7, ACS_LIST, v(0.95, 0, 0.1)),
    ]
  );
  return index;
}
const options = (extra) => ({
  query: TITLE, activeModelFingerprint: 'test-model', engineLabel: 'test', mode: 'fulltext', topK: 10, ...extra,
});

test('Searching a title skips citing reference lists only when the option is on', () => {
  for (const withVectors of [false, true]) {
    const index = buildIndex(withVectors);
    const queryVector = withVectors ? new Float32Array([1, 0, 0]) : null;
    const hybridAlpha = withVectors ? 0.85 : 0;
    const base = options({ queryVector, hybridAlpha });

    const before = index.search(base);
    assert.deepEqual(before.hits.map((hit) => hit.itemID).sort(), [1, 2], 'Default search is unchanged');
    assert.equal(before.hits.find((hit) => hit.itemID === 2).bestChunk.chunkId, 'ATT2#7');

    const skipped = index.search({ ...base, skipReferencePassages: true });
    assert.deepEqual(skipped.hits.map((hit) => hit.itemID), [1]);
    assert.ok(skipped.hits.every((hit) => [hit.bestChunk, ...hit.extraHits].every((c) => c?.chunkId !== 'ATT2#7')));
    assert.equal(skipped.diagnostics.totalIndexedChunks, 3, 'Coverage still counts every indexed passage');

    // The citing paper's own text stays searchable.
    const own = index.search({ ...base, query: 'oxygen reduction platinum explicit solvation', queryVector: withVectors ? new Float32Array([0, 1, 0]) : null, skipReferencePassages: true });
    assert.equal(own.hits[0].itemID, 2);
    assert.equal(own.hits[0].bestChunk.chunkId, 'ATT2#0');

    // Switching the option off again restores the original results.
    assert.deepEqual(index.search(base).hits, before.hits);
  }
});

test('Reference-list detection follows passage updates', async () => {
  const index = buildIndex(false);
  const base = options({ queryVector: null, hybridAlpha: 0, skipReferencePassages: true });
  assert.deepEqual((await index.searchAsync(base)).hits.map((hit) => hit.itemID), [1]);
  // The citing paper is re-indexed and the same passage number now holds prose that discusses the title.
  index.replaceItemChunks(2, [chunk(2, 7, `In contrast to ${TITLE}, we model confined water with a classical force field.`)]);
  assert.deepEqual((await index.searchAsync(base)).hits.map((hit) => hit.itemID).sort(), [1, 2]);
  index.replaceItemChunks(2, [chunk(2, 7, ACS_LIST)]);
  assert.deepEqual((await index.searchAsync(base)).hits.map((hit) => hit.itemID), [1]);
});

test('The option is off by default and stays a local preference with shared indexes', async () => {
  assert.equal(DEFAULT_CONFIG.skipReferencePassages, false);
  const prefs = await fs.readFile(new URL('../addon/prefs.js', import.meta.url), 'utf8');
  assert.match(prefs, /^pref\("extensions\.zotero-vectorize\.skipReferencePassages", false\);$/m);

  const header = {
    type: 'zotero-vectorize-index', version: 1, account: 1, publisher: 'a'.repeat(24), generation: 1,
    engine: 'local-onnx', model: 'Xenova/paraphrase-multilingual-MiniLM-L12-v2', revision: 'a'.repeat(64), dimensions: 384,
    maxSeqLength: 512, chunkSize: 1024, chunkOverlap: 128, maxPdfPages: 64, defaultSearchMode: 'hybrid',
    hybridSemanticWeight: 0.85, normalizeNotation: false, maxResults: 12,
  };
  // Shared index headers are strict: adding the option there would make older versions reject them.
  assert.throws(() => syncHeader.parse({ ...header, skipReferencePassages: true }));
  const parsed = syncHeader.parse(header);
  for (const local of [false, true]) {
    assert.equal(syncSearchConfig(parsed, { ...DEFAULT_CONFIG, skipReferencePassages: local }).skipReferencePassages, local);
  }
});
