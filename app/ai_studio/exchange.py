"""外部 AI 任务导出与结果导入解析。

导出任务复用真实接口的提示词构造函数，确保外部对话工具与在线接口体验完全一致；
导入结果统一解析为标准 ``EditSuggestion``，直接进入审阅画布。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.ai_studio.lexicon import ResolvedLexicon, violates_keep_protection
from app.ai_studio.model import EditSuggestion, diff_segment_to_suggestions
from app.ai_studio.pipeline import (
    ResponseParseError,
    extract_json_object,
    parse_patch_response,
    parse_rewrite_response,
)
from app.ai_studio.prompts import StudioScenario, build_batch_messages
from app.ai_studio.script import ScriptDocument, parse_slide

_PAGE_HEADING_RE = re.compile(r'^\s*(?:#{1,4}\s*)?(?:===\s*)?第\s*(\d+)\s*页(?:\s*===)?\s*$')


@dataclass
class ImportedExchangeResult:
    """外部 AI 回复解析结果。"""

    by_page: dict[int, list[EditSuggestion]]
    guarded_terms: list[str] = field(default_factory=list)


def export_task_markdown(
    document: ScriptDocument,
    selected_pages: list[int],
    scenario: StudioScenario,
    resolved: ResolvedLexicon,
    *,
    extra_instruction: str = '',
) -> str:
    """生成可直接粘贴给外部网页端 AI 的完整提示词任务文本。"""
    pages = [p for p in document.non_empty_pages if p in set(selected_pages)]
    messages = build_batch_messages(
        document, pages, scenario, resolved,
        extra_instruction=extra_instruction,
    )
    header = f'# PowerPointReviewer 外部 AI 任务（{scenario.name} · 共 {len(pages)} 页）'
    system_text = messages[0]['content']
    user_text = messages[1]['content']
    return (
        f'{header}\n\n'
        '请直接将本段全部内容发送给任意大模型，并把模型返回的 JSON 结果原样复制回本软件的“导入结果”页。\n\n'
        '---\n\n'
        f'{system_text}\n\n'
        '---\n\n'
        f'{user_text}\n'
    )


def _parse_plain_page_fallback(
    raw_text: str,
    document: ScriptDocument,
    resolved: ResolvedLexicon,
) -> ImportedExchangeResult:
    """兜底解析按 ``=== 第 N 页 ===`` 分页返回的纯文本讲稿。"""
    sections: dict[int, list[str]] = {}
    current_page: int | None = None
    for line in raw_text.splitlines():
        match = _PAGE_HEADING_RE.match(line)
        if match:
            page = int(match.group(1))
            if page in document.slides:
                if page in sections:
                    raise ValueError(f'回复重复包含第 {page} 页。')
                current_page = page
                sections.setdefault(page, [])
            else:
                current_page = None
        elif current_page is not None:
            sections[current_page].append(line)

    if not sections:
        raise ValueError('未能识别外部 AI 的返回格式，请确认已复制完整的 JSON 回复。')

    by_page: dict[int, list[EditSuggestion]] = {}
    guarded: set[str] = set()
    for page, lines in sections.items():
        text = '\n'.join(lines).strip()
        if not text:
            continue
        slide = document.slide(page)
        parts = [seg.text for seg in parse_slide(page, text, document.mark).segments]
        if len(parts) != len(slide.segments):
            raise ValueError(
                f'第 {page} 页返回了 {len(parts)} 个分段，但原讲稿包含 {len(slide.segments)} 个分段。'
            )
        page_sugs: list[EditSuggestion] = []
        for seg, revised in zip(slide.segments, parts):
            if not seg.is_empty and revised and revised != seg.text:
                for sug in diff_segment_to_suggestions(
                    page, seg.seg_index, seg.text, revised,
                    reason='外部 AI 导入', category='expression', source='ai',
                ):
                    protected = violates_keep_protection(seg.text, sug.start, sug.end, sug.replacement, resolved)
                    if protected:
                        guarded.add(protected)
                    else:
                        page_sugs.append(sug)
        if page_sugs:
            by_page[page] = page_sugs
    return ImportedExchangeResult(by_page, sorted(guarded))


def parse_external_result(
    raw_text: str,
    document: ScriptDocument,
    resolved: ResolvedLexicon,
) -> ImportedExchangeResult:
    """自动识别外部 AI 返回的补丁 JSON、改写 JSON 或分页纯文本。"""
    text = str(raw_text or '').strip()
    if not text:
        raise ValueError('请先粘贴或选择外部 AI 返回的内容。')

    all_pages = list(document.non_empty_pages)
    try:
        obj = extract_json_object(text)
    except ResponseParseError:
        return _parse_plain_page_fallback(text, document, resolved)

    if isinstance(obj.get('edits'), list):
        outcome = parse_patch_response(text, document, all_pages, resolved)
        touched = {p: sugs for p, sugs in outcome.by_page.items() if sugs}
        return ImportedExchangeResult(
            by_page=touched,
            guarded_terms=outcome.guarded_terms,
        )

    if isinstance(obj.get('segments'), list):
        referenced_pages = []
        for item in obj['segments']:
            if isinstance(item, dict):
                seg = document.segment_by_id(str(item.get('seg_id') or ''))
                if seg is not None and seg.page not in referenced_pages:
                    referenced_pages.append(seg.page)
        target_pages = referenced_pages or all_pages
        outcome = parse_rewrite_response(text, document, target_pages, resolved)
        return ImportedExchangeResult(
            by_page={p: sugs for p, sugs in outcome.by_page.items() if sugs},
            guarded_terms=outcome.guarded_terms,
        )

    raise ValueError('JSON 内容未包含 edits 或 segments 字段，请检查是否复制完整。')
