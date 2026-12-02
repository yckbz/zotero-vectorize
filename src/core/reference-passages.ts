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
 */

const AUTHOR = /(?:\b\p{Lu}[\p{Ll}\p{M}'-]+,? (?:\p{Lu}\.[ -]?){1,3}[,;]|\b(?:\p{Lu}\.[ -]?){1,3} ?\p{Lu}[\p{Ll}\p{M}'-]+[,;]|\b\p{Lu}[\p{Ll}'-]+ \p{Lu}{1,3},)/gu;
const ET_AL = /\bet al\.?/g;
const PUBLICATION_TAIL = /\b(?:18|19|20)\d{2}[a-z]?[,;] ?\d{1,4}(?: ?\(\d+\))?[,:] ?\d{1,7}|\b\d{1,4} \((?:18|19|20)\d{2}\)[ ,]+\d{1,7}|\b\d{1,4}, \d{1,7}[–−-]\d{1,7} \((?:18|19|20)\d{2}\)/g;
const DOI = /\b10\.\d{4,9}\/\S+/g;
const ENTRY_NUMBER = /(?:^|[ .])(?:\[\d{1,3}\]|\(\d{1,3}\)) \p{Lu}/gu;
const YEAR = /\b(?:18|19|20)\d{2}[a-z]?\b/g;

function count(text: string, pattern: RegExp): number {
  return text.match(pattern)?.length ?? 0;
}

/** True when the passage reads as a list of bibliography entries rather than prose. */
export function isBibliographyPassage(text: string): boolean {
  if (!text) return false;
  const perThousand = 1000 / Math.max(300, text.length);
  // Cheap gates first: most body passages have too few publication tails or years to qualify.
  const tails = count(text, PUBLICATION_TAIL) * perThousand;
  if (tails < 2) return false;
  const years = count(text, YEAR) * perThousand;
  if (years < 3) return false;
  const authors = count(text, AUTHOR) * perThousand;
  if (authors < 3) return false;
  const score = authors + 2 * tails + count(text, DOI) * perThousand +
    0.5 * count(text, ET_AL) * perThousand + 0.5 * count(text, ENTRY_NUMBER) * perThousand;
  return score >= 12;
}
