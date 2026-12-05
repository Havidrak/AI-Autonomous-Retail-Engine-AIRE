# AIRE · AI Autonomous Retail Engine

AIRE is an undergraduate final-year project for retailers who need to turn sales exports into a demand outlook, a stock plan, and a customer view. It accepts CSV, JSON, XLS and XLSX, tracks private upload history, compares forecasting methods and exposes the measured errors behind its aggregate forecast. Inventory decisions remain planning suggestions.

## Architecture

```mermaid
flowchart LR
  A["React / Vite workspace"] -->|"Validate CSV/JSON or parse Excel in a worker"| B["Sales records"]
  A <-->|"Account session and private uploads"| S["Supabase Auth, PostgreSQL RLS and Storage"]
  B -->|"Authenticated JSON"| C["FastAPI"]
  C -->|"Verify bearer session"| S
  C --> D["Daily preprocessing"]
  D --> E["Rolling validation, holdout and final refit"]
  E <-->|"Workspace-scoped JSON"| F["Local forecast cache"]
  C --> G["RFM and K-Means"]
  E --> H["Forecast, errors and inventory planning"]
  G --> H
  H --> A
```

React and Vite power the workspace. Python 3.12, FastAPI, pandas, NumPy, statsmodels and scikit-learn handle analysis. SheetJS handles browser spreadsheet I/O and openpyxl reads the offline benchmark workbooks. Supabase provides account authentication and private upload storage.

## Run locally

1. Use Node 24 and Python 3.12. From the project directory, create `.venv` with `python -m venv .venv` and run `.venv\Scripts\python.exe -m pip install -r backend/requirements.txt` on Windows.
2. Copy `.env.example` to `.env`. Set the Supabase URL and a publishable or legacy anon key. Apply `supabase-upload-history.sql` to your Supabase project. Add local redirect URLs in Supabase Auth. Google sign-in also requires the Google provider configuration.
3. Run `npm ci` and `npm run dev`. Open the Vite URL printed in the terminal, sign in, upload one sales dataset and select **Start Analysis**.
4. To run the production-style standalone build, configure the same variables and run `docker compose up --build -d`. Open `http://localhost:8000`. The Compose port binds to loopback. A public deployment needs an HTTPS proxy, request rate limits and a retention policy for the model volume.

Browser uploads accept up to 20 MiB, 100,000 records and 64 columns. The forecast API accepts JSON up to 32 MiB with the same record and column limits. Models are versioned, scoped by authenticated account, stored under `AIRE_MODEL_CACHE_DIR` or `backend/model_cache`, and reused when the training data and forecast configuration match. A changed fingerprint triggers retraining.

## Data and evaluation

Use the [synthetic sales example](examples/synthetic_sales.csv) to try the application. The workbooks behind the tables are local inputs. Use authorized copies with the benchmark script, and keep private datasets outside version control. The published metrics describe the original audit inputs.

| Supplied workbook | Worksheet | Processed rows | Input columns | Products | Missing cells | Exact duplicates |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Hardware_Store_Sales_10000_Rows.xlsx | Sales Data | 10,000 | 20 | 30 | 0 | 0 |
| Retail_Sales_10000_Rows.xlsx | Sales Data | 10,000 | 20 | 21 | 0 | 0 |
| cleaned_sales_data.xlsx | Sheet1 | 7,500 | 38 | 10 | 178,879 | 0 |

The first two files use transaction ID, date, quantity sold and revenue. The cleaned workbook uses order ID, date, quantity and total. `Product Inventory`, `Summary` and `Data Dictionary` tabs were inspected for schema context. The transaction worksheets were benchmarked independently. Data files are local inputs and are excluded from the report evidence.

