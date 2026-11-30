# Cross-service recovery experiment

This bounded research prototype compares restore completion, service health,
row counts, cross-service consistency and freshness for synthetic document
records in PostgreSQL and document bytes in a MinIO object store. It is a
recovery test harness, not a production document-management application.

## Contract and cases

Each document has a unique object key, expected SHA-256 and byte size. Every
object must have a document record. The orphan rule is specific to this
one-to-one application contract; it is not a universal object-store policy.

| Case | Deliberate difference | Restore / health / row count | Cross-service | Freshness |
| --- | --- | --- | --- | --- |
| consistent | None | Pass | Pass | Pass |
| missing | Invoice object omitted | Pass | Fail: missing-object | Pass |
| stale | Manual revision 1 restored beside revision 2 metadata | Pass | Fail: content-mismatch | Pass |
| orphan | Extra unreferenced object | Pass | Fail: orphan-object | Pass |
| outdated | Both stores restored to the earlier backup | Pass | Pass | Fail: outdated-record |

The table is the expected result for the synthetic cases, not an empirical
production result. Manual revisions have equal byte lengths, so the stale case
specifically exercises content hashing rather than only size comparison.

## Freshness contract

Cross-service checks only compare the restored stores with each other. If both
are restored from the same older point, they still agree. The `outdated` case
is exactly that: database and object store both hold manual revision 1, so the
cross-service column passes.

Detecting it needs an independent record that survives the failure. The
optional `freshness` object supplies the revisions the application acknowledged,
recorded outside both stores, and the point in time the restore must reach:

```json
"freshness": {
  "recoveryTarget": "2026-11-30T10:10:00.000000Z",
  "acknowledged": [
    { "key": "manual.txt", "sha256": "…", "bytes": 28, "acknowledgedAt": "2026-11-30T10:00:00.000000Z" },
    { "key": "manual.txt", "sha256": "…", "bytes": 28, "acknowledgedAt": "2026-11-30T10:05:00.000000Z" }
  ]
}
```

For each key, the latest revision acknowledged at or before `recoveryTarget` is
the expected one. Timestamps must be RFC 3339 with an offset; two revisions of
the same key at the same instant are rejected as ambiguous. Findings:

- `outdated-record`: the restored record matches a revision superseded before the target.
- `unexpected-revision`: it matches no revision acknowledged by the target,
  including one acknowledged later.
- `lost-record`: a key acknowledged by the target has no restored record.

Without `freshness`, the review reports `freshnessChecked: false` and Studio
shows **Not checked**. A passing review then does not establish that the restore
is current. This mirrors the [acknowledged-write ledger](../concepts/write-ledger-rpo.md):
the record must live outside the systems under test, or a shared failure removes
the ground truth too.

## Try the browser workflow

Open Studio's **Recovery** view and select **Run fixtures**. This evaluates
synthetic observations using the shared Go engine; it does not start Docker.
Select a case and expand its objects to inspect expected and observed digests.

**Import evidence** accepts one to eight individual evidence JSON files, each
at most 1 MiB. Choose the five case files, not the experiment manifest,
`acknowledgements.json` or capture timing files. Imported observations are not
authenticated. All verdicts are freshly evaluated; a successful review does not
authenticate the capture or the acknowledgement record.

The export button downloads a ZIP containing the exact admitted evidence text
under numbered filenames. Extract the ZIP before re-importing its JSON files.
Results are session-local; export originals before closing Studio.

For a local native preview, run from the repository root:

```bash
npm ci --prefix studio
npm run build --prefix studio
env -u NOSTEKON_LAB_EXECUTABLE -u NOSTEKON_LAB_DATA_DIR \
  go run ./cmd/nostekon-api --addr 127.0.0.1:8201 --studio-dir studio/dist
```

Open `http://127.0.0.1:8201/#/recovery`. Choose another port if occupied.
This preview does not enable host execution from the browser.

## Generate fixtures and review independently

Use Python 3.12+, Go 1.25+ and the project's development environment. All
commands below run from the repository root. The output directory must not
exist, and its parent must exist. It is created with mode `0700`.

```bash
mkdir -p .lab
.venv/bin/python -m nostekon.cross_service \
  --fixtures --output .lab/cross-service-fixtures
go build -o .lab/nostekon-crossservice ./cmd/nostekon-crossservice
.lab/nostekon-crossservice .lab/cross-service-fixtures/consistent.json
```

Review another case by changing the filename. The reviewer prints JSON and exits:

- `0`: every baseline and the declared cross-service contract passed.
- `1`: admissible evidence failed at least one check.
- `2`: invalid input, incorrect invocation or output failure.

