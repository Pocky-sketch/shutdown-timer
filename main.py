# -*- coding: utf-8 -*-
"""定时关机 —— 入口（pywebview / WebView2 原生窗口）

用法: pythonw main.py   （或打包后的 定时关机.exe）
"""
import ctypes
import os
import subprocess
import sys
import time

import webview

import core
from api import JsApi
from app import App, log

if getattr(sys, "frozen", False):
    BUNDLE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    BASE_DIR = os.path.dirname(sys.executable)
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
    BUNDLE_DIR = HERE
    BASE_DIR = HERE

WEB_DIR = os.path.join(BUNDLE_DIR, "web")
WINDOW_TITLE = core.WINDOW_TITLE

WINDOW_W, WINDOW_H = 420, 610

_mutex_handle = None      # 单实例互斥体句柄，必须活着（不能被执行完就回收）


def icon_path():
    for p in (os.path.join(BUNDLE_DIR, "定时关机图标.ico"),
              os.path.join(BASE_DIR, "定时关机图标.ico")):
        if os.path.isfile(p):
            return p
    return ""


def enable_dpi_awareness():
    """PerMonitorV2 高 DPI（否则系统缩放到 125%/150% 时窗口发糊）"""
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


def acquire_single_instance():
    global _mutex_handle
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = ctypes.c_void_p
    k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    _mutex_handle = k.CreateMutexW(None, False, core.MUTEX_NAME)
    return ctypes.get_last_error() != core.ERROR_ALREADY_EXISTS


def focus_existing_window():
    try:
        u = ctypes.windll.user32
        hwnd = u.FindWindowW(None, WINDOW_TITLE)
        if hwnd:
            u.ShowWindow(hwnd, 9)          # SW_RESTORE
            u.SetForegroundWindow(hwnd)
    except Exception:
        pass


# ── WebView2 数据目录 / 残留进程清理 ──

def kill_stale_webview(storage):
    """强杀 python 不会带走 WebView2 子进程；杀命令行指向我们数据目录的残余"""
    try:
        ps = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
              "Get-CimInstance Win32_Process -Filter \"Name='msedgewebview2.exe'\" | "
              "Where-Object { $_.CommandLine -and "
              f"$_.CommandLine.ToLower().Contains('{storage.lower()}') }} | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, timeout=20,
                       creationflags=core.CREATE_NO_WINDOW)
    except Exception:
        pass


def prepare_webview_storage():
    storage = os.path.join(core.app_data_dir(), "webview")
    os.makedirs(storage, exist_ok=True)
    marker = os.path.join(core.app_data_dir(), "running.marker")
    if os.path.exists(marker):
        kill_stale_webview(storage)
    try:
        with open(marker, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass
    return storage, marker


def round_window_corners():
    """Win11 圆角（frameless 窗口靠 DWM 给圆角）"""
    try:
        u = ctypes.windll.user32
        hwnd = u.FindWindowW(None, WINDOW_TITLE)
        if hwnd and hasattr(ctypes.windll, "dwmapi"):
            pref = ctypes.c_int(2)          # DWMWCP_ROUND
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), 33, ctypes.byref(pref), ctypes.sizeof(pref))
    except Exception:
        pass


def main():
    enable_dpi_awareness()
    if not acquire_single_instance():
        focus_existing_window()
        return

    app = App(icon_path())
    api = JsApi(app)
    storage, marker = prepare_webview_storage()

    window = webview.create_window(
        WINDOW_TITLE,
        url=os.path.join(WEB_DIR, "index.html"),
        js_api=api,
        width=WINDOW_W, height=WINDOW_H,
        resizable=False,
        frameless=True,
        easy_drag=False,        # 只允许标题栏拖动（自己实现），否则拖输入框也会移窗口
        shadow=True,
        background_color="#FFF4F9",
        text_select=False,
        zoomable=False,
    )
    app.attach_window(window)

    def on_loaded():
        # frameless 时 pywebview 保留的是客户区尺寸(会比请求的小一圈边框)，这里补正
        try:
            window.resize(WINDOW_W, WINDOW_H)
        except Exception:
            pass
        round_window_corners()
        log("窗口已加载")

    window.events.loaded += on_loaded
    window.events.closing += app.on_closing
    window.events.closed += app.on_closed

    app.start_threads()

    def selfcheck():
        t0 = time.time()
        while time.time() - t0 < 30 and not app.frontend_ready:
            time.sleep(0.25)
        log("启动自检通过" if app.frontend_ready else
            "启动自检失败：前端 30 秒内未调用任何接口（可能白屏）")

    try:
        webview.start(selfcheck, private_mode=False, storage_path=storage)
    finally:
        app.stop()
        try:
            os.remove(marker)
        except OSError:
            pass


if __name__ == "__main__":
    main()
