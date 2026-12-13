"""Gemini GenerateContent REST/SSE codec. No independent HTTP or tool executor.

The native model parts are preserved, including opaque thought signatures.
Unsupported continuation or partial tool arguments fail closed; no synthesized
signatures or automatic paid retry. Deployment support is not inferred.
"""
from __future__ import annotations

from ... import secure_http

import copy
import json
import re
import urllib.parse
import urllib.request
import uuid
from typing import Any

from ...cardinal.media_contracts import NATIVE_MEDIA_TYPES
from ...cardinal.reasoning_control import effort_is_active
from ..base import ChatTurn, ProviderError, ProviderInterrupted, ProviderTransportError, ToolCall, UsageInfo, make_chat_text, matching_context
from ..http_sse import InterruptibleResponse, iter_sse_events, parse_sse_json_object, payload_error_message, post_json, read_response_bytes, standard_json_headers
from ..wire_projection import native_token_count, project_function_tools
from ..wire_contracts import gemini_on_level


class GeminiGenerateContentError(ProviderError):
    pass


def _error(message):
    return GeminiGenerateContentError(message, failover_allowed=False)


def _endpoint(provider, model_id):
    name = model_id.removeprefix('models/')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', name):
        raise _error('invalid GenerateContent model identifier')
    suffix = ':streamGenerateContent?alt=sse' if provider.stream else ':generateContent'
    return provider.base_url.rstrip('/') + '/models/' + urllib.parse.quote(name, safe='') + suffix


def _parts(content):
    if isinstance(content, str):
        return [{'text': content}] if content else []
    if not isinstance(content, list):
        raise _error('unsupported GenerateContent message content')
    out = []
    for block in content:
        if not isinstance(block, dict):
            raise _error('unsupported GenerateContent input part')
        kind = block.get('type')
        if kind in {'text', 'input_text', 'output_text'} and isinstance(block.get('text'), str):
            out.append({'text': block['text']})
        elif kind in {'image_url', 'input_image'}:
            url = block.get('image_url', block.get('url'))
            if isinstance(url, dict):
                url = url.get('url')
            match = re.fullmatch(r'data:([^;,]+);base64,(.+)', url or '') if isinstance(url, str) else None
            if not match or NATIVE_MEDIA_TYPES.get(match[1]) != 'image':
                raise _error('GenerateContent requires an approved inline image')
            out.append({'inlineData': {'mimeType': match[1], 'data': match[2]}})
        else:
            raise _error('unsupported GenerateContent input part; no silent conversion')
    return out


def _history(provider, messages):
    contents, systems = [], []
    pending = {}
    for message in messages:
        role = message.get('role')
        if role in {'system', 'developer'}:
            systems.extend(_parts(message.get('content') or ''))
        elif role == 'user':
            if pending:
                raise _error('unfinished GenerateContent tool cycle')
            parts = _parts(message.get('content') or '')
            if parts:
                contents.append({'role': 'user', 'parts': parts})
        elif role == 'assistant':
            if pending:
                raise _error('unfinished GenerateContent tool cycle')
            context = matching_context(message, provider) or {}
            parts = context.get('parts')
            ids = context.get('call_ids')
            calls = message.get('tool_calls') or []
            if isinstance(parts, list) and isinstance(ids, list):
                native = [p['functionCall'] for p in parts if isinstance(p, dict) and isinstance(p.get('functionCall'), dict)]
                if len(native) != len(ids) or len(ids) != len(calls):
                    raise _error('native tool history mismatch')
                for call_id, fn, generic in zip(ids, native, calls):
                    if call_id != generic.get('id') or fn.get('name') != (generic.get('function') or {}).get('name') or call_id in pending:
                        raise _error('native tool identity mismatch')
                    pending[call_id] = fn
                parts = copy.deepcopy(parts)
            else:
                # Never invent a signature or replay foreign calls as native.
                parts = _parts(message.get('content') or '')
                for call in calls:
                    fn = call.get('function') or {}
                    cid = call.get('id')
                    if not isinstance(cid, str) or not cid or cid in pending or not isinstance(fn.get('name'), str):
                        raise _error('invalid historical tool call')
                    args = ToolCall(cid, fn['name'], fn.get('arguments', '')).validated_arguments()
                    pending[cid] = {'name': fn['name'], 'args': args}
                    parts.append({'functionCall': pending[cid]})
            if parts:
                contents.append({'role': 'model', 'parts': parts})
        elif role == 'tool':
            fn = pending.pop(message.get('tool_call_id'), None)
            if fn is None:
                raise _error('unmatched GenerateContent tool result')
            response = {'name': fn['name'], 'response': {'output': message.get('content', '')}}
            if fn.get('id'):
                response['id'] = fn['id']
            media = []
            refs = []
            for index, (mime, data) in enumerate(message.get('_kiro_inline_mcp_images', ())):
                if mime not in NATIVE_MEDIA_TYPES:
                    raise _error('unsupported native tool media')
                name = f'media_{index}'
                media.append({'inlineData': {'mimeType': mime, 'data': data, 'displayName': name}})
                refs.append({'$ref': name})
            if media:
                response['parts'] = media
                response['response']['media'] = refs
            part = {'functionResponse': response}
            if contents and contents[-1]['role'] == 'user' and all('functionResponse' in p for p in contents[-1]['parts']):
                contents[-1]['parts'].append(part)
            else:
                contents.append({'role': 'user', 'parts': [part]})
        else:
            raise _error('unsupported GenerateContent message role')
    if pending:
        raise _error('unfinished GenerateContent tool cycle')
    return contents, systems


