# Data format

The store is the Zotero Vectorize plugin's "Three-File Vector JSON" (schema version `1.0`). The plugin exports and imports it; the skill writes it and can update a store the plugin exported.

The skill writes each JSON array with one entry per line, which it can read without loading the whole file. The plugin writes indented JSON. Both read either form.

## `metadata_vectors.json`

One entry per Zotero item (regular items, not notes or attachments; not in the trash):

```json
{
  "item_key": "RZFISQTN",
  "item_id": 1688,
  "library_id": 1,
  "item_type": "journalArticle",
  "title": "...",
  "creators": "Ada Lovelace, Marie Curie",
  "year": "2021",
  "publication_title": "...",
  "doi": "10.1000/xyz",
  "url": "https://...",
  "tags": ["tag-a", "tag-b"],
  "abstract": "...",
  "text": "Title: ...\nAuthors: ...",
  "metadata_hash": "...",
  "embedding": [0.012345, -0.067891],
  "updated_at": "2026-01-31T12:00:00.000Z"
}
```

- `text` is what was embedded, composed from title, authors, year, venue, DOI, tags and abstract as the plugin composes it.
- `metadata_hash` is the plugin's hash of those fields; the plugin's import skips an entry whose hash no longer matches the item in Zotero.
- `publication_title` is the first of: publication, proceedings title, book title, university, website title, repository.

## `fulltext_vectors.json`

One entry per PDF passage:

```json
{
  "library_id": 1,
  "chunk_id": "1687:AB12CD34#5",
  "item_key": "RZFISQTN",
  "attachment_key": "AB12CD34",
  "attachment_title": "Full Text PDF",
  "chunk_index": 5,
  "page_index": 2,
  "page": 3,
  "char_start": 1840,
  "char_end": 2861,
  "text": "...",
  "snippet": "...",
  "embedding": [0.012345, -0.067891]
}
```

- `page_index` counts from 0 and `page` from 1. Passages never cross pages, so each cites its real page.
- `chunk_index` counts the attachment's passages from 0; `chunk_id` is `<attachment item ID>:<attachment key>#<chunk_index>`.
- `char_start` and `char_end` are offsets in the attachment's extracted text (in UTF-16 code units, as in the plugin).
- `text` is at most `chunk_size` characters (default 1024) and overlaps the previous passage by up to `chunk_overlap` characters (default 128). `snippet` is a 280-character preview.
- Blank pages produce no passages; a PDF without a text layer (a scan without OCR) has none at all.

## Embeddings

L2-normalized vectors from the model named in the header, rounded to six decimals. Metadata uses the model's passage format; search queries use its query format (for models that distinguish them, such as E5).

## `vector_store_metadata.json`

```json
{
  "schema_version": "1.0",
  "source": "zotero-vectorize",
  "engine": "local-onnx",
  "model": "Xenova/paraphrase-multilingual-MiniLM-L12-v2",
  "model_fingerprint": "local-onnx:Xenova/paraphrase-multilingual-MiniLM-L12-v2:384",
  "embedding_profile_id": "model-a5b055fefb82bc7f",
  "dimension": 384,
  "item_count": 407,
  "chunk_count": 21534,
  "created_at": "...",
  "updated_at": "...",
  "skill": { "...": "the skill's update state, below" }
}
```

`embedding_profile_id` identifies the model files and token limit exactly as the plugin does. When it equals the plugin's active profile, the plugin imports the vectors into its active index; otherwise into a separate "Legacy or imported" index.

### `skill`: update state

The plugin ignores this key. The skill keeps in it:

- `format` (2), `generator`, `model_revision` (MD5s of the model file and tokenizer), `max_seq_length`;
- `chunking`: `version`, `chunk_size`, `chunk_overlap`, `max_pdf_pages`, the layout the passages were made with;
- `libraries`: per library ID, its type (`user` or `group`), group ID and name, for `zotero://` links;
- `attachments`: per `"<library ID>/<attachment key>"`, the parent item key, title, status (`indexed`, `no_text`, `missing` or `error`), passage count, file size, modification time and MD5, and the passage layout used;
- `pending_rebuild`: entries a rebuild has not redone yet, when it was interrupted;
- `history`: the last 20 runs, with their counts.

A store without this key (a plugin export) gets it on its first update. The export records no file signatures, so its passages are kept only for PDFs not modified since the export still attached to the item the passages name, and only when the passage settings asked for match the plugin's (the export does not record how its passages were cut, so the plugin's settings, or its defaults where they cannot be read, are taken as that layout, remembered as `skill.export_chunking_key` until every exported passage has been adopted or re-read) (`updated_at`, remembered as `skill.export_updated_at`); PDFs modified later are read again, and their passages whose text did not change keep their vectors. The export must carry an `embedding_profile_id`: the plugin's export of a "Legacy or imported" index does not, and needs a rebuild.

## Skill 1.x stores

Stores written by skill 1.x (entries with `vector` instead of `embedding`, passages nested in `chunks`, pages always 1) cannot be updated. The scripts report them and ask for a rebuild; the rebuild keeps the old files as `.bak.1`.
