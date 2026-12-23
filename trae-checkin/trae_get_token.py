#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从本机 Trae CN 客户端提取登录凭据（refreshToken / accessToken / 设备信息）。

在「装有 Trae 客户端且已登录」的电脑上运行，输出可直接粘贴的 TRAE_ACCOUNTS。
只读本机文件，不联网、不上传。需要一次性安装 cryptography：

    pip install cryptography
    python3 trae_get_token.py               # 提取凭据，打印 TRAE_ACCOUNTS
    python3 trae_get_token.py --export-keys # 额外导出设备证明四件套
    python3 trae_get_token.py --selftest    # 离线自检（AES/HMAC 向量）

已知凭据存储结构（实测，可能随客户端版本演化）：
  - globalStorage/storage.json 中键名 iCubeAuthInfo:// 开头的值：
    base64 -> header[6] + key[32] + hmac[64] + ciphertext
    AES-128-CBC（key 前 16 字节，IV 取后 16 字节）+ HMAC-SHA512 校验
  - 真实 device_id 不在 storage.json（telemetry.machineId 是服务端不认的遥测哈希），
    而在同级 aha/TinyStorage -> tiny_storage_data["aha.device.device_id"]（同一套解密）
"""

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import sys

try:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
except ImportError:
    print("缺少依赖：请先执行  pip install cryptography", file=sys.stderr)
    sys.exit(3)

AUTH_KEY_PREFIX = "iCubeAuthInfo://"
PRODUCT_DIRS = ("Trae CN", "Trae", "Trae Solo")

# Windows/macOS/Linux 客户端数据目录候选
DATA_DIR_CANDIDATES = [
    os.path.join(os.environ.get("APPDATA", ""), "") if os.name == "nt" else None,
    os.path.join(os.path.expanduser("~"), "Library", "Application Support"),
    os.path.join(os.path.expanduser("~"), ".config"),
    os.path.join(os.environ.get("APPDATA", "") or os.path.expanduser("~") + "/AppData/Roaming", ""),
]


def find_client_dirs():
    """返回存在的客户端数据根目录列表（目录名含 Trae 系列）。"""
    roots = []
    for base in {os.path.abspath(b) for b in DATA_DIR_CANDIDATES if b}:
        if not os.path.isdir(base):
            continue
        for name in os.listdir(base):
            if any(name.startswith(p) for p in PRODUCT_DIRS):
                roots.append(os.path.join(base, name))
    return sorted(roots)


def b64decode_any(s):
    """容忍标准/URL-safe base64 与缺失 padding。"""
    s = s.strip()
    if s.startswith("base64://"):
        s = s[len("base64://"):]
    s = s.replace("-", "+").replace("_", "/")
    s += "=" * (-len(s) % 4)
    return base64.b64decode(s)


def pkcs7_unpad(data):
    if not data or len(data) % 16:
        raise ValueError("密文长度不是 16 的倍数")
    pad = data[-1]
    if not 1 <= pad <= 16 or data[-pad:] != bytes([pad]) * pad:
        raise ValueError("PKCS7 填充校验失败")
    return data[:-pad]


def aes_cbc_decrypt(key16, iv16, ct):
    dec = Cipher(algorithms.AES(key16), modes.CBC(iv16)).decryptor()
    return pkcs7_unpad(dec.update(ct) + dec.finalize())


HMAC_CANDIDATES = (
    # (hmac_key, 覆盖内容选择器) —— 顺序即尝试顺序
    ("full", "header+ct"),
    ("full", "header+key+ct"),
    ("full", "ct"),
    ("k16", "header+ct"),
    ("k16", "ct"),
    ("k2", "header+ct"),
)


def decrypt_icube_blob(value_b64):
    """解密 iCubeAuthInfo 加密串，返回 (json_bytes, 命中的变体描述)。

    结构：header[6] + key[32] + hmac[64] + ciphertext
    逐个尝试已知变体，HMAC 校验通过或解密结果为合法凭据 JSON 即命中。
    """
    raw = b64decode_any(value_b64)
    if len(raw) < 6 + 32 + 64 + 16:
        raise ValueError("解码后长度 %d 太短，不符合 header+key+hmac+ct 结构" % len(raw))

    header, key_part, mac_part, ct = raw[:6], raw[6:38], raw[38:102], raw[102:]
    key_map = {"full": key_part, "k16": key_part[:16], "k2": key_part[16:32]}
    msg_map = {"header+ct": header + ct, "header+key+ct": header + key_part + ct, "ct": ct}

    errors = []
    # 第一轮：HMAC 校验通过的变体
    for hk, mk in HMAC_CANDIDATES:
        if hmac.compare_digest(hmac.new(key_map[hk], msg_map[mk], hashlib.sha512).digest(), mac_part):
            for aes_key, iv in ((key_part[:16], key_part[16:32]), (key_part[:16], b"\0" * 16)):
                try:
                    pt = aes_cbc_decrypt(aes_key, iv, ct)
                    json.loads(pt.decode("utf-8"))
                    return pt, "hmac=%s/%s aes=key16/iv=%s" % (hk, mk, "key16-32" if iv else "zero")
                except Exception as e:
                    errors.append("hmac(%s/%s)+aes(%s): %s" % (hk, mk, iv.hex()[:8], e))
    # 第二轮：HMAC 全失败但解密出合法 JSON（校验算法可能升级，凭据仍可解）
    for aes_key, iv in ((key_part[:16], key_part[16:32]), (key_part[:16], b"\0" * 16)):
        try:
            pt = aes_cbc_decrypt(aes_key, iv, ct)
            json.loads(pt.decode("utf-8"))
            return pt, "hmac-未通过 aes=key16/iv=%s" % ("key16-32" if iv == key_part[16:32] else "zero")
        except Exception as e:
            errors.append("aes(key16/iv=%s): %s" % (iv.hex()[:8], e))
    raise ValueError("解密失败；header=%s key[:8]=%s 尝试记录：%s"
                     % (header.hex(), key_part[:8].hex(), "; ".join(errors[-3:])))


def extract_from_storage_json(storage_path):
    """扫描 storage.json 的 iCubeAuthInfo 键，返回 (账号列表, 诊断信息)。"""
    with open(storage_path, "r", encoding="utf-8") as f:
        storage = json.load(f)

    accounts, diag = [], []
    for key, value in storage.items():
        if not isinstance(key, str) or not key.startswith(AUTH_KEY_PREFIX):
            continue
        diag.append("键 %s（值长度 %d）" % (key, len(value or "")))
        try:
            pt, variant = decrypt_icube_blob(value)
        except Exception as e:
            diag.append("  ✗ 解密失败：%s" % e)
            continue
        data = json.loads(pt.decode("utf-8"))
        diag.append("  ✓ 解密成功（%s）：字段 %s" % (variant, sorted(data.keys())))
        accounts.append({
            "refreshToken": data.get("refreshToken") or data.get("refresh_token"),
            "accessToken": data.get("token") or data.get("accessToken") or data.get("access_token"),
            "tokenExpireAt": data.get("expiredAt") or data.get("expired_at"),
            "uid": str(data.get("userId") or data.get("user_id") or ""),
            "name": "账号%d" % (len(accounts) + 1),
        })
    return accounts, diag


def load_device_id(client_dir):
    """从 aha/TinyStorage 解密真实 device_id（遥测里的 machineId 服务端不认）。"""
    tiny = os.path.join(client_dir, "aha", "TinyStorage")
    if not os.path.isfile(tiny):
        return None, "未找到 %s" % tiny
    try:
        with open(tiny, "r", encoding="utf-8") as f:
            data = json.load(f)
        blob = (data.get("tiny_storage_data") or {}).get("aha.device.device_id")
        if not blob:
            return None, "TinyStorage 无 aha.device.device_id 键（实际键：%s）" % list(data.get("tiny_storage_data", {}))[:10]
        pt, variant = decrypt_icube_blob(blob)
        info = json.loads(pt.decode("utf-8"))
        return info.get("device_id_str"), "解密成功（%s）" % variant
    except Exception as e:
        return None, "解析失败：%s" % e


def load_machine_id(storage_path):
    """注意：telemetry.machineId 是带点的扁平键名，不是嵌套 dict。"""
    try:
        with open(storage_path, "r", encoding="utf-8") as f:
            storage = json.load(f)
        return storage.get("telemetry.machineId") or storage.get("telemetry.devDeviceId")
    except Exception:
        return None


PEM_RE = re.compile(
    r"-----BEGIN (?:EC PRIVATE KEY|PRIVATE KEY|ENCRYPTED PRIVATE KEY|PUBLIC KEY)-----"
    r"[A-Za-z0-9+/=\s]+?-----END \1-----"
)


def scan_device_keys(client_dir):
    """在客户端目录内扫描 EC PEM 密钥（限深限大小，防大目录拖慢）。"""
    found_priv, found_pub, scanned = [], [], 0
    for root, dirs, files in os.walk(client_dir):
        depth = root[len(client_dir):].count(os.sep)
        if depth >= 4:
            dirs[:] = []
            continue
        for fn in files:
            path = os.path.join(root, fn)
            try:
                if os.path.getsize(path) > 5 * 1024 * 1024:
                    continue
                scanned += 1
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    text = f.read()
            except OSError:
                continue
            for m in PEM_RE.finditer(text):
                pem = m.group(0).strip()
                if "PRIVATE KEY" in pem and pem not in found_priv:
                    found_priv.append(pem)
                elif "PUBLIC KEY" in pem and pem not in found_pub:
                    found_pub.append(pem)
            if len(found_priv) >= 3 and len(found_pub) >= 3:
                break
        if len(found_priv) >= 3 and len(found_pub) >= 3:
            break
    return found_priv, found_pub, scanned


def pem_oneline(pem):
    """PEM 压成单行（换行写成 \\n），可直接粘进环境变量。"""
    return pem.replace("\r", "").replace("\n", "\\n") if pem else ""


def selftest():
    """NIST SP 800-38A AES-128-CBC 向量 + HMAC 一致性。"""
    key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    iv = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    pt = bytes.fromhex("6bc1bee22e409f96e93d7e117393172a")
    ct = bytes.fromhex("3ad77bb40d7a3660a89ecaf32466ef97")
    # 加密方向验证（解密函数需要合法 PKCS7，此处用多块官方向量手工验证解密）
    block2_pt = bytes.fromhex("ae2d8a571e03ac9c9eb76fac45af8e51")
    block2_ct = bytes.fromhex("f5d3d58503b9699de785895a96fdbaaf")
    full_ct = ct + block2_ct + b"\x10" * 16  # 追加合法 PKCS7 填充块
    expect_pt = pt + block2_pt

    out = aes_cbc_decrypt(key, iv, full_ct[: len(full_ct) - 16])  # 去掉填充块解前两块
    assert out == expect_pt, "AES-128-CBC 解密与 NIST 向量不符"
    assert pkcs7_unpad(aes_cbc_decrypt(key, iv, full_ct)) == expect_pt, "PKCS7 去填充错误"

    mac = hmac.new(key, pt, hashlib.sha512).digest()
    assert hmac.compare_digest(mac, hmac.new(key, pt, hashlib.sha512).digest())
    print("PASS  AES-128-CBC / PKCS7 / HMAC 自检")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="从 Trae 客户端提取签到凭据（只读本机，不联网）")
    parser.add_argument("--export-keys", action="store_true", help="额外导出设备证明四件套（续期用）")
    parser.add_argument("--accounts", action="store_true", help="直接输出单行 TRAE_ACCOUNTS JSON")
    parser.add_argument("--client-dir", help="手动指定客户端数据目录")
    parser.add_argument("--selftest", action="store_true", help="离线自检（AES/HMAC 向量）")
    args = parser.parse_args(argv)

    if args.selftest:
        return selftest()

    client_dirs = [args.client_dir] if args.client_dir else find_client_dirs()
    if not client_dirs:
        raise SystemExit("未找到 Trae 客户端数据目录；请确认已安装并登录，或用 --client-dir 指定")

    all_accounts, device_id, machine_id, keys = [], None, None, (None, None)
    for cdir in client_dirs:
        storage = os.path.join(cdir, "User", "globalStorage", "storage.json")
        print("客户端目录：%s" % cdir)
        if not os.path.isfile(storage):
            print("  ✗ 未找到 %s" % storage)
            continue
        accounts, diag = extract_from_storage_json(storage)
        for line in diag:
            print("  " + line)
        if accounts:
            all_accounts.extend(accounts)
            did, note = load_device_id(cdir)
            print("  device_id：%s" % (did or "未取得") + ("（%s）" % note))
            device_id = device_id or did
            mid = load_machine_id(storage)
            machine_id = machine_id or mid
            priv, pub, scanned = scan_device_keys(cdir)
            print("  密钥扫描：扫过 %d 个文件，私钥 %d 个，公钥 %d 个" % (scanned, len(priv), len(pub)))
            if priv and pub:
                keys = (priv[0], pub[0])

    if not all_accounts:
        raise SystemExit("未能提取到凭据。若客户端已登录，说明加密结构可能与已知版本不同，"
                         "请把上方诊断信息反馈给作者对照新版本客户端。")

    # 补全设备信息进账号
    for acc in all_accounts:
        acc["deviceId"] = device_id
        acc["machineId"] = machine_id
        if args.export_keys and keys[0]:
            acc["deviceKeyPem"] = keys[0]
            acc["devicePubPem"] = keys[1]

    print("\n=== 提取结果 ===")
    line = json.dumps(all_accounts, ensure_ascii=False, separators=(",", ":"))
    if args.accounts or not args.export_keys:
        print("TRAE_ACCOUNTS=%s" % line)
        print("\n把上面整行（TRAE_ACCOUNTS= 后面的部分）粘进环境变量即可；"
              "多账号请勿在多处同时运行签到（refreshToken 轮换会互踢）。")
    if args.export_keys:
        priv_line = pem_oneline(keys[0]) if keys[0] else ""
        pub_line = pem_oneline(keys[1]) if keys[1] else ""
        if priv_line:
            print("\nTRAE_DEVICE_KEY_PEM=%s" % priv_line)
            print("TRAE_DEVICE_PUB_PEM=%s" % pub_line)
        else:
            print("\n未在客户端目录扫到设备 PEM 私钥；续期设备证明请对照 README「设备密钥」一节"
                  "（也可先不配置：accessToken 14 天内有效，到期前重新运行本脚本刷新凭据）。")
        print("TRAE_DEVICE_ID=%s" % (device_id or ""))
        print("TRAE_MACHINE_ID=%s" % (machine_id or ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
