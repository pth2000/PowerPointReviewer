"""AI 审校工作台后台任务线程（分批优化与选词读法推荐）。"""

from __future__ import annotations

import time
from collections.abc import Callable

from PySide6.QtCore import QThread, Signal

from app.ai_studio import llm as studio_llm
from app.ai_studio.cache import StudioCache
from app.ai_studio.lexicon import EffectiveRule, ResolvedLexicon
from app.ai_studio.pipeline import ResponseParseError, optimize_pages, suggest_word_readings
from app.ai_studio.prompts import StudioScenario
from app.ai_studio.script import ScriptDocument
from app.logging_setup import get_logger


class _StreamCoalescer:
    """在工作线程内轻度合并高频同类型流式增量，首字即时送达并避免淹没界面事件循环。"""

    def __init__(self, emit: Callable[[str, str], None], *, interval: float = 0.06):
        self._emit = emit
        self._interval = interval
        self._kind: str | None = None
        self._chunks: list[str] = []
        self._last_flush = 0.0

    def push(self, kind: str, delta: str) -> None:
        if not delta:
            return
        now = time.monotonic()
        if self._kind is None:
            # 首字立即推送，保证思考/生成状态无延迟呈现
            self._emit(kind, delta)
            self._kind = kind
            self._last_flush = now
            return
        if kind != self._kind:
            self.flush()
            self._emit(kind, delta)
            self._kind = kind
            self._last_flush = now
            return
        self._chunks.append(delta)
        if now - self._last_flush >= self._interval:
            self.flush()

    def flush(self) -> None:
        if self._chunks and self._kind is not None:
            text = ''.join(self._chunks)
            self._chunks.clear()
            self._emit(self._kind, text)
            self._last_flush = time.monotonic()

    def reset(self) -> None:
        self.flush()
        self._kind = None


