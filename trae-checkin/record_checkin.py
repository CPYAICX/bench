#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""录制签到点击脚本（record_checkin.py）。

用法：先打开 Trae CN（脚本会自动把它最大化）→ 运行本脚本 → 按回车开始 →
      手动照常完成一次签到（工具记录你的每一次左键点击和时间间隔）→
      按 Esc 结束录制。生成的 checkin_script.json 供 trae_gui_checkin.py 每日回放。

注意：录制期间请勿拖动/移动 Trae 窗口、不要点击其他程序窗口。
"""

import json
import os
import sys
import threading
import time

import pygetwindow as gw
from pynput import keyboard, mouse

try:
    import ctypes
    ctypes.windll.user32.SetProcessDPIAware()  # 与主脚本同一坐标系（物理像素）
except Exception:
    pass

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_PATH = os.path.join(SCRIPT_DIR, "checkin_script.json")
WINDOW_KEYWORD = "Trae"
MAX_RECORD_SECONDS = 300      # 最长录制 5 分钟，防忘记按 Esc
MIN_STEP_DELAY = 0.3          # 步与步之间最短间隔
MAX_STEP_DELAY = 10.0         # 录制中的长时间停顿在回放时截断到 10 秒


def find_window():
    wins = [w for w in gw.getAllWindows()
            if WINDOW_KEYWORD.lower() in (w.title or "").lower()
            and w.width > 0 and w.height > 0]
    wins.sort(key=lambda w: w.width * w.height, reverse=True)
    return wins[0] if wins else None


def main():
    win = find_window()
    if not win:
        raise SystemExit("未找到 Trae 窗口，请先打开 Trae CN 再运行本脚本")
    if not win.isMaximized:
        win.maximize()
        time.sleep(1.0)
    left, top = win.left, win.top
    print("已锁定 Trae 窗口（原点 %d, %d，已最大化）。" % (left, top))
    print("录制规则：左键点击会被记录；按 Esc 结束录制。")
    print("现在请切到 Trae，按回车后开始手动完成一次签到……")
    input("（按回车开始录制）")

    clicks = []
    stop_event = threading.Event()

    def on_click(x, y, button, pressed):
        if pressed and button == mouse.Button.left:
            clicks.append((time.time(), x, y))
            print("  已记录点击 (%d, %d)，当前共 %d 步" % (x, y, len(clicks)))

    def on_key(key):
        if key == keyboard.Key.esc:
            stop_event.set()
            return False  # 停止键盘监听

    start_t = time.time()
    ml = mouse.Listener(on_click=on_click)
    kl = keyboard.Listener(on_press=on_key)
    ml.start()
    kl.start()

    while not stop_event.is_set() and time.time() - start_t < MAX_RECORD_SECONDS:
        time.sleep(0.2)
    ml.stop()
    kl.stop()

    if not clicks:
        raise SystemExit("没有录到任何点击，请重新运行并完成签到操作")
    print("录制结束，共 %d 步" % len(clicks))

    steps = []
    prev = start_t
    for t, x, y in clicks:
        delay = min(max(t - prev, MIN_STEP_DELAY), MAX_STEP_DELAY)
        steps.append({"dx": x - left, "dy": y - top, "delay_before": round(delay, 2)})
        prev = t

    data = {
        "recorded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "window_keyword": WINDOW_KEYWORD,
        "recorded_maximized": True,
        "steps": steps,
    }
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print("已保存签到脚本：%s（%d 步）" % (OUTPUT_PATH, len(steps)))
    print("建议立即运行 python trae_gui_checkin.py --no-prompt 验证回放效果")


if __name__ == "__main__":
    sys.exit(main())
