"""Guard UI field drift without needing an Electron / Windows host runtime."""
from __future__ import annotations

import json
from pathlib import Path
from tests._ui_sources import read_all_ui
import re

from kiro_byo.models.model_profile_notes import PROFILE_FIELDS, _ALLOWED
from kiro_byo.models.model_intelligence import model_capability_vocabulary

CORE = Path(__file__).resolve().parents[1]
UI = read_all_ui()


def test_capability_drawer_profile_fields_match_backend_and_exchange():
    profile_match = re.search(r'const PROFILE_GROUPS=\[(.*?)\]\nconst PROFILE_FIELDS', UI, re.S)
    exchange_match = re.search(r'const CAPABILITY_JSON_GROUPS=\[(.*?)\]\.map\(', UI, re.S)
    assert profile_match is not None and exchange_match is not None
    profile_rows = re.findall(r"\['([a-z_]+)','([a-z]+)','[^']+'\]", profile_match[1])
    profile_ids = [field for field, _type in profile_rows]
    assert len(profile_ids) == len(set(profile_ids)) == len(PROFILE_FIELDS) == 29
    assert dict(profile_rows) == PROFILE_FIELDS
    exchange_names = re.findall(r"'([a-z_]+)'", exchange_match[1])
    exchange_names = [name for name in exchange_names if name not in {'tasks','modalities','agent','inference','limits','cost','compatibility','lifecycle'}]
    assert len(exchange_names) == len(set(exchange_names)) == 39
    assert set(PROFILE_FIELDS) <= set(exchange_names)
    assert 'video_protocol' in profile_ids
    assert 'video_protocol' in exchange_names
    assert 'effort_requires_thinking' in exchange_names


def test_video_protocol_choices_remain_backend_constrained():
    vocabulary = model_capability_vocabulary()
    for field, kind in [('speech_protocol', 'speech'), ('transcription_protocol', 'asr'), ('video_protocol', 'video'), ('media_protocol', 'media')]:
        assert vocabulary['profile_fields'][field] == kind
        assert set(vocabulary['profile_values'][field]) == _ALLOWED[kind]
    # The UI must read server-reported profile choices rather than trusting a model label.
    assert 'server?.profile_values?.[key]' in UI
    assert 'vocabulary?.profile_values?.[field]' in UI


def test_five_locales_include_the_new_video_protocol_field():
    locales = CORE / 'src/kiro_byo/locales'
    records = {file.stem: json.loads(file.read_text(encoding='utf-8'))
               for file in locales.glob('*.json')}
    assert set(records) == {'zh-CN', 'zh-TW', 'en', 'ja', 'ko'}
    assert len({len(record) for record in records.values()}) == 1
    for record in records.values():
        assert record['model_v5.field.video_protocol']
        assert record['model_v5.field.speech_protocol']
        assert record['model_v5.field.transcription_protocol']
