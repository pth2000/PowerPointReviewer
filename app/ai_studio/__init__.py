"""独立的 AI 讲稿审校工作台引擎（无 Qt 依赖）。

负责讲稿分段解析、两态词典规则、结构化补丁/差异锚定、提示词构造、
分批优化调度与外部 AI 协同交换。
"""

from app.ai_studio.lexicon import (
    EffectiveRule,
    LexiconConflict,
    LexiconLibrary,
    LexiconRule,
    ResolvedLexicon,
)
from app.ai_studio.model import (
    EditSuggestion,
    PageState,
    ReadingOption,
    StudioSession,
    WordReadingResult,
)
from app.ai_studio.profiles import (
    PROTOCOLS,
    PROVIDER_PRESETS,
    LLMProfile,
    ProtocolSpec,
    ProviderPreset,
)
from app.ai_studio.prompts import BUILTIN_SCENARIOS, StudioScenario
from app.ai_studio.script import ScriptDocument, Segment, SlideData

__all__ = [
    'BUILTIN_SCENARIOS',
    'PROTOCOLS',
    'PROVIDER_PRESETS',
    'EditSuggestion',
    'EffectiveRule',
    'LLMProfile',
    'LexiconConflict',
    'LexiconLibrary',
    'LexiconRule',
    'PageState',
    'ProtocolSpec',
    'ProviderPreset',
    'ReadingOption',
    'ResolvedLexicon',
    'ScriptDocument',
    'Segment',
    'SlideData',
    'StudioScenario',
    'StudioSession',
    'WordReadingResult',
]
