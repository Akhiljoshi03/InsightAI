"""Deterministic analytics for the hosted demo and unconfigured local chat."""
import re


def plan(columns, question):
    text = question.strip().lower().rstrip("?")
    ranked = re.fullmatch(r"(?:which|what) (.+?) (?:has|had) (?:the )?(?:highest|most|largest) (?:total )?(.+)", text)
    if ranked:
        text = f"total {ranked[2]} by {ranked[1]}"
    terms = {"sum":"SUM","total":"SUM","average":"AVG","mean":"AVG","avg":"AVG",
             "highest":"MAX","max":"MAX","maximum":"MAX","lowest":"MIN","minimum":"MIN","min":"MIN"}
    def find(label):
        for col in columns:
            if str(col).lower().strip() == label.strip():
                return col
        raise ValueError("Unknown column. Check the spelling against your CSV header.")
    parts = re.split(r"\s+by\s+",text,maxsplit=1)
    group = find(parts[1]) if len(parts)>1 else None
    if parts[0] in ("count","count rows","how many rows","row count","rows"):
        return "COUNT",None,group
    verb,_,label = parts[0].partition(" ")
    if verb not in terms or not label:
        raise ValueError("Try count rows, total revenue by region, or average units.")
    return terms[verb],find(label.removeprefix("of ")),group


def summary_sql(columns, question):
    op,field,group = plan(columns,question)
    def quote(s):
        return '"' + s.replace('"','""') + '"'
    expr = op+'('+(quote(field) if field else '*')+') AS result'
    if group:
        return 'SELECT '+quote(group)+' AS segment, '+expr+' FROM dataset GROUP BY 1 ORDER BY 2 DESC LIMIT 100'
    return 'SELECT '+expr+' FROM dataset'


def report(profile):
    cols = profile['columns']
    missing = sum(c['null_count'] for c in cols)
    return {
        "executive_summary": f"Profile of {profile['row_count']} rows and {len(cols)} fields.",
        "dataset_overview": f"{profile['duplicate_rows']} duplicate rows and {missing} missing values.",
        "insights": [f"{c['name']}: {c['unique_count']} distinct values, {c['null_count']} missing."
                     for c in cols],
        "recommendations": (["Review duplicates against the record key."] if profile["duplicate_rows"] else [])
                           + (["Check incomplete fields before aggregation."] if missing else []),
        "conclusion":"Computed from the dataset profile without an external model."
    }
