/**
 * Picks recurring topics from the indexed library, used as example queries in the command palette.
 *
 * A topic is a 2–4 word phrase from item titles, or a user tag, that occurs in several items. Only titles and
 * tags are read, never abstracts or passages, so the work stays small. Chinese titles have no word boundaries
 * and are only represented through their tags.
 *
 * Words joined by a hyphen ("first-principles", "meta-analysis", "Fe–N–C") and fixed Latin pairs ("in situ",
 * "de novo") form one unit: a phrase never starts or ends inside it, and its parts are not function words.
 *
 * Phrases are counted once per item and ranked by how many items contain them. Noise is removed by rules:
 * - Phrases that start or end with a function word (English, German, French, Spanish, Italian) or with
 *   rhetorical title words ("novel", "insight", "revisiting"). Words that are field terms elsewhere
 *   ("effect", "analysis", "high", "design") are not on that list. A function word written in capitals is an
 *   acronym ("IT", "DES") and stays a topic word.
 * - Page suffixes of saved web pages ("… | ACS Catalysis", "… - Wiley Online Library").
 * - Fragments: a phrase that mostly occurs as part of longer phrases ("reduction reaction" inside "oxygen
 *   reduction reaction" and "CO2 reduction reaction", "ab initio molecular" inside "ab initio molecular dynamics").
 * - Phrases that join two topics with "and"/"or", and modifiers that are no topic alone ("high-performance").
 * - Phrases that mostly repeat the content words of a higher ranked topic ("electrochemical reduction of CO2"
 *   after "CO2 reduction").
 * - Reading-status tags ("/unread", "已读") and anything in so many items that it describes the library as a
 *   whole rather than a topic.
 *
 * Counting builds only phrase keys. Spellings are collected in a second pass for the chosen topics alone and
 * shown in lower case unless the library keeps the capitals ("Oxygen Reduction" becomes "oxygen reduction";
 * "CO2" and "Monte Carlo" stay).
 */

export interface TopicSourceItem {
  title: string;
  tags: readonly string[];
  itemType?: string;
}

export interface TopicSuggestionOptions {
  /** Most topics to return. */
  limit?: number;
}

const DEFAULT_LIMIT = 10;
const MIN_PHRASE_WORDS = 2;
const MAX_PHRASE_WORDS = 4;
/** In a library with fewer items, a phrase in two items already counts as recurring. */
const SMALL_LIBRARY = 30;
/** With at least this many items, a phrase in a larger share of them describes the library, not a topic. */
const SHARE_CHECK_MIN_ITEMS = 20;
const MAX_ITEM_SHARE = 0.4;
/** A phrase is a fragment when longer phrases that extend it on one side reach this share of its items. */
const FRAGMENT_SHARE = 0.8;
/** A phrase is dropped when it shares more than this share of the words of a higher ranked topic. */
const OVERLAP_SHARE = 0.5;
const MAX_TAG_CHARS = 40;
/** Work between checks of the time slice: about half a millisecond each. */
const ITEMS_PER_STEP = 32;
const PHRASES_PER_STEP = 2048;
/** Longest run without yielding to the event loop, as in VectorSearchIndex.searchAsync. */
const SLICE_MS = 8;

/** A computation that pauses at points where the async driver may yield to the event loop. */
type Work<T> = Generator<void, T, void>;

