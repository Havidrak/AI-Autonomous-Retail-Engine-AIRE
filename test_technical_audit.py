from concurrent.futures import ThreadPoolExecutor
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from backend import forecast_model, main
from backend.asgi_probe import post_json
from backend.evaluation import error_metrics, evaluate_and_forecast, fit_forecaster


class EvaluationTests(unittest.TestCase):
    def test_metrics_define_zero_actuals_and_signed_bias(self):
        metrics = error_metrics(np.array([0., 10.]), np.array([2., 8.]))
        self.assertEqual(metrics["mape_observations"], 1)
        self.assertAlmostEqual(metrics["mape"], 20)
        self.assertAlmostEqual(metrics["mae"], 2)
        self.assertAlmostEqual(metrics["rmse"], 2)
        self.assertAlmostEqual(metrics["bias"], 0)
        self.assertAlmostEqual(metrics["wape"], 40)
        self.assertAlmostEqual(metrics["smape"], (200 + 200 * 2 / 18) / 2)
        self.assertIsNone(error_metrics(np.zeros(3), np.ones(3))["wape"])

    def test_weekly_baseline_repeats_last_week_at_multi_step_horizon(self):
        history = np.arange(21)
        np.testing.assert_array_equal(fit_forecaster("Seasonal naive", history)(10), [14,15,16,17,18,19,20,14,15,16])

    def test_holdout_change_leaves_validation_scores_unchanged(self):
        dates = pd.date_range("2025-01-01", periods=60)
        values = pd.Series(np.arange(60, dtype=float) + 20, index=dates)
        changed = values.copy()
        changed.iloc[-8:] += 500
        with patch("backend.evaluation.MODELS", ("Naive", "Seasonal naive")):
            before = evaluate_and_forecast(values)
            after = evaluate_and_forecast(changed)
        self.assertEqual(before["method"], after["method"])
        self.assertEqual([row["validation"]["rmse"] for row in before["comparison"]],
                         [row["validation"]["rmse"] for row in after["comparison"]])
        self.assertEqual([point["predicted"] for point in before["holdout"]],
                         [point["predicted"] for point in after["holdout"]])
        self.assertNotEqual(before["holdout"], after["holdout"])
        self.assertEqual(before["holdout"][0]["date"], "2025-02-22")

    def test_short_history_returns_forecast_without_performance_claim(self):
        values = pd.Series([3., 2.], index=pd.date_range("2025-01-01", periods=2))
        result = evaluate_and_forecast(values)
        self.assertEqual(result["forecast"], [2.] * 30)
        self.assertEqual(result["comparison"], [])
        self.assertEqual(result["holdout"], [])


