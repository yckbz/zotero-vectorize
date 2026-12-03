import type { DocumentChunk, ExtractedItemMetadata, PdfPageText } from '../types/vectorize.ts';

export const DEFAULT_PDF_CHUNK_SIZE = 1024;
export const DEFAULT_PDF_CHUNK_OVERLAP = 128;

/**
 * Version of the passage text this module produces. Bump it whenever the same PDF text would be chunked
 * differently: attachments indexed under another version are re-chunked on the next scan. Until then their
 * existing passages stay searchable and stay published to a shared index.
 * 2: sentence splitting keeps decimals, DOIs and URLs intact; overlaps start at word boundaries.
 */
export const CHUNKER_VERSION = 2;

/** Identifies how an attachment's passages were produced, stored with its index state. */
export function chunkingKeyFor(config: { chunkSize: number; chunkOverlap: number; maxPdfPages: number }): string {
  return `${passageLayoutFor(config)}:${config.maxPdfPages}`;
}

/** The part of a chunking key that decides passage boundaries. The page limit only decides which pages exist. */
export function passageLayoutFor(config: { chunkSize: number; chunkOverlap: number }): string {
  return `${CHUNKER_VERSION}:${config.chunkSize}:${config.chunkOverlap}`;
}

/** Whether passages stored under a chunking key were cut with the given layout. Keys from before layout tracking are empty. */
export function hasPassageLayout(chunkingKey: string, config: { chunkSize: number; chunkOverlap: number }): boolean {
  return chunkingKey.split(':').slice(0, 3).join(':') === passageLayoutFor(config);
}

export interface ChunkingOptions {
  itemID: number;
  itemKey: string;
  attachmentID: number;
  attachmentKey: string;
  attachmentTitle: string;
  chunkSize?: number;
  chunkOverlap?: number;
  minChunkSize?: number;
}

/**
 * Normalize raw extracted PDF text while preserving paragraph breaks.
 */
export function normalizePdfPageText(raw: string): string {
  if (!raw) return '';
  let text = raw
    .replace(/\r\n?/g, '\n')
    // Common PDF ligatures
    .replace(/\uFB00/g, 'ff')
    .replace(/\uFB01/g, 'fi')
    .replace(/\uFB02/g, 'fl')
    .replace(/\uFB03/g, 'ffi')
    .replace(/\uFB04/g, 'ffl')
    // Remove zero-width & soft-hyphen control chars
    .replace(/[\u00AD\u200B-\u200D\uFEFF]/g, '')
    // Join hyphenated English line wraps: "atten-\ntion" -> "attention"
    .replace(/([A-Za-z])-\n([a-z])/g, '$1$2')
    // Collapse multiple spaces/tabs inside lines
    .replace(/[ \t\u00A0]+/g, ' ');

  // Normalize excessive blank lines -> double newline paragraph separator
  text = text
    .split('\n')
    .map((line) => line.trim())
    .join('\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();

  return text;
}

/**
 * Split Zotero `PDFWorker.getFullText` output on `\f` (form feed).
 * IMPORTANT: Preserves exact 0-based `pageIndex` even when intermediate pages are blank/scanned.
 */
export function splitPdfPagesFromFulltext(rawText: string, firstPageIndex = 0): PdfPageText[] {
  if (!rawText) return [];
  const rawPages = rawText.split('\f');
  const pages: PdfPageText[] = [];
  for (let i = 0; i < rawPages.length; i++) {
    const cleaned = normalizePdfPageText(rawPages[i]);
    if (!cleaned) continue;
    const pageIndex = firstPageIndex + i;
    pages.push({
      pageIndex,
      pageLabel: String(pageIndex + 1),
      text: cleaned,
    });
  }
  return pages;
}

/**
 * Latin terminators end a sentence only before a space, so decimals ("0.66"), DOIs, URLs, version numbers and
 * ellipses stay intact. CJK terminators end one immediately. The capture keeps the separator (" " or "").
 */
const SENTENCE_BREAK = /((?<=[.!?;]) |(?<=[。！？；]) ?)/;

/**
 * Split a long block into sentence-level or soft segments respecting both EN & CJK punctuation.
 */
function splitParagraphToSegments(paragraph: string, maxSegmentLen: number): string[] {
  const clean = paragraph.replace(/\s*\n\s*/g, ' ').replace(/\s{2,}/g, ' ').trim();
  if (!clean) return [];
  if (clean.length <= maxSegmentLen) return [clean];

  const segments: string[] = [];
  // Sentences alternate with the separator that followed them, so they are rejoined exactly as written.
  const parts = clean.split(SENTENCE_BREAK);
  let buffer = '';
  let pendingSep = '';

  for (let i = 0; i < parts.length; i += 2) {
    const s = parts[i].trim();
    const sepAfter = parts[i + 1] ?? ' ';
    if (!s) continue;
    if (s.length > maxSegmentLen) {
      if (buffer) {
        segments.push(buffer);
        buffer = '';
      }
      // Hard-split oversized sentence at whitespace or safe codepoint boundaries
      let cursor = 0;
      while (cursor < s.length) {
        let end = Math.min(cursor + maxSegmentLen, s.length);
        if (end < s.length) {
          // Prefer breaking on whitespace in the latter 40% of the window
          const spaceIdx = s.lastIndexOf(' ', end);
          if (spaceIdx > cursor + Math.floor(maxSegmentLen * 0.5)) {
            end = spaceIdx;
          } else {
            // Avoid splitting UTF-16 surrogate pair
            const code = s.charCodeAt(end - 1);
            if (code >= 0xd800 && code <= 0xdbff && end < s.length) {
              end--;
            }
          }
        }
        const piece = s.slice(cursor, end).trim();
        if (piece) segments.push(piece);
        cursor = end;
        while (cursor < s.length && s[cursor] === ' ') cursor++;
      }
      continue;
    }

    const sep = buffer ? pendingSep : '';
    if (buffer.length + sep.length + s.length <= maxSegmentLen) {
      buffer += sep + s;
    } else {
      if (buffer) segments.push(buffer);
      buffer = s;
    }
    pendingSep = sepAfter;
  }
  if (buffer) segments.push(buffer);
  return segments;
}

/** Han, kana, CJK punctuation and full-width forms: scripts that do not separate words with spaces. */
const UNSPACED_CHAR = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\u3000-\u303f\uff00-\uffef]/u;

