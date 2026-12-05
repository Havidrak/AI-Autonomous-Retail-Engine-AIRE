# Verified resume evidence

Use “supplied retail workbooks” for the three input files. Their provenance as actual business records has not been independently verified. The API scalability data was explicitly synthetic.

## Five ATS-friendly resume bullets

- Engineered a Python demand forecasting pipeline that processed 27,500 sales rows across three Excel datasets and evaluated six methods using walk-forward validation and chronological holdouts.
- Selected damped trend smoothing by validation RMSE, achieving holdout RMSE of 9.74, 10.95 and 23.24 units/day and outperforming both naive baselines on all three datasets.
- Implemented RFM customer segmentation with scikit-learn K-Means, evaluating 1,191–2,914 customers per dataset with Silhouette scores of 0.301–0.442 and Davies–Bouldin indices of 0.689–1.143.
- Benchmarked an authenticated FastAPI analysis workflow in-process from 1,000 to 100,000 synthetic rows, recording 5.26 s median warm latency and 318 MiB peak process memory at the largest size.
- Added automated tests for forecast leakage, API validation, auth failure, workspace-isolated caching, file ingestion and EOQ/reorder logic across Python and React modules.

## Claim verification

| Claim | Source paths | How to reproduce or verify |
| --- | --- | --- |
| Three datasets, 27,500 processed rows | `scripts/benchmark_aire.py`, `reports/performance_benchmark.csv` | Run the benchmark command below. Sum `rows_processed` for `kind=provided_workbook`. |
| Six candidates, holdout comparisons | `backend/evaluation.py`, `reports/model_evaluation.csv`, `reports/holdout_predictions.csv` and three SVGs | Filter `split=test` and compare `selected=true` with `Naive` and `Seasonal naive`. RMSE is units/day. Candidate selection uses validation only. |
| RFM size and quality | `backend/customer_analytics.py`, `reports/performance_benchmark.csv` | Read `customers`, `silhouette` and `davies_bouldin` for each supplied workbook. Metrics use three clusters and a fixed seed. |
| Synthetic endpoint benchmark | `backend/main.py`, `backend/asgi_probe.py`, `scripts/benchmark_aire.py`, `reports/performance_benchmark.csv` | Filter `kind=synthetic_api_asgi`. Warm latency is a median of three requests after one cold request. Test auth substitutes for external Supabase verification. |
| Integration and formula testing | `backend/test_technical_audit.py`, `backend/test_model_cache.py`, `scripts/test_frontend.mjs`, `reports/test_results.md` | Run `.venv\Scripts\python.exe -m unittest discover -v` and `npm test` from the repository root. |

```powershell
$env:OPENBLAS_NUM_THREADS='1'
$env:OMP_NUM_THREADS='1'
.venv\Scripts\python.exe -m scripts.benchmark_aire --dataset-dir 'C:\path\to\the\three\workbooks'
```

The measurements are local and specific to the reported inputs, version and methodology. They do not establish production capacity, forecast accuracy across new businesses or business savings.
