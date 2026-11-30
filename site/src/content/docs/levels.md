---
title: Verification levels
description: Know exactly which evidence a recovery check establishes.
---

Each level asks a different question. Passing a lower level does not imply passing the next one.

| Level | Question | Example evidence |
| --- | --- | --- |
| V0 | Did the backup report success? | Backup tool status |
| V1 | Did the restore report success? | Restore job status |
| V2 | Is the workload healthy? | Ready pods, HTTP and TCP checks |
| V3 | Is the data structurally intact? | Tables, row counts, checksums |
| V4 | Is the data correct? | Business invariants, acknowledged-write ledger, cross-store consistency |

Each DrillRun report records the deepest level passed in order and the first level that failed. Today Nostekon evaluates recorded V0–V4 evidence, runs the disposable PostgreSQL k3d lab with an acknowledged-write ledger, rehearses custom PostgreSQL backups against V4 validation profiles, and checks bounded PostgreSQL/MinIO cross-store consistency and freshness. General production recovery orchestration remains planned.