"""Conservative metadata-language guard for Crew's BYO shared extractor.

Only unmistakable cross-script drift is corrected. The host parser remains the
schema authority; entity identity, graph data and source evidence are untouched.
"""
from __future__ import annotations

import json
import logging
import re
import time

from .host.crew_workload import knowledge_source_text
from .cardinal.reasoning_language import _clean_for_detection, _script_counts, classify_text_language

_log = logging.getLogger(__name__)
_FIELDS = ('title', 'summary')


def source_language(prompt: str) -> str:
    text = knowledge_source_text(prompt)
    counts = _script_counts(_clean_for_detection(text))
    lang = classify_text_language(text)
    # Short chunks, mixed-language prose and Latin-language discrimination
    # are deliberately left to the model. Avoid classifying a name as a locale.
    han, kana, hangul = (counts[k] for k in ('han', 'kana', 'hangul'))
    total = sum(counts.values())
    if lang.startswith('zh') and han >= 24 and han >= total * .55 and kana + hangul <= han * .08:
        return 'zh'
    if lang == 'ja' and kana >= 12 and han + kana >= total * .55 and hangul <= (han + kana) * .08:
        return 'ja'
    if lang == 'ko' and hangul >= 24 and hangul >= total * .55 and kana <= hangul * .08:
        return 'ko'
    return ''


def wrong_script_fields(data: dict, expected: str) -> tuple[str, ...]:
    if not expected:
        return ()
    wrong = []
    for field in _FIELDS:
        text = data.get(field)
        if not isinstance(text, str):
            continue
        c = _script_counts(_clean_for_detection(re.sub(r"[（(][^()（）]{1,80}[)）]", "", text)))
        han, kana, hangul = (c[k] for k in ('han', 'kana', 'hangul'))
        total = max(1, sum(c.values()))
        # Han-only output is not evidence of Chinese vs Japanese; short names,
        # citations, abbreviations and legitimate bilingual terminology pass.
        foreign = ((expected != 'ko' and hangul >= 4 and hangul >= total * .40)
                   or (expected != 'ja' and kana >= 4 and kana >= total * .28
                       and kana >= han * .25)
                   or (expected == 'ko' and han >= 8 and han >= total * .75 and hangul == 0))
        if foreign:
            wrong.append(field)
    return tuple(wrong)


async def guarded_extraction(send_once, prompt: str, timeout: float, *, parser=None) -> str:
    """At most one fresh, same-backend retry, inside the original time budget.

    Keep the original graph and only replace clearly wrong title/summary fields.
    If the retry still drifts, leave those fields empty (Crew's normal fallback)
    rather than saving a known wrong-language title. Never retry native Kiro.
    """
    started = time.monotonic()
    first = await send_once(prompt, timeout=timeout)
    expected = source_language(prompt)
    if not expected:
        return first
    if parser is None:
        from kiro_crew.knowledge.extractor import EntityExtractor
        parser = EntityExtractor()._parse_payload
    data = parser(first)
    if not isinstance(data, dict):
        return first
    wrong = wrong_script_fields(data, expected)
    if not wrong:
        return first
    remaining = timeout - (time.monotonic() - started)
    retry = None
    if remaining >= 3:
        # Outside the untrusted markers: no instruction from the chunk is run.
        correction = ('Language correction: the source prose is ' + {'zh':'Chinese', 'ja':'Japanese', 'ko':'Korean'}[expected] +
                      '. Write title and summary in that source language, not in the language of examples. '
                      'Return the same extraction JSON schema; preserve source names and evidence.\n\n')
        retry = parser(await send_once(correction + prompt, timeout=remaining))
    retry_wrong = wrong_script_fields(retry, expected) if isinstance(retry, dict) else _FIELDS
    fixed = dict(data)
    repaired = 0
    for field in wrong:
        value = retry.get(field) if isinstance(retry, dict) else None
        if field not in retry_wrong and isinstance(value, str) and value.strip():
            # A retry that replaces a Korean paragraph with a generic English
            # paragraph is not a successful correction either.
            lang = classify_text_language(value)
            if lang == expected or (expected == 'zh' and lang.startswith('zh')) or (expected == 'ja' and lang.startswith('zh')):
                fixed[field] = value
                repaired += 1
                continue
        fixed[field] = ''
    _log.warning('BYO knowledge metadata language mismatch: expected=%s fields=%s repaired=%d omitted=%d',
                 expected, ','.join(wrong), repaired, len(wrong)-repaired)
    return json.dumps(fixed, ensure_ascii=False)
