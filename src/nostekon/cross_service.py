"""Disposable, synthetic PostgreSQL/object-store recovery experiment."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCENARIOS = ("consistent", "missing", "stale", "orphan", "outdated")
CURRENT = {
    "manual.txt": b"Nostekon manual revision 2.\n",
    "invoice.txt": b"Synthetic invoice INV-002: 42 EUR.\n",
}
EARLY = b"Nostekon manual revision 1.\n"
POSTGRES_IMAGE = "postgres:16.8"
MINIO_IMAGE = "minio/minio:RELEASE.2025-09-07T16-13-09Z"
# Upstream publishes no release tag for this mc build (RELEASE.2025-08-13T08-35-41Z).
CLIENT_IMAGE = "minio/mc@sha256:a7fe349ef4bd8521fb8497f55c6042871b2ae640607cf99d9bede5e9bdf11727"


def metadata(key: str, content: bytes) -> dict[str, Any]:
    return {"key": key, "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}


def documents(contents: dict[str, bytes] | None = None) -> list[dict[str, Any]]:
    return [
        {"id": index, **metadata(key, content)}
        for index, (key, content) in enumerate((contents or CURRENT).items(), 1)
    ]


def early_contents() -> dict[str, bytes]:
    return {**CURRENT, "manual.txt": EARLY}


def case_objects(scenario: str, current: dict[str, bytes], early: bytes) -> dict[str, bytes]:
    result = dict(current)
    if scenario == "missing":
        del result["invoice.txt"]
    elif scenario in ("stale", "outdated"):
        result["manual.txt"] = early
    elif scenario == "orphan":
        result["unreferenced.txt"] = b"Synthetic unreferenced attachment.\n"
    elif scenario != "consistent":
        raise ValueError("unknown scenario")
    return result


def case_rows(scenario: str) -> list[dict[str, Any]]:
    return documents(early_contents() if scenario == "outdated" else CURRENT)


def acknowledgement(key: str, content: bytes, at: datetime) -> dict[str, Any]:
    return {**metadata(key, content), "acknowledgedAt": timestamp(at)}


def timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def fixture_freshness() -> dict[str, Any]:
    start = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
    return {
        "recoveryTarget": "2026-11-30T10:10:00.000000Z",
        "acknowledged": [
            acknowledgement("manual.txt", EARLY, start),
            acknowledgement("invoice.txt", CURRENT["invoice.txt"], start.replace(second=5)),
            acknowledgement("manual.txt", CURRENT["manual.txt"], start.replace(minute=5)),
        ],
    }


def evidence(
    scenario: str,
    rows: list[dict[str, Any]],
    objects: dict[str, bytes],
    freshness: dict[str, Any],
) -> dict[str, Any]:
    return {
        "version": 1,
        "scenario": scenario,
        "expectedDocuments": 2,
        "databaseHealthy": True,
        "objectStoreHealthy": True,
        "databaseRestored": True,
        "objectsRestored": True,
        "documents": rows,
        "objects": [metadata(key, content) for key, content in sorted(objects.items())],
        "freshness": freshness,
    }


def fixture_cases() -> list[dict[str, Any]]:
    freshness = fixture_freshness()
    return [
        evidence(name, case_rows(name), case_objects(name, CURRENT, EARLY), freshness)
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

    def capture_objects(self, alias: str) -> dict[str, bytes]:
        listing = self.mc("ls", "--json", f"{alias}/documents/").decode()
        objects = {}
        for line in listing.splitlines():
            item = json.loads(line)
            if item.get("status") != "success" or item.get("type") != "file":
                raise RuntimeError("unexpected object listing")
            key = item["key"]
            if key not in {*CURRENT, "unreferenced.txt"} or item["size"] > 4096:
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

    def run(self, output: Path) -> list[dict[str, Any]]:
        self.sql(
            "source-db",
            "CREATE TABLE documents (id integer PRIMARY KEY, "
            "key text UNIQUE NOT NULL, sha256 text NOT NULL, bytes bigint NOT NULL)",
        )
        # Acknowledgements live on the host, outside both stores under test.
        acknowledged = []
        early_rows = documents(early_contents())
        for row, (key, content) in zip(early_rows, early_contents().items(), strict=True):
            self.write_document(row, content, insert=True)
            acknowledged.append(acknowledgement(key, content, datetime.now(UTC)))
        early_backup = self.dump()
        early = self.mc("cat", "source/documents/manual.txt")
        self.write_document(documents()[0], CURRENT["manual.txt"], insert=False)
        acknowledged.append(acknowledgement("manual.txt", CURRENT["manual.txt"], datetime.now(UTC)))
        backup = self.dump()
        freshness = {"recoveryTarget": timestamp(datetime.now(UTC)), "acknowledged": acknowledged}
        (output / "database.dump").write_bytes(backup)
        (output / "database-t0.dump").write_bytes(early_backup)
        (output / "manual-t0.txt").write_bytes(early)
        write_json(output / "acknowledgements.json", freshness)
        current = self.capture_objects("source")
        if current != CURRENT or early != EARLY:
            raise RuntimeError("source capture differs from the synthetic ground truth")
        for key, content in current.items():
            (output / key).write_bytes(content)
        self.docker("stop", f"{self.name}-source-db", f"{self.name}-source-objects")
        cases = []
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
            expected_objects = case_objects(name, current, early)
            for key, content in expected_objects.items():
                self.mc("pipe", "restored/documents/" + key, data=content)
            self.execute("restore-db", "pg_isready", "-U", "postgres")
            rows = json.loads(
                self.sql(
                    "restore-db",
                    "SELECT coalesce(json_agg(documents ORDER BY id), '[]'::json) FROM documents",
                )
            )
            restored = self.capture_objects("restored")
            if restored != expected_objects or rows != case_rows(name):
                raise RuntimeError(
                    "fault injection or database restoration did not match ground truth"
                )
            captured = evidence(name, rows, restored, freshness)
            write_json(output / f"{name}.json", captured)
            write_json(
                output / f"{name}-capture.json",
                {
                    "scenario": name,
                    "faultConfirmed": True,
                    "restoreAndCaptureSeconds": time.monotonic() - started,
                    "capturedAt": datetime.now(UTC).isoformat(),
                },
            )
            cases.append(captured)
        return cases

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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--fixtures", action="store_true", help="generate labeled fixtures; no Docker"
    )
    parser.add_argument("--docker-host", default="unix:///var/run/docker.sock")
    parser.add_argument("--postgres-image", default=POSTGRES_IMAGE)
    parser.add_argument("--minio-image", default=MINIO_IMAGE)
    parser.add_argument("--client-image", default=CLIENT_IMAGE)
    args = parser.parse_args(argv)
    lab = None
    manifest: dict[str, Any] = {
        "version": 1,
        "kind": "nostekon-cross-service-experiment",
        "capture": "fixture" if args.fixtures else "docker",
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
        if args.fixtures:
            manifest["cases"] = fixture_cases()
            for case in manifest["cases"]:
                write_json(args.output / f"{case['scenario']}.json", case)
        else:
            lab = DockerLab(args.docker_host)
            manifest["resourcePrefix"] = lab.name
            write_json(args.output / "experiment.json", manifest)
            lab.start(args.postgres_image, args.minio_image, args.client_image)
            manifest["images"] = lab.images
            manifest["cases"] = lab.run(args.output)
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
        manifest["cleanupFailures"] = lab.cleanup() if lab else []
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
