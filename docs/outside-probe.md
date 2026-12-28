# Outside probe

Probes every home-served public name from a GitHub-hosted runner, outside every home network
(COI-6093). Home DNS answers these names with the LAN address, so a probe inside the LAN reads
green while visitors time out. Hosted runners are free on this public repository, and a health-check
service would add a vendor and a credential.

## What runs

`.github/workflows/outside-probe.yml` runs `probe/outside_probe.py` on a schedule. Each name gets
three tries five seconds apart and is down only when all three fail. `eco.coilyco.ai/healthz`, the
`seed-mcp.coilyco.ai/mcp` initialize post and `http://eco.coilysiren.me:3001/info` must answer 200. Every other name passes on any answer
below 500, because several reply 302 to the login page or 404 at the root. A bad certificate fails, and the log never prints an address.

## Alert

A down name posts one event through `actions/alert-sentry/alert_sentry.py`, tagged `alert=true`
and `source=outside-probe`, fingerprint `[outside-probe, <name>]`. The fleet alert rule posts it
to `#sentry-alerts`, at most every 30 minutes per name. More than five down names send one `many`
event. The secret `SENTRY_CI_DSN` is the CI DSN, and a run without it fails.

## The name list

`probe/names.txt` is generated, never hand-edited. A seat or person with SSM access reruns
`probe/gen_names.py` when a home-served name is added or moves. It reads the home address from SSM
`/coilysiren/home/public-ip`, keeps names only, and takes either:

* `--route53 FILE` - the JSON of `aws route53 list-resource-record-sets`. Seats have no Route 53
  read, so a person with it supplies the file.
* `--candidates FILE` - names checked against public DNS, built from the cluster's Ingress and
  IngressRoute hosts plus any names Terraform declares.

## Drill

Dispatch with `extra` set to a name that does not resolve. It alerts and persists nothing.

## Limits

* GitHub drops scheduled runs. The cron asks for every 15 minutes, and detection can lag by hours.
* Nothing alerts when the schedule stops, as GitHub does after 60 days without a push.
