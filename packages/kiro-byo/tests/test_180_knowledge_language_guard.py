import asyncio
import json
from unittest.mock import AsyncMock

from kiro_byo.knowledge_language_guard import guarded_extraction, source_language, wrong_script_fields
from test_179_workload_language import PROMPT, CHINESE

BAD = {'title':'전문 본문 정책 시점 진입 항목 목록', 'summary':'이 문서는 회계 처리를 설명합니다.',
       'entities':[{'name':'会计'}], 'relations':[{'source':'会计','target':'审计','type':'part_of'}], 'category':'policy'}
GOOD = dict(BAD, title='专业正文政策时点入口列表', summary='本文件说明会计处理和政策时点。', entities=[{'name':'不应覆盖原图谱'}])


def test_retry_only_wrong_generated_fields():
    sender = AsyncMock(side_effect=[json.dumps(BAD), json.dumps(GOOD)])
    result = json.loads(asyncio.run(guarded_extraction(sender, PROMPT, 60, parser=json.loads)))
    assert result == dict(BAD, title=GOOD['title'], summary=GOOD['summary'])
    assert sender.await_count == 2
    assert 'Language correction' in sender.call_args.args[0]
    assert 3 <= sender.call_args.kwargs['timeout'] <= 60


def test_still_wrong_omits_only_wrong_fields_and_never_third_call():
    sender = AsyncMock(side_effect=[json.dumps(BAD), json.dumps(BAD)])
    result = json.loads(asyncio.run(guarded_extraction(sender, PROMPT, 60, parser=json.loads)))
    assert result == dict(BAD, title='', summary='')
    assert sender.await_count == 2


def test_no_retry_for_normal_or_ambiguous_document():
    raw = json.dumps(GOOD)
    sender = AsyncMock(return_value=raw)
    assert asyncio.run(guarded_extraction(sender, PROMPT, 60, parser=json.loads)) == raw
    assert sender.await_count == 1
    assert source_language(PROMPT.replace(CHINESE, '会计')) == ''
    assert not wrong_script_fields({'title':'会计政策（뮤직뱅크）'}, 'zh')
    assert source_language(PROMPT + PROMPT) == ''


def test_no_remaining_budget_never_resends():
    sender = AsyncMock(return_value=json.dumps(BAD))
    result = json.loads(asyncio.run(guarded_extraction(sender, PROMPT, 1, parser=json.loads)))
    assert result['title'] == '' and result['entities'] == BAD['entities']
    assert sender.await_count == 1
