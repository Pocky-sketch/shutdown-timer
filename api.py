# -*- coding: utf-8 -*-
"""JS ↔ Python 桥（pywebview js_api）

注意：pywebview 生成 JS 接口时会递归遍历 js_api 对象，只有下划线开头的属性会被跳过。
所以这里的公开属性必须全部是可调用的方法 —— 不能挂 window / 配置 之类的对象属性，
否则会递归进入 .NET 对象图触发 RecursionError，前端 get 不到 api → 白屏。
"""


class JsApi:
    def __init__(self, app):
        self._app = app

    # ── 状态 ──
    def get_state(self):
        return self._app.snapshot()

    def ping(self, size=None):
        try:
            w = size.get("w") if isinstance(size, dict) else None
            h = size.get("h") if isinstance(size, dict) else None
            dpr = size.get("dpr") if isinstance(size, dict) else None
        except Exception:
            w = h = dpr = None
        self._app.mark_frontend_ready(w, h, dpr)
        return {"ok": True}

    # ── 操作 ──
    def start(self, hours, minutes, protect, action):
        return self._app.start(hours, minutes, protect, action)

    def cancel(self):
        return self._app.cancel()

    def set_theme(self, theme):
        return self._app.set_theme(theme)

    def set_prefs(self, prefs):
        return self._app.set_prefs(prefs)

    # ── 窗口 ──
    def hide_window(self):
        return self._app.hide_window()

    def close_clicked(self):
        return self._app.close_clicked()

    def quit(self):
        return self._app.quit()