def _body(provider, messages, model, tools, reasoning_effort, thinking_mode):
    contents, systems = _history(provider, messages)
    body = copy.deepcopy(provider.extra_body)
    for key in ('contents', 'systemInstruction', 'system_instruction', 'tools', 'toolConfig', 'tool_config', 'continuationToken', 'continuation_token', 'model', 'stream'):
        body.pop(key, None)
    body['contents'] = contents
    if systems:
        body['systemInstruction'] = {'parts': systems}
    functions = project_function_tools(tools, shape='flat')
    if functions:
        body['tools'] = [{'functionDeclarations': [
            {'name': f['name'], 'description': f.get('description', ''), 'parametersJsonSchema': f['parameters']} for f in functions
        ]}]
    generation = body.pop('generationConfig', {})
    if not isinstance(generation, dict) or 'generation_config' in body:
        raise _error('GenerateContent requires generationConfig object')
    generation['candidateCount'] = 1
    if provider.temperature is not None:
        generation['temperature'] = provider.temperature
    if model is not None and model.max_output_tokens:
        generation.setdefault('maxOutputTokens', model.max_output_tokens)
    if thinking_mode == 'off':
        thinking = generation.get('thinkingConfig') or {}
        if not isinstance(thinking, dict):
            raise _error('invalid thinkingConfig')
        thinking.pop('thinkingLevel', None)
        thinking.pop('thinkingBudget', None)
        if model is not None and model.reasoning_can_disable is True:
            value = str(model.reasoning_disable_value or '').upper()
            if value == '0':
                thinking['thinkingBudget'] = 0
            else:
                raise _error('no verified GenerateContent thinking-off mapping')
        if thinking:
            generation['thinkingConfig'] = thinking
        else:
            generation.pop('thinkingConfig', None)
    elif model is not None and (thinking_mode == 'on' or reasoning_effort) and effort_is_active(model, thinking_mode):
        thinking = generation.get('thinkingConfig', {})
        if not isinstance(thinking, dict):
            raise _error('invalid thinkingConfig')
        mid = model.wire_model_id.removeprefix('models/')
        level = gemini_on_level(model, reasoning_effort or '')
        if re.match(r'gemini-[34](?:[.\-]|$)', mid) and level:
            thinking.pop('thinkingBudget', None)
            thinking['thinkingLevel'] = level.upper()
        elif reasoning_effort:
            raise _error('unmapped GenerateContent thinking level')
        elif thinking_mode == 'on' and model.reasoning_supported is True:
            # An old OFF budget or level cannot override an ON request.
            thinking.pop('thinkingLevel', None)
            thinking.pop('thinkingBudget', None)
            if re.match(r'gemini-2\.5-(?:flash|pro)(?:-|$)', mid) and model.reasoning_enable_value == '-1':
                thinking['thinkingBudget'] = -1
            elif model.reasoning_default_enabled is not True and model.reasoning_can_disable is True:
                raise _error('no verified GenerateContent thinking-on mapping')
        if thinking:
            generation['thinkingConfig'] = thinking
        else:
            generation.pop('thinkingConfig', None)
    body['generationConfig'] = generation
    return body


