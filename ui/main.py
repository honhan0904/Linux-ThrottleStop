#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TSLinux — Material 3 interface (Flet / Flutter).

Run from a source checkout:   pip install flet==0.28.3
                              sudo -E python3 ui/main.py            (real CPU, needs root)
                              TSLINUX_SIMULATE=1 python3 ui/main.py (simulated i7-8750H)
"""
import os
import sys
import time
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (HERE, os.path.dirname(HERE), "/opt/tslinux"):
    if os.path.exists(os.path.join(_p, "tslinux.py")):
        sys.path.insert(0, _p)
        break

import flet as ft  # noqa: E402
import tslinux as ts  # noqa: E402

SEEDS = [("teal", "Xanh ngọc"), ("indigo", "Chàm"), ("blue", "Xanh dương"), ("green", "Xanh lá"),
         ("deeppurple", "Tím"), ("orange", "Cam"), ("red", "Đỏ"), ("pink", "Hồng")]
THEME_MODES = {"system": ft.ThemeMode.SYSTEM, "light": ft.ThemeMode.LIGHT, "dark": ft.ThemeMode.DARK}
DUTIES = ["%.1f" % (i * 12.5) for i in range(8, 0, -1)]
EPP_HINT = [(0, "Hiệu năng tối đa"), (64, "Thiên hiệu năng"), (128, "Cân bằng hiệu năng"),
            (192, "Cân bằng tiết kiệm"), (255, "Tiết kiệm tối đa")]
INDICATORS = [("prochot", "PROCHOT"), ("edp", "EDP OTHER"), ("pl1", "PL1"), ("pl2", "PL2"),
              ("ps", "PWR SAVER"), ("alarm", "ALARM")]
NAV = [("Tổng quan", ft.Icons.DASHBOARD_OUTLINED, ft.Icons.DASHBOARD),
       ("Điều chỉnh", ft.Icons.TUNE_OUTLINED, ft.Icons.TUNE),
       ("Undervolt", ft.Icons.BOLT_OUTLINED, ft.Icons.BOLT),
       ("Power Limit", ft.Icons.POWER_OUTLINED, ft.Icons.POWER),
       ("Voltage", ft.Icons.SHOW_CHART_OUTLINED, ft.Icons.SHOW_CHART),
       ("Limits", ft.Icons.WARNING_AMBER_OUTLINED, ft.Icons.WARNING_AMBER),
       ("C-States", ft.Icons.BEDTIME_OUTLINED, ft.Icons.BEDTIME),
       ("TS Bench", ft.Icons.TIMER_OUTLINED, ft.Icons.TIMER),
       ("Cài đặt", ft.Icons.SETTINGS_OUTLINED, ft.Icons.SETTINGS)]


def fw(x):
    return "–" if x is None else "%.1f W" % x


def num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def first(sel, default=None):
    """SegmentedButton.selected may be a set, a list or a JSON-ish string depending on the event."""
    if isinstance(sel, (set, list, tuple)):
        return next(iter(sel), default)
    if isinstance(sel, str) and sel:
        return sel.strip('[]"\' ').split(",")[0].strip('"\' ')
    return default


class UI:
    def __init__(self, page, ctl, simulate, start_loop=True):
        self.page = page
        self.ctl = ctl
        self.sim = simulate
        self.alive = True
        self._loading = False
        self._last_toast = (None, 0.0)
        self._n = 0
        self._table_more = None
        self.c = ts.Controller(ctl, simulate, notify=self.notify)
        self.c.on_profile_changed = self.on_profile_changed
        self.c.on_hotkey_show = self.toggle_window
        self.c.on_turned = self.update_power_button
        self.o = self.c.opts
        if os.environ.get("TSLINUX_THEME") in THEME_MODES:  # for screenshots / testing
            self.o["theme_mode"] = os.environ["TSLINUX_THEME"]
        self.setup_page()
        self.build()
        self.load_profile()
        self.c.start()
        self.update_power_button()
        sv = os.environ.get("TSLINUX_START_VIEW", "")
        if sv.isdigit() and int(sv) < len(self.views):
            self.rail.selected_index = int(sv)
            self.on_nav(type("E", (), {"control": self.rail})())
        if start_loop:
            threading.Thread(target=self.loop, daemon=True).start()

    # ================================================================ page
    def setup_page(self):
        p = self.page
        p.title = "%s %s" % (ts.APP, ts.VERSION)
        p.padding = 0
        p.spacing = 0
        p.window.width = 1320
        p.window.height = 860
        p.window.min_width = 980
        p.window.min_height = 640
        p.window.always_on_top = bool(self.o["on_top"])
        p.window.prevent_close = True
        p.window.on_event = self.on_window_event
        if self.o["start_minimized"]:
            p.window.minimized = True
        self.apply_theme()

    def apply_theme(self):
        seed = self.o.get("seed", "teal")
        self.page.theme = ft.Theme(color_scheme_seed=seed, use_material3=True)
        self.page.dark_theme = ft.Theme(color_scheme_seed=seed, use_material3=True)
        self.page.theme_mode = THEME_MODES.get(self.o.get("theme_mode", "system"), ft.ThemeMode.SYSTEM)

    def on_window_event(self, e):
        kind = str(getattr(e, "data", "") or getattr(e, "type", "")).lower()
        if kind.endswith("close"):
            if self.o["minimize_on_close"]:
                self.page.window.minimized = True
                self.page.update()
            else:
                self.exit_app()

    def exit_app(self, e=None):
        self.alive = False
        self.c.close()
        self.page.window.destroy()

    def toggle_window(self):
        w = self.page.window
        w.minimized = not w.minimized
        if not w.minimized:
            w.to_front()
        self.page.update()

    def notify(self, msg, warn=False):
        self.status_text.value = msg
        self.status_text.color = ft.Colors.ERROR if warn else ft.Colors.ON_SURFACE_VARIANT
        last, t = self._last_toast
        if msg != last or time.time() - t > 5:
            self._last_toast = (msg, time.time())
            self.page.open(ft.SnackBar(ft.Text(msg), show_close_icon=True,
                                       duration=6000 if warn else 3000))
        self.page.update()

    def confirm(self, title, text, on_yes):
        dlg = ft.AlertDialog(modal=True, title=ft.Text(title), content=ft.Text(text))

        def yes(e):
            self.page.close(dlg)
            on_yes()

        def no(e):
            self.page.close(dlg)
        dlg.actions = [ft.TextButton("Hủy", on_click=no), ft.FilledButton("Đồng ý", on_click=yes)]
        self.page.open(dlg)

    # ============================================================ helpers
    @staticmethod
    def title(text, icon=None, sub=None):
        row = []
        if icon:
            row.append(ft.Icon(icon, color=ft.Colors.PRIMARY, size=22))
        row.append(ft.Text(text, theme_style=ft.TextThemeStyle.TITLE_MEDIUM, weight=ft.FontWeight.W_600))
        if sub:
            row.append(ft.Text(sub, theme_style=ft.TextThemeStyle.BODY_SMALL, color=ft.Colors.ON_SURFACE_VARIANT))
        return ft.Row(row, spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    def card(self, text, icon, controls, sub=None, col=None, expand=False):
        c = ft.Card(content=ft.Container(ft.Column([self.title(text, icon, sub)] + controls, spacing=12),
                                         padding=ft.padding.all(18)), elevation=1, expand=expand)
        return ft.Container(c, col=col) if col else c

    @staticmethod
    def view(heading, desc, controls):
        head = ft.Column([ft.Text(heading, theme_style=ft.TextThemeStyle.HEADLINE_SMALL, weight=ft.FontWeight.W_600),
                          ft.Text(desc, theme_style=ft.TextThemeStyle.BODY_MEDIUM, color=ft.Colors.ON_SURFACE_VARIANT)],
                         spacing=2)
        return ft.Column([head] + controls, spacing=16, scroll=ft.ScrollMode.AUTO, expand=True)

    @staticmethod
    def muted(text, size=None):
        return ft.Text(text, theme_style=ft.TextThemeStyle.BODY_SMALL, color=ft.Colors.ON_SURFACE_VARIANT, size=size)

    def stat(self, icon, label, col):
        value = ft.Text("–", theme_style=ft.TextThemeStyle.HEADLINE_MEDIUM, weight=ft.FontWeight.W_600)
        sub = self.muted("")
        bar = ft.ProgressBar(value=0, bar_height=6)
        box = ft.Card(content=ft.Container(ft.Column([
            ft.Row([ft.Icon(icon, color=ft.Colors.PRIMARY, size=20), self.muted(label)], spacing=8),
            value, bar, sub], spacing=6), padding=18), elevation=1)
        return ft.Container(box, col=col), value, sub, bar

    def switch_tile(self, title, sub, value=False, on_change=None, icon=None):
        sw = ft.Switch(value=value, on_change=on_change)
        tile = ft.ListTile(leading=ft.Icon(icon) if icon else None, title=ft.Text(title),
                           subtitle=ft.Text(sub) if sub else None, trailing=sw, content_padding=ft.padding.only(left=4))
        return tile, sw

    @staticmethod
    def badge(text):
        return ft.Container(ft.Text(text, size=11, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT),
                            padding=ft.padding.symmetric(horizontal=10, vertical=4), border_radius=12,
                            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST)

    @staticmethod
    def set_badge(b, on, alert=True):
        b.bgcolor = (ft.Colors.ERROR if alert else ft.Colors.PRIMARY) if on else ft.Colors.SURFACE_CONTAINER_HIGHEST
        b.content.color = (ft.Colors.ON_ERROR if alert else ft.Colors.ON_PRIMARY) if on else ft.Colors.ON_SURFACE_VARIANT

    # ============================================================== build
    def build(self):
        p = self.page
        self.profile_seg = ft.SegmentedButton(
            segments=[ft.Segment(value=str(i), label=ft.Text(self.c.cfg["profiles"][i]["name"])) for i in range(4)],
            selected={str(self.c.cfg["active_profile"])}, allow_multiple_selection=False, show_selected_icon=False,
            on_change=self.on_profile_seg)
        self.power_btn = ft.FilledButton("Turn On", icon=ft.Icons.POWER_SETTINGS_NEW, on_click=lambda e: self.c.toggle_on())
        self.theme_btn = ft.IconButton(icon={"system": ft.Icons.BRIGHTNESS_AUTO, "light": ft.Icons.LIGHT_MODE,
                                             "dark": ft.Icons.DARK_MODE}.get(self.o.get("theme_mode"), ft.Icons.BRIGHTNESS_AUTO),
                                       tooltip="Giao diện: theo hệ thống / sáng / tối", on_click=self.cycle_theme)
        p.appbar = ft.AppBar(
            leading=ft.Container(ft.Icon(ft.Icons.SPEED, color=ft.Colors.PRIMARY), padding=ft.padding.only(left=16)),
            leading_width=48,
            title=ft.Column([ft.Text("TSLinux", weight=ft.FontWeight.W_700, size=18),
                             ft.Text(self.ctl.model, size=12, color=ft.Colors.ON_SURFACE_VARIANT)], spacing=0),
            actions=[self.profile_seg, ft.Container(width=12), self.theme_btn, ft.Container(width=4),
                     ft.Container(self.power_btn, padding=ft.padding.only(right=16))],
            bgcolor=ft.Colors.with_opacity(0.06, ft.Colors.PRIMARY), toolbar_height=64)

        self.views = [self.build_dashboard(), self.build_tune(), self.build_fivr(), self.build_tpl(),
                      self.build_voltage(), self.build_limits(), self.build_cstates(), self.build_bench(),
                      self.build_settings()]
        self.view_index = 0
        self.rail = ft.NavigationRail(
            selected_index=0, label_type=ft.NavigationRailLabelType.ALL, min_width=92, group_alignment=-0.9,
            destinations=[ft.NavigationRailDestination(icon=i, selected_icon=s, label=t) for t, i, s in NAV],
            on_change=self.on_nav, bgcolor=ft.Colors.with_opacity(0.03, ft.Colors.PRIMARY))
        self.content = ft.Container(self.views[0], expand=True, padding=ft.padding.symmetric(horizontal=28, vertical=20))

        self.badges = {k: self.badge(t) for k, t in INDICATORS}
        self.status_text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT, expand=True,
                                   overflow=ft.TextOverflow.ELLIPSIS, max_lines=1)
        self.bat_text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        status = ft.Container(
            ft.Row([*self.badges.values(), ft.Container(width=10), self.status_text, self.bat_text],
                   spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            padding=ft.padding.symmetric(horizontal=16, vertical=8), bgcolor=ft.Colors.with_opacity(0.06, ft.Colors.PRIMARY))
        p.add(ft.Column([ft.Row([self.rail, ft.VerticalDivider(width=1), self.content], expand=True, spacing=0),
                         status], expand=True, spacing=0))

    def on_nav(self, e):
        self.view_index = int(e.control.selected_index)
        self.content.content = self.views[self.view_index]
        if self.view_index == 2:
            self.fivr_read_hw()
        elif self.view_index == 3:
            self.tpl_read_hw()
        if self.c.last:
            self.refresh(self.c.last)
        self.page.update()

    def on_profile_seg(self, e):
        v = first(e.control.selected)
        if v is not None and int(v) != self.c.cfg["active_profile"]:
            self.c.switch_profile(int(v))

    def on_profile_changed(self):
        self.load_profile()
        self.page.update()

    def update_power_button(self):
        on = self.o["turned_on"]
        self.power_btn.text = "Turn Off" if on else "Turn On"
        self.power_btn.tooltip = "Đang áp dụng profile — bấm để tắt và khôi phục giá trị gốc" if on else \
            "Chưa áp dụng gì lên CPU — bấm để bật"
        self.power_btn.style = ft.ButtonStyle(bgcolor=ft.Colors.GREEN_700 if on else ft.Colors.RED_700,
                                              color=ft.Colors.WHITE)
        self.page.update()

    def cycle_theme(self, e):
        order = ["system", "light", "dark"]
        self.o["theme_mode"] = order[(order.index(self.o.get("theme_mode", "system")) + 1) % 3]
        self.theme_btn.icon = {"system": ft.Icons.BRIGHTNESS_AUTO, "light": ft.Icons.LIGHT_MODE,
                               "dark": ft.Icons.DARK_MODE}[self.o["theme_mode"]]
        self.apply_theme()
        self.c.save()
        self.page.update()

    # ========================================================= dashboard
    def build_dashboard(self):
        col = {"xs": 12, "sm": 6, "xl": 4, "xxl": 2}
        tiles = []
        self.st = {}
        for key, icon, label in (("temp", ft.Icons.THERMOSTAT, "Nhiệt độ CPU"), ("power", ft.Icons.BOLT, "Công suất gói"),
                                 ("freq", ft.Icons.SPEED, "Xung trung bình"), ("vid", ft.Icons.ELECTRIC_BOLT, "Điện áp (VID)"),
                                 ("c0", ft.Icons.DEVELOPER_BOARD, "Tải (C0%)"), ("gpu", ft.Icons.MEMORY, "GPU / Pin")):
            box, value, sub, bar = self.stat(icon, label, col)
            tiles.append(box)
            self.st[key] = (value, sub, bar)
        self.table = ft.DataTable(columns=[], rows=[], column_spacing=26, heading_row_height=40, data_row_min_height=34,
                                  data_row_max_height=34, horizontal_lines=ft.BorderSide(0.5, ft.Colors.OUTLINE_VARIANT))
        self.setup_table(bool(self.o["more_data"]))
        self.info_row = ft.Row([], wrap=True, spacing=8, run_spacing=8)
        self.pkg_line = self.muted("")
        return self.view("Tổng quan", "Theo dõi trực tiếp từng luồng CPU, công suất, nhiệt độ và điện áp.", [
            ft.ResponsiveRow(tiles, spacing=12, run_spacing=12),
            self.card("Từng luồng CPU", ft.Icons.VIEW_LIST, [
                self.pkg_line, ft.Row([self.table], scroll=ft.ScrollMode.AUTO)],
                sub="bật 'More Data' trong Điều chỉnh để xem VID và C-state"),
            self.card("Hệ thống", ft.Icons.INFO_OUTLINE, [self.info_row]),
        ])

    def setup_table(self, more):
        heads = ["CPU", "Core", "FID", "MHz", "C0%", "Mod", "°C", "Max"] + (["VID", "C3%", "C6%", "C7%"] if more else [])
        self.table.columns = [ft.DataColumn(ft.Text(h), numeric=True) for h in heads]
        self.table.rows = [ft.DataRow(cells=[ft.DataCell(ft.Text("")) for _ in heads]) for _ in self.ctl.cpus]
        self._table_more = more

    # ============================================================== tune
    def build_tune(self):
        c = self.ctl
        self.sw = {}
        self.sw_clock = ft.Switch(on_change=self.on_tune)
        self.dd_duty = ft.Dropdown(options=[ft.dropdown.Option(d, d + " %") for d in DUTIES], width=140,
                                   on_change=self.on_tune, label="Duty")
        self.sw_mult = ft.Switch(on_change=self.on_tune)
        hi = max(c.max_turbo, 45)
        self.sl_ratio = ft.Slider(min=c.min_ratio, max=hi, divisions=hi - c.min_ratio, label="×{value}",
                                  on_change=self.on_ratio_label, on_change_end=self.on_tune, expand=True)
        self.lb_ratio = ft.Text("", width=170, weight=ft.FontWeight.W_600)
        self.sw_ss = ft.Switch(on_change=self.on_tune)
        self.sl_epp = ft.Slider(min=0, max=255, divisions=255, label="{value}", on_change=self.on_epp_label,
                                on_change_end=self.on_tune, expand=True)
        self.lb_epp = ft.Text("", width=250, weight=ft.FontWeight.W_600)
        self.sw_ps = ft.Switch(on_change=self.on_tune)
        self.sl_ps = ft.Slider(min=5, max=95, divisions=18, label="{value}%", on_change=self.on_ps_label,
                               on_change_end=self.on_tune, expand=True)
        self.lb_ps = ft.Text("", width=130, weight=ft.FontWeight.W_600)

        def row(sw, title, sub, *rest):
            return ft.Column([ft.Row([ft.Column([ft.Text(title, weight=ft.FontWeight.W_500), self.muted(sub)],
                                                spacing=2, expand=True), sw]),
                              ft.Row(list(rest), vertical_alignment=ft.CrossAxisAlignment.CENTER)] if rest else
                             [ft.Row([ft.Column([ft.Text(title, weight=ft.FontWeight.W_500), self.muted(sub)],
                                                spacing=2, expand=True), sw])], spacing=4)

        clock = self.card("Xung nhịp", ft.Icons.SPEED, [
            row(self.sw_mult, "Set Multiplier", "Khóa xung tối đa = hệ số × 100 MHz (tự giới hạn HWP khi Speed Shift bật)",
                self.sl_ratio, self.lb_ratio),
            ft.Divider(height=1),
            row(self.sw_ss, "Speed Shift — EPP", "0 = hiệu năng, 255 = tiết kiệm. Min/Max chỉnh ở trang Undervolt",
                self.sl_epp, self.lb_epp),
            ft.Divider(height=1),
            row(self.sw_ps, "Power Saver", "Hạ về hệ số thấp nhất khi tải (C0%) thấp hơn ngưỡng", self.sl_ps, self.lb_ps),
            ft.Divider(height=1),
            row(self.sw_clock, "Clock Modulation", "Bóp hiệu năng theo % thời gian chạy", self.dd_duty),
        ], col={"xs": 12, "lg": 7})

        feats = []
        for key, title, sub, icon in (
                ("disable_turbo", "Disable Turbo", "Xung tối đa về mức gốc %.1f GHz" % (c.base_ratio / 10), ft.Icons.TRENDING_DOWN),
                ("bd_prochot", "BD PROCHOT", "Cho phép mainboard/GPU kéo xung CPU khi quá nhiệt", ft.Icons.THERMOSTAT_AUTO),
                ("speedstep", "SpeedStep", "Intel EIST — tự đổi xung theo tải", ft.Icons.STAIRS),
                ("c1e", "C1E", "Hạ điện áp khi CPU rảnh", ft.Icons.ECO)):
            tile, sw = self.switch_tile(title, sub, on_change=self.on_tune, icon=icon)
            self.sw[key] = sw
            feats.append(tile)
        cpu = self.card("Tính năng CPU", ft.Icons.MEMORY, feats, col={"xs": 12, "lg": 5})

        mon = []
        for key, title, sub, icon in (("more_data", "More Data", "Thêm cột VID, C3/C6/C7 vào bảng Tổng quan", ft.Icons.TABLE_ROWS),
                                      ("log_enabled", "Log File", "Ghi CSV mỗi chu kỳ (đường dẫn trong Cài đặt)", ft.Icons.DESCRIPTION),
                                      ("stop_data", "Stop Data", "Tạm dừng theo dõi để giảm tải", ft.Icons.PAUSE_CIRCLE)):
            tile, sw = self.switch_tile(title, sub, value=bool(self.o[key]), icon=icon,
                                        on_change=lambda e, k=key: self.on_option_switch(k, e.control.value))
            self.sw["opt_" + key] = sw
            mon.append(tile)
        monitor = self.card("Theo dõi", ft.Icons.MONITOR_HEART, mon, col={"xs": 12, "lg": 5})
        return self.view("Điều chỉnh", "Thay đổi được áp dụng ngay khi TSLinux đang bật (Turn On) và lưu vào profile hiện tại.",
                         [ft.ResponsiveRow([clock, cpu, monitor], spacing=12, run_spacing=12)])

    def on_ratio_label(self, e=None):
        r = int(self.sl_ratio.value or 0)
        self.lb_ratio.value = "×%d  =  %.1f GHz" % (r, r / 10.0)
        if e:
            self.page.update()

    def on_epp_label(self, e=None):
        v = int(self.sl_epp.value or 0)
        hint = min(EPP_HINT, key=lambda h: abs(h[0] - v))[1]
        self.lb_epp.value = "%d · %s" % (v, hint)
        if e:
            self.page.update()

    def on_ps_label(self, e=None):
        self.lb_ps.value = "C0 < %d%%" % int(self.sl_ps.value or 0)
        if e:
            self.page.update()

    def on_option_switch(self, key, value):
        self.o[key] = bool(value)
        if key == "stop_data":
            self.c.mon.prev = None
        if key == "log_enabled" and not value and self.c.log_fh:
            self.c.log_fh.close()
            self.c.log_fh = None
        if key == "more_data" and self.c.last:
            self.refresh(self.c.last)
        self.c.save()
        self.page.update()

    def on_tune(self, e=None):
        if self._loading:
            return
        with self.c.lock:
            p = self.c.prof()
            p["clock_mod"]["enabled"] = bool(self.sw_clock.value)
            p["clock_mod"]["duty"] = num(self.dd_duty.value, 100.0)
            p["set_multiplier"]["enabled"] = bool(self.sw_mult.value)
            p["set_multiplier"]["ratio"] = int(self.sl_ratio.value)
            p["speed_shift"]["enabled"] = bool(self.sw_ss.value)
            p["speed_shift"]["epp"] = int(self.sl_epp.value)
            p["power_saver"]["enabled"] = bool(self.sw_ps.value)
            p["power_saver"]["c0"] = float(int(self.sl_ps.value))
            for k in ("disable_turbo", "bd_prochot", "speedstep", "c1e"):
                p[k] = bool(self.sw[k].value)
        self.c.commit()
        self.page.update()

    # ============================================================== FIVR
    def build_fivr(self):
        self.fv = {}
        self.sw_fivr = ft.Switch(label="Bật điều khiển điện áp cho profile này")
        self.sw_link = ft.Switch(label="Link Core & Cache", value=True)
        planes = []
        for key, plane, name in ts.PLANES:
            lo = -250 if key in ("core", "cache", "gpu") else -150
            sw = ft.Switch(label="Unlock")
            sl = ft.Slider(min=lo, max=100, divisions=100 - lo, label="{value} mV", expand=True,
                           on_change=lambda e, k=key: self.on_fivr_slider(k))
            val = ft.Text("0 mV", width=80, weight=ft.FontWeight.W_600, text_align=ft.TextAlign.RIGHT)
            mode = ft.SegmentedButton(segments=[ft.Segment(value="adaptive", label=ft.Text("Adaptive")),
                                                ft.Segment(value="static", label=ft.Text("Static"))],
                                      selected={"adaptive"}, show_selected_icon=False)
            tgt = ft.TextField(label="Target (V)", width=120, dense=True, keyboard_type=ft.KeyboardType.NUMBER)
            hw = self.muted("—")
            self.fv[key] = dict(sw=sw, sl=sl, val=val, mode=mode, tgt=tgt, hw=hw)
            planes.append(ft.Container(ft.Column([
                ft.Row([ft.Text(name, weight=ft.FontWeight.W_600, width=120), sw, ft.Container(expand=True), hw]),
                ft.Row([sl, val]),
                ft.Row([mode, tgt], spacing=12)], spacing=6),
                padding=ft.padding.symmetric(vertical=8, horizontal=4),
                border=ft.border.only(bottom=ft.BorderSide(0.5, ft.Colors.OUTLINE_VARIANT))))
        self.fivr_status = ft.Text("", color=ft.Colors.ERROR)
        volt = self.card("Offset Voltage (FIVR)", ft.Icons.BOLT, [
            ft.Row([self.sw_fivr, self.sw_link], spacing=24), *planes,
            self.muted("Adaptive + Target 0 = điện áp gốc + offset (undervolt thông thường). Target > 0 = Extra Turbo "
                       "Voltage. Static khóa cứng điện áp ở Target — chỉ CPU mở khóa mới nhận. Hạ từng bước 10–20 mV."),
            self.fivr_status,
            ft.Row([ft.FilledButton("Áp dụng", icon=ft.Icons.CHECK, on_click=self.fivr_apply),
                    ft.OutlinedButton("Đọc phần cứng", icon=ft.Icons.REFRESH, on_click=lambda e: self.fivr_read_hw(True)),
                    ft.TextButton("Zero Offset", icon=ft.Icons.RESTART_ALT, on_click=self.fivr_zero)], spacing=8)],
            sub="Safe Start bỏ qua undervolt khi boot nếu lần trước bị treo", col={"xs": 12, "xl": 7})

        self.sw_tr = ft.Switch(label="Áp dụng" + ("" if self.ctl.turbo_ratio_writable else " (CPU báo không cho ghi)"))
        self.tf_tr = [ft.TextField(label="%d nhân" % (i + 1), width=86, dense=True, keyboard_type=ft.KeyboardType.NUMBER)
                      for i in range(8)]
        turbo = self.card("Turbo Ratio Limits", ft.Icons.TRENDING_UP, [
            self.sw_tr, ft.Row(self.tf_tr, wrap=True, spacing=8, run_spacing=8),
            self.muted("Hệ số turbo tối đa theo số nhân đang chạy (×100 MHz).")])
        self.sw_cr = ft.Switch(label="Áp dụng")
        self.rs_cr = ft.RangeSlider(min=4, max=50, start_value=8, end_value=37, divisions=46, label="×{value}",
                                    on_change=self.on_cr_label)
        self.lb_cr = self.muted("")
        cache = self.card("Cache Ratio (ring)", ft.Icons.SYNC_ALT, [self.sw_cr, self.rs_cr, self.lb_cr])
        caps = self.ctl.hwp_caps()
        hi = max(caps["highest"] or self.ctl.max_turbo, 45)
        self.rs_ss = ft.RangeSlider(min=1, max=hi, start_value=8, end_value=hi, divisions=hi - 1, label="×{value}",
                                    on_change=self.on_ss_label)
        self.lb_ss = self.muted("")
        ss = self.card("Speed Shift Min / Max", ft.Icons.LINEAR_SCALE, [
            self.rs_ss, self.lb_ss,
            self.muted("HWP %s — thấp nhất ×%d, hiệu quả ×%d, đảm bảo ×%d, cao nhất ×%d. Bật 'Speed Shift — EPP' ở "
                       "trang Điều chỉnh để áp dụng." % ("đang bật" if self.ctl.hwp else "TẮT", caps["lowest"],
                                                          caps["efficient"], caps["guaranteed"], caps["highest"]))])
        side = ft.Container(ft.Column([turbo, cache, ss], spacing=12), col={"xs": 12, "xl": 5})
        return self.view("Undervolt (FIVR)", "Offset điện áp từng plane, chế độ Adaptive/Static, turbo ratio và cache ratio. "
                         "Bấm Áp dụng để lưu vào profile.", [ft.ResponsiveRow([volt, side], spacing=12, run_spacing=12)])

    def on_fivr_slider(self, key):
        f = self.fv[key]
        f["val"].value = "%+d mV" % int(f["sl"].value or 0)
        if key == "core" and self.sw_link.value:
            self.fv["cache"]["sl"].value = f["sl"].value
            self.fv["cache"]["val"].value = f["val"].value
        self.page.update()

    def on_cr_label(self, e=None):
        self.lb_cr.value = "Min ×%d (%.1f GHz)   Max ×%d (%.1f GHz)" % (
            self.rs_cr.start_value, self.rs_cr.start_value / 10, self.rs_cr.end_value, self.rs_cr.end_value / 10)
        if e:
            self.page.update()

    def on_ss_label(self, e=None):
        self.lb_ss.value = "Min ×%d (%.1f GHz)   Max ×%d (%.1f GHz)" % (
            self.rs_ss.start_value, self.rs_ss.start_value / 10, self.rs_ss.end_value, self.rs_ss.end_value / 10)
        if e:
            self.page.update()

    def fivr_read_hw(self, update=False):
        for key, plane, _ in ts.PLANES:
            try:
                vf = self.ctl.read_vf(plane)
                txt = "Đang chạy: %+.1f mV · %s" % (vf["offset_mv"], "Static" if vf["static"] else "Adaptive")
                if vf["target_v"]:
                    txt += " · %.3f V" % vf["target_v"]
            except ts.MSRError:
                txt = "Đang chạy: lỗi đọc"
            self.fv[key]["hw"].value = txt
        if update:
            self.page.update()

    def fivr_zero(self, e=None):
        for key, _, _ in ts.PLANES:
            f = self.fv[key]
            f["sl"].value = 0
            f["val"].value = "+0 mV"
            f["mode"].selected = {"adaptive"}
            f["tgt"].value = "0"
        self.page.update()

    def fivr_collect(self):
        p = self.c.prof()
        f = p["fivr"]
        f["enabled"] = bool(self.sw_fivr.value)
        f["link_core_cache"] = bool(self.sw_link.value)
        for key, _, _ in ts.PLANES:
            w = self.fv[key]
            f["planes"][key].update(apply=bool(w["sw"].value), mv=int(w["sl"].value or 0),
                                    static=first(w["mode"].selected, "adaptive") == "static",
                                    target_v=round(max(0.0, min(2.0, num(w["tgt"].value))), 3))
        if f["link_core_cache"]:
            f["planes"]["cache"].update(f["planes"]["core"])
        p["turbo_ratio"]["enabled"] = bool(self.sw_tr.value)
        p["turbo_ratio"]["ratios"] = [int(num(t.value, 39)) for t in self.tf_tr]
        p["cache_ratio"].update(enabled=bool(self.sw_cr.value), min=int(self.rs_cr.start_value),
                                max=int(self.rs_cr.end_value))
        p["speed_shift"]["min"] = int(self.rs_ss.start_value)
        p["speed_shift"]["max"] = int(self.rs_ss.end_value)
        return f

    def fivr_apply(self, e=None):
        with self.c.lock:
            f = self.fivr_collect()
        warn = []
        if f["enabled"] and f["planes"]["core"]["apply"] and f["planes"]["core"]["mv"] < -150:
            warn.append("Offset core %d mV khá sâu, dễ gây treo máy." % f["planes"]["core"]["mv"])
        if f["enabled"] and any(f["planes"][k]["apply"] and f["planes"][k]["static"] for k, _, _ in ts.PLANES):
            warn.append("Chế độ Static khóa cứng điện áp; đặt sai có thể làm máy không khởi động hoặc hỏng CPU. "
                        "Người dùng tự chịu rủi ro.")
        if warn:
            self.confirm("Xác nhận undervolt", "\n\n".join(warn) + "\n\nTiếp tục?", self._fivr_do)
        else:
            self._fivr_do()

    def _fivr_do(self):
        msgs = self.c.commit()
        self.fivr_read_hw()
        self.fivr_status.value = " | ".join(msgs) if msgs else ""
        self.page.update()

    # =============================================================== TPL
    def build_tpl(self):
        tws = [("%g" % x) for x in self.ctl.tw_choices()]
        self.tp = {}

        def sw(key, label):
            self.tp[key] = ft.Switch(label=label)
            return self.tp[key]

        def tf(key, label, suffix, width=130):
            self.tp[key] = ft.TextField(label=label, suffix_text=suffix, width=width, dense=True,
                                        keyboard_type=ft.KeyboardType.NUMBER)
            return self.tp[key]

        def dd(key, label, options, width=150):
            self.tp[key] = ft.Dropdown(label=label, width=width,
                                       options=[ft.dropdown.Option(k, t) for k, t in options])
            return self.tp[key]

        self.tpl_hw = self.muted("")
        self.mmio_hw = self.muted("")
        pkg = self.card("Package Power Limits", ft.Icons.POWER, [
            sw("enabled", "Áp dụng Power Limits cho profile này"), self.tpl_hw,
            ft.Row([tf("pl1", "Long Power PL1", "W"), sw("pl1_en", "Enable"), sw("pl1_clamp", "Clamp")], spacing=16),
            dd("tw1", "Turbo Time Limit (s)", [(t, t) for t in tws], 190),
            ft.Row([tf("pl2", "Short Power PL2", "W"), sw("pl2_en", "Enable"), sw("pl2_clamp", "Clamp")], spacing=16),
            ft.Divider(height=1),
            ft.Row([sw("lock", "Lock MSR"), sw("mmio_sync", "Sync MMIO"), sw("mmio_lock", "Lock MMIO")], spacing=16),
            self.mmio_hw,
            self.muted("Lock khóa giới hạn tới khi khởi động lại. MMIO (MCHBAR) có thể cần tham số kernel iomem=relaxed.")],
            col={"xs": 12, "lg": 6})
        self.tcc_lbl = self.muted("")
        ct = ts._try(self.ctl.read_ctdp, None)
        self.ctdp_levels = ct["levels"] if ct else []
        other = self.card("PP0, PL4, TCC, cTDP", ft.Icons.TUNE, [
            ft.Row([sw("pp0_enabled", "PP0 Power Limit"), sw("pp0_lock", "Lock")], spacing=16),
            ft.Row([tf("pp0", "PP0", "W", 110), dd("pp0_tw", "Time (s)", [(t, t) for t in tws], 150)], spacing=12),
            ft.Divider(height=1),
            ft.Row([sw("current_enabled", "PP0 Current Limit / PL4"), tf("current", "Dòng", "A", 110)], spacing=12),
            ft.Divider(height=1),
            ft.Row([sw("tcc_en", "PROCHOT Offset (TCC)"), tf("tcc", "Offset", "°C", 110)], spacing=12), self.tcc_lbl,
            ft.Divider(height=1),
            ft.Row([sw("ctdp_enabled", "TDP Level (cTDP)"),
                    dd("ctdp", "Mức", [(str(l["level"]), "%d: %.0f W ×%d" % (l["level"], l["watts"], l["ratio"]))
                                       for l in self.ctdp_levels], 190)], spacing=12),
            self.muted(("BIOS đã khóa. " if ct and ct["locked"] else "") +
                       ("" if len(self.ctdp_levels) > 1 else "CPU chỉ có 1 mức."))],
            col={"xs": 12, "lg": 6})
        govs = [("", "(giữ nguyên)")] + [(g, g) for g in self.ctl.governors()]
        plan = self.card("Power plan (Linux)", ft.Icons.BATTERY_CHARGING_FULL, [
            ft.Row([dd("gov", "CPU governor", govs, 200),
                    dd("ppd", "Power profile", [("", "(giữ nguyên)"), ("performance", "performance"),
                                                ("balanced", "balanced"), ("power-saver", "power-saver")], 200)],
                   wrap=True, spacing=12),
            self.muted("Thay cho 'Power Plan' của Windows: governor của cpufreq và power-profiles-daemon (GNOME/KDE).")],
            col={"xs": 12, "lg": 6})
        self.tpl_status = ft.Text("", color=ft.Colors.ERROR)
        actions = ft.Row([ft.FilledButton("Áp dụng", icon=ft.Icons.CHECK, on_click=self.tpl_apply),
                          ft.OutlinedButton("Đọc phần cứng", icon=ft.Icons.REFRESH, on_click=lambda e: self.tpl_read_hw(True)),
                          self.tpl_status], spacing=8)
        return self.view("Power Limit (TPL)", "Giới hạn công suất PL1/PL2, MMIO, PP0, PL4, TCC offset, cTDP và power plan.",
                         [ft.ResponsiveRow([pkg, other, plan], spacing=12, run_spacing=12), actions])

    def tpl_read_hw(self, update=False):
        try:
            pl = self.ctl.read_pl()
            self.tpl_hw.value = "Đang chạy (MSR 0x610): PL1 %.1f W / %.2f s · PL2 %.1f W%s · TDP %.0f W" % (
                pl["pl1"], pl["tw1"], pl["pl2"], " · ĐÃ KHÓA" if pl["lock"] else "", self.ctl.tdp)
        except ts.MSRError as e:
            self.tpl_hw.value = str(e)
        try:
            m = self.ctl.read_mmio_pl()
            self.mmio_hw.value = "MMIO: PL1 %.0f W / PL2 %.0f W%s" % (m["pl1"], m["pl2"], " (khóa)" if m["lock"] else "")
        except Exception:
            self.mmio_hw.value = "Không đọc được MMIO."
        p = self.c.prof()
        self.tcc_lbl.value = "→ throttle ở %d°C%s%s" % (
            self.ctl.tjmax - p["tcc"]["offset"], "" if self.ctl.tcc_writable else " (CPU không cho ghi)",
            " (đã khóa)" if ts._try(self.ctl.tcc_locked, False) else "")
        if update:
            self.page.update()

    def tpl_collect(self):
        p = self.c.prof()
        t = p["tpl"]
        g = self.tp
        for k in ("enabled", "pl1_en", "pl1_clamp", "pl2_en", "pl2_clamp", "lock", "mmio_sync", "mmio_lock",
                  "pp0_enabled", "pp0_lock", "current_enabled", "ctdp_enabled"):
            t[k] = bool(g[k].value)
        for k in ("pl1", "pl2", "pp0", "current"):
            t[k] = num(g[k].value, t[k])
        t["tw1"] = num(g["tw1"].value, t["tw1"])
        t["pp0_tw"] = num(g["pp0_tw"].value, t["pp0_tw"])
        if g["ctdp"].value not in (None, ""):
            t["ctdp_level"] = int(num(g["ctdp"].value))
        p["tcc"]["enabled"] = bool(g["tcc_en"].value)
        p["tcc"]["offset"] = max(0, min(63, int(num(g["tcc"].value))))
        p["power_plan"]["governor"] = g["gov"].value or ""
        p["power_plan"]["ppd"] = g["ppd"].value or ""
        return t

    def tpl_apply(self, e=None):
        with self.c.lock:
            t = self.tpl_collect()
        if t["enabled"] and (t["lock"] or t["mmio_lock"] or (t["pp0_enabled"] and t["pp0_lock"])):
            self.confirm("Khóa Power Limit?", "Lock sẽ khóa giới hạn tới lần khởi động lại. Tiếp tục?", self._tpl_do)
        else:
            self._tpl_do()

    def _tpl_do(self):
        msgs = self.c.commit()
        self.tpl_read_hw()
        self.tpl_status.value = " | ".join(msgs) if msgs else ""
        self.page.update()

    # =========================================================== voltage
    def build_voltage(self):
        self.cores = {}
        for c in self.ctl.cpus:
            self.cores.setdefault(self.ctl.core_of.get(c, c), []).append(c)
        heads = ["Core", "Luồng", "VID (V)", "Min", "Max", "FID"]
        self.vtable = ft.DataTable(columns=[ft.DataColumn(ft.Text(h), numeric=i > 1) for i, h in enumerate(heads)],
                                   rows=[ft.DataRow(cells=[ft.DataCell(ft.Text("")) for _ in heads])
                                         for _ in range(len(self.cores) + 1)],
                                   column_spacing=28, heading_row_height=40, data_row_min_height=32, data_row_max_height=32)
        pheads = ["Plane", "Offset", "Chế độ", "Target", "Profile đặt"]
        self.ptable = ft.DataTable(columns=[ft.DataColumn(ft.Text(h)) for h in pheads],
                                   rows=[ft.DataRow(cells=[ft.DataCell(ft.Text("")) for _ in pheads]) for _ in ts.PLANES],
                                   column_spacing=28, heading_row_height=40, data_row_min_height=32, data_row_max_height=32)
        self.vbat = self.muted("")

        def chart(color, unit):
            return ft.LineChart(
                data_series=[ft.LineChartData(data_points=[], stroke_width=2.5, color=color, curved=True,
                                              below_line_bgcolor=ft.Colors.with_opacity(0.12, color))],
                left_axis=ft.ChartAxis(labels_size=64, title=ft.Text(unit, size=11), title_size=20),
                bottom_axis=ft.ChartAxis(labels_size=0, show_labels=False),
                horizontal_grid_lines=ft.ChartGridLines(color=ft.Colors.OUTLINE_VARIANT, width=0.5),
                height=200, min_x=0, max_x=150, interactive=True)
        self.vchart = chart(ft.Colors.PRIMARY, "V")
        self.fchart = chart(ft.Colors.TERTIARY, "×100 MHz")
        return self.view("Voltage", "Điện áp thực CPU báo (MSR 0x198) và offset FIVR mà CPU đang dùng.", [
            ft.ResponsiveRow([
                self.card("VID theo nhân", ft.Icons.ELECTRIC_BOLT, [
                    ft.Row([self.vtable], scroll=ft.ScrollMode.AUTO), ft.TextButton("Reset Min/Max", icon=ft.Icons.RESTART_ALT,
                                               on_click=lambda e: self.c.mon.reset_max())], col={"xs": 12, "lg": 6}),
                self.card("FIVR đang dùng", ft.Icons.BOLT, [ft.Row([self.ptable], scroll=ft.ScrollMode.AUTO), self.vbat], col={"xs": 12, "lg": 6})],
                spacing=12, run_spacing=12),
            self.card("VID cao nhất theo thời gian", ft.Icons.SHOW_CHART, [self.vchart],
                      sub="khi undervolt có tác dụng, đường này thấp hơn ở cùng mức xung"),
            self.card("Xung trung bình (FID) theo thời gian", ft.Icons.SPEED, [self.fchart]),
        ])

    # ============================================================ limits
    def build_limits(self):
        self.lim_cells = {}
        rows = []
        for bit, name in ts.LIMIT_BITS:
            cells = [ft.DataCell(ft.Text(name, weight=ft.FontWeight.W_500))]
            for k in ("core", "gpu", "ring"):
                b = self.badge("—")
                self.lim_cells[(k, bit)] = b
                cells.append(ft.DataCell(b))
            rows.append(ft.DataRow(cells=cells))
        table = ft.DataTable(columns=[ft.DataColumn(ft.Text(h)) for h in ("Lý do", "CORE", "GPU", "RING")], rows=rows,
                             column_spacing=40, heading_row_height=40, data_row_min_height=36, data_row_max_height=36)
        return self.view("Limit Reasons", "Vì sao CPU không chạy được xung tối đa. Đỏ = đang giới hạn, Vàng = đã xảy ra.", [
            self.card("Lý do giới hạn", ft.Icons.WARNING_AMBER, [
                ft.Row([table], scroll=ft.ScrollMode.AUTO), ft.Row([ft.OutlinedButton("Xóa log", icon=ft.Icons.DELETE_SWEEP,
                                                 on_click=lambda e: self.ctl.clear_limit_logs())])])])

    # =========================================================== c-states
    def build_cstates(self):
        self.pc_bars = {}
        pkg = []
        for name, _ in ts.PKG_CSTATES:
            bar = ft.ProgressBar(value=0, bar_height=10, expand=True)
            txt = ft.Text("—", width=70, text_align=ft.TextAlign.RIGHT)
            self.pc_bars[name] = (bar, txt)
            pkg.append(ft.Row([ft.Text(name, width=50, weight=ft.FontWeight.W_500), bar, txt],
                              vertical_alignment=ft.CrossAxisAlignment.CENTER))
        core = []
        for k in ("c3", "c6", "c7"):
            bar = ft.ProgressBar(value=0, bar_height=10, expand=True, color=ft.Colors.TERTIARY)
            txt = ft.Text("—", width=70, text_align=ft.TextAlign.RIGHT)
            self.pc_bars[k] = (bar, txt)
            core.append(ft.Row([ft.Text(k.upper(), width=50, weight=ft.FontWeight.W_500), bar, txt],
                               vertical_alignment=ft.CrossAxisAlignment.CENTER))
        lim, locked = self.ctl.read_cst_limit()
        self.cst_locked = locked
        self.sw_cst = ft.Switch(label="Lưu limit vào profile", disabled=locked)
        self.dd_cst = ft.Dropdown(label="Package C-state limit", width=200, disabled=locked,
                                  options=[ft.dropdown.Option(str(i), n) for i, n in enumerate(ts.CST_LIMITS)])
        self.cst_info = self.muted("Package C State — Locked (BIOS)" if locked else
                                   "Hiện tại: %s" % (ts.CST_LIMITS[lim] if lim < len(ts.CST_LIMITS) else lim))
        dem = self.ctl.read_demotion()
        self.dem = {}
        dem_tiles = []
        for bit, name in self.ctl.DEMOTION_BITS:
            tile, sw = self.switch_tile(name, None, value=dem.get(bit, False),
                                        on_change=lambda e, b=bit: self.on_demotion(b, e.control))
            sw.disabled = locked
            self.dem[bit] = sw
            dem_tiles.append(tile)
        return self.view("C-States", "Thời gian CPU nằm ở các trạng thái nghỉ; C-state sâu giúp tiết kiệm pin.", [
            ft.ResponsiveRow([
                self.card("Package C-States", ft.Icons.BEDTIME, pkg, col={"xs": 12, "lg": 6}),
                self.card("Core C-States (trung bình)", ft.Icons.NIGHTLIGHT, core, col={"xs": 12, "lg": 6})],
                spacing=12, run_spacing=12),
            ft.ResponsiveRow([
                self.card("Giới hạn C-state", ft.Icons.LOCK_CLOCK, [
                    ft.Row([self.dd_cst, self.sw_cst], spacing=16), self.cst_info,
                    ft.Row([ft.FilledButton("Áp dụng", icon=ft.Icons.CHECK, on_click=self.cst_apply, disabled=locked)])],
                    col={"xs": 12, "lg": 6}),
                self.card("Demotion / Undemotion", ft.Icons.SWAP_VERT, dem_tiles + [self.muted("Áp dụng ngay, không lưu vào profile.")],
                          col={"xs": 12, "lg": 6})], spacing=12, run_spacing=12)])

    def on_demotion(self, bit, control):
        try:
            self.ctl.write_demotion(bit, bool(control.value))
        except ts.MSRError as ex:
            control.value = not control.value
            self.notify(str(ex), True)
        self.page.update()

    def cst_apply(self, e=None):
        with self.c.lock:
            cs = self.c.prof()["cstates"]
            cs["enabled"] = bool(self.sw_cst.value)
            cs["limit"] = int(num(self.dd_cst.value, cs["limit"]))
        self.c.commit()
        self.page.update()

    # ============================================================= bench
    def build_bench(self):
        self.dd_size = ft.Dropdown(label="Kích thước", width=150, value="64M",
                                   options=[ft.dropdown.Option(k) for k in ts.Bench.SIZES])
        n = os.cpu_count() or 12
        self.sl_threads = ft.Slider(min=1, max=max(n, 2), divisions=max(n, 2) - 1, value=n, label="{value} luồng", expand=True)
        self.bench_pb = ft.ProgressBar(value=0, bar_height=10)
        self.bench_res = ft.Text("Sẵn sàng.", theme_style=ft.TextThemeStyle.TITLE_MEDIUM)
        self.bench_hist = ft.Column([], spacing=4)
        self.score_table = ft.DataTable(columns=[ft.DataColumn(ft.Text(h)) for h in
                                                 ("Bài", "Thời gian", "FID", "Max °C", "Profile", "Ngày")],
                                        rows=[], column_spacing=26, heading_row_height=40)
        self.refresh_scores()
        run = self.card("Chạy thử", ft.Icons.PLAY_CIRCLE, [
            ft.Row([self.dd_size, self.sl_threads], vertical_alignment=ft.CrossAxisAlignment.CENTER),
            self.bench_pb, self.bench_res,
            ft.Row([ft.FilledButton("Bắt đầu", icon=ft.Icons.PLAY_ARROW, on_click=self.bench_start),
                    ft.OutlinedButton("Dừng", icon=ft.Icons.STOP, on_click=self.bench_stop)], spacing=8),
            self.muted("Bài test băm đa luồng: dùng để so trước/sau khi undervolt, không so trực tiếp với TS Bench gốc."),
            ft.Text("Lịch sử", weight=ft.FontWeight.W_600), self.bench_hist], col={"xs": 12, "lg": 6})
        scores = self.card("High Scores", ft.Icons.EMOJI_EVENTS, [
            ft.Row([self.score_table], scroll=ft.ScrollMode.AUTO), ft.TextButton("Xóa điểm cao", icon=ft.Icons.DELETE_SWEEP, on_click=self.clear_scores)],
            col={"xs": 12, "lg": 6})
        return self.view("TS Bench", "Kiểm tra độ ổn định và hiệu năng sau khi chỉnh.",
                         [ft.ResponsiveRow([run, scores], spacing=12, run_spacing=12)])

    def refresh_scores(self):
        sc = self.o.setdefault("bench_scores", {})
        keys = sorted(sc, key=lambda k: (ts.Bench.SIZES.get(k.split()[0], 0), sc[k]["time"]))
        self.score_table.rows = [ft.DataRow(cells=[ft.DataCell(ft.Text(x)) for x in (
            k, "%.3f s" % sc[k]["time"], "%.2f" % sc[k]["fid"], str(sc[k]["temp"]), str(sc[k]["profile"]), sc[k]["date"])])
            for k in keys]

    def clear_scores(self, e=None):
        def do():
            self.o["bench_scores"] = {}
            self.c.save()
            self.refresh_scores()
            self.page.update()
        self.confirm("Xóa điểm cao", "Clear All High Scores?", do)

    def bench_start(self, e=None):
        if self.c.start_bench(self.dd_size.value or "64M", int(self.sl_threads.value or 1)):
            threading.Thread(target=self._bench_poll, daemon=True).start()

    def bench_stop(self, e=None):
        if self.c.bench:
            self.c.bench.stop_flag = True

    def _bench_poll(self):
        b = self.c.bench
        while b.running and self.alive:
            self._bench_show(b)
            time.sleep(0.2)
        self._bench_show(b)
        line, record = self.c.finish_bench()
        self.bench_hist.controls.insert(0, ft.Text(line + ("   ★ kỷ lục mới" if record else ""), font_family="monospace", size=12))
        del self.bench_hist.controls[8:]
        self.refresh_scores()
        self.page.update()

    def _bench_show(self, b):
        s = self.c.bench_summary()
        self.bench_pb.value = b.progress()
        self.bench_res.value = "%.3f s · FID TB %.2f · Max %d%s · Max %.1f W" % (
            b.elapsed(), s["fid"], self.c.T(s["max_t"]), self.c.unit(), s["w"])
        self.page.update()

    # ========================================================== settings
    def build_settings(self):
        o = self.o
        self.set = {}
        names = [("-1", "(không)")] + [(str(i), "%d  %s" % (i + 1, p["name"])) for i, p in enumerate(self.c.cfg["profiles"])]

        def tf(key, label, value, width=220, suffix=None, number=False):
            self.set[key] = ft.TextField(label=label, value=str(value), width=width, dense=True, suffix_text=suffix,
                                         keyboard_type=ft.KeyboardType.NUMBER if number else ft.KeyboardType.TEXT)
            return self.set[key]

        def sw(key, label):
            self.set[key] = ft.Switch(label=label, value=bool(o[key]))
            return self.set[key]

        def prof(key, label):
            self.set[key] = ft.Dropdown(label=label, width=240, value=str(o[key]),
                                        options=[ft.dropdown.Option(k, t) for k, t in names])
            return self.set[key]

        self.set_names = [ft.TextField(label="Profile %d" % (i + 1), value=self.c.cfg["profiles"][i]["name"],
                                       width=200, dense=True) for i in range(4)]
        general = self.card("Chung", ft.Icons.SETTINGS, [
            ft.Row(self.set_names, wrap=True, spacing=8, run_spacing=8),
            ft.Row([tf("interval_ms", "Timer", o["interval_ms"], 140, "ms", True),
                    tf("reapply_s", "Áp dụng lại mỗi", o["reapply_s"], 160, "s", True)], wrap=True, spacing=8),
            tf("log_path", "File log (CSV)", o["log_path"], 420),
            sw("apply_at_boot", "Áp dụng khi boot (systemd service tslinux)"),
            sw("safe_start", "Safe Start: bỏ qua undervolt khi boot nếu lần trước bị treo"),
            ft.OutlinedButton("Sync Profiles: đặt profile 2–4 giống Profile 1", icon=ft.Icons.SYNC,
                              on_click=lambda e: self.confirm("Sync Profiles", "Đặt Profile 2, 3, 4 giống hệt Profile 1 (giữ tên)?",
                                                              self.c.sync_profiles))], col={"xs": 12, "lg": 6})
        alarm = self.card("Alarm & Pin", ft.Icons.NOTIFICATIONS_ACTIVE, [
            ft.Row([tf("temp_alarm", "Báo động CPU", o["temp_alarm"], 160, "°C", True),
                    tf("gpu_alarm", "Báo động GPU", o["gpu_alarm"], 160, "°C", True)], wrap=True, spacing=8),
            sw("gpu_monitor", "Theo dõi GPU NVIDIA (không đánh thức dGPU đang ngủ)"),
            ft.Row([prof("alarm_profile", "Khi báo động chuyển sang"), prof("ac_profile", "AC Profile")], wrap=True, spacing=8),
            ft.Row([prof("battery_profile", "Battery Profile"), prof("low_batt_profile", "Low Battery Profile")], wrap=True, spacing=8),
            ft.Row([tf("low_batt_pct", "Low Battery", o["low_batt_pct"], 150, "%", True),
                    tf("dc_turnoff_s", "Turn Off sau khi dùng pin", o["dc_turnoff_s"], 220, "s (0 = không)", True)],
                   wrap=True, spacing=8),
            tf("run_program", "Run Program trước khi đổi profile", o["run_program"], 420),
            self.muted("Lệnh chạy bằng root, có biến TSLINUX_PROFILE và TSLINUX_PROFILE_NAME.")], col={"xs": 12, "lg": 6})
        hk = [sw("hotkeys_enabled", "Bật phím tắt toàn hệ thống (đọc /dev/input — X11 & Wayland)")]
        self.set_hk = {}
        for key, label in ts.HOTKEY_ACTIONS:
            self.set_hk[key] = ft.TextField(label=label, value=o["hotkeys"].get(key, ""), width=200, dense=True)
        hk += [ft.Row(list(self.set_hk.values()), wrap=True, spacing=8, run_spacing=8),
               self.muted("Cú pháp: ctrl+alt+1, super+f5, ctrl+shift+p… Để trống để tắt. Chỉ phím trùng tổ hợp mới được xử lý.")]
        hotkeys = self.card("Hot Keys", ft.Icons.KEYBOARD, hk, col={"xs": 12, "lg": 6})
        self.set_theme = ft.SegmentedButton(segments=[ft.Segment(value="system", label=ft.Text("Theo hệ thống"),
                                                                 icon=ft.Icon(ft.Icons.BRIGHTNESS_AUTO)),
                                                      ft.Segment(value="light", label=ft.Text("Sáng"), icon=ft.Icon(ft.Icons.LIGHT_MODE)),
                                                      ft.Segment(value="dark", label=ft.Text("Tối"), icon=ft.Icon(ft.Icons.DARK_MODE))],
                                            selected={o.get("theme_mode", "system")}, show_selected_icon=False)
        self.seed_value = o.get("seed", "teal")
        self.seed_row = ft.Row([], wrap=True, spacing=10)
        self.draw_seeds()
        ui = self.card("Giao diện", ft.Icons.PALETTE, [
            self.set_theme, ft.Text("Màu chủ đạo (Material You)", weight=ft.FontWeight.W_500), self.seed_row,
            sw("fahrenheit", "Hiển thị °F"), sw("start_minimized", "Start Minimized"),
            sw("minimize_on_close", "Minimize on Close (thoát bằng nút Thoát)"), sw("on_top", "Luôn nổi trên cùng"),
            sw("title_info", "Hiện nhiệt độ / GHz / W trên thanh tiêu đề")], col={"xs": 12, "lg": 6})
        self.set_status = ft.Text("", color=ft.Colors.ERROR)
        actions = ft.Row([ft.FilledButton("Lưu cài đặt", icon=ft.Icons.SAVE, on_click=self.save_settings),
                          ft.OutlinedButton("Thoát TSLinux", icon=ft.Icons.LOGOUT, on_click=self.exit_app),
                          self.set_status], spacing=8)
        return self.view("Cài đặt", "Tên profile, alarm, pin, phím tắt và giao diện.",
                         [ft.ResponsiveRow([general, alarm, hotkeys, ui], spacing=12, run_spacing=12), actions])

    def draw_seeds(self):
        self.seed_row.controls = [
            ft.Container(width=36, height=36, border_radius=18, bgcolor=key, tooltip=label,
                         border=ft.border.all(3, ft.Colors.ON_SURFACE) if key == self.seed_value else None,
                         on_click=lambda e, k=key: self.pick_seed(k))
            for key, label in SEEDS]

    def pick_seed(self, key):
        self.seed_value = key
        self.draw_seeds()
        self.o["seed"] = key
        self.apply_theme()
        self.c.save()
        self.page.update()

    def save_settings(self, e=None):
        o = self.o
        s = self.set
        bad = []
        with self.c.lock:
            for i in range(4):
                self.c.cfg["profiles"][i]["name"] = (self.set_names[i].value or "").strip() or ts.PROFILE_NAMES[i]
            for key in ("interval_ms", "reapply_s", "temp_alarm", "gpu_alarm", "low_batt_pct", "dc_turnoff_s"):
                v = num(s[key].value, None)
                if v is None:
                    bad.append(key)
                else:
                    o[key] = int(v)
            o["interval_ms"] = max(250, o["interval_ms"])
            o["reapply_s"] = max(1, o["reapply_s"])
            for key in ("alarm_profile", "ac_profile", "battery_profile", "low_batt_profile"):
                o[key] = int(num(s[key].value, -1))
            o["log_path"] = (s["log_path"].value or "").strip() or ts.DEFAULT_OPTIONS["log_path"]
            o["run_program"] = (s["run_program"].value or "").strip()
            for key in ("apply_at_boot", "safe_start", "gpu_monitor", "hotkeys_enabled", "fahrenheit",
                        "start_minimized", "minimize_on_close", "on_top", "title_info"):
                o[key] = bool(s[key].value)
            for key, _ in ts.HOTKEY_ACTIONS:
                txt = (self.set_hk[key].value or "").strip().lower()
                if txt and not ts.HotkeyListener.parse(txt):
                    bad.append(txt)
                o["hotkeys"][key] = txt
            o["theme_mode"] = first(self.set_theme.selected, "system")
            self.c.options_changed()
        self.page.window.always_on_top = bool(o["on_top"])
        if not o["title_info"]:
            self.page.title = "%s %s" % (ts.APP, ts.VERSION)
        self.apply_theme()
        self.profile_seg.segments = [ft.Segment(value=str(i), label=ft.Text(self.c.cfg["profiles"][i]["name"]))
                                     for i in range(4)]
        self.set_status.value = ("Giá trị không hợp lệ: " + ", ".join(bad)) if bad else ""
        self.notify("Đã lưu cài đặt.")
        self.page.update()

    # ================================================== profile -> widgets
    def load_profile(self):
        self._loading = True
        p = self.c.prof()
        self.profile_seg.selected = {str(self.c.cfg["active_profile"])}
        self.sw_clock.value = p["clock_mod"]["enabled"]
        self.dd_duty.value = "%.1f" % p["clock_mod"]["duty"]
        self.sw_mult.value = p["set_multiplier"]["enabled"]
        self.sl_ratio.value = max(self.sl_ratio.min, min(self.sl_ratio.max, p["set_multiplier"]["ratio"]))
        self.sw_ss.value = p["speed_shift"]["enabled"]
        self.sl_epp.value = p["speed_shift"]["epp"]
        self.sw_ps.value = p["power_saver"]["enabled"]
        self.sl_ps.value = max(5, min(95, int(p["power_saver"]["c0"])))
        for k in ("disable_turbo", "bd_prochot", "speedstep", "c1e"):
            self.sw[k].value = p[k]
        self.on_ratio_label()
        self.on_epp_label()
        self.on_ps_label()
        f = p["fivr"]
        self.sw_fivr.value = f["enabled"]
        self.sw_link.value = f["link_core_cache"]
        for key, _, _ in ts.PLANES:
            pl = f["planes"][key]
            w = self.fv[key]
            w["sw"].value = pl["apply"]
            w["sl"].value = max(w["sl"].min, min(w["sl"].max, int(round(pl["mv"]))))
            w["val"].value = "%+d mV" % int(w["sl"].value)
            w["mode"].selected = {"static" if pl.get("static") else "adaptive"}
            w["tgt"].value = "%g" % pl.get("target_v", 0.0)
        self.sw_tr.value = p["turbo_ratio"]["enabled"]
        for t, r in zip(self.tf_tr, p["turbo_ratio"]["ratios"]):
            t.value = str(r)
        self.sw_cr.value = p["cache_ratio"]["enabled"]
        self.rs_cr.start_value = max(4, min(50, p["cache_ratio"]["min"]))
        self.rs_cr.end_value = max(self.rs_cr.start_value, min(50, p["cache_ratio"]["max"]))
        self.rs_ss.start_value = max(self.rs_ss.min, min(self.rs_ss.max, p["speed_shift"]["min"]))
        self.rs_ss.end_value = max(self.rs_ss.start_value, min(self.rs_ss.max, p["speed_shift"]["max"]))
        self.on_cr_label()
        self.on_ss_label()
        t = p["tpl"]
        g = self.tp
        for k in ("enabled", "pl1_en", "pl1_clamp", "pl2_en", "pl2_clamp", "lock", "mmio_sync", "mmio_lock",
                  "pp0_enabled", "pp0_lock", "current_enabled", "ctdp_enabled"):
            g[k].value = bool(t[k])
        for k in ("pl1", "pl2", "pp0", "current"):
            g[k].value = "%g" % t[k]
        g["tw1"].value = "%g" % t["tw1"]
        g["pp0_tw"].value = "%g" % t["pp0_tw"]
        g["ctdp"].value = str(t["ctdp_level"])
        g["tcc_en"].value = p["tcc"]["enabled"]
        g["tcc"].value = str(p["tcc"]["offset"])
        g["gov"].value = p["power_plan"]["governor"]
        g["ppd"].value = p["power_plan"]["ppd"]
        self.sw_cst.value = p["cstates"]["enabled"]
        self.dd_cst.value = str(p["cstates"]["limit"])
        self.fivr_read_hw()
        self.tpl_read_hw()
        self._loading = False

    # =========================================================== refresh
    def loop(self):
        while self.alive:
            t0 = time.time()
            try:
                r = self.c.tick()
                self.refresh(r)
                self.page.update()
            except Exception as e:  # keep monitoring alive
                try:
                    self.notify("Lỗi cập nhật: %s" % e, True)
                except Exception:
                    pass
            time.sleep(max(0.25, self.o["interval_ms"] / 1000.0 - (time.time() - t0)))

    def refresh(self, r):
        x = self.c.extra
        bi = x.get("bat")
        ac = x.get("ac")
        if ac is None:
            self.bat_text.value = ""
        elif ac:
            self.bat_text.value = "⚡ AC" + (" · pin %s%%" % bi["percent"] if bi and bi["percent"] is not None else "")
        elif bi:
            self.bat_text.value = "🔋 %s%% · %s" % (bi["percent"], fw(bi["watts"]))
        if x.get("stop_data"):
            self.pkg_line.value = "Stop Data — đã dừng theo dõi."
            return
        if not r:
            return
        for k, b in self.badges.items():
            self.set_badge(b, x.get("flags", {}).get(k, False), alert=(k != "ps"))
        if self.o["title_info"] and x.get("title"):
            self.page.title = x["title"]
        i = self.view_index
        if i == 0:
            self.refresh_dashboard(r, x)
        elif i == 4:
            self.refresh_voltage(r, bi)
        elif i == 5:
            self.refresh_limits(r)
        elif i == 6:
            self.refresh_cstates(r)

    def refresh_dashboard(self, r, x):
        c = self.c
        u = c.unit()
        alarm = self.o["temp_alarm"]
        v, s, b = self.st["temp"]
        v.value = "%.0f%s" % (c.T(r["pkg_temp"]), u)
        v.color = ft.Colors.ERROR if r["pkg_temp"] >= alarm else None
        s.value = "TjMax %d°C · báo động %d°C" % (self.ctl.tjmax, alarm)
        b.value = max(0.0, min(1.0, r["pkg_temp"] / float(self.ctl.tjmax)))
        b.color = ft.Colors.ERROR if r["pkg_temp"] >= alarm else None
        v, s, b = self.st["power"]
        v.value = fw(r["w_pkg"])
        s.value = "min %s · max %s · cores %s · iGPU %s" % (fw(r["pmin"]), fw(r["pmax"]), fw(r["w_pp0"]), fw(r["w_pp1"]))
        b.value = max(0.0, min(1.0, (r["w_pkg"] or 0) / max(1.0, self.c.prof()["tpl"]["pl2"])))
        v, s, b = self.st["freq"]
        v.value = "%.2f GHz" % (r["avg_fid"] / 10.0)
        s.value = "FID %.2f · BCLK %.2f MHz" % (r["avg_fid"], r["bclk"])
        b.value = max(0.0, min(1.0, r["avg_fid"] / float(max(1, self.ctl.max_turbo))))
        v, s, b = self.st["vid"]
        v.value = "%.4f V" % r["vid"]
        self._n += 1
        if self._n % 5 == 1:  # each FIVR read is a mailbox round trip
            s.value = "offset core %+.0f mV" % ts._try(lambda: self.ctl.read_offset(0), 0.0)
        b.value = max(0.0, min(1.0, (r["vid"] - 0.5) / 0.9))
        v, s, b = self.st["c0"]
        v.value = "%.1f %%" % r["avg_c0"]
        s.value = "PC6+ %.0f %%" % sum((r["pc"].get(n) or 0) for n in ("PC6", "PC7", "PC8", "PC9", "PC10"))
        b.value = r["avg_c0"] / 100.0
        v, s, b = self.st["gpu"]
        gt = x.get("gpu_temp")
        bi = x.get("bat")
        v.value = ("%.0f°C" % gt) if gt is not None else (("%s%%" % bi["percent"]) if bi and bi["percent"] is not None else "–")
        s.value = x.get("gpu_text") or (bi["status"] if bi else "")
        b.value = (gt / 100.0) if gt is not None else ((bi["percent"] or 0) / 100.0 if bi else 0)
        more = bool(self.o["more_data"])
        if more != self._table_more:
            self.setup_table(more)
        for row, cr in zip(self.table.rows, r["cpus"]):
            vals = [cr["cpu"], cr["core"], "%.2f" % cr["fid"], "%.0f" % cr["mhz"], "%.1f" % cr["c0"],
                    "%.1f" % cr["mod"], "%.0f" % c.T(cr["temp"]), "%.0f" % c.T(cr["max"]),
                    "%.4f" % cr["vid"], "%.1f" % cr["c3"], "%.1f" % cr["c6"], "%.1f" % cr["c7"]]
            for j, (cell, val) in enumerate(zip(row.cells, vals)):
                cell.content.value = str(val)
                if j == 6:
                    cell.content.color = ft.Colors.ERROR if cr["temp"] >= alarm else None
        self.pkg_line.value = "Package %.0f%s · %s · VID %.4f V · C0 %.1f%%" % (
            c.T(r["pkg_temp"]), u, fw(r["w_pkg"]), r["vid"], r["avg_c0"])
        chips = ["BCLK %.2f MHz" % r["bclk"], x.get("ddr") or "", "Uptime %s" % x.get("uptime", "?"),
                 "Profile %d — %s" % (c.cfg["active_profile"] + 1, c.prof()["name"]), x.get("gpu_text") or "",
                 "Turbo ×%d · gốc ×%d · TDP %.0f W" % (self.ctl.max_turbo, self.ctl.base_ratio, self.ctl.tdp)]
        self.info_row.controls = [self.badge(t) for t in chips if t]

    def refresh_voltage(self, r, bi):
        by = {cr["cpu"]: cr for cr in r["cpus"]}
        rows = self.vtable.rows
        for row, (core, cl) in zip(rows, sorted(self.cores.items())):
            rs = [by[cpu] for cpu in cl if cpu in by]
            if not rs:
                continue
            vals = [core, ",".join(map(str, cl)), "%.4f" % max(q["vid"] for q in rs), "%.4f" % min(q["vmin"] for q in rs),
                    "%.4f" % max(q["vmax"] for q in rs), "%.2f" % max(q["fid"] for q in rs)]
            for cell, val in zip(row.cells, vals):
                cell.content.value = str(val)
        allr = r["cpus"]
        for cell, val in zip(rows[-1].cells, ["PKG", "", "%.4f" % r["vid"], "%.4f" % min(q["vmin"] for q in allr),
                                              "%.4f" % max(q["vmax"] for q in allr), "%.2f" % r["avg_fid"]]):
            cell.content.value = val
            cell.content.weight = ft.FontWeight.W_600
        fp = self.c.prof()["fivr"]
        for row, (key, plane, name) in zip(self.ptable.rows, ts.PLANES):
            pp = fp["planes"][key]
            want = ("%+d mV" % pp["mv"]) if (fp["enabled"] and pp["apply"]) else "—"
            try:
                vf = self.ctl.read_vf(plane)
                vals = [name, "%+.1f mV" % vf["offset_mv"], "Static" if vf["static"] else "Adaptive",
                        "%.3f V" % vf["target_v"] if vf["target_v"] else "—", want]
            except ts.MSRError:
                vals = [name, "lỗi", "", "", want]
            for cell, val in zip(row.cells, vals):
                cell.content.value = val
        self.vbat.value = ("Pin: %.3f V · %s" % (bi["volts"], bi["status"])) if bi and bi.get("volts") else \
            "Pin: không có thông tin điện áp"
        hist = self.c.mon.vhist[-150:]
        if len(hist) >= 2:
            vs = [h[0] for h in hist]
            lo, hi = min(vs), max(vs)
            pad = max(0.02, (hi - lo) * 0.15)
            self.vchart.data_series[0].data_points = [ft.LineChartDataPoint(i, round(v, 4)) for i, v in enumerate(vs)]
            self.vchart.min_y, self.vchart.max_y = round(lo - pad, 3), round(hi + pad, 3)
            fs = [h[1] for h in hist]
            self.fchart.data_series[0].data_points = [ft.LineChartDataPoint(i, round(f, 2)) for i, f in enumerate(fs)]
            self.fchart.min_y, self.fchart.max_y = 0, max(10, round(max(fs) * 1.15))

    def refresh_limits(self, r):
        lim = r["limits"]
        for (k, bit), b in self.lim_cells.items():
            val = lim.get(k, 0)
            if val >> bit & 1:
                b.bgcolor, b.content.value, b.content.color = ft.Colors.ERROR, "ĐANG", ft.Colors.ON_ERROR
            elif val >> (bit + 16) & 1:
                b.bgcolor, b.content.value, b.content.color = ft.Colors.AMBER_300, "ĐÃ XẢY RA", ft.Colors.BLACK
            else:
                b.bgcolor, b.content.value, b.content.color = ft.Colors.SURFACE_CONTAINER_HIGHEST, "—", ft.Colors.ON_SURFACE_VARIANT

    def refresh_cstates(self, r):
        for name, _ in ts.PKG_CSTATES:
            bar, txt = self.pc_bars[name]
            v = r["pc"].get(name)
            bar.value = 0 if v is None else v / 100.0
            txt.value = "—" if v is None else "%.1f %%" % v
        for k in ("c3", "c6", "c7"):
            bar, txt = self.pc_bars[k]
            v = r["core_cstates"][k]
            bar.value = v / 100.0
            txt.value = "%.1f %%" % v


def main(page: ft.Page):
    sim = os.environ.get("TSLINUX_SIMULATE") == "1" or "--simulate" in sys.argv
    try:
        ctl = ts.CPUControl(simulate=sim)
    except ts.MSRError as e:
        page.title = "TSLinux"
        page.add(ft.Container(ft.Card(content=ft.Container(ft.Column([
            ft.Row([ft.Icon(ft.Icons.ERROR_OUTLINE, color=ft.Colors.ERROR), ft.Text("Không truy cập được CPU",
                                                                                    theme_style=ft.TextThemeStyle.TITLE_LARGE)]),
            ft.Text(str(e)),
            ft.Text("Mở bằng lệnh tslinux-gui (tự xin quyền root), hoặc chạy TSLINUX_SIMULATE=1 để xem giao diện mô phỏng.")],
            spacing=12), padding=24)), padding=40))
        return
    UI(page, ctl, sim)


if __name__ == "__main__":
    ft.app(target=main)
