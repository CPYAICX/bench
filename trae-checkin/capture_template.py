#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""截取签到按钮模板图（capture_template.py）。

用法：把 Trae 摆到要截的界面（活动页/签到按钮）→ 运行本脚本 →
      回车后屏幕蒙上一层半透明膜 → 按住左键拖框选中按钮 → 松手输入模板名保存。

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
