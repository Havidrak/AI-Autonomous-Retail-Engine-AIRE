"""Production forecasting and chronological evaluation for daily demand."""

from __future__ import annotations

import logging
from time import perf_counter
from typing import Callable
from warnings import catch_warnings, simplefilter

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from statsmodels.tools.sm_exceptions import ConvergenceWarning
from statsmodels.tsa.holtwinters import ExponentialSmoothing
from statsmodels.tsa.statespace.sarimax import SARIMAX

LOGGER = logging.getLogger(__name__)
WEEK = 7
MIN_TRAIN = 28
Forecast = Callable[[int], np.ndarray]


def error_metrics(actual: np.ndarray, predicted: np.ndarray) -> dict:
    error = predicted - actual
    absolute_error = np.abs(error)
    nonzero = actual != 0
    denominators = np.abs(actual) + np.abs(predicted)
    symmetric = np.divide(2 * absolute_error, denominators, out=np.zeros_like(error), where=denominators != 0)
    volume = np.abs(actual).sum()
    return {
        "rmse": float(np.sqrt(np.mean(error ** 2))),
        "mae": float(absolute_error.mean()),
        "mape": float(100 * np.mean(absolute_error[nonzero] / np.abs(actual[nonzero]))) if nonzero.any() else None,
        "smape": float(100 * symmetric.mean()),
        "wape": float(100 * absolute_error.sum() / volume) if volume else None,
        "bias": float(error.mean()),
        "mape_observations": int(nonzero.sum()),
    }


def fit_forecaster(name: str, history: np.ndarray) -> Forecast:
    if name == "Naive":
        return lambda steps: np.repeat(history[-1], steps)
    if name == "Seasonal naive":
        return lambda steps: np.resize(history[-WEEK:], steps)
    if name == "Random Forest":
        # Each training row uses only preceding observations. At inference the
        # predicted value feeds the next step, matching production backtesting.
        features = np.lib.stride_tricks.sliding_window_view(history, WEEK + 1)
        forest = RandomForestRegressor(n_estimators=60, min_samples_leaf=3, random_state=42, n_jobs=1)
        forest.fit(features[:, :-1], features[:, -1])

        def recursive(steps: int) -> np.ndarray:
            window = history[-WEEK:].copy()
            predictions = []
            for _ in range(steps):
                value = float(forest.predict(window.reshape(1, -1))[0])
                predictions.append(value)
                window = np.append(window[1:], value)
            return np.asarray(predictions)

        return recursive

    with catch_warnings():
        simplefilter("error", ConvergenceWarning)
        if name == "Trend smoothing":
            fitted = ExponentialSmoothing(history, trend="add", damped_trend=True).fit()
        elif name in ("ARIMA", "SARIMAX"):
            seasonal = (1, 0, 0, WEEK) if name == "SARIMAX" else (0, 0, 0, 0)
            fitted = SARIMAX(history, order=(1, 1, 1), seasonal_order=seasonal).fit(disp=False, maxiter=80)
        else:
            raise ValueError(f"Unknown candidate {name}")
    return fitted.forecast


def predict(forecaster: Forecast, steps: int) -> np.ndarray:
    forecast = np.maximum(0, np.asarray(forecaster(steps), dtype=float))
    if forecast.shape != (steps,) or not np.isfinite(forecast).all():
        raise ValueError("Forecast contains invalid values")
    return forecast


MODELS = ("Naive", "Seasonal naive", "ARIMA", "SARIMAX", "Random Forest", "Trend smoothing")
MODEL_ERRORS = (ValueError, ArithmeticError, RuntimeError, np.linalg.LinAlgError, ConvergenceWarning)


def score_candidate(name: str, values: np.ndarray, origins: list[int], steps: int) -> tuple[np.ndarray, dict]:
    forecasts = []
    training = inference = 0.0
    for origin in origins:
        clock = perf_counter()
        forecaster = fit_forecaster(name, values[:origin])
        training += perf_counter() - clock
        clock = perf_counter()
        forecasts.append(predict(forecaster, steps))
        inference += perf_counter() - clock
    actual = np.concatenate([values[origin:origin + steps] for origin in origins])
    predictions = np.concatenate(forecasts)
    return predictions, {
        **error_metrics(actual, predictions),
        "observations": len(actual),
        "training_ms": training * 1000,
        "inference_ms": inference * 1000,
    }


def evaluate_and_forecast(series: pd.Series, horizon: int = 30) -> dict:
    values = series.to_numpy(dtype=float)
    steps = min(horizon, (len(values) - MIN_TRAIN) // 4)
    if steps < 1:
        return {
            "method": "Naive", "forecast": predict(fit_forecaster("Naive", values), horizon).tolist(),
            "comparison": [], "holdout": [], "evaluation_horizon": None,
            "reason": "At least 32 daily observations are required for chronological evaluation.",
        }
    test_start = len(values) - steps
    validation_origins = [test_start - steps * count for count in (3, 2, 1)]
    comparison = []
    for name in MODELS:
        candidate: dict = {"name": name, "validation": None, "test": None, "status": "ok"}
        try:
            _, candidate["validation"] = score_candidate(name, values[:test_start], validation_origins, steps)
        except MODEL_ERRORS as error:
            candidate.update(status="validation_failed", failure=type(error).__name__)
            LOGGER.info("Forecast candidate %s rejected in validation: %s", name, type(error).__name__)
        comparison.append(candidate)

    ranked = sorted((row for row in comparison if row["validation"]), key=lambda row: row["validation"]["rmse"])
    for candidate in ranked:
        try:
            clock = perf_counter()
            fitted = fit_forecaster(candidate["name"], values)
            candidate["production_training_ms"] = (perf_counter() - clock) * 1000
            clock = perf_counter()
            forecast = predict(fitted, horizon)
            candidate["production_inference_ms"] = (perf_counter() - clock) * 1000
            winner = candidate
            break
        except MODEL_ERRORS as error:
            candidate.update(status="production_fit_failed", failure=type(error).__name__)
            LOGGER.info("Forecast candidate %s failed production fit: %s", candidate["name"], type(error).__name__)

    # Test scores are computed only after selection. They never rank candidates.
    holdout = []
    for candidate in ranked:
        try:
            predictions, candidate["test"] = score_candidate(candidate["name"], values, [test_start], steps)
            if candidate is winner:
                holdout = [
                    {"date": date.strftime("%Y-%m-%d"), "actual": float(actual), "predicted": float(predicted)}
                    for date, actual, predicted in zip(series.index[test_start:], values[test_start:], predictions, strict=True)
                ]
        except MODEL_ERRORS as error:
            candidate.update(status="test_failed", failure=type(error).__name__)
    return {
        "method": winner["name"], "comparison": comparison, "holdout": holdout,
        "forecast": forecast.tolist(), "evaluation_horizon": steps,
        "reason": None if winner["test"] else "The selected model could not be scored on the holdout.",
    }
