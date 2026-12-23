# 方案：Trae 自动签到助手（Windows 桌面软件 · Win10/11 x64）

> **给执行代理（桌面端 Trae CN）的话**：本方案自包含，无需其他上下文。请按方案在空目录
> `TraeCheckinApp/` 中完整实现本软件（第五节关键代码直接采用，第六节按规格补齐 UI 胶水层），
> 完成后按第七节打包成 exe 安装包，并按第八节验收。不要自行更换技术选型，不要添加方案外功能。

---

## 一、产品定义

一个**常驻托盘**的 Windows 桌面工具，帮用户每天自动完成 Trae CN 客户端内的签到：

| 功能 | 说明 |
|---|---|
| 录制签到 | 首次使用时，用户手动完成一次签到，软件记录每次左键点击的**相对窗口坐标与时间间隔**，存为回放脚本 |
| 定时执行 | 到达自定义时间后：启动/激活 Trae → 窗口最大化 → 回放录制脚本 → 关闭本次新开窗口 → 鼠标指针复原 |
| 执行前弹窗 | 「即将执行 Trae CN 的自动签到，预计一分钟完成」；按钮：**确认** / **延迟10分钟**；**15 秒无操作自动确认执行** |
| 常驻后台 | 托盘图标 + 右键菜单（立即签到 / 录制签到脚本 / 设置 / 开机自启 / 退出），气泡通知结果 |
| 开机自启 | 写入 HKCU 注册表 Run 键（免管理员、卸载可清），托盘菜单与设置界面均可开关 |
| 自定义执行时间 | 设置界面改每日 HH:MM，启用/停用开关；电脑开晚了当天到点后自动补签 |
| 友好界面 | 全中文 UI；设置窗口表单化；操作有气泡/弹窗反馈 |

合规边界：仅操作用户本人账号的日常签到，不做批量、代理、协议破解。

## 二、技术选型（已定，不得更换）

| 项 | 选择 | 理由 |
|---|---|---|
| 语言 | Python 3.10/3.11（64 位） | 生态成熟，PyInstaller 打包简单 |
| GUI/托盘 | **PySide6**（Qt6） | QSystemTrayIcon、QDialog、表单统一搞定，界面现代 |
| 全局鼠标/键盘监听（录制） | **pynput** | 全局钩子，Esc 可停，exe 打包后可用 |
| 鼠标回放 | **pyautogui** | moveTo 平滑移动 + click，稳定 |
| 窗口管理 | **pygetwindow** | 查找/激活/最大化/关闭 Trae 窗口 |
| 配置与脚本存储 | `%APPDATA%\TraeAutoCheckin\` 下 JSON | 免管理员可写，卸载重装不丢配置 |
| 开机自启 | HKCU `...\CurrentVersion\Run` 注册表键 | 标准做法，无 UAC |
| 定时调度 | 常驻进程内 QTimer 每 30 秒轮询（当日已执行跳过；过点开机补签） | 单进程闭环，不依赖系统任务计划 |
| 打包 | **PyInstaller（--onedir --windowed）+ Inno Setup 6** | 输出带卸载/快捷方式/自启选项的安装包 |

## 三、流程设计

### 3.1 到点执行流程（核心链路）

```
QTimer 轮询到达 time_hhmm（当日未执行）
→ 弹置顶窗：「即将执行 Trae CN 的自动签到，预计一分钟完成」
   确认 → 执行；延迟10分钟 → 10 分钟后重新弹窗（最多 popup_max_delays 次，超过自动执行）
   15 秒无操作 → 自动确认执行
