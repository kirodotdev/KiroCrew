from kiro_byo.accounts.queries import project

def test_glm_invalid_response_not_quota():
    assert project('glm-plan',{'code':403,'data':{'limits':[{'type':'CREDIT_LIMIT','unit':3,'percentage':20}]}},'open.bigmodel.cn') is None
    assert project('glm-plan',{'data':{'limits':[{'type':'CREDIT_LIMIT','unit':3,'number':12,'percentage':20}]}},'open.bigmodel.cn') is None


def test_brand_picker_legacy_aliases_not_visible():
    from kiro_byo.provider_catalog import public_presets, provider_preset
    ids=[p['id'] for p in public_presets()]
    assert ids.count('xiaomi')==ids.count('qwen')==1
    assert 'xiaomi-tokenplan' not in ids and 'qwen-tokenplan' not in ids
    assert provider_preset('xiaomi-tokenplan') and provider_preset('qwen-tokenplan')

