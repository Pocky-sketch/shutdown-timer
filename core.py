# -*- coding: utf-8 -*-
"""定时关机 —— 核心逻辑（不依赖界面，可独立测试）

- 计时 + 三段保险机制：到点看空闲 → 使用中顺延 → 空闲后 60 秒反悔窗口
- 三种定时动作：关机 / 重启 / 睡眠
- 进行中的定时（state.json）与用户配置（config.json）的读写

界面层（main.py / api.py / web/）只通过 TimerEngine 与这里交互。
"""
import ctypes
import json
import math
import os
import subprocess
import tempfile
import time

# ── 保险机制参数 ──
IDLE_THRESHOLD = 300      # 空闲判定: 距上次输入 ≥ 5 分钟 = 没人用
POSTPONE_SECONDS = 300    # 使用中顺延: 5 分钟后再检查
FINAL_GRACE = 60          # 判定空闲后: 留 60 秒反悔窗口
FAILSAFE_PAD = 300        # OS 兜底定时比名义时长多 5 分钟(程序崩了也照样关)

MAX_SECONDS = 86400       # 最长 24 小时

# 无控制台进程(pythonw / windowed exe)调用 shutdown.exe 时,
# 不加这个标志 Windows 会为子进程新建终端窗口 => 每次调用都弹一下终端窗。
CREATE_NO_WINDOW = 0x08000000

ACTION_SHUTDOWN = "shutdown"
ACTION_RESTART = "restart"
ACTION_SLEEP = "sleep"
ACTIONS = (ACTION_SHUTDOWN, ACTION_RESTART, ACTION_SLEEP)
ACTION_VERB = {ACTION_SHUTDOWN: "关机", ACTION_RESTART: "重启", ACTION_SLEEP: "睡眠"}
# shutdown.exe 支持定时的动作；睡眠没有系统级定时，由程序在到点时直接执行
_ACTION_FLAG = {ACTION_SHUTDOWN: "/s", ACTION_RESTART: "/r"}

THEMES = ("system", "light", "dark")
DEFAULT_CONFIG = {
    "theme": "system",
    "hours": 0,
    "minutes": 30,
    "protect": True,
    "action": ACTION_SHUTDOWN,
}

MUTEX_NAME = "ShutdownTimer_SingleInstance_PockySketch"
WINDOW_TITLE = "定时关机"
ERROR_ALREADY_EXISTS = 183


# ══════════════════════════════════════════════════════════
#  路径 / 系统接口
# ══════════════════════════════════════════════════════════

def app_data_dir():
    """%LOCALAPPDATA%\\ShutdownTimer —— 配置、进行中的定时状态都放这里"""
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return os.path.join(base, "ShutdownTimer")


def state_path():
    """进行中的定时（重开时用来认出"上次的定时还在跑"）"""
    return os.path.join(app_data_dir(), "state.json")


def config_path():
    """用户偏好（主题、上次时长、保护开关、动作）"""
    return os.path.join(app_data_dir(), "config.json")


def shutdown_cmd(*args):
    """所有 shutdown 调用的唯一出口，保证不弹终端窗口"""
    return subprocess.run(["shutdown", *args],
                          capture_output=True,
                          creationflags=CREATE_NO_WINDOW)


def sleep_now():
    """立即睡眠（SetSuspendState: hibernate=False, force=False, disable_wake=False）"""
    try:
        ctypes.windll.powrprof.SetSuspendState(0, 0, 0)
    except Exception:
        pass


def uptime_seconds():
    """本次开机已运行秒数"""
    k = ctypes.windll.kernel32
    k.GetTickCount64.restype = ctypes.c_ulonglong
    return k.GetTickCount64() / 1000.0


def boot_epoch():
    """本次开机的 Unix 时间戳：状态文件跨开机即作废"""
    return time.time() - uptime_seconds()


def is_system_dark():
    """Windows「应用主题」是否深色（AppsUseLightTheme == 0）"""
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            value, _ = winreg.QueryValueEx(k, "AppsUseLightTheme")
        return int(value) == 0
    except Exception:
        return False


def get_idle_seconds():
    """距上次键盘/鼠标输入多少秒; -1 = API 失败(按'使用中'处理, 保险优先)"""
    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
        tick = ctypes.windll.kernel32.GetTickCount()
        return ((tick - lii.dwTime) & 0xFFFFFFFF) // 1000
    return -1


# ══════════════════════════════════════════════════════════
#  配置
# ══════════════════════════════════════════════════════════

def normalize_config(cfg):
    """把读到的配置收敛到合法取值，坏值回退默认"""
    out = dict(DEFAULT_CONFIG)
    if not isinstance(cfg, dict):
        return out
    if cfg.get("theme") in THEMES:
        out["theme"] = cfg["theme"]
    try:
        h = int(cfg.get("hours", out["hours"]))
        m = int(cfg.get("minutes", out["minutes"]))
        if 0 <= h <= 24 and 0 <= m <= 59:
            out["hours"], out["minutes"] = h, m
    except (TypeError, ValueError):
        pass
    out["protect"] = bool(cfg.get("protect", out["protect"]))
    if cfg.get("action") in ACTIONS:
        out["action"] = cfg["action"]
    return out


