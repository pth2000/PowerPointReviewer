"""避免 Designer 页面与运行时卡片的同级文字出现字号、字重差异。"""

from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QWidget
from qfluentwidgets import (
    Action,
    CardWidget,
    ComboBox,
    FluentIcon,
    Flyout,
    FlyoutView,
    InfoBadge,
    MessageBox,
    PrimaryPushButton,
    RoundMenu,
    StrongBodyLabel,
    SubtitleLabel,
    TabBar,
    TeachingTip,
    TeachingTipView,
    ToolTip,
    setCustomStyleSheet,
)
from test_sync_playback import SyncPlaybackFixture

from ui import theme
from ui.icon_menu import IconMenu
from ui.pages.tools_page import ToolsInterface


class UiStyleTests(SyncPlaybackFixture):
    def setUp(self):
        super().setUp()
        self.tools = ToolsInterface(self.ctx, self.page)
        self.addCleanup(self.dispose_tools)

    def dispose_tools(self):
        self.tools.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    @staticmethod
    def style(label):
        label.ensurePolished()
        font = label.font()
        return font.pixelSize(), font.pointSizeF(), font.weight()

    def test_designer_and_dynamic_card_titles_share_the_same_type_style(self):
        reference = self.style(self.settings.engineSelectPathLabel)
        self.assertEqual(reference, (-1, 10, QFont.Weight.Bold))
        for page in (self.settings.importWidget, *self.settings.preference_sections, self.tools):
            for label in page.findChildren(StrongBodyLabel):
                with self.subTest(text=label.text()):
                    self.assertEqual(self.style(label), reference)
        for label in (self.page.notesPathLabel_5, self.page.notesPathShowLabel):
            self.assertEqual(self.style(label), reference)

    def test_about_cards_keep_the_existing_compact_title_style(self):
        reference = self.style(self.settings.versionShowLabel)
        self.assertEqual(reference, (-1, 9, QFont.Weight.Bold))
        titles = [label for label in self.settings.findChildren(StrongBodyLabel)
                  if label.text() in ('自动检查更新', '使用指引', '运行日志')]
        self.assertEqual(len(titles), 3)
        for label in (*titles, self.settings.copyrightShowLabel):
            self.assertEqual(self.style(label), reference)

    def assert_settings_order(self):
        settings = self.settings
        layout = settings.verticalLayout_2
        layouts = [layout, *(section.layout() for section in settings.preference_sections)]
        sections = [current.itemAt(i).widget().text() for current in layouts
                    for i in range(current.count())
                    if isinstance(current.itemAt(i).widget(), SubtitleLabel)]
        self.assertEqual(sections, ['配音设置', '讲稿与播放', '放映控制', '外观'])
        self.assertEqual(settings.SubtitleLabel_2.text(), '关于与帮助')
        cards = [settings.CardWidget_5, settings._preview_text_card, settings.CardWidget_4,
                 settings.resume_session_switch.parentWidget(), settings.script_comments_switch.parentWidget(),
                 settings.animation_check_switch.parentWidget(), settings.countdown_card, settings.hotkey_card,
                 settings.presentation_preference_combo.parentWidget(), settings.sync_playback_switch.parentWidget(),
                 settings.page_turn_card, settings.slideshow_preferences_card,
                 settings.theme_mode_combo.parentWidget(), settings.ui_font_combo.parentWidget()]
        ordered_cards = [current.itemAt(i).widget() for current in layouts
                         for i in range(current.count())
                         if isinstance(current.itemAt(i).widget(), CardWidget)]
        indices = [ordered_cards.index(card) for card in cards]
        self.assertTrue(all(index >= 0 for index in indices))
        self.assertEqual(indices, sorted(set(indices)))
        if settings._voice_card is not None:
            self.assertLess(layout.indexOf(settings._voice_card), layout.indexOf(settings._preview_text_card))
        about_cards = [settings.importCardWidget_2, settings.auto_update_card,
                       settings.usage_guide_card, settings.log_card, settings.importCardWidget]
        about = settings.verticalLayout_6
        self.assertEqual([about.itemAt(i).widget() for i in range(about.count())
                          if isinstance(about.itemAt(i).widget(), CardWidget)], about_cards)
        for card in about_cards:
            self.assertEqual(layout.indexOf(card), -1)

    def test_workflow_categories_and_order_survive_engine_switches(self):
        self.assert_settings_order()
        with patch.object(self.ctx.tts_engine, 'get_voices_list', return_value=['zh-CN-XiaoxiaoNeural']):
            for index in (0, 1):
                self.settings.engineSelectComboBox.setCurrentIndex(index)
                self.assert_settings_order()

    def test_guide_buttons_keep_their_signals_after_moving_to_about(self):
        beginner = QSignalSpy(self.settings.usage_guide_requested)
        advanced = QSignalSpy(self.settings.advanced_guide_requested)
        self.settings.usage_guide_button.click()
        self.settings.advanced_guide_button.click()
        self.assertEqual(beginner.count(), 1)
        self.assertEqual(advanced.count(), 1)

    def test_slideshow_titles_match_independent_setting_titles(self):
        titles = self.settings.slideshow_preferences_card.findChildren(StrongBodyLabel)
        self.assertEqual(len(titles), 5)
        for label in titles:
            self.assertEqual(self.style(label), self.style(self.settings.engineSelectPathLabel))
        compact_titles = self.settings.compact_mode_card.findChildren(StrongBodyLabel)
        self.assertEqual(len(compact_titles), 3)
        for label in compact_titles:
            self.assertEqual(self.style(label), self.style(self.settings.engineSelectPathLabel))

    def test_font_family_changes_preserve_title_and_body_hierarchy(self):
        labels = (self.page.notesPathShowLabel, self.page.statusLabel,
                  self.settings.engineSelectPathLabel, self.settings.versionShowLabel,
                  self.settings.SubtitleLabel)
        before = [self.style(label) for label in labels]
        theme.apply_font('')
        self.assertEqual([self.style(label) for label in labels], before)
        self.assertEqual(self.qt.font().hintingPreference(), theme.FONT_HINTING)
        self.assertEqual(self.qt.font().featureValue(theme.TABULAR_NUMBERS_TAG), 1)
        created = StrongBodyLabel('新建标题', self.settings)
        self.addCleanup(created.deleteLater)
        for label in (*labels, created):
            self.assertEqual(label.font().hintingPreference(), theme.FONT_HINTING)
            self.assertEqual(label.font().featureValue(theme.TABULAR_NUMBERS_TAG), 1)

    def test_designer_sources_declare_the_same_roles_as_runtime_widgets(self):
        root = Path(__file__).resolve().parent.parent
        for filename, page, names in (
            ('Ui_mainwindow.ui', self.page,
             ('notesPathLabel_5', 'notesPathShowLabel')),
            ('settingInterface.ui', self.settings,
             ('engineSelectPathLabel', 'savePathLabel', 'versionShowLabel', 'copyrightShowLabel')),
        ):
            tree = ET.parse(root / filename)
            for name in names:
                with self.subTest(filename=filename, name=name):
                    source = tree.find(f".//widget[@name='{name}']")
                    self.assertEqual(source.get('class'), 'QLabel')
                    label = getattr(page, name)
                    self.assertIs(type(label), QLabel)
                    css = source.find("property[@name='styleSheet']/string").text
                    self.assertIn(f'font-size: {int(self.style(label)[1])}pt;', css)
                    self.assertIn('font-weight: 700;', css)

    def test_fluent_popups_use_pixel_aligned_drop_shadows(self):
        theme.apply_theme('light', theme.DEFAULT_COLOR)

        menu = RoundMenu(parent=self.settings)
        icon_menu = IconMenu(parent=self.settings)
        combo = ComboBox(self.settings)
        combo_menu = combo._createComboMenu()
        msg_box = MessageBox('标题', '正文', self.settings)
        tooltip = ToolTip('提示内容', self.settings)
        flyout = Flyout(FlyoutView('标题', '内容'), self.settings, isDeleteOnClose=False)
        tip = TeachingTip(TeachingTipView(title='标题', content='内容'), self.settings, duration=-1, isDeleteOnClose=False)
        tabs = TabBar(self.settings)
        tabs.addTab('tab-1', '标签一')
        tab = tabs.tab('tab-1')
        for widget in (menu, icon_menu, combo_menu, combo, msg_box, tooltip, flyout, tip, tabs):
            self.addCleanup(widget.deleteLater)

        targets = (
            menu.view,
            icon_menu.view,
            combo_menu.view,
            msg_box.widget,
            tooltip.container,
            flyout.view,
            tip.bubble,
            tab,
        )
        for target in targets:
            with self.subTest(target=type(target).__name__):
                self.assertIsInstance(target.graphicsEffect(), theme.AlignedDropShadowEffect)
        self.assertIs(tooltip.shadowEffect, tooltip.container.graphicsEffect())
        self.assertIs(tab.shadowEffect, tab.graphicsEffect())

        # 直接挂载原生 QGraphicsDropShadowEffect 的控件在装配样式时也会被升级并保留参数。
        manual = QWidget(self.settings)
        self.addCleanup(manual.deleteLater)
        raw = QGraphicsDropShadowEffect(manual)
        raw.setBlurRadius(24)
        raw.setOffset(2, 6)
        raw.setColor(QColor(10, 20, 30, 80))
        manual.setGraphicsEffect(raw)
        manual.ensurePolished()
        upgraded = manual.graphicsEffect()
        self.assertIsInstance(upgraded, theme.AlignedDropShadowEffect)
        self.assertEqual(upgraded.blurRadius(), 24)
        self.assertEqual(upgraded.offset(), QPoint(2, 6))
        self.assertEqual(upgraded.color(), QColor(10, 20, 30, 80))

    def test_aligned_shadow_snaps_origin_to_physical_pixels_under_fractional_dpi(self):
        theme.apply_theme('light', theme.DEFAULT_COLOR)
        host = QWidget()
        host.resize(400, 300)
        child = QWidget(host)
        child.setGeometry(13, 15, 148, 98)
        effect = theme.AlignedDropShadowEffect(host)
        effect.setBlurRadius(30)
        effect.setOffset(0, 8)
        child.setGraphicsEffect(effect)
        child.ensurePolished()
        self.addCleanup(host.deleteLater)

        local_rect = QRectF(0, 0, 148, 98)
        window_rect = QRectF(13, 15, 148, 98)
        base_local = QGraphicsDropShadowEffect.boundingRectFor(effect, local_rect)

        for dpr in (1.25, 1.5, 1.75, 2.25):
            with self.subTest(dpr=dpr), patch.object(child, 'devicePixelRatioF', return_value=dpr):
                local_bounds = effect.boundingRectFor(local_rect)
                window_bounds = effect.boundingRectFor(window_rect)
                # 窗口坐标系下的离屏缓冲起点乘以 dpr 必须落到整数物理像素。
                win_x = (13 + local_bounds.left()) * dpr
                win_y = (15 + local_bounds.top()) * dpr
                self.assertAlmostEqual(win_x, round(win_x), places=6)
                self.assertAlmostEqual(win_y, round(win_y), places=6)
                # 局部坐标与窗口坐标返回的外扩量保持一致，避免脏区域裁剪偏移。
                self.assertEqual(local_bounds.translated(13, 15), window_bounds)
                # 只向外扩展不收缩原有投影区域。
                self.assertLessEqual(local_bounds.left(), base_local.left())
                self.assertLessEqual(local_bounds.top(), base_local.top())
                self.assertEqual(local_bounds.right(), base_local.right())
                self.assertEqual(local_bounds.bottom(), base_local.bottom())

        for dpr in (1.0, 2.0):
            with self.subTest(integer_dpr=dpr), patch.object(child, 'devicePixelRatioF', return_value=dpr):
                self.assertEqual(effect.boundingRectFor(local_rect), base_local)

        # ToolTip 把外层窗口作为 effect.parent()，未 polish 前也应解析到 container 并对齐像素。
        tooltip = ToolTip('测试提示', self.settings)
        self.addCleanup(tooltip.deleteLater)
        tip_effect = tooltip.container.graphicsEffect()
        self.assertIsInstance(tip_effect, theme.AlignedDropShadowEffect)
        with patch.object(tooltip.container, 'devicePixelRatioF', return_value=1.25):
            origin = tooltip.container.mapTo(tooltip.container.window(), QPoint())
            tip_bounds = tip_effect.boundingRectFor(QRectF(0, 0, 120, 32))
            self.assertAlmostEqual((origin.x() + tip_bounds.left()) * 1.25,
                                   round((origin.x() + tip_bounds.left()) * 1.25), places=6)
            self.assertAlmostEqual((origin.y() + tip_bounds.top()) * 1.25,
                                   round((origin.y() + tip_bounds.top()) * 1.25), places=6)

    def test_round_menu_clear_removes_separators_and_aligns_mixed_icons(self):
        theme.apply_theme('light', theme.DEFAULT_COLOR)
        menu = RoundMenu(parent=self.settings)
        self.addCleanup(menu.deleteLater)

        detached = Action('旧选项')
        menu.addAction(detached)
        menu.addSeparator()
        menu.addAction(Action(FluentIcon.SETTING, '管理'))
        self.assertEqual(menu.view.count(), 3)

        # 多次 clear + 重建不得残留旧分隔线、尺寸不逐次膨胀，且旧动作后续修改文本不会触发空项异常。
        sizes = []
        for active_index in (1, 0, 1, 0):
            menu.clear()
            self.assertEqual(menu.view.count(), 0)
            detached.setText('已移除动作的更新')
            for idx, title in enumerate(('第一项', '第二项')):
                if idx == active_index:
                    menu.addAction(Action(FluentIcon.ACCEPT, title))
                else:
                    menu.addAction(Action(title))
            menu.addSeparator()
            menu.addAction(Action(FluentIcon.SETTING, '管理'))
            sizes.append(menu.size())

            self.assertEqual(menu.view.count(), 4)
            decorations = [menu.view.item(i).data(Qt.ItemDataRole.DecorationRole) for i in range(4)]
            self.assertNotEqual(decorations[0], 'seperator')
            self.assertNotEqual(decorations[1], 'seperator')
            self.assertEqual(decorations[2], 'seperator')
            # 即使第一项无图标、后续项有图标，所有动作项也应统一补齐图标槽和前缀空格。
            for row in (0, 1, 3):
                item = menu.view.item(row)
                self.assertFalse(item.icon().isNull())
                self.assertTrue(item.text().startswith(' '))
        self.assertEqual(len(set(sizes)), 1)

        # 长条目清空后重建为短条目时，菜单宽度应回缩而非锁死在旧宽度。
        menu.clear()
        menu.addAction(Action('这是一条非常非常长的测试菜单项用于撑大宽度 1234567890'))
        menu.addSeparator()
        wide_width = menu.width()
        menu.clear()
        menu.addAction(Action('短项'))
        menu.addSeparator()
        self.assertLess(menu.width(), wide_width)

        # 自定义控件条目不会被图标槽补齐覆盖尺寸或文字。
        menu.clear()
        custom = QLabel('自定义头部')
        custom.resize(120, 36)
        menu.addWidget(custom, selectable=False)
        menu.addAction(Action('普通项'))
        menu.addAction(Action(FluentIcon.ACCEPT, '带图标项'))
        self.assertEqual(menu.view.item(0).sizeHint().height(), 36)
        self.assertEqual(menu.view.item(0).text(), '')
        self.assertTrue(menu.view.item(1).text().startswith(' '))
        self.assertFalse(menu.view.item(1).icon().isNull())

    def test_tools_page_ai_studio_entry_matches_audio_review_primary_button(self):
        audio_buttons = self.tools.audio_review_card.findChildren(PrimaryPushButton)
        studio_buttons = self.tools.ai_studio_card.findChildren(PrimaryPushButton)
        self.assertEqual([btn.text() for btn in audio_buttons], ['打开面板'])
        self.assertEqual([btn.text() for btn in studio_buttons], ['打开工作台'])

    def test_optical_inline_alignment_and_patched_info_badge(self):
        theme.apply_theme('light', theme.DEFAULT_COLOR)
        # 幂等应用补丁后，行内 InfoBadge 会保留垂直光学余量，并自动以同行文字标签为锚点。
        theme.patch_fluent_badges()
        host = QWidget()
        self.addCleanup(host.deleteLater)
        row = QHBoxLayout(host)
        title = StrongBodyLabel('更新讲稿', host)
        help_icon = theme.make_help_icon('说明', host)
        badge = InfoBadge.warning('已编辑讲稿', host)
        badge.setCustomBackgroundColor('#fff3db', '#44381f')
        setCustomStyleSheet(badge, 'InfoBadge { color: #86590b; }', 'InfoBadge { color: #efcd8e; }')
        row.addWidget(title)
        row.addWidget(help_icon)
        row.addWidget(badge)
        host.show()
        self.qt.processEvents()

        self.assertGreaterEqual(badge.sizeHint().height(), 22)
        anchor, top_aligned = theme.find_row_text_anchor(badge)
        self.assertIs(anchor, title)
        self.assertFalse(top_aligned)

        target_y = theme.row_optical_center_y(badge)
        expected_y = theme.widget_text_ink_center_y(title) + float(title.y() - badge.y())
        self.assertIsNotNone(target_y)
        self.assertAlmostEqual(target_y, expected_y, places=3)

        # 多行折行标签配合 AlignTop 行内项时，应锚定首行文字视觉中心而非整段中点。
        wrap_host = QWidget()
        self.addCleanup(wrap_host.deleteLater)
        wrap_host.resize(260, 120)
        wrap_row = QHBoxLayout(wrap_host)
        wrapped_label = QLabel('这是一段足够长会自动换行的多行状态说明文字，用来验证首行对齐行为。', wrap_host)
        wrapped_label.setWordWrap(True)
        top_badge = InfoBadge.info('连接中', wrap_host)
        wrap_row.addWidget(wrapped_label, 1)
        wrap_row.addWidget(top_badge, 0, Qt.AlignmentFlag.AlignTop)
        wrap_host.show()
        self.qt.processEvents()

        wrap_anchor, wrap_top = theme.find_row_text_anchor(top_badge)
        self.assertIs(wrap_anchor, wrapped_label)
        self.assertTrue(wrap_top)
        first_line_y = theme.widget_text_ink_center_y(wrapped_label, first_line=True)
        full_block_y = theme.widget_text_ink_center_y(wrapped_label, first_line=False)
        self.assertLess(first_line_y, full_block_y)
        self.assertAlmostEqual(
            theme.row_optical_center_y(top_badge),
            first_line_y + float(wrapped_label.y() - top_badge.y()),
            places=3,
        )

        # draw_centered_text 按字形 tightBoundingRect 与 horizontalAdvance 计算水平与视觉垂直居中基线。
        image = QImage(120, 40, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        font = QFont(host.font())
        font.setPixelSize(12)
        painter.setFont(font)
        painter.setPen(QColor('#000000'))
        target_rect = QRectF(10.0, 10.0, 100.0, 20.0)
        drawn: list[tuple[QPointF, str]] = []
        orig_draw_text = painter.drawText

        def _record_draw_text(point, text):
            drawn.append((QPointF(point), text))
            orig_draw_text(point, text)

        with patch.object(painter, 'drawText', side_effect=_record_draw_text):
            theme.draw_centered_text(painter, target_rect, '')
            self.assertEqual(drawn, [])
            theme.draw_centered_text(painter, target_rect, '待确认 1')
        painter.end()

        self.assertEqual(len(drawn), 1)
        metrics = QFontMetricsF(font)
        tbr = metrics.tightBoundingRect('待确认 1')
        expected_x = target_rect.center().x() - metrics.horizontalAdvance('待确认 1') / 2.0
        expected_y = target_rect.center().y() - tbr.center().y()
        self.assertAlmostEqual(drawn[0][0].x(), expected_x, places=3)
        self.assertAlmostEqual(drawn[0][0].y(), expected_y, places=3)

        # 浅色与深色模式下绘制补丁后的 InfoBadge 不异常。
        self.assertFalse(badge.grab().isNull())
        theme.apply_theme('dark', theme.DEFAULT_COLOR)
        self.qt.processEvents()
        self.assertFalse(badge.grab().isNull())
        theme.apply_theme('light', theme.DEFAULT_COLOR)
        self.qt.processEvents()

    def test_fluent_styles_retain_app_owned_qstyle_instances(self):
        import sys

        from qfluentwidgets import PlainTextEdit
        from qfluentwidgets.common import style_sheet as fluent_style_sheet
        from shiboken6 import isValid, ownedByPython

        menu = IconMenu()
        self.addCleanup(menu.deleteLater)
        fusion = theme._SHARED_FACTORY_STYLES.get('fusion')
        self.assertIsNotNone(fusion)
        self.assertTrue(isValid(fusion))
        self.assertIs(fusion.parent(), self.qt)
        self.assertFalse(ownedByPython(fusion))

        editor = PlainTextEdit()
        self.addCleanup(editor.deleteLater)
        qt_version = getattr(fluent_style_sheet, 'QT_VERSION', (0, 0, 0))
        if sys.platform == 'win32' and qt_version >= (6, 8, 0):
            vista = theme._SHARED_FACTORY_STYLES.get('windowsvista')
            self.assertIsNotNone(vista)
            self.assertTrue(isValid(vista))
            self.assertIs(vista.parent(), self.qt)
            self.assertFalse(ownedByPython(vista))
