"""工作台统一审阅数据模型、锚点定位、词级差异切分与撤销栈。"""

from __future__ import annotations

import copy
import difflib
import re
from dataclasses import dataclass, field
from typing import Literal
from uuid import uuid4

from app.ai_studio.lexicon import (
    EffectiveRule,
    LexiconLibrary,
    LexiconRule,
    ResolvedLexicon,
    _default_whole_word,
    find_matches,
    resolve_lexicon,
)
from app.ai_studio.script import ScriptDocument

SuggestionCategory = Literal['pronunciation', 'term', 'expression', 'rewrite', 'manual']
SuggestionSource = Literal['ai', 'lexicon', 'manual']
SuggestionStatus = Literal['pending', 'accepted', 'rejected']
PageRunStatus = Literal['idle', 'queued', 'running', 'ready', 'error']

_TOKEN_RE = re.compile(
    r'[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*|\s+|[一-鿿]|[^\sA-Za-z0-9一-鿿]'
)


def make_term_key(original: str, replacement: str) -> str:
    """为短语级局部修改生成同类键，支持全稿一键同步采用或忽略。"""
    src = original.strip()
    dst = replacement.strip()
    if not src or src == dst or len(src) > 28 or '\n' in src or '\n' in dst:
        return ''
    return f'{src.casefold()}=>{dst}'


@dataclass
class EditSuggestion:
    """单条可追踪、可逐项采用/忽略/改写/试听的修改建议。"""

    page: int
    seg_index: int
    start: int
    end: int
    original: str
    replacement: str
    reason: str = ''
    category: SuggestionCategory = 'pronunciation'
    source: SuggestionSource = 'ai'
    status: SuggestionStatus = 'pending'
    term_key: str = ''
    id: str = field(default_factory=lambda: uuid4().hex[:10])

    def __post_init__(self):
        self.page = int(self.page)
        self.seg_index = int(self.seg_index)
        self.start = int(self.start)
        self.end = int(self.end)
        self.original = str(self.original)
        self.replacement = str(self.replacement)
        self.reason = str(self.reason or '').strip()
        if self.category not in ('pronunciation', 'term', 'expression', 'rewrite', 'manual'):
            self.category = 'pronunciation'
        if self.source not in ('ai', 'lexicon', 'manual'):
            self.source = 'ai'
        if self.status not in ('pending', 'accepted', 'rejected'):
            self.status = 'pending'
        if not self.term_key and self.category in ('pronunciation', 'term', 'expression'):
            self.term_key = make_term_key(self.original, self.replacement)
        if not self.id:
            self.id = uuid4().hex[:10]

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'page': self.page,
            'seg_index': self.seg_index,
            'start': self.start,
            'end': self.end,
            'original': self.original,
            'replacement': self.replacement,
            'reason': self.reason,
            'category': self.category,
            'source': self.source,
            'status': self.status,
            'term_key': self.term_key,
        }

    @classmethod
    def from_dict(cls, data: dict) -> EditSuggestion | None:
        if not isinstance(data, dict):
            return None
        try:
            return cls(
                id=str(data.get('id') or uuid4().hex[:10]),
                page=int(data['page']),
                seg_index=int(data['seg_index']),
                start=int(data['start']),
                end=int(data['end']),
                original=str(data['original']),
                replacement=str(data['replacement']),
                reason=str(data.get('reason') or ''),
                category=data.get('category', 'pronunciation'),
                source=data.get('source', 'ai'),
                status=data.get('status', 'pending'),
                term_key=str(data.get('term_key') or ''),
            )
        except (KeyError, TypeError, ValueError):
            return None


_SENTENCE_SEP_RE = re.compile(r'[。！？!?；;\n]')
_CLAUSE_SEP_RE = re.compile(r'[，,、]')


