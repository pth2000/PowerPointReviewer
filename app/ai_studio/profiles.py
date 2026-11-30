"""AI 审校工作台的多协议接口档案、服务商预设与请求地址解析。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit
from uuid import uuid4

PROTOCOL_OPENAI_CHAT = 'openai_chat'
PROTOCOL_OPENAI_RESPONSES = 'openai_responses'
PROTOCOL_ANTHROPIC = 'anthropic'
PROTOCOL_GEMINI = 'gemini'


@dataclass(frozen=True)
class ProtocolSpec:
    """单个大模型接口协议的静态元数据与界面说明。"""

    id: str
    label: str
    short_label: str
    default_base_url: str
    url_placeholder: str
    key_placeholder: str
    model_placeholder: str
    description: str


PROTOCOLS: tuple[ProtocolSpec, ...] = (
    ProtocolSpec(
        id=PROTOCOL_OPENAI_CHAT,
        label='OpenAI Chat Completions',
        short_label='Chat',
        default_base_url='https://api.openai.com/v1',
        url_placeholder='https://api.openai.com/v1（结尾加 # 可禁用自动补全）',
        key_placeholder='sk-…（本地服务可留空）',
        model_placeholder='选择或输入模型名称',
        description='通用对话补全协议，兼容 DeepSeek、通义百炼、智谱、Kimi 等绝大多数第三方 API 与本地模型服务。',
    ),
    ProtocolSpec(
        id=PROTOCOL_OPENAI_RESPONSES,
        label='OpenAI Responses',
        short_label='Responses',
        default_base_url='https://api.openai.com/v1',
        url_placeholder='https://api.openai.com/v1（自动补全 /responses）',
        key_placeholder='sk-…',
        model_placeholder='选择或输入模型名称',
        description='OpenAI Responses 协议，适用于 GPT-6 / xAI Grok 及支持 /v1/responses 的兼容网关。',
    ),
    ProtocolSpec(
        id=PROTOCOL_ANTHROPIC,
        label='Anthropic Messages',
        short_label='Claude',
        default_base_url='https://api.anthropic.com/v1',
        url_placeholder='https://api.anthropic.com/v1（自动补全 /messages）',
        key_placeholder='sk-ant-…',
        model_placeholder='选择或输入模型名称',
        description='Anthropic 原生协议，使用 x-api-key 鉴权，适用于 Claude 官方及 Anthropic 兼容接口。',
    ),
    ProtocolSpec(
        id=PROTOCOL_GEMINI,
        label='Google Gemini',
        short_label='Gemini',
        default_base_url='https://generativelanguage.googleapis.com/v1beta',
        url_placeholder='https://generativelanguage.googleapis.com/v1beta',
        key_placeholder='AIza…（Google AI Studio 密钥）',
        model_placeholder='选择或输入模型名称',
        description='Google Gemini 原生协议，使用 x-goog-api-key 鉴权，支持原生思考预算与模型列表。',
    ),
)

PROTOCOL_MAP: dict[str, ProtocolSpec] = {spec.id: spec for spec in PROTOCOLS}
VALID_PROTOCOLS: frozenset[str] = frozenset(PROTOCOL_MAP)

REASONING_EFFORTS: tuple[tuple[str, str], ...] = (
    ('auto', '默认（跟随模型）'),
    ('off', '关闭'),
    ('low', '低'),
    ('medium', '中'),
    ('high', '高'),
)
VALID_REASONING_EFFORTS: frozenset[str] = frozenset(key for key, _ in REASONING_EFFORTS)


@dataclass(frozen=True)
class ProviderPreset:
    """新建接口档案时的服务商预设。"""

    id: str
    name: str
    category: str  # 'custom' | 'global' | 'china' | 'gateway' | 'local'
    protocol: str
    base_url: str
    default_model: str = ''
    requires_key: bool = True


PROVIDER_PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        id='custom',
        name='自定义接口',
        category='custom',
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url='',
    ),
    # 国际主流服务商（默认指向当前旗舰模型）
    ProviderPreset(
        id='openai',
        name='OpenAI',
        category='global',
        protocol=PROTOCOL_OPENAI_RESPONSES,
        base_url='https://api.openai.com/v1',
        default_model='gpt-6.2-astra',
    ),
    ProviderPreset(
        id='anthropic',
        name='Anthropic Claude',
        category='global',
        protocol=PROTOCOL_ANTHROPIC,
        base_url='https://api.anthropic.com/v1',
        default_model='claude-opus-5-5',
    ),
    ProviderPreset(
        id='gemini',
        name='Google Gemini',
        category='global',
        protocol=PROTOCOL_GEMINI,
        base_url='https://generativelanguage.googleapis.com/v1beta',
        default_model='gemini-4-carbon',
    ),
    ProviderPreset(
        id='xai',
        name='xAI Grok',
        category='global',
        protocol=PROTOCOL_OPENAI_RESPONSES,
        base_url='https://api.x.ai/v1',
        default_model='grok-4.7',
    ),
    # 国内主流服务商（默认指向当前旗舰模型）
    ProviderPreset(
        id='deepseek',
        name='DeepSeek',
        category='china',
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url='https://api.deepseek.com/v1',
        default_model='deepseek-v4-pro',
    ),
    ProviderPreset(
        id='qwen',
        name='通义百炼（Qwen）',
        category='china',
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url='https://dashscope.aliyuncs.com/compatible-mode/v1',
        default_model='qwen4-max',
    ),
    ProviderPreset(
        id='zhipu',
        name='智谱 AI（GLM）',
        category='china',
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url='https://open.bigmodel.cn/api/paas/v4',
        default_model='glm-5.3',
    ),
    ProviderPreset(
        id='moonshot',
        name='Moonshot（Kimi）',
        category='china',
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url='https://api.moonshot.cn/v1',
        default_model='kimi-k3.1-pro',
    ),
    ProviderPreset(
        id='volcengine',
        name='火山方舟（豆包）',
        category='china',
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url='https://ark.cn-beijing.volces.com/api/v3',
        default_model='doubao-seed-2-1-pro-260915',
    ),
    ProviderPreset(
        id='minimax',
        name='MiniMax',
        category='china',
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url='https://api.minimaxi.com/v1',
        default_model='MiniMax-M3',
    ),
    # 聚合网关
    ProviderPreset(
        id='openrouter',
        name='OpenRouter',
        category='gateway',
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url='https://openrouter.ai/api/v1',
        default_model='openai/gpt-6.2-astra',
    ),
    ProviderPreset(
        id='siliconflow',
        name='硅基流动',
        category='gateway',
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url='https://api.siliconflow.cn/v1',
        default_model='deepseek-ai/DeepSeek-V4.1-Flash',
    ),
    # 本地模型（仅保留一个通用预设）
    ProviderPreset(
        id='ollama',
        name='Ollama（本地）',
        category='local',
        protocol=PROTOCOL_OPENAI_CHAT,
        base_url='http://localhost:11434/v1',
        requires_key=False,
    ),
)

_HEADER_NAME_RE = re.compile(r'^[!#$%&\'*+\-.^_`|~0-9A-Za-z]+$')
_LOCAL_COMPAT_PORTS = frozenset({11434, 1234})


def protocol_spec(protocol: str) -> ProtocolSpec:
    """按协议标识返回规格定义，未知值回退到 OpenAI Chat Completions。"""
    return PROTOCOL_MAP.get(str(protocol or '').strip(), PROTOCOL_MAP[PROTOCOL_OPENAI_CHAT])


def normalize_protocol(protocol: str) -> str:
    """规范化协议标识。"""
    value = str(protocol or '').strip()
    return value if value in VALID_PROTOCOLS else PROTOCOL_OPENAI_CHAT


def normalize_reasoning_effort(value: str) -> str:
    """规范化思考强度标识。"""
    text = str(value or '').strip().lower()
    return text if text in VALID_REASONING_EFFORTS else 'auto'


def _clamp_timeout(value) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 120
    return max(30, min(600, parsed))


def _normalize_temperature(value) -> float | None:
    if value is None or value == '':
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return round(max(0.0, min(2.0, parsed)), 2)


def _normalize_max_tokens(value) -> int | None:
    if value is None or value == '':
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return max(256, min(128000, parsed))


def sanitize_headers(raw) -> dict[str, str]:
    """清理持久化或传入的自定义请求头字典，剔除非法键名或换行符。"""
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, str] = {}
    for key, val in raw.items():
        name = str(key or '').strip()
        if not name or not _HEADER_NAME_RE.match(name):
            continue
        text = str(val if val is not None else '').replace('\r', '').replace('\n', '').strip()
        cleaned[name] = text
    return cleaned


def parse_extra_headers(text: str) -> tuple[dict[str, str], list[str]]:
    """解析多行 ``Header-Name: Value`` 文本，返回 ``(有效字典, 无法解析的行)``。"""
    headers: dict[str, str] = {}
    invalid: list[str] = []
    for raw_line in str(text or '').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        if ':' not in line:
            invalid.append(line)
            continue
        name, _, value = line.partition(':')
        name = name.strip()
        value = value.replace('\r', '').replace('\n', '').strip()
        if not name or not _HEADER_NAME_RE.match(name):
            invalid.append(line)
            continue
        headers[name] = value
    return headers, invalid


def format_extra_headers(headers: dict[str, str]) -> str:
    """将自定义请求头字典格式化为多行编辑文本。"""
    return '\n'.join(f'{k}: {v}' for k, v in sanitize_headers(headers).items())


@dataclass
class LLMProfile:
    """单套可保存、可切换的大模型接口配置档案。"""

    id: str = field(default_factory=lambda: uuid4().hex[:8])
    name: str = '默认接口'
    protocol: str = PROTOCOL_OPENAI_CHAT
    base_url: str = 'https://api.openai.com/v1'
    api_key: str = ''
    model: str = ''
    timeout: int = 120
    reasoning_effort: str = 'auto'
    temperature: float | None = None
    max_tokens: int | None = None
    extra_headers: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        self.id = str(self.id or '').strip() or uuid4().hex[:8]
        self.name = str(self.name or '').strip() or '未命名接口'
        self.protocol = normalize_protocol(self.protocol)
        self.base_url = str(self.base_url or '').strip()
        self.api_key = str(self.api_key or '')
        self.model = str(self.model or '').strip()
        self.timeout = _clamp_timeout(self.timeout)
        self.reasoning_effort = normalize_reasoning_effort(self.reasoning_effort)
        self.temperature = _normalize_temperature(self.temperature)
        self.max_tokens = _normalize_max_tokens(self.max_tokens)
        self.extra_headers = sanitize_headers(self.extra_headers)

    @property
    def spec(self) -> ProtocolSpec:
        return protocol_spec(self.protocol)

    def is_ready(self) -> bool:
        return bool(self.base_url.strip() and self.model.strip())

    def has_advanced_options(self) -> bool:
        return (
            self.temperature is not None
            or self.max_tokens is not None
            or bool(self.extra_headers)
        )

    def clone(self, *, new_name: str | None = None) -> LLMProfile:
        return LLMProfile(
            id=uuid4().hex[:8],
            name=new_name or f'{self.name}（副本）',
            protocol=self.protocol,
            base_url=self.base_url,
            api_key=self.api_key,
            model=self.model,
            timeout=self.timeout,
            reasoning_effort=self.reasoning_effort,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            extra_headers=dict(self.extra_headers),
        )

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'name': self.name,
            'protocol': self.protocol,
            'base_url': self.base_url,
            'api_key': self.api_key,
            'model': self.model,
            'timeout': self.timeout,
            'reasoning_effort': self.reasoning_effort,
            'temperature': self.temperature,
            'max_tokens': self.max_tokens,
            'extra_headers': dict(self.extra_headers),
        }

    def to_request_config(self) -> dict:
        """构造供 ``studio_llm`` 与审校流水线使用的请求配置字典。"""
        return {
            'profile_id': self.id,
            'profile_name': self.name,
            'protocol': self.protocol,
            'base_url': self.base_url.strip(),
            'api_key': self.api_key.strip(),
            'model': self.model.strip(),
            'timeout': self.timeout,
            'reasoning_effort': self.reasoning_effort,
            'temperature': self.temperature,
            'max_tokens': self.max_tokens,
            'extra_headers': dict(self.extra_headers),
        }

    @classmethod
    def from_dict(cls, raw: dict) -> LLMProfile | None:
        if not isinstance(raw, dict):
            return None
        return cls(
            id=str(raw.get('id') or '').strip() or uuid4().hex[:8],
            name=str(raw.get('name') or '').strip() or '未命名接口',
            protocol=str(raw.get('protocol') or PROTOCOL_OPENAI_CHAT),
            base_url=str(raw.get('base_url') or '').strip(),
            api_key=str(raw.get('api_key') or ''),
            model=str(raw.get('model') or '').strip(),
            timeout=raw.get('timeout', 120),
            reasoning_effort=str(raw.get('reasoning_effort') or 'auto'),
            temperature=raw.get('temperature'),
            max_tokens=raw.get('max_tokens'),
            extra_headers=raw.get('extra_headers') or {},
        )

    @classmethod
    def from_preset(cls, preset: ProviderPreset, *, existing_names: set[str] | None = None) -> LLMProfile:
        base_name = preset.name
        name = base_name
        if existing_names:
            idx = 2
            while name in existing_names:
                name = f'{base_name} {idx}'
                idx += 1
        return cls(
            id=uuid4().hex[:8],
            name=name,
            protocol=preset.protocol,
            base_url=preset.base_url,
            api_key='',
            model=preset.default_model,
            timeout=120,
            reasoning_effort='auto',
        )


def normalize_profiles(raw) -> list[dict]:
    """将配置列表清洗为可持久化的字典数组，去重 ID 并丢弃非法项。"""
    if not isinstance(raw, list):
        return []
    seen_ids: set[str] = set()
    normalized: list[dict] = []
    for item in raw:
        profile = LLMProfile.from_dict(item) if isinstance(item, dict) else None
        if profile is None:
            continue
        while profile.id in seen_ids:
            profile.id = uuid4().hex[:8]
        seen_ids.add(profile.id)
        normalized.append(profile.to_dict())
    return normalized


def load_profiles_from_settings(app_settings) -> tuple[list[LLMProfile], str]:
    """从应用偏好加载接口档案列表及当前启用 ID；尚未配置时返回空白默认档案。"""
    raw_list = app_settings.get('ai_studio_profiles') or []
    profiles: list[LLMProfile] = []
    seen_ids: set[str] = set()
    if isinstance(raw_list, list):
        for item in raw_list:
            prof = LLMProfile.from_dict(item) if isinstance(item, dict) else None
            if prof is None:
                continue
            while prof.id in seen_ids:
                prof.id = uuid4().hex[:8]
            seen_ids.add(prof.id)
            profiles.append(prof)

    if not profiles:
        default = LLMProfile(id='default', name='默认接口')
        return [default], default.id

    active_id = str(app_settings.get('ai_studio_active_profile') or '').strip()
    if active_id not in {p.id for p in profiles}:
        active_id = profiles[0].id
    return profiles, active_id


def save_profiles_to_settings(app_settings, profiles: list[LLMProfile], active_id: str) -> None:
    """将接口档案列表与当前启用 ID 写回应用偏好。"""
    serialized = [p.to_dict() for p in profiles]
    valid_ids = {item['id'] for item in serialized}
    chosen = active_id if active_id in valid_ids else (serialized[0]['id'] if serialized else '')
    app_settings.set('ai_studio_profiles', serialized)
    app_settings.set('ai_studio_active_profile', chosen)


def active_profile_from_settings(app_settings) -> LLMProfile:
    """返回当前生效的接口配置档案。"""
    profiles, active_id = load_profiles_from_settings(app_settings)
    for profile in profiles:
        if profile.id == active_id:
            return profile
    return profiles[0]


def _maybe_append_local_v1(base: str) -> str:
    """对省略 ``/v1`` 的本机 Ollama / LM Studio 根地址自动补齐 ``/v1``。"""
    try:
        parsed = urlsplit(base)
    except ValueError:
        return base
    host = (parsed.hostname or '').lower()
    if host in ('localhost', '127.0.0.1', '::1') and parsed.port in _LOCAL_COMPAT_PORTS:
        if not parsed.path or parsed.path == '/':
            return base.rstrip('/') + '/v1'
    return base


def _gemini_versioned_base(base: str) -> str:
    clean = base.rstrip('/')
    if clean.endswith('/openai'):
        clean = clean[:-len('/openai')]
    try:
        parsed = urlsplit(clean)
    except ValueError:
        return clean
    path = parsed.path.rstrip('/')
    if not path:
        return f'{clean}/v1beta'
    return clean


def resolve_endpoint_url(protocol: str, base_url: str, *, model: str = '') -> str:
    """按协议规范化对话请求地址；地址末尾带 ``#`` 时原样使用精确路径。"""
    raw = str(base_url or '').strip()
    if not raw:
        return ''
    if raw.endswith('#'):
        return raw[:-1].strip()

    proto = normalize_protocol(protocol)
    base = raw.rstrip('/')

    if proto == PROTOCOL_OPENAI_CHAT:
        if base.endswith('/chat/completions'):
            return base
        if base.endswith('/responses'):
            return base[:-len('/responses')] + '/chat/completions'
        base = _maybe_append_local_v1(base)
        return f'{base}/chat/completions'

    if proto == PROTOCOL_OPENAI_RESPONSES:
        if base.endswith('/responses'):
            return base
        if base.endswith('/chat/completions'):
            return base[:-len('/chat/completions')] + '/responses'
        base = _maybe_append_local_v1(base)
        return f'{base}/responses'

    if proto == PROTOCOL_ANTHROPIC:
        if base.endswith('/messages'):
            return base
        if base.endswith('/v1') or base.endswith('/v1beta'):
            return f'{base}/messages'
        return f'{base}/v1/messages'

    # Google Gemini 原生协议
    if ':streamGenerateContent' in base or ':generateContent' in base:
        if ':streamGenerateContent' in base and 'alt=' not in base:
            sep = '&' if '?' in base else '?'
            return f'{base}{sep}alt=sse'
        return base
    versioned = _gemini_versioned_base(base)
    clean_model = str(model or '').strip()
    if clean_model.startswith('models/'):
        clean_model = clean_model[len('models/'):]
    model_part = quote(clean_model, safe='-._~:') if clean_model else '<模型>'
    return f'{versioned}/models/{model_part}:streamGenerateContent?alt=sse'


def resolve_models_url(protocol: str, base_url: str) -> str:
    """按协议规范化模型列表查询地址。"""
    raw = str(base_url or '').strip()
    if not raw:
        return ''
    if raw.endswith('#'):
        raw = raw[:-1].strip()
    proto = normalize_protocol(protocol)
    base = raw.rstrip('/')

    if proto in (PROTOCOL_OPENAI_CHAT, PROTOCOL_OPENAI_RESPONSES):
        for suffix in ('/chat/completions', '/responses'):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        base = _maybe_append_local_v1(base)
        return f'{base}/models'

    if proto == PROTOCOL_ANTHROPIC:
        if base.endswith('/messages'):
            base = base[:-len('/messages')]
        elif not (base.endswith('/v1') or base.endswith('/v1beta')):
            base = f'{base}/v1'
        return f'{base}/models'

    # Gemini
    if '/models/' in base:
        base = base.split('/models/', 1)[0]
    versioned = _gemini_versioned_base(base)
    return f'{versioned}/models?pageSize=200'
