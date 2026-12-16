"""AI 审校工作台引擎层的单元测试（无 Qt 依赖、无外网请求）。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.ai_studio.cache import StudioCache
from app.ai_studio.exchange import export_task_markdown, parse_external_result
from app.ai_studio.lexicon import (
    LexiconLibrary,
    LexiconRule,
    export_libraries_payload,
    import_libraries_payload,
    resolve_lexicon,
    term_occurrence_summary,
    violates_keep_protection,
)
from app.ai_studio.llm import (
    StudioAnthropicStream,
    StudioChatStream,
    StudioGeminiStream,
    StudioResponsesStream,
    build_chat_request,
    parse_models_payload,
)
from app.ai_studio.model import (
    EditSuggestion,
    StudioSession,
    build_audition_snippet,
    build_inline_runs,
    diff_segment_to_suggestions,
    render_segment_text,
    scan_lexicon_suggestions,
)
from app.ai_studio.pipeline import (
    ResponseParseError,
    extract_json_object,
    optimize_pages,
    parse_patch_response,
    parse_rewrite_response,
    parse_word_readings_response,
    suggest_word_readings,
)
from app.ai_studio.profiles import (
    PROTOCOL_ANTHROPIC,
    PROTOCOL_GEMINI,
    PROTOCOL_OPENAI_CHAT,
    PROTOCOL_OPENAI_RESPONSES,
    PROVIDER_PRESETS,
    VALID_PROTOCOLS,
    LLMProfile,
    format_extra_headers,
    load_profiles_from_settings,
    parse_extra_headers,
    resolve_endpoint_url,
    resolve_models_url,
    save_profiles_to_settings,
)
from app.ai_studio.prompts import (
    BUILTIN_SCENARIOS,
    build_batch_messages,
    build_word_readings_messages,
    find_scenario,
)
from app.ai_studio.script import ScriptDocument
from app.ai_studio.transport import StreamError
from app.settings_store import AppSettings


class ScriptDocumentTests(unittest.TestCase):
    def test_lossless_reconstruct_preserves_separators_and_whitespace(self):
        notes = {
            1: '第一段。\n●\n第二段。●',
            2: '  单独一段  ',
            3: '   ',
            4: '前段●中段●后段',
        }
        doc = ScriptDocument(notes, mark='●')
        self.assertEqual(doc.non_empty_pages, (1, 2, 4))
        for page in doc.pages:
            self.assertEqual(doc.slide(page).reconstruct({}), doc.notes[page])

        updated = doc.slide(1).reconstruct({1: '改动后的第二段。'})
        self.assertEqual(updated, '第一段。\n●\n改动后的第二段。●')

    def test_adaptive_batches_and_neighbor_context(self):
        notes = {page: f'第{page}页讲稿内容。' * 10 for page in range(1, 9)}
        doc = ScriptDocument(notes, mark='●')
        batches = doc.build_batches({2, 3, 4, 5, 6}, max_chars=260, max_pages=3)
        self.assertTrue(len(batches) >= 2)
        self.assertEqual([p for b in batches for p in b], [2, 3, 4, 5, 6])
        before, after = doc.neighbor_context([3, 4], max_chars=60)
        self.assertTrue(before.startswith('第 2 页：'))
        self.assertTrue(after.startswith('第 5 页：'))


class LexiconEngineTests(unittest.TestCase):
    def test_precedence_and_conflict_detection(self):
        lib_a = LexiconLibrary(
            name='通信库',
            rules=[
                LexiconRule(source='MAC-PHY', action='replace', target='麦克物理层'),
                LexiconRule(source='QoS', action='replace', target='服务质量'),
            ],
        )
        lib_b = LexiconLibrary(
            name='自用库',
            rules=[
                LexiconRule(source='MAC-PHY', action='replace', target='迈克物理层'),
                LexiconRule(source='CPU', action='replace', target='中央处理器'),
            ],
        )
        deck_rules = [LexiconRule(source='QoS', action='keep')]
        resolved = resolve_lexicon([lib_a, lib_b], deck_rules)

        # MAC-PHY 在两个个人库冲突，不得悄悄覆盖
        self.assertEqual([c.source for c in resolved.conflicts], ['MAC-PHY'])
        # 本稿规则覆盖个人库
        qos = next(r for r in resolved.rules if r.rule.source == 'QoS')
        self.assertEqual(qos.origin, 'deck')
        self.assertEqual(qos.rule.action, 'keep')
        # 个人库规则正常生效
        cpu = resolved.find_rule('cpu')
        self.assertIsNotNone(cpu)
        self.assertEqual(cpu.origin, 'library')
        self.assertEqual(cpu.rule.action, 'replace')

    def test_explicit_keep_rules_guard_without_builtin_controversial_blocks(self):
        # 未设置规则时，App、OLED、CPU 等均不受内置硬拦截，交由用户自由决定读法
        empty_resolved = resolve_lexicon([], [])
        seg = '这款 App 运行在 OLED 屏幕上，依赖 CPU 调度与 10ms 刷新。'
        self.assertIsNone(violates_keep_protection(seg, seg.index('App'), seg.index('App') + 3, 'A P P', empty_resolved))
        self.assertIsNone(violates_keep_protection(seg, seg.index('OLED'), seg.index('OLED') + 4, '欧莱德', empty_resolved))
        self.assertIsNone(violates_keep_protection(seg, seg.index('CPU'), seg.index('CPU') + 3, 'C P U', empty_resolved))

        # 仅当用户显式设置 keep 规则时才锁定保护
        kept_resolved = resolve_lexicon([], [LexiconRule(source='OLED', action='keep')])
        self.assertEqual(
            violates_keep_protection(seg, seg.index('OLED'), seg.index('OLED') + 4, '欧莱德', kept_resolved),
            'OLED',
        )
        # 整句润色时若保留了 OLED 原文，允许通过
        self.assertIsNone(
            violates_keep_protection(seg, 0, len(seg), '这款应用运行在 OLED 屏上。', kept_resolved)
        )

    def test_offline_lexicon_scan_and_roundtrip_import_export(self):
        doc = ScriptDocument({1: '这里讨论 MAC-PHY 接口和 MAC-PHY 架构。'}, mark='●')
        lib = LexiconLibrary(name='网络', rules=[LexiconRule(source='MAC-PHY', action='replace', target='麦克物理层')])
        payload = export_libraries_payload([lib])
        restored = import_libraries_payload(payload)
        self.assertEqual(len(restored), 1)
        self.assertEqual(restored[0].rules[0].target, '麦克物理层')

        resolved = resolve_lexicon(restored, [])
        scanned = scan_lexicon_suggestions(doc, {1}, resolved)
        self.assertEqual(len(scanned[1]), 2)
        self.assertTrue(all(s.source == 'lexicon' and s.replacement == '麦克物理层' for s in scanned[1]))

        total, pages, examples = term_occurrence_summary(doc, 'MAC-PHY', max_examples=2)
        self.assertEqual(total, 2)
        self.assertEqual(pages, [1])
        self.assertEqual(examples, ['这里讨论 MAC-PHY 接口和 MAC-PHY 架构。'])

    def test_import_libraries_accepts_native_schema_and_rejects_invalid_format(self):
        native = {
            'libraries': [{
                'name': '硬件词典',
                'rules': [
                    {'source': 'MAC-PHY', 'action': 'replace', 'target': '麦克物理层', 'note': '接口'},
                    {'source': 'CPU', 'action': 'keep'},
                    {'source': 'BAD', 'action': 'unknown', 'target': '忽略'},
                ],
            }],
        }
        imported = import_libraries_payload(native)
        rules = {r.source: r for r in imported[0].rules}
        self.assertEqual(set(rules), {'MAC-PHY', 'CPU'})
        self.assertEqual((rules['MAC-PHY'].action, rules['MAC-PHY'].target), ('replace', '麦克物理层'))
        self.assertEqual((rules['CPU'].action, rules['CPU'].enabled), ('keep', True))

        with self.assertRaises(ValueError):
            import_libraries_payload({'name': '无效', 'entries': [{'source': '10ms', 'mode': 'replace', 'reading': '十毫秒'}]})


class ModelDiffAndSessionTests(unittest.TestCase):
    def test_diff_segment_and_inline_runs_and_undo_redo(self):
        doc = ScriptDocument({
            1: 'MAC-PHY 的时延低于 10ms。●主控采用 CPU。',
            2: '下一页再次出现 MAC-PHY 接口。',
        }, mark='●')
        session = StudioSession(doc)
        seg0 = doc.slide(1).segments[0].text
        s1 = EditSuggestion(page=1, seg_index=0, start=seg0.index('MAC-PHY'), end=seg0.index('MAC-PHY') + 7,
                            original='MAC-PHY', replacement='麦克物理层', reason='易误读')
        s2 = EditSuggestion(page=1, seg_index=0, start=seg0.index('10ms'), end=seg0.index('10ms') + 4,
                            original='10ms', replacement='十毫秒', reason='单位口语化')
        seg2 = doc.slide(2).segments[0].text
        s3 = EditSuggestion(page=2, seg_index=0, start=seg2.index('MAC-PHY'), end=seg2.index('MAC-PHY') + 7,
                            original='MAC-PHY', replacement='麦克物理层', reason='易误读')
        session.merge_page_suggestions(1, [s1, s2], source='ai')
        session.merge_page_suggestions(2, [s3], source='ai')

        # 全稿同类联动采用
        changed = session.apply_status_to_similar(s1.id, 'accepted')
        self.assertEqual(changed, 2)
        self.assertEqual(session.pages[1].suggestions[0].status, 'accepted')
        self.assertEqual(session.pages[2].suggestions[0].status, 'accepted')
        self.assertEqual(session.pages[1].suggestions[1].status, 'pending')

        # 仅采用 s1 时，committed 文本不含 pending 的 s2，preview 含 s2
        self.assertEqual(
            render_segment_text(doc.slide(1).segments[0].text, session.pages[1].suggestions_for_segment(0), include_pending=False),
            '麦克物理层 的时延低于 10ms。',
        )
        self.assertEqual(
            render_segment_text(doc.slide(1).segments[0].text, session.pages[1].suggestions_for_segment(0), include_pending=True),
            '麦克物理层 的时延低于 十毫秒。',
        )

        # 行内渲染分段完整覆盖原文
        runs = build_inline_runs(doc.slide(1).segments[0].text, session.pages[1].suggestions_for_segment(0))
        self.assertEqual(''.join(r.original for r in runs), doc.slide(1).segments[0].text)

        # 撤销与重做
        self.assertTrue(session.undo())
        self.assertEqual(session.pages[1].suggestions[0].status, 'pending')
        self.assertTrue(session.redo())
        self.assertEqual(session.pages[1].suggestions[0].status, 'accepted')

        # 手工编辑与草稿恢复
        self.assertTrue(session.set_manual_segment(1, 1, '主控由处理器完成。'))
        draft = session.to_draft_dict()
        restored = StudioSession(doc)
        self.assertTrue(restored.restore_from_draft(draft))
        self.assertEqual(restored.page_final_text(1), '麦克物理层 的时延低于 10ms。●主控由处理器完成。')
        self.assertEqual(restored.build_applied_notes(), {
            1: '麦克物理层 的时延低于 10ms。●主控由处理器完成。',
            2: '下一页再次出现 麦克物理层 接口。',
        })

    def test_heavy_rewrite_collapses_into_single_readable_suggestion(self):
        orig = '本方案旨在实现高效率的数据传输并降低整体系统功耗。'
        rev = '这套做法能让传数据更快，同时也更省电。'
        sugs = diff_segment_to_suggestions(1, 0, orig, rev, reason='口语化')
        self.assertEqual(len(sugs), 1)
        self.assertEqual(sugs[0].category, 'rewrite')
        self.assertEqual(sugs[0].replacement, rev)

    def test_word_reading_apply_single_deck_keep_and_audition_snippet(self):
        doc = ScriptDocument({
            1: '这块屏幕采用 OLED 面板，带来更高对比度。●App 端同步开启深色模式。',
            2: '新一代 OLED 面板功耗更低。',
        }, mark='●')
        session = StudioSession(doc)
        seg0 = doc.slide(1).segments[0].text
        start = seg0.index('OLED')
        end = start + 4

        # 语境试听片段仅截取所在子句并代回新读法
        snippet = build_audition_snippet(seg0, 'OLED', '欧莱德', start=start, end=end)
        self.assertIn('欧莱德', snippet)
        self.assertIn('面板', snippet)

        # 单处替换仅影响第 1 页该处，且支持撤销
        self.assertTrue(session.apply_word_reading_single(1, 0, start, end, 'O L E D', reason='逐字母'))
        self.assertIn('O L E D', session.page_final_text(1))
        self.assertIn('OLED', session.page_final_text(2))
        self.assertTrue(session.undo())
        self.assertIn('OLED', session.page_final_text(1))

        # 全稿套用：同步替换两页并写入本文稿规则，一次撤销全部回退
        pages, hits = session.apply_word_reading_to_deck('OLED', '欧莱德', note='有机发光二极管', reason='行业音译')
        self.assertEqual((pages, hits), (2, 2))
        self.assertEqual(len(session.deck_rules), 1)
        self.assertEqual(session.deck_rules[0].target, '欧莱德')
        self.assertIn('欧莱德', session.page_final_text(1))
        self.assertIn('欧莱德', session.page_final_text(2))

        # 切换为全稿保持原文：转为 keep 规则并忽略已有改写建议
        pages_k, hits_k = session.apply_word_reading_to_deck('OLED', 'OLED', keep_original=True)
        self.assertEqual((pages_k, hits_k), (2, 2))
        self.assertEqual(session.deck_rules[0].action, 'keep')
        self.assertIn('OLED', session.page_final_text(1))
        self.assertIn('OLED', session.page_final_text(2))

        self.assertTrue(session.undo())
        self.assertEqual(session.deck_rules[0].action, 'replace')
        self.assertIn('欧莱德', session.page_final_text(1))


class PipelineAndExchangeTests(unittest.TestCase):
    def test_invalid_occurrence_cannot_modify_another_match(self):
        doc = ScriptDocument({1: 'PHY 与 PHY'}, mark='●')
        raw = json.dumps({'edits': [
            {'seg_id': 'P1-S1', 'original': 'PHY', 'replacement': '物理层', 'occurrence': 3},
        ]})
        with self.assertRaises(ResponseParseError):
            parse_patch_response(raw, doc, [1], resolve_lexicon([], []))

    def test_plain_external_response_preserves_locked_terms(self):
        doc = ScriptDocument({1: 'CPU 和 CPU 的周期均为 10ms。'}, mark='●')
        resolved = resolve_lexicon([], [LexiconRule(source='CPU', action='keep')])
        imported = parse_external_result('=== 第 1 页 ===\nCPU 和新处理器的周期均为十毫秒。', doc, resolved)
        self.assertEqual(imported.guarded_terms, ['CPU'])
        session = StudioSession(doc)
        session.merge_page_suggestions(1, imported.by_page[1])
        result = session.page_final_text(1, include_pending=True)
        self.assertEqual(result.count('CPU'), 2)
        self.assertIn('十毫秒', result)

    def test_reprocessing_keeps_review_decisions(self):
        doc = ScriptDocument({1: '延迟 10ms。'}, mark='●')
        session = StudioSession(doc)
        accepted = EditSuggestion(page=1, seg_index=0, start=3, end=7, original='10ms',
                                  replacement='十毫秒', status='accepted')
        session.merge_page_suggestions(1, [accepted])
        regenerated = EditSuggestion(page=1, seg_index=0, start=3, end=7, original='10ms',
                                     replacement='十毫秒钟')
        session.merge_page_suggestions(1, [regenerated])
        self.assertEqual(session.pages[1].suggestions, [accepted])
        self.assertEqual(session.page_final_text(1), '延迟 十毫秒。')

    def test_extract_json_handles_fences_and_trailing_comma(self):
        raw = '好的，以下是结果：\n```json\n{"edits": [{"seg_id": "P1-S1", "original": "10ms", "replacement": "十毫秒",},]}\n```'
        parsed = extract_json_object(raw)
        self.assertEqual(parsed['edits'][0]['replacement'], '十毫秒')
        with self.assertRaises(ResponseParseError):
            extract_json_object('完全不是 JSON')

    def test_patch_and_rewrite_parsers_enforce_explicit_keep_guard(self):
        doc = ScriptDocument({1: '主控 CPU 处理 10ms 周期信号。'}, mark='●')
        resolved = resolve_lexicon([], [LexiconRule(source='CPU', action='keep')])
        patch_raw = json.dumps({
            'edits': [
                {'seg_id': 'P1-S1', 'original': 'CPU', 'replacement': 'C P U', 'reason': '字母读法'},
                {'seg_id': 'P1-S1', 'original': '10ms', 'replacement': '十毫秒', 'reason': '单位口语化'},
            ],
        }, ensure_ascii=False)
        outcome = parse_patch_response(patch_raw, doc, [1], resolved)
        self.assertEqual(outcome.guarded_terms, ['CPU'])
        self.assertEqual(len(outcome.by_page[1]), 1)
        self.assertEqual(outcome.by_page[1][0].original, '10ms')

        rewrite_raw = json.dumps({
            'segments': [
                {'seg_id': 'P1-S1', 'text': '主控 CPU 处理十毫秒周期信号。', 'reason': '口语顺稿'},
            ],
        }, ensure_ascii=False)
        rw_outcome = parse_rewrite_response(rewrite_raw, doc, [1], resolved)
        self.assertEqual(rw_outcome.guarded_terms, [])
        self.assertTrue(any('十毫秒' in s.replacement for s in rw_outcome.by_page[1]))

    def test_word_reading_suggestions_caching_and_bypass(self):
        calls = []

        def fake_chat(*, messages, **kwargs):
            calls.append(messages)
            return json.dumps({
                'meaning': '有机发光二极管显示技术',
                'options': [
                    {'text': 'O L E D', 'style': '逐字母读', 'note': '清晰标准，不易听混', 'keep_original': False},
                    {'text': '欧莱德', 'style': '行业音译', 'note': '数码评测常见读法', 'keep_original': False},
                    {'text': 'O L E D', 'style': '重复项', 'note': '应去重', 'keep_original': False},
                    {'text': 'OLED', 'style': '保持原样', 'note': '交由语音引擎直读', 'keep_original': True},
                ],
            }, ensure_ascii=False)

        with tempfile.TemporaryDirectory() as tmp:
            cache = StudioCache('deck-reading', root=Path(tmp))
            cfg = {'base_url': 'http://localhost', 'api_key': '', 'model': 'mock-model', 'timeout': 30}
            res1 = suggest_word_readings(
                'OLED',
                context='这块屏幕采用 OLED 面板。',
                llm_config=cfg,
                cache=cache,
                chat_fn=fake_chat,
            )
            self.assertFalse(res1.from_cache)
            self.assertEqual(res1.word, 'OLED')
            self.assertEqual(res1.meaning, '有机发光二极管显示技术')
            self.assertEqual([o.text for o in res1.options], ['O L E D', '欧莱德', 'OLED'])
            self.assertTrue(res1.options[-1].keep_original)

            # 第二次相同语境命中缓存
            res2 = suggest_word_readings(
                'OLED',
                context='这块屏幕采用 OLED 面板。',
                llm_config=cfg,
                cache=cache,
                chat_fn=fake_chat,
            )
            self.assertTrue(res2.from_cache)
            self.assertEqual(len(calls), 1)

            # bypass_cache=True 强制重新请求
            res3 = suggest_word_readings(
                'OLED',
                context='这块屏幕采用 OLED 面板。',
                llm_config=cfg,
                cache=cache,
                bypass_cache=True,
                chat_fn=fake_chat,
            )
            self.assertFalse(res3.from_cache)
            self.assertEqual(len(calls), 2)

    def test_word_reading_prompt_prioritizes_pronunciation_and_preserves_case_cues(self):
        msgs = build_word_readings_messages('SQL', context='后端通过 SQL 查询数据。')
        system = msgs[0]['content']
        self.assertIn('拼读近似', system)
        self.assertIn('同音字', system)
        self.assertIn('不要把缩写展开成冗长的中文书面全称', system)
        for leaked in ('OLED', 'O L E D', '欧莱德', '艾普', '不要把 App'):
            self.assertNotIn(leaked, system)

        # 大小写对双语 TTS 发音有实质区别（如 app 拼读 vs App 保持原样），不应被 casefold 误合并
        raw = json.dumps({
            'meaning': '手机应用简称，常见读作“A-P-P”或英文连读“app”',
            'options': [
                {'text': 'app', 'style': '拼读近似', 'note': '小写引导双语引擎按单词连读', 'keep_original': False},
                {'text': 'A P P', 'style': '逐字母读', 'note': '国内口播常见逐字母读法', 'keep_original': False},
                {'text': 'A P P', 'style': '重复项', 'note': '精确重复项应去重', 'keep_original': False},
                {'text': 'App', 'style': '保持原样', 'note': '由当前语音引擎直读', 'keep_original': True},
            ],
        }, ensure_ascii=False)
        parsed = parse_word_readings_response(raw, 'App')
        self.assertEqual([o.text for o in parsed.options], ['app', 'A P P', 'App'])
        self.assertFalse(parsed.options[0].keep_original)
        self.assertTrue(parsed.options[-1].keep_original)

    def test_pipeline_caches_batches(self):
        doc = ScriptDocument({
            1: '本节介绍 MAC-PHY 与 10ms 调度。',
            2: '下一节讲解 5G 与 QoS 策略。',
        }, mark='●')
        resolved = resolve_lexicon([], [])
        calls = []

        def fake_chat(*, messages, **kwargs):
            calls.append(messages)
            return json.dumps({
                'edits': [
                    {'seg_id': 'P1-S1', 'original': '10ms', 'replacement': '十毫秒', 'reason': '单位口语化'},
                ],
            }, ensure_ascii=False)

        with tempfile.TemporaryDirectory() as tmp:
            cache = StudioCache('deck-a', root=Path(tmp))
            cfg = {'base_url': 'http://localhost', 'api_key': '', 'model': 'mock-model', 'timeout': 30}
            scenario = find_scenario('pronunciation')
            received = {}
            summary = optimize_pages(
                doc, [1], scenario, resolved, llm_config=cfg, cache=cache, chat_fn=fake_chat,
                on_page_ready=lambda p, sugs, cached, guarded: received.setdefault(p, (sugs, cached)),
            )
            self.assertEqual(summary['succeeded'], 1)
            self.assertEqual(summary['cached_pages'], 0)
            self.assertEqual(len(received[1][0]), 1)

            # 第二次相同条件运行命中缓存，不再调用模型
            calls_before = len(calls)
            summary2 = optimize_pages(
                doc, [1], scenario, resolved, llm_config=cfg, cache=cache, chat_fn=fake_chat,
            )
            self.assertEqual(summary2['cached_pages'], 1)
            self.assertEqual(len(calls), calls_before)

    def test_external_exchange_uses_same_prompts_and_parses_all_formats(self):
        doc = ScriptDocument({1: '延迟 10ms，核心为 CPU。'}, mark='●')
        resolved = resolve_lexicon([], [LexiconRule(source='CPU', action='keep')])
        scenario = BUILTIN_SCENARIOS[0]

        packet = export_task_markdown(doc, [1], scenario, resolved)
        messages = build_batch_messages(doc, [1], scenario, resolved)
        self.assertIn(messages[0]['content'], packet)
        self.assertIn(messages[1]['content'], packet)

        imported = parse_external_result(
            '```json\n{"edits": [{"seg_id": "P1-S1", "original": "10ms", "replacement": "十毫秒", "reason": "口语"}]}\n```',
            doc, resolved,
        )
        self.assertEqual(imported.by_page[1][0].replacement, '十毫秒')

        imported_plain = parse_external_result('=== 第 1 页 ===\n延迟十毫秒，核心为 CPU。', doc, resolved)
        self.assertTrue(imported_plain.by_page[1])


class StudioChatStreamTests(unittest.TestCase):
    def _sse(self, *frames: dict | str) -> bytes:
        lines: list[str] = []
        for frame in frames:
            payload = frame if isinstance(frame, str) else json.dumps(frame, ensure_ascii=False)
            lines.append(f'data: {payload}\n\n')
        return ''.join(lines).encode('utf-8')

    def test_multi_vendor_reasoning_fields_and_deduplication(self):
        # 1) reasoning 字段 + 网关同时回填 reasoning_content 时不重复拼接
        events: list[tuple[str, str]] = []
        stream = StudioChatStream(on_update=lambda k, t: events.append((k, t)))
        raw = self._sse(
            {'choices': []},  # Azure / OpenRouter 常见空 choices 帧，应静默跳过
            {'choices': [{'delta': {'reasoning_content': '第一步分析', 'reasoning': '第一步分析'}}]},
            {'choices': [{'delta': {'reasoning': '，第二步核对。'}}]},
            {'choices': [{'delta': {'content': '{"edits": []}'}, 'finish_reason': 'stop'}]},
            '[DONE]',
        )
        stream.feed(raw)
        body = stream.finish('')
        self.assertEqual(body, '{"edits": []}')
        self.assertEqual(''.join(t for k, t in events if k == 'reasoning'), '第一步分析，第二步核对。')
        self.assertEqual(''.join(t for k, t in events if k == 'content'), '{"edits": []}')

    def test_reasoning_details_structured_and_content_blocks_with_thought_flag(self):
        events: list[tuple[str, str]] = []
        stream = StudioChatStream(on_update=lambda k, t: events.append((k, t)))
        raw = self._sse(
            {
                'choices': [{
                    'delta': {
                        'reasoning_details': [
                            {'type': 'reasoning.encrypted', 'data': 'opaque-base64'},
                            {'type': 'reasoning.summary', 'summary': [{'type': 'summary_text', 'text': '先检查读音。'}]},
                        ],
                    },
                }],
            },
            {
                'choices': [{
                    'delta': {
                        'content': [
                            {'type': 'text', 'text': '再核对术语。', 'thought': True},
                            {'type': 'text', 'text': '{"edits": []}'},
                        ],
                    },
                    'finish_reason': 'stop',
                }],
            },
            '[DONE]',
        )
        stream.feed(raw)
        body = stream.finish('')
        self.assertEqual(body, '{"edits": []}')
        self.assertEqual(''.join(t for k, t in events if k == 'reasoning'), '先检查读音。再核对术语。')
        self.assertNotIn('opaque-base64', ''.join(stream.reasoning))

    def test_inline_thinking_tags_split_across_arbitrary_chunks(self):
        events: list[tuple[str, str]] = []
        stream = StudioChatStream(on_update=lambda k, t: events.append((k, t)))
        chunks = [
            '\n<thin',
            'king>排查 10ms ',
            '读法</thin',
            'king>\n{"edits": [{"seg_id": "P1-S1"}]}',
        ]
        frames = [
            {'choices': [{'delta': {'content': c}}]} for c in chunks
        ] + [
            {'choices': [{'delta': {}, 'finish_reason': 'stop'}]},
            '[DONE]',
        ]
        for frame in frames:
            stream.feed(self._sse(frame))
        body = stream.finish('')
        self.assertEqual(body, '{"edits": [{"seg_id": "P1-S1"}]}')
        self.assertEqual(''.join(t for k, t in events if k == 'reasoning'), '排查 10ms 读法')

    def test_non_streaming_json_extracts_thinking_and_body(self):
        events: list[tuple[str, str]] = []
        stream = StudioChatStream(on_update=lambda k, t: events.append((k, t)))
        resp = json.dumps({
            'choices': [{
                'message': {
                    'thinking': '逐段核对完成。',
                    'content': '{"edits": []}',
                },
                'finish_reason': 'stop',
            }],
        }, ensure_ascii=False)
        stream.feed(resp.encode('utf-8'))
        body = stream.finish(resp)
        self.assertEqual(body, '{"edits": []}')
        self.assertEqual(''.join(t for k, t in events if k == 'reasoning'), '逐段核对完成。')

    def test_studio_cache_preserves_worker_entries_when_saving_draft(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ui_cache = StudioCache('shared-deck', root=root)
            worker_cache = StudioCache('shared-deck', root=root)

            worker_cache.put_batch('batch-1', {'by_page': {'1': []}})
            worker_cache.put_readings('read-1', {'word': 'OLED', 'options': []})
            ui_cache.put_draft({'current_page': 2})

            fresh = StudioCache('shared-deck', root=root)
            self.assertEqual(fresh.get_batch('batch-1'), {'by_page': {'1': []}})
            self.assertEqual(fresh.get_readings('read-1'), {'word': 'OLED', 'options': []})
            self.assertEqual(fresh.get_draft(), {'current_page': 2})


class MultiProtocolLLMTests(unittest.TestCase):
    def test_endpoint_and_models_url_resolution_across_protocols(self):
        # OpenAI Chat & Responses + 本地 Ollama 省略 /v1 自动补全 + # 禁用自动补全
        self.assertEqual(
            resolve_endpoint_url(PROTOCOL_OPENAI_CHAT, 'https://api.openai.com/v1'),
            'https://api.openai.com/v1/chat/completions',
        )
        self.assertEqual(
            resolve_endpoint_url(PROTOCOL_OPENAI_CHAT, 'http://localhost:11434'),
            'http://localhost:11434/v1/chat/completions',
        )
        self.assertEqual(
            resolve_models_url(PROTOCOL_OPENAI_CHAT, 'http://localhost:11434'),
            'http://localhost:11434/v1/models',
        )
        self.assertEqual(
            resolve_endpoint_url(PROTOCOL_OPENAI_CHAT, 'https://proxy.example.com/custom#'),
            'https://proxy.example.com/custom',
        )
        self.assertEqual(
            resolve_endpoint_url(PROTOCOL_OPENAI_RESPONSES, 'https://api.openai.com/v1'),
            'https://api.openai.com/v1/responses',
        )
        self.assertEqual(
            resolve_endpoint_url(PROTOCOL_OPENAI_RESPONSES, 'https://api.openai.com/v1/chat/completions'),
            'https://api.openai.com/v1/responses',
        )
        self.assertEqual(
            resolve_models_url(PROTOCOL_OPENAI_RESPONSES, 'https://api.openai.com/v1/responses'),
            'https://api.openai.com/v1/models',
        )

        # Anthropic 官方与兼容端点（自动补 /v1/messages 或 /messages）
        self.assertEqual(
            resolve_endpoint_url(PROTOCOL_ANTHROPIC, 'https://api.anthropic.com'),
            'https://api.anthropic.com/v1/messages',
        )
        self.assertEqual(
            resolve_endpoint_url(PROTOCOL_ANTHROPIC, 'https://api.anthropic.com/v1'),
            'https://api.anthropic.com/v1/messages',
        )
        self.assertEqual(
            resolve_endpoint_url(PROTOCOL_ANTHROPIC, 'https://api.deepseek.com/anthropic'),
            'https://api.deepseek.com/anthropic/v1/messages',
        )
        self.assertEqual(
            resolve_models_url(PROTOCOL_ANTHROPIC, 'https://api.anthropic.com/v1/messages'),
            'https://api.anthropic.com/v1/models',
        )

        # Gemini 原生协议（兼容去掉 /openai 与 models/ 前缀）
        self.assertEqual(
            resolve_endpoint_url(
                PROTOCOL_GEMINI,
                'https://generativelanguage.googleapis.com/v1beta/openai',
                model='models/gemini-2.5-flash',
            ),
            'https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:streamGenerateContent?alt=sse',
        )
        self.assertEqual(
            resolve_models_url(PROTOCOL_GEMINI, 'https://generativelanguage.googleapis.com'),
            'https://generativelanguage.googleapis.com/v1beta/models?pageSize=200',
        )

    def test_build_chat_request_headers_and_payload_for_all_protocols(self):
        msgs = [
            {'role': 'system', 'content': '你是审校助手。'},
            {'role': 'user', 'content': '请审校讲稿。'},
        ]

        # OpenAI Responses
        url, headers, payload = build_chat_request(
            protocol=PROTOCOL_OPENAI_RESPONSES,
            base_url='https://api.openai.com/v1',
            api_key='sk-resp',
            model='gpt-5-mini',
            messages=msgs,
            reasoning_effort='medium',
            max_tokens=4096,
            extra_headers={'X-Custom': 'yes'},
        )
        self.assertTrue(url.endswith('/v1/responses'))
        self.assertEqual(headers['Authorization'], 'Bearer sk-resp')
        self.assertEqual(headers['X-Custom'], 'yes')
        self.assertEqual(payload['instructions'], '你是审校助手。')
        self.assertEqual(payload['input'], [{'role': 'user', 'content': '请审校讲稿。'}])
        self.assertEqual(payload['reasoning'], {'effort': 'medium', 'summary': 'auto'})
        self.assertEqual(payload['max_output_tokens'], 4096)

        # Anthropic Messages（启用思考时自动确保 max_tokens > budget_tokens 且跳过 temperature）
        url, headers, payload = build_chat_request(
            protocol=PROTOCOL_ANTHROPIC,
            base_url='https://api.anthropic.com/v1',
            api_key='sk-ant-1',
            model='claude-sonnet-4-5',
            messages=msgs,
            reasoning_effort='high',
            temperature=0.3,
        )
        self.assertTrue(url.endswith('/v1/messages'))
        self.assertEqual(headers['x-api-key'], 'sk-ant-1')
        self.assertEqual(headers['anthropic-version'], '2023-06-01')
        self.assertEqual(payload['system'], '你是审校助手。')
        self.assertEqual(payload['thinking'], {'type': 'enabled', 'budget_tokens': 12288})
        self.assertGreater(payload['max_tokens'], 12288)
        self.assertNotIn('temperature', payload)

        # Google Gemini 原生（思考预算 + x-goog-api-key）
        url, headers, payload = build_chat_request(
            protocol=PROTOCOL_GEMINI,
            base_url='https://generativelanguage.googleapis.com/v1beta',
            api_key='AIza-test',
            model='gemini-2.5-flash',
            messages=msgs,
            reasoning_effort='low',
            temperature=0.4,
            max_tokens=2048,
        )
        self.assertIn('/models/gemini-2.5-flash:streamGenerateContent?alt=sse', url)
        self.assertEqual(headers['x-goog-api-key'], 'AIza-test')
        self.assertEqual(payload['systemInstruction'], {'parts': [{'text': '你是审校助手。'}]})
        self.assertEqual(
            payload['generationConfig']['thinkingConfig'],
            {'includeThoughts': True, 'thinkingBudget': 1024},
        )
        self.assertEqual(payload['generationConfig']['temperature'], 0.4)
        self.assertEqual(payload['generationConfig']['maxOutputTokens'], 2048)

        # auto 默认档位不附加推理字段，保证最大兼容性
        _, _, chat_payload = build_chat_request(
            protocol=PROTOCOL_OPENAI_CHAT,
            base_url='https://api.deepseek.com/v1',
            api_key='sk-ds',
            model='deepseek-chat',
            messages=msgs,
            reasoning_effort='auto',
        )
        self.assertNotIn('reasoning_effort', chat_payload)

    def test_responses_stream_sse_and_non_streaming_fallback(self):
        events: list[tuple[str, str]] = []
        stream = StudioResponsesStream(on_update=lambda k, t: events.append((k, t)))
        sse = (
            'event: response.reasoning_summary_text.delta\n'
            'data: {"type":"response.reasoning_summary_text.delta","delta":"先排查术语。"}\n\n'
            'event: response.output_text.delta\n'
            'data: {"type":"response.output_text.delta","delta":"{\\"edits\\": "}\n\n'
            'event: response.output_text.delta\n'
            'data: {"type":"response.output_text.delta","delta":"[]}"}\n\n'
            'event: response.completed\n'
            'data: {"type":"response.completed","response":{"status":"completed","output":[{"type":"message","content":[{"type":"output_text","text":"{\\"edits\\": []}"}]}]}}\n\n'
        ).encode()
        stream.feed(sse)
        body = stream.finish('')
        self.assertEqual(body, '{"edits": []}')
        self.assertEqual(''.join(t for k, t in events if k == 'reasoning'), '先排查术语。')

        # 截断状态应抛出长度超限错误
        inc = StudioResponsesStream()
        inc.feed(
            b'event: response.incomplete\n'
            b'data: {"type":"response.incomplete","response":{"status":"incomplete","incomplete_details":{"reason":"max_output_tokens"},"output":[{"type":"message","content":[{"type":"output_text","text":"partial"}]}]}}\n\n'
        )
        with self.assertRaises(StreamError):
            inc.finish('')

        # 非流式 JSON 兜底
        non_stream = StudioResponsesStream()
        raw_json = json.dumps({
            'status': 'completed',
            'output': [
                {'type': 'reasoning', 'summary': [{'type': 'summary_text', 'text': '已核对'}]},
                {'type': 'message', 'content': [{'type': 'output_text', 'text': '就绪'}]},
            ],
        }, ensure_ascii=False)
        non_stream.feed(raw_json.encode('utf-8'))
        self.assertEqual(non_stream.finish(raw_json), '就绪')
        self.assertEqual(''.join(non_stream.reasoning), '已核对')

    def test_anthropic_stream_sse_and_non_streaming(self):
        events: list[tuple[str, str]] = []
        stream = StudioAnthropicStream(on_update=lambda k, t: events.append((k, t)))
        sse = (
            'event: message_start\n'
            'data: {"type":"message_start","message":{"id":"msg_1"}}\n\n'
            'event: ping\n'
            'data: {"type":"ping"}\n\n'
            'event: content_block_delta\n'
            'data: {"type":"content_block_delta","delta":{"type":"thinking_delta","thinking":"检查标点。"}}\n\n'
            'event: content_block_delta\n'
            'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"就绪"}}\n\n'
            'event: message_delta\n'
            'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"}}\n\n'
            'event: message_stop\n'
            'data: {"type":"message_stop"}\n\n'
        ).encode()
        stream.feed(sse)
        self.assertEqual(stream.finish(''), '就绪')
        self.assertEqual(''.join(t for k, t in events if k == 'reasoning'), '检查标点。')

        # 非流式 JSON 兜底
        non_stream = StudioAnthropicStream()
        raw = json.dumps({
            'content': [
                {'type': 'thinking', 'thinking': '思路'},
                {'type': 'text', 'text': '{"edits": []}'},
            ],
            'stop_reason': 'end_turn',
        }, ensure_ascii=False)
        non_stream.feed(raw.encode('utf-8'))
        self.assertEqual(non_stream.finish(raw), '{"edits": []}')
        self.assertEqual(''.join(non_stream.reasoning), '思路')

    def test_gemini_stream_sse_and_json_array(self):
        events: list[tuple[str, str]] = []
        stream = StudioGeminiStream(on_update=lambda k, t: events.append((k, t)))
        sse = (
            'data: {"candidates":[{"content":{"parts":[{"text":"思考中…","thought":true}]}}]}\n\n'
            'data: {"candidates":[{"content":{"parts":[{"text":"就绪"}]},"finishReason":"STOP"}]}\n\n'
        ).encode()
        stream.feed(sse)
        self.assertEqual(stream.finish(''), '就绪')
        self.assertEqual(''.join(t for k, t in events if k == 'reasoning'), '思考中…')

        # 非 SSE JSON 数组兜底
        arr_stream = StudioGeminiStream()
        raw_arr = json.dumps([
            {'candidates': [{'content': {'parts': [{'text': '步骤1', 'thought': True}]}}]},
            {'candidates': [{'content': {'parts': [{'text': '完成'}]}, 'finishReason': 'STOP'}]},
        ], ensure_ascii=False)
        arr_stream.feed(raw_arr.encode('utf-8'))
        self.assertEqual(arr_stream.finish(raw_arr), '完成')
        self.assertEqual(''.join(arr_stream.reasoning), '步骤1')

    def test_parse_models_payload_and_extra_headers_and_profile_settings(self):
        self.assertEqual(
            parse_models_payload(PROTOCOL_OPENAI_CHAT, {'data': [{'id': 'gpt-5'}, {'id': 'gpt-4o'}]}),
            ['gpt-4o', 'gpt-5'],
        )
        self.assertEqual(
            parse_models_payload(
                PROTOCOL_GEMINI,
                {
                    'models': [
                        {'name': 'models/gemini-2.5-flash', 'supportedGenerationMethods': ['generateContent']},
                        {'name': 'models/text-embedding-004', 'supportedGenerationMethods': ['embedContent']},
                    ],
                },
            ),
            ['gemini-2.5-flash'],
        )

        headers, invalid = parse_extra_headers('X-Title: PPT\n# 注释\nBadLine\nHTTP-Referer: https://a.com')
        self.assertEqual(headers, {'X-Title': 'PPT', 'HTTP-Referer': 'https://a.com'})
        self.assertEqual(invalid, ['BadLine'])
        self.assertIn('X-Title: PPT', format_extra_headers(headers))

        # 未存档案时返回默认空白档案，保存多档案后独立持久化
        settings = AppSettings()
        profiles, active_id = load_profiles_from_settings(settings)
        self.assertEqual(len(profiles), 1)
        self.assertEqual(profiles[0].id, 'default')
        self.assertEqual(profiles[0].name, '默认接口')
        self.assertEqual(profiles[0].model, '')
        self.assertEqual(active_id, 'default')

        deepseek = LLMProfile(
            id='p-deepseek',
            name='DeepSeek',
            base_url='https://api.deepseek.com/v1',
            model='deepseek-chat',
        )
        claude = LLMProfile(
            id='p-claude',
            name='Claude 主力',
            protocol=PROTOCOL_ANTHROPIC,
            base_url='https://api.anthropic.com/v1',
            api_key='sk-ant-demo',
            model='claude-sonnet-4-5',
            reasoning_effort='low',
        )
        save_profiles_to_settings(settings, [deepseek, claude], 'p-claude')
        loaded, loaded_active = load_profiles_from_settings(settings)
        self.assertEqual(len(loaded), 2)
        self.assertEqual(loaded[0].name, 'DeepSeek')
        self.assertEqual(loaded_active, 'p-claude')
        self.assertEqual(loaded[1].protocol, PROTOCOL_ANTHROPIC)
        self.assertEqual(loaded[1].reasoning_effort, 'low')

    def test_provider_presets_cover_frontier_models_with_single_local_preset(self):
        preset_map = {preset.id: preset for preset in PROVIDER_PRESETS}
        self.assertEqual(len(preset_map), len(PROVIDER_PRESETS))

        # 仅保留一个本地预设
        local_presets = [preset for preset in PROVIDER_PRESETS if preset.category == 'local']
        self.assertEqual([preset.id for preset in local_presets], ['ollama'])
        self.assertFalse(local_presets[0].requires_key)

        # 覆盖自定义、国际、国内与聚合网关
        self.assertEqual(
            {preset.category for preset in PROVIDER_PRESETS},
            {'custom', 'global', 'china', 'gateway', 'local'},
        )
        for preset in PROVIDER_PRESETS:
            self.assertIn(preset.protocol, VALID_PROTOCOLS)
            if preset.category in ('global', 'china', 'gateway'):
                self.assertTrue(preset.base_url.startswith('https://'), preset.id)
                self.assertTrue(preset.default_model, preset.id)
                self.assertTrue(preset.requires_key, preset.id)

        # 关键服务商默认指向前沿旗舰模型
        self.assertEqual(preset_map['openai'].default_model, 'gpt-6.2-astra')
        self.assertEqual(preset_map['anthropic'].default_model, 'claude-opus-5-5')
        self.assertEqual(preset_map['gemini'].default_model, 'gemini-4-carbon')
        self.assertEqual(preset_map['xai'].default_model, 'grok-4.7')
        self.assertEqual(preset_map['deepseek'].default_model, 'deepseek-v4-pro')
        self.assertEqual(preset_map['qwen'].default_model, 'qwen4-max')
        self.assertEqual(preset_map['zhipu'].default_model, 'glm-5.3')
        self.assertEqual(preset_map['moonshot'].default_model, 'kimi-k3.1-pro')
        self.assertEqual(preset_map['volcengine'].default_model, 'doubao-seed-2-1-pro-260915')
        self.assertEqual(preset_map['minimax'].default_model, 'MiniMax-M3')

    def test_transport_disables_http_redirects(self):
        from app.ai_studio import transport

        recorded: list[dict] = []

        class _FakeResponse:
            status_code = 200
            text = '{"ok": true}'

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def aiter_bytes(self):
                yield b'data: {"ok": true}\n\n'

        class _FakeClient:
            def __init__(self, **kwargs):
                recorded.append(kwargs)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def stream(self, *_args, **_kwargs):
                return _FakeResponse()

            async def get(self, *_args, **_kwargs):
                return _FakeResponse()

        with patch('httpx.AsyncClient', _FakeClient):
            res = transport.post_stream(
                'https://example.invalid/v1/chat/completions',
                headers={'Authorization': 'Bearer demo'},
                payload={'model': 'demo'},
                timeout=15,
                on_chunk=lambda _chunk: True,
                cancelled=lambda: False,
            )
            self.assertEqual(res.status_code, 200)
            res2 = transport.get_json(
                'https://example.invalid/v1/models',
                headers={'Authorization': 'Bearer demo'},
                timeout=15,
                cancelled=lambda: False,
            )
            self.assertEqual(res2.status_code, 200)

        self.assertEqual(len(recorded), 2)
        self.assertTrue(all(item.get('follow_redirects') is False for item in recorded))

    def test_optimize_pages_treats_post_cancel_errors_as_cancelled(self):
        doc = ScriptDocument({1: '测试讲稿第一页内容。'}, '●')
        scenario = find_scenario('pronunciation')
        resolved = resolve_lexicon([], [])
        llm_cfg = {'base_url': 'https://example.invalid/v1', 'api_key': 'demo', 'model': 'demo'}

        for exc in (ResponseParseError('partial json', raw_text='{'), RuntimeError('socket closed')):
            with self.subTest(exc=type(exc).__name__):
                cancelled_flag = {'value': False}
                errors: list[tuple[int, str, str]] = []

                def fake_call(*_args, **_kwargs):
                    cancelled_flag['value'] = True
                    raise exc

                summary = optimize_pages(
                    doc,
                    [1],
                    scenario,
                    resolved,
                    llm_config=llm_cfg,
                    chat_fn=fake_call,
                    on_page_error=lambda page, short, detail: errors.append((page, short, detail)),
                    cancelled=lambda: cancelled_flag['value'],
                )
                self.assertTrue(summary['cancelled'])
                self.assertEqual(summary['failed'], 0)
                self.assertEqual(errors, [])
