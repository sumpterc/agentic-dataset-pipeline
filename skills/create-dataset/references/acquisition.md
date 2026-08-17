# Acquisition planning

## Match source to acquisition method

Use, in preference order:

1. Official API or bulk export.
2. Stable downloadable CSV, JSON, XML, Parquet, PDF, archive, or repository snapshot.
3. Sitemap- or index-bounded crawl of canonical pages.
4. Explicit seed-page crawl with strict host, path, depth, page, byte, and rate limits.
5. Individual HTTP pages only when the collection is genuinely small.

Represent every material endpoint or crawl seed as a source in the proposed spec. Do not hand the data plane search-result pages and expect them to become a dataset.

## Plan a bounded crawl

For `source_kind: crawl`, specify:

- canonical seed URI;
- allowed domains (default: seed host);
- include and exclude URL regexes;
- maximum pages, depth, per-page bytes, and total bytes;
- whether query strings are meaningful;
- request timeout and minimum delay;
- grouping identity and rights evidence.

Keep robots enforcement enabled. Avoid login walls, personal accounts, CAPTCHA bypass, form submission, state-changing requests, and client-side actions. A crawler retrieves public GET resources; it does not interact with sites as a user.

Apply one crawl source's rights declaration only when its evidence covers every included path. Split the crawl into separately licensed scopes or leave rights unknown when a host mixes licenses or publishers. Robots permission controls crawling, not training or redistribution rights.

## Preserve heterogeneous evidence

Do not flatten every source prematurely. Retain raw content and source-native metadata, then normalize common provenance alongside type-specific payloads. Record tables, documents, pages, and code can coexist if the dataset design explains how each contributes to training or evaluation.
