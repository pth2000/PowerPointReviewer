"""AI 讲稿审校专用的多协议流式对话客户端。

支持 OpenAI Chat Completions、OpenAI Responses、Anthropic Messages 与 Google Gemini
四种主流协议，统一完成流式取消、多形态思考内容隔离、连通性测试与模型列表拉取。
"""

from __future__ import annotations

import codecs
import json
import re
from collections.abc import Callable

from app.ai_studio.profiles import (
    PROTOCOL_ANTHROPIC,
    PROTOCOL_GEMINI,
    PROTOCOL_OPENAI_CHAT,
    PROTOCOL_OPENAI_RESPONSES,
    normalize_protocol,
    normalize_reasoning_effort,
    protocol_spec,
    resolve_endpoint_url,
    resolve_models_url,
    sanitize_headers,
)
from app.ai_studio.transport import NetworkError, StreamError, get_json, post_stream


class LLMError(RuntimeError):
    """表示请求、服务响应或响应解析失败。"""

    def __init__(self, message: str, *, response=None):
        self.user_message = message
        self.status_code = response.status_code if response is not None else None
        self.raw_response = response.text if response is not None else None
        if response is not None:
            message += f'\n\n原始响应（HTTP {self.status_code}）：\n{self.raw_response or "（空响应）"}'
        super().__init__(message)

_LINE_END = re.compile(r'\r\n|\r|\n')
_OPEN_TAG_RE = re.compile(r'^<(think|thinking|thought|reasoning)(?:\s+[^>]*)?>', re.IGNORECASE)
_OPEN_TAG_PREFIXES = ('<think', '<thinking', '<thought', '<reasoning')
_REASONING_KEYS = (
    'reasoning_content',
    'reasoning',
    'reasoning_text',
    'reasoning_details',
    'thinking',
    'thinking_content',
    'thought',
)
_REASONING_BLOCK_TYPES = frozenset({
    'thinking',
    'reasoning',
    'thought',
    'reasoning_text',
    'reasoning.text',
    'reasoning.summary',
    'summary_text',
})
_TEXT_BLOCK_TYPES = frozenset({'text', 'output_text'})

_ANTHROPIC_VERSION = '2023-06-01'
_ANTHROPIC_DEFAULT_MAX_TOKENS = 8192
_ANTHROPIC_THINKING_BUDGETS = {'low': 2048, 'medium': 6144, 'high': 12288}
_GEMINI_THINKING_BUDGETS = {'off': 0, 'low': 1024, 'medium': 4096, 'high': 10240}


def _extract_reasoning_value(value) -> str:
    """从字符串、对象或分块列表中提取可读的推理文本。"""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        btype = str(value.get('type') or '').lower()
        if btype in ('reasoning.encrypted', 'redacted_thinking'):
            return ''
        for field in ('text', 'thinking', 'summary', 'content'):
            part = value.get(field)
            if part:
                extracted = _extract_reasoning_value(part)
                if extracted:
                    return extracted
        return ''
    if isinstance(value, list):
        pieces: list[str] = []
        for item in value:
            extracted = _extract_reasoning_value(item)
            if extracted:
                pieces.append(extracted)
        return ''.join(pieces)
    return ''


def _split_content_value(value) -> tuple[str, str]:
    """将 ``content`` 拆分为 ``(reasoning_text, body_text)``，兼容分块数组与 thought 标记。"""
    if isinstance(value, str):
        return '', value
    if isinstance(value, list):
        reasoning_parts: list[str] = []
        body_parts: list[str] = []
        for part in value:
            if isinstance(part, str):
                body_parts.append(part)
                continue
            if not isinstance(part, dict):
                continue
            btype = str(part.get('type') or 'text').lower()
            is_thought = part.get('thought') is True or part.get('is_thought') is True
            if is_thought or btype in _REASONING_BLOCK_TYPES:
                extracted = _extract_reasoning_value(part)
                if extracted:
                    reasoning_parts.append(extracted)
            elif btype in _TEXT_BLOCK_TYPES:
                text = part.get('text')
                if isinstance(text, str) and text:
                    body_parts.append(text)
        return ''.join(reasoning_parts), ''.join(body_parts)
    return '', ''