class StudioWordReadingTask(QThread):
    """在后台为选中词语结合上下文生成多套建议读法。"""

    stage_changed = Signal(str)
    trace_started = Signal(str)
    stream_connected = Signal()
    stream_delta = Signal(str, str)
    completed = Signal(object)
    failed = Signal(str, str)
    cancelled_signal = Signal()

    def __init__(
        self,
        word: str,
        llm_config: dict,
        *,
        context: str = '',
        surrounding_examples: tuple[str, ...] | list[str] = (),
        existing_rule: EffectiveRule | None = None,
        cache_identity: str = '',
        bypass_cache: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self.word = word
        self.llm_config = dict(llm_config)
        self.context = context
        self.surrounding_examples = tuple(surrounding_examples)
        self.existing_rule = existing_rule
        self.cache_identity = cache_identity
        self.bypass_cache = bool(bypass_cache)

    def run(self):
        coalescer = _StreamCoalescer(self.stream_delta.emit)

        def _on_trace_start(title: str) -> None:
            coalescer.reset()
            self.trace_started.emit(title)

        try:
            cache = StudioCache(self.cache_identity) if self.cache_identity else None
            result = suggest_word_readings(
                self.word,
                context=self.context,
                surrounding_examples=self.surrounding_examples,
                existing_rule=self.existing_rule,
                llm_config=self.llm_config,
                cache=cache,
                bypass_cache=self.bypass_cache,
                on_stage=self.stage_changed.emit,
                on_stream=coalescer.push,
                on_trace_start=_on_trace_start,
                on_connected=self.stream_connected.emit,
                cancelled=self.isInterruptionRequested,
            )
        except InterruptedError:
            coalescer.flush()
            self.cancelled_signal.emit()
            return
        except ResponseParseError as exc:
            coalescer.flush()
            if self.isInterruptionRequested():
                self.cancelled_signal.emit()
                return
            detail = f'{exc}\n\n模型原始回复：\n{exc.raw_text or "（空）"}'
            self.failed.emit(str(exc), detail)
            return
        except Exception as exc:
            coalescer.flush()
            if self.isInterruptionRequested():
                self.cancelled_signal.emit()
                return
            get_logger().exception('讲稿读法推荐失败')
            full = str(exc)
            self.failed.emit(full.split('\n\n', 1)[0], full)
            return
        coalescer.flush()
        if self.isInterruptionRequested():
            self.cancelled_signal.emit()
            return
        self.completed.emit(result)


class StudioOptimizeTask(QThread):
    """在后台按自适应批次优化已选页面。"""

    stage_changed = Signal(str)
    trace_started = Signal(str)
    stream_connected = Signal()
    batch_started = Signal(object, int, int)
    stream_delta = Signal(str, str)
    page_ready = Signal(int, object, bool, object)
    page_failed = Signal(int, str, str)
    failed = Signal(str, str)
    finished_summary = Signal(object)

    def __init__(
        self,
        document: ScriptDocument,
        selected_pages: list[int],
        scenario: StudioScenario,
        resolved: ResolvedLexicon,
        llm_config: dict,
        *,
        extra_instruction: str = '',
        cache_identity: str = '',
        parent=None,
    ):
        super().__init__(parent)
        self.document = document
        self.selected_pages = list(selected_pages)
        self.scenario = scenario
        self.resolved = resolved
        self.llm_config = dict(llm_config)
        self.extra_instruction = extra_instruction
        self.cache_identity = cache_identity

    def run(self):
        coalescer = _StreamCoalescer(self.stream_delta.emit)
        succeeded = 0
        failed = 0
        cached_pages = 0
        guarded_terms: list[str] = []

        def _on_trace_start(title: str) -> None:
            coalescer.reset()
            self.trace_started.emit(title)

        def _on_page_ready(page: int, suggestions, from_cache: bool, guarded) -> None:
            nonlocal succeeded, cached_pages
            succeeded += 1
            if from_cache:
                cached_pages += 1
            for term in guarded or ():
                if term not in guarded_terms:
                    guarded_terms.append(term)
            coalescer.flush()
            self.page_ready.emit(page, suggestions, from_cache, guarded)

        def _on_page_failed(page: int, message: str, detail: str) -> None:
            nonlocal failed
            failed += 1
            coalescer.flush()
            self.page_failed.emit(page, message, detail)

        try:
            cache = StudioCache(self.cache_identity) if self.cache_identity else None
            summary = optimize_pages(
                self.document,
                self.selected_pages,
                self.scenario,
                self.resolved,
                llm_config=self.llm_config,
                extra_instruction=self.extra_instruction,
                cache=cache,
                on_batch_start=self.batch_started.emit,
                on_page_ready=_on_page_ready,
                on_page_error=_on_page_failed,
                on_stage=self.stage_changed.emit,
                on_stream=coalescer.push,
                on_trace_start=_on_trace_start,
                on_connected=self.stream_connected.emit,
                cancelled=self.isInterruptionRequested,
            )
        except Exception as exc:
            coalescer.flush()
            if self.isInterruptionRequested():
                self.finished_summary.emit({
                    'total_pages': len(self.selected_pages),
                    'succeeded': succeeded,
                    'failed': failed,
                    'cached_pages': cached_pages,
                    'cancelled': True,
                    'guarded_terms': guarded_terms,
                    'skipped_edits': 0,
                })
                return
            get_logger().exception('讲稿审校任务失败')
            self.failed.emit('讲稿优化中断，请查看错误详情后重试。', str(exc))
            return
        coalescer.flush()
        self.finished_summary.emit(summary)


class StudioLLMModelsTask(QThread):
    """在后台按所选协议查询可用模型列表，支持中途取消。"""

    completed = Signal(bool, object)

    def __init__(self, llm_config: dict, parent=None):
        super().__init__(parent)
        self.llm_config = dict(llm_config)

    def run(self):
        try:
            models = studio_llm.list_models(
                protocol=self.llm_config.get('protocol') or 'openai_chat',
                base_url=self.llm_config.get('base_url', ''),
                api_key=self.llm_config.get('api_key', ''),
                timeout=min(int(self.llm_config.get('timeout') or 15), 30),
                extra_headers=self.llm_config.get('extra_headers'),
                cancelled=self.isInterruptionRequested,
            )
            if self.isInterruptionRequested():
                return
            self.completed.emit(True, models)
        except InterruptedError:
            return
        except Exception as exc:
            if self.isInterruptionRequested():
                return
            get_logger().exception('获取 AI 模型列表失败')
            self.completed.emit(False, str(exc))


class StudioLLMTestTask(QThread):
    """在后台按所选协议执行流式连通性测试。"""

    connected = Signal()
    stream_delta = Signal(str, str)
    completed = Signal(bool, str)

    def __init__(self, llm_config: dict, parent=None):
        super().__init__(parent)
        self.llm_config = dict(llm_config)

    def run(self):
        coalescer = _StreamCoalescer(self.stream_delta.emit)
        try:
            reply = studio_llm.test_connection(
                protocol=self.llm_config.get('protocol') or 'openai_chat',
                base_url=self.llm_config.get('base_url', ''),
                api_key=self.llm_config.get('api_key', ''),
                model=self.llm_config.get('model', ''),
                timeout=int(self.llm_config.get('timeout') or 60),
                reasoning_effort=self.llm_config.get('reasoning_effort') or 'auto',
                temperature=self.llm_config.get('temperature'),
                max_tokens=self.llm_config.get('max_tokens'),
                extra_headers=self.llm_config.get('extra_headers'),
                cancelled=self.isInterruptionRequested,
                on_update=coalescer.push,
                on_connected=self.connected.emit,
            )
            coalescer.flush()
            if self.isInterruptionRequested():
                return
            self.completed.emit(True, reply)
        except InterruptedError:
            coalescer.flush()
            return
        except Exception as exc:
            coalescer.flush()
            if self.isInterruptionRequested():
                return
            get_logger().exception('测试 AI 接口连接失败')
            self.completed.emit(False, str(exc))