→ 记录鼠标位置
→ 找 Trae 窗口（关键字匹配）；找不到 → 用配置的 Trae.exe 启动（标记 launched=True）
→ Alt 技巧激活窗口 + 最大化
→ 读 checkin_script.json 回放：每步 sleep(delay_before) → moveTo(窗口原点+dx,dy) → click
→ 若 launched 且 close_window_after → win.close()（此前已在运行则不关）
→ 鼠标复原；托盘气泡「签到完成」或失败详情
```

### 3.2 录制流程

```
托盘/设置点「录制签到脚本」
→ 要求 Trae 已打开（未开则提示），自动最大化
→ 3 秒倒计时 → 全局监听左键点击（pynput），实时显示已录步数
→ Esc 结束（或 5 分钟超时自动停）
→ 步骤 = {dx, dy(相对窗口左上角), delay_before(步间隔，截断到 0.3~10s)}
→ 附录当时屏幕分辨率，保存 %APPDATA%\TraeAutoCheckin\checkin_script.json
```

### 3.3 调度规则

- 每 30 秒检查：`now >= 当日 time_hhmm` 且当日未执行 → 触发（过点开机也补签）
- 触发即记 `last_run_date = 今天`，无论执行成功失败当天不再重复
- 设置界面修改时间/开关即时生效（重新加载配置）

## 四、目录结构

```
TraeCheckinApp/
├── main.py                  # 托盘常驻入口（第五节有完整骨架）
├── app/
│   ├── __init__.py
│   ├── config.py            # 配置读写（关键代码）
│   ├── recorder.py          # 点击录制（关键代码）
│   ├── player.py            # 回放执行（关键代码）
│   ├── confirm_dialog.py    # 倒计时弹窗（关键代码）
│   ├── scheduler.py         # 每日调度（关键代码）
│   ├── autostart.py         # 开机自启注册表（关键代码）
│   ├── settings_window.py   # 设置窗口（按第六节规格实现）
│   └── resources/icon.ico   # 应用图标（可用占位 ico，PyInstaller 需要）
├── requirements.txt
├── installer.iss            # Inno Setup 脚本（关键代码）
└── README.md
```

## 五、关键代码（直接采用）

### 5.1 `app/config.py`

```python
import json
import os

APP_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "TraeAutoCheckin")
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
SCRIPT_PATH = os.path.join(APP_DIR, "checkin_script.json")

DEFAULTS = {
    "enabled": True,
    "time_hhmm": "09:30",
    "window_keyword": "Trae",
    "trae_exe": "",
    "countdown_seconds": 15,
    "delay_minutes": 10,
    "max_delays": 6,
    "launch_wait_seconds": 60,
    "ui_wait_seconds": 3,
    "close_window_after": True,
    "autostart": False,
}