class _BaseStudioStream:
    """统一 SSE / JSON 增量解码、思考标签剥离与结束校验基类。"""

    def __init__(self, on_update: Callable[[str, str], None] | None = None):
        self.on_update = on_update
        self.text: list[str] = []
        self.reasoning: list[str] = []
        self.completed = False
        self.finish_reason: str | None = None
        self._decoder = codecs.getincrementaldecoder('utf-8-sig')()
        self._mode: str | None = None
        self._lines = ''
        self._data: list[str] = []
        self._event = ''
        self._pending_content = ''
        self._closing_tag: str | None = None
        self._body_started = False
        self._updated = False

    def _emit(self, kind: str, text: str) -> None:
        if not text:
            return
        (self.reasoning if kind == 'reasoning' else self.text).append(text)
        self._updated = True
        if self.on_update is not None:
            self.on_update(kind, text)

    def _could_be_opening_tag(self, prefix: str) -> bool:
        """判断当前缓冲前缀是否可能是尚未收全的思考开始标签（如 ``<thi`` 或 ``<think attr``）。"""
        if not prefix:
            return True
        low = prefix.lower()
        if not low.startswith('<') or '>' in low or len(low) > 64:
            return False
        for tag in _OPEN_TAG_PREFIXES:
            if tag.startswith(low):
                return True
            if low.startswith(tag) and (len(low) == len(tag) or low[len(tag)].isspace()):
                return True
        return False

    def _content(self, text: str) -> None:
        if not text:
            return
        if self._body_started:
            self._emit('content', text)
            return
        self._pending_content += text
        while self._pending_content:
            if self._closing_tag is None:
                prefix = self._pending_content.lstrip()
                if not prefix:
                    return
                match = _OPEN_TAG_RE.match(prefix)
                if match:
                    tag_name = match.group(1).lower()
                    self._closing_tag = f'</{tag_name}>'
                    self._pending_content = prefix[match.end():]
                    continue
                if self._could_be_opening_tag(prefix):
                    return
                self._body_started = True
                self._emit('content', self._pending_content)
                self._pending_content = ''
                return

            low = self._pending_content.lower()
            end_idx = low.find(self._closing_tag)
            if end_idx >= 0:
                self._emit('reasoning', self._pending_content[:end_idx])
                remainder = self._pending_content[end_idx + len(self._closing_tag):]
                self._pending_content = remainder
                self._closing_tag = None
                if not remainder:
                    return
                continue

            keep = len(self._closing_tag) - 1
            if len(self._pending_content) > keep:
                self._emit('reasoning', self._pending_content[:-keep])
                self._pending_content = self._pending_content[-keep:]
            return

    def _handle_stream_event(self, event: str, data) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def _handle_non_stream(self, data) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def _dispatch(self) -> None:
        data = '\n'.join(self._data)
        event, self._event, self._data = self._event, '', []
        if not data:
            return
        if event == 'error':
            raise StreamError('AI 服务未能完成回复，请查看错误详情。')
        if data.strip() == '[DONE]':
            self.completed = True
            return
        self._handle_stream_event(event, json.loads(data))

    def _line(self, line: str) -> None:
        if not line:
            self._dispatch()
        elif not line.startswith(':'):
            field, _, value = line.partition(':')
            value = value.removeprefix(' ')
            if field == 'data':
                self._data.append(value)
            elif field == 'event':
                self._event = value

    def feed(self, content: bytes) -> bool:
        """接收任意大小的字节块，返回是否出现了实际模型输出。"""
        self._updated = False
        if self._mode == 'json':
            return False
        self._lines += self._decoder.decode(content)
        if self._mode is None:
            prefix = self._lines.lstrip()
            if not prefix:
                return False
            fields = ('data:', 'event:', 'id:', 'retry:', ':')
            if any(prefix.startswith(field) for field in fields):
                self._mode = 'sse'
                self._lines = prefix
            elif any(field.startswith(prefix) for field in fields):
                return False
            else:
                self._mode = 'json'
                self._lines = ''
                return False
        while match := _LINE_END.search(self._lines):
            if match.group() == '\r' and match.end() == len(self._lines):
                break
            self._line(self._lines[:match.start()])
            self._lines = self._lines[match.end():]
        return self._updated

    def finish(self, raw_response: str) -> str:
        if self._mode != 'sse':
            self._handle_non_stream(json.loads(raw_response))
            self.completed = True
        else:
            self._lines += self._decoder.decode(b'', final=True)
            for line in self._lines.splitlines():
                self._line(line)
            self._dispatch()
            if not self.completed:
                raise StreamError('AI 回复传输中断，当前页尚未完成，请重试。')
        if self._pending_content:
            self._emit('reasoning' if self._closing_tag else 'content', self._pending_content)
            self._pending_content = ''
        if self.finish_reason == 'length':
            raise StreamError('模型回复达到输出上限，当前页尚未完成，请重试或缩短讲稿。')
        if self.finish_reason in ('content_filter', 'tool_calls', 'function_call', 'error', 'refusal'):
            raise StreamError('模型未完成讲稿回复，请查看错误详情。')
        text = ''.join(self.text).strip()
        if not text:
            raise StreamError('模型未返回可用的讲稿正文，请重试或更换模型。')
        return text


