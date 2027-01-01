"""Stateless hosted workspace. The authenticated FastAPI app remains in insightai/backend."""
from io import StringIO
import csv
import math
from insightai.backend.app.services.local_analysis import plan, report
import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException, Request, Response
from insightai.backend.app.services.data_service import profile_dataframe, apply_cleaning, load_dataframe

app = FastAPI()


@app.get("/api/health")
def health():
    return {"status": "ok", "storage": "in-memory"}


@app.post("/api/analyze")
async def analyze(request: Request, response: Response, clean: bool = False, question: str = ""):
    response.headers["Cache-Control"] = "no-store"
    raw = await request.body()
    if len(raw) > 600000:
        raise HTTPException(413, "Choose a CSV smaller than 600 KB.")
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
    profile["forecast"] = {}
    for name in df.select_dtypes(include="number"):
        series = df[name].replace([np.inf,-np.inf],np.nan).dropna()
        if len(series) >= 3 and not name.lower().endswith("_id"):
            slope, intercept = np.polyfit(np.arange(len(series)),series.to_numpy(dtype=float),1)
            estimate = float(slope*len(series)+intercept)
            if math.isfinite(estimate):
                profile["forecast"][name] = round(estimate,3)
    return profile