@dataclass(frozen=True)
class ReadingOption:
    """AI 为选中词语给出的一条朗读方案。"""

    text: str
    style: str = ''
    note: str = ''
    keep_original: bool = False

    def to_dict(self) -> dict:
        return {
            'text': self.text,
            'style': self.style,
            'note': self.note,
            'keep_original': self.keep_original,
        }

    @classmethod
    def from_dict(cls, data: dict) -> ReadingOption | None:
        if not isinstance(data, dict):
            return None
        text = str(data.get('text') or '').strip()
        if not text:
            return None
        return cls(
            text=text,
            style=str(data.get('style') or '').strip(),
            note=str(data.get('note') or '').strip(),
            keep_original=bool(data.get('keep_original', False)),
        )


@dataclass(frozen=True)
class WordReadingResult:
    """一次选词读法查询的完整结果。"""

    word: str
    context: str = ''
    meaning: str = ''
    options: tuple[ReadingOption, ...] = ()
    from_cache: bool = False

    def to_dict(self) -> dict:
        return {
            'word': self.word,
            'context': self.context,
            'meaning': self.meaning,
            'options': [opt.to_dict() for opt in self.options],
        }

    @classmethod
    def from_dict(cls, data: dict, *, from_cache: bool = False) -> WordReadingResult:
        if not isinstance(data, dict):
            return cls(word='', from_cache=from_cache)
        options = tuple(
            opt for item in (data.get('options') or [])
            if (opt := ReadingOption.from_dict(item)) is not None
        )
        return cls(
            word=str(data.get('word') or '').strip(),
            context=str(data.get('context') or '').strip(),
            meaning=str(data.get('meaning') or '').strip(),
            options=options,
            from_cache=from_cache,
        )


def build_audition_snippet(
    seg_text: str,
    word: str,
    replacement: str,
    *,
    start: int | None = None,
    end: int | None = None,
) -> str:
    """将目标朗读文字代回所在子句，便于在真实语境中试听 TTS 效果。"""
    spoken = (replacement or word).strip()
    if not seg_text or not word:
        return spoken

    span: tuple[int, int] | None = None
    if start is not None and end is not None and 0 <= start < end <= len(seg_text):
        span = (start, end)
    else:
        probe = LexiconRule(source=word, action='keep', whole_word=_default_whole_word(word))
        matches = find_matches(seg_text, probe)
        if matches:
            span = matches[0]
        else:
            idx = seg_text.find(word)
            if idx >= 0:
                span = (idx, idx + len(word))
    if span is None:
        return spoken

    m_start, m_end = span

    def _window(text: str, left_bound: int, right_bound: int, sep_re: re.Pattern[str]) -> tuple[int, int]:
        l_idx = left_bound
        for m in sep_re.finditer(text, left_bound, m_start):
            l_idx = m.end()
        r_match = sep_re.search(text, m_end, right_bound)
        r_idx = r_match.end() if r_match else right_bound
        return l_idx, r_idx

    l_idx, r_idx = _window(seg_text, 0, len(seg_text), _SENTENCE_SEP_RE)
    if r_idx - l_idx > 48:
        l_idx, r_idx = _window(seg_text, l_idx, r_idx, _CLAUSE_SEP_RE)
    if r_idx - l_idx > 60:
        l_idx = max(l_idx, m_start - 18)
        r_idx = min(r_idx, m_end + 18)

    snippet = seg_text[l_idx:m_start] + spoken + seg_text[m_end:r_idx]
    return snippet.strip() or spoken


