"""审校场景管理与统一的提示词构造器。

在线接口、提示词预览与外部 AI 导出共用同一套构造函数，确保所见即所发。
提示词遵循简洁原则，不堆砌容易误导模型的固定词汇示例。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from app.ai_studio.lexicon import EffectiveRule, ResolvedLexicon
from app.ai_studio.script import ScriptDocument

ScenarioMode = Literal['patch', 'rewrite']


@dataclass(frozen=True)
class StudioScenario:
    """一个优化场景的定义。"""

    id: str
    name: str
    mode: ScenarioMode
    instruction: str
    description: str = ''
    builtin: bool = False

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'name': self.name,
            'mode': self.mode,
            'instruction': self.instruction,
            'description': self.description,
        }

    @classmethod
    def from_dict(cls, data: dict) -> StudioScenario | None:
        if not isinstance(data, dict):
            return None
        name = str(data.get('name') or '').strip()
        instruction = str(data.get('instruction') or '').strip()
        if not name or not instruction:
            return None
        mode: ScenarioMode = 'patch' if data.get('mode') == 'patch' else 'rewrite'
        sid = str(data.get('id') or f'custom-{uuid4().hex[:8]}').strip()
        return cls(
            id=sid,
            name=name,
            mode=mode,
            instruction=instruction,
            description=str(data.get('description') or '').strip(),
            builtin=False,
        )


BUILTIN_SCENARIOS: tuple[StudioScenario, ...] = (
    StudioScenario(
        id='pronunciation',
        name='朗读纠错',
        mode='patch',
        description='仅修正中文语音合成易误读的专业缩写、数值单位与生僻符号，保持原句风格。',
        instruction=(
            '任务目标：检查讲稿中可能导致中文语音合成（TTS）误读或停顿生硬的局部表达，提出最小范围的替换建议。\n'
            '处理原则：\n'
            '1. 只修改真正容易误读的内容：如偏门或复合行业缩写、明确的数值加计量单位、特殊符号或易读错的多音表达。\n'
            '2. 替换结果应聚焦“让语音引擎读准原词读音”（如英文拼读近似词、字母间加空格、中文谐音、同音字定音或单位符号口播化），'
            '不要把缩写展开成冗长的书面全称，也不要为了润色而改写通顺句子。\n'
            '3. 中文语音引擎本身能自然朗读的常见通用缩写和惯用表达，不要改动。\n'
            '4. 遇到型号、标准编号或无法确定读法的专有名词时，宁可保持原文，不要凭空编造读音。\n'
            '5. 若某段没有任何需要修正的朗读问题，无需输出修改项。'
        ),
        builtin=True,
    ),
    StudioScenario(
        id='spoken',
        name='口语顺稿',
        mode='rewrite',
        description='将偏书面的备注润色为自然流畅的演讲口语，同时保持原意与分段对齐。',
        instruction=(
            '任务目标：将演示讲稿整理为自然、清晰、适合现场配音朗读的中文口语表达。\n'
            '处理原则：\n'
            '1. 消除生硬的书面语、冗长定语和重复衔接词，使句子适合顺畅朗读。\n'
            '2. 严格忠实原文事实、逻辑关系、数据与专有概念，不杜撰新信息。\n'
            '3. 每个编号片段对应演示文稿中的一次动画节拍，请保持片段边界清晰，不要跨片段挪动核心内容。\n'
            '4. 若某段已经足够自然通顺，直接原样保留即可。'
        ),
        builtin=True,
    ),
    StudioScenario(
        id='concise',
        name='精简提炼',
        mode='rewrite',
        description='压缩冗余措辞以缩短配音时长，完整保留关键信息与核心结论。',
        instruction=(
            '任务目标：在不丢失核心观点、关键数据和逻辑衔接的前提下，精简讲稿字数，缩短朗读耗时。\n'
            '处理原则：\n'
            '1. 删除重复铺垫、套话与多余修饰，保留信息密度高、节奏明快的口语表达。\n'
            '2. 不得删改关键数据、结论或专有名词的准确含义。\n'
            '3. 保持各编号片段与原演示节拍一一对应，不要遗漏任何片段。'
        ),
        builtin=True,
    ),
)

PROTOCOL_VERSION = 2
WORD_READINGS_PROMPT_VERSION = 4


def normalize_custom_scenarios(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    builtin_ids = {s.id for s in BUILTIN_SCENARIOS}
    result = []
    seen = set()
    for item in raw:
        parsed = StudioScenario.from_dict(item)
        if parsed is None or parsed.id in builtin_ids or parsed.id in seen:
            continue
        seen.add(parsed.id)
        result.append(parsed.to_dict())
    return result


def all_scenarios(custom_raw=None) -> list[StudioScenario]:
    customs = []
    if isinstance(custom_raw, list):
        builtin_ids = {s.id for s in BUILTIN_SCENARIOS}
        for item in custom_raw:
            parsed = item if isinstance(item, StudioScenario) else StudioScenario.from_dict(item)
            if parsed is not None and parsed.id not in builtin_ids:
                customs.append(parsed)
    return list(BUILTIN_SCENARIOS) + customs


def find_scenario(scenario_id: str, custom_raw=None) -> StudioScenario:
    for item in all_scenarios(custom_raw):
        if item.id == scenario_id:
            return item
    return BUILTIN_SCENARIOS[0]


def _format_rules_block(resolved: ResolvedLexicon, batch_text: str) -> str:
    relevant = resolved.relevant_for_text(batch_text)
    lines = []
    replace_rules = [r for r in relevant if r.rule.action == 'replace']
    keep_rules = [r for r in relevant if r.rule.action == 'keep']
    if replace_rules:
        lines.append('【指定替换规则（务必遵守）】')
        for item in replace_rules:
            note = f'（说明：{item.rule.note}）' if item.rule.note else ''
            lines.append(f'- {item.rule.source} -> {item.rule.target}{note}')
    if keep_rules:
        lines.append('【保持原文规则（禁止修改）】')
        for item in keep_rules:
            note = f'（说明：{item.rule.note}）' if item.rule.note else ''
            lines.append(f'- {item.rule.source}{note}')
    return '\n'.join(lines)


def _format_segments_block(document: ScriptDocument, pages: list[int]) -> str:
    blocks = []
    for page in pages:
        slide = document.slides.get(page)
        if slide is None or slide.is_empty:
            continue
        lines = [f'### 第 {page} 页']
        for seg in slide.segments:
            if not seg.is_empty:
                lines.append(f'[{seg.seg_id}] {seg.text}')
        blocks.append('\n'.join(lines))
    return '\n\n'.join(blocks)


def build_word_readings_messages(
    word: str,
    *,
    context: str = '',
    surrounding_examples: tuple[str, ...] | list[str] = (),
    existing_rule: EffectiveRule | None = None,
) -> list[dict[str, str]]:
    """构造“选词推荐多套中文 TTS 读法方案”的请求消息。"""
    system = (
        '你是中文演示文稿配音（TTS）发音顾问。用户选中了讲稿中的一个词语、缩写、专名或符号，'
        '目标是通过调整喂给语音引擎的文字来让 TTS 读出准确、自然的声音。\n'
        '请结合语境提供 3 到 5 种有区分度的【读法替代文本】，按实用度从高到低排序。\n'
        '核心原则：\n'
        '1. 聚焦“怎么读出该词原本的声音”，而不是“换词改写”或“规范书面写法”。'
        '不要把缩写展开成冗长的中文书面全称或定义，也不要把中文词替换成读音不同的近义词。\n'
        '2. 根据词类优先运用真正能引导 TTS 发音的文本技巧：\n'
        '   - 英文缩写 / 英文专名 / 外来词：\n'
        '     * 拼读近似（优先）：给出双语 TTS 能自然连读出目标音的英文常见近音词、拟音拼写或拆音节写法'
        '（如 SQL→sequel、Vue→view、JSON→Jason、Nginx→engine X、C#→C sharp）；\n'
        '     * 逐字母读：对适合按字母念的缩写，在字母间加空格强制逐字母清晰朗读（如 S Q L、A P I）；\n'
        '     * 中文谐音：用贴近真实读音的常用汉字模拟发音，适配纯中文引擎或英文发音偏弱的引擎（如 西扣、杰森）；\n'
        '     * 混合口播：对带连字符、数字或符号的组合词按段拆成自然读音组合。\n'
        '   - 中文多音字 / 生僻字 / 专名：优先用声韵调一致且无多音歧义的常用同音字替换易误读字（如 校对→叫对），锁定读音而不改变听感。\n'
        '   - 数字 / 单位 / 数学与工程符号：转写为实际口头念出的文字（如 10ms→十毫秒、≥→大于等于）。\n'
        '   - 保持原样：可在末尾附带一项 keep_original=true 的原词方案，方便用户试听当前引擎直读效果或设为保留规则。\n'
        '3. 每个方案的 text 必须是可直接替换回讲稿交给 TTS 引擎朗读的纯文本；'
        '严禁写入国际音标、带声调拼音、斜杠注音、括号注释或解释文字，也不要提供对发音无实际影响的格式变体。\n'
        '4. 仅输出一个合法 JSON 对象，不要附带额外说明。JSON 结构：\n'
        '{\n'
        '  "meaning": "一句话结合语境简述该词含义与常见实际念法",\n'
        '  "options": [\n'
        '    {\n'
        '      "text": "可直接替换进讲稿交给 TTS 朗读的纯文本",\n'
        '      "style": "2-4字读法标签（如：拼读近似 / 逐字母读 / 中文谐音 / 同音定音 / 混合口播 / 口播读法 / 保持原样）",\n'
        '      "note": "不超过18字的听感效果或适配引擎说明",\n'
        '      "keep_original": false\n'
        '    }\n'
        '  ]\n'
        '}'
    )
    parts = [f'目标词语：{word.strip()}']
    if context and context.strip():
        parts.append(f'当前所在句：{context.strip()}')
    extra = [s.strip() for s in surrounding_examples if s and s.strip() and s.strip() != context.strip()]
    if extra:
        parts.append('同份讲稿中的其他上下文：\n' + '\n'.join(f'- {s}' for s in extra[:2]))
    if existing_rule is not None:
        if existing_rule.rule.action == 'keep':
            parts.append(f'当前已有规则（{existing_rule.origin_name}）：保持原文不变。请仍提供可选的替代读法供参考。')
        else:
            parts.append(
                f'当前已有规则（{existing_rule.origin_name}）：替换为“{existing_rule.rule.target}”。'
                '请仍给出其他常见可选读法供比较。'
            )
    return [
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': '\n\n'.join(parts)},
    ]


def build_batch_messages(
    document: ScriptDocument,
    batch_pages: list[int],
    scenario: StudioScenario,
    resolved: ResolvedLexicon,
    *,
    extra_instruction: str = '',
) -> list[dict[str, str]]:
    """构造单批次讲稿优化请求消息（API 调用与外部导出完全一致）。"""
    if scenario.mode == 'patch':
        protocol = (
            '输出要求：仅返回一个合法 JSON 对象，不要包含额外说明。结构如下：\n'
            '{\n'
            '  "edits": [\n'
            '    {\n'
            '      "seg_id": "片段编号（如 P1-S1）",\n'
            '      "original": "片段中需要替换的精确原文子串",\n'
            '      "replacement": "替换后的朗读文字",\n'
            '      "reason": "不超过15字的简短理由",\n'
            '      "category": "pronunciation 或 term",\n'
            '      "occurrence": 1\n'
            '    }\n'
            '  ]\n'
            '}\n'
            '要求：\n'
            '- original 必须与对应片段中的原文逐字完全一致，且范围尽量精简。\n'
            '- 同一片段多次出现同一子串时，用 occurrence（从 1 开始）指明第几次出现。\n'
            '- 若全部片段均无需修改，返回 {"edits": []}。'
        )
    else:
        protocol = (
            '输出要求：仅返回一个合法 JSON 对象，不要包含额外说明。结构如下：\n'
            '{\n'
            '  "segments": [\n'
            '    {\n'
            '      "seg_id": "片段编号（如 P1-S1）",\n'
            '      "text": "该片段优化后的完整正文",\n'
            '      "reason": "不超过15字的简短改动说明（未改动可留空）"\n'
            '    }\n'
            '  ]\n'
            '}\n'
            '要求：\n'
            '- 必须按原编号返回每个待处理片段，不要合并或遗漏编号，也不要在正文中插入分隔符号。\n'
            '- 未需改动的片段请原样返回原文。'
        )

    system = f'你是专业的中文演示文稿配音审校编辑。\n\n{scenario.instruction}\n\n{protocol}'

    user_parts = []
    if extra_instruction and extra_instruction.strip():
        user_parts.append(f'【用户补充要求】\n{extra_instruction.strip()}')

    batch_text = document.full_plain_text(batch_pages)
    rules_block = _format_rules_block(resolved, batch_text)
    if rules_block:
        user_parts.append(rules_block)

    before_ctx, after_ctx = document.neighbor_context(batch_pages)
    if before_ctx or after_ctx:
        ctx_lines = ['【邻页只读参考（仅供理解上下文，不要对参考页输出修改）】']
        if before_ctx:
            ctx_lines.append('上文：' + before_ctx)
        if after_ctx:
            ctx_lines.append('下文：' + after_ctx)
        user_parts.append('\n'.join(ctx_lines))

    user_parts.append('【待处理讲稿】\n' + _format_segments_block(document, batch_pages))
    return [
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': '\n\n'.join(user_parts)},
    ]
