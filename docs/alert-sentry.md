# alert-sentry

Reports one failed job to Sentry as one error event. It is the only source of
`alert_sentry.py`. The runner downloads actions while it sets up the job, so the
step works when checkout or setup is what failed.

```yaml
- name: Alert Sentry on main failure
  if: ${{ failure() && github.ref == 'refs/heads/main' }}
  continue-on-error: true
  env:
    SENTRY_DSN: ${{ secrets.SENTRY_CI_DSN }}
  uses: coilyco/.github/actions/alert-sentry@<sha>
```

## Contract

The step's `env` is the whole interface.

* `SENTRY_DSN` - required. A missing or malformed one fails the step without echoing it.
* `ALERT_KIND` - `CI` by default, `CD` for a release or deploy. Part of the fingerprint.
* `ALERT_LEVEL` - a Sentry level, `error` by default.
* `RUN_URL`, `REPO`, `WORKFLOW`, `JOB`, `REF`, `SHA` - override the runner's values.

A CI event is tagged `alert=true` and `ci=true` with the fingerprint
`[repo, workflow, kind]`, so a repeat failure joins the open issue. A host watcher
sets `ALERT_SOURCE` and `ALERT_MESSAGE`, plus `ALERT_TAGS`, and `ALERT_FINGERPRINT`
or `ALERT_SIGNATURE` to fix grouping. The first message line holds no live value.

## Vendored copies

A repository that imports the module or installs it on a host keeps one copy and
proves in CI that it matches the pinned source. Change the script here first,
then bump the pin and the copy together.

```yaml
- uses: coilyco/.github/actions/alert-sentry@<sha>
  with:
    verify: scripts/alert_sentry.py
```