class StudioChatStream(_BaseStudioStream):
    """解析 OpenAI Chat Completions SSE / JSON 流，稳健隔离多形态思考内容与正文。"""

    def _extract_message_reasoning(self, choice: dict, message: dict) -> str:
        for container in (message, choice):
            for key in _REASONING_KEYS:
                val = container.get(key)
                if val:
                    text = _extract_reasoning_value(val)
                    if text:
                        return text
        return ''

    def _message(self, data, *, streaming: bool) -> None:
        if not isinstance(data, dict):
            raise StreamError('AI 服务返回了无法识别的回复。')
        if 'error' in data and data['error'] is not None:
            raise StreamError('AI 服务未能完成回复，请查看错误详情。')
        choices = data.get('choices')
        if not choices:
            if streaming and isinstance(choices, list):
                return
            if streaming and isinstance(data.get('usage'), dict):
                return
            raise StreamError('AI 服务未返回有效的候选回复。')
        if not isinstance(choices, list) or not isinstance(choices[0], dict):
            raise StreamError('AI 服务返回了无法识别的回复。')

        choice = choices[0]
        message = choice.get('delta' if streaming else 'message')
        reason = choice.get('finish_reason')
        if message is None and streaming and reason is not None:
            message = {}
        if not isinstance(message, dict):
            raise StreamError('AI 服务返回了无法识别的回复。')

        reasoning_text = self._extract_message_reasoning(choice, message)
        if reasoning_text:
            self._emit('reasoning', reasoning_text)

        block_reasoning, body_text = _split_content_value(message.get('content'))
        if block_reasoning and block_reasoning != reasoning_text:
            self._emit('reasoning', block_reasoning)
        if body_text:
            self._content(body_text)

        if reason is not None:
            self.finish_reason = reason
            self.completed = True

    def _handle_stream_event(self, event: str, data) -> None:
        self._message(data, streaming=True)

    def _handle_non_stream(self, data) -> None:
        self._message(data, streaming=False)


