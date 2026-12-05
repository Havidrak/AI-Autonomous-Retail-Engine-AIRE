"""Produce reproducible dataset, forecast and endpoint benchmark evidence."""

from __future__ import annotations

import argparse
import csv
import ctypes
from html import escape
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

import numpy as np
import pandas as pd

from backend import forecast_model
from backend.asgi_probe import post_json
from backend.main import app, get_workspace

FILES = {
    "Hardware_Store_Sales_10000_Rows.xlsx": "Sales Data",
    "Retail_Sales_10000_Rows.xlsx": "Sales Data",
    "cleaned_sales_data.xlsx": "Sheet1",
}
SCALES = (1000, 10000, 50000, 100000)


def write_csv(path, rows):
    fields = list(dict.fromkeys(field for row in rows for field in row))
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fields)
        writer.writeheader()
        writer.writerows(rows)


def peak_rss_mib():
    if sys.platform == "win32":
        class MemoryCounters(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong)] + [
                (name, ctypes.c_size_t) for name in ("PeakWorkingSetSize", "WorkingSetSize",
                 "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                 "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]

        memory = MemoryCounters()
        memory.cb = ctypes.sizeof(memory)
        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        get_memory = ctypes.windll.psapi.GetProcessMemoryInfo
        get_memory.argtypes = (ctypes.c_void_p, ctypes.POINTER(MemoryCounters), ctypes.c_ulong)
        if not get_memory(kernel.GetCurrentProcess(), ctypes.byref(memory), memory.cb):
            raise OSError("GetProcessMemoryInfo failed")
        peak_bytes = memory.PeakWorkingSetSize
    else:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_bytes = peak if sys.platform == "darwin" else peak * 1024
    return peak_bytes / 1024 ** 2


def synthetic(rows):
    rng = np.random.default_rng(42)
    days = np.arange(rows) % 365
    quantity = rng.poisson(3 + days % 7)
    return pd.DataFrame({"Date": pd.Timestamp("2025-01-01") + pd.to_timedelta(days, unit="D"),
                         "Product": [f"SKU{i % 40:02d}" for i in range(rows)],
                         "Category": [f"Group{i % 8}" for i in range(rows)],
                         "Quantity Sold": quantity, "Revenue": quantity * 12})


def run_real(path):
    started = perf_counter()
    frame = pd.read_excel(path, sheet_name=FILES[path.name], engine="openpyxl")
    read_ms = (perf_counter() - started) * 1000
    columns = forecast_model.detect_columns(frame.columns)
    started = perf_counter()
    daily = forecast_model.prepare_training_frame(frame, columns)
    training = forecast_model.apply_recent_training_window(daily)
    prep_ms = (perf_counter() - started) * 1000
    started = perf_counter()
    bundle = forecast_model.train_model(training, columns)
    evaluation_ms = (perf_counter() - started) * 1000
    segmentation = forecast_model.build_customer_segmentation(frame, columns)
    evaluation = bundle["evaluation"]
    models = []
    for candidate in evaluation["comparison"]:
        for phase in ("validation", "test"):
            models.append({
                "dataset": path.name, "target": bundle["target_metric"],
                "model": candidate["name"], "selected": candidate["name"] == bundle["method"],
                "split": phase, "evaluation_horizon": evaluation["evaluation_horizon"],
                "status": "ok" if candidate[phase] else candidate["status"],
                "failure": candidate.get("failure") if not candidate[phase] else None,
                **(candidate[phase] or {}),
            })
    chosen = next((row for row in evaluation["comparison"] if row["name"] == bundle["method"]), {})
    return {"performance": {
        "case": path.name, "kind": "provided_workbook", "status": "ok",
        "rows_input": len(frame), "rows_processed": daily.attrs["rows_processed"],
        "feature_columns": len(frame.columns), "products": frame[columns.product].nunique() if columns.product else None,
        "missing_cells": int(frame.isna().sum().sum()), "exact_duplicate_rows": int(frame.duplicated().sum()),
        "date_start": daily["date"].min().date().isoformat(), "date_end": daily["date"].max().date().isoformat(),
        "daily_points": len(daily), "training_daily_points": len(training), "input_sheet": FILES[path.name],
        "xlsx_read_ms": read_ms, "preprocess_ms": prep_ms, "evaluation_and_refit_ms": evaluation_ms,
        "production_training_ms": chosen.get("production_training_ms"), "production_inference_ms": chosen.get("production_inference_ms"),
        "process_peak_rss_mib": peak_rss_mib(), "selected_model": bundle["method"],
        "customer_status": segmentation["status"], "customers": segmentation.get("customers"),
        "silhouette": segmentation.get("silhouette"), "davies_bouldin": segmentation.get("daviesBouldin"),
    }, "models": models, "holdout": evaluation["holdout"]}


def run_scale(rows):
    frame = synthetic(rows)
    columns = forecast_model.detect_columns(frame.columns)
    started = perf_counter()
    daily = forecast_model.prepare_training_frame(frame, columns)
    prep_ms = (perf_counter() - started) * 1000
    frame["Date"] = frame["Date"].dt.strftime("%Y-%m-%d")
    payload = {"fileName": "synthetic.csv", "rows": frame.to_dict("records")}
    with TemporaryDirectory() as directory, patch.object(forecast_model, "MODEL_CACHE_DIR", Path(directory)):
        app.dependency_overrides[get_workspace] = lambda: "local-synthetic-benchmark"
        timings = []
        responses = []
        try:
            for _ in range(4):
                started = perf_counter()
                status, result = post_json(app, payload)
                timings.append((perf_counter() - started) * 1000)
                if status != 200:
                    raise RuntimeError(f"Endpoint returned HTTP {status}")
                responses.append(result)
        finally:
            app.dependency_overrides.clear()
    chosen = next(row for row in responses[0]["comparisonRows"] if row["name"] == responses[0]["modelInfo"]["method"])
    warm_ms = float(np.median(timings[1:]))
    return {"performance": {
        "case": f"synthetic_{rows}", "kind": "synthetic_api_asgi", "status": "ok",
        "rows_input": rows, "rows_processed": daily.attrs["rows_processed"], "feature_columns": len(frame.columns),
        "products": frame["Product"].nunique(), "missing_cells": 0, "exact_duplicate_rows": int(frame.duplicated().sum()),
        "daily_points": len(daily), "preprocess_ms": prep_ms, "api_cold_ms": timings[0],
        "api_warm_median_ms": warm_ms, "api_warm_n": 3, "warm_rows_per_second": rows * 1000 / warm_ms,
        "production_training_ms": chosen.get("production_training_ms"), "production_inference_ms": chosen.get("production_inference_ms"),
        "process_peak_rss_mib": peak_rss_mib(),
        "cache_states": "/".join(result["modelInfo"]["modelCache"]["status"] for result in responses),
        "selected_model": responses[0]["modelInfo"]["method"],
    }}


def write_chart(path, points, title):
    if not points:
        return
    maximum = max(max(point["actual"], point["predicted"]) for point in points) or 1
    limit = maximum * 1.1
    lines = []
    for field, color in (("actual", "#0e7490"), ("predicted", "#a13b00")):
        coordinates = " ".join(f"{60 + 675 * i / max(len(points) - 1, 1):.1f},{290 - 220 * point[field] / limit:.1f}"
                               for i, point in enumerate(points))
        lines.append(f'<polyline points="{coordinates}" fill="none" stroke="{color}" stroke-width="3"/>')
    grid = "".join(f'<path d="M60 {290 - i * 55}H735" stroke="#dbe4eb"/><text x="53" y="{294 - i * 55}" text-anchor="end">{i * limit / 4:.0f}</text>' for i in range(5))
    path.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 780 360" role="img" aria-label="{escape(title)}">'
        '<rect width="780" height="360" fill="#f8fafc"/>'
        '<g font-family="sans-serif" font-size="13" fill="#24364b">'
        f'<text x="60" y="30" font-size="19" font-weight="bold">{escape(title)}</text>'
        '<text x="60" y="53">Daily demand, units</text><text x="542" y="53" fill="#0e7490">Actual</text>'
        '<text x="615" y="53" fill="#a13b00">Predicted</text>'
        f'{grid}{"".join(lines)}<text x="60" y="318">{points[0]["date"]}</text>'
        f'<text x="735" y="318" text-anchor="end">{points[-1]["date"]}</text></g></svg>',
        encoding="utf-8",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=Path("reports"))
    parser.add_argument("--case", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.case:
        result = run_scale(int(args.case)) if args.case.isdigit() else run_real(args.dataset_dir / args.case)
        print(json.dumps(result, allow_nan=False))
        return
    args.out.mkdir(parents=True, exist_ok=True)
    performance, models, holdout = [], [], []
    for case in (*FILES, *map(str, SCALES)):
        command = [sys.executable, "-m", "scripts.benchmark_aire", "--dataset-dir", str(args.dataset_dir), "--case", case]
        try:
            process = subprocess.run(command, capture_output=True, text=True, check=True, timeout=240)
            result = json.loads(process.stdout)
            performance.append(result["performance"])
            models.extend(result.get("models", []))
            if result.get("holdout"):
                chosen = result["performance"]["selected_model"]
                holdout.extend({"dataset": case, "model": chosen, **point} for point in result["holdout"])
                write_chart(args.out / f"{Path(case).stem}_holdout.svg", result["holdout"],
                            f"{Path(case).stem.replace('_', ' ')} | {chosen}")
            print(f"{case}: ok", flush=True)
        except (subprocess.SubprocessError, ValueError) as error:
            tail = (getattr(error, "stderr", None) or "").splitlines()
            performance.append({"case": case, "kind": "synthetic_api_asgi" if case.isdigit() else "provided_workbook",
                                "status": "failed", "failure": str(tail[-1] if tail else type(error).__name__)[:250]})
            print(f"{case}: failed ({performance[-1]['failure']})", flush=True)
    write_csv(args.out / "performance_benchmark.csv", performance)
    write_csv(args.out / "model_evaluation.csv", models)
    write_csv(args.out / "holdout_predictions.csv", holdout)
    sys.exit(any(row["status"] != "ok" for row in performance))


if __name__ == "__main__":
    main()
