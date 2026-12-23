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
        # 退化：截当前屏幕，便于用户对比模板图为什么没匹配上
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