class StudioResponsesStream(_BaseStudioStream):
    """解析 OpenAI Responses API SSE / JSON 流。"""

    def __init__(self, on_update: Callable[[str, str], None] | None = None):
        super().__init__(on_update)
        self._saw_text_delta = False
        self._saw_reasoning_delta = False

    @staticmethod
    def _extract_response_output(resp: dict) -> tuple[str, str]:
        reasoning_parts: list[str] = []
        body_parts: list[str] = []
        output = resp.get('output')
        if isinstance(output, list):
            for item in output:
                if not isinstance(item, dict):
                    continue
                itype = str(item.get('type') or '').lower()
                if itype == 'reasoning':
                    for key in ('summary', 'content', 'text'):
                        extracted = _extract_reasoning_value(item.get(key))
                        if extracted:
                            reasoning_parts.append(extracted)
                elif itype == 'message':
                    r_text, b_text = _split_content_value(item.get('content'))
                    if r_text:
                        reasoning_parts.append(r_text)
                    if b_text:
                        body_parts.append(b_text)
                elif itype in _TEXT_BLOCK_TYPES:
                    text = item.get('text')
                    if isinstance(text, str) and text:
                        body_parts.append(text)
        if not body_parts and isinstance(resp.get('output_text'), str):
            body_parts.append(resp['output_text'])
        return '\n'.join(p for p in reasoning_parts if p), ''.join(body_parts)

    def _finalize_response_obj(self, resp: dict, *, force_incomplete: bool = False) -> None:
        if not isinstance(resp, dict):
            raise StreamError('AI 服务返回了无法识别的回复。')
        status = str(resp.get('status') or '').lower()
        if status == 'failed' or (resp.get('error') is not None):
            raise StreamError('AI 服务未能完成回复，请查看错误详情。')

        r_text, b_text = self._extract_response_output(resp)
        if r_text and not self._saw_reasoning_delta:
            self._emit('reasoning', r_text)
        if b_text and not self._saw_text_delta:
            self._content(b_text)

        if force_incomplete or status == 'incomplete':
            details = resp.get('incomplete_details')
            reason = str(details.get('reason') or '').lower() if isinstance(details, dict) else ''
            self.finish_reason = 'length' if reason == 'max_output_tokens' else 'content_filter'
        else:
            self.finish_reason = 'stop'
        self.completed = True

    def _handle_stream_event(self, event: str, data) -> None:
        if not isinstance(data, dict):
            raise StreamError('AI 服务返回了无法识别的回复。')
        ev = event or str(data.get('type') or '')
        if ev in ('error', 'response.failed') or ('error' in data and data['error'] is not None):
            raise StreamError('AI 服务未能完成回复，请查看错误详情。')

        if ev == 'response.output_text.delta':
            delta = data.get('delta')
            if isinstance(delta, str) and delta:
                self._saw_text_delta = True
                self._content(delta)
            return

        if ev in (
            'response.reasoning_summary_text.delta',
            'response.reasoning_text.delta',
            'response.reasoning.delta',
        ):
            delta = data.get('delta')
            if isinstance(delta, str) and delta:
                self._saw_reasoning_delta = True
                self._emit('reasoning', delta)
            return

        if ev == 'response.reasoning_summary_part.done':
            if self._saw_reasoning_delta and self.reasoning and not self.reasoning[-1].endswith('\n'):
                self._emit('reasoning', '\n')
            return

        if ev == 'response.output_text.done':
            if not self._saw_text_delta and isinstance(data.get('text'), str):
                self._content(data['text'])
            return

        if ev in ('response.completed', 'response.done', 'response.incomplete'):
            resp = data.get('response') if isinstance(data.get('response'), dict) else data
            self._finalize_response_obj(resp, force_incomplete=(ev == 'response.incomplete'))

    def _handle_non_stream(self, data) -> None:
        self._finalize_response_obj(data)


