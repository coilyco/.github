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

* **Sentry failure alert** - the one source of the CI failure reporter every workflow uses,
  described in [alert-sentry.md](alert-sentry.md).
* **Outside probe** - a scheduled GitHub-hosted check that reaches every home-served public name
  from outside the home network and alerts Sentry on a failure, described in
  [outside-probe.md](outside-probe.md).

## See also

- [README.md](../README.md) - what this repository is.
- [AGENTS.md](../AGENTS.md) - operating rules.
