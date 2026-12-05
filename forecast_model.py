from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import re
import tempfile
from threading import Lock
from typing import Any

import numpy as np
import pandas as pd

from .evaluation import evaluate_and_forecast
from .customer_analytics import segment_customers

LOGGER = logging.getLogger(__name__)
CACHE_LOCKS = [Lock() for _ in range(32)]

RECENT_TRAINING_DAYS = 365
MIN_RECOMMENDED_TRAINING_DAYS = 90
MIN_TRAINING_DAYS_FOR_WINDOW = MIN_RECOMMENDED_TRAINING_DAYS
MODEL_CACHE_VERSION = 3
MODEL_CACHE_DIR = Path(
    os.environ.get("AIRE_MODEL_CACHE_DIR", Path(__file__).resolve().parent / "model_cache")
)


@dataclass
class ColumnMap:
    date: str | None = None
    product: str | None = None
    product_id: str | None = None
    category: str | None = None
    amount: str | None = None
    quantity: str | None = None
    stock: str | None = None
    customer_id: str | None = None
    promotion: str | None = None
    holiday: str | None = None
    weather: str | None = None
    lead_time: str | None = None
    price: str | None = None
    order_id: str | None = None


def analyze_sales_dataset(payload: dict[str, Any], *, workspace: str = "") -> dict[str, Any]:
    dataset = payload.get("dataset") if isinstance(payload.get("dataset"), dict) else payload
    rows = dataset.get("rows") or []
    file_name = dataset.get("fileName") or "uploaded dataset"

    frame = pd.DataFrame(rows).copy()
    if frame.empty:
        raise ValueError("No sales records were supplied.")

    frame.columns = [str(column).strip() for column in frame.columns]
    if frame.columns.duplicated().any():
        raise ValueError("Sales column names must be unique.")
    column_map = detect_columns(frame.columns)
    prepared = prepare_training_frame(frame, column_map)

    if prepared.empty or prepared["target"].sum() <= 0:
        raise ValueError("Include valid dates and non-negative sales with a positive total.")

    training_frame = apply_recent_training_window(prepared)
    if training_frame.empty or training_frame["target"].sum() <= 0:
        training_frame = prepared

    model_bundle, model_cache = load_or_train_model(training_frame, column_map, horizon=30, workspace=workspace)
    categories = build_categories(frame, column_map)
    products = build_products(frame, column_map)
    summary = build_summary(model_bundle, products)
    error = build_error_metrics(model_bundle)
    seasonality = build_seasonality(training_frame)
    segmentation = build_customer_segmentation(frame, column_map)

    lead_category = categories[0]["label"] if categories else "your top category"
    lead_product = products["by_revenue"][0]["label"] if products["by_revenue"] else "your top product"

    model_method = model_bundle["method"]

    return {
        "sourceLabel": (
            f"Forecast uses {file_name} and the {model_method} method. {model_cache['label']}"
        ),
        "categories": categories,
        "categoryDetails": {item["label"]: item for item in categories},
        "productsByRevenue": products["by_revenue"],
        "productsByUnits": products["by_units"],
        "productDetails": products["details"],
        "ranges": {
            "7d": {"series": build_chart_series(model_bundle, 7)},
            "30d": {"series": build_chart_series(model_bundle, 30)},
        },
        "summary": summary,
        "error": error,
        "stockRisks": [],
        "reorder": {"priority": "Rule-based", "title": "Review inventory planning",
                    "reason": "Replenishment requires product-level demand, stock and lead time."},
        "seasonality": seasonality,
        "businessExplanation": (
            f"{lead_category} and {lead_product} lead the historical sales breakdown. "
            "Model selection uses chronological validation on aggregate daily sales."
        ),
        "businessDrivers": [],
        "comparisonRows": model_bundle["evaluation"]["comparison"],
        "evaluation": {
            "holdout": model_bundle["evaluation"]["holdout"],
            "horizon": model_bundle["evaluation"]["evaluation_horizon"],
            "reason": model_bundle["evaluation"]["reason"],
        },
        "customerSegmentation": segmentation,
        "modelInfo": {
            "method": model_method,
            "fallbackReason": model_bundle["evaluation"]["reason"],
            "order": list(model_bundle["order"]),
            "seasonalOrder": list(model_bundle["seasonal_order"]),
            "targetMetric": model_bundle["target_metric"],
            "trainingWindow": model_bundle.get("training_window", {}),
            "modelCache": model_cache,
        },
    }