class StudioAnthropicStream(_BaseStudioStream):
    """解析 Anthropic Messages API SSE / JSON 流。"""

    @staticmethod
    def _map_stop_reason(reason) -> str | None:
        if not reason:
            return None
        text = str(reason).lower()
        if text == 'max_tokens':
            return 'length'
        if text == 'refusal':
            return 'refusal'
        if text == 'tool_use':
            return 'tool_calls'
        return text

    def _handle_stream_event(self, event: str, data) -> None:
        if not isinstance(data, dict):
            raise StreamError('AI 服务返回了无法识别的回复。')
        ev = event or str(data.get('type') or '')
        if ev == 'error' or ('error' in data and data['error'] is not None):
            raise StreamError('AI 服务未能完成回复，请查看错误详情。')
        if ev == 'ping':
            return

        if ev == 'content_block_start':
            block = data.get('content_block')
            if isinstance(block, dict):
                btype = str(block.get('type') or '').lower()
                if btype == 'thinking' and isinstance(block.get('thinking'), str):
                    self._emit('reasoning', block['thinking'])
                elif btype == 'text' and isinstance(block.get('text'), str):
                    self._content(block['text'])
            return

        if ev == 'content_block_delta':
            delta = data.get('delta')
            if isinstance(delta, dict):
                dtype = str(delta.get('type') or '').lower()
                if dtype == 'thinking_delta' and isinstance(delta.get('thinking'), str):
                    self._emit('reasoning', delta['thinking'])
                elif dtype == 'text_delta' and isinstance(delta.get('text'), str):
                    self._content(delta['text'])
            return

        if ev == 'message_delta':
            delta = data.get('delta')
            if isinstance(delta, dict):
                mapped = self._map_stop_reason(delta.get('stop_reason'))
                if mapped is not None:
                    self.finish_reason = mapped
            return

        if ev == 'message_stop':
            self.completed = True

    def _handle_non_stream(self, data) -> None:
        if not isinstance(data, dict):
            raise StreamError('AI 服务返回了无法识别的回复。')
        if 'error' in data and data['error'] is not None:
            raise StreamError('AI 服务未能完成回复，请查看错误详情。')
        content = data.get('content')
        if not isinstance(content, list):
            raise StreamError('AI 服务未返回有效的候选回复。')
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = str(block.get('type') or '').lower()
            if btype == 'thinking' and isinstance(block.get('thinking'), str):
                self._emit('reasoning', block['thinking'])
            elif btype == 'text' and isinstance(block.get('text'), str):
                self._content(block['text'])
        mapped = self._map_stop_reason(data.get('stop_reason'))
        if mapped is not None:
            self.finish_reason = mapped


class StudioGeminiStream(_BaseStudioStream):
    """解析 Google Gemini 原生流式 SSE 与 JSON 响应。"""

    def _process_chunk(self, data) -> None:
        if not isinstance(data, dict):
            raise StreamError('AI 服务返回了无法识别的回复。')
        if 'error' in data and data['error'] is not None:
            raise StreamError('AI 服务未能完成回复，请查看错误详情。')
        candidates = data.get('candidates')
        if not candidates:
            feedback = data.get('promptFeedback')
            if isinstance(feedback, dict) and feedback.get('blockReason'):
                self.finish_reason = 'content_filter'
                self.completed = True
            return
        if not isinstance(candidates, list) or not isinstance(candidates[0], dict):
            raise StreamError('AI 服务返回了无法识别的回复。')

        cand = candidates[0]
        content = cand.get('content')
        if isinstance(content, dict) and isinstance(content.get('parts'), list):
            for part in content['parts']:
                if not isinstance(part, dict):
                    continue
                text = part.get('text')
                if not isinstance(text, str) or not text:
                    continue
                if part.get('thought') is True:
                    self._emit('reasoning', text)
                else:
                    self._content(text)

        reason = cand.get('finishReason')
        if reason:
            upper = str(reason).upper()
            if upper == 'MAX_TOKENS':
                self.finish_reason = 'length'
            elif upper in ('SAFETY', 'RECITATION', 'BLOCKLIST', 'PROHIBITED_CONTENT', 'SPII'):
                self.finish_reason = 'content_filter'
            else:
                self.finish_reason = upper.lower()
            self.completed = True

    def _handle_stream_event(self, event: str, data) -> None:
        self._process_chunk(data)

    def _handle_non_stream(self, data) -> None:
        if isinstance(data, list):
            for chunk in data:
                self._process_chunk(chunk)
        else:
            self._process_chunk(data)


def _create_stream(protocol: str, on_update: Callable[[str, str], None] | None) -> _BaseStudioStream:
    proto = normalize_protocol(protocol)
    if proto == PROTOCOL_OPENAI_RESPONSES:
        return StudioResponsesStream(on_update)
    if proto == PROTOCOL_ANTHROPIC:
        return StudioAnthropicStream(on_update)
    if proto == PROTOCOL_GEMINI:
        return StudioGeminiStream(on_update)
    return StudioChatStream(on_update)


