"""两态词典与术语规则引擎。

每条规则只有两种确定语义：
- ``replace``（指定替换）：将原词替换为指定朗读写法；
- ``keep``（保持原文）：锁定原词，阻止 AI 改写。

启停由普通开关 ``enabled`` 控制，彻底消除多态混淆。
"""

from __future__ import annotations

import copy
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal
from uuid import uuid4

from app.ai_studio.script import ScriptDocument

RuleAction = Literal['replace', 'keep']

_ASCII_WORD_CHAR = re.compile(r'[A-Za-z0-9_]')


def _default_whole_word(source: str) -> bool:
    text = source.strip()
    return bool(text) and bool(_ASCII_WORD_CHAR.search(text[0]) or _ASCII_WORD_CHAR.search(text[-1]))


def canonical_key(source: str, *, case_sensitive: bool = False) -> str:
    text = str(source or '').strip()
    return text if case_sensitive else text.casefold()


@dataclass
class LexiconRule:
    """一条可序列化、语义单一的词典规则。"""

    source: str
    action: RuleAction = 'replace'
    target: str = ''
    note: str = ''
    enabled: bool = True
    case_sensitive: bool = False
    whole_word: bool = True
    id: str = field(default_factory=lambda: uuid4().hex[:10])

    def __post_init__(self):
        self.source = str(self.source or '').strip()
        self.action = 'keep' if self.action == 'keep' else 'replace'
        self.target = '' if self.action == 'keep' else str(self.target or '').strip()
        self.note = str(self.note or '').strip()
        self.enabled = bool(self.enabled)
        self.case_sensitive = bool(self.case_sensitive)
        self.whole_word = bool(self.whole_word)
        if not self.id:
            self.id = uuid4().hex[:10]

    @property
    def is_valid(self) -> bool:
        if not self.source:
            return False
        if self.action == 'replace' and not self.target:
            return False
        return True

    def key(self) -> str:
        return canonical_key(self.source, case_sensitive=self.case_sensitive)

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'source': self.source,
            'action': self.action,
            'target': self.target,
            'note': self.note,
            'enabled': self.enabled,
            'case_sensitive': self.case_sensitive,
            'whole_word': self.whole_word,
        }

    @classmethod
    def from_dict(cls, data: dict) -> LexiconRule | None:
        if not isinstance(data, dict):
            return None
        source = str(data.get('source') or '').strip()
        if not source:
            return None
        raw_action = data.get('action')
        if raw_action not in ('replace', 'keep'):
            return None
        action: RuleAction = raw_action
        enabled = bool(data.get('enabled', True))
        target = '' if action == 'keep' else str(data.get('target') or '').strip()
        note = str(data.get('note') or '').strip()
        whole_word = data.get('whole_word')
        if whole_word is None:
            whole_word = _default_whole_word(source)
        rule = cls(
            id=str(data.get('id') or uuid4().hex[:10]),
            source=source,
            action=action,
            target=target,
            note=note,
            enabled=enabled,
            case_sensitive=bool(data.get('case_sensitive', False)),
            whole_word=bool(whole_word),
        )
        return rule if rule.is_valid or not rule.enabled else None


@dataclass
class LexiconLibrary:
    """一组可独立开关、可导入导出的个人词典。"""

    name: str
    rules: list[LexiconRule] = field(default_factory=list)
    enabled: bool = True
    id: str = field(default_factory=lambda: uuid4().hex[:10])

    def __post_init__(self):
        self.name = str(self.name or '').strip() or '未命名词典'
        self.enabled = bool(self.enabled)
        if not self.id:
            self.id = uuid4().hex[:10]

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'name': self.name,
            'enabled': self.enabled,
            'rules': [rule.to_dict() for rule in self.rules],
        }

    @classmethod
    def from_dict(cls, data: dict) -> LexiconLibrary | None:
        if not isinstance(data, dict):
            return None
        name = str(data.get('name') or '').strip()
        if not name:
            return None
        raw_rules = data.get('rules')
        rules = []
        if isinstance(raw_rules, list):
            for item in raw_rules:
                parsed = LexiconRule.from_dict(item)
                if parsed is not None:
                    rules.append(parsed)
        return cls(
            id=str(data.get('id') or uuid4().hex[:10]),
            name=name,
            enabled=bool(data.get('enabled', True)),
            rules=rules,
        )