The generator exits `0` when capture finishes, including intentional defect
cases. Its exit code is not the recovery verdict. It exits `2` for execution,
input or cleanup failure.

## Run real disposable restores

This path requires a running Linux Docker daemon accessible through a local
Unix socket and roughly 6 GiB of available memory for the host and five bounded
containers. It never uses the current Docker context or a TCP/SSH endpoint.
For rootless Docker, pass its explicit socket using `--docker-host`.

Review and cache trusted images before running. The runner does not pull images:

```bash
docker --host unix:///var/run/docker.sock pull postgres:16.8
docker --host unix:///var/run/docker.sock pull minio/minio:RELEASE.2025-09-07T16-13-09Z
docker --host unix:///var/run/docker.sock pull \
  minio/mc@sha256:a7fe349ef4bd8521fb8497f55c6042871b2ae640607cf99d9bede5e9bdf11727
.venv/bin/python -m nostekon.cross_service \
  --output .lab/cross-service-docker
```

These are the runner defaults. MinIO stopped publishing community images after
September 2025, so the server is pinned to its last release tag and the client,
which has no matching release tag, to the digest of `mc` RELEASE.2025-08-13T08-35-41Z.
Override them with `--postgres-image`, `--minio-image` and `--client-image`. Each
run resolves cached images to immutable image IDs, starts those IDs and records
them in its manifest.

The runner:

1. Creates a uniquely labeled internal network, two PostgreSQL containers,
   two MinIO containers and a MinIO client. No host ports, bind mounts or
   production endpoints are used. Container data lives in bounded tmpfs mounts.
2. Creates the document table and writes manual revision 1 and the invoice to
   both stores, recording each acknowledgement on the host, outside both
   containers. It takes an early custom PostgreSQL dump.
3. Updates the manual to revision 2 in both stores, records that
   acknowledgement, takes the current dump and sets the recovery target.
4. Stops both source services before restoration.
5. Restores the database and each controlled object snapshot into target
   services. The `outdated` case restores the early dump with revision 1 bytes.
6. Reads target rows and object bytes, confirms the intended fault state against
   the synthetic ground truth, and writes per-case evidence and capture timing.
7. Checks resource ownership labels before removing its exact containers/network.

`experiment.json` records capture mode, status, image IDs, run identity and cleanup
failures. `database.dump`, `database-t0.dump`, `acknowledgements.json`, the
captured text files and the five case evidence files remain in the private
output directory. Timing is combined restore/capture wall time, not incident
recovery time or isolated evaluator overhead.

## Failure and cleanup

If Docker is unavailable, the run fails without producing successful case
evidence. Start your local Docker service and use a new output directory for the
next attempt. Do not solve access errors by pointing the test at a shared daemon.

On interruption or failure, inspect `experiment.json` and any already written
case files. A partial experiment is not a completed suite. Normal cleanup is
attempted on exceptions, Ctrl+C and SIGTERM; SIGKILL or host failure cannot run
cleanup. The manifest checkpoints the resource prefix before starting resources.

If `cleanupFailures` is nonempty, inspect the exact reported resource names/IDs
and confirm their `dev.nostekon.cross-service` label matches `resourcePrefix`
before removing them. Do not run a global Docker prune. Keep evidence until
inspection is complete, then remove only the experiment directory you own.

## Validation and limits

```bash
go test -race ./internal/crossservice ./internal/httpapi ./cmd/nostekon-crossservice
.venv/bin/python -m pytest tests/test_cross_service.py
NOSTEKON_CROSS_SERVICE_INTEGRATION=1 \
  .venv/bin/python -m pytest tests/test_cross_service.py -k real_postgres
```

The last command explicitly opts into real local container creation and requires
the cached images above. Its assertions compare captured evidence with the
independent synthetic case expectations and require completed cleanup.

As of 2026-11-30, the real PostgreSQL/MinIO path ran locally with the pinned
images above: all five cases were captured in about 12 seconds, cleanup left no
labeled containers or networks, and `nostekon-crossservice` returned exit `0`
for `consistent` and `1` for the other four. `outdated` was cross-service
consistent yet failed freshness with `outdated-record`. This is one local run on
Docker 28.3, not repeated trials.

The experiment does not establish general recovery correctness, capture
authenticity, production readiness, incident RTO/RPO, access-control correctness
or academic novelty. Freshness is only as trustworthy as the acknowledgement
record: it must be written durably outside both stores when the application
confirms a revision, and it is not authenticated by this tool. Clock skew
between writers and partial-failure windows are outside this synthetic contract.
Broader workloads, repeated trials and closest-prior-work comparisons remain
necessary before making thesis effectiveness or performance claims.