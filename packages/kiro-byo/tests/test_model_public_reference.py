from kiro_byo.models.model_metadata_sources import public_model_references, public_catalogues

BASE = "https://token-plan-cn.xiaomimimo.com/v1"
MODEL = "mimo-v2.6-flash"

def provider(**kw):
    return dict(id="mimo", official_endpoint=True, base_url=BASE, connection_revision="r1", models=[{"id": MODEL}], **kw)

def catalogue(row):
    return {"models.dev.providers": {"xiaomi-token-plan-cn": {"api": BASE, "models": {MODEL: row}}}}

def test_exact_product_public_reference_only():
    p=provider()
    raw=catalogue({"id":MODEL,"limit":{"context":1048576,"output":131072},"tool_call":True,"reasoning":False,"modalities":{"input":["text","image"],"output":["text"]},"structured_output":True,"cost":{"input":0},"release_date":"2026-10-01"})
    result=public_model_references([p], raw)
    ref=result["references"][0]; fields=ref["fields"]
    assert fields["context_window"]==1048576 and fields["max_output_tokens"]==131072
    assert fields["reasoning_supported"] is False and fields["tool_use"] is True
    assert fields["input_modalities"]==("text","image") and fields["structured_outputs"] is True
    assert "cost" not in fields and "input_price_per_million" not in fields
    assert ref["connection_revision"]=="r1" and p["models"]==[{"id": MODEL}]
    for other in (dict(p, official_endpoint=False),dict(p, base_url=BASE+"/other"),dict(p,models=[{"id":MODEL+"-unknown"}])):
        assert public_model_references([other],raw)["references"]==[]

def test_conflicts_and_unknown_stay_unknown():
    raw=catalogue({"limit":{"context":100,"output":10},"reasoning":False})
    raw["models.dev.providers"]["other"]={"api":BASE+"/","models":{MODEL:{"limit":{"context":200},"reasoning":True}}}
    fields=public_model_references([provider()],raw)["references"][0]["fields"]
    assert fields=={"max_output_tokens":10}

def test_only_model_page_fetches_selected_catalogue_and_cache_reused(monkeypatch,tmp_path):
    import kiro_byo.models.model_metadata_sources as m
    urls=[]
    monkeypatch.setattr(m,"_fetch_catalogue",lambda url: urls.append(url) or catalogue({"tool_call":True})["models.dev.providers"])
    assert public_catalogues(cache_root=tmp_path)=={} and urls==[]
    result=public_catalogues(refresh=True,cache_root=tmp_path,sources=("models.dev.providers",))
    assert result and len(urls)==1 and urls[0]=="https://models.dev/api.json?type=all"
    public_catalogues(refresh=True,cache_root=tmp_path,sources=("models.dev.providers",))
    assert len(urls)==1


def test_documented_offline_reference_does_not_become_runtime_capability(monkeypatch):
    import kiro_byo.models.model_metadata_sources as m
    monkeypatch.setattr(m,"public_catalogues",lambda **kw:{})
    p=provider()
    r=public_model_references([p])["references"][0]
    assert r["source"]=="public-snapshot" and r["fields"]["context_window"]==1048576
    assert r["fields"]["max_output_tokens"]==131072 and p["models"]==[{"id":MODEL}]
    assert public_model_references([dict(p, official_endpoint=False)])["references"]==[]
    assert public_model_references([dict(p, models=[{"id":MODEL,"invocation_target":"other"}])])["references"]==[]