def _merge_headers(base: dict[str, str], extra: dict[str, str] | None) -> dict[str, str]:
    merged = dict(base)
    extras = sanitize_headers(extra)
    if not extras:
        return merged
    lower_to_key = {k.lower(): k for k in merged}
    for name, val in extras.items():
        existing = lower_to_key.get(name.lower())
        if existing is not None:
            del merged[existing]
        merged[name] = val
        lower_to_key[name.lower()] = name
    return merged


def _split_system_messages(messages: list[dict]) -> tuple[str, list[dict[str, str]]]:
    systems: list[str] = []
    turns: list[dict[str, str]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get('role') or 'user').strip().lower()
        raw_content = msg.get('content')
        content = raw_content if isinstance(raw_content, str) else _split_content_value(raw_content)[1]
        if role in ('system', 'developer'):
            if content:
                systems.append(content)
        else:
            mapped_role = 'assistant' if role == 'assistant' else 'user'
            turns.append({'role': mapped_role, 'content': content})
    return '\n\n'.join(systems).strip(), turns


def build_chat_request(
    *,
    protocol: str = PROTOCOL_OPENAI_CHAT,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict],
    reasoning_effort: str = 'auto',
    temperature: float | None = None,
    max_tokens: int | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[str, dict[str, str], dict]:
    """根据协议构造 ``(endpoint_url, headers, json_payload)``。"""
    proto = normalize_protocol(protocol)
    clean_base = str(base_url or '').strip()
    if not clean_base:
        raise LLMError('请在“接口配置”中填写服务地址。')
    clean_model = str(model or '').strip()
    if not clean_model:
        raise LLMError('请在“接口配置”中填写模型名称。')

    url = resolve_endpoint_url(proto, clean_base, model=clean_model)
    key = str(api_key or '').strip()
    effort = normalize_reasoning_effort(reasoning_effort)

    headers: dict[str, str] = {
        'Content-Type': 'application/json',
        'Accept': 'text/event-stream, application/json',
    }

    if proto == PROTOCOL_OPENAI_CHAT:
        if key:
            headers['Authorization'] = f'Bearer {key}'
        payload: dict = {
            'model': clean_model,
            'messages': messages,
            'stream': True,
        }
        if effort == 'off':
            payload['reasoning_effort'] = 'none'
        elif effort in ('low', 'medium', 'high'):
            payload['reasoning_effort'] = effort
        if temperature is not None:
            payload['temperature'] = float(temperature)
        if max_tokens is not None:
            payload['max_tokens'] = int(max_tokens)
        return url, _merge_headers(headers, extra_headers), payload

    if proto == PROTOCOL_OPENAI_RESPONSES:
        if key:
            headers['Authorization'] = f'Bearer {key}'
        instructions, turns = _split_system_messages(messages)
        payload = {
            'model': clean_model,
            'input': turns,
            'stream': True,
        }
        if instructions:
            payload['instructions'] = instructions
        if effort == 'off':
            payload['reasoning'] = {'effort': 'none'}
        elif effort in ('low', 'medium', 'high'):
            payload['reasoning'] = {'effort': effort, 'summary': 'auto'}
        if temperature is not None:
            payload['temperature'] = float(temperature)
        if max_tokens is not None:
            payload['max_output_tokens'] = int(max_tokens)
        return url, _merge_headers(headers, extra_headers), payload

    if proto == PROTOCOL_ANTHROPIC:
        headers['anthropic-version'] = _ANTHROPIC_VERSION
        if key:
            headers['x-api-key'] = key
        system_text, turns = _split_system_messages(messages)
        resolved_max = int(max_tokens) if max_tokens is not None else _ANTHROPIC_DEFAULT_MAX_TOKENS
        payload = {
            'model': clean_model,
            'messages': turns,
            'max_tokens': resolved_max,
            'stream': True,
        }
        if system_text:
            payload['system'] = system_text
        if effort == 'off':
            payload['thinking'] = {'type': 'disabled'}
        elif effort in _ANTHROPIC_THINKING_BUDGETS:
            budget = _ANTHROPIC_THINKING_BUDGETS[effort]
            if max_tokens is None:
                payload['max_tokens'] = max(resolved_max, budget + 4096)
            else:
                budget = min(budget, max(1024, resolved_max - 1024))
            payload['thinking'] = {'type': 'enabled', 'budget_tokens': budget}
        # Anthropic 启用扩展思考时要求不传非 1.0 温度，避免服务端直接 400
        if temperature is not None and effort not in _ANTHROPIC_THINKING_BUDGETS:
            payload['temperature'] = float(temperature)
        return url, _merge_headers(headers, extra_headers), payload

    # Google Gemini 原生协议
    if key:
        headers['x-goog-api-key'] = key
    system_text, turns = _split_system_messages(messages)
    contents = [
        {
            'role': 'model' if turn['role'] == 'assistant' else 'user',
            'parts': [{'text': turn['content']}],
        }
        for turn in turns
    ]
    payload = {'contents': contents}
    if system_text:
        payload['systemInstruction'] = {'parts': [{'text': system_text}]}
    gen_config: dict = {}
    if effort in _GEMINI_THINKING_BUDGETS:
        budget = _GEMINI_THINKING_BUDGETS[effort]
        if budget == 0:
            gen_config['thinkingConfig'] = {'thinkingBudget': 0}
        else:
            gen_config['thinkingConfig'] = {
                'includeThoughts': True,
                'thinkingBudget': budget,
            }
    if temperature is not None:
        gen_config['temperature'] = float(temperature)
    if max_tokens is not None:
        gen_config['maxOutputTokens'] = int(max_tokens)
    if gen_config:
        payload['generationConfig'] = gen_config
    return url, _merge_headers(headers, extra_headers), payload


