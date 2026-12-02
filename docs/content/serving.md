---
title: "Serving and batch jobs"
description: "Load the fitted cleaner once, transform batches without learning, and gate scheduled jobs on the report."
---

<p class="lead">Training happens once; serving happens thousands of times. This page shows the two shapes that matter in production: an online service and a scheduled batch job. Both load the same artifact, never fit, and treat the report as a gate.</p>

## The rule for every deployment

- Fit on training data only, in an offline job.
- Load the saved artifact once per process, not once per request.
- Transform with `cleaner.transform_with_report()` so each call has its own report.
- Never call `fit()`, recompute statistics, or change the contract at serve time.

```python
from data_cleaner import DataCleaner

cleaner = DataCleaner.load("artifacts/data_cleaner.joblib")
```

A loaded cleaner is already fitted. `load()` refuses truncated files, artifacts
from an incompatible artifact format or library major version, and artifacts
whose embedded manifest fails its integrity check.

`load()` verifies the artifact format, refuses artifacts written by a newer
library major version, and checks the embedded manifest digest. See
[Artifacts & reproducibility](/artifacts/) for `strict_environment` and the
integrity controls.

## Online serving

Load in the application lifespan, transform per request, and keep the report
local to the call:

```python
from contextlib import asynccontextmanager

import pandas as pd
from fastapi import FastAPI, HTTPException
from data_cleaner import DataCleaner

state: dict[str, DataCleaner] = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    state["cleaner"] = DataCleaner.load(
        "artifacts/data_cleaner.joblib",
        strict_environment=True,
    )
    yield
    state.clear()


app = FastAPI(lifespan=lifespan)


@app.post("/clean")
def clean(rows: list[dict]):
    cleaner = state["cleaner"]
    frame = pd.DataFrame(rows)
    cleaned, report = cleaner.transform_with_report(frame)
    if report.has_errors:
        raise HTTPException(status_code=422, detail=report.summary())
    return cleaned.to_dict(orient="records")
```

Why `transform_with_report()` and not `transform()`: the report is returned per
call instead of being stored on the instance, so concurrent requests cannot
overwrite each other's findings.

Reserve startup for loading and verifying the artifact. If loading fails with
`ArtifactIntegrityError` or `ArtifactCompatibilityError`, fail the deploy instead
of serving with unknown rules.

## Throughput notes

- Transform in batch when the caller controls the request size. Row-wise HTTP
  calls add overhead without changing correctness.
- Expect the fitted cleaner to be read-only during `transform()`. It is safe to
  share one instance across worker threads.
- Reuse the loaded object across requests; `joblib.load()` in a request handler
  will dominate latency.
- If you serve with multiple processes, load the artifact in each process after
  the fork (or in the lifespan hook), not before.

See [Performance and large data](/performance/) for measured timings and memory
behavior.

## Scheduled batch jobs

For files that arrive on a schedule, run the CLI and let the exit code decide
whether to publish the batch:

```bash
set -euo pipefail
python -m data_cleaner audit incoming.csv \
  --cleaner artifacts/data_cleaner.joblib \
  --format json \
  --output artifacts/audit-$(date -u +%Y%m%dT%H%M%SZ).json \
  --fail-on-warning
```

`0` passes, `1` means error findings (or warnings with `--fail-on-warning`), and
`2` means the input or artifact could not be read. Keep the audit JSON next to
the batch so a rejected run is reproducible.

For Python jobs, do the same explicitly:

```python
from data_cleaner import CleanerReport

cleaned, report = cleaner.transform_with_report(batch)
report.raise_if_errors()

summary = CleanerReport.from_cleaner(cleaner, batch, source="nightly")
summary.raise_if_failed("Batch rejected")
write_parquet(cleaned, "staging/batch.parquet")
```

Chunk very large inputs and aggregate the reports rather than the frames; see
[Performance and large data](/performance/) for `iter_csv_safe()` and
`combine_drift_reports()`.

## Deploying a new cleaner without a flag day

1. Fit and verify the new artifact offline.
2. Record its content fingerprint and training fingerprint in the registry.
3. Load it in a canary instance with `strict_environment=True`.
4. Compare a sample batch against the current artifact before switching traffic.
5. Swap the artifact path atomically — both versions should read the same
   `contract.json`.

Because `save()` writes atomically and `load()` verifies the manifest digest, a
half-written or modified artifact fails at load time rather than producing
silently different features.

## Related guides

- [Production guide](/production/)
- [Artifacts & reproducibility](/artifacts/)
- [Contracts & drift](/contracts/)
- [Batch reporting](/reporting/)
- [Performance and large data](/performance/)