@dataclass
class PageState:
    """单页的审阅、手工编辑与任务执行状态。"""

    page: int
    suggestions: list[EditSuggestion] = field(default_factory=list)
    manual_segments: dict[int, str] = field(default_factory=dict)
    run_status: PageRunStatus = 'idle'
    error_message: str = ''
    error_detail: str = ''
    stale: bool = False
    last_scenario: str = ''

    def suggestions_for_segment(self, seg_index: int) -> list[EditSuggestion]:
        return sorted(
            (s for s in self.suggestions if s.seg_index == seg_index),
            key=lambda s: (s.start, s.end),
        )

    @property
    def pending_count(self) -> int:
        return sum(1 for s in self.suggestions if s.status == 'pending' and s.seg_index not in self.manual_segments)

    @property
    def accepted_count(self) -> int:
        return sum(1 for s in self.suggestions if s.status == 'accepted' and s.seg_index not in self.manual_segments)

    def to_dict(self) -> dict:
        return {
            'page': self.page,
            'suggestions': [s.to_dict() for s in self.suggestions],
            'manual_segments': {str(k): v for k, v in self.manual_segments.items()},
            'run_status': 'idle' if self.run_status in ('queued', 'running') else self.run_status,
            'error_message': self.error_message,
            'error_detail': self.error_detail,
            'stale': self.stale,
            'last_scenario': self.last_scenario,
        }

    @classmethod
    def from_dict(cls, data: dict) -> PageState | None:
        if not isinstance(data, dict) or 'page' not in data:
            return None
        try:
            page = int(data['page'])
        except (TypeError, ValueError):
            return None
        suggestions = []
        for item in data.get('suggestions') or []:
            parsed = EditSuggestion.from_dict(item)
            if parsed is not None:
                suggestions.append(parsed)
        manual_segments = {}
        raw_manual = data.get('manual_segments')
        if isinstance(raw_manual, dict):
            for k, v in raw_manual.items():
                if str(k).isdigit() and isinstance(v, str):
                    manual_segments[int(k)] = v
        status = data.get('run_status', 'idle')
        if status not in ('idle', 'ready', 'error'):
            status = 'idle'
        return cls(
            page=page,
            suggestions=suggestions,
            manual_segments=manual_segments,
            run_status=status,
            error_message=str(data.get('error_message') or ''),
            error_detail=str(data.get('error_detail') or ''),
            stale=bool(data.get('stale', False)),
            last_scenario=str(data.get('last_scenario') or ''),
        )


def anchor_edit(
    seg_text: str,
    original: str,
    *,
    occurrence: int | None = None,
    occupied: list[tuple[int, int]] | None = None,
) -> tuple[int, int] | None:
    """在原文片段中精确定位局部修改区间，避免重叠与错位。"""
    if not seg_text or not original:
        return None
    occupied = occupied or []

    def overlaps(a: int, b: int) -> bool:
        return any(a < end and b > start for start, end in occupied)

    matches: list[tuple[int, int]] = []
    pos = 0
    while True:
        idx = seg_text.find(original, pos)
        if idx < 0:
            break
        matches.append((idx, idx + len(original)))
        pos = idx + max(len(original), 1)

    if not matches:
        return None
    if occurrence is not None:
        if not 1 <= occurrence <= len(matches):
            return None
        span = matches[occurrence - 1]
        return None if overlaps(*span) else span
    return matches[0] if len(matches) == 1 and not overlaps(*matches[0]) else None


def _tokenize_with_spans(text: str) -> list[tuple[str, int, int]]:
    return [(m.group(0), m.start(), m.end()) for m in _TOKEN_RE.finditer(text)]


