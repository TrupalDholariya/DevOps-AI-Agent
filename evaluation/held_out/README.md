# Test-only checkpoint references

Keep this directory free of cases until the model prompt and evaluation code
are committed. The original suite never scans it. The held-out suite accepts
one ignored JSON file per local firing checkpoint with a single positive
integer field named `incident`. Original incident IDs and duplicates are
rejected. Store expected answers and scoring notes separately. No filename,
case descriptor or answer is passed to the model.

## Run the local cases

Use Python 3.10 and the existing ShopKart test stack on Docker Desktop for
Windows. Start with healthy ShopKart v1 and no original fault active. Stop
other test traffic before verification so it does not affect alert timing.
Run one controller at a time from the repository root.

```powershell
python -B evaluation/held_out/inject.py 01
python -B evaluation/held_out/reset.py
```

The other case IDs are `02`, `03`, and `04`. The scripts record the restoration
settings before changing the stack. Use `reset.py` after an interrupted or
failed injection. Repeating reset is safe. Case `01` also has a finite
database-side run with per-statement timeouts. Its schedule normally ends in
about two minutes. Run reset afterward to clear the saved state.

Case `03` expects the order ID sequence to have advanced past its minimum.
On a fresh stack, complete two local checkouts first. Verification uses
temporary carts and removes the rows it created. Successful verification
checkouts advance the sequence normally.

Run the complete verification with the existing local Prometheus stack up.
It exercises partial injection, two inject/reset cycles per case, and
automatic expiry after the lock injection process exits. It checks whether the
existing alert rules fire and prints the observed alerts.

```powershell
python -B evaluation/held_out/verify.py
```

Pass a single case ID to verify only that case.

Keep operator-only answers and restoration state in the ignored `.local/`
subdirectory. To capture a checkpoint manually, drive the affected HTTP route
listed in `verify.py` while the case is active. Start parallel requests promptly
for case `01` so the existing rule has enough samples before expiry. Once the
alert fires, record the local incident ID at the top level in the documented
incident-only format.

## Local verification results

| Case | Prometheus alerts observed |
| --- | --- |
| `01` | `HighLatency` |
| `02` | `HighErrorRate` |
| `03` | `HighErrorRate` |
| `04` | `HighErrorRate`, `ServiceDown` |

Each case recovered after two inject/reset cycles. Verification also exercised
reset after partial setup, a second reset after recovery, and database lock
expiry before reset after the launching process exited. The existing ShopKart
suite passed all nine tests after the stack was restored.
