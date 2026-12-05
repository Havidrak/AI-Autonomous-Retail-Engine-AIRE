from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

from backend import forecast_model


class ModelCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.frame = pd.DataFrame(
            {
                "date": pd.date_range("2026-01-01", periods=4, freq="D"),
                "target": [10.0, 12.0, 11.0, 14.0],
                "revenue": [20.0, 24.0, 22.0, 28.0],
                "units": [10.0, 12.0, 11.0, 14.0],
                "unit_price": [2.0, 2.0, 2.0, 2.0],
            }
        )
        self.frame.attrs["target_metric"] = "quantity"
        self.column_map = forecast_model.ColumnMap(date="date", quantity="units")
        self.bundle = {
            "method": "test",
            "order": [1, 0, 0],
            "seasonal_order": [0, 0, 0, 0],
            "target_metric": "quantity",
        }

    def test_reuses_saved_model_for_unchanged_sales_data(self) -> None:
        with tempfile.TemporaryDirectory() as cache_directory:
            with (
                patch.object(forecast_model, "MODEL_CACHE_DIR", Path(cache_directory)),
                patch.object(
                    forecast_model,
                    "train_model",
                    return_value=self.bundle,
                ) as train,
            ):
                first_bundle, first_cache = forecast_model.load_or_train_model(
                    self.frame, self.column_map
                )
                second_bundle, second_cache = forecast_model.load_or_train_model(
                    self.frame, self.column_map
                )

        self.assertEqual(first_bundle, self.bundle)
        self.assertEqual(second_bundle, self.bundle)
        self.assertEqual(first_cache["status"], "trained")
        self.assertEqual(second_cache["status"], "reused")
        self.assertEqual(train.call_count, 1)

    def test_changed_sales_data_trains_a_new_model(self) -> None:
        changed_frame = self.frame.copy()
        changed_frame.attrs.update(self.frame.attrs)
        changed_frame.loc[0, "target"] = 99.0

        with tempfile.TemporaryDirectory() as cache_directory:
            with (
                patch.object(forecast_model, "MODEL_CACHE_DIR", Path(cache_directory)),
                patch.object(
                    forecast_model,
                    "train_model",
                    return_value=self.bundle,
                ) as train,
            ):
                _, first_cache = forecast_model.load_or_train_model(self.frame, self.column_map)
                _, changed_cache = forecast_model.load_or_train_model(
                    changed_frame, self.column_map
                )

        self.assertEqual(first_cache["status"], "trained")
        self.assertEqual(changed_cache["status"], "trained")
        self.assertNotEqual(first_cache["fingerprint"], changed_cache["fingerprint"])
        self.assertEqual(train.call_count, 2)

    def test_real_fitted_model_artifact_can_be_reloaded(self) -> None:
        dates = pd.date_range("2026-01-01", periods=35, freq="D")
        real_frame = pd.DataFrame(
            {
                "date": dates,
                "target": [20.0 + (index % 7) * 2 for index in range(len(dates))],
                "revenue": [40.0 + (index % 7) * 4 for index in range(len(dates))],
                "units": [20.0 + (index % 7) * 2 for index in range(len(dates))],
                "unit_price": [2.0] * len(dates),
            }
        )
        real_frame.attrs["target_metric"] = "quantity"

        with tempfile.TemporaryDirectory() as cache_directory:
            with patch.object(
                forecast_model, "MODEL_CACHE_DIR", Path(cache_directory)
            ):
                first_bundle, first_cache = forecast_model.load_or_train_model(
                    real_frame, self.column_map
                )
                second_bundle, second_cache = forecast_model.load_or_train_model(
                    real_frame, self.column_map
                )

        self.assertEqual(second_bundle["forecast"], first_bundle["forecast"])
        self.assertEqual(second_bundle["method"], first_bundle["method"])
        self.assertEqual(first_cache["status"], "trained")
        self.assertEqual(second_cache["status"], "reused")

    def test_analysis_response_reports_cache_status_and_is_json_serializable(self) -> None:
        rows = [
            {
                "Date": date.strftime("%Y-%m-%d"),
                "Product": "Coffee",
                "Quantity": 20 + (index % 7) * 2,
                "Revenue": 40 + (index % 7) * 4,
            }
            for index, date in enumerate(pd.date_range("2026-01-01", periods=35, freq="D"))
        ]
        payload = {
            "fileName": "sales.csv",
            "columns": ["Date", "Product", "Quantity", "Revenue"],
            "rows": rows,
        }

        with tempfile.TemporaryDirectory() as cache_directory:
            with patch.object(
                forecast_model, "MODEL_CACHE_DIR", Path(cache_directory)
            ):
                first_result = forecast_model.analyze_sales_dataset(payload)
                second_result = forecast_model.analyze_sales_dataset(payload)

        json.dumps(first_result)
        json.dumps(second_result)
        self.assertEqual(first_result["modelInfo"]["modelCache"]["status"], "trained")
        self.assertEqual(second_result["modelInfo"]["modelCache"]["status"], "reused")


if __name__ == "__main__":
    unittest.main()
