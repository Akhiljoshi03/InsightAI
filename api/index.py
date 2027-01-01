"""Stateless hosted workspace. The authenticated FastAPI app remains in insightai/backend."""
from io import StringIO
import csv
import math
from insightai.backend.app.services.local_analysis import plan, report
import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException, Request, Response
from insightai.backend.app.services.data_service import profile_dataframe, apply_cleaning, load_dataframe

from insightai.backend.app.services.workspace import router

app = FastAPI()
app.include_router(router)
from insightai.backend.app.services.inference import answer
app.post("/api/chat")(answer)


@app.get("/api/health")
def health():
    return {"status": "ok", "storage": "in-memory analysis, optional Neon cloud saves"}


def cluster(values):
    """Fit three one-dimensional k-means clusters with deterministic seeds."""
    values = values[np.isfinite(values)]
    unique = np.unique(values)
    if len(unique) < 3 or len(values) < 6 or np.abs(values).max() > 1e100:
        return []
    centers = unique[[0, len(unique)//2, -1]]
    for _ in range(30):
        labels = np.abs(values[:, None] - centers).argmin(axis=1)
        groups = [values[labels == i] for i in range(3)]
        if any(len(g) == 0 for g in groups):
            return []
        updated = np.array([g.mean() for g in groups])
        if np.array_equal(updated, centers):
            break
        centers = updated
    return [{"count":len(g), "mean":float(g.mean()), "low":float(g.min()), "high":float(g.max())}
            for g in groups]


@app.post("/api/analyze")
async def analyze(request: Request, response: Response, clean: bool = False, question: str = ""):
    response.headers["Cache-Control"] = "no-store"
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 600000:
            raise HTTPException(413, "Choose a CSV smaller than 600 KB.")
        raw.extend(chunk)
    if len(question) > 140:
        raise HTTPException(400, "Shorten the question.")
    try:
        text = raw.decode("utf-8-sig")
        reader = csv.reader(StringIO(text))
        header = next(reader)
        if not 1 <= len(header) <= 30 or any(len(h)>80 for h in header):
            raise ValueError()
        for i,row in enumerate(reader):
            if i>=10000 or (row and len(row)!=len(header)) or any(len(x)>512 for x in row):
                raise ValueError()
        df = load_dataframe(StringIO(text), "csv")
        if df.empty:
            raise ValueError()
    except (ValueError, StopIteration, csv.Error, UnicodeError):
        raise HTTPException(400, "Use a UTF-8 CSV with a header, up to 30 columns, 10,000 rows and 512 characters per field.")
    if clean:
        df = apply_cleaning(df, ["strip_whitespace","drop_empty_rows","remove_duplicates"])
    if df.empty:
        raise HTTPException(400, "No rows remain after cleaning.")
    profile = profile_dataframe(df)
    profile["report"] = report(profile)
    if not question and {"revenue", "region"}.issubset(df.columns) and pd.api.types.is_numeric_dtype(df["revenue"]):
        totals = df.groupby("region", dropna=False)["revenue"].sum().nlargest(10)
        profile["regions"] = [{"label":str(k), "value":float(v)} for k,v in totals.items() if math.isfinite(v)]
    if question:
        try:
            op,field,group = plan(df.columns,question)
            if field and not pd.api.types.is_numeric_dtype(df[field]):
                raise ValueError("Select a numeric column.")
            groups = df.groupby(group, dropna=False) if group else [(None,df)]
            values = []
            for key,part in groups:
                n = len(part) if op=="COUNT" else part[field].agg("mean" if op=="AVG" else op.lower())
                if math.isfinite(n):
                    values.append({"label":str(key) if group else "Result","value":round(float(n),4)})
            profile["answer"] = sorted(values,key=lambda x:x["value"],reverse=True)[:100]
        except ValueError as exc:
            raise HTTPException(400,str(exc)) from exc
    profile["segments"] = {}
    profile["forecast"] = {}
    for name in df.select_dtypes(include="number"):
        series = df[name].replace([np.inf,-np.inf],np.nan).dropna()
        if len(series) >= 3 and not name.lower().endswith("_id"):
            profile["segments"][name] = cluster(series.to_numpy(dtype=float))
            slope, intercept = np.polyfit(np.arange(len(series)),series.to_numpy(dtype=float),1)
            estimate = float(slope*len(series)+intercept)
            if math.isfinite(estimate):
                profile["forecast"][name] = round(estimate,3)
    return profile
