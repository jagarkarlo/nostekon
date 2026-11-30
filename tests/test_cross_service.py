import hashlib
import json
import os
import sys

import pytest

from nostekon.cross_service import EXPECTED_DIAGNOSTICS, DockerLab, fixture_cases, main


def test_fixture_ground_truth():
    cases = fixture_cases()
    assert [case["scenario"] for case in cases] == [
        "consistent",
        "missing",
        "stale",
        "orphan",
        "outdated",
        "skew",
    ]
    clean, missing, stale, orphan, _, skew = cases
    assert (
        clean["documents"][0]["sha256"]
        == hashlib.sha256(b"Nostekon manual revision 2.\n").hexdigest()
    )
    assert len(clean["documents"]) == len(missing["documents"]) == 2
    assert [item["key"] for item in missing["objects"]] == ["manual.txt"]
    assert stale["objects"][1]["sha256"] != clean["documents"][0]["sha256"]
    assert len(orphan["objects"]) == 3
    assert skew["expectedDocuments"] == 3 and len(skew["documents"]) == 2
    assert [item["key"] for item in skew["objects"]] == ["invoice.txt", "manual.txt", "receipt.txt"]


def test_outdated_and_skew_freshness_contracts():
    cases = fixture_cases()
    outdated = next(item for item in cases if item["scenario"] == "outdated")
    skew = next(item for item in cases if item["scenario"] == "skew")
    early = hashlib.sha256(b"Nostekon manual revision 1.\n").hexdigest()
    manual = next(item for item in outdated["documents"] if item["key"] == "manual.txt")
    stored = next(item for item in outdated["objects"] if item["key"] == "manual.txt")
    assert manual["sha256"] == stored["sha256"] == early
    revisions = [
        item["sha256"]
        for item in outdated["freshness"]["acknowledged"]
        if item["key"] == "manual.txt"
    ]
    assert revisions[0] == early and revisions[-1] != early
    assert all(
        case["freshness"] == outdated["freshness"] for case in cases if case["scenario"] != "skew"
    )
    assert len(skew["freshness"]["acknowledged"]) == len(outdated["freshness"]["acknowledged"]) + 2


def test_fixture_export_is_explicit_and_does_not_overwrite(tmp_path):
    output = tmp_path / "experiment"
    assert main(["--fixtures", "--output", str(output)]) == 0
    manifest = json.loads((output / "experiment.json").read_text())
    assert manifest["capture"] == "fixture"
    assert len(manifest["cases"]) == 6
    assert output.stat().st_mode & 0o777 == 0o700
    assert main(["--fixtures", "--output", str(output)]) == 2