const STOPWORDS = new Set([
  // English function words.
  'a', 'about', 'across', 'after', 'against', 'all', 'along', 'also', 'among', 'an', 'and', 'any', 'are', 'as',
  'at', 'be', 'been', 'being', 'between', 'beyond', 'both', 'but', 'by', 'can', 'do', 'does', 'during', 'each',
  'for', 'from', 'has', 'have', 'how', 'in', 'into', 'is', 'it', 'its', 'more', 'most', 'not', 'of', 'on',
  'one', 'or', 'other', 'our', 'over', 'part', 'such', 'than', 'that', 'the', 'their', 'them', 'there', 'these',
  'this', 'those', 'through', 'to', 'toward', 'towards', 'two', 'under', 'upon', 'using', 'versus', 'via', 'vs',
  'was', 'we', 'were', 'what', 'when', 'where', 'which', 'while', 'why', 'with', 'within', 'without',
  // German, French, Spanish and Italian function words. Those that are also element symbols are listed in
  // LOWER_CASE_STOPWORDS instead.
  'als', 'auf', 'aus', 'bei', 'dem', 'den', 'der', 'des', 'die', 'durch', 'ein', 'eine', 'einem', 'einen',
  'einer', 'eines', 'für', 'gegen', 'im', 'ist', 'mit', 'nach', 'ohne', 'oder', 'sind', 'über', 'um', 'und',
  'unter', 'vom', 'von', 'wie', 'zu', 'zum', 'zur',
  'aux', 'avec', 'dans', 'de', 'du', 'en', 'est', 'et', 'il', 'le', 'les', 'ou', 'par', 'pour', 'sont', 'sur',
  'un', 'une',
  'con', 'del', 'el', 'entre', 'las', 'lo', 'los', 'para', 'por', 'sin', 'sobre', 'una',
  'da', 'dei', 'degli', 'della', 'delle', 'di', 'ed', 'gli', 'nel', 'nella', 'per', 'su', 'uno',
  // Rhetorical title words that name no topic in any field.
  'advance', 'advances', 'approach', 'approaches', 'based', 'case', 'challenge', 'challenges', 'comprehensive',
  'efficient', 'enhancing', 'highly', 'improved', 'improving', 'insight', 'insights', 'investigation', 'novel',
  'opportunities', 'overview', 'perspective', 'perspectives', 'progress', 'promoting', 'recent', 'revisiting',
  'role', 'studies', 'study', 'understanding', 'unraveling', 'unveiling',
]);

/** Function words that are also element symbols: only function words in lower case ("la", but "La"). */
const LOWER_CASE_STOPWORDS = new Set(['al', 'au', 'ce', 'la', 'ne', 'ni', 'se', 'si']);

/** Words that join two topics; a phrase across them ("systematic review and meta-analysis") is two topics. */
const CONJUNCTIONS = new Set(['and', 'or', 'versus', 'vs', 'und', 'oder', 'sowie', 'et', 'ou', 'y', 'o', 'e', 'ed']);

/** Modifiers of quality or scale that every field uses; never a topic on their own (folded keys). */
const MODIFIER_PHRASES = new Set([
  'cost effective', 'high efficiency', 'high performance', 'high quality', 'large scale', 'long term', 'low cost',
  'real time', 'short term', 'state of the art', 'well defined',
]);

/** Latin pairs written with a space that act as one word ("in situ Raman" must not become "situ Raman"). */
const LATIN_PAIRS = new Set([
  'ab initio', 'de novo', 'ex situ', 'ex vivo', 'in silico', 'in situ', 'in vitro', 'in vivo', 'in operando',
  'per se',
]);

/** Separators that join two words into one unit: hyphen, Unicode hyphens and the en dash ("Fe–N–C"). */
const JOINERS = new Set(['-', '\u2010', '\u2011', '\u2013']);

/** Tags that track reading state or priority rather than content. Compared in lower case. */
const STATUS_TAGS = new Set([
  'read', 'unread', 'to read', 'toread', 'to-read', 'reading', 'todo', 'to do', 'done', 'important', 'favorite',
  'favourite', 'starred', 'review later', 'gelesen', 'ungelesen', 'wichtig', 'lu', 'non lu', 'à lire', 'leído',
  'pendiente', 'letto', 'da leggere', '已读', '未读', '在读', '待读', '精读', '泛读', '重要', '待办', '收藏',
]);

const CJK = /[㐀-鿿豈-﫿]/;
const WORD = /[\p{L}\p{N}]+/gu;
const LETTER = /\p{L}/u;

interface Word {
  /** Spelling as written. */
  text: string;
  /** Lower case with plural endings folded, so "Catalysts" and "catalyst" match. */
  key: string;
  /** Whether a phrase may start or end here: the word, or the unit it belongs to, names something. */
  topic: boolean;
  /** Whether the word is joined to the previous or next one in a unit ("first-principles", "in situ"). */
  joinedBefore: boolean;
  joinedAfter: boolean;
  start: number;
  end: number;
}

/** An item's title words and usable tags, split once and read by both passes. */
interface ItemText {
  title: string;
  words: Word[];
  tags: Array<{ key: string; text: string }>;
}

function foldWord(word: string): string {
  if (word.length > 4 && word.endsWith('ies')) return word.slice(0, -3) + 'y';
  if (word.length > 3 && word.endsWith('s') && !/(?:ss|us|is)$/.test(word)) return word.slice(0, -1);
  return word;
}

function plainText(text: string): string {
  return text.replace(/<[^>]*>/g, '').replace(/\s+/g, ' ').trim();
}

/** Removes the site and journal names that browsers add to the titles of saved web pages. */
function stripPageSuffix(title: string, itemType?: string): string {
  let head = title.split(' | ')[0];
  if (itemType === 'webpage') head = head.split(' - ')[0];
  return head.trim();
}

