"""Weekly self-training of the local relevance filter from labels Claude and the household have produced.
Only embeddings are used; no transcript text is stored for training."""
from __future__ import annotations

import logging
import os

import numpy as np

from .config import data_path
from .embeddings import from_blob

log = logging.getLogger("kitchen.train")


def train(con, cfg: dict) -> dict:
    t = cfg["training"]
    rows = con.execute("SELECT embedding,label,weight FROM training").fetchall()
    if len(rows) < t["min_examples"]:
        return {"trained": False, "reason": f"only {len(rows)} examples, need {t['min_examples']}"}
    X = np.vstack([from_blob(r["embedding"]) for r in rows])
    y = np.array([r["label"] for r in rows])
    w = np.array([r["weight"] for r in rows])
    n1, n0 = int(y.sum()), int((1 - y).sum())
    if min(n0, n1) < t["min_per_class"]:
        return {"trained": False, "reason": f"class counts too small (relevant={n1}, not relevant={n0})"}

    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score
    from sklearn.model_selection import StratifiedKFold, cross_val_predict

    clf = LogisticRegression(max_iter=3000, class_weight="balanced", C=2.0)
    cv = StratifiedKFold(5, shuffle=True, random_state=0)
    proba = cross_val_predict(clf, X, y, cv=cv, method="predict_proba", params={"sample_weight": w})[:, 1]
    auc = float(roc_auc_score(y, proba))
    # keep 95% of truly relevant chunks (recall) and measure how much junk still gets through
    thr = float(np.quantile(proba[y == 1], 0.05))
    pass_rate_neg = float((proba[y == 0] >= thr).mean())
    report = {
        "examples": len(rows), "relevant": n1, "not_relevant": n0,
        "cv_auc": round(auc, 3), "threshold": round(thr, 3),
        "junk_passing": round(pass_rate_neg, 3), "trained": False,
    }
    if auc < t["min_auc"] or pass_rate_neg > 0.7:
        report["reason"] = "not good enough yet; keeping the keyword filter"
        return report

    clf.fit(X, y, sample_weight=w)
    import joblib

    path = data_path(cfg, "filter.joblib")
    tmp = str(path) + ".tmp"
    joblib.dump({"clf": clf, "threshold": thr, "auc": auc, "n": len(rows)}, tmp)
    os.replace(tmp, path)
    report["trained"] = True
    return report
