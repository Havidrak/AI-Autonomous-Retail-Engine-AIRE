# Test results

Verified December 5, 2026 on Windows with Python 3.12.14, Node.js 24.11.0, Coverage.py 7.18.0 and local headless Chrome.

| Check | Result |
| --- | --- |
| Original academic backend suite | 4 passed before changes |
| Improved backend suite | 19 passed in 14.776 s, including the 4 existing cache scenarios |
| Improved frontend unit suite | 4 passed |
| ESLint | Passed. The original run had 18 errors and 1 warning, including virtual-environment files. |
| Vite production build | Passed. Vite reported a minified chunk larger than 500 kB. |
| Chrome component smoke checks | Passed. Checked forecast ranges, six model rows, the desktop table layout and the holdout chart. Also checked XLS and XLSX workers, invalid Excel signatures, cluster metrics, customer CSV download, observed stock history, EOQ and the reorder simulator. |
| Supabase auth at the FastAPI boundary | Passed with mocked user verification and timeout, plus a no-token 401 case. |
| Dependency audit | npm audit completed with 0 reported vulnerabilities after remediation. This is a point-in-time npm advisory check. |
| Provided workbook benchmark | 3 completed, 27,500 accepted transaction rows and 36 model/phase rows with scores. |
| In-process synthetic API benchmark | 4 completed at 1,000, 10,000, 50,000 and 100,000 rows. Each case validated one cold train and three cache hits. |

## Backend statement coverage

| Module | Statements | Missed | Coverage |
| --- | ---: | ---: | ---: |
| `backend/customer_analytics.py` | 24 | 3 | 88% |
| `backend/evaluation.py` | 109 | 7 | 94% |
| `backend/forecast_model.py` | 392 | 48 | 88% |
| `backend/main.py` | 134 | 17 | 87% |
| **Total** | **659** | **75** | **89%** |

`backend/__init__.py` has zero executable statements. Tests and the ASGI probe were excluded from the denominator. The [machine-readable coverage report](coverage.json) includes the executed and missing lines. Frontend coverage was not collected. A warning about a corrupt cache was intentionally triggered by the recovery test. Statsmodels can warn about initial parameter estimates before fitting. The benchmark reports candidate failures through status fields if fitting ultimately fails.

## Commands

```powershell
npm run lint
npm test
npm run build
npm audit
$env:OPENBLAS_NUM_THREADS='1'
$env:OMP_NUM_THREADS='1'
.venv\Scripts\python.exe -m coverage run --source=backend --omit="*/test_*.py,*/asgi_probe.py" -m unittest discover -v
.venv\Scripts\python.exe -m coverage report -m
.venv\Scripts\python.exe -m scripts.benchmark_aire --dataset-dir 'C:\path\to\the\three\workbooks'
```

Raw outputs are in [model_evaluation.csv](model_evaluation.csv), [holdout_predictions.csv](holdout_predictions.csv) and [performance_benchmark.csv](performance_benchmark.csv). The browser smoke used a local Vite fixture mounting the application components with Python-generated output from 280 synthetic sales records. Screenshots contain synthetic records only.

## Checks requiring a deployment

Docker Compose, live Supabase OAuth, two-account RLS tests, network latency, multi-worker stress and production memory under concurrent load were not exercised. Docker and PostgreSQL CLI were unavailable in this environment. No live account credentials or real customer rows were submitted to a service for testing.
