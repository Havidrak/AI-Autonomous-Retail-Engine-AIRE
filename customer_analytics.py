"""RFM customer segmentation on observed transactions."""

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.metrics import davies_bouldin_score, silhouette_score
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits


def segment_customers(customer, dates, orders, revenue) -> dict:
    sales = pd.DataFrame({"customer": customer.astype("string").str.strip(),
                          "date": dates, "order": orders.astype("string").str.strip(),
                          "revenue": revenue})
    sales = sales.dropna().loc[lambda rows: rows["customer"].ne("") & rows["order"].ne("") & rows["revenue"].gt(0)]
    if sales.empty:
        return {"status": "unavailable", "reason": "No valid customer transactions."}
    reference = sales["date"].max() + pd.Timedelta(days=1)
    rfm = sales.groupby("customer").agg(last=("date", "max"), frequency=("order", "nunique"),
                                        monetary=("revenue", "sum"))
    rfm["recency"] = (reference - rfm["last"]).dt.days
    columns = ["recency", "frequency", "monetary"]
    if len(rfm) < 20 or len(rfm[columns].drop_duplicates()) < 3:
        return {"status": "unavailable", "reason": "RFM clustering requires 20 customers and three distinct profiles.",
                "customers": len(rfm)}
    features = StandardScaler().fit_transform(np.log1p(rfm[columns]))
    with threadpool_limits(limits=1):
        labels = KMeans(n_clusters=3, random_state=42, n_init=10).fit_predict(features)
    if len(np.unique(labels)) != 3:
        return {"status": "unavailable", "reason": "Three distinct clusters could not be fitted."}
    groups = rfm.assign(cluster=labels).groupby("cluster").agg(
        customers=("frequency", "size"), recency=("recency", "mean"),
        frequency=("frequency", "mean"), monetary=("monetary", "mean")).sort_values("monetary", ascending=False)
    return {
        "status": "evaluated", "customers": len(rfm), "referenceDate": reference.date().isoformat(),
        "silhouette": float(silhouette_score(features, labels, sample_size=min(2000, len(rfm)), random_state=42)),
        "daviesBouldin": float(davies_bouldin_score(features, labels)),
        "segments": [{"label": label, **row} for label, row in zip(
            ("Higher spend", "Mid spend", "Lower spend"), groups.to_dict("records"), strict=True)],
    }
