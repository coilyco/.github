# Image secret scan

`actions/image-secret-scan` scans a container image for secrets with trufflehog (COI-4889). It
reads each layer on its own, so a file deleted by a later layer is still scanned, plus the image
config (env, build history, labels) and any attestation document.

## Output

Workflow logs of a public repository are public, so a finding prints as verdict, detector and
path, never the value. A **verified** finding fails the run. `unverified` and `unknown` findings
are listed and pass. A blob that cannot be fetched, unpacked or scanned also fails the run.

Verification sends a candidate credential to the service that issued it, as trufflehog does.

## In a publish lane

Use the action before the publish step, then call the scan between `docker build` and
`docker push`:

```bash
"${IMAGE_SCAN:?the publish lane needs the image secret scan}" local "${image}"
```

## Published versions

Set `published-package` to scan what the registry already holds, in a job with
`packages: read`. It scans every version the packages API lists, and says so in the log when it
could only reach tagged ones. A public package exposes all of them.
