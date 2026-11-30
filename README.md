# USAID Archive Editions, Rebuilt

USAID kept frozen copies of its earlier websites at **2012-2017.usaid.gov** and **2017-2020.usaid.gov**. Both answered
404 from early March 2025 (homepages: last 200 on Feb 21–23, 2025, 404 from Mar 4–6, 2025). This rebuild serves every
page and file of both that the Wayback Machine saved, exactly as captured, with full-text search.

Live: https://wayback-labs.sf.archive.org/usaid-archives/ (studio service `usaid-archives`, port 8399).

## How it works

1. `tools/inventory.py` — reads the Wayback Machine CDX lists (`src/cdx_<host>.txt`, fetched with
   `matchType=host`) and writes `src/inventory.csv`: one row per address with its newest 200 capture before
   2025-03-05, first/last 200, and when it first answered 404/410.
2. `tools/copy.py` — `seed` queues pages (without query strings), PDFs, documents and media; addresses made up by
   crawlers looping through Drupal's relative links (`/sh/node/2171/sh/sh/…`, `/videos/node/N`) are recorded as
   `skip`. `run` copies each raw capture (`id_`) to `raw/<host>/<xx>/<sha1(urlkey)>.<ext>`, decompresses gzip
   captures, rejects HTML error pages, and swaps any PDF without its end marker (often a Common Crawl upload cut at
   exactly 1 MiB) for a complete capture of the same address. When the pages are done it queues the images, CSS and
   JS they use. `inv` loads every address's last working capture for the site's fallback redirects.
3. `tools/index.py` — builds `search.db` (SQLite FTS5) from page main text, PDFs (pdftotext) and Office files.
   Pages with identical text (language-prefixed copies) are indexed once, under the shortest address.
4. `app/app.py` — Flask. `/<edition>/<path>` serves the stored capture with links rewritten into the rebuild and a
   notice naming the capture; anything not copied redirects to its last working Wayback Machine capture.

Data lives on the studio's 8 TB drive at `/Volumes/8tb-ext/data/usaid-archives` (`copy.db`, `raw/`, `search.db`).
Jobs: launchd `com.wbmstudio.usaid-archives-copy` and `-index`, both behind `extdrive-gate`.

Status: `python3.12 tools/copy.py status` and `python3.12 tools/index.py status`.

## Also serves www.usaid.gov (service `usaid-www`)

The same app and tools serve **www.usaid.gov as of 2025-01-19** at https://wayback-labs.sf.archive.org/usaid-www/
(studio service `usaid-www`, port 8401), configured by environment:
`UA_SITE=www` (templates in `app/templates_www/`), `UA_DATA=/Volumes/8tb-ext/data/usaid-www`,
`UA_INV=/opt/services/usaid-www/src/inventory.csv`, `UA_CUTOFF=20250119235959`, `UA_EDS={"www.usaid.gov": "2025"}`.
Its capture list (`tools/cdx.py`, 4,144 CDX pages of 200 captures up to 2025-01-19) and inventory live in the
`usaid-www` repo. Deploy shared code to both: rsync `app/` and `tools/{copy,index}.py` to `/opt/services/usaid-archives/`
and `/opt/services/usaid-www/`, then kickstart `com.wbmstudio.usaid-archives` and `com.wbmstudio.usaid-www`.
Links between the USAID rebuilds (archive editions, www, data.usaid.gov datasets) are rewritten to each other.