def diff_segment_to_suggestions(
    page: int,
    seg_index: int,
    original: str,
    revised: str,
    *,
    reason: str = '',
    category: SuggestionCategory = 'expression',
    source: SuggestionSource = 'ai',
) -> list[EditSuggestion]:
    """将片段级改写结果转为最小、可读的 ``EditSuggestion`` 列表。

    若改动范围超过 60%，自动收敛为单条整段改写建议，避免产生琐碎难以阅读的碎块。
    """
    if original == revised or not original:
        return []
    orig_tokens = _tokenize_with_spans(original)
    rev_tokens = _tokenize_with_spans(revised)
    matcher = difflib.SequenceMatcher(
        None,
        [t[0] for t in orig_tokens],
        [t[0] for t in rev_tokens],
        autojunk=False,
    )
    if matcher.ratio() < 0.42:
        return [EditSuggestion(
            page=page,
            seg_index=seg_index,
            start=0,
            end=len(original),
            original=original,
            replacement=revised,
            reason=reason or '整体表达优化',
            category='rewrite',
            source=source,
        )]

    raw_hunks: list[tuple[int, int, str]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'equal':
            continue
        start = orig_tokens[i1][1] if i1 < len(orig_tokens) else len(original)
        end = orig_tokens[i2 - 1][2] if i2 > i1 else start
        rep = ''.join(t[0] for t in rev_tokens[j1:j2])
        raw_hunks.append((start, end, rep))

    if not raw_hunks:
        return []

    # 合并相距不超过 2 个字符的相邻碎块，提升审阅可读性
    merged: list[tuple[int, int, str]] = []
    for start, end, rep in raw_hunks:
        if merged and start - merged[-1][1] <= 2:
            prev_s, prev_e, prev_r = merged[-1]
            gap = original[prev_e:start]
            merged[-1] = (prev_s, end, prev_r + gap + rep)
        else:
            merged.append((start, end, rep))

    if len(merged) > 6:
        return [EditSuggestion(
            page=page,
            seg_index=seg_index,
            start=0,
            end=len(original),
            original=original,
            replacement=revised,
            reason=reason or '整段润色优化',
            category='rewrite',
            source=source,
        )]

    suggestions = []
    for start, end, rep in merged:
        orig_slice = original[start:end]
        if orig_slice == rep:
            continue
        suggestions.append(EditSuggestion(
            page=page,
            seg_index=seg_index,
            start=start,
            end=end,
            original=orig_slice,
            replacement=rep,
            reason=reason,
            category=category,
            source=source,
        ))
    return suggestions


def scan_lexicon_suggestions(
    document: ScriptDocument,
    pages: list[int] | set[int],
    resolved: ResolvedLexicon,
) -> dict[int, list[EditSuggestion]]:
    """离线按已启用的 ``replace`` 规则扫描讲稿，零开销生成本地词典建议。"""
    replace_items = resolved.replace_rules
    if not replace_items:
        return {}
    result: dict[int, list[EditSuggestion]] = {}
    for page in document.non_empty_pages:
        if page not in pages:
            continue
        slide = document.slide(page)
        page_sugs: list[EditSuggestion] = []
        for seg in slide.segments:
            if seg.is_empty:
                continue
            occupied: list[tuple[int, int]] = []
            for item in replace_items:
                for start, end in find_matches(seg.text, item.rule):
                    if any(start < e and end > s for s, e in occupied):
                        continue
                    orig = seg.text[start:end]
                    if orig == item.rule.target:
                        continue
                    occupied.append((start, end))
                    reason = item.rule.note or f'来自{item.origin_name}'
                    page_sugs.append(EditSuggestion(
                        page=page,
                        seg_index=seg.seg_index,
                        start=start,
                        end=end,
                        original=orig,
                        replacement=item.rule.target,
                        reason=reason,
                        category='term',
                        source='lexicon',
                        status='pending',
                    ))
        page_sugs.sort(key=lambda s: (s.seg_index, s.start))
        if page_sugs:
            result[page] = page_sugs
    return result


def render_segment_text(
    seg_text: str,
    suggestions: list[EditSuggestion],
    manual_override: str | None = None,
    *,
    include_pending: bool = False,
) -> str:
    """确定性组装单段文本。``include_pending=False`` 为已确认稿，``True`` 为含待审建议预览稿。"""
    if manual_override is not None:
        return manual_override
    active = [
        s for s in suggestions
        if s.status == 'accepted' or (include_pending and s.status == 'pending')
    ]
    if not active:
        return seg_text
    active.sort(key=lambda s: (s.start, s.end))
    out: list[str] = []
    cursor = 0
    for sug in active:
        if sug.start < cursor or sug.end > len(seg_text):
            continue
        out.append(seg_text[cursor:sug.start])
        out.append(sug.replacement)
        cursor = sug.end
    out.append(seg_text[cursor:])
    return ''.join(out)


@dataclass(frozen=True)
class InlineRun:
    """用于画布行内修订视图渲染的结构化文本段。"""

    kind: Literal['plain', 'pending', 'accepted', 'rejected']
    original: str
    replacement: str = ''
    suggestion_id: str = ''


def build_inline_runs(
    seg_text: str,
    suggestions: list[EditSuggestion],
) -> list[InlineRun]:
    """将单段原文与建议切分为顺序无重叠的行内渲染片段。"""
    ordered = sorted(suggestions, key=lambda s: (s.start, s.end))
    runs: list[InlineRun] = []
    cursor = 0
    for sug in ordered:
        if sug.start < cursor or sug.end > len(seg_text):
            continue
        if sug.start > cursor:
            runs.append(InlineRun(kind='plain', original=seg_text[cursor:sug.start]))
        runs.append(InlineRun(
            kind=sug.status,
            original=seg_text[sug.start:sug.end],
            replacement=sug.replacement,
            suggestion_id=sug.id,
        ))
        cursor = sug.end
    if cursor < len(seg_text):
        runs.append(InlineRun(kind='plain', original=seg_text[cursor:]))
    return runs


class StudioSession:
    """整个 AI 审校工作台的状态中枢（支持分批累加、撤销重做与草稿持久化）。"""

    MAX_UNDO = 60

    def __init__(
        self,
        document: ScriptDocument,
        *,
        scenario_id: str = 'pronunciation',
        extra_instruction: str = '',
    ):
        self.document = document
        self.scenario_id = scenario_id
        self.extra_instruction = extra_instruction
        self.deck_rules: list[LexiconRule] = []
        self.pages: dict[int, PageState] = {
            page: PageState(page=page) for page in document.pages
        }
        self.checked_pages: set[int] = set(document.non_empty_pages)
        self.current_page: int = document.non_empty_pages[0] if document.non_empty_pages else (
            document.pages[0] if document.pages else 1
        )
        self.last_application: dict | None = None
        self._undo_stack: list[dict] = []
        self._redo_stack: list[dict] = []

    def _capture_editable_state(self) -> dict:
        return {
            'pages': {page: state.to_dict() for page, state in self.pages.items()},
            'deck_rules': [rule.to_dict() for rule in self.deck_rules],
        }

    def _restore_editable_state(self, snapshot: dict) -> None:
        self.deck_rules = [
            rule for item in snapshot.get('deck_rules') or []
            if (rule := LexiconRule.from_dict(item)) is not None
        ]
        raw_pages = snapshot.get('pages') or {}
        for page in self.document.pages:
            loaded = PageState.from_dict(raw_pages.get(page) or raw_pages.get(str(page)) or {'page': page})
            self.pages[page] = loaded or PageState(page=page)

    def _push_undo(self) -> None:
        self._undo_stack.append(self._capture_editable_state())
        if len(self._undo_stack) > self.MAX_UNDO:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    @property
    def can_undo(self) -> bool:
        return bool(self._undo_stack)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo_stack)

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        self._redo_stack.append(self._capture_editable_state())
        self._restore_editable_state(self._undo_stack.pop())
        return True

    def redo(self) -> bool:
        if not self._redo_stack:
            return False
        self._undo_stack.append(self._capture_editable_state())
        self._restore_editable_state(self._redo_stack.pop())
        return True

    def resolve_lexicon(self, personal_libraries: list[LexiconLibrary]) -> ResolvedLexicon:
        return resolve_lexicon(personal_libraries, self.deck_rules)

    def find_suggestion(self, sug_id: str) -> EditSuggestion | None:
        for state in self.pages.values():
            for sug in state.suggestions:
                if sug.id == sug_id:
                    return sug
        return None

    def similar_suggestions(self, sug_id: str) -> list[EditSuggestion]:
        target = self.find_suggestion(sug_id)
        if target is None or not target.term_key:
            return []
        return [
            sug
            for page in self.document.pages
            for sug in self.pages[page].suggestions
            if sug.term_key == target.term_key and sug.seg_index not in self.pages[page].manual_segments
        ]

    def set_suggestion_status(self, sug_id: str, status: SuggestionStatus) -> bool:
        sug = self.find_suggestion(sug_id)
        if sug is None or sug.status == status:
            return False
        self._push_undo()
        sug.status = status
        return True

    def edit_suggestion_replacement(self, sug_id: str, new_replacement: str) -> bool:
        sug = self.find_suggestion(sug_id)
        if sug is None:
            return False
        if sug.replacement == new_replacement and sug.status == 'accepted':
            return False
        self._push_undo()
        sug.replacement = new_replacement
        sug.term_key = make_term_key(sug.original, new_replacement) if sug.category != 'rewrite' else ''
        sug.status = 'accepted'
        return True

    def apply_status_to_similar(self, sug_id: str, status: SuggestionStatus) -> int:
        matches = self.similar_suggestions(sug_id)
        changing = [s for s in matches if s.status != status]
        if not changing:
            return 0
        self._push_undo()
        for sug in changing:
            sug.status = status
        return len(changing)

    def set_page_pending_status(self, page: int, status: SuggestionStatus) -> int:
        state = self.pages.get(page)
        if state is None:
            return 0
        targets = [
            s for s in state.suggestions
            if s.status == 'pending' and s.seg_index not in state.manual_segments
        ]
        if not targets:
            return 0
        self._push_undo()
        for sug in targets:
            sug.status = status
        return len(targets)

    def set_all_pending_status(self, status: SuggestionStatus) -> int:
        targets = [
            s
            for page in self.document.pages
            for s in self.pages[page].suggestions
            if s.status == 'pending' and s.seg_index not in self.pages[page].manual_segments
        ]
        if not targets:
            return 0
        self._push_undo()
        for sug in targets:
            sug.status = status
        return len(targets)

    def set_manual_segment(self, page: int, seg_index: int, new_text: str) -> bool:
        state = self.pages.get(page)
        slide = self.document.slides.get(page)
        if state is None or slide is None or not (0 <= seg_index < len(slide.segments)):
            return False
        original = slide.segments[seg_index].text
        current = state.manual_segments.get(seg_index)
        suggested_text = render_segment_text(original, state.suggestions_for_segment(seg_index))
        if new_text == original and suggested_text == original:
            if current is None:
                return False
            self._push_undo()
            state.manual_segments.pop(seg_index, None)
            return True
        if current == new_text:
            return False
        self._push_undo()
        state.manual_segments[seg_index] = new_text
        return True

    def clear_manual_segment(self, page: int, seg_index: int) -> bool:
        state = self.pages.get(page)
        if state is None or seg_index not in state.manual_segments:
            return False
        self._push_undo()
        state.manual_segments.pop(seg_index, None)
        return True

    def merge_page_suggestions(
        self,
        page: int,
        new_suggestions: list[EditSuggestion],
        *,
        source: SuggestionSource = 'ai',
        scenario_id: str = '',
        record_undo: bool = False,
    ) -> None:
        """刷新同来源的待审建议，保留已审阅的决定和手工编辑。"""
        state = self.pages.get(page)
        if state is None:
            return
        if record_undo:
            self._push_undo()
        kept = [s for s in state.suggestions if s.source != source or s.status != 'pending']
        merged: list[EditSuggestion] = list(kept)
        for cand in new_suggestions:
            overlaps_kept = any(
                k.seg_index == cand.seg_index and cand.start < k.end and cand.end > k.start
                for k in kept
            )
            if not overlaps_kept:
                merged.append(cand)
        merged.sort(key=lambda s: (s.seg_index, s.start, s.end))
        state.suggestions = merged
        state.run_status = 'ready'
        state.error_message = ''
        state.error_detail = ''
        state.stale = False
        if scenario_id:
            state.last_scenario = scenario_id

    def _upsert_deck_rule_inplace(self, rule: LexiconRule) -> None:
        key = rule.source.casefold()
        for idx, existing in enumerate(self.deck_rules):
            if existing.source.casefold() == key:
                self.deck_rules[idx] = copy.deepcopy(rule)
                return
        self.deck_rules.append(copy.deepcopy(rule))

    def upsert_deck_rule(self, rule: LexiconRule) -> None:
        self._push_undo()
        self._upsert_deck_rule_inplace(rule)
        self._mark_affected_pages_stale(rule.source)

    def remove_deck_rule(self, rule_id: str) -> bool:
        for idx, existing in enumerate(self.deck_rules):
            if existing.id == rule_id:
                self._push_undo()
                source = existing.source
                self.deck_rules.pop(idx)
                self._mark_affected_pages_stale(source)
                return True
        return False

    def apply_word_reading_single(
        self,
        page: int,
        seg_index: int,
        start: int,
        end: int,
        replacement: str,
        *,
        reason: str = '',
    ) -> bool:
        """将选中的单处词语直接替换为指定读法（已确认态，支持一键撤销）。"""
        state = self.pages.get(page)
        slide = self.document.slides.get(page)
        if state is None or slide is None or not (0 <= seg_index < len(slide.segments)):
            return False
        seg = slide.segments[seg_index]
        if seg_index in state.manual_segments:
            cur_text = state.manual_segments[seg_index]
            if not (0 <= start < end <= len(cur_text)):
                return False
            if cur_text[start:end] == replacement:
                return False
            self._push_undo()
            state.manual_segments[seg_index] = cur_text[:start] + replacement + cur_text[end:]
            return True

        if not (0 <= start < end <= len(seg.text)):
            return False
        orig = seg.text[start:end]
        if orig == replacement:
            return False
        self._push_undo()
        kept = [
            s for s in state.suggestions
            if not (s.seg_index == seg_index and start < s.end and end > s.start)
        ]
        kept.append(EditSuggestion(
            page=page,
            seg_index=seg_index,
            start=start,
            end=end,
            original=orig,
            replacement=replacement,
            reason=reason or 'AI 读法推荐',
            category='pronunciation',
            source='manual',
            status='accepted',
        ))
        kept.sort(key=lambda s: (s.seg_index, s.start, s.end))
        state.suggestions = kept
        if state.run_status == 'idle':
            state.run_status = 'ready'
        return True

    def apply_word_reading_to_deck(
        self,
        source: str,
        replacement: str,
        *,
        keep_original: bool = False,
        note: str = '',
        reason: str = '',
    ) -> tuple[int, int]:
        """将选定读法写入本文稿规则，并原子化同步到全稿所有命中位置。

        返回 ``(受影响页数, 同步处理处数)``，整体计入一次撤销记录。
        """
        clean_source = str(source or '').strip()
        clean_target = str(replacement or '').strip()
        if not clean_source:
            return 0, 0
        is_keep = bool(keep_original) or not clean_target or clean_target == clean_source

        rule = LexiconRule(
            source=clean_source,
            action='keep' if is_keep else 'replace',
            target='' if is_keep else clean_target,
            note=note,
            whole_word=_default_whole_word(clean_source),
        )
        self._push_undo()
        self._upsert_deck_rule_inplace(rule)

        touched_pages: set[int] = set()
        affected_count = 0

        if is_keep:
            for page in self.document.non_empty_pages:
                state = self.pages[page]
                slide = self.document.slide(page)
                for seg in slide.segments:
                    if seg.is_empty or seg.seg_index in state.manual_segments:
                        continue
                    matches = find_matches(seg.text, rule)
                    if not matches:
                        continue
                    for sug in state.suggestions:
                        if sug.seg_index != seg.seg_index or sug.status == 'rejected':
                            continue
                        for m_start, m_end in matches:
                            if sug.start < m_end and sug.end > m_start and seg.text[m_start:m_end] not in sug.replacement:
                                sug.status = 'rejected'
                                touched_pages.add(page)
                                affected_count += 1
                                break
            return len(touched_pages), affected_count

        single_resolved = ResolvedLexicon(
            rules=[EffectiveRule(rule=rule, origin='deck', origin_name='本文稿规则')],
        )
        found = scan_lexicon_suggestions(self.document, set(self.document.non_empty_pages), single_resolved)
        for page, new_sugs in found.items():
            state = self.pages[page]
            eligible = [s for s in new_sugs if s.seg_index not in state.manual_segments]
            if not eligible:
                continue
            for sug in eligible:
                sug.category = 'pronunciation'
                sug.status = 'accepted'
                sug.reason = reason or note or f'读法：{clean_target}'
            kept = [
                existing for existing in state.suggestions
                if not any(
                    existing.seg_index == ns.seg_index and existing.start < ns.end and existing.end > ns.start
                    for ns in eligible
                )
            ]
            kept.extend(eligible)
            kept.sort(key=lambda s: (s.seg_index, s.start, s.end))
            state.suggestions = kept
            if state.run_status == 'idle':
                state.run_status = 'ready'
            state.stale = False
            touched_pages.add(page)
            affected_count += len(eligible)

        return len(touched_pages), affected_count

    def _mark_affected_pages_stale(self, term_source: str) -> None:
        probe = LexiconRule(source=term_source, action='keep', whole_word=False)
        for page, state in self.pages.items():
            if state.run_status != 'ready':
                continue
            slide = self.document.slides.get(page)
            if slide and any(find_matches(seg.text, probe) for seg in slide.segments if seg.text):
                state.stale = True

    def page_final_text(self, page: int, *, include_pending: bool = False) -> str:
        slide = self.document.slide(page)
        state = self.pages[page]
        updated = {}
        for seg in slide.segments:
            segs_sugs = state.suggestions_for_segment(seg.seg_index)
            updated[seg.seg_index] = render_segment_text(
                seg.text,
                segs_sugs,
                state.manual_segments.get(seg.seg_index),
                include_pending=include_pending,
            )
        return slide.reconstruct(updated)

    def page_has_changes(self, page: int, *, include_pending: bool = False) -> bool:
        return self.page_final_text(page, include_pending=include_pending) != self.document.notes[page]

    def total_pending(self) -> int:
        return sum(state.pending_count for state in self.pages.values())

    def changed_pages(self, *, include_pending: bool = False) -> list[int]:
        return [
            page for page in self.document.pages
            if self.page_has_changes(page, include_pending=include_pending)
        ]

    def build_applied_notes(self, *, include_pending: bool = False) -> dict[int, str]:
        result: dict[int, str] = {}
        for page in self.document.pages:
            final_text = self.page_final_text(page, include_pending=include_pending)
            if final_text != self.document.notes[page]:
                result[page] = final_text
        return result

    def to_draft_dict(self) -> dict:
        return {
            'version': 1,
            'document_revision': self.document.revision,
            'scenario_id': self.scenario_id,
            'extra_instruction': self.extra_instruction,
            'current_page': self.current_page,
            'checked_pages': sorted(self.checked_pages),
            'deck_rules': [r.to_dict() for r in self.deck_rules],
            'pages': {str(page): state.to_dict() for page, state in self.pages.items()},
            'last_application': copy.deepcopy(self.last_application),
        }

    def restore_from_draft(self, data: dict) -> bool:
        """若草稿版本与当前讲稿完全匹配，则无缝恢复审阅进度与手工编辑。"""
        if not isinstance(data, dict) or data.get('version') != 1:
            return False
        if isinstance(data.get('last_application'), dict):
            self.last_application = copy.deepcopy(data['last_application'])
        if data.get('document_revision') != self.document.revision:
            return False
        self.scenario_id = str(data.get('scenario_id') or self.scenario_id)
        self.extra_instruction = str(data.get('extra_instruction') or '')
        cur = data.get('current_page')
        if isinstance(cur, int) and cur in self.pages:
            self.current_page = cur
        raw_checked = data.get('checked_pages')
        if isinstance(raw_checked, list):
            valid_checked = {int(p) for p in raw_checked if isinstance(p, int) and p in self.document.non_empty_pages}
            self.checked_pages = valid_checked
        self.deck_rules = [
            rule for item in data.get('deck_rules') or []
            if (rule := LexiconRule.from_dict(item)) is not None
        ]
        raw_pages = data.get('pages') or {}
        for page in self.document.pages:
            raw = raw_pages.get(str(page)) or raw_pages.get(page)
            loaded = PageState.from_dict(raw) if raw else None
            if loaded is not None:
                # 校验恢复的建议边界合法，避免脏数据越界
                slide = self.document.slide(page)
                valid_sugs = []
                for sug in loaded.suggestions:
                    if 0 <= sug.seg_index < len(slide.segments):
                        seg_text = slide.segments[sug.seg_index].text
                        if 0 <= sug.start <= sug.end <= len(seg_text) and seg_text[sug.start:sug.end] == sug.original:
                            valid_sugs.append(sug)
                loaded.suggestions = valid_sugs
                loaded.manual_segments = {
                    idx: txt for idx, txt in loaded.manual_segments.items()
                    if 0 <= idx < len(slide.segments)
                }
                self.pages[page] = loaded
        return True
