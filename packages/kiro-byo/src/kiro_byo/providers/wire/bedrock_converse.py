"""Converse wire semantics only. Shared HTTP, auth, EventStream, usage and tool contracts."""
from __future__ import annotations

from ... import secure_http
import copy
import json
import re
import urllib.parse
import urllib.request
from ..base import ChatTurn, ProviderError, ProviderInterrupted, ProviderTransportError, ToolCall, UsageInfo, make_chat_text, matching_context
from ..eventstream import iter_eventstream
from ..http_sse import InterruptibleResponse, post_json, read_response_bytes, standard_json_headers
from ..wire_projection import native_token_count, project_function_tools
from ..wire_contracts import bedrock_adaptive_policy


def _error(message):
    return ProviderError(message, failover_allowed=False)


def _object(raw):
    try: result = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError) as exc: raise ProviderTransportError('invalid Converse JSON') from exc
    if not isinstance(result, dict): raise ProviderTransportError('invalid Converse JSON object')
    return result


def _content(content):
    if isinstance(content, str): return [{'text': content}] if content else []
    if not isinstance(content, list): raise _error('unsupported Converse input content')
    out = []
    for block in content:
        if not isinstance(block, dict): raise _error('invalid Converse content block')
        kind = block.get('type')
        if kind in ('text', 'input_text', 'output_text') and isinstance(block.get('text'), str):
            out.append({'text':block['text']})
        elif kind in ('image_url','input_image'):
            url = block.get('image_url', block.get('url'))
            if isinstance(url, dict): url = url.get('url')
            match = re.fullmatch(r'data:image/(png|jpeg|gif|webp);base64,([A-Za-z0-9+/=]+)', url or '') if isinstance(url,str) else None
            if not match: raise _error('Converse requires an approved inline image')
            out.append({'image': {'format': match[1], 'source': {'bytes':match[2]}}})
        else: raise _error('unsupported Converse input block')
    return out


def _call(block):
    if not isinstance(block, dict): raise _error('invalid Converse tool block')
    cid, name, args = block.get('toolUseId'), block.get('name'), block.get('input')
    if not isinstance(cid,str) or not cid or not isinstance(name,str) or not name or not isinstance(args,dict):
        raise _error('invalid Converse tool block')
    try:
        call = ToolCall(cid, name, json.dumps(args, ensure_ascii=False, allow_nan=False)); call.validated_arguments()
    except (ValueError, TypeError, RecursionError) as exc: raise _error('invalid Converse tool arguments') from exc
    return call


def _history(provider, messages):
    rows, systems, pending = [], [], set()
    for message in messages:
        role = message.get('role')
        if role in ('system','developer'):
            parts = _content(message.get('content') or '')
            if any('text' not in p for p in parts): raise _error('Converse system blocks must be text')
            systems.extend(parts); continue
        if role == 'tool':
            cid = message.get('tool_call_id')
            if cid not in pending: raise _error('unmatched Converse tool result')
            pending.remove(cid)
            content = message.get('content','')
            parts = [{'text':content if isinstance(content,str) else json.dumps(content,ensure_ascii=False)}]
            if message.get('_kiro_inline_mcp_images'): raise _error('Converse tool media not yet enabled')
            blocks = [{'toolResult':{'toolUseId':cid,'content':parts}}]; role = 'user'
        else:
            if pending: raise _error('unfinished Converse tool cycle')
            if role not in ('assistant','user'): raise _error('unsupported Converse message role')
            blocks = _content(message.get('content') or '')
            if role == 'assistant':
                calls = message.get('tool_calls') or []
                native = (matching_context(message, provider) or {}).get('content')
                if isinstance(native,list):
                    blocks = copy.deepcopy(native)
                    native_calls = [_call(b['toolUse']) for b in blocks if 'toolUse' in b]
                    if len(native_calls) != len(calls): raise _error('Converse tool history mismatch')
                    for n, generic in zip(native_calls,calls):
                        fn = generic.get('function') or {}
                        if n.call_id != generic.get('id') or n.name != fn.get('name') or n.validated_arguments() != ToolCall(n.call_id,n.name,fn.get('arguments','')).validated_arguments():
                            raise _error('Converse tool history mismatch')
                else:
                    native_calls = []
                    for generic in calls:
                        fn = generic.get('function') or {}
                        call = ToolCall(generic.get('id',''),fn.get('name',''),fn.get('arguments',''))
                        block = {'toolUseId':call.call_id,'name':call.name,'input':call.validated_arguments()}
                        native_calls.append(_call(block)); blocks.append({'toolUse':block})
                for call in native_calls:
                    if call.call_id in pending: raise _error('duplicate Converse tool id')
                    pending.add(call.call_id)
        if blocks:
            if rows and rows[-1]['role'] == role: rows[-1]['content'].extend(blocks)
            else: rows.append({'role':role,'content':blocks})
    if pending: raise _error('unfinished Converse tool cycle')
    return rows, systems