def _usage(raw):
    count = native_token_count
    thoughts = count(raw.get('thoughtsTokenCount'))
    return UsageInfo(input_tokens=count(raw.get('promptTokenCount')) + count(raw.get('toolUsePromptTokenCount')),
                     output_tokens=count(raw.get('candidatesTokenCount')) + thoughts,
                     cached_tokens=count(raw.get('cachedContentTokenCount')), reasoning_tokens=thoughts,
                     cached_tokens_reported='cachedContentTokenCount' in raw, reasoning_tokens_reported='thoughtsTokenCount' in raw)


def chat_completion_turn(provider, model_id, messages, on_text, *, on_reasoning=None, reasoning_effort=None,
                         thinking_mode='', model=None, cache_key='', tools=None, should_interrupt=None):
    del cache_key
    if should_interrupt and should_interrupt():
        raise ProviderInterrupted()
    body = _body(provider, messages, model, tools, reasoning_effort, thinking_mode)
    headers = standard_json_headers(provider, key_header='x-goog-api-key', key_prefix='')
    response = post_json(url=_endpoint(provider, model_id), headers=headers, body=body, timeout_seconds=provider.timeout_seconds,
                         error_type=GeminiGenerateContentError, opener=secure_http.open_request)
    parts, text, calls, ids, usage = [], [], [], [], {}
    finish, served = '', model_id
    with InterruptibleResponse(response, should_interrupt) as response:
        if provider.stream and 'text/event-stream' in response.headers.get('Content-Type', '').lower():
            payloads = (parse_sse_json_object(data) for _, data in iter_sse_events(response, should_interrupt) if data and data != '[DONE]')
        else:
            try:
                payloads = [json.loads(read_response_bytes(response, should_interrupt, interrupted_type=ProviderInterrupted).decode('utf-8'))]
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise _error('invalid GenerateContent JSON response') from exc
        for payload in payloads:
            if should_interrupt and should_interrupt():
                raise ProviderInterrupted(''.join(text))
            if not isinstance(payload, dict):
                raise _error('invalid GenerateContent response')
            err = payload_error_message(payload)
            if err:
                raise GeminiGenerateContentError(err)
            feedback = payload.get('promptFeedback') or {}
            if feedback.get('blockReason') not in (None, '', 'BLOCK_REASON_UNSPECIFIED'):
                raise _error('GenerateContent prompt blocked')
            if isinstance(payload.get('usageMetadata'), dict):
                usage.update(payload['usageMetadata'])
            served = str(payload.get('modelVersion') or served)
            candidates = payload.get('candidates') or []
            if len(candidates) > 1:
                raise _error('multiple candidates are not supported')
            if not candidates:
                continue
            candidate = candidates[0]
            finish = candidate.get('finishReason') or finish
            for part in (candidate.get('content') or {}).get('parts', []):
                if not isinstance(part, dict) or any(k in part for k in ('inlineData', 'fileData', 'executableCode', 'codeExecutionResult')):
                    raise _error('unhandled GenerateContent output part')
                if 'functionCall' in part:
                    fn = part['functionCall']
                    if not isinstance(fn, dict) or not isinstance(fn.get('name'), str) or not isinstance(fn.get('args', {}), dict) or 'partialArgs' in fn or fn.get('willContinue'):
                        raise _error('incomplete or invalid GenerateContent tool call')
                    cid = fn.get('id') or ('gemini_local_' + uuid.uuid4().hex)
                    if not isinstance(cid, str) or cid in ids:
                        raise _error('duplicate or invalid GenerateContent tool id')
                    try:
                        call = ToolCall(cid, fn['name'], json.dumps(fn.get('args', {}), ensure_ascii=False, allow_nan=False))
                        call.validated_arguments()
                    except (ValueError, TypeError, RecursionError) as exc:
                        raise _error('invalid GenerateContent tool arguments') from exc
                    ids.append(cid); calls.append(call)
                if isinstance(part.get('text'), str):
                    delta = part['text']
                    if part.get('thought'):
                        if on_reasoning is not None:
                            on_reasoning(delta)
                    else:
                        text.append(delta); on_text(delta)
                # Keep each signed part verbatim, never merge across a signature.
                parts.append(copy.deepcopy(part))
    if should_interrupt and should_interrupt():
        raise ProviderInterrupted(''.join(text))
    if not finish:
        raise ProviderTransportError('GenerateContent response ended without a completion marker')
    if finish != 'STOP':
        raise _error(f'GenerateContent stopped with {finish}; incomplete tools not executed')
    return ChatTurn(''.join(text), tuple(calls), _usage(usage), served,
                    {'provider_id': provider.id, 'transport': provider.type, 'data': {'parts': parts, 'call_ids': ids}})


chat_completion = make_chat_text(lambda: chat_completion_turn)
