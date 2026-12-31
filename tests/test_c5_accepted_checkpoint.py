"""Synthetic tests for durable per-acceptance storage; no network."""
import json
from pathlib import Path
import stat
import sys
import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts/probes"))
import c5_accepted_checkpoint as mod

REV = "a" * 40
CORPUS = "b" * 64

def setup(root):
    directory = root / "private"
    directory.mkdir(mode=0o700)
    return mod.AcceptedCheckpoint(directory / "accepted.json", revision=REV,
        corpus_sha256=CORPUS, phase="batch", expected_ids=["a", "b", "c"])

def response(cid, n=1):
    return {"id": cid, "input": "synthetic input", "text": "synthetic accepted response",
            "provider_calls":n, "latency_ms":1, "input_tokens":None, "output_tokens":None,
            "private_not_part_of_checkpoint": "OMIT"}

def receipts(cid, n=1):
    return [{"case_id":cid, "request_id":f"fixture-{cid}-{i}", "revision":REV,
        "model":"qwen/qwen4-35b-a3b-uncensored","status":200,"attempt":attempt,
        "extra":"OMIT"} for i,attempt in enumerate(["initial","rewrite"][:n])]

def test_acceptance_persists_before_next_case(tmp_path):
    c=setup(tmp_path)
    c.append(response("a"),receipts("a"))
    first=json.loads(c.path.read_text())
    assert len(first["accepted"])==1 and first["released"] is False
    assert first["accepted"][0]["response"]["text"]=="synthetic accepted response"
    assert stat.S_IMODE(c.path.stat().st_mode)==0o600 and "OMIT" not in c.path.read_text()
    c.append(response("c",2),receipts("c",2))
    final=json.loads(c.path.read_text())
    assert [x["response"]["id"] for x in final["accepted"]]==["a","c"]
    assert final["accepted"][0]==first["accepted"][0]
    assert len(final["accepted"][1]["receipts"])==2

def test_failed_checkpoint_leaves_prior_accepted_response_intact(tmp_path,monkeypatch):
    c=setup(tmp_path)
    c.append(response("a"),receipts("a"))
    old=c.path.read_bytes()
    with monkeypatch.context() as m:
        def fail(*args): raise OSError("simulated storage failure")
        m.setattr(mod.os,"replace",fail)
        with pytest.raises(OSError): c.append(response("b"),receipts("b"))
    assert c.path.read_bytes()==old and len(c.document["accepted"])==1
    assert list(c.path.parent.glob(".accepted-*"))==[]
    c.append(response("b"),receipts("b"))
    assert len(json.loads(c.path.read_text())["accepted"])==2

@pytest.mark.parametrize("kind",["duplicate","wrong_revision","empty","wrong_model","receipt_replay"])
def test_never_admits_invalid_case_or_receipt(tmp_path,kind):
    c=setup(tmp_path)
    c.append(response("a"),receipts("a"))
    old=c.path.read_bytes(); r=response("b"); rr=receipts("b")
    if kind=="duplicate": r=response("a"); rr=receipts("a")
    if kind=="wrong_revision": rr[0]["revision"]="c"*40
    if kind=="empty": r["text"]=""
    if kind=="wrong_model": rr[0]["model"]="other"
    if kind=="receipt_replay": rr[0]["request_id"]=receipts("a")[0]["request_id"]
    with pytest.raises(ValueError): c.append(r,rr)
    assert c.path.read_bytes()==old

def test_refuses_nonprivate_or_existing_path(tmp_path):
    public=tmp_path/"not_private";public.mkdir(mode=0o755); public.chmod(0o755)
    with pytest.raises(ValueError):
        mod.AcceptedCheckpoint(public/"x.json",revision=REV,corpus_sha256=CORPUS,
                              phase="batch",expected_ids=["a"])
    c=setup(tmp_path)
    with pytest.raises(ValueError):
        mod.AcceptedCheckpoint(c.path,revision=REV,corpus_sha256=CORPUS,
                              phase="batch",expected_ids=["a"])
