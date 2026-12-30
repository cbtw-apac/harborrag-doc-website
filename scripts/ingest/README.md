# HarborRAG docs ingest

Copies the published documentation of a [HarborRAG](https://github.com/cbtw-apac/HarborRAG)
checkout into this Docusaurus site (`website/`), so the site always mirrors upstream.

It reads Markdown from HarborRAG, checks it, rewrites it for Docusaurus/MDX, and replaces
`website/docs/` and `website/sidebars.ts` in one atomic step. Nothing on the site is touched
until every check has passed.

## Quick start

From the repository root, with HarborRAG checked out next to this repo (`../HarborRAG`):

```bash
make sync-local                       # ingest HarborRAG HEAD into website/docs (the "Next" docs)
make sync-local HARBORRAG=/path/to/HarborRAG
make check                            # what CI runs: ingest tests + lint, then site typecheck + build
```

Requirements: Python 3.12+ and [uv](https://docs.astral.sh/uv/).

## What gets published

`collect.py` decides the published set (mirrors HarborRAG's `website/check_docs_publish_path.py`).
Everything else in the checkout is treated as internal and never reaches the site.

| HarborRAG source | Site page (under `website/docs/`) |
| --- | --- |
| `docs/**/*.md` (except `docs/TOC.md`) | same path, minus the leading `docs/` |
| `README.md` | `project/overview.md` |
| `CONTRIBUTING.md` | `project/contributing.md` |
| `SECURITY.md` | `project/security.md` |
| `CHANGELOG.md` | `project/changelog.md` |
| `packages/<name>/README.md` | `packages/<name>.md`, with a facts table read from `packages/<name>/pyproject.toml` |
| `docs/TOC.md` | not a page; it becomes `website/sidebars.ts` |

## Pipeline

`runner.build_plan` does all the work in memory; `writer.write` is the only step that touches disk.

1. **collect** (`collect.py`): list the published files.
2. **publication guard** (`guard.publication`): fail if any path or line matches a pattern in
   [`deny.txt`](deny.txt) (one case-insensitive regex per line).
3. **load pages** (`runner.py`, `bridge.py`): read `docs/` pages and bridge the root and package files.
4. **branding guard** (`guard.branding`): fail on predecessor branding. A line is exempt when it, or
   the line before it, contains `branding-compat`.
5. **TOC** (`toc.py`): parse `docs/TOC.md` into sidebar categories.
6. **MDX check** (`mdx.find_mdx_unsafe`): read each page's source file and fail with `path:line`
   (line numbers as in the source file) on what MDX would reject or evaluate:
   - a `{` in prose (a heading id `## Title {#id}` too: the site sets `future.v4`, so
     Docusaurus doesn't escape it);
   - a `<` that does not start a whole tag: `<=`, `<5`, `` <`x` ``, `x <a` with no `>`, `<!DOCTYPE`,
     an autolink other than `<https://…>` / `<mailto:…>` (e.g. `<ftp://…>`, `<a@b.c>`), a `<`
     followed by NBSP, or a bare `<` right before the line break at the end of a paragraph,
     list item or the file. `a < b`, `\<`, `a < ` (spaces after it) and a bare `<` at the end of
     a line when the paragraph goes on in the next line are fine; at the end of a heading or a
     table cell, which MDX trims, `a < ` fails too, and so does `# a < #` (the closing `#`s are
     not content);
   - a `<!--` without `-->` on the same line;
   - a tag opened on a line with text and not closed in the same paragraph
     (`<details><summary>…</summary>` on one line with `</details>` further down; put `<details>`
     on its own line instead), a tag left open inside another (`<b><i>x</b>`), or a stray
     closing tag (`</br>`);
   - a tag on a line of its own (`<details>`) not closed in the same block (the document, the
     same list item, not a sibling or nested one, or blockquote: a line without `>` ends a
     blockquote, so `> <div>`, a blank line, `> </div>` fails). A line is in a list item only
     when indented to the item's content (`- a` -> 2 columns, `1. a` -> 3): `  <div>` with no
     list around, or ` <div>` after `- a`, is in the document;
   - an attribute value that is not quoted or `{…}`: `<p align=center>`, `<img width=300 …>`
     (JSX needs `align="center"`), or an attribute with no whitespace before it:
     `<p a="1"b="2">` (stricter than MDX, which accepts it);
   - a tag that opens and closes on different sides of emphasis (`*a <b>x*</b>`,
     `<b>*x</b>*`) or of a link's text (`[<b>a](x)</b>`). Emphasis is found as MDX finds it:
     `2 * 3`, `snake_case`, `\*`, a `*` in a link target (`[g](https://x/*)`) or inside a bare
     URL (`https://x/a*b`) are not emphasis. A link's target is never a tag
     (`[a](a<b>)` links to `a<b>`, `[x]: <a b>` defines a link to `a b`);
   - a web URL Docusaurus can't parse (it runs `new URL()` on every link and fails the build):
     a bare URL, a link target or an autolink with no host (`https://`, `https://?q`), a host
     holding a character a host can't (`https://x.y>`, `https://a|b`), a bad `%` escape, or a
     port that isn't a number up to 65535 (`https://x.y:99999`). IPv6 hosts, IPv4 number
     ranges and punycode are not checked.

   A paragraph ends at a blank line (spaces and tabs only, also a lone `>`), a tag-only line,
   a line holding exactly one comment, a bullet or an item numbered `1` (any number inside a
   list or on a line leaving a blockquote), a deeper blockquote, a heading, a
   `---`/`***`/`===` line (a `===` or `--` line with no paragraph above, or leaving a
   blockquote or list item, is text and goes on), a code fence (one less indented than a list
   item's content ends the list), a Docusaurus admonition fence (`:::note`, `:::note[Title]`,
   and the `:::` closing it; the site sets `future.v4`, so `:::note Title` is a line of text)
   or a table row (each cell is checked on its own). Fenced blocks (closed only by a fence of
   the same character, at least as long: ` ```` ` can hold ` ``` `; one in a blockquote ends
   with it, and one opened on a list marker, `- ```sh`, with its item), inline code, backslash
   escapes, closed comments and `](<…>)` link targets are not scanned for tags. Inline code may cross lines, but not the end of its paragraph (an
   unclosed backtick in one list item or an admonition title does not hide a tag in the next
   line). An escaped backtick (`` \` ``) opens none. A tab after a list marker runs to the next
   tab stop (`-<TAB>x` puts the content at column 4), and an item numbered other than `1`
   can't interrupt a paragraph outside a list (`2024. It …` after a line of text is text, and
   so is `` 2024. ```js ``).

   Known gaps, all stricter than the build (ingest fails, the site would build): a JSX fragment
   `<>…</>`; a blockquote inside a list item (`- > <div>`); an empty `*` item right before a
   link definition; a void tag split right after its name (`<br` / `>`); a bad URL in a link
   definition (`[r]: https://a|b`), which Docusaurus does not parse. One gap the other
   way (the build fails, ingest passes): a fence inside a list item, opened on its own line,
   is not ended by the end of the item, so an unclosed fence there hides what follows. Source
   front matter is not supported: ingest writes its own, and a `---` block in the source stays
   in the page body, where it is checked as prose.
7. **links** (`links.py`, `anchors.py`): rewrite relative links to site links; files that are not
   published point to GitHub (`blob`/`tree`) or `raw.githubusercontent.com` for images. A link to a
   missing file fails with `path:line: broken link <target>`.
   Anchors are checked too, because the site builds with `onBrokenAnchors: 'throw'`: a link to a
   site page (`README.md#x`) or within the same page (`#x`) must point to a heading that exists
   there, or it fails with `path:line: broken anchor <target>`. `anchors.py` computes each page's
   ids the way Docusaurus does: headings slugged like `github-slugger` (lowercase, punctuation
   dropped, spaces to `-`), `-1`/`-2` for duplicates, `{#custom-id}` and HTML `id="..."`; headings
   in code fences are ignored, and the H1 becomes the title, so it has no anchor. Anchors on links
   that point to GitHub (`config/x.yaml#L3`) are not checked.
8. **MDX rewrite** (`mdx.mdx_sanitize`): rewrite what MDX rejects but can be fixed: autolinks
   `<https://…>`, unclosed void tags (also with `>` in a quoted value, or split over lines:
   `<img` / `  src="a.png">`), one-line `<!-- -->` comments. Inline code is left as is, found
   as the check finds it, except in code that crosses lines: there these are rewritten too
   (MDX fails on `<!--` or `<https://` starting a line), so the code shows the rewritten text.
9. **frontmatter** (`frontmatter.py`): move the H1 into `title`, take the first prose paragraph as
   `description`, and add `custom_edit_url` and `source_path`. No per-sync values (sha, position)
   go into pages, so a new upstream commit with the same docs produces no diff.
10. **write** (`writer.py`): see below.

Every guard collects all failures before raising, so one run reports every problem.

## How the site is written

`writer.write` returns one of these outcomes (all exit 0):

| Outcome | When | Effect on the site |
| --- | --- | --- |
| `dry-run` | `--dry-run` | none; prints the file plan |
| `already-synced` | `sync-state.json` already records this `--source-sha` (skipped by `--force`) | none |
| `no-changes` | the rendered pages and `sidebars.ts` equal what is on disk | none, not even `sync-state.json` |
| `written` | anything else | `docs/`, `sidebars.ts`, then `sync-state.json` |

Writes are atomic:

- Pages are rendered into a staging dir `website/.ingest-*`, then swapped with `website/docs/`
  (`swap_dir`). A failure leaves the old `docs/` in place.
- `sidebars.ts` and `sync-state.json` are written through a temp file + `os.replace`.
- `sync-state.json` is written last; it is the "done" marker.
- `versions.json` is never modified.

`.ingest-*` is in `.gitignore`, so a crash mid-write cannot leave staging files in `git status`.
If one is left behind, delete it.

## CLI

`make sync-local` is the normal entry point. To call the CLI directly:

```bash
cd scripts/ingest
uv run ingest.py \
  --source ../../../HarborRAG \
  --site ../../website \
  --channel main \
  --product-version auto \
  --source-ref local \
  --source-sha "$(git -C ../../../HarborRAG rev-parse HEAD)"
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--source` | yes | Path to the HarborRAG checkout. |
| `--site` | yes | Path to the Docusaurus site (`website/`). |
| `--channel` | yes | `main` or `prerelease`: write the "Next" docs. `stable` is not available yet (Phase 5). |
| `--product-version` | yes | Version string such as `2.1.0a1`, or `auto` to read `[project].version` from the source `pyproject.toml`. For `prerelease`, the version must be a pre-release. |
| `--source-ref` | yes | Git ref being ingested (`local`, `main`, `refs/tags/…`); recorded in `sync-state.json`. |
| `--source-sha` | yes | Commit SHA being ingested; recorded in `sync-state.json` and used for `already-synced`. |
| `--keep-minors` | no | Minor versions to keep (default `2`); reserved for stable snapshots. |
| `--dry-run` | no | Print the file plan and exit without writing. |
| `--force` | no | Skip the `already-synced` check and rebuild. Guards still run. |

## Layout

```text
scripts/ingest/
├── ingest.py            # CLI: parses flags, resolves --product-version, calls ingest.run
├── deny.txt             # publication deny-list (regex per line)
├── pyproject.toml       # uv project; ruff and pytest config
├── uv.lock
├── ingest/
│   ├── models.py        # Channel, IngestRequest, Doc, SyncState
│   ├── runner.py        # build_plan (pipeline) and run (entry point)
│   ├── collect.py       # published file set
│   ├── bridge.py        # root files and package READMEs -> project/, packages/
│   ├── guard.py         # publication and branding guards
│   ├── toc.py           # docs/TOC.md -> sidebars.ts
│   ├── links.py         # link rewriting and broken link/anchor checks
│   ├── anchors.py       # heading ids of a page, as Docusaurus generates them
│   ├── mdx.py           # MDX rewrites and unsafe-prose detector
│   ├── fences.py        # which lines are in fenced code blocks (shared by the modules)
│   ├── frontmatter.py   # title, description, edit URL; page rendering
│   ├── writer.py        # staging, atomic swap, sync-state.json
│   └── versions.py      # placeholder for stable snapshots (Phase 5)
└── tests/
    ├── fixtures/mini_harborrag/       # small HarborRAG checkout used end to end
    ├── fixtures/mini_harborrag_bad/   # same, with denied content
    └── test_*.py                      # one file per module; test_runner.py runs the whole pipeline
```

## Development

```bash
cd scripts/ingest
uv sync                    # install (CI uses `uv sync --frozen`)
uv run pytest              # tests
uv run ruff check .        # lint
uv run ruff format .       # format
```

CI (`.github/workflows/pr-check.yml`) runs `uv run pytest` and `uv run ruff check .` on every PR.

`tests/test_runner.py` snapshots the full page list and `sidebars.ts` produced from
`mini_harborrag`. When you change the fixture, `TOC.md` handling or the sidebar format on
purpose, update `EXPECTED_PAGES` / `EXPECTED_SIDEBARS_TS` there and review the diff.

## Troubleshooting

| Error | Fix |
| --- | --- |
| `Publication denied. Forbidden content found in:` | Remove the content upstream, or (if it is safe) adjust `deny.txt`. |
| `path:line: <match>` from the branding guard | Update the wording upstream, or mark an intended mention with `<!-- branding-compat -->` on that line or the line above. |
| `MDX-unsafe content in source docs:` | Upstream: wrap the text in backticks or a code fence, or escape it. |
| `unclosed '<tag>' in paragraph` / `unclosed '<tag>' block` / `unclosed '<tag>' before '</other>'` / `unexpected '</tag>' in prose` | Upstream: put the opening tag on a line of its own (e.g. `<details>` above `<summary>`), or close it in the same paragraph. |
| `unquoted attribute value in '<tag>'` / `invalid attribute in '<tag>'` | Upstream: quote the value, `<p align="center">` instead of `<p align=center>`. |
| `'<tag>' crosses emphasis ('*' or '_')` | Upstream: open and close the tag on the same side of the `*`/`_`: `*a <b>x</b>*` or `<b>*a x*</b>`, not `*a <b>x*</b>`. |
| `URL Docusaurus cannot parse: '<url>'` | Upstream: fix the URL (a stray `>` or `|` stuck to it, a bad port), or wrap it in backticks if it is not meant as a link. |
| `'<tag>' crosses a link ('[...](...)')` | Upstream: keep the tag inside the link text or around the whole link: `[<b>a</b>](x)` or `<b>[a](x)</b>`, not `[<b>a](x)</b>`. |
| `path:line: broken link <target>` | Fix the link upstream, or publish the target file. |
| `path:line: broken anchor <target>` | The target page exists but has no such heading. Fix the `#anchor` upstream to match the heading, e.g. `## Policy and audit status` is `#policy-and-audit-status`. |
| `Could not determine product version from source` | The source has no `pyproject.toml` with `[project].version`; pass `--product-version` explicitly. |
| `Version/channel mismatch` | Use `prerelease` only for pre-release versions (`2.1.0a1`); `main` accepts any version. |
| `Stable snapshots are not available yet` | `--channel stable` (and `make sync-stable`) lands in Phase 5. |