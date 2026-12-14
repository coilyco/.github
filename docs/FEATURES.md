# Features

* **Organization profile** - publishes the `coilyco` landing page
  from `profile/README.md`.
* **Sirens Discord banner** - the community server banner in `assets/`, with
  its provenance in [sirens-discord-banner.md](sirens-discord-banner.md).
* **Shared CI actions** - the public `setup-ci`, `app-token` and release actions every
  workflow uses, including the authenticated agentic-os hook fetch, described in
  [actions.md](actions.md).
* **Notion docs mirror** - a shared action that copies a repository's `docs/` into Notion one way
  on every push to main, under its working-area page, described in
  [notion-docs-mirror.md](notion-docs-mirror.md).

* **Image secret scan** - fails a publish on a verified secret in a container image, and scans
  published versions on demand, described in [image-secret-scan.md](image-secret-scan.md).
* **Sentry failure alert** - the one source of the CI failure reporter every workflow uses,
  described in [alert-sentry.md](alert-sentry.md).

## See also

- [README.md](../README.md) - what this repository is.
- [AGENTS.md](../AGENTS.md) - operating rules.
- [.ward/ward.yaml](../.ward/ward.yaml) - catalog metadata.