/**
 * A word that names something: not a function word, unless written in capitals as an acronym ("IT", "DES").
 * Function words that are element symbols only count as function words in lower case ("pour la", "Au").
 */
function namesSomething(text: string, key: string): boolean {
  if (key.length < 2 || !LETTER.test(key)) return false;
  const lower = text.toLowerCase();
  if (LOWER_CASE_STOPWORDS.has(lower)) return text !== lower;
  return !STOPWORDS.has(lower) || text === text.toUpperCase();
}

function splitWords(text: string): Word[] {
  const words: Word[] = [];
  for (const match of text.matchAll(WORD)) {
    const lower = match[0].toLowerCase();
    const key = foldWord(lower);
    words.push({
      text: match[0], key, topic: namesSomething(match[0], key), joinedBefore: false, joinedAfter: false,
      start: match.index, end: match.index + match[0].length,
    });
  }
  for (let i = 0; i + 1 < words.length; i++) {
    const gap = text.slice(words[i].end, words[i + 1].start);
    const pair = gap === ' ' && LATIN_PAIRS.has(`${words[i].text} ${words[i + 1].text}`.toLowerCase());
    if (JOINERS.has(gap) || pair) words[i].joinedAfter = words[i + 1].joinedBefore = true;
  }
  // A unit names something when any of its parts does ("first-principles", "x-ray", "in situ").
  for (let start = 0; start < words.length;) {
    let end = start;
    while (words[end].joinedAfter) end++;
    if (end > start) {
      const topic = words.slice(start, end + 1).some((word) => word.topic);
      for (let i = start; i <= end; i++) words[i].topic = topic;
    }
    start = end + 1;
  }
  return words;
}

function isStatusTag(tag: string): boolean {
  return STATUS_TAGS.has(tag.toLowerCase()) || !/^[\p{L}\p{N}]/u.test(tag);
}

function readItem(item: TopicSourceItem): ItemText {
  let title = stripPageSuffix(plainText(item.title || ''), item.itemType);
  // An all-capitals title has no acronyms to tell apart, so its words are read in lower case.
  if (!/\p{Ll}/u.test(title)) title = title.toLowerCase();
  const tags: ItemText['tags'] = [];
  for (const raw of item.tags) {
    const tag = plainText(raw);
    if (!tag || tag.length > MAX_TAG_CHARS || isStatusTag(tag)) continue;
    if (CJK.test(tag)) {
      if (tag.length >= 2) tags.push({ key: tag.toLowerCase(), text: tag });
      continue;
    }
    const words = splitWords(tag);
    if (words.length === 0 || words.length > MAX_PHRASE_WORDS) continue;
    if (!words[0].topic || !words[words.length - 1].topic) continue;
    tags.push({ key: words.map((w) => w.key).join(' '), text: tag });
  }
  return { title, words: title && !CJK.test(title) ? splitWords(title) : [], tags };
}

/**
 * Visits every candidate phrase of one item, title phrases first, then tags. With `firstWords`, title
 * phrases are only built where they start with one of those word keys.
 */
function visitPhrases(
  item: ItemText, visit: (key: string, surface: () => string, atStart: boolean) => void, firstWords?: ReadonlySet<string>
): void {
  const { title, words } = item;
  for (let start = 0; start < words.length; start++) {
    const first = words[start];
    if (!first.topic || first.joinedBefore || (firstWords && !firstWords.has(first.key))) continue;
    let key = first.key;
    for (let size = 2; size <= MAX_PHRASE_WORDS && start + size <= words.length; size++) {
      const last = words[start + size - 1];
      // Inner words may be function words or numbers ("density of states", "type 2 diabetes").
      if (!last.joinedBefore && CONJUNCTIONS.has(last.text.toLowerCase())) break;
      key += ' ' + last.key;
      if (size >= MIN_PHRASE_WORDS && last.topic && !last.joinedAfter) {
        visit(key, () => title.slice(first.start, last.end), start === 0);
      }
    }
  }
  // Tags are often capitalised like the start of a title.
  for (const tag of item.tags) visit(tag.key, () => tag.text, true);
}

/** Number of items that contain each phrase. */
function* countPhrases(items: readonly ItemText[]): Work<Map<string, { count: number; lastItem: number }>> {
  const entries = new Map<string, { count: number; lastItem: number }>();
  for (let index = 0; index < items.length; index++) {
    visitPhrases(items[index], (key) => {
      const entry = entries.get(key);
      if (!entry) entries.set(key, { count: 1, lastItem: index });
      else if (entry.lastItem !== index) {
        entry.count++;
        entry.lastItem = index;
      }
    });
    if (index % ITEMS_PER_STEP === ITEMS_PER_STEP - 1) yield;
  }
  return entries;
}