def chat(
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict],
    timeout: int = 120,
    protocol: str = PROTOCOL_OPENAI_CHAT,
    reasoning_effort: str = 'auto',
    temperature: float | None = None,
    max_tokens: int | None = None,
    extra_headers: dict[str, str] | None = None,
    on_update: Callable[[str, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    on_connected: Callable[[], None] | None = None,
) -> str:
    """按指定协议调用大模型流式接口，分离推理与正文后返回完整正文。"""
    proto = normalize_protocol(protocol)
    url, headers, payload = build_chat_request(
        protocol=proto,
        base_url=base_url,
        api_key=api_key,
        model=model,
        messages=messages,
        reasoning_effort=reasoning_effort,
        temperature=temperature,
        max_tokens=max_tokens,
        extra_headers=extra_headers,
    )

    stream = _create_stream(proto, on_update)
    try:
        response = post_stream(
            url,
            headers=headers,
            payload=payload,
            timeout=timeout,
            on_chunk=stream.feed,
            cancelled=cancelled or (lambda: False),
            on_connected=on_connected,
        )
    except NetworkError as exc:
        raise LLMError(str(exc), response=exc.response) from exc

    if response.status_code != 200:
        spec = protocol_spec(proto)
        message = {
            400: f'请求参数未被 {spec.label} 接口接受，请检查协议类型、模型名称或高级参数。',
            401: 'API Key 无效或已过期，请在“接口配置”中重新填写。',
            403: '账号无权使用此 AI 服务，请检查账号权限和 API Key。',
            404: f'找不到所选 {spec.label} 端点或模型，请检查接口协议、服务地址与模型名称。',
            429: 'AI 服务请求过于频繁或可用额度不足，请稍后重试并检查账号额度。',
        }.get(response.status_code, 'AI 服务未能完成请求，请检查模型配置或稍后重试。')
        raise LLMError(message, response=response)

    try:
        return stream.finish(response.text)
    except StreamError as exc:
        raise LLMError(str(exc), response=response) from exc
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        spec = protocol_spec(proto)
        raise LLMError(
            f'未能读取 AI 服务的回复，请确认服务地址与所选协议（{spec.label}）匹配后重试。',
            response=response,
        ) from exc


def test_connection(
    *,
    base_url: str,
    api_key: str,
    model: str,
    timeout: int = 30,
    protocol: str = PROTOCOL_OPENAI_CHAT,
    reasoning_effort: str = 'auto',
    temperature: float | None = None,
    max_tokens: int | None = None,
    extra_headers: dict[str, str] | None = None,
    cancelled: Callable[[], bool] | None = None,
    on_update: Callable[[str, str], None] | None = None,
    on_connected: Callable[[], None] | None = None,
) -> str:
    """用最小请求验证多协议接口参数，并返回模型回复。"""
    return chat(
        protocol=protocol,
        base_url=base_url,
        api_key=api_key,
        model=model,
        timeout=max(int(timeout or 30), 30),
        reasoning_effort=reasoning_effort,
        temperature=temperature,
        max_tokens=max_tokens,
        extra_headers=extra_headers,
        cancelled=cancelled,
        on_update=on_update,
        on_connected=on_connected,
        messages=[{'role': 'user', 'content': '回复两个字：就绪'}],
    )


def parse_models_payload(protocol: str, payload) -> list[str]:
    """按协议解析模型列表 JSON，返回排序后的去重模型 ID 列表。"""
    if not isinstance(payload, dict):
        raise ValueError('模型列表响应应为 JSON 对象')

    proto = normalize_protocol(protocol)
    models: set[str] = set()

    if proto == PROTOCOL_GEMINI:
        entries = payload.get('models')
        if not isinstance(entries, list):
            raise ValueError('Gemini 模型列表应包含 models 数组')
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            methods = entry.get('supportedGenerationMethods')
            if isinstance(methods, list) and 'generateContent' not in methods:
                continue
            raw_name = str(entry.get('name') or entry.get('id') or '').strip()
            if raw_name.startswith('models/'):
                raw_name = raw_name[len('models/'):]
            if raw_name:
                models.add(raw_name)
        return sorted(models, key=lambda name: (name.casefold(), name))

    entries = payload.get('data')
    if not isinstance(entries, list):
        entries = payload.get('models')
    if not isinstance(entries, list):
        raise ValueError('模型列表应为数组')

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_id = entry.get('id') or entry.get('name')
        if isinstance(raw_id, str) and raw_id.strip():
            models.add(raw_id.strip())
    if entries and not models:
        raise ValueError('模型列表中没有有效的模型名称')
    return sorted(models, key=lambda name: (name.casefold(), name))


def list_models(
    *,
    base_url: str,
    api_key: str = '',
    protocol: str = PROTOCOL_OPENAI_CHAT,
    timeout: int = 15,
    extra_headers: dict[str, str] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> list[str]:
    """按协议查询模型列表，支持中途取消。"""
    proto = normalize_protocol(protocol)
    clean_base = str(base_url or '').strip()
    if not clean_base:
        raise LLMError('请先填写服务地址。')

    url = resolve_models_url(proto, clean_base)
    headers: dict[str, str] = {'Accept': 'application/json'}
    key = str(api_key or '').strip()
    if proto in (PROTOCOL_OPENAI_CHAT, PROTOCOL_OPENAI_RESPONSES):
        if key:
            headers['Authorization'] = f'Bearer {key}'
    elif proto == PROTOCOL_ANTHROPIC:
        headers['anthropic-version'] = _ANTHROPIC_VERSION
        if key:
            headers['x-api-key'] = key
    elif proto == PROTOCOL_GEMINI:
        if key:
            headers['x-goog-api-key'] = key
    headers = _merge_headers(headers, extra_headers)

    try:
        response = get_json(
            url,
            headers=headers,
            timeout=timeout,
            cancelled=cancelled or (lambda: False),
        )
    except NetworkError as exc:
        raise LLMError(str(exc), response=exc.response) from exc

    if response.status_code != 200:
        message = {
            401: 'API Key 无效或已过期，请重新填写。',
            403: '无法访问模型列表，请检查账号权限和 API Key。',
            404: '此服务未提供模型列表，可手动填写模型名称。',
            405: '此服务未提供模型列表，可手动填写模型名称。',
            429: '请求过于频繁，请稍后重试。',
        }.get(response.status_code, '未能获取模型列表，请稍后重试或手动填写模型名称。')
        raise LLMError(message, response=response)

    try:
        return parse_models_payload(proto, json.loads(response.text))
    except (ValueError, KeyError, TypeError) as exc:
        raise LLMError('未能读取模型列表，可手动填写模型名称。', response=response) from exc
