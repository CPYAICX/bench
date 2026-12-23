#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Trae CN 每日自动签到工具（纯 API 模拟）。

流程：读取凭据 → 续期 accessToken（refreshToken 轮换链，链式回写）
      → 查询签到状态 → 提交签到 → 回读积分余额 → 推送通知。

仅限用于本人账号的日常签到，不做批量账号、代理与任何代刷。

用法：
    export TRAE_ACCOUNTS='[{"refreshToken":"..."},...]'   # 或用 trae_accounts.json
    python3 trae_checkin.py                # 正式签到
    python3 trae_checkin.py --dry-run      # 只查状态，不提交 claim
    python3 trae_checkin.py --selftest     # 离线自检，不联网

退出码：0 全部成功；1 有账号签到失败；2 签到成功但推送失败。
"""

import argparse
import base64
import hashlib
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

# ---------------------------------------------------------------------------
# 常量与接口契约（实测来源见 README「接口契约」一节）
# ---------------------------------------------------------------------------

API_BASE = "https://api.trae.cn"
STATUS_URL = API_BASE + "/trae/api/v2/ug/checkin_credits/status"
CLAIM_URL = API_BASE + "/trae/api/v2/ug/checkin_credits/claim"
ENT_USAGE_URL = API_BASE + "/trae/api/v2/pay/ide_user_ent_usage"
EXCHANGE_URL = API_BASE + "/trae/api/v3/oauth/ExchangeToken"

CLIENT_ID = "ono9krqynydwx5"      # 桌面端实测值
PLATFORM_CODE = "IDE_PC"
USER_AGENT = "Trae CN/" + "2026.09" + " (IDE_PC; Electron)"  # 客户端同款 UA，防 WAF

AUTH_PREFIX = "Cloud-IDE-JWT "    # 注意：是 Authorization 值的前缀，不是头名

CODE_OK = 0
CODE_RATE_LIMIT = 9074            # 文案骗人：既是限流也是「设备号无效」的返回码
CODE_ALREADY = (9004, 9095)       # 今日已签到，按成功处理
CODE_AUTH_EXPIRED = 1001          # 未认证，需要续期
CODE_REFRESH_DEAD = 20101         # refreshToken 已被轮换掉/失效，需重新登录提取
CODE_DEVICE_PROOF = 20405         # 续期缺设备证明，需要导出设备密钥

RATE_LIMIT_CODES = (CODE_RATE_LIMIT, 429)

MAX_RETRIES = 5
RETRY_BASE_SLEEP = 2.0
RETRY_JITTER = 3.0
REQUEST_TIMEOUT = 30
AUX_MAX_RETRIES = 2               # 辅助接口（余额）的小重试预算，失败不拖累签到

STATE_VERSION = 1
ENV_ACCOUNTS = "TRAE_ACCOUNTS"
ENV_REFRESH_TOKEN = "TRAE_REFRESH_TOKEN"
ENV_DEVICE_KEY_PEM = "TRAE_DEVICE_KEY_PEM"
ENV_DEVICE_PUB_PEM = "TRAE_DEVICE_PUB_PEM"
ENV_DEVICE_ID = "TRAE_DEVICE_ID"
ENV_MACHINE_ID = "TRAE_MACHINE_ID"

NOTIFY_ENVS = ("TRAE_WECOM_WEBHOOK", "TRAE_PUSHPLUS_TOKEN", "TG_BOT_TOKEN")

ACCOUNT_FIELDS_DOC = (
    '{"refreshToken":"...","accessToken":"...","uid":"...","name":"...",'
    '"deviceId":"...","machineId":"...","deviceKeyPem":"...","devicePubPem":"..."}'
)


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def pick(d, *names, default=None):
    """容忍 camelCase / snake_case 的字段读取。"""
    for n in names:
        if isinstance(d, dict) and d.get(n) is not None:
            return d[n]
    return default


# ---------------------------------------------------------------------------
# 配置层：CLI 参数 > 环境变量 > 账号文件
# ---------------------------------------------------------------------------

class Account(object):
    def __init__(self, raw, index):
        if not isinstance(raw, dict):
            raise ValueError("账号元素必须是 JSON 对象，收到: %r" % (raw,))
        self.refresh_token = raw.get("refreshToken") or raw.get("refresh_token")
        self.access_token = raw.get("accessToken") or raw.get("access_token")
        self.token_expire_at = raw.get("tokenExpireAt") or raw.get("expiredAt")
        self.uid = str(raw.get("uid") or raw.get("userId") or raw.get("name") or "acc%d" % (index + 1))
        self.name = raw.get("name") or self.uid
        self.device_id = raw.get("deviceId")
        self.machine_id = raw.get("machineId")
        self.device_key_pem = raw.get("deviceKeyPem")
        self.device_pub_pem = raw.get("devicePubPem")
        if not self.refresh_token and not self.access_token:
            raise ValueError("账号 %s 缺少 refreshToken（也缺 accessToken）：%s" % (self.uid, ACCOUNT_FIELDS_DOC))


def load_accounts(args):
    """优先级：--accounts-file > TRAE_ACCOUNTS > trae_accounts.json > TRAE_REFRESH_TOKEN。"""
    if args.accounts_file:
        path = args.accounts_file
        if not os.path.isfile(path):
            raise SystemExit("账号文件不存在: %s" % path)
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return parse_accounts(data, source=path)

    env = os.environ.get(ENV_ACCOUNTS, "").strip()
    if env:
        return parse_accounts(json.loads(env), source=ENV_ACCOUNTS)

    for cand in (os.path.join(os.getcwd(), "trae_accounts.json"),
                 os.path.join(script_dir(), "trae_accounts.json")):
        if os.path.isfile(cand):
            with open(cand, "r", encoding="utf-8") as f:
                return parse_accounts(json.load(f), source=cand)

    single = os.environ.get(ENV_REFRESH_TOKEN, "").strip()
    if single:
        return parse_accounts([{"refreshToken": single}], source=ENV_REFRESH_TOKEN)

    raise SystemExit(
        "未找到账号凭据。请设置 %s（单行 JSON 数组）或提供 trae_accounts.json。\n"
        "示例：%s" % (ENV_ACCOUNTS, ACCOUNT_FIELDS_DOC)
    )


def parse_accounts(data, source=""):
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not data:
        raise SystemExit("账号配置必须是非空 JSON 数组（来源: %s）" % source)
    return [Account(raw, i) for i, raw in enumerate(data)]


def apply_env_fallbacks(account):
    """设备四件套：账号字段优先，环境变量兜底。"""
    account.device_id = account.device_id or os.environ.get(ENV_DEVICE_ID)
    account.machine_id = account.machine_id or os.environ.get(ENV_MACHINE_ID)
    account.device_key_pem = account.device_key_pem or os.environ.get(ENV_DEVICE_KEY_PEM)
    account.device_pub_pem = account.device_pub_pem or os.environ.get(ENV_DEVICE_PUB_PEM)


# ---------------------------------------------------------------------------
# 状态持久化：.trae-state/tokens.json + daily-YYYY-MM-DD.json
# ---------------------------------------------------------------------------

def script_dir():
    return os.path.dirname(os.path.abspath(__file__))


def state_dir(args):
    d = args.state_dir or os.environ.get("TRAE_STATE_DIR") or os.path.join(script_dir(), ".trae-state")
    os.makedirs(d, exist_ok=True)
    return d


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(path, 0o600)  # 凭据落盘收紧权限（Windows 上为 best-effort）
    except OSError:
        pass


def load_token_state(sdir):
    data = _read_json(os.path.join(sdir, "tokens.json")) or {}
    data.setdefault("version", STATE_VERSION)
    data.setdefault("accounts", {})
    return data


def save_token_state(sdir, state):
    _write_json(os.path.join(sdir, "tokens.json"), state)


def daily_marker_path(sdir):
    return os.path.join(sdir, "daily-%s.json" % datetime.now().strftime("%Y-%m-%d"))


def load_daily(sdir):
    return _read_json(daily_marker_path(sdir)) or {"uids": {}}


def save_daily(sdir, daily):
    _write_json(daily_marker_path(sdir), daily)


# ---------------------------------------------------------------------------
# HTTP 层：限流藏在 HTTP 200 的 body 业务码里，urlopen 成功后必须再查一次
# ---------------------------------------------------------------------------

def build_headers(account, with_device_id=True):
    headers = {
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json",
        "Authorization": AUTH_PREFIX + account.access_token,
    }
    if with_device_id and account.device_id:
        headers["x-device-id"] = account.device_id
    if account.uid and account.uid.isdigit():
        headers["x-user-id"] = account.uid
    return headers


def post_json(url, headers, body, op, max_retries=MAX_RETRIES):
    """带限流重试的 POST；401/403 硬失败不重试；退避 + 随机抖动。"""
    data = json.dumps(body).encode("utf-8")
    for attempt in range(1, max_retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
            # 关键：HTTP 200 但 body 业务码是限流 → 继续重试
            if isinstance(parsed, dict) and parsed.get("code") in RATE_LIMIT_CODES:
                log("[%s] 限流 body code=%s (%d/%d)" % (op, parsed.get("code"), attempt, max_retries))
            else:
                return parsed, attempt
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise PermissionError("HTTP %d，token 失效或被拒（配置错误不重试）" % e.code)
            try:
                parsed = json.loads(e.read().decode("utf-8"))
                if isinstance(parsed, dict) and parsed.get("code") in RATE_LIMIT_CODES:
                    log("[%s] HTTP %d 且 body 限流 (%d/%d)" % (op, e.code, attempt, max_retries))
                elif isinstance(parsed, dict) and parsed.get("code") is not None:
                    return parsed, attempt  # 其他业务码，重试无意义
            except (ValueError, OSError):
                pass
        except (urllib.error.URLError, TimeoutError, OSError):
            pass  # 网络抖动，重试
        if attempt < max_retries:
            time.sleep(RETRY_BASE_SLEEP + random.uniform(0, RETRY_JITTER))
    raise RuntimeError("[%s] 超过 %d 次重试仍未成功" % (op, max_retries))


# ---------------------------------------------------------------------------
# Token 续期（ExchangeToken + 设备证明）；refreshToken 是轮换链，续期后必须回写
# ---------------------------------------------------------------------------

def _ecdsa_sign_p256(pem_private, message):
    """ECDSA P-256 / SHA-256 签名，返回 DER 签名的 base64（cryptography 默认格式）。"""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    key = load_pem_private_key(pem_private.encode(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("设备私钥必须是 EC P-256（Secp256r1）PEM")
    der = key.sign(message, ec.ECDSA(hashes.SHA256()))
    return base64.b64encode(der).decode()


def renew_token(account):
    """用 refreshToken 换新 accessToken；成功返回 (new_access, new_refresh, expire_at)。

    注意：无论成败，调用方都不得在续期失败时继续用旧 refreshToken 在别处刷新——
    若服务端已消费轮换链节点而本地未拿到新值，只能重新从客户端提取凭据。
    """
    if not account.refresh_token:
        raise RuntimeError("没有 refreshToken，无法续期")
    if not (account.device_key_pem and account.device_id and account.machine_id):
        raise RuntimeError(
            "缺少设备证明材料（deviceKeyPem/deviceId/machineId）。"
            "请在装有 Trae 客户端的电脑运行 trae_get_token.py --export-keys 导出，"
            "或手动重新提取凭据（无设备密钥时 accessToken 过期即失效）。"
        )
    if account.device_key_pem.count("-----BEGIN") == 0:
        # 环境变量里换行常被写成字面 \n，还原成真实换行
        account.device_key_pem = account.device_key_pem.replace("\\n", "\n")
        account.device_pub_pem = (account.device_pub_pem or "").replace("\\n", "\n")

    ts_ms = str(int(time.time() * 1000))
    proof_message = ts_ms.encode("utf-8")  # 签名载体为毫秒时间戳；若实机 20405 持续，需对照客户端 bundle 调整
    signature = _ecdsa_sign_p256(account.device_key_pem, proof_message)

    payload = {
        "RefreshToken": account.refresh_token,
        "ClientID": CLIENT_ID,
        "PlatformCode": PLATFORM_CODE,
        "DeviceInfo": {
            "DeviceID": account.device_id,
            "MachineID": account.machine_id,
            "PublicKey": (account.device_pub_pem or "").replace("\\n", "\n"),
        },
        "DeviceProof": {
            "Timestamp": ts_ms,
            "Signature": signature,
        },
    }
    headers = {"User-Agent": USER_AGENT, "Content-Type": "application/json"}
    resp, _ = post_json(EXCHANGE_URL, headers, payload, op="exchange", max_retries=2)

    code = resp.get("code")
    if code == CODE_DEVICE_PROOF:
        raise RuntimeError("服务端要求设备证明（20405）：签名格式或材料与服务端预期不符，见 README 排错表")
    if code not in (0, None) or not resp:
        raise RuntimeError("续期失败 code=%s message=%s" % (code, resp.get("message")))

    new_access = pick(resp, "accessToken", "access_token", "token")
    new_refresh = pick(resp, "refreshToken", "refresh_token") or account.refresh_token
    expire_in = pick(resp, "expiresIn", "expires_in", "expireIn")
    expire_at = int(time.time() + float(expire_in)) if expire_in else None
    if not new_access:
        raise RuntimeError("续期响应中未找到 accessToken，字段: %s" % sorted(resp.keys()))
    return new_access, new_refresh, expire_at


def ensure_access_token(account, state, sdir, dry_run=False):
    """取可用 accessToken；必要时续期并链式回写。返回 (token, renewed: bool)。"""
    cached = state["accounts"].get(account.uid) or {}
    token = account.access_token or cached.get("accessToken")
    expire_at = account.token_expire_at or cached.get("tokenExpireAt")
    fresh = expire_at and int(expire_at) > time.time() + 300

    if token and fresh:
        account.access_token = token
        return token, False
    if token:
        # 无法判定新鲜度时先试一次：status 返回 1001 再走续期（由调用方处理）
        account.access_token = token
        return token, False

    new_access, new_refresh, expire_at = renew_token(account)
    account.access_token = new_access
    account.refresh_token = new_refresh  # 轮换链：新值立即覆盖，旧值作废
    account.token_expire_at = expire_at
    state["accounts"][account.uid] = {
        "accessToken": new_access,
        "refreshToken": new_refresh,
        "tokenExpireAt": expire_at,
        "updatedAt": int(time.time()),
    }
    save_token_state(sdir, state)  # 链式回写，防轮换链断在旧节点
    log("[%s] refreshToken 已续期并回写缓存" % account.uid)
    return new_access, True


def reauth_on_1001(account, state, sdir):
    """接口返回 1001（未认证）时的兜底续期。"""
    new_access, new_refresh, expire_at = renew_token(account)
    account.access_token = new_access
    account.refresh_token = new_refresh
    account.token_expire_at = expire_at
    state["accounts"][account.uid] = {
        "accessToken": new_access,
        "refreshToken": new_refresh,
        "tokenExpireAt": expire_at,
        "updatedAt": int(time.time()),
    }
    save_token_state(sdir, state)
    return new_access


# ---------------------------------------------------------------------------
# 签到流程
# ---------------------------------------------------------------------------

def describe_code(code, message):
    """错误码 → 人话（错误文案可能与真实原因错位，映射表以实测为准）。"""
    table = {
        CODE_OK: "成功",
        CODE_RATE_LIMIT: "限流/设备号无效（9074）",
        9004: "今日已签到（9004）",
        9095: "今日已签到（9095）",
        CODE_AUTH_EXPIRED: "未认证，需续期（1001）",
        CODE_REFRESH_DEAD: "refreshToken 已失效（20101），请重新提取凭据",
        CODE_DEVICE_PROOF: "缺设备证明（20405），请导出设备密钥",
    }
    base = table.get(code, "code=%s" % code)
    return base + (("：" + str(message)) if message and code not in (CODE_OK,) else "")


def checkin_account(account, state, sdir, dry_run, daily):
    """单账号签到，返回结果 dict。单账号失败不影响其他账号。"""
    res = {"uid": account.uid, "name": account.name, "ok": False,
           "status": "failed", "detail": "", "available_credits": None, "reward": None}
    apply_env_fallbacks(account)

    try:
        if daily["uids"].get(account.uid, {}).get("checkedIn") and not dry_run:
            res.update(ok=True, status="already", detail="今日已签到（本地标记，跳过）")
            return res

        token, _ = ensure_access_token(account, state, sdir, dry_run)

        # 1) 查签到状态（不需要 x-device-id；判定字段是 checked_in，不是 did_checked_in）
        headers = build_headers(account, with_device_id=False)
        body = {"req_source": 1}
        try:
            status, _ = post_json(STATUS_URL, headers, body, op="status")
        except PermissionError:
            token = reauth_on_1001(account, state, sdir)
            headers = build_headers(account, with_device_id=False)
            status, _ = post_json(STATUS_URL, headers, body, op="status")
        if isinstance(status, dict) and status.get("code") == CODE_AUTH_EXPIRED:
            token = reauth_on_1001(account, state, sdir)
            headers = build_headers(account, with_device_id=False)
            status, _ = post_json(STATUS_URL, headers, body, op="status")

        if dry_run:
            res.update(ok=True, status="dry-run",
                       detail="dry-run：checked_in=%s credits=%s（未提交 claim）"
                              % (status.get("checked_in"), status.get("credits")))
            return res

        if status.get("checked_in"):
            res.update(ok=True, status="already", detail="今日已签到（服务端确认）")
            mark_daily(daily, sdir, account.uid, res)
            return res

        # 2) 提交签到 claim（必需 x-device-id，且值必须真实）
        headers = build_headers(account, with_device_id=True)
        claim, _ = post_json(CLAIM_URL, headers, body, op="claim")
        code = claim.get("code")
        if code == CODE_OK:
            res.update(ok=True, status="success",
                       reward=claim.get("credits"),
                       detail="签到成功%s" % ("，+{} 积分".format(claim["credits"]) if claim.get("credits") else ""))
        elif code in CODE_ALREADY:
            res.update(ok=True, status="already", detail=describe_code(code, claim.get("message")))
        else:
            res.update(detail=describe_code(code, claim.get("message")))
            return res  # 9074 冷却等：本轮失败，下轮再补

        # 3) 回读真实余额（total - consumed；claim 里的 credits 只是活动奖励额）
        usage_headers = build_headers(account, with_device_id=True)
        usage, _ = post_json(ENT_USAGE_URL, usage_headers,
                             {"require_usage": True, "req_source": 1},
                             op="usage", max_retries=AUX_MAX_RETRIES)
        summary = usage.get("usage_summary") or {}
        total, used = summary.get("total_amount"), summary.get("consumed_amount")
        if isinstance(total, (int, float)) and isinstance(used, (int, float)):
            res["available_credits"] = total - used
            res["detail"] += "，可用积分 %s" % res["available_credits"]
        else:
            res["detail"] += "，余额查询失败（已降级，不编造数字）"

        mark_daily(daily, sdir, account.uid, res)
        return res

    except PermissionError as e:
        res["detail"] = "鉴权失败（硬失败）：%s" % e
        return res
    except RuntimeError as e:
        msg = str(e)
        if "20101" in msg or CODE_REFRESH_DEAD in msg:
            res["detail"] = "refreshToken 已失效（轮换链断掉或被其他部署消费），请重新提取凭据"
        else:
            res["detail"] = msg
        return res
    except Exception as e:  # 任何意外都归为该账号失败，不拖垮整体
        res["detail"] = "异常：%s: %s" % (type(e).__name__, e)
        return res


def mark_daily(daily, sdir, uid, res):
    daily["uids"][uid] = {
        "checkedIn": bool(res.get("ok")),
        "status": res.get("status"),
        "at": int(time.time()),
    }
    save_daily(sdir, daily)


# ---------------------------------------------------------------------------
# 通知层：企业微信 / PushPlus / Telegram；成功和失败都推，推送失败反映到退出码
# ---------------------------------------------------------------------------

def build_summary(results):
    ok_n = sum(1 for r in results if r["ok"])
    total = len(results)
    if ok_n == total:
        title = "Trae 签到成功｜%d 个账号" % total
    else:
        title = "Trae 签到异常｜%d/%d 失败" % (total - ok_n, total)

    icon = {"success": "✅", "already": "☑️", "dry-run": "🧪", "failed": "❌"}
    lines = [title, ""]
    for r in results:
        lines.append("%s %s(%s)：%s" % (icon.get(r["status"], "❓"), r["name"], r["uid"], r["detail"]))
    return title, "\n".join(lines)


def notify_all(results):
    title, content = build_summary(results)
    channels = []
    wecom = os.environ.get("TRAE_WECOM_WEBHOOK", "").strip()
    if wecom:
        channels.append(("企业微信", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=" + wecom
                         if not wecom.startswith("http") else wecom,
                         {"msgtype": "markdown", "markdown": {"content": title + "\n" + content}}))
    pp = os.environ.get("TRAE_PUSHPLUS_TOKEN", "").strip()
    if pp:
        channels.append(("PushPlus", "https://www.pushplus.plus/send",
                         {"token": pp, "title": title, "content": content, "template": "markdown"}))
    tg_token = os.environ.get("TG_BOT_TOKEN", "").strip()
    tg_chat = os.environ.get("TG_CHAT_ID", "").strip()
    if tg_token and tg_chat:
        channels.append(("Telegram", "https://api.telegram.org/bot%s/sendMessage" % tg_token,
                         {"chat_id": tg_chat, "text": title + "\n" + content,
                          "disable_web_page_preview": True}))

    if not channels:
        log("未配置通知渠道（%s），跳过推送" % "/".join(NOTIFY_ENVS))
        return True

    all_ok = True
    for name, url, payload in channels:
        try:
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(url, data=data,
                                         headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
                                         method="POST")
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                body = resp.read().decode("utf-8", "replace")
            ok_flag = resp.status == 200 and ("errcode" not in body or '"errcode":0' in body)
            log("推送 %s：%s" % (name, "成功" if ok_flag else "异常响应 " + body[:120]))
            all_ok = all_ok and ok_flag
        except Exception as e:
            log("推送 %s 失败：%s: %s" % (name, type(e).__name__, e))
            all_ok = False
    return all_ok


# ---------------------------------------------------------------------------
# 离线自检：--selftest 不联网，验证解析/状态/映射/签名向量
# ---------------------------------------------------------------------------

def selftest():
    failures = []

    def check(name, fn):
        try:
            fn()
            log("PASS  %s" % name)
        except Exception as e:
            failures.append(name)
            log("FAIL  %s -> %s: %s" % (name, type(e).__name__, e))

    def t_parse_accounts():
        accs = parse_accounts([{"refreshToken": "a=.x", "name": "主号"},
                               {"accessToken": "eyJ", "uid": "u2"}])
        assert accs[0].uid and accs[1].uid, "uid 生成失败"
        try:
            parse_accounts([{}])
            raise AssertionError("缺 token 的账号应当报错")
        except ValueError:
            pass

    def t_state_roundtrip():
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            st = load_token_state(td)
            st["accounts"]["u1"] = {"accessToken": "a", "refreshToken": "r"}
            save_token_state(td, st)
            assert load_token_state(td)["accounts"]["u1"]["refreshToken"] == "r"
            d = load_daily(td)
            mark_daily(d, td, "u1", {"ok": True, "status": "success"})
            assert load_daily(td)["uids"]["u1"]["checkedIn"] is True

    def t_code_map():
        assert "已签" in describe_code(9004, "")
        assert "限流" in describe_code(9074, "")
        assert "code=12345" in describe_code(12345, "")

    def t_summary():
        title, content = build_summary([
            {"ok": True, "status": "success", "name": "主号", "uid": "u1", "detail": "签到成功，+150 积分"},
            {"ok": False, "status": "failed", "name": "小号", "uid": "u2", "detail": "限流"},
        ])
        assert "1/2 失败" in title and "❌" in content and "✅" in content

    def t_ecdsa_rfc6979():
        """RFC 6979 A.2.5 P-256/SHA-256 向量：验证签名管线与标准一致。"""
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
        d = int("C9AFA9D845BA75166B5C215767B1D6934E50C3DB36E89B127B8A622B120F6721", 16)
        key = ec.derive_private_key(d, ec.SECP256R1())
        der = key.sign(b"sample", ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        assert r == int("EFD48B2AACB6A8FD1140DD9CD45E81D69D2C877B56AAF991C34D0EA84EAF3716", 16), "r 不符"
        assert s == int("F7CB1C942D657C41D436C7A1B6E29F65F3E900DBB9AFF4064DC4AB2F843ACDA8", 16), "s 不符"
        # 再验证主脚本签名入口能处理 PEM
        pem = key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode()
        sig = _ecdsa_sign_p256(pem, b"sample")
        assert base64.b64decode(sig) == der, "PEM 签名与原始签名不一致"

    check("配置解析", t_parse_accounts)
    check("状态读写", t_state_roundtrip)
    check("错误码映射", t_code_map)
    check("通知文案", t_summary)
    try:
        import cryptography  # noqa
        check("ECDSA P-256 RFC6979 向量", t_ecdsa_rfc6979)
    except ImportError:
        log("SKIP  ECDSA 向量（未安装 cryptography）")

    log("自检完成：%s" % ("全部通过" if not failures else "失败项 %s" % failures))
    return 0 if not failures else 1


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description="Trae CN 每日自动签到")
    parser.add_argument("--dry-run", action="store_true", help="只查状态与余额，不提交 claim")
    parser.add_argument("--no-notify", action="store_true", help="不推送通知")
    parser.add_argument("--accounts-file", help="账号 JSON 文件路径（默认读环境变量或 trae_accounts.json）")
    parser.add_argument("--state-dir", help="状态目录（默认脚本同目录 .trae-state）")
    parser.add_argument("--selftest", action="store_true", help="离线自检，不联网")
    args = parser.parse_args(argv)

    if args.selftest:
        return selftest()

    accounts = load_accounts(args)
    sdir = state_dir(args)
    state = load_token_state(sdir)
    daily = load_daily(sdir)

    results = []
    for acc in accounts:
        log("== 账号 %s (%s) ==" % (acc.name, acc.uid))
        results.append(checkin_account(acc, state, sdir, args.dry_run, daily))

    for r in results:
        log("%s(%s): %s -> %s" % (r["name"], r["uid"], r["status"], r["detail"]))

    if args.no_notify or args.dry_run:
        push_ok = True
    else:
        push_ok = notify_all(results)

    checkin_ok = all(r["ok"] for r in results)
    if not checkin_ok:
        return 1
    if not push_ok:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