/** True for a character inside a space-delimited word, including its digits, dots, hyphens and slashes. */
function isWordChar(ch: string | undefined): boolean {
  return ch !== undefined && !/\s/.test(ch) && !UNSPACED_CHAR.test(ch);
}

function isNoiseChunk(text: string): boolean {
  const trimmed = text.trim();
  if (trimmed.length < 25) return true;
  // Pure numbers / punctuation (e.g., standalone page headers/numbers)
  const alphaNumCount = (trimmed.match(/[\p{L}\p{N}]/gu) || []).length;
  if (alphaNumCount < 12) return true;
  if (/^\d+$/.test(trimmed)) return true;
  return false;
}

export function buildSnippet(text: string, maxChars = 280): string {
  const clean = text.replace(/\s+/g, ' ').trim();
  if (clean.length <= maxChars) return clean;
  // Try to cut cleanly at space or CJK punctuation near maxChars
  let cut = maxChars;
  // A period counts only when it ends a sentence, never a decimal point or a dot inside a DOI or URL.
  let period = clean.lastIndexOf('.', maxChars);
  while (period > 0 && clean[period + 1] !== ' ') period = clean.lastIndexOf('.', period - 1);
  const punct = Math.max(
    clean.lastIndexOf(' ', maxChars),
    clean.lastIndexOf('。', maxChars),
    clean.lastIndexOf('，', maxChars),
    period
  );
  if (punct > Math.floor(maxChars * 0.65)) {
    cut = punct + (clean[punct] === ' ' ? 0 : 1);
  }
  return clean.slice(0, cut).trim() + '…';
}

/**
 * Chunk extracted PDF pages into paragraph-aware overlapping chunks with exact `pageIndex`.
 */