/**
 * Phrases that mostly occur inside longer phrases. Each candidate one word longer than another adds its count
 * to the shorter phrase it extends on the left or on the right; a side that reaches the share marks a fragment.
 */
function findFragments(candidates: ReadonlyMap<string, number>): Set<string> {
  const extendedLeft = new Map<string, number>();
  const extendedRight = new Map<string, number>();
  for (const [key, count] of candidates) {
    const space = key.indexOf(' ');
    if (space === -1) continue;
    const tail = key.slice(space + 1);
    const head = key.slice(0, key.lastIndexOf(' '));
    extendedLeft.set(tail, (extendedLeft.get(tail) ?? 0) + count);
    extendedRight.set(head, (extendedRight.get(head) ?? 0) + count);
  }
  const fragments = new Set<string>();
  for (const [key, count] of candidates) {
    const longest = Math.max(extendedLeft.get(key) ?? 0, extendedRight.get(key) ?? 0);
    if (longest >= count * FRAGMENT_SHARE) fragments.add(key);
  }
  return fragments;
}

/** Whether two phrases share more than half of their content words (function words do not count). */
function sharesMostWords(a: readonly string[], b: readonly string[]): boolean {
  const contentA = a.filter((word) => !STOPWORDS.has(word));
  const contentB = b.filter((word) => !STOPWORDS.has(word));
  const shared = contentA.filter((word) => contentB.includes(word)).length;
  return shared / Math.max(contentA.length, contentB.length, 1) > OVERLAP_SHARE;
}

function* chooseTopics(
  counts: ReadonlyMap<string, { count: number }>, itemCount: number, limit: number
): Work<string[]> {
  const minItems = itemCount < SMALL_LIBRARY ? 2 : 3;
  const maxItems = itemCount >= SHARE_CHECK_MIN_ITEMS ? Math.floor(itemCount * MAX_ITEM_SHARE) : Infinity;
  const candidates = new Map<string, number>();
  let seen = 0;
  for (const [key, { count }] of counts) {
    if (count >= minItems && count <= maxItems && !MODIFIER_PHRASES.has(key)) candidates.set(key, count);
    if (++seen % PHRASES_PER_STEP === 0) yield;
  }
  const fragments = findFragments(candidates);
  const ranked = [...candidates]
    .filter(([key]) => !fragments.has(key))
    .map(([key, count]) => ({ key, count, words: key.split(' ') }))
    .sort((a, b) => b.count - a.count || b.words.length - a.words.length || (a.key < b.key ? -1 : 1));

  const topics: typeof ranked = [];
  for (const phrase of ranked) {
    if (topics.some((topic) => sharesMostWords(phrase.words, topic.words))) continue;
    topics.push(phrase);
    if (topics.length >= limit) break;
  }
  return topics.map((topic) => topic.key);
}

/** How a topic is written across the library. */
interface Spelling {
  /** Each full spelling and how often it occurs; the most common one sets the separators ("single-atom"). */
  surfaces: Map<string, number>;
  /** Per word position, each spelling of the word and whether it was capitalised after the start of a title. */
  words: Array<{ spellings: Map<string, number>; capitalisedInside: boolean }>;
}

/** A capitalised word like "Oxygen": lower case after its first letter. */
function isCapitalised(word: string): boolean {
  return /^\p{Lu}\p{Ll}*$/u.test(word);
}

function mostCommon(counts: ReadonlyMap<string, number>, accept: (text: string) => boolean = () => true): string | undefined {
  let best: string | undefined;
  let bestCount = 0;
  for (const [text, count] of counts) {
    if (!accept(text)) continue;
    if (count > bestCount || (count === bestCount && best !== undefined && text < best)) {
      best = text;
      bestCount = count;
    }
  }
  return best;
}

/**
 * The spelling shown for a topic. Words with capitals after the first letter keep them (CO2, DFT, pH). Other
 * words are shown in lower case, unless the library never writes them so and capitalises them inside titles
 * (Monte Carlo, Title Case titles). A capital at the start of a title says nothing, so "Machine learning" at
 * the start of every title is shown as "machine learning"; a first word only ever seen capitalised there keeps
 * its capital when a later word of the phrase does ("Monte Carlo").
 */
