# OMGen — O&M Manual Generator

Generates a complete Operation & Maintenance manual PDF from a sales order.
Upload a sales order, OMGen extracts the equipment list, pulls the matching
maintenance/warranty/template documents, organizes them under the numbered
cover sheets, and merges everything into a single `{Job Name}_Manual.pdf`.

## Running

```bash
python app.py          # http://localhost:5000
# debug mode only when FLASK_ENV=development
```

For production serving, `wsgi.py` exposes the Flask `app` object.

## Inputs (web form at `/`)

- **Sales Order PDF** (required) — drives everything. Equipment keywords,
  pool separators, job number, and SO number are all parsed from it.
- **Order tracking spreadsheet** (optional) — job metadata.
- **Job folder files** (optional) — drawings and cut sheets. Files named
  `{job number}.XX-*` are treated as drawings (Warranty & Drawings section);
  everything else is treated as a cut sheet (Equipment List section).
  Subfolder names matching pool names assign cut sheets to pools.

## Output

`{job_name}_Manual.pdf` — organized as:

1. Main cover (filled cover sheet) + attention page + unnumbered covers
2. `table_of_contents.pdf` + `special_instructions.pdf`
3. Numbered cover-sheet sections:
   - **2** — Gutter / perimeter / recirculation docs
   - **3** — Filter-family docs (horizontal, verticel, high flow, vacsand,
     compak, regen, vacuum sand)
   - **4** — Catch-all for remaining templates & maintenance docs
   - **5** — Warranty & Drawings (drawings, warranty docs; Sales Bulletin
     leads the warranty block)
4. `always_include/` docs are inserted just before the section-5 cover —
   see "Conditional always-includes" below.
5. Equipment List cover + generated equipment list + cut sheets, placed
   right before the section-5 cover.

Sections with no matching content are skipped (e.g. no filter cover on a
filter-less job). Pool-parsed sales orders get per-pool `Pool: <name>`
sub-headers inside each section.

## How document matching works

- `extract_items_from_sales_order()` → keywords per line: comma-split parts,
  whole lines, and multi-line windows (extended through trailing-continuation
  lines so long option lists stay with their item).
- `match_templates()` → template PDFs by keyword scoring +
  `get_associated_documents()` → maintenance docs via `maintenance_mappings`
  keys (longest/most-specific word-subset match wins; `VARIANT_TERMS` like
  stack/cell/face outrank valve-config keys).
- `find_warranty_documents()` → detected equipment categories → exact
  filename patterns in `warranty_docs/`. Uploaded files must contain a
  category phrase in the filename to be pulled (underscores are treated as
  spaces during matching).
- Multi-pool SOs (`extract_pools_from_sales_order`) run matching per pool.

## Folders

| Folder | Purpose |
|---|---|
| `maintenance_docs/` | Care/O&M docs matched by `maintenance_mappings` |
| `warranty_docs/` | Warranty PDFs matched by category filename patterns |
| `always_include/` | Docs inserted before Warranty & Drawings (see below) |
| `cover_sheets/` | Main cover, attention page, numbered section covers, Equipment List cover |
| `template_cache/` | Equipment form templates (matched by keywords) |
| `uploads/`, `output/`, `workspaces/` | Per-request working dirs |

## Conditional always-includes

Docs in `always_include/` may be job-type gated:

| Doc | Included when |
|---|---|
| `Additional Info.pdf` | A filter of any kind was pulled (sand, horizontal/verticel, high flow, vacsand/compak, regen, vacuum sand) |
| `Stainless Steel Maintenance r08-2026.pdf` | Stainless items on the SO (`stainless`, `ss`, `sst`, `304`, `304l`, `316`, `316l` keyword tokens) |
| `SALES BULLETIN ...` | Always — but leads the warranty docs inside section 5 |
| everything else | Always |

## File manager API

`GET /api/files/<maintenance|warranty|cover_sheets>`, `POST /api/upload/<folder>`,
`GET /api/view/<folder>?filename=`, `DELETE /api/delete/<folder>` (button
disabled in UI; endpoint live). Uploads reject non-PDFs and existing names
(409). **Uploaded warranty docs must contain a category phrase in the
filename** to be pulled into manuals.

`POST /regenerate_cover` — fills a cover sheet from customer/job/phone only.

---

## Recent updates (Nov 2026)

**Horizontal fiberglass / stainless filters**
- Item descriptions that wrap across lines ("…Valves and Linkage.") now stay
  joined to the filter keyword — previously `linkage` fell outside the match
  window and no horizontal maintenance doc pulled.
- Variant rule: `linkage` in the description → `Horizontal Manual Linkage`;
  no linkage → defaults to `Horizontal Manual Valves` (standalone filters).
  `2 cell`, `stacked`, `no face piping` still take precedence. Fiberglass vs
  stainless doesn't matter — same docs. Extraction change is gated to
  horizontal-filter windows only.

**Warranty matching**
- Fixed: files uploaded via the file manager were renamed by
  `secure_filename` (spaces → underscores) and could never match — nothing
  uploaded ever got pulled. Underscores now count as word separators.
- `Horiz Sand Filter` warranty renamed to `SS Horiz …`: fiberglass keywords
  (`fiberglass`/`fiber glass`/`fbg`) are excluded from the `horiz sand filter`
  category, so FBG jobs no longer pull the stainless warranty. Mixed jobs
  still pull both.
- `fiberglass sand filter` category gained aliases (`fiberglass horizontal`,
  `horizontal fiberglass`, `fbg`) so realistically-named uploads match.

**Conditional always-includes**
- `Additional Info.pdf` — now filter-jobs only.
- `Stainless Steel Maintenance` — now stainless-jobs only.
- `Notes and Tips` and `Safety Information` removed from `always_include`.

## Key files

- `app.py` — Flask routes, request orchestration, `has_filter`/`has_stainless`
  detection, sections dict for the merge.
- `utils/pdf_utils.py` — SO text extraction, keyword matching, all
  maintenance/warranty/template matching, section organization, merge.
- `utils/excel_utils.py` — equipment list PDF + job metadata from the order
  tracking spreadsheet.
- `templates/index.html` — upload form, pool/gutter inputs, file manager UI.
