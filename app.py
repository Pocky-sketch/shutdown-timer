# -*- coding: utf-8 -*-
"""应用控制器：把所有部件串起来

TimerEngine（计时/保险） + 配置 + 托盘(pystray) + 系统通知(winotify) + 窗口(pywebview)

线程模型：
  - UI 线程   = pywebview 主循环（main.py）
  - tick 线程 = 每 0.25s 推进一次引擎、刷新托盘提示、派发通知
  - tray 线程 = pystray 自己的消息循环
  - JS api 调用 = pywebview 的工作线程
  共享状态都用 self.lock 保护；后台线程绝不直接调用 evaluate_js。
"""
import collections
import os
import threading
import time
import traceback

import core

import logging

logger = logging.getLogger("shutdown_timer")


def log_path():
    return os.path.join(core.app_data_dir(), "app.log")


def log(msg):
    try:
        os.makedirs(core.app_data_dir(), exist_ok=True)
        with open(log_path(), "a", encoding="utf-8") as f:
            f.write(time.strftime("[%Y-%m-%d %H:%M:%S] ") + str(msg) + "\n")
    except OSError:
        pass


class App:
    def __init__(self, icon_path=""):
        self.icon_path = icon_path
        self.cfg = core.load_config()
        self.lock = threading.RLock()
        self.engine = core.TimerEngine(on_event=self._on_engine_event)
        self.window = None
        self.tray = None
        self._pending = collections.deque()
        self._stop = threading.Event()
        self._tray_title = ""
        self._threads = []
        self._quitting = False
        self.frontend_ready = False

    # ══════════════════ 启动自检 ══════════════════

    def mark_frontend_ready(self, w=None, h=None, dpr=None):
        if not self.frontend_ready:
            self.frontend_ready = True
            log(f"前端就绪（ping 已收到） viewport={w}x{h} dpr={dpr}")

    # ══════════════════ 引擎事件 ══════════════════

    def _on_engine_event(self, name):
        # 在引擎锁内被调用，这里只入队，通知在 tick 线程里发
        self._pending.append(name)

    def _drain_events(self):
        while True:
            try:
                name = self._pending.popleft()
            except IndexError:
                break
            try:
                self._handle_event(name)
            except Exception:
                log(f"事件处理异常 {name}: {__import__('traceback').format_exc()}")

    def _handle_event(self, name):
        verb = core.ACTION_VERB.get(self.engine.action, "关机")
        if name == "postpone":
            self._toast("定时关机", "检测到正在使用电脑，已顺延 "
                        f"{core.POSTPONE_SECONDS // 60} 分钟后再检查")
        elif name == "grace":
            self._toast(f"即将{verb}", f"空闲检测通过，{core.FINAL_GRACE} 秒后{verb}，"
                                       "可重新打开程序点「取消关机」反悔")
        elif name == "restored":
            log(f"已恢复上次的定时：剩 {self.engine.remaining_seconds}s")

    def _toast(self, title, msg):
        if not self.icon_path:
            icon = ""
        else:
            icon = self.icon_path
        try:
            from winotify import Notification
            Notification(app_id="定时关机", title=title, msg=msg,
                         icon=icon, duration="short").show()
        except Exception:
            log("通知发送失败: " + traceback.format_exc())

    # ══════════════════ 供 JS 调用的操作 ══════════════════

    def snapshot(self):
        with self.lock:
            snap = self.engine.snapshot()
            snap["config"] = dict(self.cfg)
        snap["system_dark"] = core.is_system_dark()
        return snap

    def start(self, hours, minutes, protect, action):
        try:
            h = int(hours)
            m = int(minutes)
        except (TypeError, ValueError):
            h, m = 0, 0
        h = max(0, h)
        m = max(0, m)
        total = h * 3600 + m * 60
        with self.lock:
            ok, err = self.engine.start(total, bool(protect), str(action))
            if ok:
                self.cfg.update({"hours": h, "minutes": m,
                                 "protect": bool(protect), "action": str(action)})
                core.save_config(self.cfg)
        return {"ok": ok, "error": err, "state": self.snapshot()}

    def cancel(self):
        with self.lock:
            self.engine.cancel()
        return {"ok": True, "state": self.snapshot()}

    def set_theme(self, theme):
        if theme in core.THEMES:
            with self.lock:
                self.cfg["theme"] = theme
                core.save_config(self.cfg)
        return {"theme": self.cfg["theme"]}

    def set_prefs(self, prefs):
        """记下界面上的输入（时长/保护/动作），下次打开还原"""
        if not isinstance(prefs, dict):
            return {"ok": False}
        with self.lock:
            try:
                h = int(prefs.get("hours", self.cfg["hours"]))
                m = int(prefs.get("minutes", self.cfg["minutes"]))
                if 0 <= h <= 24 and 0 <= m <= 59:
                    self.cfg["hours"], self.cfg["minutes"] = h, m
            except (TypeError, ValueError):
                pass
            if "protect" in prefs:
                self.cfg["protect"] = bool(prefs["protect"])
            if prefs.get("action") in core.ACTIONS:
                self.cfg["action"] = prefs["action"]
            core.save_config(self.cfg)
        return {"ok": True}

    # ══════════════════ 窗口 ══════════════════

    def attach_window(self, window):
        self.window = window

    def hide_window(self):
        try:
            if self.window is not None:
                self.window.hide()
            return {"ok": True}
        except Exception:
            log("hide_window 失败: " + traceback.format_exc())
            return {"ok": False}

    def show_window(self):
        try:
            if self.window is not None:
                self.window.show()
                try:
                    self.window.restore()
                except Exception:
                    pass
            return {"ok": True}
        except Exception:
            log("show_window 失败: " + traceback.format_exc())
            return {"ok": False}

    def close_clicked(self):
        """界面右上角 × —— 按既有语义：退出程序，但定时保留（睡眠除外）"""
        with self.lock:
            sleep_running = (self.engine.running
                             and self.engine.action == core.ACTION_SLEEP)
        if sleep_running:
            # 睡眠定时由程序执行，进程退出就没了 → 改为最小化到托盘
            self.hide_window()
            self._toast("定时关机", "睡眠定时需要程序在后台运行，已最小化到托盘")
            return {"action": "hidden"}
        self.quit()
        return {"action": "quit"}

    def quit(self):
        """退出程序（不撤掉系统里的关机/重启定时）"""
        if self._quitting:
            return {"ok": True}
        self._quitting = True
        try:
            with self.lock:
                if self.engine.running and self.engine.action == core.ACTION_SLEEP:
                    self.engine.cancel()      # 睡眠无法在进程退出后存活
        except Exception:
            pass
        try:
            if self.window is not None:
                self.window.destroy()
        except Exception:
            log("destroy 失败: " + traceback.format_exc())
        return {"ok": True}

    def on_closing(self):
        """原生关闭路径（Alt+F4）—— 与界面 × 同语义"""
        with self.lock:
            sleep_running = (self.engine.running
                             and self.engine.action == core.ACTION_SLEEP)
        if sleep_running:
            self.hide_window()
            self._toast("定时关机", "睡眠定时需要程序在后台运行，已最小化到托盘")
            return False
        self._cleanup()
        return True

    def on_closed(self):
        self._cleanup()

    # ══════════════════ 后台线程 ══════════════════

    def start_threads(self):
        t = threading.Thread(target=self._tick_loop, name="timer-tick", daemon=True)
        t.start()
        self._threads.append(t)
        self._start_tray()

    def _tick_loop(self):
        while not self._stop.wait(0.25):
            try:
                with self.lock:
                    self.engine.tick()
                self._drain_events()
                self._update_tray()
            except Exception:
                log("tick 异常: " + traceback.format_exc())

    def _update_tray(self):
        if self.tray is None:
            return
        with self.lock:
            eng = self.engine
            if eng.running:
                h = eng.remaining_seconds // 3600
                m = (eng.remaining_seconds % 3600) // 60
                s = eng.remaining_seconds % 60
                title = f"定时关机 · 剩 {h:02d}:{m:02d}:{s:02d}"
            else:
                title = "定时关机"
        if title != self._tray_title:
            self._tray_title = title
            try:
                self.tray.title = title
            except Exception:
                pass

    # ── 托盘 ──

    def _start_tray(self):
        try:
            import pystray
            from PIL import Image

            image = Image.open(self.icon_path).convert("RGBA") if self.icon_path else self._fallback_image()
            image = image.resize((64, 64))
            menu = pystray.Menu(
                pystray.MenuItem("显示窗口", self._tray_show, default=True),
                pystray.MenuItem("取消定时", self._tray_cancel),
                pystray.MenuItem("退出", self._tray_quit),
            )
            self.tray = pystray.Icon("shutdown-timer", image, "定时关机", menu)
            thr = threading.Thread(target=self.tray.run, name="tray", daemon=True)
            thr.start()
            self._threads.append(thr)
            log("托盘已启动")
        except Exception:
            log("托盘启动失败: " + traceback.format_exc())

    @staticmethod
    def _fallback_image():
        from PIL import Image
        return Image.new("RGBA", (64, 64), (240, 143, 180, 255))

    def _tray_show(self, icon=None, item=None):
        self.show_window()

    def _tray_cancel(self, icon=None, item=None):
        self.cancel()

    def _tray_quit(self, icon=None, item=None):
        self.quit()

    # ── 收尾 ──

    def _cleanup(self):
        self._stop.set()
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass
            self.tray = None

    def stop(self):
        self._cleanup()