export function chunkDocumentPages(pages: PdfPageText[], options: ChunkingOptions): DocumentChunk[] {
  const chunkSize = Math.max(180, options.chunkSize ?? DEFAULT_PDF_CHUNK_SIZE);
  const chunkOverlap = Math.max(0, Math.min(Math.floor(chunkSize * 0.5), options.chunkOverlap ?? DEFAULT_PDF_CHUNK_OVERLAP));
  const minChunkSize = Math.max(25, options.minChunkSize ?? 60);

  const chunks: DocumentChunk[] = [];
  let globalOffset = 0;

  for (const page of pages) {
    const paragraphs = page.text
      .split(/\n{2,}/)
      .map((p) => p.trim())
      .filter(Boolean);

    const units: string[] = [];
    for (const para of paragraphs) {
      units.push(...splitParagraphToSegments(para, chunkOverlap > 0 ? chunkSize - chunkOverlap - 1 : chunkSize));
    }

    let currentParts: string[] = [];
    let currentLen = 0;
    let chunkStart = globalOffset;
    let overlapPrefix = '';

    const flushChunk = (force = false) => {
      const text = currentParts.join(' ').replace(/\s{2,}/g, ' ').trim();
      if (!text) return;
      if (!force && text.length < minChunkSize) return;
      if (isNoiseChunk(text)) return;

      const chunkIndex = chunks.length;
      chunks.push({
        chunkId: `${options.attachmentKey}#${chunkIndex}`,
        itemID: options.itemID,
        itemKey: options.itemKey,
        attachmentID: options.attachmentID,
        attachmentKey: options.attachmentKey,
        attachmentTitle: options.attachmentTitle,
        chunkIndex,
        pageIndex: page.pageIndex,
        pageLabel: page.pageLabel,
        charStart: chunkStart,
        charEnd: chunkStart + text.length,
        text,
        snippet: buildSnippet(text),
      });
    };

    for (let u = 0; u < units.length; u++) {
      const unit = units[u];
      const addedLen = (currentParts.length > 0 ? 1 : 0) + unit.length;

      if (currentParts.length > 0 && currentLen + addedLen > chunkSize) {
        flushChunk(true);

        overlapPrefix = '';
        if (chunkOverlap > 0) {
          const previous = currentParts.join(' ');
          let start = Math.max(0, previous.length - chunkOverlap);
          const firstCode = previous.charCodeAt(start);
          if (firstCode >= 0xdc00 && firstCode <= 0xdfff) start++;
          // Start the overlap after the word it would cut, so it never opens with a fragment such as ".86" or
          // "ödinger". The word ends at a space or at text written without spaces (CJK), which is cut where it
          // falls; this keeps the overlap when a Latin token sits inside Chinese text.
          if (start > 0 && isWordChar(previous[start - 1]) && isWordChar(previous[start])) {
            let end = start;
            while (end < previous.length && isWordChar(previous[end])) end++;
            if (end < previous.length) start = end;
          }
          overlapPrefix = previous.slice(start).trimStart();
        }
        currentParts = overlapPrefix ? [overlapPrefix] : [];
        currentLen = overlapPrefix.length;
        chunkStart = globalOffset - (overlapPrefix ? overlapPrefix.length + 1 : 0);
      }

      currentParts.push(unit);
      currentLen += (currentParts.length > 1 ? 1 : 0) + unit.length;
      globalOffset += unit.length + 1;
    }

    // Flush remaining text on page (merge short tail if possible or emit if meaningful)
    if (currentParts.length > 0) {
      const tailText = currentParts.join(' ').replace(/\s{2,}/g, ' ').trim();
      const newTail = overlapPrefix ? tailText.slice(overlapPrefix.length + 1) : tailText;
      if (!isNoiseChunk(tailText)) {
        if (
          newTail.length < minChunkSize &&
          chunks.length > 0 &&
          chunks[chunks.length - 1].pageIndex === page.pageIndex &&
          chunks[chunks.length - 1].text.length + newTail.length + 1 <= chunkSize
        ) {
          const prev = chunks[chunks.length - 1];
          prev.text = `${prev.text} ${newTail}`.trim();
          prev.charEnd += newTail.length + 1;
          prev.snippet = buildSnippet(prev.text);
        } else {
          flushChunk(true);
        }
      }
    }
  }

  return chunks;
}

export function composeMetadataText(
  meta: Omit<ExtractedItemMetadata, 'canonicalText' | 'metadataHash'>
): string {
  const parts: string[] = [];
  if (meta.title) parts.push(`Title: ${meta.title}`);
  if (meta.creators) parts.push(`Authors: ${meta.creators}`);
  if (meta.year) parts.push(`Year: ${meta.year}`);
  if (meta.publicationTitle) parts.push(`Venue: ${meta.publicationTitle}`);
  if (meta.tags.length > 0) parts.push(`Tags: ${meta.tags.join(', ')}`);
  if (meta.abstractNote) parts.push(`Abstract: ${meta.abstractNote}`);
  if (meta.doi) parts.push(`DOI: ${meta.doi}`);
  return parts.join('\n').trim();
}