def normalize_libraries(raw) -> list[dict]:
    """规范化持久化词典列表，过滤无效项并保留字典结构。"""
    if not isinstance(raw, list):
        return []
    result = []
    seen_ids = set()
    for item in raw:
        lib = LexiconLibrary.from_dict(item)
        if lib is None:
            continue
        if lib.id in seen_ids:
            lib.id = uuid4().hex[:10]
        seen_ids.add(lib.id)
        result.append(lib.to_dict())
    return result


def parse_libraries(raw) -> list[LexiconLibrary]:
    """将持久化数据反序列化为 ``LexiconLibrary`` 对象列表。"""
    if not isinstance(raw, list):
        return []
    libs = []
    for item in raw:
        lib = LexiconLibrary.from_dict(item)
        if lib is not None:
            libs.append(lib)
    return libs


def export_libraries_payload(libraries: list[LexiconLibrary]) -> dict:
    """生成可跨设备导入导出的词典 JSON 结构。"""
    return {
        'format': 'ppr-ai-lexicon',
        'version': 1,
        'libraries': [lib.to_dict() for lib in libraries],
    }


def import_libraries_payload(data) -> list[LexiconLibrary]:
    """从导出 JSON 解析词典列表。"""
    if isinstance(data, list):
        raw_libs = data
    elif isinstance(data, dict):
        if isinstance(data.get('libraries'), list):
            raw_libs = data['libraries']
        elif isinstance(data.get('rules'), list):
            raw_libs = [data]
        else:
            raise ValueError('词典文件缺少 libraries 字段。')
    else:
        raise ValueError('词典文件内容格式不正确。')
    libs = parse_libraries(raw_libs)
    if not libs:
        raise ValueError('未在文件中找到可导入的词典。')
    return libs


@dataclass(frozen=True)
class EffectiveRule:
    """参与本次处理的已解析有效规则。"""

    rule: LexiconRule
    origin: Literal['deck', 'library']
    origin_name: str


@dataclass(frozen=True)
class LexiconConflict:
    """多个已启用个人词典对同一原词给出不同规则时的冲突记录。"""

    source: str
    candidates: tuple[EffectiveRule, ...]


@dataclass
class ResolvedLexicon:
    """综合本文稿规则与个人词典后的生效规则集。"""

    rules: list[EffectiveRule] = field(default_factory=list)
    conflicts: list[LexiconConflict] = field(default_factory=list)

    @property
    def replace_rules(self) -> list[EffectiveRule]:
        return [item for item in self.rules if item.rule.action == 'replace']

    @property
    def keep_rules(self) -> list[EffectiveRule]:
        return [item for item in self.rules if item.rule.action == 'keep']

    def find_rule(self, source: str) -> EffectiveRule | None:
        key = source.strip().casefold()
        if not key:
            return None
        for item in self.rules:
            if item.rule.source.casefold() == key:
                return item
        return None

    def signature_data(self, text: str) -> dict:
        """为给定文本计算相关生效规则的稳定缓存键片段。"""
        matched = self.relevant_for_text(text)
        return {
            'rules': [
                (item.rule.source, item.rule.action, item.rule.target, item.rule.note,
                 item.rule.case_sensitive, item.rule.whole_word)
                for item in matched
            ],
        }

    def relevant_for_text(self, text: str) -> list[EffectiveRule]:
        """仅筛选在当前文本中实际命中的规则，保持提示词精简聚焦。"""
        if not text:
            return []
        return [item for item in self.rules if find_matches(text, item.rule)]


def compile_rule_pattern(rule: LexiconRule) -> re.Pattern[str]:
    escaped = re.escape(rule.source)
    if rule.whole_word:
        prefix = r'(?<![A-Za-z0-9_])' if _ASCII_WORD_CHAR.match(rule.source[0]) else ''
        suffix = r'(?![A-Za-z0-9_])' if _ASCII_WORD_CHAR.match(rule.source[-1]) else ''
        pattern = f'{prefix}{escaped}{suffix}'
    else:
        pattern = escaped
    flags = 0 if rule.case_sensitive else re.IGNORECASE
    return re.compile(pattern, flags)


