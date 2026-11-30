"""Disposable, synthetic PostgreSQL/object-store recovery experiment."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import secrets
import signal
import statistics
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

SCENARIOS = ("consistent", "missing", "stale", "orphan", "outdated", "skew")
CURRENT = {
    "manual.txt": b"Nostekon manual revision 2.\n",
    "invoice.txt": b"Synthetic invoice INV-002: 42 EUR.\n",
}
EARLY = b"Nostekon manual revision 1.\n"
AMENDED_INVOICE = b"Synthetic invoice INV-002: 49 EUR (amended).\n"
LIVE_RECEIPT = b"Synthetic payment receipt RCPT-002.\n"
UNREFERENCED = b"Synthetic unreferenced attachment.\n"
POSTGRES_IMAGE = "postgres:16.8"
MINIO_IMAGE = "minio/minio:RELEASE.2025-09-07T16-13-09Z"
# Upstream publishes no release tag for this mc build (RELEASE.2025-08-13T08-35-41Z).
CLIENT_IMAGE = "minio/mc@sha256:a7fe349ef4bd8521fb8497f55c6042871b2ae640607cf99d9bede5e9bdf11727"


def metadata(key: str, content: bytes) -> dict[str, Any]:
    return {"key": key, "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}


def base_contents(document_count: int = 2) -> dict[str, bytes]:
    if not 2 <= document_count <= 200:
        raise ValueError("document count must be between 2 and 200")
    result = dict(CURRENT)
    for index in range(3, document_count + 1):
        result[f"attachment-{index:03d}.txt"] = f"Synthetic attachment {index:03d}.\n".encode()
    return result


def documents(contents: dict[str, bytes] | None = None) -> list[dict[str, Any]]:
    return [
        {"id": index, **metadata(key, content)}
        for index, (key, content) in enumerate((contents or CURRENT).items(), 1)
    ]


def early_contents(current: dict[str, bytes] | None = None) -> dict[str, bytes]:
    return {**(current or CURRENT), "manual.txt": EARLY}


def skew_contents(current: dict[str, bytes]) -> dict[str, bytes]:
    return {**current, "invoice.txt": AMENDED_INVOICE, "receipt.txt": LIVE_RECEIPT}


def case_objects(
    scenario: str,
    current: dict[str, bytes],
    early: bytes,
    skewed: dict[str, bytes] | None = None,
) -> dict[str, bytes]:
    if scenario == "skew":
        return dict(skewed or skew_contents(current))
    result = dict(current)
    if scenario == "missing":
        del result["invoice.txt"]
    elif scenario in ("stale", "outdated"):
        result["manual.txt"] = early
    elif scenario == "orphan":
        result["unreferenced.txt"] = UNREFERENCED
    elif scenario != "consistent":
        raise ValueError("unknown scenario")
    return result


def case_rows(scenario: str, current: dict[str, bytes] | None = None) -> list[dict[str, Any]]:
    active = current or CURRENT
    return documents(early_contents(active) if scenario == "outdated" else active)


def expected_document_count(scenario: str, base_count: int = 2) -> int:
    return base_count + 1 if scenario == "skew" else base_count


def acknowledgement(key: str, content: bytes, at: datetime) -> dict[str, Any]:
    return {**metadata(key, content), "acknowledgedAt": timestamp(at)}


def timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def next_utc(previous: datetime | None) -> datetime:
    now = datetime.now(UTC)
    if previous is not None and now <= previous:
        return previous + timedelta(microseconds=1)
    return now


def fixture_freshness(document_count: int = 2, include_skew_writes: bool = False) -> dict[str, Any]:
    current = base_contents(document_count)
    start = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
    items = [
        acknowledgement("manual.txt", EARLY, start),
        acknowledgement("invoice.txt", current["invoice.txt"], start + timedelta(seconds=5)),
    ]
    for index in range(3, document_count + 1):
        key = f"attachment-{index:03d}.txt"
        items.append(acknowledgement(key, current[key], start + timedelta(seconds=5 + index)))
    items.append(acknowledgement("manual.txt", current["manual.txt"], start + timedelta(minutes=5)))
    if include_skew_writes:
        items.extend(
            [
                acknowledgement("invoice.txt", AMENDED_INVOICE, start + timedelta(minutes=6)),
                acknowledgement("receipt.txt", LIVE_RECEIPT, start + timedelta(minutes=7)),
            ]
        )
    return {"recoveryTarget": "2026-11-30T10:10:00.000000Z", "acknowledged": items}


def evidence(
    scenario: str,
    rows: list[dict[str, Any]],
    objects: dict[str, bytes],
    freshness: dict[str, Any],
    expected_documents: int = 2,
) -> dict[str, Any]:
    return {
        "version": 1,
        "scenario": scenario,
        "expectedDocuments": expected_documents,
        "databaseHealthy": True,
        "objectStoreHealthy": True,
        "databaseRestored": True,
        "objectsRestored": True,
        "documents": rows,
        "objects": [metadata(key, content) for key, content in sorted(objects.items())],
        "freshness": freshness,
    }


def fixture_cases(document_count: int = 2) -> list[dict[str, Any]]:
    current = base_contents(document_count)
    steady_freshness = fixture_freshness(document_count, include_skew_writes=False)
    skew_freshness = fixture_freshness(document_count, include_skew_writes=True)
    return [
        evidence(
            name,
            case_rows(name, current),
            case_objects(name, current, EARLY),
            skew_freshness if name == "skew" else steady_freshness,
            expected_document_count(name, document_count),
        )
        for name in SCENARIOS
    ]


class DockerLab:
    def __init__(self, host: str):
        if not host.startswith("unix:///") or any(char in host for char in "\r\n\x00"):
            raise ValueError("only an explicit local Unix Docker socket is supported")
        self.host = host
        self.name = "nostekon-cross-" + secrets.token_hex(8)
        self.label = "dev.nostekon.cross-service=" + self.name
        self.containers: list[str] = []
        self.network: str | None = None
        self.images: dict[str, str] = {}
        self.password = secrets.token_hex(24)

    def docker(self, *args: str, data: bytes | None = None, timeout: int = 60) -> bytes:
        environment = dict(os.environ)
        for key in ("DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"):
            environment.pop(key, None)
        result = subprocess.run(
            ["docker", "--host", self.host, *args],
            input=data,
            capture_output=True,
            timeout=timeout,
            env=environment,
            check=False,
        )
        if result.returncode:
            raise RuntimeError(
                f"Docker {args[0]} failed (exit {result.returncode}); no success recorded"
            )
        return result.stdout

    def start(self, postgres: str, minio: str, client: str) -> None:
        self.docker("info", "--format", "{{.ServerVersion}}")
        for role, image in (("postgres", postgres), ("minio", minio), ("client", client)):
            self.images[role] = (
                self.docker("image", "inspect", "--format", "{{.Id}}", image).decode().strip()
            )
        self.network = (
            self.docker("network", "create", "--internal", "--label", self.label, self.name)
            .decode()
            .strip()
        )
        for role in ("source-db", "restore-db"):
            self.start_container(
                role,
                "postgres",
                ["postgres"],
                [
                    "--tmpfs",
                    "/var/lib/postgresql/data:rw,size=128m",
                    "--tmpfs",
                    "/var/run/postgresql",
                    "-e",
                    "POSTGRES_HOST_AUTH_METHOD=trust",
                    "-e",
                    "POSTGRES_DB=documents",
                ],
            )
        for role in ("source-objects", "restore-objects"):
            self.start_container(
                role,
                "minio",
                ["server", "/data"],
                [
                    "--tmpfs",
                    "/data:rw,size=64m",
                    "-e",
                    "MINIO_ROOT_USER=nostekon",
                    "-e",
                    "MINIO_ROOT_PASSWORD=" + self.password,
                ],
            )
        self.start_container(
            "client",
            "client",
            ["-c", "exec tail -f /dev/null"],
            ["--entrypoint", "/bin/sh", "-e", "MC_CONFIG_DIR=/tmp/mc"],
        )
        for role in ("source-db", "restore-db"):
            self.ready(
                lambda role=role: self.execute(
                    role, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"
                )
            )
        for alias, role in (("source", "source-objects"), ("restored", "restore-objects")):
            self.ready(
                lambda alias=alias, role=role: self.mc(
                    "alias",
                    "set",
                    alias,
                    f"http://{self.name}-{role}:9000",
                    "nostekon",
                    self.password,
                )
            )
            self.mc("mb", f"{alias}/documents")

    def start_container(self, role: str, image: str, command: list[str], extra: list[str]) -> None:
        name = f"{self.name}-{role}"
        self.containers.append(name)
        self.docker(
            "run",
            "-d",
            "--pull=never",
            "--name",
            name,
            "--label",
            self.label,
            "--network",
            self.name,
            "--memory",
            "768m",
            "--cpus",
            "1",
            "--pids-limit",
            "256",
            "--security-opt",
            "no-new-privileges",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,size=64m",
            *extra,
            self.images[image],
            *command,
        )

    def execute(self, role: str, *args: str, data: bytes | None = None) -> bytes:
        return self.docker("exec", "-i", f"{self.name}-{role}", *args, data=data)

    def mc(self, *args: str, data: bytes | None = None) -> bytes:
        return self.execute("client", "mc", *args, data=data)

    @staticmethod
    def ready(check) -> None:
        deadline = time.monotonic() + 45
        while True:
            try:
                check()
                return
            except RuntimeError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("local service readiness deadline exceeded") from None
                time.sleep(0.5)

    def sql(self, role: str, statement: str) -> bytes:
        return self.execute(
            role,
            "psql",
            "-X",
            "-U",
            "postgres",
            "-d",
            "documents",
            "-v",
            "ON_ERROR_STOP=1",
            "-At",
            "-c",
            statement,
        )

    def capture_objects(self, alias: str, allowed_keys: set[str]) -> dict[str, bytes]:
        listing = self.mc("ls", "--json", f"{alias}/documents/").decode()
        objects = {}
        for line in listing.splitlines():
            item = json.loads(line)
            if item.get("status") != "success" or item.get("type") != "file":
                raise RuntimeError("unexpected object listing")
            key = item["key"]
            if key not in allowed_keys or item["size"] > 4096:
                raise RuntimeError("unexpected synthetic object")
            objects[key] = self.mc("cat", f"{alias}/documents/{key}")
        return objects

    def dump(self) -> bytes:
        backup = self.execute("source-db", "pg_dump", "-U", "postgres", "-d", "documents", "-Fc")
        if not backup.startswith(b"PGDMP") or len(backup) > 16 << 20:
            raise RuntimeError("unexpected synthetic PostgreSQL dump")
        return backup

    def write_document(self, row: dict[str, Any], content: bytes, insert: bool) -> None:
        self.mc("pipe", "source/documents/" + row["key"], data=content)
        values = f"'{row['key']}', '{row['sha256']}', {row['bytes']}"
        self.sql(
            "source-db",
            f"INSERT INTO documents VALUES ({row['id']}, {values})"
            if insert
            else f"UPDATE documents SET (key, sha256, bytes) = ({values}) WHERE id = {row['id']}",
        )

    def run(
        self, output: Path, document_count: int = 2
    ) -> tuple[list[dict[str, Any]], dict[str, float]]:
        current_map = base_contents(document_count)
        allowed_keys = {*current_map, "unreferenced.txt", "receipt.txt"}
        self.sql(
            "source-db",
            "CREATE TABLE documents (id integer PRIMARY KEY, "
            "key text UNIQUE NOT NULL, sha256 text NOT NULL, bytes bigint NOT NULL)",
        )
        # Acknowledgements live on the host, outside both stores under test.
        acknowledged: list[dict[str, Any]] = []
        clock: datetime | None = None
        initial = early_contents(current_map)
        for row, (key, content) in zip(documents(initial), initial.items(), strict=True):
            self.write_document(row, content, insert=True)
            clock = next_utc(clock)
            acknowledged.append(acknowledgement(key, content, clock))
        early_backup = self.dump()
        early = self.mc("cat", "source/documents/manual.txt")
        self.write_document(documents(current_map)[0], current_map["manual.txt"], insert=False)
        clock = next_utc(clock)
        acknowledged.append(acknowledgement("manual.txt", current_map["manual.txt"], clock))
        backup = self.dump()
        clock = next_utc(clock)
        steady_freshness = {"recoveryTarget": timestamp(clock), "acknowledged": list(acknowledged)}
        current = self.capture_objects("source", allowed_keys)
        if current != current_map or early != EARLY:
            raise RuntimeError("source capture differs from the synthetic ground truth")

        # Live writes continue after pg_dump before the uncoordinated object-store snapshot.
        amended_row = {"id": 2, **metadata("invoice.txt", AMENDED_INVOICE)}
        self.write_document(amended_row, AMENDED_INVOICE, insert=False)
        clock = next_utc(clock)
        acknowledged.append(acknowledgement("invoice.txt", AMENDED_INVOICE, clock))
        receipt_row = {"id": document_count + 1, **metadata("receipt.txt", LIVE_RECEIPT)}
        self.write_document(receipt_row, LIVE_RECEIPT, insert=True)
        clock = next_utc(clock)
        acknowledged.append(acknowledgement("receipt.txt", LIVE_RECEIPT, clock))
        skewed_source = self.capture_objects("source", allowed_keys)
        if skewed_source != skew_contents(current_map):
            raise RuntimeError("live backup-skew capture differs from synthetic ground truth")
        clock = next_utc(clock)
        skew_freshness = {"recoveryTarget": timestamp(clock), "acknowledged": list(acknowledged)}

        (output / "database.dump").write_bytes(backup)
        (output / "database-t0.dump").write_bytes(early_backup)
        (output / "manual-t0.txt").write_bytes(early)
        write_json(output / "acknowledgements.json", steady_freshness)
        write_json(output / "acknowledgements-skew.json", skew_freshness)
        for key, content in current.items():
            (output / key).write_bytes(content)
        self.docker("stop", f"{self.name}-source-db", f"{self.name}-source-objects")
        cases = []
        timings: dict[str, float] = {}
        for name in SCENARIOS:
            started = time.monotonic()
            self.execute(
                "restore-db",
                "pg_restore",
                "-U",
                "postgres",
                "-d",
                "documents",
                "--clean",
                "--if-exists",
                "--exit-on-error",
                data=early_backup if name == "outdated" else backup,
            )
            self.mc("rm", "--recursive", "--force", "restored/documents/")
            expected_objects = case_objects(name, current, early, skewed_source)
            for key, content in expected_objects.items():
                self.mc("pipe", "restored/documents/" + key, data=content)
            self.execute("restore-db", "pg_isready", "-U", "postgres")
            rows = json.loads(
                self.sql(
                    "restore-db",
                    "SELECT coalesce(json_agg(documents ORDER BY id), '[]'::json) FROM documents",
                )
            )
            restored = self.capture_objects("restored", allowed_keys)
            if restored != expected_objects or rows != case_rows(name, current_map):
                raise RuntimeError(
                    "fault injection or database restoration did not match ground truth"
                )
            elapsed = time.monotonic() - started
            timings[name] = elapsed
            captured = evidence(
                name,
                rows,
                restored,
                skew_freshness if name == "skew" else steady_freshness,
                expected_document_count(name, document_count),
            )
            write_json(output / f"{name}.json", captured)
            write_json(
                output / f"{name}-capture.json",
                {
                    "scenario": name,
                    "faultConfirmed": True,
                    "restoreAndCaptureSeconds": elapsed,
                    "capturedAt": datetime.now(UTC).isoformat(),
                },
            )
            cases.append(captured)
        return cases, timings

    def cleanup(self) -> list[str]:
        failed = []
        for kind, names in (
            ("container", list(reversed(self.containers))),
            ("network", [self.network] if self.network else []),
        ):
            for name in names:
                try:
                    document = json.loads(self.docker(kind, "inspect", name))[0]
                    labels = (
                        document.get("Config", {}).get("Labels", {})
                        if kind == "container"
                        else document.get("Labels", {})
                    )
                    if (labels or {}).get("dev.nostekon.cross-service") != self.name:
                        raise RuntimeError("resource ownership label mismatch")
                    self.docker(kind, "rm", *(["-f", "-v"] if kind == "container" else []), name)
                except (RuntimeError, subprocess.TimeoutExpired, OSError, ValueError):
                    failed.append(name)
        return failed


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def summarize_series(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    p95_index = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return {
        "count": len(ordered),
        "minSeconds": round(ordered[0], 6),
        "medianSeconds": round(statistics.median(ordered), 6),
        "p95Seconds": round(ordered[p95_index], 6),
        "maxSeconds": round(ordered[-1], 6),
        "meanSeconds": round(statistics.mean(ordered), 6),
        "stdevSeconds": round(statistics.stdev(ordered), 6) if len(ordered) > 1 else 0.0,
    }


EXPECTED_DIAGNOSTICS: dict[str, tuple[bool, set[str], set[str], int, int]] = {
    "consistent": (True, set(), set(), 0, 0),
    "missing": (False, {"missing-object"}, set(), 1, 1),
    "stale": (False, {"content-mismatch"}, set(), 2, 1),
    "orphan": (False, {"orphan-object"}, set(), 0, 0),
    "outdated": (False, set(), {"outdated-record"}, 1, 0),
    "skew": (
        False,
        {"content-mismatch", "orphan-object"},
        {"outdated-record", "lost-record"},
        3,
        1,
    ),
}


def review_case(reviewer: Path, case_path: Path, scenario: str) -> dict[str, Any]:
    started = time.monotonic()
    result = subprocess.run(
        [str(reviewer), str(case_path)],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    elapsed = time.monotonic() - started
    if result.returncode not in (0, 1):
        raise RuntimeError(f"reviewer rejected {case_path.name} (exit {result.returncode})")
    review = json.loads(result.stdout)
    want_pass, want_findings, want_freshness, want_lost, want_holes = EXPECTED_DIAGNOSTICS[scenario]
    got_findings = {item["code"] for item in review["findings"]}
    got_freshness = {item["code"] for item in review["freshnessFindings"]}
    rpo = review.get("rpo") or {}
    exact = (
        bool(review["passed"]) is want_pass
        and result.returncode == (0 if want_pass else 1)
        and got_findings == want_findings
        and got_freshness == want_freshness
        and rpo.get("lost") == want_lost
        and rpo.get("holes") == want_holes
    )
    return {
        "scenario": scenario,
        "exitCode": result.returncode,
        "passed": bool(review["passed"]),
        "exactDiagnosticMatch": exact,
        "falsePositive": scenario == "consistent" and not review["passed"],
        "falseNegative": scenario != "consistent" and bool(review["passed"]),
        "rpoSeconds": rpo.get("seconds"),
        "rpoLost": rpo.get("lost"),
        "rpoHoles": rpo.get("holes"),
        "reviewSeconds": elapsed,
    }


def build_benchmark(
    trials: int,
    document_count: int,
    capture_mode: str,
    scenario_timings: dict[str, list[float]],
    evaluations: list[dict[str, Any]],
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "version": 1,
        "kind": "nostekon-cross-service-benchmark",
        "capture": capture_mode,
        "trials": trials,
        "documents": document_count,
        "scenarios": list(SCENARIOS),
        "totalCases": trials * len(SCENARIOS),
        "restoreAndCapture": {
            name: summarize_series(values) for name, values in scenario_timings.items() if values
        },
    }
    if evaluations:
        clean_runs = [item for item in evaluations if item["scenario"] == "consistent"]
        fault_runs = [item for item in evaluations if item["scenario"] != "consistent"]
        false_positives = sum(1 for item in clean_runs if item["falsePositive"])
        false_negatives = sum(1 for item in fault_runs if item["falseNegative"])
        exact_matches = sum(1 for item in evaluations if item["exactDiagnosticMatch"])
        summary["reviewer"] = {
            "evaluatedCases": len(evaluations),
            "exactDiagnosticMatches": exact_matches,
            "falsePositives": false_positives,
            "falsePositiveRate": round(false_positives / len(clean_runs), 6),
            "falseNegatives": false_negatives,
            "detectionRate": round((len(fault_runs) - false_negatives) / len(fault_runs), 6),
            "reviewLatency": summarize_series([item["reviewSeconds"] for item in evaluations]),
        }
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--fixtures", action="store_true", help="generate labeled fixtures; no Docker"
    )
    parser.add_argument("--trials", type=int, default=1, help="independent trials (1..50)")
    parser.add_argument("--documents", type=int, default=2, help="base documents (2..200)")
    parser.add_argument("--reviewer", type=Path, help="optional nostekon-crossservice binary")
    parser.add_argument("--docker-host", default="unix:///var/run/docker.sock")
    parser.add_argument("--postgres-image", default=POSTGRES_IMAGE)
    parser.add_argument("--minio-image", default=MINIO_IMAGE)
    parser.add_argument("--client-image", default=CLIENT_IMAGE)
    args = parser.parse_args(argv)
    if not 1 <= args.trials <= 50 or not 2 <= args.documents <= 200:
        print("Expected --trials in 1..50 and --documents in 2..200.", file=sys.stderr)
        return 2
    reviewer = args.reviewer.resolve() if args.reviewer else None
    if reviewer is not None and not (reviewer.is_file() and os.access(reviewer, os.X_OK)):
        print("Reviewer must be an existing executable binary.", file=sys.stderr)
        return 2
    active_lab: DockerLab | None = None
    cleanup_failures: list[str] = []
    scenario_timings: dict[str, list[float]] = {name: [] for name in SCENARIOS}
    evaluations: list[dict[str, Any]] = []
    manifest: dict[str, Any] = {
        "version": 1,
        "kind": "nostekon-cross-service-experiment",
        "capture": "fixture" if args.fixtures else "docker",
        "trials": args.trials,
        "documents": args.documents,
        "startedAt": datetime.now(UTC).isoformat(),
        "status": "failed",
        "cases": [],
    }
    try:
        args.output.mkdir(mode=0o700, parents=False, exist_ok=False)
    except OSError:
        print("Output must be a new directory under an existing parent.", file=sys.stderr)
        return 2
    try:
        for trial in range(1, args.trials + 1):
            trial_dir = args.output if args.trials == 1 else args.output / f"trial-{trial:03d}"
            if args.trials > 1:
                trial_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
            if args.fixtures:
                cases = fixture_cases(args.documents)
                for case in cases:
                    write_json(trial_dir / f"{case['scenario']}.json", case)
            else:
                active_lab = DockerLab(args.docker_host)
                manifest["resourcePrefix"] = active_lab.name
                write_json(args.output / "experiment.json", manifest)
                active_lab.start(args.postgres_image, args.minio_image, args.client_image)
                manifest["images"] = active_lab.images
                cases, timings = active_lab.run(trial_dir, args.documents)
                for name, elapsed in timings.items():
                    scenario_timings[name].append(elapsed)
                cleanup_failures.extend(active_lab.cleanup())
                active_lab = None
                if cleanup_failures:
                    raise RuntimeError("cleanup failed after trial")
            if trial == 1:
                manifest["cases"] = cases
            if reviewer is not None:
                for name in SCENARIOS:
                    evaluations.append(review_case(reviewer, trial_dir / f"{name}.json", name))
            manifest["completedTrials"] = trial
        if args.trials > 1 or reviewer is not None:
            benchmark = build_benchmark(
                args.trials,
                args.documents,
                manifest["capture"],
                scenario_timings,
                evaluations,
            )
            write_json(args.output / "benchmark.json", benchmark)
            if reviewer is not None and (
                benchmark["reviewer"]["falsePositives"] > 0
                or benchmark["reviewer"]["falseNegatives"] > 0
                or benchmark["reviewer"]["exactDiagnosticMatches"] != len(evaluations)
            ):
                raise RuntimeError("reviewer verdicts diverged from synthetic ground truth")
        manifest["status"] = "captured"
    except (
        OSError,
        ValueError,
        RuntimeError,
        subprocess.TimeoutExpired,
        KeyboardInterrupt,
    ) as error:
        manifest["error"] = type(error).__name__
        if isinstance(error, (ValueError, RuntimeError)):
            manifest["detail"] = str(error)
        print(
            f"Experiment stopped: {type(error).__name__}. Inspect private artifacts.",
            file=sys.stderr,
        )
    finally:
        if active_lab is not None:
            cleanup_failures.extend(active_lab.cleanup())
        manifest["cleanupFailures"] = cleanup_failures
        if manifest["cleanupFailures"]:
            manifest["status"] = "cleanup-required"
        manifest["finishedAt"] = datetime.now(UTC).isoformat()
        write_json(args.output / "experiment.json", manifest)
    print(str(args.output / "experiment.json"))
    return 0 if manifest["status"] == "captured" else 2


def interrupted(_signum, _frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupted)
    raise SystemExit(main())
