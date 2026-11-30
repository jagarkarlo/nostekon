# Cross-service recovery experiment

This bounded research prototype compares restore completion, service health,
row counts and cross-service consistency for synthetic document records in
PostgreSQL and document bytes in a MinIO object store. It is a recovery test
harness, not a production document-management application.

## Contract and cases

Each document has a unique object key, expected SHA-256 and byte size. Every
object must have a document record. The orphan rule is specific to this
one-to-one application contract; it is not a universal object-store policy.

| Case | Deliberate difference | Restore / health / row count | Cross-service |
| --- | --- | --- | --- |
| consistent | None | Pass | Pass |
| missing | Invoice object omitted | Pass | Fail: missing-object |
| stale | Manual revision 1 restored beside revision 2 metadata | Pass | Fail: content-mismatch |
| orphan | Extra unreferenced object | Pass | Fail: orphan-object |

The table is the expected result for the synthetic cases, not an empirical
production result. Manual revisions have equal byte lengths, so the stale case
specifically exercises content hashing rather than only size comparison.

## Try the browser workflow

Open Studio's **Recovery** view and select **Run fixtures**. This evaluates
synthetic observations using the shared Go engine; it does not start Docker.
Select a case and expand its objects to inspect expected and observed digests.

**Import evidence** accepts one to eight individual evidence JSON files, each
at most 1 MiB. Choose the four case files, not the experiment manifest or capture
timing files. Imported observations are not authenticated. All verdicts are
freshly evaluated; a successful review does not authenticate the capture.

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
2. Writes two synthetic documents, captures an early manual revision, a completed
   custom PostgreSQL dump and current object bytes.
3. Stops both source services before restoration.
4. Restores the database and each controlled object snapshot into target services.
5. Reads target rows and object bytes, confirms the intended fault state against
   the synthetic ground truth, and writes per-case evidence and capture timing.
6. Checks resource ownership labels before removing its exact containers/network.

`experiment.json` records capture mode, status, image IDs, run identity and cleanup
failures. `database.dump`, the captured text files and the four case evidence
files remain in the private output directory. Timing is combined restore/capture
wall time, not incident recovery time or isolated evaluator overhead.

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
images above: all four cases were captured in about 8 seconds, cleanup left no
labeled containers or networks, and `nostekon-crossservice` returned exit `0`
for `consistent` and `1` for `missing`, `stale` and `orphan` with the expected
finding. This is one local run on Docker 28.3, not repeated trials or hosted CI.

The experiment does not establish general recovery correctness, capture
authenticity, production readiness, incident RTO/RPO, access-control correctness
or academic novelty. It does not detect a mutually consistent but outdated
database/object snapshot; that requires an independent freshness contract.
Broader workloads, repeated trials and closest-prior-work comparisons remain
necessary before making thesis effectiveness or performance claims.