def _body(provider, messages, model, tools, reasoning_effort, thinking_mode):
    rows, systems = _history(provider,messages)
    body = copy.deepcopy(provider.extra_body)
    for key in ('messages','system','toolConfig','tools','tool_choice','stream','model'): body.pop(key,None)
    body['messages'] = rows
    if systems: body['system'] = systems
    functions = project_function_tools(tools, shape='flat')
    if functions:
        body['toolConfig'] = {'tools':[{'toolSpec':{'name':f['name'],'description':f.get('description') or f['name'],'inputSchema':{'json':f['parameters']}}} for f in functions]}
    config = body.pop('inferenceConfig',{})
    if not isinstance(config,dict): raise _error('invalid Converse inferenceConfig')
    if provider.temperature is not None: config['temperature'] = provider.temperature
    if model is not None and model.max_output_tokens: config.setdefault('maxTokens',model.max_output_tokens)
    if model is not None and model.reasoning_supported is True and (reasoning_effort or thinking_mode in ('on','off')):
        policy = bedrock_adaptive_policy(model.wire_model_id)
        if policy is None:
            if reasoning_effort or model.reasoning_can_disable is True:
                raise _error('Converse reasoning controls require a model-specific verified mapping')
            # A fixed-on model needs no invented enable switch.
        else:
            fields = body.get('additionalModelRequestFields', {})
            if not isinstance(fields, dict): raise _error('invalid Converse additionalModelRequestFields')
            if thinking_mode == 'off':
                if policy.off_value is None: raise _error('Converse model does not support thinking off')
                fields['thinking'] = {'type': policy.off_value}
            elif thinking_mode == 'on':
                fields['thinking'] = {'type': 'adaptive'}
            output = fields.get('output_config', {})
            if not isinstance(output, dict): raise _error('invalid Converse output_config')
            if thinking_mode == 'off':
                output.pop('effort', None)
            elif reasoning_effort:
                if reasoning_effort not in model.effort_supported_levels: raise _error('unadvertised Converse effort')
                output['effort'] = reasoning_effort
            if output: fields['output_config'] = output
            else: fields.pop('output_config', None)
            body['additionalModelRequestFields'] = fields
            if policy.forbid_sampling:
                for key in ('temperature', 'topP', 'topK'): config.pop(key, None)
    if config: body['inferenceConfig'] = config
    return body


def _usage(raw):
    count = native_token_count
    read, write = count(raw.get('cacheReadInputTokens')), count(raw.get('cacheWriteInputTokens'))
    return UsageInfo(input_tokens=count(raw.get('inputTokens'))+read+write,output_tokens=count(raw.get('outputTokens')),
                     cached_tokens=read,cache_write_tokens=write,cached_tokens_reported='cacheReadInputTokens' in raw,
                     cache_write_tokens_reported='cacheWriteInputTokens' in raw)


def _stream(response, interrupt, on_text, on_reasoning):
    blocks, opened, stopped = {}, set(), set()
    stop, usage, started, metadata = '', {}, False, False
    for headers, payload in iter_eventstream(response,interrupt):
        kind, event = headers.get(':message-type'), headers.get(':event-type')
        if kind in ('error','exception'):
            raise _error('Converse stream returned an upstream exception')
        if kind != 'event': raise ProviderTransportError('unexpected Converse EventStream message')
        row = _object(payload)
        if event == 'messageStart' and not started and not stop:
            if row.get('role') != 'assistant': raise _error('invalid Converse response role')
            started = True; continue
        if not started or metadata: raise _error('invalid Converse stream order')
        if event == 'metadata' and stop:
            if not isinstance(row.get('usage'),dict): raise _error('invalid Converse usage metadata')
            usage = row['usage']; metadata = True; continue
        if stop: raise _error('unexpected Converse event after messageStop')
        if event == 'messageStop':
            if opened: raise _error('unfinished Converse content block')
            stop = row.get('stopReason') or ''; continue
        idx = row.get('contentBlockIndex')
        if type(idx) is not int or not 0 <= idx < 4096 or idx in stopped: raise _error('invalid Converse content block index')
        if event == 'contentBlockStart':
            if idx in blocks: raise _error('duplicate Converse content block')
            start = row.get('start') or {}
            if 'toolUse' in start:
                blocks[idx] = {'toolUse':{**start['toolUse'],'input':''}}
            elif not start: blocks[idx] = {}
            else: raise _error('unsupported Converse content start')
            opened.add(idx)
        elif event == 'contentBlockDelta':
            delta = row.get('delta') or {}
            if len(delta) != 1: raise _error('invalid Converse delta')
            block = blocks.setdefault(idx,{}); opened.add(idx)
            key,value = next(iter(delta.items()))
            if key == 'text' and isinstance(value,str) and not (set(block)-{'text'}):
                block['text'] = block.get('text','')+value; on_text(value)
            elif key == 'toolUse' and 'toolUse' in block and isinstance(value,dict) and isinstance(value.get('input'),str):
                block['toolUse']['input'] += value['input']
            elif key == 'reasoningContent' and isinstance(value,dict) and not (set(block)-{'reasoningContent'}):
                if not value or set(value)-{'text','signature'} or not all(isinstance(v,str) for v in value.values()): raise _error('unsupported Converse reasoning delta')
                reason = block.setdefault('reasoningContent',{}).setdefault('reasoningText',{})
                for k,v in value.items(): reason[k] = reason.get(k,'')+v
                if on_reasoning and value.get('text'): on_reasoning(value['text'])
            else: raise _error('unsupported Converse content delta')
        elif event == 'contentBlockStop' and idx in opened:
            block = blocks[idx]
            if 'toolUse' in block:
                tool = block['toolUse']
                try: tool['input'] = ToolCall(tool.get('toolUseId',''),tool.get('name',''),tool['input']).validated_arguments()
                except (ValueError, TypeError, RecursionError) as exc: raise _error('invalid Converse tool arguments') from exc
            if not block: raise _error('empty Converse content block')
            opened.remove(idx); stopped.add(idx)
        else: raise _error('unknown or out-of-order Converse event')
    if not stop or not metadata or opened: raise ProviderTransportError('incomplete Converse stream')
    return [blocks[i] for i in sorted(blocks)], stop, usage


