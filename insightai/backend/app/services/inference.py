"""CPU inference. Weights stay in the function cache, never the browser."""
import hashlib
import os
import tempfile
import threading
from pathlib import Path
from functools import lru_cache

import httpx
import numpy as np
from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

BASE = "https://huggingface.co/HuggingFaceTB/SmolLM2-135M-Instruct/resolve/12fd25f77366fa6b3b4b768ec3050bf629380bac/"
LOCK = threading.Lock()


def artifact(filename, digest):
    target = Path(tempfile.gettempdir()) / digest
    if target.is_file():
        return str(target)
    check = hashlib.sha256()
    with tempfile.NamedTemporaryFile(delete=False) as f:
        try:
            with httpx.stream("GET", BASE+filename, timeout=25, follow_redirects=True) as r:
                r.raise_for_status()
                for chunk in r.iter_bytes(262144):
                    check.update(chunk)
                    f.write(chunk)
            if check.hexdigest() != digest:
                raise ValueError("Unexpected model artifact")
            f.close()
            os.replace(f.name,target)
        finally:
            f.close()
            Path(f.name).unlink(missing_ok=True)
    return str(target)


@lru_cache(maxsize=1)
def engine():
    import onnxruntime as ort
    from tokenizers import Tokenizer
    tokenizer = Tokenizer.from_file(artifact("tokenizer.json","9ca9acddb6525a194ec8ac7a87f24fbba7232a9a15ffa1af0c1224fcd888e47c"))
    path = artifact("onnx/model_quantized.onnx","ecc1a19eece6494e2963cf74f78ace35916e8d0b803168ddd41db00979f18e39")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False
    return tokenizer, ort.InferenceSession(path,options,providers=["CPUExecutionProvider"])


class Prompt(BaseModel):
    question: str = Field(min_length=1,max_length=500)
    context: str = Field(max_length=950)
    history: str = Field(max_length=300,default="")


def generate(item):
    tok, sess = engine()
    context = (item.context+" "+item.history).replace("<|","")
    question = item.question.replace("<|","")
    prompt = ("<|im_start|>system\nYou are a data analyst. Answer in one short paragraph using only the supplied facts. Do not invent numbers.<|im_end|>\n"
              "<|im_start|>user\n"+context+"\n"+question+"<|im_end|>\n<|im_start|>assistant\n")
    ids = tok.encode(prompt,add_special_tokens=False).ids
    if len(ids)>620:
        raise HTTPException(400,"Try a shorter question or simpler column names.")
    keys = [x.name for x in sess.get_inputs()[3:]]
    cache = dict.fromkeys(keys,np.empty((1,3,0,64),np.float32))
    start = 0
    result = []
    for _ in range(72):
        end = start+len(ids)
        outputs = sess.run(None,{**cache,"input_ids":np.array([ids],np.int64),
            "attention_mask":np.ones((1,end),np.int64),
            "position_ids":np.arange(start,end,dtype=np.int64)[None,:]})
        scores = outputs[0][0,-1]
        for old in set(result[-32:]):
            scores[old] -= 1.3
        nxt = int(scores.argmax())
        if nxt in (0,1,2):
            break
        result.append(nxt)
        cache = dict(zip(keys,outputs[1:]))
        start,ids = end,[nxt]
        if len(result)>32 and tok.decode([nxt]).strip() in (".","!","?"):
            break
    return tok.decode(result).strip()


def answer(item:Prompt,request:Request):
    from .workspace import check, db
    import time
    check(request)
    if not LOCK.acquire(timeout=2):
        raise HTTPException(429,"The model is busy. Try again shortly.")
    try:
        key = request.headers.get("x-vercel-forwarded-for") or request.client.host
        minute = int(time.time()//60)
        with db() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS insight_usage (minute bigint, visitor text, n int, PRIMARY KEY(minute,visitor))")
            conn.execute("DELETE FROM insight_usage WHERE minute < %s",(minute-2,))
            for who,limit in ((key,6),("all",30)):
                n = conn.execute("""INSERT INTO insight_usage VALUES (%s,%s,1)
                    ON CONFLICT(minute,visitor) DO UPDATE SET n=insight_usage.n+1 RETURNING n""",
                    (minute,hashlib.sha256((str(minute)+who).encode()).hexdigest())).fetchone()[0]
                if n>limit:
                    raise HTTPException(429,"Chat limit reached. Try again next minute.")
        text = generate(item)
        if not text:
            raise HTTPException(503,"Please rephrase your question.")
        return {"model":"SmolLM2 135M","answer":text}
    finally:
        LOCK.release()