def test_multi_trial_and_scaled_document_benchmark(tmp_path):
    reviewer = tmp_path / "stub-reviewer"
    table = {
        name: {
            "passed": passed,
            "findings": [{"code": code} for code in sorted(findings)],
            "freshnessFindings": [{"code": code} for code in sorted(freshness)],
            "rpo": {"seconds": 0.0 if passed else 60.0, "lost": lost, "holes": holes},
        }
        for name, (passed, findings, freshness, lost, holes) in EXPECTED_DIAGNOSTICS.items()
    }
    reviewer.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        f"TABLE = {table!r}\n"
        "case = json.loads(pathlib.Path(sys.argv[1]).read_text())\n"
        "verdict = TABLE[case['scenario']]\n"
        "print(json.dumps(verdict))\n"
        "raise SystemExit(0 if verdict['passed'] else 1)\n",
        encoding="utf-8",
    )
    reviewer.chmod(0o755)
    output = tmp_path / "multi"
    assert (
        main(
            [
                "--fixtures",
                "--trials",
                "3",
                "--documents",
                "5",
                "--reviewer",
                str(reviewer),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    benchmark = json.loads((output / "benchmark.json").read_text())
    assert benchmark["trials"] == 3 and benchmark["documents"] == 5
    assert benchmark["totalCases"] == 18
    assert benchmark["reviewer"]["falsePositives"] == 0
    assert benchmark["reviewer"]["falseNegatives"] == 0
    assert benchmark["reviewer"]["exactDiagnosticMatches"] == 18
    sample = json.loads((output / "trial-002" / "skew.json").read_text())
    assert sample["expectedDocuments"] == 6 and len(sample["documents"]) == 5


def test_lab_refuses_remote_docker():
    with pytest.raises(ValueError, match="local Unix"):
        DockerLab("tcp://example.com:2375")


def test_resources_are_internal_labeled_and_use_inspected_images(monkeypatch):
    lab = DockerLab("unix:///var/run/docker.sock")
    calls = []

    def docker(*args, **_kwargs):
        calls.append(args)
        if args[:2] == ("image", "inspect"):
            return ("sha256:" + "a" * 64).encode()
        if args[:2] == ("network", "create"):
            return b"network-id"
        return b""

    monkeypatch.setattr(lab, "docker", docker)
    lab.start("postgres:16", "minio/minio:latest", "minio/mc:latest")
    network = next(call for call in calls if call[:2] == ("network", "create"))
    assert "--internal" in network and lab.label in network
    containers = [call for call in calls if call[0] == "run"]
    assert len(containers) == 5
    for call in containers:
        assert "--pull=never" in call and "--read-only" in call and lab.label in call
        assert "sha256:" + "a" * 64 in call
        assert "-p" not in call and "--privileged" not in call and "--mount" not in call
    readiness = [call for call in calls if "pg_isready" in call]
    assert len(readiness) == 2 and all("127.0.0.1" in call for call in readiness)


def test_cleanup_checks_ownership_before_deleting(monkeypatch):
    lab = DockerLab("unix:///var/run/docker.sock")
    lab.containers = ["owned", "someone-elses"]
    lab.network = "network-id"
    removed = []

    def docker(*args, **_kwargs):
        if args[1] == "inspect":
            owner = "other" if args[-1] == "someone-elses" else lab.name
            labels = {"dev.nostekon.cross-service": owner}
            return json.dumps([{"Config": {"Labels": labels}, "Labels": labels}]).encode()
        removed.append(args)
        return b""

    monkeypatch.setattr(lab, "docker", docker)
    assert lab.cleanup() == ["someone-elses"]
    assert removed == [("container", "rm", "-f", "-v", "owned"), ("network", "rm", "network-id")]


def test_start_failure_is_not_a_successful_capture(tmp_path, monkeypatch):
    def fail(*_args):
        raise RuntimeError("local Docker unavailable")

    monkeypatch.setattr(DockerLab, "start", fail)
    output = tmp_path / "failed"
    assert main(["--output", str(output)]) == 2
    manifest = json.loads((output / "experiment.json").read_text())
    assert manifest["status"] == "failed" and manifest["cases"] == []
    assert manifest["detail"] == "local Docker unavailable"
    assert manifest["resourcePrefix"].startswith("nostekon-cross-")


@pytest.mark.skipif(
    os.environ.get("NOSTEKON_CROSS_SERVICE_INTEGRATION") != "1",
    reason="requires explicit local Docker integration opt-in and cached images",
)
def test_real_postgres_object_store_recovery(tmp_path):
    output = tmp_path / "docker-experiment"
    assert main(["--output", str(output)]) == 0
    manifest = json.loads((output / "experiment.json").read_text())
    assert manifest["capture"] == "docker" and manifest["status"] == "captured"
    assert manifest["cleanupFailures"] == []
    acknowledgements = json.loads((output / "acknowledgements.json").read_text())
    skew_acknowledgements = json.loads((output / "acknowledgements-skew.json").read_text())
    expected = fixture_cases()
    for captured, case in zip(manifest["cases"], expected, strict=True):
        want_freshness = skew_acknowledgements if case["scenario"] == "skew" else acknowledgements
        assert captured["freshness"] == want_freshness
        assert {**captured, "freshness": None} == {**case, "freshness": None}
    revisions = [item["sha256"] for item in acknowledgements["acknowledged"]]
    assert revisions == [item["sha256"] for item in expected[0]["freshness"]["acknowledged"]]
    assert len(skew_acknowledgements["acknowledged"]) == 5
    assert (output / "database.dump").read_bytes().startswith(b"PGDMP")
    assert (output / "database-t0.dump").read_bytes().startswith(b"PGDMP")
    for name in ("consistent", "missing", "stale", "orphan", "outdated", "skew"):
        capture = json.loads((output / f"{name}-capture.json").read_text())
        assert capture["faultConfirmed"] is True
