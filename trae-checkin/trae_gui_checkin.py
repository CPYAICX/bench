#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Trae CN 每日签到 GUI 自动化（Windows）。

流程：弹窗询问（确认执行 / 延迟10分钟 / 15秒无操作自动确认）
      → 在当前用户会话启动 Trae CN → 窗口自动最大化
      → 回放用户录制的签到点击脚本 → 关闭本次新开的窗口
      → 鼠标指针复原 → 任务完成。

只做本机自己账号的日常签到。点击脚本用 record_checkin.py 一次性录制。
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
    for key in ("window_title_keyword", "log_dir"):
        cfg.setdefault(key, "")
    cfg.setdefault("trae_exe", "")
    cfg.setdefault("checkin_script", "checkin_script.json")
    cfg.setdefault("popup_countdown_seconds", 15)
    cfg.setdefault("delay_minutes", 10)
    cfg.setdefault("popup_max_delays", 6)
    cfg.setdefault("launch_wait_seconds", 60)
    cfg.setdefault("ui_wait_seconds", 3)
    cfg.setdefault("max_step_delay_seconds", 10)
    cfg.setdefault("close_window_after", True)
    return cfg


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def save_debug_screenshot(cfg, reason):
    d = os.path.join(SCRIPT_DIR, cfg.get("log_dir") or "logs")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "fail-%s.png" % datetime.now().strftime("%Y%m%d-%H%M%S"))
    pyautogui.screenshot(path)
    log("已保存排查截图：%s（原因：%s）" % (path, reason))


# ---------------------------------------------------------------------------
# 弹窗：确认执行 / 延迟10分钟 / 倒计时自动确认
# ---------------------------------------------------------------------------

def show_prompt_popup(cfg):
    """返回 'confirm' 或 'delay'。无操作时倒计时结束自动按确认处理。"""
    import tkinter as tk

    state = {"choice": None,
             "seconds": int(cfg["popup_countdown_seconds"]),
             "delay_minutes": int(cfg["delay_minutes"])}

    root = tk.Tk()
    root.title("Trae 自动签到")
    root.attributes("-topmost", True)
    root.resizable(False, False)

    tk.Label(root, text="即将执行 Trae CN 的自动签到，预计一分钟完成。",
             padx=28, pady=(20, 6), font=("Microsoft YaHei", 11)).pack()
    countdown = tk.Label(root, text="无操作将在 %d 秒后自动确认执行" % state["seconds"],
                         fg="#888888", padx=28, pady=(0, 12))
    countdown.pack()

    btns = tk.Frame(root)
    btns.pack(pady=(0, 18))

    def finish(choice):
        state["choice"] = choice
        root.destroy()

    tk.Button(btns, text="确认", width=10, command=lambda: finish("confirm")).pack(
        side="left", padx=10)
    tk.Button(btns, text="延迟%d分钟" % state["delay_minutes"], width=12,
              command=lambda: finish("delay")).pack(side="left", padx=10)

    # 居中显示
    root.update_idletasks()
    w, h = 420, 170
    root.geometry("%dx%d+%d+%d" % (w, h,
                                   (root.winfo_screenwidth() - w) // 2,
                                   (root.winfo_screenheight() - h) // 2))

    def tick():
        if state["choice"] is not None:
            return
        if state["seconds"] <= 0:
            finish("confirm")
            log("倒计时结束，自动确认执行")
            return
        countdown.config(text="无操作将在 %d 秒后自动确认执行" % state["seconds"])
        state["seconds"] -= 1
        root.after(1000, tick)

    tick()
    root.mainloop()
    return state["choice"] or "confirm"


# ---------------------------------------------------------------------------
# 窗口管理
# ---------------------------------------------------------------------------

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
    log("在当前用户会话启动 Trae：%s" % exe)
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
    """返回 (窗口, 是否由本次脚本新启动)。"""
    win = find_trae_window(cfg["window_title_keyword"])
    if win:
        return win, False
    launch_trae(cfg)
    deadline = time.time() + cfg["launch_wait_seconds"]
    while time.time() < deadline:
        time.sleep(2)
        win = find_trae_window(cfg["window_title_keyword"])
        if win:
            return win, True
    raise SystemExit("等待 %d 秒仍未出现标题含 %r 的 Trae 窗口"
                     % (cfg["launch_wait_seconds"], cfg["window_title_keyword"]))


# ---------------------------------------------------------------------------
# 录制脚本回放
# ---------------------------------------------------------------------------

def load_click_script(cfg):
    path = os.path.join(SCRIPT_DIR, cfg["checkin_script"])
    if not os.path.isfile(path):
        raise SystemExit("尚未录制签到脚本（%s 不存在）。请先运行 record_checkin.py 录制一次"
                         % path)
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    steps = data.get("steps") or []
    if not steps:
        raise SystemExit("签到脚本为空，请重新运行 record_checkin.py 录制")
    return steps


def replay_clicks(win, steps, cfg):
    """按录制脚本回放点击：坐标为录制时相对 Trae 窗口左上角的偏移。"""
    left, top = win.left, win.top
    log("窗口原点 (%d, %d)，回放 %d 个录制点击" % (left, top, len(steps)))
    for i, s in enumerate(steps, 1):
        time.sleep(float(s.get("delay_before", 1.0)))
        x, y = left + int(s["dx"]), top + int(s["dy"])
        log("第 %d/%d 步：点击 (%d, %d)" % (i, len(steps), x, y))
        pyautogui.moveTo(x, y, duration=0.3)
        pyautogui.click()
    time.sleep(1.0)  # 给最后一步页面响应留时间


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def run_checkin(cfg, no_prompt=False):
    if not no_prompt:
        delays = 0
        while True:
            choice = show_prompt_popup(cfg)
            if choice == "confirm":
                break
            delays += 1
            if delays >= int(cfg["popup_max_delays"]):
                log("已延迟 %d 次达到上限，自动开始执行" % delays)
                break
            log("用户选择延迟，%d 分钟后再次询问（第 %d 次）"
                % (cfg["delay_minutes"], delays))
            time.sleep(int(cfg["delay_minutes"]) * 60)

    mouse_before = pyautogui.position()
    log("记录鼠标原位 (%d, %d)" % (mouse_before.x, mouse_before.y))
    try:
        win, launched = wait_for_window(cfg)
        log("Trae 窗口：%r（%s）" % (win.title, "本次新启动" if launched else "此前已在运行"))

        if not activate_window(win):
            save_debug_screenshot(cfg, "无法把 Trae 窗口带到前台")
            raise SystemExit("无法激活 Trae 窗口（可能被全屏窗口挡住），请重试")
        if not win.isMaximized:
            win.maximize()
            time.sleep(1.0)
        log("窗口已最大化")
        time.sleep(cfg["ui_wait_seconds"])

        steps = load_click_script(cfg)
        replay_clicks(win, steps, cfg)
        log("签到流程回放完毕")

        if launched and cfg["close_window_after"]:
            win.close()
            log("已关闭本次新开的 Trae 窗口")
        elif not launched:
            log("Trae 此前已在运行，不关闭已有窗口")

    finally:
        pyautogui.moveTo(mouse_before.x, mouse_before.y, duration=0.5)
        log("鼠标已恢复原位")

    log("任务完成")


def main():
    parser = argparse.ArgumentParser(description="Trae CN 签到 GUI 自动化")
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--no-prompt", action="store_true",
                        help="跳过弹窗直接执行（调试用）")
    args = parser.parse_args()

    set_dpi_aware()
    cfg = load_config(args.config)
    run_checkin(cfg, no_prompt=args.no_prompt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