Daily totals use valid dated transactions, preferring units when a quantity field exists. The model uses at most 365 recent daily buckets. A date without a recorded sale within the observed window is assigned zero demand. ARIMA, weekly SARIMAX, recursive lag-based Random Forest and damped trend smoothing compete with last-value and weekly seasonal naive baselines. Three expanding chronological validation folds select by RMSE. A later holdout is evaluated separately. The winner is refit on available history. For these three workbooks the evaluation used three 30-day validation folds and a 30-day test. Forecast revenue inferred from units uses a recent weighted realized price, a separate estimate.

| Workbook | Selected method | Test RMSE, units/day | Test WAPE | Naive test RMSE | Seasonal naive test RMSE |
| --- | --- | ---: | ---: | ---: | ---: |
| Hardware | Damped trend smoothing | 9.74 | 10.75% | 21.75 | 13.60 |
| Retail | Damped trend smoothing | 10.95 | 15.61% | 16.66 | 12.27 |
| Cleaned sales | Damped trend smoothing | 23.24 | 41.74% | 24.49 | 32.36 |

Retail SARIMAX had lower test RMSE (10.84) than the validation winner (10.95). Selection remained based on validation. The [model comparison CSV](reports/model_evaluation.csv) includes each candidate's RMSE, MAE, MAPE, sMAPE, WAPE and signed bias. [Hardware holdout](reports/Hardware_Store_Sales_10000_Rows_holdout.svg) · [Retail holdout](reports/Retail_Sales_10000_Rows_holdout.svg) · [Cleaned sales holdout](reports/cleaned_sales_data_holdout.svg)

The [benchmark CSV](reports/performance_benchmark.csv) reports input quality, workbook read and preprocessing time, training, inference, clustering and process peak memory. The 100,000-row synthetic ASGI case recorded 10.39 s cold, 5.26 s median warm and 317.85 MiB peak process memory. The in-process test includes request/response serialization and excludes network and Supabase latency.

## Screenshots

These browser captures use a separately generated synthetic dataset.

![AIRE model comparison with actual and predicted holdout demand](reports/forecasting-screenshot.png)

![AIRE customer segments and cluster quality](reports/customers-screenshot.png)

## Verification and reproducibility

GitHub Actions runs backend and frontend tests, ESLint, and the production build without Supabase credentials or private data.

```powershell
npm run lint
npm test
npm run build
.venv\Scripts\python.exe -m pip install -r backend/requirements-dev.txt
.venv\Scripts\python.exe -m coverage run --source=backend --omit="*/test_*.py,*/asgi_probe.py" -m unittest discover -v
.venv\Scripts\python.exe -m coverage report -m
$env:OPENBLAS_NUM_THREADS='1'
$env:OMP_NUM_THREADS='1'
.venv\Scripts\python.exe -m scripts.benchmark_aire --dataset-dir 'C:\path\to\the\three\workbooks' --out benchmark_results
```

All 19 backend tests and 4 frontend unit tests passed. Backend statement coverage was 89%. ESLint, the production build, and a local browser smoke check passed. See [test results](reports/test_results.md), [technical audit](reports/technical_audit.md), [improvement summary](reports/improvement_summary.md) and [resume evidence](reports/resume_evidence.md).

## Known limitations

- Forecast metrics apply to the aggregate target. Product/monthly previews and SKU demand allocation use historical heuristics. Forecasts do not correct for missing sales extracts, stockout-censored demand, returns or unobserved price and promotion effects.
- Replenishment uses units per day, recorded supplier lead times, a two-day safety buffer and current stock as a proxy for inventory position. The cost simulator uses assumed costs and does not establish realized savings or profit. Customer segments are descriptive and do not establish churn, lifetime value or campaign lift.
- The chronological holdout is one terminal period per file. Genuine uncertainty intervals and a prospective business trial are future work. Short histories return a naive point forecast with evaluation unavailable.
- Hosted Supabase RLS, live OAuth and the Docker image require deployment verification. The local API benchmark used one request at a time and a test auth dependency. Model cache coordination is process-local, with atomic writes across processes and no automatic eviction.