def load_config():
    try:
        with open(config_path(), encoding="utf-8") as f:
            return normalize_config(json.load(f))
    except (OSError, ValueError):
        return dict(DEFAULT_CONFIG)


def save_config(cfg):
    """写配置。不按 DEFAULT_CONFIG 过滤键：新增设置项也必须能存下去。"""
    try:
        os.makedirs(app_data_dir(), exist_ok=True)
        with open(config_path(), "w", encoding="utf-8") as f:
            json.dump({**DEFAULT_CONFIG, **cfg}, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


# ══════════════════════════════════════════════════════════
#  计时引擎
# ══════════════════════════════════════════════════════════

class TimerEngine:
    """计时 + 保险机制。

    时间判断走可注入的 now()（默认 time.monotonic），测试里用假时钟推进，
    不需要真的等。所有系统调用（shutdown / 空闲检测 / 睡眠）也可注入。
    """

    def __init__(self, *, now=time.monotonic, wall=time.time,
                 cmd=shutdown_cmd, idle=get_idle_seconds, suspend=sleep_now,
                 on_event=None):
        self._now = now
        self._wall = wall
        self._cmd = cmd
        self._idle = idle
        self._suspend = suspend
        self._on_event = on_event or (lambda name: None)

        self.running = False
        self.final_grace = False
        self.in_postpone = False
        self.deadline = None            # monotonic 截止时刻
        self.remaining_seconds = 0
        self.total_seconds = 0
        self.protect = True
        self.action = ACTION_SHUTDOWN
        self.message = ""               # 短暂提示（错误 / 已取消 / 已恢复 / 已进入关机流程）
        self.message_level = "idle"
        self.message_kind = ""          # error | cancelled | restored | done | ""

    # ---------- 事件 ----------

    def _emit(self, name):
        try:
            self._on_event(name)
        except Exception:
            pass

    # ---------- 查询 ----------

    def remaining_from_deadline(self):
        if self.deadline is None:
            return 0
        return max(0, int(math.ceil(self.deadline - self._now())))

    def status_line(self):
        """一句话状态（托盘提示 / 测试断言用）。返回 (文字, 级别)"""
        verb = ACTION_VERB.get(self.action, "关机")
        if not self.running:
            return (self.message or "等待设置..."), self.message_level
        h = self.remaining_seconds // 3600
        m = (self.remaining_seconds % 3600) // 60
        s = self.remaining_seconds % 60
        if self.final_grace:
            return f"🌙 空闲通过，{m:02d}:{s:02d} 后{verb}（可点取消反悔）", "alert"
        if self.in_postpone:
            return f"♡ 使用中，{m:02d}:{s:02d} 后再次检查", "warn"
        return f"⏳ {h:02d}:{m:02d}:{s:02d} 后{verb}", "active"

    def snapshot(self):
        """给界面的状态快照（纯 dict，可 JSON 序列化）"""
        ends_at = None
        if self.running and self.deadline is not None:
            ends_at = self._wall() + max(0.0, self.deadline - self._now())
        return {
            "running": self.running,
            "grace": self.final_grace,
            "postpone": self.in_postpone,
            "remaining": self.remaining_seconds,
            "total": self.total_seconds,
            "phase_total": (FINAL_GRACE if self.final_grace else
                            POSTPONE_SECONDS if self.in_postpone else self.total_seconds),
            "protect": self.protect,
            "action": self.action,
            "ends_at": ends_at,
            "message": self.message,
            "message_level": self.message_level,
            "message_kind": self.message_kind,
        }

    # ---------- 操作 ----------

    def _set_message(self, text, level="idle", kind=""):
        self.message = text
        self.message_level = level
        self.message_kind = kind

    def start(self, total_seconds, protect=True, action=ACTION_SHUTDOWN):
        """开始计时。返回 (ok, 错误提示)。不合法时状态不变。"""
        if total_seconds <= 0:
            self._set_message("💢 请设置大于 0 的时间", "alert", "error")
            return False, self.message
        if total_seconds > MAX_SECONDS:
            self._set_message("💢 最长支持 24 小时", "alert", "error")
            return False, self.message
        if action not in ACTIONS:
            action = ACTION_SHUTDOWN

        self._cmd("/a")                        # 先撤掉可能存在的旧定时
        if action in _ACTION_FLAG:
            pad = FAILSAFE_PAD if protect else 0
            self._cmd(_ACTION_FLAG[action], "/t", str(total_seconds + pad))

        self.protect = bool(protect)
        self.action = action
        self.total_seconds = total_seconds
        self.deadline = self._now() + total_seconds
        self.running = True
        self.final_grace = False
        self.in_postpone = False
        self.remaining_seconds = total_seconds
        self.message = ""
        self.message_level = "idle"
        self.message_kind = ""
        self.save_state()
        self._emit("started")
        return True, ""

    def cancel(self):
        """取消定时（并撤掉系统里的关机定时）"""
        self._cmd("/a")
        self.clear_state()
        self.running = False
        self.final_grace = False
        self.in_postpone = False
        self.deadline = None
        self.remaining_seconds = 0
        self._set_message("💤 已取消定时关机", "idle", "cancelled")
        self._emit("cancelled")

    def tick(self):
        """推进计时。返回本次发生的事件名列表。"""
        if not self.running:
            return []
        self.remaining_seconds = self.remaining_from_deadline()
        if self.remaining_seconds > 0:
            return []
        if self.protect and not self.final_grace:
            return self.check_user_activity()
        return self._finish()

    def check_user_activity(self):
        """保险机制: 到时的最终裁决——空闲才继续, 使用中顺延"""
        self._cmd("/a")
        idle = self._idle()
        if idle >= IDLE_THRESHOLD:
            # 空闲 → 进入反悔窗口（关机/重启: 由 OS 执行；睡眠: 由程序执行）
            if self.action in _ACTION_FLAG:
                self._cmd(_ACTION_FLAG[self.action], "/t", str(FINAL_GRACE))
            self.final_grace = True
            self.in_postpone = False
            self.deadline = self._now() + FINAL_GRACE
            self.remaining_seconds = FINAL_GRACE
            self.save_state()
            self._emit("grace")
            return ["grace"]

        # 使用中 → 顺延，并重新布 OS 兜底定时
        if self.action in _ACTION_FLAG:
            self._cmd(_ACTION_FLAG[self.action], "/t",
                      str(POSTPONE_SECONDS + FAILSAFE_PAD))
        self.final_grace = False
        self.in_postpone = True
        self.deadline = self._now() + POSTPONE_SECONDS
        self.remaining_seconds = POSTPONE_SECONDS
        self.save_state()
        self._emit("postpone")
        return ["postpone"]

    def _finish(self):
        """倒计时走完：进入最终动作"""
        verb = ACTION_VERB.get(self.action, "关机")
        self.running = False
        self.final_grace = False
        self.in_postpone = False
        self.deadline = None
        self.remaining_seconds = 0
        self.clear_state()
        if self.action == ACTION_SLEEP:
            self._suspend()
            self._set_message("🌙 即将进入睡眠…", "alert", "done")
        elif self.action == ACTION_RESTART:
            self._set_message("🌙 正在重启…", "alert", "done")
        else:
            self._set_message(f"🌙 正在{verb}，晚安...", "alert", "done")
        self._emit("done")
        return ["done"]

    # ---------- 状态持久化 ----------

    def save_state(self):
        """把进行中的定时写盘（关窗/崩溃后重开能认出来）"""
        if not self.running or self.deadline is None:
            return
        try:
            os.makedirs(app_data_dir(), exist_ok=True)
            with open(state_path(), "w", encoding="utf-8") as f:
                json.dump({
                    "boot_epoch": boot_epoch(),
                    "deadline": self._wall() + max(0.0, self.deadline - self._now()),
                    "protect": bool(self.protect),
                    "total": self.total_seconds,
                    "action": self.action,
                    "phase": ("grace" if self.final_grace else
                              "postpone" if self.in_postpone else "counting"),
                }, f)
        except OSError:
            pass

    def clear_state(self):
        try:
            os.remove(state_path())
        except OSError:
            pass

    def restore_state(self):
        """重开时认出上次还没到点的定时。返回 True = 恢复了。"""
        try:
            with open(state_path(), encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            self.clear_state()
            return False
        left = float(st.get("deadline", 0)) - self._wall()
        # 同一次开机的判定要留容差：boot_epoch 由"当前时间 - 开机秒数"算得，
        # 两次计算之间有毫秒级误差，直接 != 比较会永远判定为"跨开机"。
        same_boot = abs(float(st.get("boot_epoch", 0)) - boot_epoch()) < 30
        if not same_boot or left <= 0:
            self.clear_state()
            return False

        self.protect = bool(st.get("protect", True))
        self.action = st.get("action") if st.get("action") in ACTIONS else ACTION_SHUTDOWN
        self.total_seconds = int(st.get("total", 0))
        self.deadline = self._now() + left
        self.remaining_seconds = max(1, int(math.ceil(left)))
        self.final_grace = st.get("phase") == "grace"
        self.in_postpone = st.get("phase") == "postpone"
        self.running = True
        self._set_message("♻ 上次设定的关机仍在进行中，点「取消关机」可撤销", "active", "restored")
        self._emit("restored")
        return True
