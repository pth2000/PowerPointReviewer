"""AI 审校工作台核心流水线：自适应分批优化、选词读法推荐、JSON 解析与规则护栏校验。"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass

from app.ai_studio import llm as studio_llm
from app.ai_studio.cache import StudioCache
from app.ai_studio.lexicon import (
    EffectiveRule,
    ResolvedLexicon,
    violates_keep_protection,
)
from app.ai_studio.model import (
    EditSuggestion,
    ReadingOption,
    WordReadingResult,
    anchor_edit,
    diff_segment_to_suggestions,
)
from app.ai_studio.prompts import (
    PROTOCOL_VERSION,
    WORD_READINGS_PROMPT_VERSION,
    StudioScenario,
    build_batch_messages,
    build_word_readings_messages,
)
from app.ai_studio.script import ScriptDocument, sha256_data

_FENCE_RE = re.compile(r'```(?:json)?\s*([\s\S]*?)```', re.IGNORECASE)
_TRAILING_COMMA_RE = re.compile(r',(\s*[}\]])')


class ResponseParseError(ValueError):
    """模型返回内容无法解析为预期 JSON 结构。"""

    def __init__(self, message: str, raw_text: str):
        super().__init__(message)
        self.raw_text = raw_text


def extract_json_object(raw_text: str) -> dict:
    """容错提取模型回复中的 JSON 对象，支持代码块包裹与尾部多余逗号。"""
    text = str(raw_text or '').strip()
    if not text:
        raise ResponseParseError('模型返回了空内容。', text)

    candidates = [text]
    for match in _FENCE_RE.finditer(text):
        inner = match.group(1).strip()
        if inner:
            candidates.insert(0, inner)

    first_brace = text.find('{')
    last_brace = text.rfind('}')
    if 0 <= first_brace < last_brace:
        candidates.append(text[first_brace:last_brace + 1])

    for cand in candidates:
        for attempt in (cand, _TRAILING_COMMA_RE.sub(r'\1', cand)):
            try:
                parsed = json.loads(attempt)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                return parsed
    raise ResponseParseError('未能从模型回复中解析出有效的 JSON 结果。', text)


@dataclass
class ParseBatchOutcome:
    """单批次解析后的按页建议及护栏拦截提示。"""

    by_page: dict[int, list[EditSuggestion]]
    guarded_terms: list[str]
    skipped_unanchored: int = 0


def parse_patch_response(
    raw_text: str,
    document: ScriptDocument,
    expected_pages: list[int],
    resolved: ResolvedLexicon,
) -> ParseBatchOutcome:
    """解析局部补丁响应，确定性锚定原文并执行 ``keep`` 护栏检查。"""
    data = extract_json_object(raw_text)
    raw_edits = data.get('edits')
    if not isinstance(raw_edits, list):
        raise ResponseParseError('模型返回缺少 edits 列表。', raw_text)

    expected_set = set(expected_pages)
    by_page: dict[int, list[EditSuggestion]] = {page: [] for page in expected_pages}
    occupied_by_seg: dict[str, list[tuple[int, int]]] = {}
    guarded: list[str] = []
    skipped = 0

    for item in raw_edits:
        if not isinstance(item, dict):
            skipped += 1
            continue
        seg = document.segment_by_id(str(item.get('seg_id') or ''))
        if seg is None or seg.page not in expected_set:
            skipped += 1
            continue
        original = item.get('original')
        replacement = item.get('replacement')
        raw_occ = item.get('occurrence')
        if (not isinstance(original, str) or not original or not isinstance(replacement, str)
                or (raw_occ is not None and (type(raw_occ) is not int or raw_occ < 1))):
            skipped += 1
            continue
        occupied = occupied_by_seg.setdefault(seg.seg_id, [])
        span = anchor_edit(seg.text, original, occurrence=raw_occ, occupied=occupied)
        if span is None:
            skipped += 1
            continue

        start, end = span
        if document.mark and document.mark in (seg.text[:start] + replacement + seg.text[end:]):
            skipped += 1
            continue
        if original == replacement:
            continue
        protected_label = violates_keep_protection(seg.text, start, end, replacement, resolved)
        if protected_label is not None:
            if protected_label not in guarded:
                guarded.append(protected_label)
            continue

        occupied.append(span)
        raw_cat = str(item.get('category') or 'pronunciation').strip().lower()
        category = raw_cat if raw_cat in ('pronunciation', 'term', 'expression') else 'pronunciation'
        by_page[seg.page].append(EditSuggestion(
            page=seg.page,
            seg_index=seg.seg_index,
            start=start,
            end=end,
            original=seg.text[start:end],
            replacement=replacement,
            reason=str(item.get('reason') or '').strip(),
            category=category,
            source='ai',
            status='pending',
        ))

    if skipped and skipped == len(raw_edits):
        raise ResponseParseError('模型返回的修改无法与原讲稿对应。', raw_text)
    for page in by_page:
        by_page[page].sort(key=lambda s: (s.seg_index, s.start))
    return ParseBatchOutcome(by_page=by_page, guarded_terms=guarded, skipped_unanchored=skipped)


def parse_rewrite_response(
    raw_text: str,
    document: ScriptDocument,
    expected_pages: list[int],
    resolved: ResolvedLexicon,
    *,
    require_all_segments: bool = False,
) -> ParseBatchOutcome:
    """解析整段改写响应，通过词级差异切分为可逐项审阅的建议并检查 ``keep`` 护栏。"""
    data = extract_json_object(raw_text)
    raw_segments = data.get('segments')
    if not isinstance(raw_segments, list):
        raise ResponseParseError('模型返回缺少 segments 列表。', raw_text)

    expected_set = set(expected_pages)
    by_page: dict[int, list[EditSuggestion]] = {page: [] for page in expected_pages}
    guarded: list[str] = []
    seen: set[str] = set()

    for item in raw_segments:
        if not isinstance(item, dict):
            continue
        seg = document.segment_by_id(str(item.get('seg_id') or ''))
        if seg is None or seg.page not in expected_set or seg.is_empty:
            continue
        if seg.seg_id in seen:
            raise ResponseParseError(f'模型重复返回了第 {seg.page} 页的同一片段。', raw_text)
        seen.add(seg.seg_id)
        if not isinstance(item.get('text'), str):
            raise ResponseParseError(f'模型没有返回第 {seg.page} 页的有效正文。', raw_text)
        revised = item['text'].strip()
        if not revised or revised == seg.text:
            continue
        if document.mark and document.mark in revised:
            raise ResponseParseError(f'模型在第 {seg.page} 页的片段内加入了页内分隔符。', raw_text)
        reason = str(item.get('reason') or '').strip()
        sugs = diff_segment_to_suggestions(
            seg.page, seg.seg_index, seg.text, revised,
            reason=reason, category='expression', source='ai',
        )
        for sug in sugs:
            protected_label = violates_keep_protection(seg.text, sug.start, sug.end, sug.replacement, resolved)
            if protected_label is not None:
                if protected_label not in guarded:
                    guarded.append(protected_label)
                continue
            by_page[seg.page].append(sug)

    if not seen and raw_segments:
        raise ResponseParseError('模型返回的片段编号与待处理页面不匹配。', raw_text)
    if require_all_segments:
        missing_pages = [
            page for page in expected_pages
            if any(not seg.is_empty and seg.seg_id not in seen for seg in document.slide(page).segments)
        ]
        if missing_pages:
            pages = '、'.join(map(str, missing_pages))
            raise ResponseParseError(f'模型未返回第 {pages} 页的完整讲稿。', raw_text)

    for page in by_page:
        by_page[page].sort(key=lambda s: (s.seg_index, s.start))
    return ParseBatchOutcome(by_page=by_page, guarded_terms=guarded)


def parse_word_readings_response(
    raw_text: str,
    word: str,
    *,
    context: str = '',
) -> WordReadingResult:
    """解析模型返回的多套朗读建议方案，容错去重并标出保持原样项。"""
    data = extract_json_object(raw_text)
    clean_word = str(word or '').strip()
    meaning = str(data.get('meaning') or '').strip()
    raw_options = data.get('options')
    if not isinstance(raw_options, list):
        raw_options = data.get('readings') if isinstance(data.get('readings'), list) else data.get('suggestions')
    if not isinstance(raw_options, list):
        raise ResponseParseError('模型返回缺少 options 列表。', raw_text)

    options: list[ReadingOption] = []
    seen: set[str] = set()
    for item in raw_options:
        if isinstance(item, str):
            text = item.strip()
            style = ''
            note = ''
            keep_flag = (text == clean_word)
        elif isinstance(item, dict):
            text = str(item.get('text') or item.get('reading') or '').strip()
            style = str(item.get('style') or item.get('label') or '').strip()
            note = str(item.get('note') or item.get('reason') or '').strip()
            keep_flag = bool(item.get('keep_original', False)) or (text == clean_word)
        else:
            continue
        if not text:
            continue
        # 大小写对双语 TTS 发音有实质区别（如 SAAS 逐字母 vs saas 拼读），按精确文本去重
        if text in seen:
            continue
        seen.add(text)
        if keep_flag and not style:
            style = '保持原样'
        options.append(ReadingOption(
            text=text,
            style=style,
            note=note,
            keep_original=keep_flag,
        ))

    if not options:
        raise ResponseParseError('模型未返回可用的朗读方案。', raw_text)

    return WordReadingResult(
        word=clean_word,
        context=str(context or '').strip(),
        meaning=meaning,
        options=tuple(options[:6]),
        from_cache=False,
    )


def _llm_cache_extras(llm_config: dict) -> dict:
    """提取影响模型输出的非默认接口参数，供批处理与读法推荐缓存键共用。"""
    extras: dict = {}
    if llm_config.get('protocol') and llm_config.get('protocol') != 'openai_chat':
        extras['api_protocol'] = llm_config['protocol']
    if llm_config.get('reasoning_effort') and llm_config.get('reasoning_effort') != 'auto':
        extras['reasoning_effort'] = llm_config['reasoning_effort']
    if llm_config.get('temperature') is not None:
        extras['temperature'] = llm_config['temperature']
    if llm_config.get('max_tokens') is not None:
        extras['max_tokens'] = llm_config['max_tokens']
    return extras


def _build_chat_kwargs(
    llm_config: dict,
    *,
    model_name: str,
    messages: list[dict],
    on_stream: Callable[[str, str], None] | None,
    cancelled: Callable[[], bool] | None,
    on_connected: Callable[[], None] | None,
    include_protocol_options: bool,
) -> dict:
    """组装大模型流式请求参数，自定义 ``chat_fn`` 测试桩时仅传入核心字段。"""
    kwargs: dict = {
        'base_url': llm_config.get('base_url', ''),
        'api_key': llm_config.get('api_key', ''),
        'model': model_name,
        'messages': messages,
        'timeout': int(llm_config.get('timeout') or 120),
        'on_update': on_stream,
        'cancelled': cancelled,
    }
    if include_protocol_options:
        if llm_config.get('protocol') and llm_config['protocol'] != 'openai_chat':
            kwargs['protocol'] = llm_config['protocol']
        if llm_config.get('reasoning_effort') and llm_config['reasoning_effort'] != 'auto':
            kwargs['reasoning_effort'] = llm_config['reasoning_effort']
        if llm_config.get('temperature') is not None:
            kwargs['temperature'] = llm_config['temperature']
        if llm_config.get('max_tokens') is not None:
            kwargs['max_tokens'] = llm_config['max_tokens']
        if llm_config.get('extra_headers'):
            kwargs['extra_headers'] = llm_config['extra_headers']
        if on_connected is not None:
            kwargs['on_connected'] = on_connected
    return kwargs


def suggest_word_readings(
    word: str,
    *,
    context: str = '',
    surrounding_examples: tuple[str, ...] | list[str] = (),
    existing_rule: EffectiveRule | None = None,
    llm_config: dict,
    cache: StudioCache | None = None,
    bypass_cache: bool = False,
    chat_fn: Callable | None = None,
    on_stage: Callable[[str], None] | None = None,
    on_stream: Callable[[str, str], None] | None = None,
    on_trace_start: Callable[[str], None] | None = None,
    on_connected: Callable[[], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> WordReadingResult:
    """结合讲稿上下文，让 AI 为指定词语生成多套中文 TTS 建议读法。"""
    clean_word = str(word or '').strip()
    if not clean_word:
        raise ValueError('请先选中或输入需要推荐读法的词语。')

    clean_context = str(context or '').strip()
    clean_examples = tuple(
        s.strip() for s in surrounding_examples
        if s and s.strip() and s.strip() != clean_context
    )[:2]
    model_name = str(llm_config.get('model') or '').strip()

    messages = build_word_readings_messages(
        clean_word,
        context=clean_context,
        surrounding_examples=clean_examples,
        existing_rule=existing_rule,
    )
    cache_payload = {
        'proto': PROTOCOL_VERSION,
        'prompt_v': WORD_READINGS_PROMPT_VERSION,
        'kind': 'word_readings',
        'messages': messages,
        'base_url': llm_config.get('base_url', ''),
        'model': model_name,
        **_llm_cache_extras(llm_config),
    }
    cache_key = sha256_data(cache_payload)
    if cache is not None and not bypass_cache:
        cached = cache.get_readings(cache_key)
        if cached is not None:
            loaded = WordReadingResult.from_dict(cached, from_cache=True)
            if loaded.options:
                return loaded

    if cancelled and cancelled():
        raise InterruptedError('AI 处理已停止')

    if on_stage:
        on_stage(f'正在为“{clean_word}”推荐读法…')
    if on_trace_start:
        on_trace_start(f'读法推荐 · {clean_word}')

    chat = chat_fn or studio_llm.chat
    call_kwargs = _build_chat_kwargs(
        llm_config,
        model_name=model_name,
        messages=messages,
        on_stream=on_stream,
        cancelled=cancelled,
        on_connected=on_connected,
        include_protocol_options=(chat_fn is None),
    )
    raw = chat(**call_kwargs)
    result = parse_word_readings_response(raw, clean_word, context=clean_context)
    if cache is not None:
        cache.put_readings(cache_key, result.to_dict())
    return result


def optimize_pages(
    document: ScriptDocument,
    selected_pages: list[int],
    scenario: StudioScenario,
    resolved: ResolvedLexicon,
    *,
    llm_config: dict,
    extra_instruction: str = '',
    cache: StudioCache | None = None,
    chat_fn: Callable | None = None,
    on_batch_start: Callable[[list[int], int, int], None] | None = None,
    on_page_ready: Callable[[int, list[EditSuggestion], bool, list[str]], None] | None = None,
    on_page_error: Callable[[int, str, str], None] | None = None,
    on_stage: Callable[[str], None] | None = None,
    on_stream: Callable[[str, str], None] | None = None,
    on_trace_start: Callable[[str], None] | None = None,
    on_connected: Callable[[], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> dict:
    """按自适应批次优化已选页面，命中缓存立即返回，单批失败不阻断其余批次。"""
    chat = chat_fn or studio_llm.chat
    batches = document.build_batches(set(selected_pages))
    summary = {
        'total_pages': sum(len(b) for b in batches),
        'succeeded': 0,
        'failed': 0,
        'cached_pages': 0,
        'skipped_edits': 0,
        'guarded_terms': [],
        'cancelled': False,
    }
    if not batches:
        return summary

    model_name = str(llm_config.get('model') or '').strip()

    for batch_idx, batch_pages in enumerate(batches, start=1):
        if cancelled and cancelled():
            summary['cancelled'] = True
            break
        if on_batch_start:
            on_batch_start(batch_pages, batch_idx, len(batches))

        messages = build_batch_messages(
            document, batch_pages, scenario, resolved,
            extra_instruction=extra_instruction,
        )
        batch_key_payload = {
            'proto': PROTOCOL_VERSION,
            'kind': 'batch',
            'model': model_name,
            'base_url': llm_config.get('base_url', ''),
            'scenario_mode': scenario.mode,
            'mark': document.mark,
            'rules': resolved.signature_data(document.full_plain_text(batch_pages)),
            'messages': messages,
            **_llm_cache_extras(llm_config),
        }
        batch_key = sha256_data(batch_key_payload)

        cached_payload = cache.get_batch(batch_key) if cache is not None else None
        if cached_payload is not None:
            summary['skipped_edits'] += int(cached_payload.get('skipped_edits') or 0)
            raw_by_page = cached_payload.get('by_page') or {}
            guarded = list(cached_payload.get('guarded_terms') or [])
            for term in guarded:
                if term not in summary['guarded_terms']:
                    summary['guarded_terms'].append(term)
            for page in batch_pages:
                sugs = [
                    sug for item in raw_by_page.get(str(page), [])
                    if (sug := EditSuggestion.from_dict(item)) is not None
                ]
                summary['succeeded'] += 1
                summary['cached_pages'] += 1
                if on_page_ready:
                    on_page_ready(page, sugs, True, guarded)
            continue

        page_desc = f'第 {batch_pages[0]} 页' if len(batch_pages) == 1 else f'第 {batch_pages[0]}–{batch_pages[-1]} 页'
        if on_stage:
            on_stage(f'正在处理 {page_desc}（批次 {batch_idx}/{len(batches)}）')
        if on_trace_start:
            trace_title = f'{page_desc}' if len(batches) == 1 else f'批次 {batch_idx}/{len(batches)} · {page_desc}'
            on_trace_start(trace_title)

        try:
            call_kwargs = _build_chat_kwargs(
                llm_config,
                model_name=model_name,
                messages=messages,
                on_stream=on_stream,
                cancelled=cancelled,
                on_connected=on_connected,
                include_protocol_options=(chat_fn is None),
            )
            raw = chat(**call_kwargs)
            if cancelled and cancelled():
                raise InterruptedError
            if scenario.mode == 'patch':
                outcome = parse_patch_response(raw, document, batch_pages, resolved)
            else:
                outcome = parse_rewrite_response(raw, document, batch_pages, resolved, require_all_segments=True)
        except InterruptedError:
            summary['cancelled'] = True
            break
        except ResponseParseError as exc:
            if cancelled and cancelled():
                summary['cancelled'] = True
                break
            detail = f'{exc}\n\n模型原始回复：\n{exc.raw_text or "（空）"}'
            for page in batch_pages:
                summary['failed'] += 1
                if on_page_error:
                    on_page_error(page, str(exc), detail)
            continue
        except Exception as exc:
            if cancelled and cancelled():
                summary['cancelled'] = True
                break
            full = str(exc)
            short = full.split('\n\n', 1)[0]
            for page in batch_pages:
                summary['failed'] += 1
                if on_page_error:
                    on_page_error(page, short, full)
            continue

        if cache is not None:
            cache.put_batch(batch_key, {
                'by_page': {str(p): [s.to_dict() for s in sugs] for p, sugs in outcome.by_page.items()},
                'guarded_terms': outcome.guarded_terms,
                'skipped_edits': outcome.skipped_unanchored,
            })

        summary['skipped_edits'] += outcome.skipped_unanchored
        for term in outcome.guarded_terms:
            if term not in summary['guarded_terms']:
                summary['guarded_terms'].append(term)
        for page in batch_pages:
            summary['succeeded'] += 1
            if on_page_ready:
                on_page_ready(page, outcome.by_page.get(page, []), False, outcome.guarded_terms)

    return summary