def find_matches(text: str, rule: LexiconRule) -> list[tuple[int, int]]:
    """返回规则在文本中所有不重叠的 ``(start, end)`` 字符区间。"""
    if not text or not rule.source:
        return []
    return [(m.start(), m.end()) for m in compile_rule_pattern(rule).finditer(text)]


def resolve_lexicon(
    libraries: list[LexiconLibrary],
    deck_rules: list[LexiconRule],
) -> ResolvedLexicon:
    """按“本稿规则 > 个人词典（冲突显式报出）”解析生效规则。"""
    resolved_map: dict[str, EffectiveRule] = {}
    conflicts: list[LexiconConflict] = []

    # 1. 本稿规则优先级最高
    for rule in deck_rules:
        if not rule.enabled or not rule.is_valid:
            continue
        key = rule.source.casefold()
        resolved_map[key] = EffectiveRule(rule=copy.deepcopy(rule), origin='deck', origin_name='本文稿规则')

    # 2. 已启用的个人词典（检测跨库冲突，不悄悄覆盖）
    library_buckets: dict[str, list[EffectiveRule]] = {}
    for lib in libraries:
        if not lib.enabled:
            continue
        for rule in lib.rules:
            if not rule.enabled or not rule.is_valid:
                continue
            key = rule.source.casefold()
            if key in resolved_map:
                continue
            library_buckets.setdefault(key, []).append(
                EffectiveRule(rule=copy.deepcopy(rule), origin='library', origin_name=lib.name)
            )

    for key, entries in library_buckets.items():
        signatures = {(e.rule.action, e.rule.target) for e in entries}
        if len(signatures) == 1:
            resolved_map[key] = entries[0]
        else:
            conflicts.append(LexiconConflict(source=entries[0].rule.source, candidates=tuple(entries)))

    # 长词优先，便于匹配与展示稳定
    ordered = sorted(
        resolved_map.values(),
        key=lambda item: (0 if item.origin == 'deck' else 1, -len(item.rule.source), item.rule.source.casefold()),
    )
    return ResolvedLexicon(rules=ordered, conflicts=conflicts)


def violates_keep_protection(
    seg_text: str,
    start: int,
    end: int,
    replacement: str,
    resolved: ResolvedLexicon,
) -> str | None:
    """检查某条建议是否试图改动用户显式锁定的词；若冲突则返回受保护词原文。"""
    original_slice = seg_text[start:end]
    if original_slice == replacement:
        return None
    revised = seg_text[:start] + replacement + seg_text[end:]
    for item in resolved.keep_rules:
        rule = item.rule
        before = Counter(seg_text[a:b] for a, b in find_matches(seg_text, rule))
        if before:
            after = Counter(revised[a:b] for a, b in find_matches(revised, rule))
            if before - after:
                return rule.source
    return None


def term_occurrence_summary(
    document: ScriptDocument,
    source: str,
    *,
    case_sensitive: bool = False,
    max_examples: int = 3,
) -> tuple[int, list[int], list[str]]:
    """统计词语在全稿的出现次数、所在页码及代表性例句。"""
    clean = str(source or '').strip()
    if not clean:
        return 0, [], []
    rule = LexiconRule(
        source=clean,
        action='keep',
        case_sensitive=case_sensitive,
        whole_word=_default_whole_word(clean),
    )
    total = 0
    pages: list[int] = []
    examples: list[str] = []
    seen_examples: set[str] = set()
    for page in document.non_empty_pages:
        slide = document.slide(page)
        page_hit = False
        for seg in slide.segments:
            if not seg.text:
                continue
            matches = find_matches(seg.text, rule)
            if matches:
                total += len(matches)
                page_hit = True
                if max_examples > 0 and len(examples) < max_examples and seg.text not in seen_examples:
                    seen_examples.add(seg.text)
                    examples.append(seg.text)
        if page_hit:
            pages.append(page)
    return total, pages, examples