function displayText(spelling: Spelling): string {
  const template = mostCommon(spelling.surfaces)!;
  const words = splitWords(template);
  if (words.length !== spelling.words.length) return template;
  const writtenLower = spelling.words.map(({ spellings }) => [...spellings.keys()].some((text) => text === text.toLowerCase()));
  const keepsCapital = spelling.words.map(({ capitalisedInside }, i) => capitalisedInside && !writtenLower[i]);
  if (!spelling.words[0].capitalisedInside && !writtenLower[0]) keepsCapital[0] = keepsCapital.slice(1).some(Boolean);
  let text = '';
  let end = 0;
  words.forEach((word, i) => {
    const { spellings } = spelling.words[i];
    const marked = mostCommon(spellings, (candidate) => /\p{Lu}/u.test(candidate.slice(1)));
    const shown = marked ??
      (keepsCapital[i] ? mostCommon(spellings, isCapitalised) ?? word.text : word.text.toLowerCase());
    text += template.slice(end, word.start) + shown;
    end = word.end;
  });
  return text + template.slice(end);
}

function* collectSpellings(items: readonly ItemText[], keys: readonly string[]): Work<Map<string, Spelling>> {
  const spellings = new Map<string, Spelling>(keys.map((key) => [key, { surfaces: new Map(), words: [] }]));
  const firstWords = new Set(keys.map((key) => key.split(' ')[0]));
  for (let index = 0; index < items.length; index++) {
    if (index % ITEMS_PER_STEP === ITEMS_PER_STEP - 1) yield;
    visitPhrases(items[index], (key, surface, atStart) => {
      const spelling = spellings.get(key);
      if (!spelling) return;
      const text = surface();
      spelling.surfaces.set(text, (spelling.surfaces.get(text) ?? 0) + 1);
      const words = splitWords(text);
      if (spelling.words.length === 0) {
        spelling.words = words.map(() => ({ spellings: new Map(), capitalisedInside: false }));
      }
      if (words.length !== spelling.words.length) return;
      words.forEach((word, i) => {
        const slot = spelling.words[i];
        slot.spellings.set(word.text, (slot.spellings.get(word.text) ?? 0) + 1);
        if ((i > 0 || !atStart) && isCapitalised(word.text)) slot.capitalisedInside = true;
      });
    }, firstWords);
  }
  return spellings;
}

function* extractTopics(items: readonly TopicSourceItem[], options: TopicSuggestionOptions): Work<string[]> {
  const limit = options.limit ?? DEFAULT_LIMIT;
  if (limit <= 0 || items.length === 0) return [];
  const texts: ItemText[] = [];
  for (let index = 0; index < items.length; index++) {
    texts.push(readItem(items[index]));
    if (index % ITEMS_PER_STEP === ITEMS_PER_STEP - 1) yield;
  }
  const keys = yield* chooseTopics(yield* countPhrases(texts), items.length, limit);
  const spellings = yield* collectSpellings(texts, keys);
  return keys.map((key) => displayText(spellings.get(key)!));
}

/** Ranked topics of the library, most common first. Returns fewer, or none, when the library is small. */
export function extractTopicSuggestions(
  items: readonly TopicSourceItem[], options: TopicSuggestionOptions = {}
): string[] {
  const work = extractTopics(items, options);
  let step = work.next();
  while (!step.done) step = work.next();
  return step.value;
}

/**
 * The same topics, computed in slices of a few milliseconds that yield to the event loop in between, so a
 * large library does not hold up typing in Zotero's window. Callers pass a snapshot of the items.
 */
export async function extractTopicSuggestionsAsync(
  items: readonly TopicSourceItem[], options: TopicSuggestionOptions = {}
): Promise<string[]> {
  const work = extractTopics(items, options);
  let deadline = Date.now() + SLICE_MS;
  let step = work.next();
  while (!step.done) {
    if (Date.now() >= deadline) {
      await new Promise<void>((resolve) => setTimeout(resolve, 0));
      deadline = Date.now() + SLICE_MS;
    }
    step = work.next();
  }
  return step.value;
}

/** Up to `count` topics drawn at random, shown in their ranked order. */
export function pickTopicSuggestions(topics: readonly string[], count: number, random: () => number = Math.random): string[] {
  const pool = [...topics];
  for (let i = pool.length - 1; i > 0; i--) {
    const j = Math.floor(random() * (i + 1));
    [pool[i], pool[j]] = [pool[j], pool[i]];
  }
  const picked = new Set(pool.slice(0, Math.max(0, count)));
  return topics.filter((topic) => picked.has(topic));
}
