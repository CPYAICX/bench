# 方案：Trae CN 每日自动签到（Windows GUI 鼠标模拟版）

> 本文档是给 AI 助手的完整执行方案。请严格按步骤执行，不需要自行改设计。
> 目标：在这台 Windows 10/11 电脑上，每天定时自动打开 Trae CN 客户端点签到，
> 点完把鼠标指针恢复原位。只操作本机自己的账号，不做批量、代理等任何违规行为。

## 一、目标与原理

- 原理：定时任务拉起/激活 Trae 窗口 → 用"模板图匹配"定位签到入口和按钮 → 模拟鼠标点击 → 恢复鼠标原位。全流程几秒完成。
- 说明：Windows 虚拟显示器需第三方驱动且无法被 pyautogui 点击，故采用等效做法——流程前后保存/恢复鼠标位置。

## 二、前提条件（执行前确认）

1. 本机已安装 Trae CN 客户端并已登录
2. Python 3.10+ 已安装且在 PATH 中
3. 电脑不关机、不注销（任务默认"只在用户登录时运行"）

## 三、要创建的文件

在用户指定的工作目录下创建 `TraeCheckin/` 文件夹，包含以下 5 个文件，内容必须与下面给出的**完全一致**（不要自行重构、不要加多余功能）：

### 文件 1：`trae_gui_checkin.py`（主脚本）

