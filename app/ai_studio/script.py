"""讲稿分段解析、无损还原与批次切分。

按分隔符（默认 ``●``）将每页讲稿拆为编号片段，同时保留原始空白与尾部分隔符，
确保未修改片段按原样还原、模型无法破坏动画分段结构。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from app.documents.text import normalize as normalize_text


def sha256_data(value) -> str:
    """对任意可序列化数据计算稳定的 SHA-256 指纹。"""
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _split_ws(part: str) -> tuple[str, str, str]:
    core = part.strip()
    if not core:
        return part, '', ''
    start = part.find(core)
    end = start + len(core)
    return part[:start], core, part[end:]


@dataclass(frozen=True)
class Segment:
    """单页中的一个动画分段。"""

    page: int
    seg_index: int
    seg_id: str
    text: str
    prefix_ws: str = ''
    suffix_ws: str = ''

    @property
    def is_empty(self) -> bool:
        return not self.text.strip()


@dataclass(frozen=True)
class SlideData:
    """单页讲稿的结构化表示，支持按片段修改后无损拼回原格式。"""

    page: int
    raw_text: str
    mark: str
    segments: tuple[Segment, ...]
    had_trailing_mark: bool = False
    trailing_after_mark: str = ''

    @property
    def is_empty(self) -> bool:
        return all(seg.is_empty for seg in self.segments)

    @property
    def char_count(self) -> int:
        return sum(len(seg.text) for seg in self.segments)

    @property
    def preview_line(self) -> str:
        for seg in self.segments:
            line = ' '.join(seg.text.split())
            if line:
                return line
        return ''

    def reconstruct(self, updated_texts: dict[int, str] | list[str]) -> str:
        """按新片段文本还原整页讲稿，保留原有分隔符与空白排版。"""
        if not self.segments:
            return self.raw_text
        if isinstance(updated_texts, list):
            mapping = dict(enumerate(updated_texts))
        else:
            mapping = updated_texts

        pieces = []
        for seg in self.segments:
            text = mapping.get(seg.seg_index, seg.text)
            if seg.is_empty and not text:
                pieces.append(seg.prefix_ws)
            else:
                pieces.append(f'{seg.prefix_ws}{text}{seg.suffix_ws}')
        joined = self.mark.join(pieces) if self.mark else ''.join(pieces)
        if self.had_trailing_mark and self.mark:
            return f'{joined}{self.mark}{self.trailing_after_mark}'
        return joined


def parse_slide(page: int, raw_text: str, mark: str) -> SlideData:
    """解析单页文本为不可变 ``SlideData``，还原未改动片段时与原文本逐字一致。"""
    normalized = normalize_text(raw_text)
    if not mark:
        prefix, core, suffix = _split_ws(normalized)
        seg = Segment(page=page, seg_index=0, seg_id=f'P{page}-S1',
                      text=core, prefix_ws=prefix, suffix_ws=suffix)
        return SlideData(page=page, raw_text=normalized, mark='', segments=(seg,))

    parts = normalized.split(mark)
    had_trailing = False
    trailing_after = ''
    if len(parts) > 1 and not parts[-1].strip():
        had_trailing = True
        trailing_after = parts.pop()

    segments = []
    for index, part in enumerate(parts):
        prefix, core, suffix = _split_ws(part)
        segments.append(Segment(
            page=page,
            seg_index=index,
            seg_id=f'P{page}-S{index + 1}',
            text=core,
            prefix_ws=prefix,
            suffix_ws=suffix,
        ))
    return SlideData(
        page=page,
        raw_text=normalized,
        mark=mark,
        segments=tuple(segments),
        had_trailing_mark=had_trailing,
        trailing_after_mark=trailing_after,
    )


class ScriptDocument:
    """整份 PPT 讲稿的只读快照。"""

    def __init__(self, notes: dict[int, str], mark: str = '●'):
        self.mark = str(mark or '')
        self.notes: dict[int, str] = {
            int(page): normalize_text(text)
            for page, text in sorted(notes.items(), key=lambda item: int(item[0]))
        }
        self.slides: dict[int, SlideData] = {
            page: parse_slide(page, text, self.mark)
            for page, text in self.notes.items()
        }
        self.pages: tuple[int, ...] = tuple(self.slides.keys())
        self.non_empty_pages: tuple[int, ...] = tuple(
            page for page in self.pages if not self.slides[page].is_empty
        )
        self._segment_map: dict[str, Segment] = {
            seg.seg_id: seg
            for slide in self.slides.values()
            for seg in slide.segments
        }
        self.revision: str = sha256_data({
            'mark': self.mark,
            'notes': [(page, self.notes[page]) for page in self.pages],
        })

    def slide(self, page: int) -> SlideData:
        return self.slides[page]

    def segment_by_id(self, seg_id: str) -> Segment | None:
        return self._segment_map.get(str(seg_id or '').strip().upper())

    def full_plain_text(self, pages: list[int] | tuple[int, ...] | None = None) -> str:
        """拼接指定页（或全文）的纯朗读文本，用于词典匹配与检索。"""
        target = self.non_empty_pages if pages is None else pages
        chunks = []
        for page in target:
            slide = self.slides.get(page)
            if slide is None or slide.is_empty:
                continue
            chunks.append('\n'.join(seg.text for seg in slide.segments if not seg.is_empty))
        return '\n\n'.join(chunks)

    def neighbor_context(self, batch_pages: list[int], *, max_chars: int = 280) -> tuple[str, str]:
        """提取该批次前后各一页非空讲稿的只读摘录，保持跨页衔接自然。"""
        if not batch_pages or not self.non_empty_pages:
            return '', ''
        first_page, last_page = min(batch_pages), max(batch_pages)
        before_text = ''
        after_text = ''
        for page in reversed(self.non_empty_pages):
            if page < first_page:
                text = ' '.join(seg.text for seg in self.slides[page].segments if seg.text)
                before_text = text[-max_chars:] if len(text) > max_chars else text
                before_text = f'第 {page} 页：{before_text}'
                break
        for page in self.non_empty_pages:
            if page > last_page:
                text = ' '.join(seg.text for seg in self.slides[page].segments if seg.text)
                after_text = text[:max_chars] if len(text) > max_chars else text
                after_text = f'第 {page} 页：{after_text}'
                break
        return before_text, after_text

    def build_batches(
        self,
        selected_pages: list[int] | set[int],
        *,
        max_chars: int = 2200,
        max_pages: int = 6,
    ) -> list[list[int]]:
        """将已选非空页按字符预算切分为连续批次，兼顾上下文与稳定性。"""
        ordered = [page for page in self.non_empty_pages if page in selected_pages]
        if not ordered:
            return []
        batches: list[list[int]] = []
        current: list[int] = []
        chars = 0
        for page in ordered:
            size = self.slides[page].char_count
            if current and (len(current) >= max_pages or chars + size > max_chars):
                batches.append(current)
                current = []
                chars = 0
            current.append(page)
            chars += size
        if current:
            batches.append(current)
        return batches