class AppConfig(dict):
    @classmethod
    def load(cls):
        os.makedirs(APP_DIR, exist_ok=True)
        data = dict(DEFAULTS)
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data.update(json.load(f))
        except (OSError, ValueError):
            pass
        return cls(data)

    def save(self):
        os.makedirs(APP_DIR, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(dict(self), f, ensure_ascii=False, indent=2)
```

### 5.2 `app/recorder.py`

```python
"""录制一次签到点击：相对 Trae 窗口左上角坐标 + 步间间隔。"""
import json
import os
import threading
import time

import pyautogui
from pynput import keyboard, mouse


def find_trae_window(keyword):
    keyword = (keyword or "Trae").lower()
    wins = [w for w in __import__("pygetwindow").getAllWindows()
            if keyword in (w.title or "").lower() and w.width > 0 and w.height > 0]
    wins.sort(key=lambda w: w.width * w.height, reverse=True)
    return wins[0] if wins else None


class Recorder:
    def __init__(self, window_keyword="Trae", script_path="", max_seconds=300,
                 min_step_delay=0.3, max_step_delay=10.0, on_click=None, log=print):
        self.window_keyword = window_keyword
        self.script_path = script_path
        self.max_seconds = max_seconds
        self.min_step_delay = min_step_delay
        self.max_step_delay = max_step_delay
        self.on_click = on_click          # UI 回调：on_click(count)
        self.log = log
        self._clicks = []
        self._stop_evt = threading.Event()

    def start(self):
        self._win = find_trae_window(self.window_keyword)
        if not self._win:
            raise RuntimeError("请先打开 Trae CN 再录制")
        if not self._win.isMaximized:
            self._win.maximize()
            time.sleep(1.0)
        self._origin = (self._win.left, self._win.top)
        self._start_t = time.time()
        self._ml = mouse.Listener(on_click=self._on_click)
        self._kl = keyboard.Listener(on_press=self._on_key)
        self._ml.start()
        self._kl.start()
        self.log("录制开始：请手动完成一次签到，按 Esc 结束")
        threading.Thread(target=self._timeout_watch, daemon=True).start()

    def _on_click(self, x, y, button, pressed):
        if pressed and button == mouse.Button.left:
            self._clicks.append((time.time(), x, y))
            self.log("已记录第 %d 步点击 (%d, %d)" % (len(self._clicks), x, y))
            if self.on_click:
                self.on_click(len(self._clicks))

    def _on_key(self, key):
        if key == keyboard.Key.esc:
            self._stop_evt.set()
            return False

    def _timeout_watch(self):
        while not self._stop_evt.is_set() and time.time() - self._start_t < self.max_seconds:
            time.sleep(0.2)
        self.stop()

    def stop(self):
        if self._stop_evt.is_set():
            pass
        self._stop_evt.set()
        try:
            self._ml.stop()
            self._kl.stop()
        except Exception:
            pass
        if not self._clicks:
            self.log("未录到任何点击")
            return None
        steps, prev = [], self._start_t
        for t, x, y in self._clicks:
            delay = min(max(t - prev, self.min_step_delay), self.max_step_delay)
            steps.append({"dx": x - self._origin[0], "dy": y - self._origin[1],
                          "delay_before": round(delay, 2)})
            prev = t
        size = pyautogui.size()
        data = {"recorded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "screen": {"w": size.width, "h": size.height},
                "steps": steps}
        os.makedirs(os.path.dirname(self.script_path) or ".", exist_ok=True)
        with open(self.script_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        self.log("签到脚本已保存：%s（%d 步）" % (self.script_path, len(steps)))
        return self.script_path
```

### 5.3 `app/player.py`

```python
"""执行一次签到：启动/激活/最大化 Trae → 回放录制点击 → 关新窗口 → 鼠标复原。"""
import json
import os
import subprocess
import time

import pyautogui
import pygetwindow as gw


def find_trae_window(keyword):
    keyword = (keyword or "Trae").lower()
    wins = [w for w in gw.getAllWindows()
            if keyword in (w.title or "").lower() and w.width > 0 and w.height > 0]
    wins.sort(key=lambda w: w.width * w.height, reverse=True)
    return wins[0] if wins else None


def _activate(win):
    for _ in range(3):
        try:
            if win.isMinimized:
                win.restore()
            pyautogui.keyDown("alt")
            pyautogui.keyUp("alt")
            win.activate()
            time.sleep(0.6)
            if win.isActive:
                return True
        except Exception:
            time.sleep(0.6)
    return bool(win.isActive)


def run_checkin(cfg, script_path, log=print):
    """返回 (ok: bool, message: str)。无论成败，鼠标最后复原。"""
    mouse_before = pyautogui.position()
    launched = False
    win = None
    try:
        win = find_trae_window(cfg.get("window_keyword", "Trae"))
        if not win:
            exe = (cfg.get("trae_exe") or "").strip()
            if not exe:
                return False, "未找到 Trae 窗口，请在设置里填写 Trae.exe 路径"
            log("启动 Trae：%s" % exe)
            subprocess.Popen([exe], cwd=os.path.dirname(exe) or None)
            launched = True
            deadline = time.time() + cfg.get("launch_wait_seconds", 60)
            while time.time() < deadline:
                time.sleep(2)
                win = find_trae_window(cfg.get("window_keyword", "Trae"))
                if win:
                    break
            if not win:
                return False, "启动 Trae 超时"

        if not _activate(win):
            return False, "无法激活 Trae 窗口（前台可能有全屏窗口）"
        if not win.isMaximized:
            win.maximize()
            time.sleep(1.0)
        time.sleep(cfg.get("ui_wait_seconds", 3))

        with open(script_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        steps = data.get("steps") or []
        if not steps:
            return False, "签到脚本为空，请先录制"

        warn = ""
        scr = data.get("screen") or {}
        now = pyautogui.size()
        if scr.get("w") and scr.get("h") and (scr["w"], scr["h"]) != (now.width, now.height):
            warn = "（注意：屏幕分辨率与录制时 %dx%d 不一致，如点错请重新录制）" % (scr["w"], scr["h"])

        left, top = win.left, win.top
        log("窗口原点 (%d, %d)，回放 %d 步" % (left, top, len(steps)))
        for i, s in enumerate(steps, 1):
            time.sleep(float(s.get("delay_before", 1.0)))
            x, y = left + int(s["dx"]), top + int(s["dy"])
            log("第 %d/%d 步点击 (%d, %d)" % (i, len(steps), x, y))
            pyautogui.moveTo(x, y, duration=0.3)
            pyautogui.click()
        time.sleep(1.0)

        if launched and cfg.get("close_window_after", True):
            win.close()
            log("已关闭本次新开的 Trae 窗口")
        return True, "签到完成" + warn
    except Exception as e:
        return False, "签到异常：%s: %s" % (type(e).__name__, e)
    finally:
        pyautogui.moveTo(mouse_before.x, mouse_before.y, duration=0.5)
```

### 5.4 `app/confirm_dialog.py`

```python
"""置顶弹窗：确认 / 延迟N分钟 / 倒计时自动确认。exec() 后读 .choice。"""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout


class ConfirmDialog(QDialog):
    def __init__(self, countdown=15, delay_minutes=10, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Trae 自动签到")
        self.setWindowFlags(Qt.Dialog | Qt.WindowStaysOnTopHint)
        self.choice = "confirm"
        self.left = int(countdown)

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("即将执行 Trae CN 的自动签到，预计一分钟完成。"))
        self.tip = QLabel("无操作将在 %d 秒后自动确认执行" % self.left)
        self.tip.setStyleSheet("color:#888888;")
        lay.addWidget(self.tip)
        row = QHBoxLayout()
        btn_ok = QPushButton("确认")
        btn_later = QPushButton("延迟%d分钟" % delay_minutes)
        btn_ok.clicked.connect(lambda: self._pick("confirm"))
        btn_later.clicked.connect(lambda: self._pick("delay"))
        row.addWidget(btn_ok)
        row.addWidget(btn_later)
        lay.addLayout(row)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(1000)

    def _pick(self, choice):
        self.choice = choice
        self.accept()

    def _tick(self):
        self.left -= 1
        if self.left <= 0:
            self._pick("confirm")
            return
        self.tip.setText("无操作将在 %d 秒后自动确认执行" % self.left)
```

### 5.5 `app/scheduler.py`

```python
"""每日调度：QTimer 每 30 秒轮询；当日到点未执行则触发（含过点补签）。"""
from datetime import datetime

from PySide6.QtCore import QObject, QTimer, Signal, QTime


class Scheduler(QObject):
    fired = Signal()

    def __init__(self, cfg_provider, log=print, parent=None):
        super().__init__(parent)
        self.cfg_provider = cfg_provider   # 返回最新 AppConfig 的函数
        self.log = log
        self.last_run_date = None
        self.timer = QTimer(self)
        self.timer.setInterval(30_000)
        self.timer.timeout.connect(self._check)

    def start(self):
        self.timer.start()

    def mark_ran(self):
        self.last_run_date = datetime.now().strftime("%Y-%m-%d")

    def _check(self):
        cfg = self.cfg_provider()
        if not cfg.get("enabled", True):
            return
        today = datetime.now().strftime("%Y-%m-%d")
        if self.last_run_date == today:
            return
        target = QTime.fromString(cfg.get("time_hhmm", "09:30"), "HH:mm")
        if not target.isValid():
            return
        if QTime.currentTime() >= target:
            self.mark_ran()
            self.log("到达执行时间 %s，触发签到" % cfg.get("time_hhmm"))
            self.fired.emit()
```

### 5.6 `app/autostart.py`

```python
"""开机自启：HKCU Run 注册表键（免管理员；打包 exe 与脚本两种形态都支持）。"""
import os
import sys
import winreg

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "TraeAutoCheckin"


def _command():
    if getattr(sys, "frozen", False):          # PyInstaller 打包后的 exe
        return '"%s"' % sys.executable
    main_py = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
    return '"%s" "%s"' % (sys.executable, main_py)


def is_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def set_enabled(on):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, _command())
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except FileNotFoundError:
                pass
```

### 5.7 `main.py`（托盘常驻骨架）

```python
"""托盘常驻入口。单实例守护 + 托盘菜单 + 调度接线。"""
import sys
import threading

from PySide6.QtCore import QObject, QSharedMemory, QTimer, Signal
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from app.autostart import is_enabled, set_enabled
from app.config import AppConfig, SCRIPT_PATH
from app.confirm_dialog import ConfirmDialog
from app.player import run_checkin
from app.recorder import Recorder
from app.scheduler import Scheduler
from app.settings_window import SettingsWindow   # 第六节规格实现

APP_NAME = "Trae 自动签到助手"


class Worker(QObject):
    done = Signal(bool, str)

    def run(self, cfg):
        ok, msg = run_checkin(cfg, SCRIPT_PATH, log=print)
        self.done.emit(ok, msg)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)

    shm = QSharedMemory(APP_NAME + "_single")   # 单实例守护
    if not shm.create(1):
        sys.exit(0)
    globals()["_shm_ref"] = shm                 # 防 GC 回收

    cfg = AppConfig.load()
    state = {"recorder": None, "delays": 0}

    tray = QSystemTrayIcon(QIcon(":/app/resources/icon.ico"))
    tray.setToolTip(APP_NAME)
    menu = QMenu()
    act_run = QAction("立即签到")
    act_rec = QAction("录制签到脚本")
    act_set = QAction("设置…")
    act_auto = QAction("开机自启")
    act_auto.setCheckable(True)
    act_auto.setChecked(is_enabled())
    act_quit = QAction("退出")
    for a in (act_run, act_rec, act_set, act_auto, act_quit):
        menu.addAction(a)
    tray.setContextMenu(menu)
    tray.show()

    worker = Worker()

    def on_done(ok, msg):
        tray.showMessage(APP_NAME, msg,
                         QSystemTrayIcon.Information if ok else QSystemTrayIcon.Critical)

    worker.done.connect(on_done)

    def execute():
        threading.Thread(target=lambda: worker.run(AppConfig.load()), daemon=True).start()

    def on_fired():
        c = AppConfig.load()
        dlg = ConfirmDialog(c.get("countdown_seconds", 15), c.get("delay_minutes", 10))
        dlg.exec()
        if dlg.choice == "delay":
            state["delays"] += 1
            if state["delays"] < c.get("max_delays", 6):
                QTimer.singleShot(int(c.get("delay_minutes", 10)) * 60_000, on_fired)
                return
        state["delays"] = 0
        execute()

    def toggle_recording():
        r = state["recorder"]
        if r:                                    # 第二次点 = 停止录制
            path = r.stop()
            state["recorder"] = None
            if path:
                tray.showMessage(APP_NAME, "录制完成：%s" % path, QSystemTrayIcon.Information)
            return
        r = Recorder(cfg.get("window_keyword", "Trae"), SCRIPT_PATH,
                     on_click=lambda n: None, log=print)
        try:
            r.start()
        except RuntimeError as e:
            tray.showMessage(APP_NAME, str(e), QSystemTrayIcon.Warning)
            return
        state["recorder"] = r
        tray.showMessage(APP_NAME, "开始录制：手动完成一次签到，再点本菜单停止",
                         QSystemTrayIcon.Information)

    def on_autostart(on):
        set_enabled(on)
        cfg = AppConfig.load()
        cfg["autostart"] = bool(on)
        cfg.save()

    act_run.triggered.connect(execute)
    act_rec.triggered.connect(toggle_recording)
    act_set.triggered.connect(lambda: SettingsWindow(lambda: AppConfig.load()).show())
    act_auto.toggled.connect(on_autostart)
    act_quit.triggered.connect(app.quit)

    sched = Scheduler(lambda: AppConfig.load(), log=print)
    sched.fired.connect(on_fired)
    sched.start()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
```

### 5.8 `requirements.txt`

```
PySide6>=6.6
pyautogui>=0.9.54
pynput>=1.7.6
pygetwindow>=0.0.9
pywin32>=306
Pillow>=10.0
```

### 5.9 `installer.iss`（Inno Setup 6）

```iss
[Setup]
AppId={{7A1C0D52-6B3E-4F8A-9C21-TRAE-CHECKIN-0001}
AppName=Trae 自动签到助手
AppVersion=1.0.0
DefaultDirName={autopf}\TraeAutoCheckin
DefaultGroupName=Trae 自动签到助手
OutputBaseFilename=TraeAutoCheckin-Setup-1.0.0
OutputDir=installer
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=admin
UninstallDisplayName=Trae 自动签到助手

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; Flags: unchecked
Name: "autostart";   Description: "开机自动启动（当前用户，无需管理员权限）"

[Files]
Source: "dist\TraeAutoCheckin\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Trae 自动签到助手"; Filename: "{app}\TraeAutoCheckin.exe"
Name: "{group}\卸载 Trae 自动签到助手"; Filename: "{uninstallexe}"
Name: "{commondesktop}\Trae 自动签到助手"; Filename: "{app}\TraeAutoCheckin.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; \
  ValueName: "TraeAutoCheckin"; ValueData: """{app}\TraeAutoCheckin.exe"""; \
  Tasks: autostart; Flags: uninsdeletevalue

[Run]
Filename: "{app}\TraeAutoCheckin.exe"; Description: "立即启动"; \
  Flags: nowait postinstall skipifsilent
```

> 注意：安装包勾选自启写的是 HKCU Run 键，与软件内「开机自启」开关管理**同一个键**，二者天然同步（软件内改状态直接覆盖安装时的选择）。

## 六、需要桌面端 Trae 实现的部分（规格固定）

### 6.1 `app/settings_window.py`（设置窗口）

QWidget 窗口，标题「Trae 自动签到助手 - 设置」，全中文，含以下控件与行为：

| 区域 | 控件 | 行为 |
|---|---|---|
| 执行计划 | `QTimeEdit`（HH:mm）+ `QCheckBox`「启用每日自动签到」 | 载入 cfg，保存时写回 |
| 签到脚本 | 状态标签（已录制/未录制 + 上次录制时间与分辨率）+ 按钮「录制签到脚本」「试运行回放」 | 录制复用 `Recorder`（录制中按钮变「停止录制」）；试运行直接调 `run_checkin`（子线程） |
| Trae 位置 | `QLineEdit`「Trae.exe 完整路径」+ 「浏览…」（QFileDialog） | 冷启动用 |
| 高级 | `QSpinBox` 倒计时秒(5–60) / 延迟分钟(1–30) / 最大延迟次数(1–12)；`QCheckBox`「执行后关闭新开窗口」 | 写回 cfg |
| 开机自启 | `QCheckBox`（初始值读 `autostart.is_enabled()`） | toggle 时调 `set_enabled` |
| 底部 | 「保存」「取消」 | 保存即写 `config.json`；窗口关闭不退出托盘 |

要求：所有耗时操作（录制/回放）放子线程，不冻结界面；保存后托盘气泡提示成功。

### 6.2 其他

- `app/resources/icon.ico`：生成一个简洁占位图标（如绿色对勾），PyInstaller/Inno 都要用它
- `app/__init__.py`：空文件
- `README.md`：简述安装、录制、设置、卸载四步

## 七、打包发布（Win10/11 x64 exe 安装包）

```bat
:: 1) 构建环境（64 位 Python 3.10/3.11）
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt pyinstaller

:: 2) 开发自测通过后打包（onedir + 无控制台）
pyinstaller --noconfirm --clean --onedir --windowed ^
  --name TraeAutoCheckin ^
  --icon app\resources\icon.ico ^
  --add-data "app\resources\icon.ico;app\resources" ^
  main.py

:: 3) 安装 Inno Setup 6（https://jrsoftware.org/isdl.php），编译安装包
iscc installer.iss
:: 产物：installer\TraeAutoCheckin-Setup-1.0.0.exe
```

要点：`--windowed` 去掉黑控制台；`--onedir` 启动快且 Inno 直接收整个目录；杀软误报属常见现象，发布前可用 VirusTotal 自检。

## 八、验收清单

- [ ] 启动后仅有一个托盘图标（二次启动被单实例守护拦截）
- [ ] 录制：最大化 Trae → 点「录制签到脚本」→ 手动签一次 → 停止 → `checkin_script.json` 生成且步数正确
- [ ] 试运行回放：点击顺序与位置正确、执行后窗口被关闭（新开情形）、鼠标复原
- [ ] 弹窗：15 秒倒计时自动执行；「延迟10分钟」后 10 分钟再次弹窗；「确认」立即执行
- [ ] 调度：改时间到点触发；当天重复触发被跳过；把系统时间推后模拟"晚开机补签"
- [ ] 开机自启：勾选后注册表出现 Run 键，重启后托盘自启；取消勾选键消失
- [ ] 设置窗口所有控件读写 config.json 正确
- [ ] 安装包：干净环境安装 → 桌面/开始菜单快捷方式 → 可选自启生效 → 卸载后 Run 键与程序目录清除
- [ ] exe 双击无黑窗口、无缺 DLL 报错

## 九、排查表

| 现象 | 原因 | 处理 |
|---|---|---|
| 回放点错位置 | 分辨率/缩放变化 | 软件已对比分辨率并警告；重新录制 |
| 无法激活窗口 | 前台全屏程序/前台锁 | 换执行时段；已内置 Alt 技巧重试 3 次 |
| 托盘自启失败 | 注册表键被安全软件清除 | 重新勾选；必要时改用任务计划登录触发 |
| pyautogui 失败 | 远程会话/锁屏 | 任务需在已登录的交互会话运行 |
| exe 被杀软拦截 | 无签名 | 自用可加白名单；正式分发需代码签名 |

## 十、边界与合规

仅用于本人账号的日常签到自动化（等效于"换了个手指点按钮"）。不做批量账号、代理、代刷，不逆向协议。
