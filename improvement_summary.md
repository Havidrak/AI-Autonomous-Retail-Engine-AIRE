# Improvement summary

The original AIRE source is preserved on `academic-submission` at `8c72d77`. This audit is on `improvements/technical-audit` inside the AIRE folder. No remote repository was created and nothing was deployed.

- Forecasting now separates validation, final holdout and production refit. Six methods were benchmarked independently across each provided workbook. The frontend reports observed errors or unavailable and shows real holdout series.
- The FastAPI endpoint validates shape and body size, scopes forecasts by Supabase account and stores safe JSON results atomically. The worksheet import has input limits, an Excel worker and a patched SheetJS version.
- Inventory planning uses lead-time demand, a stated safety buffer and annual EOQ inputs. The simulator exposes annual cost assumptions instead of profit claims. Customer intelligence reports evaluated RFM clusters and describes inactivity as a rule.
- Removed unused duplicate frontend code and the unused Python dotenv dependency. Updated documentation and saved synthetic UI captures beside workbook-derived charts.
- The provided workbook benchmark processed all 27,500 records. The synthetic endpoint benchmark completed four sizes through 100,000 rows. The largest case measured 10.39 s cold, 5.26 s median warm and 317.85 MiB process peak memory. These were single-user in-process measurements.

See [technical audit](technical_audit.md), [model evaluation](model_evaluation.csv), [performance benchmark](performance_benchmark.csv), [test results](test_results.md) and [resume evidence](resume_evidence.md).
