"""AI 讲稿审校工作台界面与端到端流程测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QFont, QMouseEvent, QTextCursor, QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton
from qfluentwidgets import PushButton, SplitPushButton, Theme, setTheme
from qt_test_case import QtTestCase

from app.ai_studio.cache import StudioCache
from app.ai_studio.lexicon import LexiconLibrary, LexiconRule, resolve_lexicon
from app.ai_studio.model import EditSuggestion, ReadingOption, WordReadingResult
from app.ai_studio.profiles import (
    PROTOCOL_ANTHROPIC,
    PROTOCOL_GEMINI,
    PROTOCOL_OPENAI_RESPONSES,
    LLMProfile,
    active_profile_from_settings,
    load_profiles_from_settings,
    save_profiles_to_settings,
)
from app.ai_studio.prompts import BUILTIN_SCENARIOS, StudioScenario
from app.ai_studio.script import ScriptDocument
from app.project.model import ProjectSession
from app.settings_store import AppSettings
from ui import theme
from ui.dialogs.ai_studio.canvas import WordSelectionContext
from ui.dialogs.ai_studio.dialog import AIStudioDialog
from ui.dialogs.ai_studio.exchange_dialog import ExternalExchangeDialog
from ui.dialogs.ai_studio.inspector import _ReadingOptionCard
from ui.dialogs.ai_studio.lexicon_dialog import LexiconManagerDialog
from ui.dialogs.ai_studio.llm_dialog import StudioLLMConfigDialog
from ui.dialogs.ai_studio.navigator import _tabular_font
from ui.dialogs.ai_studio.scenario_dialog import ScenarioManagerDialog
from ui.dialogs.ai_studio.widgets import (
    CompactCheckBox,
    GroupedListCard,
    InlineChipButton,
    RuleMappingView,
    StatusPill,
    SubtleChoiceGroup,
    cursor_selection_with_context,
    extract_clean_word,
    locate_selection_span,
)
from ui.pages.tools_page import ToolsInterface

SAMPLE_NOTES = {
    1: 'MAC-PHY 接口时延低于 10ms，OLED 显示平稳。●第二段再次提到 MAC-PHY 与 OLED 特性。',
    2: '  ',
    3: '5G 网络与 MAC-PHY 模块协同工作，提升 OLED 画面吞吐率。',
}


class AIStudioDialogTests(QtTestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.settings = AppSettings()
        save_profiles_to_settings(
            self.settings,
            [LLMProfile(id='default', name='默认接口', base_url='https://example.invalid/v1', model='demo-model')],
            'default',
        )
        self._cache_patch = patch('app.ai_studio.cache.cache_dir', return_value=Path(self.tmpdir.name))
        self._cache_patch.start()
        self.addCleanup(self._cache_patch.stop)

    def _make_dialog(self, *, cache_identity: str = 'deck-ui-test') -> AIStudioDialog:
        dlg = AIStudioDialog(SAMPLE_NOTES, '●', self.settings, cache_identity=cache_identity)
        self.addCleanup(self._dispose, dlg)
        return dlg

    def _dispose(self, widget):
        try:
            widget.close()
            widget.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        except RuntimeError:
            pass

    def test_workbench_navigation_offline_lexicon_review_and_undo_redo(self):
        self.settings.set('ai_studio_lexicons', [
            LexiconLibrary(
                name='通信词典',
                rules=[LexiconRule(source='MAC-PHY', action='replace', target='麦克物理层', note='物理层缩写')],
            ).to_dict(),
        ])
        dlg = self._make_dialog()
        dlg.show()
        self.qt.processEvents()

        # 空白第 2 页不可勾选，默认只勾选第 1、3 页
        self.assertEqual(dlg.session.checked_pages, {1, 3})
        self.assertEqual(dlg.session.current_page, 1)

        # 离线套用词典，零 API 生成 3 条跨页建议
        dlg._apply_lexicon_offline()
        self.qt.processEvents()
        self.assertEqual(dlg.session.total_pending(), 3)

        # 切换画布视图模式：行内 -> 双栏 -> 直接编辑 -> 行内
        dlg.canvas.set_view_mode('split')
        dlg.canvas.set_view_mode('edit')
        dlg.canvas.set_view_mode('inline')
        self.qt.processEvents()

        # 点击一条建议并执行全稿同类采用
        first_sug = dlg.session.pages[1].suggestions[0]
        dlg._on_suggestion_selected(first_sug.id)
        dlg._on_similar_status_requested(first_sug.id, 'accepted')
        self.qt.processEvents()

        self.assertEqual(dlg.session.total_pending(), 0)
        applied = dlg.session.build_applied_notes(include_pending=False)
        self.assertEqual(set(applied.keys()), {1, 3})
        self.assertIn('麦克物理层 接口时延低于 10ms', applied[1])
        self.assertIn('●第二段再次提到 麦克物理层 与 OLED 特性。', applied[1])
        self.assertIn('5G 网络与 麦克物理层 模块协同工作', applied[3])

        # 撤销 / 重做保持一致
        self.assertTrue(dlg.undo_btn.isEnabled())
        dlg._undo()
        self.assertEqual(dlg.session.total_pending(), 3)
        dlg._redo()
        self.assertEqual(dlg.session.total_pending(), 0)

        # 手工编辑某片段并保存
        dlg._on_manual_saved(1, 0, '手工改写第一段内容。')
        self.assertEqual(dlg.session.page_final_text(1), '手工改写第一段内容。●第二段再次提到 麦克物理层 与 OLED 特性。')

    def test_word_selection_helpers_and_canvas_selection_bar(self):
        self.assertEqual(extract_clean_word('  OLED  '), 'OLED')
        self.assertEqual(extract_clean_word('跨行\n文本'), '')
        self.assertEqual(extract_clean_word('a' * 45), '')

        seg = '第一处 OLED 亮度高，第二处 OLED 功耗低。'
        span1 = locate_selection_span(seg, 'OLED', '第一处 ', ' 亮度高')
        span2 = locate_selection_span(seg, 'OLED', '第二处 ', ' 功耗低')
        self.assertIsNotNone(span1)
        self.assertIsNotNone(span2)
        self.assertNotEqual(span1, span2)
        self.assertEqual(seg[span2[0]:span2[1]], 'OLED')
        self.assertEqual(span2[0], seg.rindex('OLED'))

        dlg = self._make_dialog(cache_identity='deck-selbar-test')
        dlg.show()
        self.qt.processEvents()
        self.assertTrue(dlg.canvas.selection_bar.isHidden())

        ctx = WordSelectionContext(
            word='OLED',
            page=1,
            seg_index=0,
            start=SAMPLE_NOTES[1].index('OLED'),
            end=SAMPLE_NOTES[1].index('OLED') + 4,
            seg_text=SAMPLE_NOTES[1].split('●')[0],
        )
        dlg.canvas._on_word_selection_changed(ctx)
        self.qt.processEvents()
        self.assertFalse(dlg.canvas.selection_bar.isHidden())
        self.assertIn('OLED', dlg.canvas.selection_label.text())

        captured: list[WordSelectionContext] = []
        dlg.canvas.word_lookup_requested.connect(captured.append)
        dlg.canvas.selection_lookup_btn.click()
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].word, 'OLED')

    def test_selection_offsets_with_supplementary_characters(self):
        plain = '🚀第一处 OLED，第二处 OLED。'
        doc = QTextDocument(plain)
        cursor = QTextCursor(doc)
        start = plain.rindex('OLED')
        offset = len(plain[:start].encode('utf-16-le')) // 2
        cursor.setPosition(offset)
        cursor.setPosition(offset + 4, QTextCursor.MoveMode.KeepAnchor)
        word, left, right = cursor_selection_with_context(cursor, plain)
        self.assertEqual(word, 'OLED')
        self.assertEqual(locate_selection_span(plain, word, left, right), (start, start + 4))

    def test_word_reading_lookup_stream_cache_and_apply_actions(self):
        dlg = self._make_dialog(cache_identity='deck-word-reading-ui')
        dlg.show()
        self.qt.processEvents()

        reading_reply = json.dumps({
            'meaning': '有机发光二极管显示面板',
            'options': [
                {'text': 'O L E D', 'style': '逐字母读', 'note': '清晰标准，不易听错', 'keep_original': False},
                {'text': '欧莱德', 'style': '行业音译', 'note': '数码介绍常见口语', 'keep_original': False},
                {'text': 'OLED', 'style': '保持原样', 'note': '由语音引擎直接处理', 'keep_original': True},
            ],
        }, ensure_ascii=False)
        calls = {'reading': 0}

        def fake_chat(
            *,
            base_url='',
            api_key='',
            model='',
            messages=None,
            timeout=120,
            on_update=None,
            cancelled=None,
            on_connected=None,
        ):
            calls['reading'] += 1
            if on_connected:
                on_connected()
            if on_update:
                on_update('reasoning', '分析 OLED 在屏幕语境下的常见读法。')
                on_update('content', reading_reply)
            return reading_reply

        seg0 = SAMPLE_NOTES[1].split('●')[0]
        ctx = WordSelectionContext(
            word='OLED',
            page=1,
            seg_index=0,
            start=seg0.index('OLED'),
            end=seg0.index('OLED') + 4,
            seg_text=seg0,
        )

        with patch('app.ai_studio.llm.chat', side_effect=fake_chat):
            dlg._on_canvas_word_lookup(ctx)
            self.assertIsNotNone(dlg._running_task)
            dlg._running_task.wait(5000)
            self.qt.processEvents()

            self.assertEqual(calls['reading'], 1)
            self.assertEqual(dlg.inspector.stack.currentIndex(), 2)
            self.assertIn('分析 OLED', dlg.inspector.think_text.toPlainText())

            cards = dlg.inspector.findChildren(_ReadingOptionCard)
            self.assertEqual(len(cards), 3)
            self.assertEqual([c.option.text for c in cards], ['O L E D', '欧莱德', 'OLED'])

            # 1) 仅改此处：仅替换第 1 页第 1 片段，不影响第 1 页第 2 片段与第 3 页
            dlg._on_reading_apply_single(ctx, cards[0].option)
            self.qt.processEvents()
            self.assertIn('O L E D 显示平稳', dlg.session.page_final_text(1))
            self.assertIn('第二段再次提到 MAC-PHY 与 OLED 特性', dlg.session.page_final_text(1))
            self.assertIn('提升 OLED 画面吞吐率', dlg.session.page_final_text(3))

            # 2) 全稿套用：全稿 3 处均替换为“欧莱德”，并自动写入本文稿规则
            dlg._on_reading_apply_deck('OLED', cards[1].option, '有机发光二极管显示面板')
            self.qt.processEvents()
            self.assertEqual(len(dlg.session.deck_rules), 1)
            self.assertEqual(dlg.session.deck_rules[0].target, '欧莱德')
            self.assertNotIn('OLED', dlg.session.page_final_text(1))
            self.assertIn('欧莱德', dlg.session.page_final_text(3))

            # 3) 存入个人词典
            dlg._on_reading_save_personal('OLED', cards[1].option, '有机发光二极管显示面板')
            self.qt.processEvents()
            self.assertEqual(len(dlg._libraries), 1)
            self.assertEqual(dlg._libraries[0].rules[0].target, '欧莱德')

            # 新增本文稿规则后重新查询。同一规则下的第二次查询才命中缓存。
            dlg._on_inspector_word_lookup('OLED', False)
            self.assertIsNotNone(dlg._running_task)
            dlg._running_task.wait(5000)
            self.qt.processEvents()
            self.assertEqual(calls['reading'], 2)

            dlg._on_inspector_word_lookup('OLED', False)
            dlg._running_task.wait(5000)
            self.qt.processEvents()
            self.assertEqual(calls['reading'], 2)

            dlg._on_inspector_word_lookup('OLED', True)
            self.assertIsNotNone(dlg._running_task)
            dlg._running_task.wait(5000)
            self.qt.processEvents()
            self.assertEqual(calls['reading'], 3)

    def test_online_optimize_task_with_streaming_explicit_keep_and_cache(self):
        dlg = self._make_dialog(cache_identity='deck-stream-test')
        dlg.show()
        self.qt.processEvents()

        # 用户显式锁定 OLED 保持原文，应拦截模型对 OLED 的改动
        dlg._on_deck_rule_added(LexiconRule(source='OLED', action='keep'))

        patch_reply = json.dumps({
            'edits': [
                {'seg_id': 'P1-S1', 'original': '10ms', 'replacement': '十毫秒', 'reason': '单位读法', 'category': 'pronunciation'},
                {'seg_id': 'P1-S1', 'original': 'OLED', 'replacement': '欧莱德', 'reason': '音译', 'category': 'pronunciation'},
            ],
        }, ensure_ascii=False)
        call_count = {'patch': 0}

        def fake_chat(
            *,
            base_url='',
            api_key='',
            model='',
            messages=None,
            timeout=120,
            on_update=None,
            cancelled=None,
            on_connected=None,
        ):
            call_count['patch'] += 1
            if on_connected:
                on_connected()
            if on_update:
                on_update('reasoning', '先检查术语与读音。')
                on_update('content', patch_reply)
            return patch_reply

        with patch('app.ai_studio.llm.chat', side_effect=fake_chat):
            dlg._start_optimize()
            self.assertIsNotNone(dlg._running_task)
            dlg._running_task.wait(5000)
            self.qt.processEvents()

            self.assertEqual(call_count['patch'], 1)
            p1_sugs = dlg.session.pages[1].suggestions
            self.assertEqual(len(p1_sugs), 1)
            self.assertEqual(p1_sugs[0].original, '10ms')
            self.assertEqual(p1_sugs[0].replacement, '十毫秒')
            self.assertIn('先检查术语与读音。', dlg.inspector.think_text.toPlainText())
            self.assertIn('第 1–3 页', dlg.inspector.think_text.toPlainText())
            self.assertFalse(dlg.inspector.think_text.isHidden())

            # 再次优化应完全命中缓存，不再调用模型
            dlg._start_optimize()
            self.assertIsNotNone(dlg._running_task)
            dlg._running_task.wait(5000)
            self.qt.processEvents()
            self.assertEqual(call_count['patch'], 1)

    def test_process_panel_handles_non_reasoning_model_and_page_stepping(self):
        dlg = self._make_dialog(cache_identity='deck-direct-out-test')
        dlg.show()
        self.qt.processEvents()

        # 中栏顶栏不再堆叠翻页与同步图标按钮，保留键盘/方法翻页与顶部菜单“仅优化当前页”入口
        self.assertFalse(hasattr(dlg.canvas, 'prev_page_btn'))
        self.assertFalse(hasattr(dlg.canvas, 'next_page_btn'))
        self.assertFalse(hasattr(dlg.canvas, 'optimize_page_btn'))
        run_menu_texts = [a.text() for a in dlg.run_menu.actions()]
        self.assertIn('仅优化当前页', run_menu_texts)

        dlg._step_page(1)
        self.qt.processEvents()
        self.assertEqual(dlg.session.current_page, 2)
        dlg._step_page(-1)
        self.qt.processEvents()
        self.assertEqual(dlg.session.current_page, 1)

        # 不返回思考字段的模型：展示清晰直接输出状态，不卡死在“等待响应”
        dlg.inspector.start_process('正在处理', model='plain-model', total_steps=1)
        dlg.inspector.start_trace('第 1 页')
        dlg.inspector.mark_stream_connected()
        dlg.inspector.append_stream('content', '{"edits": []}')
        self.assertEqual(dlg.inspector.think_badge.text(), '直接输出')
        self.assertIn('直接输出', dlg.inspector.think_hint.text())
        dlg.inspector.finish_process('优化完成', '耗时 1 秒')
        self.assertEqual(dlg.inspector.think_badge.text(), '未返回')
        self.assertTrue(dlg.inspector.think_text.isHidden())

    def test_draft_persistence_and_rollback_snapshot(self):
        identity = 'deck-draft-roundtrip'
        dlg1 = self._make_dialog(cache_identity=identity)
        dlg1._on_deck_rule_added(LexiconRule(source='MAC-PHY', action='replace', target='麦克物理层'))
        dlg1._on_manual_saved(3, 0, '自定义第三页内容。')
        dlg1._save_draft()

        # 重新打开应自动恢复本稿规则和手工编辑
        dlg2 = self._make_dialog(cache_identity=identity)
        self.assertEqual(len(dlg2.session.deck_rules), 1)
        self.assertEqual(dlg2.session.pages[3].manual_segments.get(0), '自定义第三页内容。')
        self.assertFalse(dlg2.rollback_action.isEnabled())

        # 记录写回快照后，若修订号一致则撤回按钮启用
        with patch.object(dlg2, '_notify'):
            dlg2._apply_lexicon_offline()
        revised_notes = {**SAMPLE_NOTES, 3: '自定义第三页内容。'}
        dlg2.record_application({3: SAMPLE_NOTES[3]}, ScriptDocument(revised_notes, '●').revision)
        dlg3 = AIStudioDialog(revised_notes, '●', self.settings, cache_identity=identity)
        self.addCleanup(self._dispose, dlg3)
        self.assertTrue(dlg3.rollback_action.isEnabled())
        self.assertEqual(len(dlg3.session.deck_rules), 1)
        self.assertEqual(dlg3.session.pages[3].manual_segments, {})
        self.assertEqual(dlg3.session.pages[1].pending_count, 2)
        self.assertIsNotNone(StudioCache(identity).get_draft())
        with patch('ui.dialogs.ai_studio.dialog.MessageBox') as confirm:
            confirm.return_value.exec.return_value = True
            dlg3._trigger_rollback()
        self.assertTrue(dlg3.is_rollback())
        self.assertEqual(StudioCache(identity).get_draft()['last_application']['before'], {'3': SAMPLE_NOTES[3]})

    def test_unsaved_segment_survives_rebuild_and_page_switch(self):
        dlg = self._make_dialog()
        dlg.canvas.set_view_mode('edit')
        dlg.canvas._segment_cards[0].editor.setPlainText('还没保存的讲稿。')
        dlg._jump_to_page(3)
        dlg._jump_to_page(1)
        self.assertEqual(dlg.canvas._segment_cards[0].editor.toPlainText(), '还没保存的讲稿。')
        with patch.object(dlg, '_notify'):
            dlg.canvas._segment_cards[0]._save_edit()
        self.assertIsNone(dlg.canvas.first_edit_draft())
        self.assertIn('还没保存的讲稿。', dlg.session.page_final_text(1))

    def test_workspace_keeps_three_visible_panes_with_wider_drag_ranges(self):
        dlg = self._make_dialog()
        dlg.show()
        dlg.resize(1440, 760)
        self.qt.processEvents()

        splitter = dlg.splitter
        splitter.moveSplitter(360, 1)
        self.assertGreater(dlg.navigator.width(), 288)
        splitter.moveSplitter(splitter.width() - 530, 2)
        self.assertGreater(dlg.inspector.width(), 450)
        splitter.moveSplitter(splitter.width(), 2)
        self.assertLess(dlg.inspector.width(), 320)

        dlg.resize(650, 620)
        self.qt.processEvents()
        self.assertTrue(all(pane.isVisible() for pane in (dlg.navigator, dlg.canvas, dlg.inspector)))
        self.assertEqual(sum(splitter.sizes()) + 2 * splitter.handleWidth(), splitter.width())
        self.assertGreaterEqual(dlg.width(), dlg.layout().minimumSize().width())

    def test_lexicon_dialog_conflicts_and_rule_addition(self):
        lib_a = LexiconLibrary(name='词典A', rules=[LexiconRule(source='MAC-PHY', action='replace', target='麦克物理层')])
        lib_b = LexiconLibrary(name='词典B', rules=[LexiconRule(source='MAC-PHY', action='keep')])
        dlg = LexiconManagerDialog([lib_a, lib_b])
        self.addCleanup(self._dispose, dlg)
        dlg.show()
        self.qt.processEvents()

        self.assertFalse(dlg.conflict_banner.isHidden())
        dlg.add_source.setText('10ms')
        dlg.add_target.setText('十毫秒')
        dlg._add_rule()
        self.qt.processEvents()
        libs = dlg.result_libraries()
        self.assertEqual(len(libs), 2)
        self.assertEqual(libs[0].rules[0].source, '10ms')
        self.assertEqual(libs[0].rules[0].target, '十毫秒')

    def test_external_exchange_dialog_export_and_import(self):
        doc = ScriptDocument(SAMPLE_NOTES, '●')
        res_lex = resolve_lexicon([], [])
        dlg = ExternalExchangeDialog(doc, [1, 3], BUILTIN_SCENARIOS[0], res_lex)
        self.addCleanup(self._dispose, dlg)
        dlg.show()
        self.qt.processEvents()

        self.assertIn('[P1-S1]', dlg.export_view.toPlainText())
        dlg.import_edit.setPlainText(json.dumps({
            'edits': [
                {'seg_id': 'P1-S1', 'original': '10ms', 'replacement': '十毫秒', 'reason': '单位读法'},
            ],
        }, ensure_ascii=False))
        self.assertTrue(dlg._try_parse())
        self.assertIsNotNone(dlg.imported_result)
        self.assertEqual(len(dlg.imported_result.by_page[1]), 1)

    def test_scenario_manager_clone_and_theme_switching(self):
        sc_dlg = ScenarioManagerDialog([])
        self.addCleanup(self._dispose, sc_dlg)
        sc_dlg.show()
        self.qt.processEvents()

        # 内置场景展示干净只读视图，列表不重复拼接“（内置）”
        self.assertFalse(sc_dlg.readonly_header.isHidden())
        self.assertTrue(sc_dlg.edit_header.isHidden())
        self.assertNotIn('内置', sc_dlg.list_widget.item(0).text())

        # 复制为自定义后实时同步名称到模型与列表，无需单独点“暂存”
        sc_dlg._clone_current()
        self.assertTrue(sc_dlg.readonly_header.isHidden())
        self.assertFalse(sc_dlg.edit_header.isHidden())
        sc_dlg.name_edit.setText('汇报精修')
        self.qt.processEvents()
        customs = sc_dlg.result_custom_scenarios()
        self.assertEqual(len(customs), 1)
        self.assertEqual(customs[0].name, '汇报精修')
        self.assertEqual(sc_dlg.list_widget.currentItem().text(), '汇报精修')

        # 打开并销毁一个工作台后切换主题，不应触发已销毁控件的 RuntimeError
        main_dlg = self._make_dialog(cache_identity='deck-theme-test')
        main_dlg.show()
        self.qt.processEvents()
        self._dispose(main_dlg)
        setTheme(Theme.DARK)
        self.qt.processEvents()
        setTheme(Theme.LIGHT)
        self.qt.processEvents()

    def test_settings_persistence_and_tools_page_coexistence(self):
        # 独立配置读写与原有配置互不干扰
        s1 = AppSettings()
        s1.set('ai_studio_scenario', 'spoken')
        s1.set('ai_studio_lexicons', [
            LexiconLibrary(name='专有词', rules=[LexiconRule(source='MAC-PHY', action='replace', target='麦克物理层')]).to_dict(),
        ])
        s1.set('ai_studio_scenarios', [
            StudioScenario(id='custom-1', name='演示精修', mode='rewrite', instruction='保持精炼。').to_dict(),
        ])
        s2 = AppSettings()
        s2.load_from(s1.to_dict())
        self.assertEqual(s2.get('ai_studio_scenario'), 'spoken')
        self.assertEqual(len(s2.get('ai_studio_lexicons')), 1)
        self.assertEqual(len(s2.get('ai_studio_scenarios')), 1)

        # 工具页仅保留统一的“AI 讲稿审校”入口
        project = ProjectSession(notes={1: '测试原稿'}, mark='●')
        project.split_notes(comments_enabled=False)

        class _FakeSignal:
            def connect(self, _slot):
                pass

        reviewer = SimpleNamespace(
            project=project,
            presentation_state_changed=_FakeSignal(),
            is_busy=lambda: False,
            refresh_presentation_state=lambda: None,
            apply_rewritten_notes=Mock(return_value=1),
            create_success_info_bar=Mock(),
        )
        ctx = SimpleNamespace(
            app_settings=s2,
            config=SimpleNamespace(save_later=Mock()),
            tts_engine=None,
            playback_bus=None,
        )
        tools = ToolsInterface(ctx, reviewer)
        self.addCleanup(self._dispose, tools)
        self.assertFalse(hasattr(tools, 'ai_rewrite_card'))
        self.assertIn(tools.ai_studio_card, tools.processing_cards)

        studio_btn = tools.ai_studio_card.findChildren(PushButton)[0]
        self.assertTrue(studio_btn.isEnabled())

        with patch('ui.pages.tools_page.AIStudioDialog') as mock_cls:
            inst = mock_cls.return_value
            inst.exec.return_value = True
            inst.document = ScriptDocument({1: '测试原稿'}, '●')
            inst.get_applied_notes.return_value = {1: '测试改后'}
            inst.is_rollback.return_value = False
            tools.open_ai_studio_dialog()

        reviewer.apply_rewritten_notes.assert_called_once_with({1: '测试改后'})
        inst.record_application.assert_called_once()
        ctx.config.save_later.assert_called_once()

    def test_llm_config_dialog_saves_model_on_confirm_and_discards_on_cancel(self):
        saved = Mock()
        dlg = AIStudioDialog(
            SAMPLE_NOTES,
            '●',
            self.settings,
            cache_identity='deck-llm-config-test',
            on_settings_changed=saved,
        )
        self.addCleanup(self._dispose, dlg)
        dlg.show()
        self.qt.processEvents()
        self.assertEqual(dlg.model_btn.text(), 'demo-model')
        self.assertIn('demo-model', dlg.model_btn.toolTip())

        def make_accepting_box(settings, parent=None):
            box = StudioLLMConfigDialog(settings, parent)
            box.on_models_finish(True, ['demo-model', 'switched-model-v2'])

            def pick_and_confirm():
                box.model_edit._onItemClicked(1)
                box.yesButton.click()

            QTimer.singleShot(20, pick_and_confirm)
            return box

        with patch('ui.dialogs.ai_studio.dialog.StudioLLMConfigDialog', side_effect=make_accepting_box):
            dlg._open_llm_config()

        self.assertEqual(active_profile_from_settings(self.settings).model, 'switched-model-v2')
        self.assertEqual(dlg.model_btn.text(), 'switched-model-v2')
        self.assertIn('switched-model-v2', dlg.model_btn.toolTip())
        saved.assert_called_once()

        def make_cancelling_box(settings, parent=None):
            box = StudioLLMConfigDialog(settings, parent)

            def edit_and_cancel():
                box.model_edit.setText('should-not-persist')
                box.cancelButton.click()

            QTimer.singleShot(20, edit_and_cancel)
            return box

        with patch('ui.dialogs.ai_studio.dialog.StudioLLMConfigDialog', side_effect=make_cancelling_box):
            dlg._open_llm_config()

        self.assertEqual(active_profile_from_settings(self.settings).model, 'switched-model-v2')
        self.assertEqual(dlg.model_btn.text(), 'switched-model-v2')
        self.assertIn('switched-model-v2', dlg.model_btn.toolTip())
        saved.assert_called_once()

    def test_word_reading_error_state_displays_cleanly(self):
        dlg = self._make_dialog(cache_identity='deck-reading-err-test')
        dlg.show()
        self.qt.processEvents()
        dlg.inspector.show_tab('readings')
        dlg.inspector.set_word_reading_error('接口返回超时')
        self.qt.processEvents()
        self.assertFalse(dlg.inspector.lookup_error_label.isHidden())
        self.assertEqual(dlg.inspector.lookup_error_label.text(), '接口返回超时')

    def test_word_selection_does_not_shift_canvas_and_defers_during_drag(self):
        dlg = self._make_dialog(cache_identity='deck-sel-ux-test')
        dlg.show()
        dlg.resize(1280, 800)
        self.qt.processEvents()

        # 底部划词坞固定高度，选中和清除词语时滚动区与正文卡片 Y 坐标零位移
        scroll_y_idle = dlg.canvas.scroll.geometry().y()
        card0 = dlg.canvas._segment_cards[0]
        card1 = dlg.canvas._segment_cards[1]
        card0_y_idle = card0.geometry().y()

        browser0 = card0._browsers[0]
        browser1 = card1._browsers[0]
        emitted: list[str] = []
        browser0.word_selection_changed.connect(lambda w, _l, _r: emitted.append(w))

        # 模拟左键按下拖拽中：选区变化不向外派发，松开鼠标后一次性稳定提交
        press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(4, 4),
            QPointF(4, 4),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        browser0.mousePressEvent(press)
        plain0 = browser0.toPlainText()
        mac_start = plain0.index('MAC-PHY')
        cur = browser0.textCursor()
        cur.setPosition(mac_start)
        cur.setPosition(mac_start + 3, QTextCursor.MoveMode.KeepAnchor)
        browser0.setTextCursor(cur)
        self.qt.processEvents()
        self.assertEqual(emitted, [])
        self.assertTrue(dlg.canvas.selection_bar.isHidden())

        # 有文本选区时点击高亮锚点不应打断选词
        clicked_sugs: list[str] = []
        browser0.suggestion_clicked.connect(clicked_sugs.append)
        browser0._on_anchor(QUrl('sug:s1'))
        self.assertEqual(clicked_sugs, [])

        # 松开左键后一次性提交，画布坐标保持零位移
        release = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(24, 4),
            QPointF(24, 4),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        browser0.mouseReleaseEvent(release)
        self.qt.processEvents()
        self.assertEqual(emitted, ['MAC'])
        self.assertFalse(dlg.canvas.selection_bar.isHidden())
        self.assertEqual(dlg.canvas.scroll.geometry().y(), scroll_y_idle)
        self.assertEqual(card0.geometry().y(), card0_y_idle)

        # 复合英文词扩展（MAC -> MAC-PHY）
        cur_expand = browser0.textCursor()
        self.assertTrue(browser0._expand_compound_token(cur_expand, plain0))
        self.assertEqual(cur_expand.selectedText(), 'MAC-PHY')

        # 跨片段选词自动清空前一片段高亮；关闭划词条清空所有卡片选区且正文不跳动
        plain1 = browser1.toPlainText()
        oled1 = plain1.index('OLED')
        cur1 = browser1.textCursor()
        cur1.setPosition(oled1)
        cur1.setPosition(oled1 + 4, QTextCursor.MoveMode.KeepAnchor)
        browser1.setTextCursor(cur1)
        self.qt.processEvents()
        self.assertFalse(browser0.textCursor().hasSelection())
        self.assertIn('OLED', dlg.canvas.selection_label.text())

        dlg.canvas.clear_word_selection()
        self.qt.processEvents()
        self.assertTrue(dlg.canvas.selection_bar.isHidden())
        self.assertFalse(browser1.textCursor().hasSelection())
        self.assertEqual(dlg.canvas.scroll.geometry().y(), scroll_y_idle)
        self.assertEqual(card0.geometry().y(), card0_y_idle)
        self.assertIsInstance(dlg.model_btn, SplitPushButton)

    def test_comboboxes_have_sufficient_width_without_text_clipping(self):
        dlg = self._make_dialog(cache_identity='deck-combo-width-test')
        dlg.show()
        dlg.resize(1280, 800)
        dlg.inspector.show_tab('readings')
        self.qt.processEvents()

        def assert_combo_fits(combo, name: str):
            fm = combo.fontMetrics()
            max_text_w = max((fm.horizontalAdvance(combo.itemText(i)) for i in range(combo.count())), default=0)
            # QFluentWidgets ComboBox 左右内边距 + 右侧箭头约 42px，实际宽度必须明显高于 文本宽 + 42
            self.assertGreaterEqual(
                combo.width(),
                max_text_w + 46,
                f'{name} width={combo.width()} too narrow for text width={max_text_w}',
            )

        assert_combo_fits(dlg.scenario_combo, 'scenario_combo')
        # 本文稿手动添加规则表单默认折叠，展开后下拉框宽度充足不截断
        self.assertTrue(dlg.inspector.add_rule_card.isHidden())
        dlg.inspector.add_rule_toggle_btn.click()
        self.qt.processEvents()
        self.assertFalse(dlg.inspector.add_rule_card.isHidden())
        assert_combo_fits(dlg.inspector.new_rule_action, 'new_rule_action')

        lex_dlg = LexiconManagerDialog([
            LexiconLibrary(
                name='常用术语',
                rules=[LexiconRule(source='OLED', action='replace', target='oh-led')],
            ),
        ])
        lex_dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        lex_dlg.show()
        lex_dlg.resize(900, 600)
        self.qt.processEvents()
        self.addCleanup(lambda: (lex_dlg.close(), lex_dlg.deleteLater()))
        assert_combo_fits(lex_dlg.add_action, 'lexicon.add_action')

        sc_dlg = ScenarioManagerDialog([], selected_id='pronunciation')
        sc_dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        sc_dlg.show()
        sc_dlg.resize(820, 540)
        sc_dlg._clone_current()
        self.qt.processEvents()
        self.addCleanup(lambda: (sc_dlg.close(), sc_dlg.deleteLater()))
        assert_combo_fits(sc_dlg.mode_combo, 'scenario.mode_combo')

    def test_rule_mapping_view_responsive_wrap_and_no_vertical_clipping(self):
        dlg = self._make_dialog(cache_identity='deck-rule-mapping-test')
        dlg.session.deck_rules = [
            LexiconRule(source='MAC-PHY', action='replace', target='麦克物理层', note='短词条'),
            LexiconRule(
                source='TypeScript-ESLint',
                action='replace',
                target='泰普斯克里普特 语法检查与代码规范工具',
                note='超长词条应自动在箭头前整洁折行且不被裁切',
            ),
            LexiconRule(source='Wi-Fi 7', action='keep', note='保留原文'),
        ]
        dlg._refresh_all()
        dlg.show()
        dlg.resize(1280, 800)
        dlg.inspector.show_tab('readings')
        for _ in range(4):
            self.qt.processEvents()

        host = dlg.inspector.deck_rules_host
        self.assertEqual(host.count(), 1)
        group_card = host.itemAt(0).widget()
        self.assertIsInstance(group_card, GroupedListCard)
        self.assertEqual(group_card.rows_layout.count(), 3)

        # 短词条单行呈现：原词、箭头、替换目标位于同一行
        short_row = group_card.rows_layout.itemAt(0).widget()
        short_mv = short_row.findChildren(RuleMappingView)[0]
        self.assertEqual(short_mv.source_label.geometry().y(), short_mv.arrow_label.geometry().y())
        self.assertEqual(short_mv.arrow_label.geometry().y(), short_mv.target_label.geometry().y())
        self.assertLess(short_mv.source_label.geometry().right(), short_mv.arrow_label.geometry().left())

        # 长词条窄列在箭头前折行，且所在分组行按 heightForWidth 完整展开，绝不纵向裁切
        long_row = group_card.rows_layout.itemAt(1).widget()
        long_mv = long_row.findChildren(RuleMappingView)[0]
        self.assertGreater(long_mv.arrow_label.geometry().y(), long_mv.source_label.geometry().bottom())
        self.assertEqual(long_mv.arrow_label.geometry().y(), long_mv.target_label.geometry().y())
        self.assertGreaterEqual(long_mv.height(), long_mv.heightForWidth(long_mv.width()))
        self.assertLess(long_mv.target_label.geometry().bottom(), long_mv.height())

    def test_lexicon_library_list_rows_stay_inside_viewport_and_elide(self):
        long_name = '超长词典分组名称用于验证省略号截断与计数标签不越界'
        lex_dlg = LexiconManagerDialog([
            LexiconLibrary(
                name='硬件与通信',
                rules=[
                    LexiconRule(source='MAC-PHY', action='replace', target='麦克物理层'),
                    LexiconRule(source='Kubernetes', action='replace', target='K eight S / 库伯内蒂斯'),
                ],
            ),
            LexiconLibrary(
                name=long_name,
                rules=[LexiconRule(source='MAC-PHY', action='keep')],
            ),
        ])
        self.addCleanup(self._dispose, lex_dlg)
        lex_dlg.show()
        lex_dlg.resize(780, 520)
        for _ in range(4):
            self.qt.processEvents()

        vp_w = lex_dlg.lib_list.viewport().width()
        for _item, row in lex_dlg._lib_rows.values():
            pill_right_in_vp = row.geometry().x() + row.count_pill.geometry().right()
            self.assertLessEqual(
                pill_right_in_vp,
                vp_w,
                f'count_pill right={pill_right_in_vp} overflows viewport width={vp_w}',
            )

        long_row = next(row for _item, row in lex_dlg._lib_rows.values() if row._full_name == long_name)
        self.assertTrue(long_row.name_label.text().endswith('…') or long_row.name_label.text().endswith('...'))
        self.assertEqual(long_row.name_label.toolTip(), long_name)

        # 宽卡片内中等长度替换规则应单行完整展示，不触发过早折行
        lex_group = lex_dlg.rules_layout.itemAt(0).widget()
        self.assertIsInstance(lex_group, GroupedListCard)
        second_row = lex_group.rows_layout.itemAt(1).widget()
        mv = second_row.findChildren(RuleMappingView)[0]
        self.assertEqual(mv.source_label.geometry().y(), mv.target_label.geometry().y())

    def test_unified_natural_chinese_ui_copy(self):
        dlg = self._make_dialog(cache_identity='deck-copy-consistency-test')
        dlg.session.pages[1].manual_segments[0] = '人工调整后的首段内容。'
        dlg._refresh_all()
        dlg.show()
        self.qt.processEvents()

        # 导航筛选与过程空闲状态文案统一、自然，无重复或生硬简称
        self.assertIn('待确认', dlg.navigator.filter_switch._buttons['pending'].text())
        self.assertEqual(dlg.inspector.sug_scope_switch._buttons['page'].text(), '当前页')
        self.assertEqual(dlg.inspector.sug_scope_switch._buttons['all'].text(), '全稿待确认')
        self.assertEqual(dlg.inspector.proc_stage.text(), '当前无运行任务')
        self.assertEqual(dlg.inspector.proc_phase_pill.text(), '空闲')
        # 空闲且无思考/记录时，不展示无意义的“展开”“清空”操作按钮
        self.assertTrue(dlg.inspector.think_toggle.isHidden())
        self.assertTrue(dlg.inspector.clear_log_btn.isHidden())
        dlg.inspector.append_log('测试记录')
        self.assertFalse(dlg.inspector.clear_log_btn.isHidden())
        dlg.inspector.clear_log()
        self.assertTrue(dlg.inspector.clear_log_btn.isHidden())

        # 段落卡片使用“手动编辑 / 原文 / 恢复原文”而非“手工 / 恢复原段”
        card0_texts = [
            w.text()
            for w in dlg.canvas._segment_cards[0].findChildren(object)
            if hasattr(w, 'text') and callable(w.text)
        ]
        self.assertIn('手动编辑', card0_texts)
        self.assertIn('恢复原文', card0_texts)
        self.assertFalse(any('待审' in t or '手工' in t or '恢复原段' in t for t in card0_texts))

        # 占位提示不混入对话特例或生硬举例
        lex_dlg = LexiconManagerDialog([])
        llm_dlg = StudioLLMConfigDialog(self.settings)
        try:
            placeholders = [
                dlg.extra_edit.placeholderText(),
                dlg.inspector.word_input.placeholderText(),
                lex_dlg.add_source.placeholderText(),
                llm_dlg.name_edit.placeholderText(),
                llm_dlg.model_edit.placeholderText(),
                llm_dlg.headers_edit.placeholderText(),
            ]
            for text in placeholders:
                for forbidden in ('OLED', '高校新生', '设备型号', '通信术语', '医学缩写', '中转', 'example.com'):
                    self.assertNotIn(forbidden, text)
        finally:
            lex_dlg.close()
            lex_dlg.deleteLater()
            llm_dlg.close()
            llm_dlg.deleteLater()

    def test_navigator_filter_switch_persists_when_current_page_filtered_out(self):
        dlg = self._make_dialog(cache_identity='deck-filter-switch-test')
        dlg.show()
        self.qt.processEvents()

        nav = dlg.navigator
        self.assertEqual(nav._filter, 'all')
        self.assertEqual(dlg.session.current_page, 1)

        # 初始无待确认与改动：点选“待确认”“有改动”必须保持在对应筛选态并显示空状态，不能弹回“全部”
        nav.filter_switch._buttons['pending'].click()
        self.qt.processEvents()
        self.assertEqual(nav._filter, 'pending')
        self.assertEqual(nav.filter_switch._current_key, 'pending')
        self.assertTrue(nav.list_widget.isHidden())
        self.assertFalse(nav.empty_hint.isHidden())
        self.assertIn('待确认', nav.empty_hint.text())

        nav.filter_switch._buttons['changed'].click()
        self.qt.processEvents()
        self.assertEqual(nav._filter, 'changed')
        self.assertEqual(nav.filter_switch._current_key, 'changed')
        self.assertTrue(nav.list_widget.isHidden())
        self.assertFalse(nav.empty_hint.isHidden())
        self.assertIn('改动', nav.empty_hint.text())

        nav.filter_switch._buttons['all'].click()
        self.qt.processEvents()
        self.assertEqual(nav._filter, 'all')
        self.assertFalse(nav.list_widget.isHidden())
        self.assertTrue(nav.empty_hint.isHidden())

        # 仅第 3 页存在待确认建议，当前仍停留在第 1 页：切至“待确认”应保留筛选并只展示第 3 页
        dlg._on_deck_rule_added(LexiconRule(source='5G', action='replace', target='五 G'))
        dlg._apply_lexicon_offline()
        self.qt.processEvents()
        self.assertEqual(dlg.session.current_page, 1)
        self.assertEqual(dlg.session.pages[1].pending_count, 0)
        self.assertEqual(dlg.session.pages[3].pending_count, 1)

        nav.filter_switch._buttons['pending'].click()
        self.qt.processEvents()
        self.assertEqual(nav._filter, 'pending')
        self.assertFalse(nav.list_widget.isHidden())
        self.assertTrue(nav._items[1].isHidden())
        self.assertFalse(nav._items[3].isHidden())

        # 采纳第 3 页建议后：切“待确认”为空态，切“有改动”展示第 3 页
        sug = dlg.session.pages[3].suggestions[0]
        dlg._on_suggestion_status_changed(sug.id, 'accepted')
        self.qt.processEvents()
        self.assertEqual(nav._filter, 'pending')
        self.assertTrue(nav.list_widget.isHidden())

        nav.filter_switch._buttons['changed'].click()
        self.qt.processEvents()
        self.assertEqual(nav._filter, 'changed')
        self.assertFalse(nav.list_widget.isHidden())
        self.assertTrue(nav._items[1].isHidden())
        self.assertFalse(nav._items[3].isHidden())

        # 主动跳转到被当前筛选隐藏的页面（如第 1 页）时，应自动切回“全部”使其可见
        nav.select_page(1, emit=False)
        self.qt.processEvents()
        self.assertEqual(nav._filter, 'all')
        self.assertFalse(nav._items[1].isHidden())

    def test_multi_protocol_llm_config_dialog_presets_switch_and_validation(self):
        box = StudioLLMConfigDialog(self.settings)
        self.addCleanup(self._dispose, box)
        box.show()
        self.qt.processEvents()

        # 预设菜单应涵盖全部分组，且按 5 组用 4 条分隔线分隔
        decorations = [
            box.preset_menu.view.item(i).data(Qt.ItemDataRole.DecorationRole)
            for i in range(box.preset_menu.view.count())
        ]
        self.assertEqual(decorations.count('seperator'), 4)

        # 新增 Anthropic 与 Gemini 预设档案，并验证协议切换自动更新地址预览与说明
        claude_prof = box.add_profile_from_preset('anthropic')
        self.qt.processEvents()
        self.assertEqual(claude_prof.protocol, PROTOCOL_ANTHROPIC)
        self.assertEqual(claude_prof.model, 'claude-opus-5-5')
        self.assertIn('/v1/messages', box.endpoint_preview.text())
        self.assertIn('x-api-key', box.protocol_desc.text())

        gemini_prof = box.add_profile_from_preset('gemini')
        self.qt.processEvents()
        self.assertEqual(gemini_prof.protocol, PROTOCOL_GEMINI)
        self.assertEqual(gemini_prof.model, 'gemini-4-carbon')
        self.assertIn(':streamGenerateContent?alt=sse', box.endpoint_preview.text())

        # 从 Gemini 切换到 Responses，因为地址仍为默认地址应自动切到 OpenAI 默认地址
        resp_idx = next(
            i for i in range(box.protocol_combo.count())
            if box.protocol_combo.itemData(i) == PROTOCOL_OPENAI_RESPONSES
        )
        box.protocol_combo.setCurrentIndex(resp_idx)
        self.qt.processEvents()
        self.assertEqual(box.base_url_edit.text(), 'https://api.openai.com/v1')
        self.assertIn('/v1/responses', box.endpoint_preview.text())

        # 高级选项中填写非法请求头应阻止保存并展开高级面板
        box.headers_edit.setPlainText('InvalidHeaderWithoutColon')
        box._on_confirm()
        self.qt.processEvents()
        self.assertEqual(box.result(), 0)
        self.assertFalse(box.advanced_card.isHidden())

        box.headers_edit.setPlainText('X-App: PowerPointReviewer')
        box.temp_cb.setChecked(True)
        box.temp_spin.setValue(0.35)
        box.apply_to_settings()

        profiles, active_id = load_profiles_from_settings(self.settings)
        self.assertEqual(len(profiles), 3)
        self.assertEqual(active_id, gemini_prof.id)
        active = active_profile_from_settings(self.settings)
        self.assertEqual(active.protocol, PROTOCOL_OPENAI_RESPONSES)
        self.assertEqual(active.temperature, 0.35)
        self.assertEqual(active.extra_headers, {'X-App': 'PowerPointReviewer'})

        # 主题明暗切换无异常，且工作台顶栏支持直接快速切换接口档案
        setTheme(Theme.DARK)
        self.qt.processEvents()
        setTheme(Theme.LIGHT)
        self.qt.processEvents()

        saved = Mock()
        dlg = AIStudioDialog(
            SAMPLE_NOTES,
            '●',
            self.settings,
            cache_identity='deck-profile-quickswitch-test',
            on_settings_changed=saved,
        )
        self.addCleanup(self._dispose, dlg)
        dlg.show()
        self.qt.processEvents()
        self.assertEqual(dlg.model_btn.text(), 'gemini-4-carbon')
        self.assertIn('OpenAI Responses', dlg.model_btn.toolTip())

        # 通过顶栏菜单快速切换到 Anthropic 档案，并反复切换验证菜单不残留分隔线、各行图标列对齐
        for target_id, expected_model, expected_proto in (
            (claude_prof.id, 'claude-opus-5-5', 'Anthropic Messages'),
            (gemini_prof.id, 'gemini-4-carbon', 'OpenAI Responses'),
            (profiles[0].id, 'demo-model', 'OpenAI Chat Completions'),
        ):
            dlg._switch_llm_profile(target_id)
            self.qt.processEvents()
            self.assertEqual(dlg.model_btn.text(), expected_model)
            self.assertIn(expected_proto, dlg.model_btn.toolTip())
            # 3 个档案 + 1 条分隔线 + 1 条“管理接口配置…”，共 5 项且分隔线固定在第 3 位
            self.assertEqual(dlg.model_menu.view.count(), len(profiles) + 2)
            decorations = [
                dlg.model_menu.view.item(i).data(Qt.ItemDataRole.DecorationRole)
                for i in range(dlg.model_menu.view.count())
            ]
            self.assertEqual(decorations.count('seperator'), 1)
            self.assertEqual(decorations[len(profiles)], 'seperator')
            for row in (*range(len(profiles)), len(profiles) + 1):
                item = dlg.model_menu.view.item(row)
                self.assertFalse(item.icon().isNull())
                self.assertTrue(item.text().startswith(' '))
        self.assertEqual(saved.call_count, 3)

    def test_exchange_dialog_import_handles_utf8_bom_and_invalid_utf8(self):
        doc = ScriptDocument(SAMPLE_NOTES, '●')
        scenario = BUILTIN_SCENARIOS[0]
        resolved = resolve_lexicon([], [])
        dlg = ExternalExchangeDialog(doc, [1], scenario, resolved)
        self.addCleanup(self._dispose, dlg)

        bom_path = Path(self.tmpdir.name) / 'reply_bom.json'
        bom_path.write_bytes(b'\xef\xbb\xbf{"pages": []}')
        bad_path = Path(self.tmpdir.name) / 'reply_bad.bin'
        bad_path.write_bytes(b'\xff\xfe\x80\x81')

        with patch('ui.dialogs.ai_studio.exchange_dialog.QFileDialog.getOpenFileName',
                   return_value=(str(bom_path), '')), \
             patch.object(dlg, '_notify') as notify:
            dlg._load_import_file()
        self.assertEqual(dlg.import_edit.toPlainText(), '{"pages": []}')
        notify.assert_not_called()

        with patch('ui.dialogs.ai_studio.exchange_dialog.QFileDialog.getOpenFileName',
                   return_value=(str(bad_path), '')), \
             patch.object(dlg, '_notify') as notify:
            dlg._load_import_file()
        notify.assert_called_once()
        self.assertEqual(notify.call_args[0][0], 'error')
        self.assertEqual(notify.call_args[0][1], '读取失败')

    def test_bind_theme_refresh_key_replaces_callback_and_cleans_up_on_destroy(self):
        from qfluentwidgets import isDarkTheme

        from ui.dialogs.ai_studio.widgets import bind_theme_refresh

        original = Theme.DARK if isDarkTheme() else Theme.LIGHT
        other = Theme.LIGHT if original == Theme.DARK else Theme.DARK
        widget = QPushButton()
        calls: list[str] = []
        bind_theme_refresh(widget, lambda _w: calls.append('first'), key='button_style')
        bind_theme_refresh(widget, lambda _w: calls.append('second'), key='button_style')

        try:
            setTheme(other)
            self.qt.processEvents()
            self.assertEqual(calls, ['second'])

            calls.clear()
            widget.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.qt.processEvents()

            setTheme(original)
            self.qt.processEvents()
            self.assertEqual(calls, [])
        finally:
            setTheme(original)
            self.qt.processEvents()

    def test_audition_guard_ignores_request_while_preview_busy(self):
        dlg = self._make_dialog(cache_identity='deck-audition-busy-test')
        preview = Mock()
        preview.busy.return_value = True
        preview.playing.return_value = True
        dlg._preview = preview

        dlg._start_audition('测试分段试听。', '第 1 页')
        preview.stop.assert_not_called()
        preview.start.assert_not_called()
        preview.play.assert_not_called()

    def _flush_events(self, rounds: int = 5):
        for _ in range(rounds):
            self.qt.processEvents()

    def test_inspector_and_canvas_preserve_scroll_on_review_actions(self):
        """右侧建议栏点击采用/忽略/撤回/改写/全部采用及读法规则操作时，滚动条不应跳底或跳动。"""
        notes = {
            1: '●'.join(
                f'第 {i} 段讲稿内容较长，用于测试滚动位置保持与多行排布，包含术语 API-{i} 需要优化。'
                for i in range(1, 16)
            ),
            2: '●'.join(f'第 2 页第 {i} 段讲稿包含术语 SDK-{i}。' for i in range(1, 10)),
        }
        for page in range(3, 22):
            notes[page] = f'第 {page} 页用于测试左侧页面列表滚动稳定性。'

        dlg = AIStudioDialog(notes, '●', self.settings, cache_identity='deck-scroll-preserve')
        self.addCleanup(self._dispose, dlg)
        slide1 = dlg.document.slide(1)
        sugs1 = []
        for idx, seg in enumerate(slide1.segments):
            tok = f'API-{idx + 1}'
            pos = seg.text.index(tok)
            sugs1.append(EditSuggestion(
                id=f'p1-s{idx}',
                page=1,
                seg_index=idx,
                start=pos,
                end=pos + len(tok),
                original=tok,
                replacement=f'接口第{idx + 1}版读法替换说明文字',
                reason=f'第 {idx + 1} 条审校理由说明，用于撑开卡片高度并检验多行卡片重建稳定性。',
                category='term',
                term_key=f'api-{idx + 1}',
            ))
        dlg.session.pages[1].suggestions = sugs1
        dlg.session.deck_rules = [
            LexiconRule(source=f'TERM{i}', action='replace', target=f'术语{i}', note=f'第 {i} 条读法规则说明')
            for i in range(1, 18)
        ]
        dlg._refresh_all()
        dlg.resize(1160, 720)
        dlg.show()
        self._flush_events()

        sug_vsb = dlg.inspector.sug_scroll.verticalScrollBar()
        canvas_vsb = dlg.canvas.scroll.verticalScrollBar()
        self.assertGreater(sug_vsb.maximum(), 500)
        self.assertGreater(canvas_vsb.maximum(), 300)

        # 1. 顶部与中部点击“采用”/“撤回”/“忽略”/“恢复”，焦点与布局重建都不应让滚动条跳到底部
        sug_vsb.setValue(0)
        canvas_vsb.setValue(180)
        self._flush_events()

        card0 = dlg.inspector._sug_cards['p1-s0']
        accept0 = next(b for b in card0.findChildren(QPushButton) if b.text() == '采用')
        QTest.mouseClick(accept0, Qt.MouseButton.LeftButton)
        self._flush_events()
        self.assertEqual(sug_vsb.value(), 0)
        self.assertEqual(canvas_vsb.value(), 180)

        sug_vsb.setValue(420)
        self._flush_events()
        card4 = dlg.inspector._sug_cards['p1-s4']
        accept4 = next(b for b in card4.findChildren(QPushButton) if b.text() == '采用')
        QTest.mouseClick(accept4, Qt.MouseButton.LeftButton)
        self._flush_events()
        self.assertEqual(sug_vsb.value(), 420)
        self.assertEqual(canvas_vsb.value(), 180)

        # 撤回与忽略同样保持滚动位置
        card4 = dlg.inspector._sug_cards['p1-s4']
        undo4 = next(b for b in card4.findChildren(QPushButton) if b.text() == '撤回')
        QTest.mouseClick(undo4, Qt.MouseButton.LeftButton)
        self._flush_events()
        self.assertEqual(sug_vsb.value(), 420)

        card5 = dlg.inspector._sug_cards['p1-s5']
        reject5 = next(b for b in card5.findChildren(QPushButton) if b.text() == '忽略')
        QTest.mouseClick(reject5, Qt.MouseButton.LeftButton)
        self._flush_events()
        self.assertEqual(sug_vsb.value(), 420)

        # 行内改写展开后取消与提交都不应跳底
        card5 = dlg.inspector._sug_cards['p1-s5']
        edit5 = next(b for b in card5.findChildren(QPushButton) if b.text() == '改写')
        QTest.mouseClick(edit5, Qt.MouseButton.LeftButton)
        self._flush_events()
        cancel5 = next(b for b in card5.edit_box.findChildren(QPushButton) if b.text() == '取消')
        QTest.mouseClick(cancel5, Qt.MouseButton.LeftButton)
        self._flush_events()
        self.assertEqual(sug_vsb.value(), 420)

        # 点击右侧建议卡片本体仅定位左侧画布，不反向滚跑右侧栏
        card6 = dlg.inspector._sug_cards['p1-s6']
        QTest.mouseClick(card6, Qt.MouseButton.LeftButton, pos=QPoint(10, 10))
        self._flush_events()
        self.assertEqual(sug_vsb.value(), 420)

        # 2. 全稿待确认模式下采用一条（卡片被移除），滚动位置仍保持不跳底
        dlg.inspector._set_sug_scope('all')
        self._flush_events()
        self.assertEqual(sug_vsb.value(), 0)
        sug_vsb.setValue(360)
        self._flush_events()
        card6_all = dlg.inspector._sug_cards['p1-s6']
        accept6 = next(b for b in card6_all.findChildren(QPushButton) if b.text() == '采用')
        QTest.mouseClick(accept6, Qt.MouseButton.LeftButton)
        self._flush_events()
        self.assertEqual(sug_vsb.value(), 360)

        # 3. 切回本页并点击顶部“全部采用”（按钮自身会被隐藏），滚动条不应跳动
        dlg.inspector._set_sug_scope('page')
        self._flush_events()
        sug_vsb.setValue(300)
        self._flush_events()
        QTest.mouseClick(dlg.inspector.accept_all_btn, Qt.MouseButton.LeftButton)
        self._flush_events()
        self.assertEqual(sug_vsb.value(), 300)

        # 4. 读法页签：勾选/删除本文稿规则时保持 readings_scroll 不跳底
        dlg.inspector.show_tab('readings')
        self._flush_events()
        read_vsb = dlg.inspector.readings_scroll.verticalScrollBar()
        self.assertGreater(read_vsb.maximum(), 300)
        read_vsb.setValue(320)
        self._flush_events()
        cbs = dlg.inspector.readings_container.findChildren(CompactCheckBox)
        self.assertTrue(cbs)
        QTest.mouseClick(cbs[4], Qt.MouseButton.LeftButton)
        self._flush_events()
        self.assertEqual(read_vsb.value(), 320)

        # 5. 左侧页面导航：滚到下方勾选其他页，不应跳回当前选中页
        nav_vsb = dlg.navigator.list_widget.verticalScrollBar()
        self.assertGreater(nav_vsb.maximum(), 100)
        nav_vsb.setValue(nav_vsb.maximum())
        self._flush_events()
        saved_nav = nav_vsb.value()
        dlg.navigator._on_row_toggled(20, False)
        self._flush_events()
        self.assertEqual(nav_vsb.value(), saved_nav)

        # 6. 切换页面时，中栏画布与右栏建议列表应正常归顶
        dlg.inspector.show_tab('suggestions')
        self._flush_events()
        dlg._jump_to_page(2)
        self._flush_events()
        self.assertEqual(canvas_vsb.value(), 0)
        self.assertEqual(sug_vsb.value(), 0)

    def test_lexicon_and_llm_dialogs_preserve_scroll_on_inline_actions(self):
        """个人词典与接口配置弹窗内编辑、启停、收起折叠区时不应触发焦点级联跳动。"""
        lib1 = LexiconLibrary(
            name='常用词典',
            rules=[
                LexiconRule(source=f'W{i}', action='replace', target=f'读法{i}', note=f'备注说明 {i}')
                for i in range(1, 24)
            ],
        )
        lib2 = LexiconLibrary(
            name='备用词典',
            rules=[LexiconRule(source='X1', action='replace', target='义一')],
        )
        lex_dlg = LexiconManagerDialog([lib1, lib2])
        self.addCleanup(self._dispose, lex_dlg)
        lex_dlg.resize(920, 600)
        lex_dlg.show()
        self._flush_events()

        rules_vsb = lex_dlg.rules_scroll.verticalScrollBar()
        self.assertGreater(rules_vsb.maximum(), 300)
        rules_vsb.setValue(280)
        self._flush_events()

        # 启停词条复选框不跳动
        cbs = lex_dlg.rules_container.findChildren(CompactCheckBox)
        self.assertGreater(len(cbs), 6)
        QTest.mouseClick(cbs[5], Qt.MouseButton.LeftButton)
        self._flush_events()
        self.assertEqual(rules_vsb.value(), 280)

        # 删除一条词条不跳底
        del_btns = [b for b in lex_dlg.rules_container.findChildren(QPushButton) if b.toolTip() == '删除规则']
        self.assertGreater(len(del_btns), 5)
        QTest.mouseClick(del_btns[4], Qt.MouseButton.LeftButton)
        self._flush_events()
        self.assertEqual(rules_vsb.value(), 280)

        # 切换筛选重置回顶部
        lex_dlg._set_filter('keep')
        self._flush_events()
        self.assertEqual(rules_vsb.value(), 0)

        # 接口配置弹窗：展开并收起高级选项/关闭测试卡片不产生意外跳底
        llm_dlg = StudioLLMConfigDialog(self.settings)
        self.addCleanup(self._dispose, llm_dlg)
        llm_dlg.resize(860, 520)
        llm_dlg.show()
        self._flush_events()
        llm_dlg._set_advanced_expanded(True, reveal=True)
        self._flush_events()
        llm_dlg.headers_edit.setFocus()
        self._flush_events()
        llm_dlg._set_advanced_expanded(False)
        self._flush_events()
        self.assertTrue(llm_dlg.advanced_card.isHidden())

    def test_navigator_tabular_font_enables_tnum_and_no_hinting(self):
        """左栏页码导航字体应启用等宽数字（tnum）与统一微调偏好，避免选中加粗时数字 1 变窄。"""
        for weight in (QFont.Weight.Normal, QFont.Weight.Medium, QFont.Weight.DemiBold):
            font = _tabular_font(13, weight)
            self.assertEqual(font.hintingPreference(), theme.FONT_HINTING)
            self.assertEqual(font.featureValue(theme.TABULAR_NUMBERS_TAG), 1)
            self.assertEqual(font.weight(), weight)

    def test_inline_pills_chips_and_checkboxes_optically_align_with_row_text(self):
        """StatusPill、页码跳转芯片与勾选框应自动锚定同行文字并启用统一字体特性。"""
        dlg = self._make_dialog(cache_identity='deck-optical-align-test')
        dlg.session.deck_rules = [
            LexiconRule(source='MAC-PHY', action='replace', target='麦克物理层', note='测试读法'),
        ]
        dlg._apply_lexicon_offline()
        dlg.resize(1200, 760)
        dlg.show()
        self._flush_events()

        # 左栏标题计数标签自动以“讲稿页面”作为同行文字参考，并具备统一微调与等宽数字特性
        count_pill = dlg.navigator.scope_label
        self.assertIsInstance(count_pill, StatusPill)
        self.assertTrue(getattr(count_pill, '_is_optical_inline_item', False))
        self.assertEqual(count_pill.font().hintingPreference(), theme.FONT_HINTING)
        self.assertEqual(count_pill.font().featureValue(theme.TABULAR_NUMBERS_TAG), 1)
        anchor, top_aligned = theme.find_row_text_anchor(count_pill)
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor.text(), '讲稿页面')
        self.assertFalse(top_aligned)

        # 过程页签多行任务标题旁的状态胶囊应顶对齐首行文字
        dlg.inspector.show_tab('process')
        dlg.inspector.start_process(
            '正在使用“朗读纠错与术语读法统一”场景处理全部讲稿页面，请稍候…',
            model='demo-model',
            total_steps=3,
        )
        self._flush_events()
        proc_anchor, proc_top = theme.find_row_text_anchor(dlg.inspector.proc_phase_pill)
        self.assertIs(proc_anchor, dlg.inspector.proc_stage)
        self.assertTrue(proc_top)

        # 读法面板中：页码跳转芯片与缓存胶囊应共同锚定“全稿 N 处”文字标签，规则勾选框应显式锚定原词标签
        dlg.inspector.show_tab('readings')
        dlg.inspector.set_word_reading_result(
            WordReadingResult(
                word='MAC-PHY',
                meaning='媒体访问控制与物理层接口',
                options=[ReadingOption(text='麦克物理层', style='直译读法', note='清晰')],
                from_cache=True,
            ),
        )
        self._flush_events()
        chips = dlg.inspector.readings_container.findChildren(InlineChipButton)
        self.assertEqual([c.text() for c in chips], ['P1', 'P3'])
        for chip in chips:
            self.assertEqual(chip.font().hintingPreference(), theme.FONT_HINTING)
            self.assertEqual(chip.font().featureValue(theme.TABULAR_NUMBERS_TAG), 1)
            self.assertTrue(getattr(chip, '_is_optical_inline_item', False))
            chip_anchor, _ = theme.find_row_text_anchor(chip)
            self.assertIsNotNone(chip_anchor)
            self.assertIn('全稿', chip_anchor.text())
        cache_pill = next(
            p for p in dlg.inspector.readings_container.findChildren(StatusPill)
            if p.text() == '缓存'
        )
        cache_anchor, _ = theme.find_row_text_anchor(cache_pill)
        self.assertIsNotNone(cache_anchor)
        self.assertIn('全稿', cache_anchor.text())

        rule_card = dlg.inspector.deck_rules_host.itemAt(0).widget()
        first_rule_row = rule_card.rows_layout.itemAt(0).widget()
        self.assertIs(first_rule_row.cb._anchor, first_rule_row.mapping.source_label)

        lex_dlg = LexiconManagerDialog([
            LexiconLibrary(
                name='测试词典',
                rules=[LexiconRule(source='MAC-PHY', action='replace', target='麦克物理层')],
            ),
        ])
        self.addCleanup(self._dispose, lex_dlg)
        lex_dlg.resize(900, 600)
        lex_dlg.show()
        self._flush_events()
        lex_group = lex_dlg.rules_layout.itemAt(0).widget()
        lex_row = lex_group.rows_layout.itemAt(0).widget()
        self.assertIs(lex_row.enabled_cb._anchor, lex_row.mapping_view.source_label)

    def test_inspector_tabs_fill_width_and_unified_choice_groups(self):
        """右栏选项卡等宽居中占满，各处分段切换统一风格、等宽对称并启用统一字体特性。"""
        dlg = self._make_dialog(cache_identity='deck-tabs-choice-test')
        dlg.resize(1220, 760)
        dlg.show()
        self._flush_events()

        # 右栏选项卡 3 项等宽占满整个标签栏宽度，并启用无微调与等宽数字
        tab_btns = [dlg.inspector.tabs._buttons[k] for k in ('suggestions', 'process', 'readings')]
        tab_widths = [btn.width() for btn in tab_btns]
        self.assertLessEqual(max(tab_widths) - min(tab_widths), 2)
        self.assertAlmostEqual(
            sum(tab_widths) + dlg.inspector.tabs._layout.spacing() * 2,
            dlg.inspector.tabs.width(),
            delta=2,
        )
        for btn in tab_btns:
            self.assertEqual(btn.font().hintingPreference(), theme.FONT_HINTING)
            self.assertEqual(btn.font().featureValue(theme.TABULAR_NUMBERS_TAG), 1)

        # 右栏建议范围切换等宽占满整栏宽度，且无待确认时自动隐藏批量操作栏
        scope_btns = [dlg.inspector.sug_scope_switch._buttons[k] for k in ('page', 'all')]
        self.assertLessEqual(abs(scope_btns[0].width() - scope_btns[1].width()), 2)
        self.assertAlmostEqual(
            scope_btns[0].width() + scope_btns[1].width() + dlg.inspector.sug_scope_switch._layout.spacing() + 6,
            dlg.inspector.sug_scope_switch.width(),
            delta=2,
        )
        self.assertTrue(dlg.inspector.sug_bulk_bar.isHidden())

        # 中栏视图切换统一使用 SubtleChoiceGroup，且 3 项等宽对称
        self.assertIsInstance(dlg.canvas.view_switch, SubtleChoiceGroup)
        view_btns = list(dlg.canvas.view_switch._buttons.values())
        self.assertEqual(len({b.width() for b in view_btns}), 1)
        for btn in view_btns:
            self.assertEqual(btn.font().hintingPreference(), theme.FONT_HINTING)
            self.assertEqual(btn.font().featureValue(theme.TABULAR_NUMBERS_TAG), 1)

        # 词典筛选与外部协作切换同样等宽对称
        lex_dlg = LexiconManagerDialog([LexiconLibrary(name='常用词典', rules=[])])
        self.addCleanup(self._dispose, lex_dlg)
        lex_dlg.resize(900, 560)
        lex_dlg.show()
        self._flush_events()
        self.assertEqual(len({b.width() for b in lex_dlg.filter_switch._buttons.values()}), 1)

        exch_dlg = ExternalExchangeDialog(
            dlg.document,
            sorted(dlg.session.checked_pages),
            dlg._current_scenario(),
            dlg._resolved_lexicon(),
        )
        self.addCleanup(self._dispose, exch_dlg)
        exch_dlg.resize(820, 560)
        exch_dlg.show()
        self._flush_events()
        self.assertEqual(len({b.width() for b in exch_dlg.mode_switch._buttons.values()}), 1)


class StudioTaskCancelTests(QtTestCase):
    def test_studio_tasks_emit_cancelled_instead_of_failed_after_interruption(self):
        from PySide6.QtTest import QSignalSpy

        from app.ai_studio.pipeline import ResponseParseError
        from app.ai_studio.prompts import find_scenario
        from tasks.ai_studio_task import StudioOptimizeTask, StudioWordReadingTask

        wtask = StudioWordReadingTask('OLED', {'base_url': 'https://example.invalid/v1', 'model': 'm'})
        cancelled_spy, failed_spy = QSignalSpy(wtask.cancelled_signal), QSignalSpy(wtask.failed)
        w_cancelled = [False]

        def fail_word(*_args, **_kwargs):
            w_cancelled[0] = True
            raise ResponseParseError('truncated', raw_text='{')

        with patch.object(wtask, 'isInterruptionRequested', side_effect=lambda: w_cancelled[0]), \
             patch('tasks.ai_studio_task.suggest_word_readings', side_effect=fail_word):
            wtask.run()
        self.assertEqual((cancelled_spy.count(), failed_spy.count()), (1, 0))

        otask = StudioOptimizeTask(
            ScriptDocument({1: '讲稿第一页。'}, '●'),
            [1],
            find_scenario('pronunciation'),
            resolve_lexicon([], []),
            {'base_url': 'https://example.invalid/v1', 'model': 'm'},
        )
        opt_failed, opt_summary = QSignalSpy(otask.failed), QSignalSpy(otask.finished_summary)
        o_cancelled = [False]

        def fail_opt(*_args, **_kwargs):
            o_cancelled[0] = True
            raise RuntimeError('connection reset')

        with patch.object(otask, 'isInterruptionRequested', side_effect=lambda: o_cancelled[0]), \
             patch('tasks.ai_studio_task.optimize_pages', side_effect=fail_opt):
            otask.run()
        self.assertEqual((opt_failed.count(), opt_summary.count()), (0, 1))
        summary = opt_summary.at(0)[0]
        self.assertTrue(summary['cancelled'])
        self.assertEqual(summary['total_pages'], 1)
        self.assertEqual(summary['cached_pages'], 0)
        self.assertNotIn('total', summary)
        self.assertNotIn('cached', summary)

        # 多页场景下先完成第 1 页（命中缓存并含保护词）再在第 2 页被取消，汇总须保留已完成计数与正确键名。
        otask2 = StudioOptimizeTask(
            ScriptDocument({1: '讲稿第一页。', 2: '讲稿第二页。'}, '●'),
            [1, 2],
            find_scenario('pronunciation'),
            resolve_lexicon([], []),
            {'base_url': 'https://example.invalid/v1', 'model': 'm'},
        )
        opt_failed2, opt_summary2 = QSignalSpy(otask2.failed), QSignalSpy(otask2.finished_summary)
        o_cancelled2 = [False]

        def partial_then_cancel(*_args, **kwargs):
            kwargs['on_page_ready'](1, [], True, ['OLED'])
            o_cancelled2[0] = True
            raise RuntimeError('cancelled mid-stream')

        with patch.object(otask2, 'isInterruptionRequested', side_effect=lambda: o_cancelled2[0]), \
             patch('tasks.ai_studio_task.optimize_pages', side_effect=partial_then_cancel):
            otask2.run()
        self.assertEqual((opt_failed2.count(), opt_summary2.count()), (0, 1))
        summary2 = opt_summary2.at(0)[0]
        self.assertEqual(summary2, {
            'total_pages': 2,
            'succeeded': 1,
            'failed': 0,
            'cached_pages': 1,
            'cancelled': True,
            'guarded_terms': ['OLED'],
            'skipped_edits': 0,
        })


if __name__ == '__main__':
    unittest.main()
