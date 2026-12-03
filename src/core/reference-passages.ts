/**
 * Recognizes passages that are part of a paper's reference list, so a search for a paper's title does not
 * return the papers that merely cite it.
 *
 * A passage counts as a bibliography when, per 1000 characters, it has several author name patterns
 * ("Smith, J.;", "J. Smith,", "Smith JA,") and several publication tails ("2021, 11, 12264",
 * "57 (2018) 15476"). Body text cites with markers ("[12]") or author-year pairs, which have no volume and
 * page tail, so it does not qualify. Chinese reference entries (GB/T 7714) have no Latin initials and are left
 * searchable, as before. Short passages are scored as if they had 300 characters, so one citation in a short
 * tail does not reach the thresholds.
 *
 * Lists whose entries end in an article number ("Phys. Rev. B 54, 1703 (1996)") or in the Wiley form
 * ("19 (2025): 29242") are recognized by a stricter second check. It only applies when the passage starts and
 * ends inside entries and has no prose sentence, so a passage where the body text, endnotes or acknowledgements
 * meet the reference list stays searchable.
 */

const AUTHOR = /(?:\b\p{Lu}[\p{Ll}\p{M}'-]+,? (?:\p{Lu}\.[ -]?){1,3}[,;]|\b(?:\p{Lu}\.[ -]?){1,3} ?\p{Lu}[\p{Ll}\p{M}'-]+[,;]|\b\p{Lu}[\p{Ll}'-]+ \p{Lu}{1,3},)/gu;
const ET_AL = /\bet al\.?/g;
const PUBLICATION_TAIL = /\b(?:18|19|20)\d{2}[a-z]?[,;] ?\d{1,4}(?: ?\(\d+\))?[,:] ?\d{1,7}|\b\d{1,4} \((?:18|19|20)\d{2}\)[ ,]+\d{1,7}|\b\d{1,4}, \d{1,7}[–−-]\d{1,7} \((?:18|19|20)\d{2}\)/g;
// "54, 1703 (1996)", "99, L041104 (2019)" and "19 (2025): 29242"; only used by the stricter check.
const ARTICLE_TAIL = /\b\d{1,4}, [A-Z]?\d{1,7} \((?:18|19|20)\d{2}\)|\b\d{1,4} \((?:18|19|20)\d{2}\): ?[A-Z]?\d{1,7}/g;
const DOI = /\b10\.\d{4,9}\/\S+/g;
const ENTRY_NUMBER = /(?:^|[ .])(?:\[\d{1,3}\]|\(\d{1,3}\)) \p{Lu}/gu;
const YEAR = /\b(?:18|19|20)\d{2}[a-z]?\b/g;
const PROSE_WORD = /\b(?:we|our|is|are|was|were|can|could|this|these|which|however|shown|thus|therefore|here|while|when)\b/gi;
const EDGE_CHARS = 200;

function count(text: string, pattern: RegExp): number {
  return text.match(pattern)?.length ?? 0;
}

function isDenseList(text: string, tailCount: number, perThousand: number): boolean {
  // Cheap gates first: most body passages have too few publication tails or years to qualify.
  const tails = tailCount * perThousand;
  if (tails < 2) return false;
  const years = count(text, YEAR) * perThousand;
  if (years < 3) return false;
  const authors = count(text, AUTHOR) * perThousand;
  if (authors < 3) return false;
  const score = authors + 2 * tails + count(text, DOI) * perThousand +
    0.5 * count(text, ET_AL) * perThousand + 0.5 * count(text, ENTRY_NUMBER) * perThousand;
  return score >= 12;
}

function looksLikeEntry(text: string): boolean {
  return count(text, AUTHOR) > 0 || count(text, PUBLICATION_TAIL) > 0 || count(text, ARTICLE_TAIL) > 0;
}

// A sentence of ten or more words with no year and two or more function words reads as prose.
function hasProseSentence(text: string): boolean {
  return text.split(/(?<=[.!?])\s+/).some((sentence) =>
    count(sentence, YEAR) === 0 && sentence.split(/\s+/).length >= 10 && count(sentence, PROSE_WORD) >= 2);
}

/** True when the passage reads as a list of bibliography entries rather than prose. */
export function isBibliographyPassage(text: string): boolean {
  if (!text) return false;
  const perThousand = 1000 / Math.max(300, text.length);
  const tails = count(text, PUBLICATION_TAIL);
  if (isDenseList(text, tails, perThousand)) return true;
  const articleTails = count(text, ARTICLE_TAIL);
  return articleTails > 0 && isDenseList(text, tails + articleTails, perThousand) &&
    looksLikeEntry(text.slice(0, EDGE_CHARS)) && looksLikeEntry(text.slice(-EDGE_CHARS)) && !hasProseSentence(text);
}
