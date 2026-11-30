# Calling the Notion docs mirror

The caller for [notion-docs-mirror.md](notion-docs-mirror.md), pinned by commit sha:

```yaml
on:
  push:
    branches: [main]
    paths: ["docs/**"]
  workflow_dispatch:
jobs:
  mirror:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@<sha>
        with:
          persist-credentials: false
      - uses: coilyco/.github/actions/notion-docs-mirror@<sha>
        with:
          token: ${{ secrets.NOTION_DOCS_MIRROR_TOKEN }}
          config: ${{ secrets.NOTION_DOCS_MIRROR_CONFIG }}
```

A private repository sets `runs-on` to the GKE runner pool's label, never a fleet host. `dry_run: true`
lists what would be mirrored without calling Notion.

## Adding a repository

Add it to the SSM map, re-mirror both org secrets with it selected, then add the caller above.

## How Notion renders the docs

* Soft-wrapped source lines are joined, since Notion keeps each line break.
* Bare file names in prose become inline code. Notion links any word ending in a country-code
  domain on save, escaped or not, so `SKILL.md` would otherwise link to `http://SKILL.md`.
* A fence with no language renders with Notion's default highlighting.