class DataTests(unittest.TestCase):
    def test_schema_priority_and_date_gaps(self):
        frame = pd.DataFrame({
            "Lead Time Days": [5, 6, 2, 1], "Current Stock": [50, 20, 15, 4],
            "Purchased Quantity": [100, 100, 100, 100], "Quantity Sold": [2, 3, 4, -1],
            "Date": ["2025-01-01", "2025-01-03", "invalid", "2025-01-03"],
            "Unit Price": [9, 9, 9, 9], "Revenue": [15, 24, 4, 6],
        })
        columns = forecast_model.detect_columns(frame.columns)
        self.assertEqual(columns.quantity, "Quantity Sold")
        self.assertEqual(columns.amount, "Revenue")
        daily = forecast_model.prepare_training_frame(frame, columns)
        self.assertEqual(daily["target"].tolist(), [2., 0., 3.])
        self.assertEqual(daily["revenue"].tolist(), [15., 0., 24.])
        self.assertEqual(daily.attrs["rows_processed"], 2)

    def test_excel_serial_dates_and_numeric_currency(self):
        dates = forecast_model.parse_dates(pd.Series([45658, "2025-01-02", "not a date"]))
        self.assertEqual(dates.iloc[0], pd.Timestamp("2025-01-01"))
        self.assertTrue(pd.isna(dates.iloc[2]))
        numbers = forecast_model.coerce_numeric(pd.Series(["RM 1,020.50", "A123", "1e3"]))
        self.assertEqual(numbers.iloc[0], 1020.5)
        self.assertTrue(pd.isna(numbers.iloc[1]))
        self.assertEqual(numbers.iloc[2], 1000)

    def test_rfm_quality_requires_customer_and_order_history(self):
        result = forecast_model.build_customer_segmentation(pd.DataFrame(), forecast_model.ColumnMap())
        self.assertEqual(result["status"], "unavailable")
        frame = pd.DataFrame([{"customer_id": f"C{customer}", "orderid": f"O{customer}-{order}",
                               "date": f"2025-01-{customer + 1:02d}", "total": float(customer + 1) * 10}
                              for customer in range(24) for order in range(1 + customer % 4)])
        result = forecast_model.build_customer_segmentation(frame, forecast_model.detect_columns(frame.columns))
        self.assertEqual(result["status"], "evaluated")
        self.assertEqual(sum(group["customers"] for group in result["segments"]), 24)
        self.assertGreater(result["silhouette"], 0)
        self.assertGreaterEqual(result["daviesBouldin"], 0)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.payload = {"rows": [{"Date": "2025-01-01", "Product": "Test", "Quantity Sold": 7}]}
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        cache = patch.object(forecast_model, "MODEL_CACHE_DIR", Path(self.directory.name))
        cache.start()
        self.addCleanup(cache.stop)
        self.addCleanup(main.app.dependency_overrides.clear)

    def test_auth_required(self):
        self.assertEqual(post_json(main.app, self.payload)[0], 401)

    def test_supabase_response_defines_workspace(self):
        env = {"VITE_SUPABASE_URL": "https://local-test.supabase.co", "VITE_SUPABASE_ANON_KEY": "test-public-key"}
        verify_response = b'{"id":"00000000-0000-0000-0000-000000000001"}'
        with patch.dict(main.os.environ, env), patch.object(main, "urlopen", return_value=io.BytesIO(verify_response)) as verify:
            status, _ = post_json(main.app, self.payload, headers=[(b"authorization", b"Bearer local-test-token")])
        self.assertEqual(status, 200)
        request = verify.call_args.args[0]
        self.assertEqual(request.full_url, "https://local-test.supabase.co/auth/v1/user")
        self.assertEqual(request.get_header("Authorization"), "Bearer local-test-token")

    def test_failed_supabase_verification_returns_503(self):
        env = {"VITE_SUPABASE_URL": "https://local-test.supabase.co", "VITE_SUPABASE_ANON_KEY": "test-public-key"}
        with patch.dict(main.os.environ, env), patch.object(main, "urlopen", side_effect=TimeoutError):
            status, _ = post_json(main.app, self.payload, headers=[(b"authorization", b"Bearer local-test-token")])
        self.assertEqual(status, 503)

    def test_api_contract_and_cache(self):
        main.app.dependency_overrides[main.get_workspace] = lambda: "unit-test-user"
        status, first = post_json(main.app, self.payload)
        self.assertEqual(status, 200)
        self.assertEqual(first["ranges"]["7d"]["series"]["metric"], "quantity")
        self.assertEqual(first["modelInfo"]["modelCache"]["status"], "trained")
        self.assertEqual(first["error"], {})
        self.assertFalse(first["summary"]["revenueAvailable"])
        self.assertEqual(post_json(main.app, self.payload)[1]["modelInfo"]["modelCache"]["status"], "reused")

    def test_invalid_schema_no_echo_and_invalid_dates(self):
        main.app.dependency_overrides[main.get_workspace] = lambda: "unit-test-user"
        status, result = post_json(main.app, {"rows": [{"Date": ["private-value"]}]})
        self.assertEqual(status, 422)
        self.assertNotIn("private-value", str(result))
        self.assertEqual(post_json(main.app, {"rows": [{"Date": "bad", "Quantity": 1}]})[0], 422)

    def test_streamed_body_limit(self):
        with patch.object(main, "MAX_BODY_BYTES", 15):
            self.assertEqual(post_json(main.app, None, chunks=[b"12345678", b"12345678"])[0], 413)

    def test_workspaces_do_not_share_cache_and_corrupt_cache_retrains(self):
        directory = Path(self.directory.name)
        first = forecast_model.analyze_sales_dataset(self.payload, workspace="alpha")
        other = forecast_model.analyze_sales_dataset(self.payload, workspace="beta")
        self.assertNotEqual(first["modelInfo"]["modelCache"]["fingerprint"], other["modelInfo"]["modelCache"]["fingerprint"])
        for artifact in directory.glob("*.json"):
            artifact.write_text("invalid json", encoding="utf-8")
        rebuilt = forecast_model.analyze_sales_dataset(self.payload, workspace="alpha")
        self.assertEqual(rebuilt["modelInfo"]["modelCache"]["status"], "trained")

    def test_parallel_requests_share_one_training_call(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda _: forecast_model.analyze_sales_dataset(self.payload, workspace="alpha"), range(3)))
        states = sorted(result["modelInfo"]["modelCache"]["status"] for result in results)
        self.assertEqual(states, ["reused", "reused", "trained"])


if __name__ == "__main__":
    unittest.main()