def chat_completion_turn(provider, model_id, messages, on_text, *, on_reasoning=None, reasoning_effort=None,
                         thinking_mode='', model=None, cache_key='', tools=None, should_interrupt=None):
    del cache_key
    if should_interrupt and should_interrupt(): raise ProviderInterrupted()
    if not model_id or len(model_id)>2048 or any(c.isspace() for c in model_id): raise _error('invalid Converse model identifier')
    if not provider.api_key: raise _error('Converse requires a Bedrock bearer API key')
    endpoint = provider.base_url.rstrip('/')+'/model/'+urllib.parse.quote(model_id,safe='')+('/converse-stream' if provider.stream else '/converse')
    body = _body(provider,messages,model,tools,reasoning_effort,thinking_mode)
    headers = standard_json_headers(provider)
    if provider.stream and not any(k.lower()=='accept' for k in provider.headers): headers['Accept']='application/vnd.amazon.eventstream'
    response = post_json(url=endpoint,headers=headers,body=body,timeout_seconds=provider.timeout_seconds,error_type=ProviderError,opener=secure_http.open_request)
    with InterruptibleResponse(response,should_interrupt) as response:
        if provider.stream:
            if 'application/vnd.amazon.eventstream' not in response.headers.get('Content-Type','').lower(): raise ProviderTransportError('expected Converse EventStream response')
            blocks, stop, usage = _stream(response,should_interrupt,on_text,on_reasoning)
        else:
            result = _object(read_response_bytes(response,should_interrupt))
            msg = (result.get('output') or {}).get('message') or {}
            if msg.get('role') != 'assistant': raise _error('invalid Converse response role')
            blocks,stop,usage = msg.get('content'),result.get('stopReason'),result.get('usage') or {}
    if should_interrupt and should_interrupt(): raise ProviderInterrupted()
    if stop not in ('end_turn','tool_use','stop_sequence'): raise _error('Converse did not complete normally; no tools executed')
    if not isinstance(blocks,list) or not isinstance(usage,dict): raise _error('invalid Converse result')
    texts, calls, ids = [], [], set()
    for block in blocks:
        if not isinstance(block,dict) or len(block)!=1: raise _error('invalid Converse output block')
        if isinstance(block.get('text'),str):
            texts.append(block['text'])
            if not provider.stream: on_text(block['text'])
        elif 'toolUse' in block:
            call = _call(block['toolUse'])
            if call.call_id in ids: raise _error('duplicate Converse tool id')
            ids.add(call.call_id); calls.append(call)
        elif 'reasoningContent' in block:
            reason = block['reasoningContent']
            if not isinstance(reason,dict): raise _error('invalid Converse reasoning content')
            if not provider.stream and on_reasoning and isinstance((reason.get('reasoningText') or {}).get('text'),str): on_reasoning(reason['reasoningText']['text'])
        else: raise _error('unsupported Converse output block')
    if bool(calls) != (stop=='tool_use'): raise _error('Converse stop reason does not match tool calls')
    return ChatTurn(''.join(texts),tuple(calls),_usage(usage),model_id,{'provider_id':provider.id,'transport':provider.type,'data':{'content':blocks}})


chat_completion = make_chat_text(lambda: chat_completion_turn)