```python
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Trae CN 每日签到 GUI 自动化（Windows）。

流程：记录鼠标位置 → 找到/拉起 Trae 窗口并激活 → 按 config 里的步骤
      逐个用模板图定位按钮并模拟点击 → 把鼠标放回原位。

只做本机自己账号的日常签到。模板图用 capture_template.py 一次性截取。
"""

import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
from datetime import datetime

import pyautogui
import pygetwindow as gw

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(SCRIPT_DIR, "config.json")


def set_dpi_aware():
    """显示缩放≠100% 时，让坐标按物理像素对齐，否则点击位置会偏移。"""
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    for key in ("window_title_keyword", "templates_dir", "log_dir"):
        cfg.setdefault(key, "")
    cfg.setdefault("match_confidence", 0.8)
    cfg.setdefault("launch_wait_seconds", 60)
    cfg.setdefault("ui_wait_seconds", 3)
    cfg.setdefault("trae_exe", "")
    cfg.setdefault("steps", [])
    return cfg


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def save_debug_screenshot(cfg, reason):
    d = os.path.join(SCRIPT_DIR, cfg.get("log_dir") or "logs")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "fail-%s.png" % datetime.now().strftime("%Y%m%d-%H%M%S"))
    pyautogui.screenshot(path)
    log("已保存排查截图：%s（原因：%s）" % (path, reason))
    return path


def find_trae_window(keyword):
    keyword = (keyword or "Trae").lower()
    wins = [w for w in gw.getAllWindows()
            if keyword in (w.title or "").lower() and w.width > 0 and w.height > 0]
    wins.sort(key=lambda w: w.width * w.height, reverse=True)  # 主窗口通常是最大的
    return wins[0] if wins else None


def launch_trae(cfg):
    exe = cfg.get("trae_exe", "").strip()
    if not exe:
        raise SystemExit("未找到 Trae 窗口，且 config.json 未配置 trae_exe。"
                         "请先手动打开 Trae，或把 Trae 安装目录里 Trae.exe 的完整路径填进 config.json")
    log("启动 Trae：%s" % exe)
    subprocess.Popen([exe], cwd=os.path.dirname(exe) or None)


def activate_window(win):
    """把窗口拉到前台。Windows 有前台锁，先点一下 Alt 再激活，失败重试。"""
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


def wait_for_window(cfg):
    win = find_trae_window(cfg["window_title_keyword"])
    if win:
        return win
    launch_trae(cfg)
    deadline = time.time() + cfg["launch_wait_seconds"]
    while time.time() < deadline:
        time.sleep(2)
        win = find_trae_window(cfg["window_title_keyword"])
        if win:
            return win
    raise SystemExit("等待 %d 秒仍未出现标题含 %r 的 Trae 窗口"
                     % (cfg["launch_wait_seconds"], cfg["window_title_keyword"]))


def find_and_click(cfg, step):
    """模板图定位按钮中心并点击；模板缺失时回退 fallback_xy。"""
    tpl = os.path.join(SCRIPT_DIR, cfg["templates_dir"] or "templates", step["template"])
    fallback = step.get("fallback_xy") or None

    if not os.path.isfile(tpl):
        if fallback:
            log("%s：无模板图，使用回退坐标 %s" % (step["name"], fallback))
            pyautogui.moveTo(fallback[0], fallback[1], duration=0.4)
            pyautogui.click()
            return True
        raise SystemExit("缺少模板图 %s —— 请用 capture_template.py 截取，"
                         "或在 config.json 的该步骤里填 fallback_xy" % tpl)

    conf = float(step.get("confidence", cfg["match_confidence"]))
    box = pyautogui.locateOnScreen(tpl, confidence=conf, grayscale=True)
    if box is None:
        save_debug_screenshot(cfg, "未匹配到模板 %s" % step["template"])
        raise SystemExit("屏幕上未找到「%s」的按钮（模板 %s，置信度 %.2f）。"
                         "常见原因：界面缩放比例变了、模板图太旧、按钮被遮挡。"
                         % (step["name"], step["template"], conf))

    center = pyautogui.center(box)
    log("%s：命中模板 %s，点击 (%d, %d)" % (step["name"], step["template"], center.x, center.y))
    pyautogui.moveTo(center.x, center.y, duration=0.4)
    pyautogui.click()
    return True


def run_checkin(cfg):
    mouse_before = pyautogui.position()
    log("记录鼠标原位 (%d, %d)" % (mouse_before.x, mouse_before.y))
    try:
        win = wait_for_window(cfg)
        log("找到 Trae 窗口：%r" % win.title)
        if not activate_window(win):
            save_debug_screenshot(cfg, "无法把 Trae 窗口带到前台")
            raise SystemExit("无法激活 Trae 窗口（可能被别的全屏窗口挡住），请重试")
        time.sleep(cfg["ui_wait_seconds"])

        for step in cfg["steps"]:
            find_and_click(cfg, step)
            time.sleep(float(step.get("wait_after", cfg["ui_wait_seconds"])))

        log("全部步骤执行完毕，签到流程结束")
    finally:
        pyautogui.moveTo(mouse_before.x, mouse_before.y, duration=0.5)
        log("鼠标已恢复原位")


def main():
    parser = argparse.ArgumentParser(description="Trae CN 签到 GUI 自动化")
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    args = parser.parse_args()

    set_dpi_aware()
    cfg = load_config(args.config)
    run_checkin(cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

### 文件 2：`capture_template.py`（模板截取工具）

```python
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""截取签到按钮模板图（capture_template.py）。

用法：把 Trae 摆到要截的界面（活动页/签到按钮）→ 运行本脚本 →
      回车后屏幕蒙上半透明膜 → 按住左键拖框选中按钮 → 松手输入模板名保存。