def build_customer_segmentation(frame: pd.DataFrame, columns: ColumnMap) -> dict:
    if not (columns.customer_id and columns.date and columns.order_id and (columns.amount or columns.price)):
        return {"status": "unavailable", "reason": "Customer, order, date and revenue fields are required."}
    return segment_customers(frame[columns.customer_id], parse_dates(frame[columns.date]),
                             frame[columns.order_id], build_value_frame(frame, columns)["value"])


def load_or_train_model(
    frame: pd.DataFrame,
    column_map: ColumnMap,
    horizon: int = 30,
    *,
    workspace: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Reuse a local model artifact when the prepared sales data has not changed."""
    fingerprint = build_model_fingerprint(frame, column_map, horizon)
    if workspace:
        fingerprint = sha256(f"{workspace}:{fingerprint}".encode()).hexdigest()
    with CACHE_LOCKS[int(fingerprint[:8], 16) % len(CACHE_LOCKS)]:
        return read_or_train_model(frame, column_map, horizon, fingerprint)


def read_or_train_model(frame, column_map, horizon, fingerprint):
    cache_path = MODEL_CACHE_DIR / f"{fingerprint}.json"
    cache_error: str | None = None
    try:
        with cache_path.open(encoding="utf-8") as cache_file:
            artifact = json.load(cache_file)
        if (
            isinstance(artifact, dict)
            and artifact.get("version") == MODEL_CACHE_VERSION
            and artifact.get("fingerprint") == fingerprint
            and isinstance(artifact.get("modelBundle"), dict)
        ):
            return artifact["modelBundle"], build_model_cache_info(
                status="reused", fingerprint=fingerprint, created_at=artifact.get("createdAt"),
            )
        cache_error = "Saved model format was invalid."
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError, ValueError) as error:
        LOGGER.warning("Unable to read forecast cache: %s", type(error).__name__)
        cache_error = "Saved model could not be loaded."

    model_bundle = train_model(frame, column_map, horizon=horizon)
    created_at = datetime.now().astimezone().isoformat(timespec="seconds")
    artifact = {
        "version": MODEL_CACHE_VERSION,
        "fingerprint": fingerprint,
        "createdAt": created_at,
        "modelBundle": model_bundle,
    }

    temporary_path: Path | None = None
    try:
        MODEL_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=MODEL_CACHE_DIR,
            prefix=f".{fingerprint}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            json.dump(artifact, temporary_file, allow_nan=False)
        os.replace(temporary_path, cache_path)
        return model_bundle, build_model_cache_info(
            status="trained",
            fingerprint=fingerprint,
            created_at=created_at,
            warning=cache_error,
        )
    except (OSError, ValueError, TypeError) as error:
        LOGGER.warning("Unable to write forecast cache: %s", type(error).__name__)
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                LOGGER.warning("Unable to remove temporary forecast cache file")
        warning = "Model was trained but could not be saved."
        if cache_error:
            warning = f"{cache_error} {warning}"
        return model_bundle, build_model_cache_info(
            status="trained_not_saved",
            fingerprint=fingerprint,
            created_at=created_at,
            warning=warning,
        )


def build_model_fingerprint(frame: pd.DataFrame, column_map: ColumnMap, horizon: int) -> str:
    normalized = frame.reset_index(drop=True).copy()
    digest = sha256()
    configuration = {
        "version": MODEL_CACHE_VERSION,
        "horizon": horizon,
        "targetMetric": frame.attrs.get("target_metric", "quantity"),
        "columns": [str(column) for column in normalized.columns],
        "columnMap": asdict(column_map),
    }
    digest.update(json.dumps(configuration, sort_keys=True).encode("utf-8"))
    digest.update(pd.util.hash_pandas_object(normalized, index=True).values.tobytes())
    return digest.hexdigest()


def build_model_cache_info(
    status: str,
    fingerprint: str,
    created_at: str | None,
    warning: str | None = None,
) -> dict[str, Any]:
    labels = {
        "reused": "A saved model was reused because the sales data is unchanged.",
        "trained": "A new model was trained and saved for reuse.",
        "trained_not_saved": "A new model was trained, but it could not be saved for reuse.",
    }
    result: dict[str, Any] = {
        "status": status,
        "label": labels[status],
        "fingerprint": fingerprint[:12],
        "createdAt": created_at,
    }
    if warning:
        result["warning"] = warning
    return result


def detect_columns(columns: list[str]) -> ColumnMap:
    aliases = {
        "date": ("date", "salesdate", "orderdate", "transactiondate", "invoicedate", "timestamp", "datetime"),
        "product": ("product", "productname", "item", "itemname", "sku"),
        "product_id": ("productid", "skuid", "itemid"),
        "category": ("category", "productcategory", "department", "group"),
        "amount": ("revenue", "salesamount", "total", "totalamount", "totalprice", "netsales", "amount", "sales"),
        "quantity": ("quantitysold", "quantity", "qty", "unitssold", "salesquantity", "units", "volume"),
        "stock": ("currentstock", "stockonhand", "onhand", "stock", "inventory"),
        "customer_id": ("customerid", "clientid", "buyerid"),
        "promotion": ("promotion", "promo", "discount"),
        "holiday": ("holiday",),
        "weather": ("weather", "temperature"),
        "lead_time": ("leadtimedays", "leadtime"),
        "price": ("unitprice", "price", "sellingprice"),
        "order_id": ("transactionid", "orderid", "invoiceno", "invoiceid"),
    }
    normalized = {re.sub(r"[^a-z0-9]", "", column.lower()): column for column in columns}
    return ColumnMap(**{
        field: next((normalized[key] for key in names if key in normalized), None)
        for field, names in aliases.items()
    })


def parse_dates(series: pd.Series) -> pd.Series:
    numbers = pd.to_numeric(series, errors="coerce") if not pd.api.types.is_datetime64_any_dtype(series) else None
    if numbers is None:
        dates = pd.to_datetime(series, errors="coerce", utc=True)
    else:
        dates = pd.to_datetime(series.where(numbers.isna()), format="mixed", errors="coerce", utc=True)
        serials = numbers.between(10000, 100000)
        dates.loc[serials] = pd.to_datetime(numbers[serials], unit="D", origin="1899-12-30", utc=True)
    return dates.dt.tz_convert(None).dt.normalize()


def prepare_training_frame(frame: pd.DataFrame, column_map: ColumnMap) -> pd.DataFrame:
    if not column_map.date or not (column_map.quantity or column_map.amount):
        return pd.DataFrame()
    dates = parse_dates(frame[column_map.date])
    values = build_value_frame(frame, column_map)
    target_metric = "quantity" if column_map.quantity else "revenue"
    target = values["units" if column_map.quantity else "value"]
    valid = dates.notna() & target.notna() & target.ge(0)
    if not valid.any():
        return pd.DataFrame()
    daily = pd.DataFrame({
        "date": dates[valid], "target": target[valid],
        "revenue": values.loc[valid, "value"], "units": values.loc[valid, "units"],
    }).groupby("date").sum(min_count=1)
    # Missing transaction days represent zero recorded demand within the observed span.
    # Bound calendar expansion to protect the service from malformed dates.
    if (daily.index[-1] - daily.index[0]).days > 36525:
        raise ValueError("Sales date span exceeds 100 years.")
    daily = daily.asfreq("D", fill_value=0).reset_index()
    daily["unit_price"] = daily["revenue"].div(daily["units"].where(daily["units"] > 0))
    daily.attrs.update(target_metric=target_metric, source_daily_points=len(daily),
                       rows_processed=int(valid.sum()), revenue_available=bool(column_map.amount or column_map.price))
    return daily


def apply_recent_training_window(grouped: pd.DataFrame) -> pd.DataFrame:
    if grouped.empty or "date" not in grouped.columns:
        return grouped

    dated = grouped.copy()
    dated["date"] = pd.to_datetime(dated["date"], errors="coerce")
    dated = dated[dated["date"].notna()].sort_values("date").reset_index(drop=True)
    source_daily_points = int(grouped.attrs.get("source_daily_points", len(dated)))

    if len(dated) <= RECENT_TRAINING_DAYS:
        windowed = dated
        mode = "full history"
    else:
        latest_date = dated["date"].max()
        cutoff = latest_date - pd.Timedelta(days=RECENT_TRAINING_DAYS - 1)
        windowed = dated[dated["date"] >= cutoff].copy()
        if len(windowed) < MIN_TRAINING_DAYS_FOR_WINDOW:
            windowed = dated.tail(MIN_TRAINING_DAYS_FOR_WINDOW).copy()
        mode = "recent window"

    windowed = windowed.reset_index(drop=True)
    windowed.attrs.update(grouped.attrs)
    windowed.attrs["source_daily_points"] = source_daily_points
    windowed.attrs["training_daily_points"] = len(windowed)
    windowed.attrs["training_window_mode"] = mode
    if not windowed.empty:
        windowed.attrs["training_start"] = windowed["date"].min().strftime("%Y-%m-%d")
        windowed.attrs["training_end"] = windowed["date"].max().strftime("%Y-%m-%d")
    return windowed


def build_training_window_metadata(frame: pd.DataFrame) -> dict[str, Any]:
    return {
        "mode": frame.attrs.get("training_window_mode", "full history"),
        "sourceDailyPoints": int(frame.attrs.get("source_daily_points", len(frame))),
        "trainingDailyPoints": int(frame.attrs.get("training_daily_points", len(frame))),
        "recentTrainingDays": RECENT_TRAINING_DAYS,
        "minimumRecommendedDays": MIN_RECOMMENDED_TRAINING_DAYS,
        "start": frame.attrs.get("training_start"),
        "end": frame.attrs.get("training_end"),
    }


def coerce_numeric(series: pd.Series) -> pd.Series:
    cleaned = series.astype("string").str.strip().str.replace(r"^(?:RM|[$€£])\s*", "", regex=True)
    numeric = pd.to_numeric(cleaned.str.replace(",", "", regex=False), errors="coerce")
    return numeric.replace([np.inf, -np.inf], np.nan).astype(float)


def train_model(frame: pd.DataFrame, column_map: ColumnMap, horizon: int = 30) -> dict[str, Any]:
    target = frame.set_index("date")["target"]
    result = evaluate_and_forecast(target, horizon)
    forecast = np.asarray(result["forecast"])
    metric = frame.attrs.get("target_metric", "quantity")
    price_frame = frame.tail(30).dropna(subset=["revenue"])
    price = float(price_frame["revenue"].sum() / price_frame["units"].sum()) if (
        metric == "quantity" and frame.attrs.get("revenue_available", True) and price_frame["units"].sum() > 0
    ) else None
    if metric == "revenue":
        revenue = forecast
        units = None
    else:
        revenue = forecast * price if price is not None else None
        units = forecast
    future_dates = pd.date_range(target.index[-1] + pd.Timedelta(days=1), periods=horizon)
    summary = {"revenueAvailable": revenue is not None, "unitsAvailable": units is not None}
    for days in (7, 30):
        total = float(revenue[:days].sum()) if revenue is not None else 0.0
        summary.update({
            f"next{days}": total, f"next{days}DailyAverage": total / days,
            f"next{days}Label": format_currency(total) if revenue is not None else "Unavailable",
            f"next{days}_units": float(units[:days].sum()) if units is not None else 0.0,
        })
    method = result["method"]
    return {
        "method": method, "evaluation": result,
        "order": [1, 1, 1] if method in ("ARIMA", "SARIMAX") else [],
        "seasonal_order": [1, 0, 0, 7] if method == "SARIMAX" else [],
        "target_metric": metric, "summary": summary,
        "forecast": forecast.tolist(), "revenue_forecast": revenue.tolist() if revenue is not None else None,
        "history": target.tail(30).tolist(),
        "history_revenue": frame["revenue"].tail(30).fillna(0).tolist(),
        "history_dates": [date.strftime("%Y-%m-%d") for date in target.index[-30:]],
        "future_dates": [date.strftime("%Y-%m-%d") for date in future_dates],
        "training_window": build_training_window_metadata(frame),
    }


def build_chart_series(model_bundle: dict[str, Any], days: int) -> dict[str, Any]:
    revenue = model_bundle["summary"]["revenueAvailable"]
    history = model_bundle["history_revenue" if revenue else "history"][-days:]
    predicted = model_bundle["revenue_forecast" if revenue else "forecast"][:days]
    return {
        "historical": history, "predicted": [history[-1], *predicted],
        "labels": [pd.Timestamp(value).strftime("%b %d") for value in (
            model_bundle["history_dates"][-len(history):] + model_bundle["future_dates"][:days]
        )],
        "metric": "revenue" if revenue else "quantity",
    }


def build_categories(frame: pd.DataFrame, column_map: ColumnMap) -> list[dict[str, Any]]:
    category_column = column_map.category or column_map.product or column_map.product_id
    product_column = column_map.product or column_map.product_id
    value_frame = build_value_frame(frame, column_map)
    category_labels = build_category_labels(
        frame,
        category_column if column_map.category else None,
        product_column,
    )

    grouped = value_frame.groupby(category_labels)

    total_value = float(value_frame["value"].sum()) if len(value_frame) else 1.0
    recent_totals = build_recent_period_totals(
        value_frame,
        frame,
        category_column,
        product_column,
        category_labels,
    )

    categories: list[dict[str, Any]] = []
    for index, (label, group) in enumerate(grouped):
        label = str(label).strip() or "Unassigned"
        category_total = float(group["value"].sum())
        category_units = float(group["units"].sum())
        category_share = round((category_total / total_value) * 100) if total_value else 0
        recent_growth = recent_totals.get(label, 0.0)
        if recent_growth > 0:
            growth_label = f"+{recent_growth:.1f}%"
        elif recent_growth < 0:
            growth_label = f"{recent_growth:.1f}%"
        else:
            growth_label = "Stable"

        item_details = build_category_items(group, frame, category_column, product_column, label)
        categories.append(
            {
                "label": label,
                "color": CATEGORY_COLORS[index % len(CATEGORY_COLORS)],
                "share": category_share,
                "growthLabel": growth_label,
                "totalLabel": format_currency(category_total),
                "items": item_details,
                "_totalValue": category_total,
            }
        )

    top_categories = sorted(
        categories,
        key=lambda item: item["_totalValue"],
        reverse=True,
    )[:3]
    for category in top_categories:
        category.pop("_totalValue", None)
    return top_categories


def build_category_labels(
    frame: pd.DataFrame,
    category_column: str | None,
    product_column: str | None,
) -> pd.Series:
    if category_column and category_column in frame.columns:
        source_categories = frame[category_column]
    else:
        source_categories = pd.Series([""] * len(frame), index=frame.index)

    if product_column and product_column in frame.columns:
        products = frame[product_column]
    else:
        products = pd.Series([""] * len(frame), index=frame.index)

    return pd.Series(
        [
            normalize_category_label(category, product)
            for category, product in zip(source_categories, products)
        ],
        index=frame.index,
    )


def normalize_category_label(category: Any, product: Any) -> str:
    source = "" if pd.isna(category) else str(category).strip()
    normalized = source.lower().replace("_", " ")

    placeholders = {
        "",
        "filled value",
        "filled values",
        "unknown",
        "unassigned",
        "n/a",
        "none",
        "null",
    }
    if normalized not in placeholders:
        return source
    return infer_category_from_product("" if pd.isna(product) else str(product))


@lru_cache(maxsize=2048)
def infer_category_from_product(product: str) -> str:
    text = str(product or "").strip().lower()
    category_rules = (
        ("Electronics", ("phone", "tablet", "laptop", "monitor", "computer", "camera", "speaker", "headphone")),
        ("Office Supplies", ("printer", "paper", "pen", "pencil", "notebook", "stationery", "ink", "toner", "folder")),
        ("Furniture", ("chair", "desk", "table", "cabinet", "shelf", "sofa", "stool")),
        ("Kitchen & Dining", ("mug", "cup", "plate", "bowl", "tea", "kitchen", "cutlery", "glass")),
        ("Home Decor", ("candle", "lantern", "frame", "clock", "mirror", "cushion", "decoration", "light")),
        ("Bags & Accessories", ("bag", "purse", "wallet", "umbrella", "scarf", "necklace", "bracelet")),
        ("Toys & Children", ("toy", "doll", "child", "baby", "game", "puzzle", "teddy")),
        ("Seasonal Gifts", ("christmas", "xmas", "easter", "valentine", "birthday", "gift")),
    )
    for category, keywords in category_rules:
        if any(re.search(rf"\b{re.escape(keyword)}s?\b", text) for keyword in keywords):
            return category
    return "Other"


def build_category_items(
    group: pd.DataFrame,
    frame: pd.DataFrame,
    category_column: str | None,
    product_column: str | None,
    category_label: str,
) -> list[dict[str, Any]]:
    if product_column and product_column in frame.columns:
        rows = frame.loc[group.index]
        grouped = group.groupby(rows[product_column].fillna("Unassigned").astype(str))
    else:
        grouped = group.groupby(pd.Series("Unassigned", index=group.index))

    total = float(group["value"].sum()) if len(group) else 1.0
    items: list[dict[str, Any]] = []
    ranked = grouped[["value", "units"]].sum().sort_values(["value", "units"], ascending=False).head(5)
    for label, sub_group in ranked.iterrows():
        label = str(label).strip() or "Unassigned"
        total_value = float(sub_group["value"])
        units = float(sub_group["units"])
        share = round((total_value / total) * 100) if total else 0
        items.append(
            {
                "label": label,
                "share": share,
                "barWidth": max(12, share),
                "detailValue": f"{share}% share",
                "revenueLabel": format_currency(total_value),
                "unitsLabel": f"{format_compact_count(units)} units",
            }
        )

    return sorted(items, key=lambda item: item["share"], reverse=True)[:4]


def build_products(frame: pd.DataFrame, column_map: ColumnMap) -> dict[str, Any]:
    product_column = column_map.product or column_map.product_id or column_map.category
    values = build_value_frame(frame, column_map)
    labels = (
        frame[product_column].astype("string").fillna("").str.strip().replace("", "Unassigned")
        if product_column else pd.Series("Unassigned", index=frame.index)
    )
    totals = values.groupby(labels)[["value", "units"]].sum()
    revenue_order = totals.sort_values("value", ascending=False, kind="stable").head(5).index.tolist()
    units_order = totals.sort_values("units", ascending=False, kind="stable").head(5).index.tolist()
    details = {}
    for index, label in enumerate(dict.fromkeys(revenue_order + units_order)):
        row = totals.loc[label]
        revenue, units = float(row["value"]), float(row["units"])
        details[label] = {
            "label": label, "revenue": revenue, "units": units,
            "revenueLabel": format_currency(revenue), "unitsLabel": f"{format_compact_count(units)} units",
            "displayValue": format_currency(revenue), "detailValue": f"{format_compact_count(units)} units",
            "barWidth": max(18, 100 - index * 9), "badge": "Best Seller" if index == 0 else "Historical",
            "monthlySeries": build_monthly_series(frame.loc[labels == label], column_map),
        }
    return {"by_revenue": [details[label] for label in revenue_order],
            "by_units": [details[label] for label in units_order], "details": details}


def build_value_frame(frame: pd.DataFrame, column_map: ColumnMap) -> pd.DataFrame:
    missing = pd.Series(np.nan, index=frame.index)
    quantity = coerce_numeric(frame[column_map.quantity]) if column_map.quantity else missing
    price = coerce_numeric(frame[column_map.price]) if column_map.price else missing
    amount = coerce_numeric(frame[column_map.amount]) if column_map.amount else missing
    value = amount.fillna(quantity * price)
    unit_price = price.fillna(value.div(quantity.where(quantity > 0)))
    return pd.DataFrame({"value": value, "units": quantity, "unit_price": unit_price})


def build_monthly_series(group_frame: pd.DataFrame, column_map: ColumnMap) -> list[dict[str, Any]]:
    if not column_map.date:
        return []
    dates = parse_dates(group_frame[column_map.date])
    values = build_value_frame(group_frame, column_map)
    grouped = values.groupby(dates.dt.to_period("M"))[["value", "units"]].sum()
    items = []
    for period, row in grouped.tail(8).iterrows():
        month_label = period.to_timestamp().strftime("%b %Y")
        revenue, units = float(row["value"]), float(row["units"])
        items.append({
            "key": str(period), "label": month_label,
            "tooltip": f"{month_label}: {format_currency(revenue)}",
            "revenue": revenue, "units": units,
            "displayValue": format_compact_currency(revenue),
            "detailValue": f"{format_compact_count(units)} units", "barWidth": 100,
        })
    return items


def build_recent_period_totals(
    value_frame: pd.DataFrame,
    frame: pd.DataFrame,
    category_column: str | None,
    product_column: str | None,
    category_labels: pd.Series | None = None,
) -> dict[str, float]:
    date_column = detect_columns(list(frame.columns)).date
    if not date_column or date_column not in frame.columns:
        return {}

    working = frame[[date_column]].copy()
    if category_labels is not None:
        working["_category"] = category_labels.reindex(frame.index).fillna("Other")
    elif category_column and category_column in frame.columns:
        working["_category"] = frame[category_column].fillna("Other")
    else:
        return {}
    working["_date"] = parse_dates(working[date_column])
    working["_value"] = value_frame["value"].to_numpy()
    working = working[working["_date"].notna()].copy()
    if working.empty:
        return {}

    latest_date = pd.to_datetime(working["_date"]).max().normalize()
    current_start = latest_date - pd.Timedelta(days=29)
    previous_start = latest_date - pd.Timedelta(days=59)
    current = working[working["_date"] >= current_start]
    previous = working[(working["_date"] >= previous_start) & (working["_date"] < current_start)]

    if current.empty or previous.empty:
        return {}

    current_totals = current.groupby("_category")["_value"].sum()
    previous_totals = previous.groupby("_category")["_value"].sum()
    growth: dict[str, float] = {}

    for label in current_totals.index.union(previous_totals.index):
        current_value = float(current_totals.get(label, 0.0))
        previous_value = float(previous_totals.get(label, 0.0))
        if previous_value > 0:
            growth[str(label)] = ((current_value - previous_value) / previous_value) * 100

    return growth


def build_summary(model_bundle: dict[str, Any], products: dict[str, Any]) -> dict[str, Any]:
    lead_product = products["by_revenue"][0]["label"] if products["by_revenue"] else "top products"
    summary = model_bundle["summary"].copy()
    summary["inventoryImpact"] = f"Check stock impact for {lead_product}"
    return summary


def build_error_metrics(model_bundle: dict[str, Any]) -> dict[str, Any]:
    evaluation = model_bundle["evaluation"]
    selected = next((row for row in evaluation["comparison"] if row["name"] == evaluation["method"]), {})
    return selected.get("test") or {}


def build_seasonality(frame: pd.DataFrame) -> dict[str, Any]:
    if frame.empty or "date" not in frame.columns:
        return {
            "weeklyHeadline": "Date data needed",
            "weeklyBody": "Add a sales date column so the model can learn weekly movement.",
            "monthlyHeadline": "Date data needed",
            "monthlyBody": "Add a sales date column so the model can learn monthly movement.",
        }

    dates = pd.to_datetime(frame["date"])
    weekly = frame.copy()
    weekly["_weekday"] = dates.dt.day_name()
    weekly["_month"] = dates.dt.month_name()
    if "target" in frame.columns:
        weekly["target"] = frame["target"]
    else:
        weekly["target"] = frame.get("value", 0.0)

    week_means = weekly.groupby("_weekday")["target"].mean().reindex(
        ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    )
    month_means = weekly.groupby("_month")["target"].mean()
    if week_means.dropna().empty:
        weekly_headline = "Weekly pattern is flat"
        weekly_body = "No strong weekday signal was found in the uploaded data."
    else:
        peak_day = week_means.idxmax()
        low_day = week_means.idxmin()
        weekly_headline = f"{peak_day} is the strongest sales day"
        weekly_body = f"Demand is usually higher on {peak_day} and softer on {low_day}."

    if month_means.dropna().empty:
        monthly_headline = "Monthly pattern is flat"
        monthly_body = "No strong monthly signal was found in the uploaded data."
    else:
        peak_month = month_means.idxmax()
        low_month = month_means.idxmin()
        monthly_headline = f"{peak_month} performs best"
        monthly_body = f"Average demand rises in {peak_month} and eases after {low_month}."

    return {
        "weeklyHeadline": weekly_headline,
        "weeklyBody": weekly_body,
        "monthlyHeadline": monthly_headline,
        "monthlyBody": monthly_body,
    }




def format_currency(value: float) -> str:
    return f"RM {value:,.2f}"


def format_compact_currency(value: float) -> str:
    magnitude = abs(value)
    if magnitude >= 1_000_000:
        return f"RM {value / 1_000_000:.1f}M"
    if magnitude >= 1_000:
        return f"RM {value / 1_000:.1f}K"
    return f"RM {value:,.0f}"


def format_compact_count(value: float) -> str:
    magnitude = abs(value)
    if magnitude >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if magnitude >= 1_000:
        return f"{value / 1_000:.1f}k"
    return f"{value:,.0f}"


CATEGORY_COLORS = ["#6b7de8", "#ea4c9a", "#ffb300", "#1bb980", "#8b5cf6"]
