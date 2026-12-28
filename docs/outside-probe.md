# Outside probe

Probes every home-served public name from outside every home network (COI-6093). Home DNS
answers these names with the LAN address, so a probe inside the LAN reads green while visitors
time out. Two paths run the same script, and each alerts alone.

## What runs

* **Off-site CronJob** - `outside-probe` in coilyco/deploy, every 15 minutes on the off-site node.
  It sets `dnsPolicy: None` with public resolvers and holds a pinned copy of `probe/`.
* **GitHub workflow** - `.github/workflows/outside-probe.yml`, best effort, since GitHub drops
  scheduled runs. Hosted runners are free on this public repository.

Each name gets three tries five seconds apart and is down only when all three fail. A name that
resolves to a non-public address fails at once. The log prints "public" or "private", never an
address. `eco.coilyco.ai/healthz`, the `seed-mcp.coilyco.ai/mcp`
initialize post and `http://eco.coilysiren.me:3001/info` must answer 200. Any other name passes
below 500, since several answer 302 or 404. A bad certificate fails.

## Alert

A down name posts one event through `actions/alert-sentry/alert_sentry.py`, tagged `alert=true`
and `source=outside-probe`, fingerprint `[outside-probe, <name>]`. The fleet rule posts it to
`#sentry-alerts`, at most every 30 minutes per name. Over five down names send one `many` event.
The CronJob reads the DSN from the observer's existing secret, the workflow from `SENTRY_CI_DSN`.

## The name list

`probe/names.txt` is generated, never hand-edited. A seat or person with SSM access reruns
`probe/gen_names.py` when a home-served name is added or moves, then re-pins the deploy copy. It
reads the home address from SSM `/coilysiren/home/public-ip`, keeps names only, and takes either:

* `--route53 FILE` - the JSON of `aws route53 list-resource-record-sets`, from a person with that read.
* `--candidates FILE` - names checked against public DNS, from the cluster's Ingress hosts.

## Limits

* GitHub drops scheduled runs, so detection there can lag by hours.
* Nothing alerts when either schedule stops (COI-6187).
* Drill: dispatch with `extra` set to a name that does not resolve, or set CronJob `EXTRA_NAMES`.
