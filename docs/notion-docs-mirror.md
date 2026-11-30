# Notion docs mirror

`actions/notion-docs-mirror` copies a repository's markdown docs into Notion, one way, on every push to
`main` (COI-4118). Git stays the source. Nothing flows back from Notion.

## What a run does

* Under the repository's working-area page, one container page "<repo> docs" holds one child page per
  markdown file, titled with its repo path, for example `docs/release.md`.
* Every run replaces each page's content in full, so an edit made in Notion is gone on the next run.
* Each page opens with a banner naming the repository, the path and the commit, saying that edits
  belong in git.
* Relative links are rewritten to GitHub at that commit, because Notion has no repo tree.
* A page whose file is gone is moved to Notion's trash, where it can be restored. A page in the
  container without a path title is left alone.
* It uses Notion's markdown endpoints (`markdown_version: v2`) and Python's standard library, so there
  is no dependency to audit.

## Config

Two org secrets, each mirrored from SSM, so no page id lands in a repository:

* `NOTION_DOCS_MIRROR_TOKEN`, from `/coilysiren/notion/docs-mirror-api-token`. It is an internal Notion
  integration with read, update and insert content, shared with the area pages.
* `NOTION_DOCS_MIRROR_CONFIG`, from `/coilysiren/notion/docs-mirror-areas`. It is JSON with `areas`, an
  area name to its page id, and `repos`, a repository to its area name. A repository missing from it
  fails the run rather than guessing.

Each secret is visible only to the repositories selected for it. The caller workflow, adding a
repository, and how Notion renders the docs are in [notion-docs-mirror-caller.md](notion-docs-mirror-caller.md).