截好的图放 templates/ 目录，名字与 config.json 各步骤的 template 字段对应。
"""

import os
import sys
import tkinter as tk
from tkinter import simpledialog
from datetime import datetime

import pyautogui

try:
    import ctypes
    ctypes.windll.user32.SetProcessDPIAware()  # 与主脚本同一坐标系（物理像素）
except Exception:
    pass

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATES_DIR = os.path.join(SCRIPT_DIR, "templates")


def capture_region():
    full = pyautogui.screenshot()
    print("全屏截图完成（%dx%d），请在弹出的蒙层上拖拽框选按钮区域……"
          % (full.size[0], full.size[1]))

    root = tk.Tk()
    root.attributes("-fullscreen", True)
    root.attributes("-topmost", True)
    root.attributes("-alpha", 0.28)   # 半透明：能看见后面真实屏幕
    root.configure(bg="black", cursor="crosshair")

    canvas = tk.Canvas(root, bg="black", highlightthickness=0)
    canvas.pack(fill=tk.BOTH, expand=True)
    rect = canvas.create_rectangle(0, 0, 0, 0, outline="#00ff66", width=2)
    start = {"x": 0, "y": 0, "dragging": False}

    def on_press(e):
        start.update(x=e.x, y=e.y, dragging=True)
        canvas.coords(rect, e.x, e.y, e.x, e.y)

    def on_drag(e):
        if start["dragging"]:
            canvas.coords(rect, start["x"], start["y"], e.x, e.y)

    def on_release(e):
        if not start["dragging"]:
            return
        root.quit()
        root.destroy()
        globals()["_selected"] = (min(start["x"], e.x), min(start["y"], e.y),
                                  max(start["x"], e.x), max(start["y"], e.y))

    canvas.bind("<ButtonPress-1>", on_press)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_release)
    root.bind("<Escape>", lambda e: (root.destroy(), sys.exit(0)))
    root.mainloop()
    return full, globals()["_selected"]


def main():
    os.makedirs(TEMPLATES_DIR, exist_ok=True)
    input("请先把 Trae 摆到目标界面（如打开活动页露出签到按钮），然后按回车开始截屏……")
    full, (x1, y1, x2, y2) = capture_region()

    if x2 - x1 < 8 or y2 - y1 < 8:
        raise SystemExit("框选区域太小（至少 8x8 像素），请重新运行框选")
    crop = full.crop((x1, y1, x2, y2))

    name = simpledialog.askstring("模板名", "给这张模板起个名字（如 entry / checkin）：")
    if not name:
        raise SystemExit("未输入模板名，已放弃保存")
    name = name.strip().replace(".png", "")
    path = os.path.join(TEMPLATES_DIR, "%s.png" % name)
    crop.save(path)
    print("已保存模板：%s（%dx%d 像素）" % (path, crop.size[0], crop.size[1]))
    print("接着把它填进 config.json 对应步骤的 template 字段，"
          "如 \"template\": \"%s.png\"" % name)


if __name__ == "__main__":
    main()
```

### 文件 3：`config.json`

```json
{
  "window_title_keyword": "Trae",
  "trae_exe": "",
  "templates_dir": "templates",
  "log_dir": "logs",
  "match_confidence": 0.8,
  "launch_wait_seconds": 60,
  "ui_wait_seconds": 3,
  "steps": [
    {
      "name": "签到入口",
      "template": "entry.png",
      "fallback_xy": null,
      "wait_after": 3
    },
    {
      "name": "签到按钮",
      "template": "checkin.png",
      "fallback_xy": null,
      "wait_after": 2
    }
  ]
}
```

### 文件 4：`requirements.txt`

```
pyautogui>=0.9.54
opencv-python>=4.8
Pillow>=10.0
pygetwindow>=0.0.9
pywin32>=306
```

### 文件 5：`register_task.bat`（一键注册每日计划任务）

```bat
@echo off
chcp 65001 >nul
rem ============================================================
rem  注册 Windows 计划任务：每天定时运行 Trae 签到脚本
rem  用法：直接双击运行，或改下面的 TASK_TIME 再运行
rem  删除任务：schtasks /Delete /TN TraeAutoCheckin /F
rem ============================================================

rem 签到时间，24 小时制（HH:MM）
set TASK_TIME=09:30

set SCRIPT_DIR=%~dp0
set TASK_NAME=TraeAutoCheckin

rem 找到 python 完整路径（要求 python 已在 PATH 中）
for /f "delims=" %%i in ('where python') do (
    set PYTHON_EXE=%%i
    goto :found
)
echo [错误] 未找到 python，请先安装并加入 PATH
pause
exit /b 1

:found
echo 计划任务：%TASK_NAME%  每天 %TASK_TIME% 运行
echo Python  ：%PYTHON_EXE%
echo 脚本    ：%SCRIPT_DIR%trae_gui_checkin.py

set TR="\"%PYTHON_EXE%\" \"%SCRIPT_DIR%trae_gui_checkin.py\""
schtasks /Create /F /TN %TASK_NAME% /SC DAILY /ST %TASK_TIME% /TR %TR%
if errorlevel 1 (
    echo [失败] 注册未成功，请以管理员身份重试，或手动在任务计划程序里创建
) else (
    echo [完成] 已注册！注意：任务默认"只在用户登录时运行"，请勿锁屏注销。
    echo        手动试跑：schtasks /Run /TN %TASK_NAME%
)
pause
```

## 四、执行步骤（AI 助手按顺序做）

1. **创建文件**：按第三节内容在 `TraeCheckin/` 下创建全部 5 个文件（内容原样复制，不改写）
2. **装依赖**：`pip install -r requirements.txt`
3. **语法自检**：`python -m py_compile trae_gui_checkin.py capture_template.py`，应无输出报错
4. **引导用户截模板图**（需要用户配合，共截两张）：
   - 让用户把 Trae CN 打开并点进活动/积分页，露出签到入口图标
   - 运行 `python capture_template.py`，用户按回车后拖框选中**签到入口图标**，模板名输入 `entry`
   - 再运行一次，拖框选中**签到按钮**，模板名输入 `checkin`
   - 提醒用户：模板框要紧凑（只框按钮本身）；截完后不要改系统显示缩放
5. **手动试跑**：`python trae_gui_checkin.py`
   - 预期日志顺序：记录鼠标原位 → 找到 Trae 窗口 → 命中 entry 模板点击 → 命中 checkin 模板点击 → 全部步骤执行完毕 → 鼠标已恢复原位
   - 若报"未找到模板"：查看 `logs/fail-*.png`，对照后重截模板，或把 `match_confidence` 降到 0.7 再试
6. **注册定时任务**：以管理员身份运行 `register_task.bat`（默认每天 09:30，可改 bat 里的 `TASK_TIME`）
7. **验证计划任务**：`schtasks /Query /TN TraeAutoCheckin`，应显示 Ready；可再执行 `schtasks /Run /TN TraeAutoCheckin` 立即触发一次验证端到端流程

## 五、验收清单

- [ ] 5 个文件创建齐全，py_compile 通过
- [ ] templates/ 下有 entry.png 和 checkin.png
- [ ] 手动运行主脚本：Trae 窗口被激活、两个按钮被点中、鼠标回到原位
- [ ] Trae 活动页显示"今日已签到"
- [ ] `schtasks /Query /TN TraeAutoCheckin` 返回 Ready
- [ ] 同日再跑一次不应误点（可选：让用户确认按钮点过之后界面状态）

## 六、常见问题排查（如实处理，不要绕过）

| 现象 | 原因 | 处理 |
|---|---|---|
| 点击位置有偏移 | 显示缩放/DPI 变了 | 在当前缩放下重新截模板图 |
| 屏幕上未找到模板 | 按钮被遮挡/界面改版 | 看 logs/fail-*.png，重截模板或降低置信度 |
| 无法激活 Trae 窗口 | 前台有全屏窗口/前台锁 | 换个定时时段；脚本已内置 Alt 技巧重试 3 次 |
| 计划任务不跑 | 电脑休眠/未登录 | 电源设置禁止休眠；任务需登录状态运行 |
| 冷启动超时 | trae_exe 未配置 | 找到 Trae 安装目录 Trae.exe 完整路径填入 config.json |

## 七、边界与合规

仅用于本人账号的日常签到。不做批量账号、代理、代刷，不改协议签名，不碰服务端接口。
