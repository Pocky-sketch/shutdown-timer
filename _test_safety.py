# -*- coding: utf-8 -*-
"""定时关机 —— 核心逻辑测试（假时钟 + 假 shutdown，不真关机器）

跑法: python _test_safety.py
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import core

# 状态/配置都写到临时目录，不碰真实的 %LOCALAPPDATA%
TMP = tempfile.mkdtemp(prefix="shutdown_timer_test_")
core.state_path = lambda: os.path.join(TMP, "state.json")
core.app_data_dir = lambda: TMP

fails = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, detail)
    if not cond:
        fails.append(name)


class Clock:
    def __init__(self, t=1000.0):
        self.t = t
        self.wall = 1_700_000_000.0

    def now(self):
        return self.t

    def time(self):
        return self.wall

    def advance(self, dt):
        self.t += dt
        self.wall += dt


def new_engine(clock, idle=99999):
    calls = []
    eng = core.TimerEngine(now=clock.now, wall=clock.time,
                           cmd=lambda *a: calls.append(list(a)),
                           idle=lambda: idle,
                           suspend=lambda: calls.append(["sleep"]))
    return eng, calls


# 1. 保护开 + 空闲 → 到点进 60 秒反悔 → 结束
clock = Clock()
eng, calls = new_engine(clock)
eng.start(60, protect=True, action="shutdown")
check("启动: 先撤旧定时, 再布 total+300 兜底",
      calls == [["/a"], ["/s", "/t", "360"]], str(calls))
check("启动: 进入计时", eng.running and eng.remaining_seconds == 60)
clock.advance(60)
ev = eng.tick()
check("到点空闲: 进反悔窗口(60s)", ev == ["grace"] and eng.final_grace, str(ev))
check("到点空闲: 重布 60 秒定时", calls[-2:] == [["/a"], ["/s", "/t", "60"]], str(calls[-2:]))
clock.advance(60)
check("反悔窗口过完: 结束", eng.tick() == ["done"] and not eng.running)

# 2. 保护开 + 使用中 → 顺延 5 分钟
clock = Clock()
eng, calls = new_engine(clock, idle=10)
eng.start(120, protect=True)
clock.advance(120)
ev = eng.tick()
check("使用中: 顺延 300 秒并重新布兜底",
      ev == ["postpone"] and eng.in_postpone and eng.remaining_seconds == 300, str(ev))
check("使用中: 重布 600 秒兜底", calls[-2:] == [["/a"], ["/s", "/t", "600"]], str(calls[-2:]))

# 3. 保护关 → 到点直接结束
clock = Clock()
eng, _ = new_engine(clock)
eng.start(60, protect=False)
clock.advance(60)
check("保护关: 到点直接结束", eng.tick() == ["done"] and not eng.running)

# 4. 漂移: 按截止时刻反算, tick 迟到不累积误差
clock = Clock()
eng, _ = new_engine(clock)
eng.start(3600, protect=False)
clock.advance(3599.7)
eng.tick()
check("漂移: 迟到 3599.7s 仍剩 1 秒", eng.running and eng.remaining_seconds == 1,
      str(eng.remaining_seconds))
clock.advance(1.8)
check("漂移: 再迟 1.8s 立即到点", eng.tick() == ["done"])

# 5. 输入校验
clock = Clock()
eng, _ = new_engine(clock)
check("0 秒被拒", eng.start(0)[0] is False)
check("超 24h 被拒", eng.start(core.MAX_SECONDS + 1)[0] is False)
check("被拒后不进入计时", not eng.running)

# 6. 取消复位
clock = Clock()
eng, calls = new_engine(clock)
eng.start(3600)
eng.cancel()
check("取消: 复位 + 发 /a", not eng.running and calls[-1] == ["/a"]
      and not os.path.exists(core.state_path()))

# 7. 重启 / 睡眠
clock = Clock()
eng, calls = new_engine(clock)
eng.start(60, protect=False, action="restart")
check("重启: 用 /r 布定时", calls[-1] == ["/r", "/t", "60"], str(calls[-1]))
eng.cancel()
clock = Clock()
eng, calls = new_engine(clock)
eng.start(60, protect=False, action="sleep")
check("睡眠: 不给系统布定时", calls == [["/a"]], str(calls))
clock.advance(60)
eng.tick()
check("睡眠: 到点调用睡眠接口", calls[-1] == ["sleep"], str(calls[-1]))

# 8. 状态文件: 关窗后重开能认出定时; 跨开机作废
clock = Clock()
eng, _ = new_engine(clock)
eng.start(3600, protect=True)
eng.save_state()
check("状态文件已写", os.path.exists(core.state_path()))

eng2, _ = new_engine(clock)
check("重开: 恢复上次定时", eng2.restore_state() is True and eng2.running
      and 3595 <= eng2.remaining_seconds <= 3600, str(eng2.remaining_seconds))

with open(core.state_path(), encoding="utf-8") as f:
    data = json.load(f)
data["boot_epoch"] = 0
with open(core.state_path(), "w", encoding="utf-8") as f:
    json.dump(data, f)
eng3, _ = new_engine(clock)
check("跨开机: 不恢复且清掉陈旧状态",
      eng3.restore_state() is False and not eng3.running
      and not os.path.exists(core.state_path()))

# 9. 配置读写
core.save_config(dict(core.DEFAULT_CONFIG, theme="dark", hours=2, minutes=5,
                      protect=False, action="restart"))
cfg = core.load_config()
check("配置: 存后能读回来",
      cfg["theme"] == "dark" and cfg["hours"] == 2 and cfg["action"] == "restart")
core.save_config(core.DEFAULT_CONFIG)

# 10. JS 桥: 公开属性必须全是可调用方法(否则 pywebview 递归 .NET 对象 → 白屏)
from api import JsApi
api = JsApi(object())
bad = [n for n in dir(api) if not n.startswith("_") and not callable(getattr(api, n))]
check("JsApi: 公开属性全是方法(防白屏)", not bad, str(bad))

print("---")
print("TOTAL FAIL:", len(fails))
sys.exit(1 if fails else 0)
