# Trae 自动签到工具 — 实施计划

## 一、摘要

从零构建一个 **Trae CN（国内版）每日自动签到工具**，纯 Python 实现放在新目录 `/workspace/trae-checkin/`。核心方案为**纯 API 模拟**（不依赖浏览器自动化）：从 Trae 客户端本地凭据出发，完成「token 续期 → 查询签到状态 → 提交签到 → 回读积分余额 → 推送通知」闭环，并支持**本地定时任务**与 **GitHub Actions** 两种无人值守运行方式。主脚本除可选的 `cryptography`（用于 token 续期签名/缓存加密）外零第三方依赖。

范围决策（用户跳过澄清后按主流方案默认）：
- 目标版本：**Trae CN 国内版**（接口契约已有实测资料，国际版不在本期范围）
- 运行环境：**本地 cron / Windows 任务计划 + GitHub Actions** 双支持（脚本天然兼容青龙面板）
- 技术方案：**纯 API 模拟**，附一个从客户端 `storage.json` 一键提取凭据的辅助脚本

## 二、现状分析

### 工作区现状
`/workspace` 当前是 frappe/bench 代码库，与本项目无关。本项目为全新独立项目，落在子目录 `/workspace/trae-checkin/`，不改动 bench 仓库任何文件。

### 技术调研结论（实测契约，来自社区实测文章与开源项目 L0NE-6/Trae-AutoCheckin、juejin Serverless 复盘）

**核心接口**（域名 `https://api.trae.cn`，响应为扁平结构，非 `{code,data}` 包裹）：

| 用途 | 接口 | 关键点 |
|---|---|---|
| 签到状态 | `POST /trae/api/v2/ug/checkin_credits/status` | body `{"req_source":1}`；已签判定字段是 **`checked_in`**（不是 `did_checked_in`） |
| 签到领取 | `POST /trae/api/v2/ug/checkin_credits/claim` | 同 payload；**必需 `x-device-id` 头**且值必须真实（缺失→9004，假值→9074，真值→0） |
| 积分余额 | `POST /trae/api/v2/pay/ide_user_ent_usage` | body `{"require_usage":true,"req_source":1}`；可用积分 = `usage_summary.total_amount - usage_summary.consumed_amount`（注意：签到响应里的 `credits:150` 只是活动奖励额，不是余额） |
| Token 续期 | `POST /trae/api/v3/oauth/ExchangeToken` | 2026-09 起要求设备证明：DeviceInfo（device_id/machine_id/公钥）+ DeviceProof（ECDSA P-256 签名）；ClientID `ono9krqynydwx5`、PlatformCode `IDE_PC` |

**认证与请求头**：
- `Authorization: Cloud-IDE-JWT <accessToken>`（注意是值的**前缀**，不是头名）
- `x-device-id`：claim 必需；`x-user-id` / `X-User-Region` 建议带上
- 需设置真实感 `User-Agent`（迁移到 urllib 时头差异会触发 WAF，实测踩坑）

**Token 机制**：
- accessToken 寿命约 14 天；refreshToken 是**轮换链**——每次续期产生新值、旧值立即作废，必须回写缓存；同一账号严禁多处同时刷新
- 错误码语义：`0` 成功；`9004`/`9095` 今日已签（按成功处理）；`9074` 限流/设备号无效（HTTP 200 + body 业务码，**不能只在 HTTPError 分支处理**）；`1001` 未认证需续期；`20101` refreshToken 已失效需重新登录；`20405` 缺设备证明

**凭据来源（本机客户端）**：
- 登录态：`User/globalStorage/storage.json` 中 `iCubeAuthInfo://` 开头的键（Windows `%APPDATA%\Trae CN\`，macOS `~/Library/Application Support/Trae CN/`，Linux `~/.config/Trae CN/`）；base64 解开后为 `header[6] + key[32] + hmac[64] + ciphertext`，AES-CBC + SHA-512 校验，解出 `token/refreshToken/expiredAt/userId`
- 真实 device_id：**不在 storage.json**（`telemetry.machineId` 是遥测哈希服务端不认），在同目录 `aha/TinyStorage` → `tiny_storage_data["aha.device.device_id"]` 加密串，同一套解密得 `device_id_str`
- 设备 ECDSA 密钥：从客户端存储导出（具体键名实现时以真机验证为准）

**已知工程坑（必须在实现中体现）**：
1. 限流/业务错误藏在 HTTP 200 的 body code 里，urlopen 成功后必须再查业务码
2. 401/403 直接硬失败不重试（凭据错重试无意义）；重试需退避+随机抖动
3. 辅助接口（余额）用独立的小重试预算（≤2 次），失败降级不编造数字
4. 成功和失败都要推送通知（只推成功 = 无效监控）；推送失败要反映到退出码
5. 9074 文案「参与用户太多」具有误导性，真实原因往往是设备号无效

## 三、实施方案

### 目标文件结构（全部新建于 `/workspace/trae-checkin/`）

```
trae-checkin/
├── trae_checkin.py            # 主脚本：签到全流程（自包含单文件）
├── trae_get_token.py          # 凭据提取助手（在装有 Trae 客户端的电脑上运行）
├── trae_accounts.example.json # 多账号配置示例
├── .github/workflows/checkin.yml
└── README.md                  # 使用说明（工具交付的必要组成）
```

设计原则：两个 Python 脚本**各自自包含**（无共享模块），便于单文件拷入青龙/服务器。

### 1. `trae_checkin.py` — 主脚本（纯标准库，`cryptography` 可选增强）

**配置层**（优先级：CLI 参数 > 环境变量 > 账号文件）：
- 多账号：`TRAE_ACCOUNTS`（单行 JSON 数组，元素含 `refreshToken`/`accessToken`/`uid`/`name`/`deviceId`/`deviceKeyPem`/`devicePubPem`/`machineId`）或本地文件 `trae_accounts.json`
- 单账号兼容：`TRAE_REFRESH_TOKEN`
- 设备证明：`TRAE_DEVICE_KEY_PEM` / `TRAE_DEVICE_PUB_PEM` / `TRAE_DEVICE_ID` / `TRAE_MACHINE_ID`（账号内字段优先，环境变量兜底）
- 状态目录：`TRAE_STATE_DIR`（默认脚本同目录 `.trae-state/`）
- 通知渠道（全部可选）：`TRAE_PUSHPLUS_TOKEN`、`TRAE_WECOM_WEBHOOK`（企业微信群机器人 key）、`TG_BOT_TOKEN`+`TG_CHAT_ID`
- CLI：`--dry-run`（只查状态不提交 claim，首次安全试跑）、`--no-notify`、`--state-dir`、`--accounts-file`

**HTTP 层**（`urllib`）：
- 统一 `post_json()`：显式设置 `User-Agent`（客户端同款 UA 串）、`Content-Type: application/json`、`Authorization: Cloud-IDE-JWT ...`、`x-device-id`
- 重试策略：退避+随机抖动；`code in (9074,)` 或网络错误/超时→重试；HTTP 401/403→抛 `PermissionError` 硬失败不重试；HTTP 200 但 body 业务码限流→继续重试（关键坑）
- 余额查询单独限制 `max_retries=2`，失败降级不编造

**签到流程**（每账号独立、单账号失败不影响其他账号）：
1. 读状态文件 → 今日已签（按 `uid+日期` 标记）→ 跳过
2. 取缓存 accessToken：未过期且 `1001` 未出现 → 直接复用；否则用 refreshToken 调 `ExchangeToken` 续期（有设备密钥时附带 DeviceProof；无 `cryptography` 时跳过续期并告警提示安装）
3. **续期成功后立即链式回写**新 refreshToken/accessToken 到状态文件（防轮换链断裂）
4. `status` 查询 → `checked_in=true` → 记已签（9004/9095 同样按已签处理）
5. `claim` 提交（`code=0` 成功；`9074` 冷却记入本轮结果）
6. `ide_user_ent_usage` 回读真实余额（`total-consumed`）
7. 写当日已签标记

**Token 续期签名**：用 `cryptography` 做 ECDSA P-256 私钥加载与签名。签名格式（DER/raw r||s）做成内部常量，默认按参考资料实现；若实机返回 `20405` 则在验证步骤里迭代调整。

**通知层**：三渠道（企业微信 webhook / PushPlus / Telegram），`markdown` 汇总每账号「状态 + 奖励/余额 + 错误原因」。**成功与失败都推送**，失败标题单独标注（如「签到异常｜N 项失败」）并附原始错误信息；推送失败记入退出码。

**退出码约定**：`0` 全部成功；`1` 有账号签到失败；`2` 签到成功但推送失败。日志同时输出 stdout。

**状态持久化**：`.trae-state/tokens.json`（轮换后的凭据，权限 0600）+ `.trae-state/daily-YYYY-MM-DD.json`（当日已签标记）。Actions 环境下经 Fernet 加密存入 Actions Cache。

### 2. `trae_get_token.py` — 凭据提取助手（桌面端一次性运行，依赖 `cryptography`）

- 自动定位三平台客户端数据目录（`Trae CN` / `Trae` 目录名都探测）
- 扫描 `storage.json` 中所有 `iCubeAuthInfo://` 键 → AES 解密 + SHA-512 校验 → 提取 `refreshToken/userId/expiredAt`
- 解析 `aha/TinyStorage` → 真实 `device_id_str`
- 读取 `telemetry.machineId`（注意是**带点的扁平键名** `storage["telemetry.machineId"]`，不是嵌套 dict）
- 从客户端存储探测设备 ECDSA 密钥对并导出 PEM（具体键名以真机验证为准；找不到时打印引导提示，续期可先不配密钥、token 过期前 14 天内手动重跑提取）
- 输出可直接粘贴的 `TRAE_ACCOUNTS=[...]` 单行 JSON；`--export-keys` 单独打印四个设备变量；失败时打印诊断信息（键名列表、密文长度）便于迭代
- 明确声明：仅读取本机已登录凭据、不联网上传

### 3. `.github/workflows/checkin.yml`

- 触发：`schedule: cron "23 16 * * *"`（UTC，即北京时间次日 00:23）+ `workflow_dispatch`；`concurrency` 防并行（refreshToken 轮换并发即互踢）；`permissions: contents: read`
- 步骤：checkout → setup-python 3.11 → `pip install cryptography` → `actions/cache` 恢复加密状态（key `trae-state-v1-<run_id>`，restore-keys 前缀命中最新）→ 用 `TRAE_CACHE_KEY` Fernet 解密出 `tokens.json` → 运行 `trae_checkin.py` → 重新加密状态并保存 → `GITHUB_STEP_SUMMARY` 输出结果
- Secrets：`TRAE_ACCOUNTS`、`TRAE_DEVICE_KEY_PEM`/`TRAE_DEVICE_PUB_PEM`/`TRAE_DEVICE_ID`/`TRAE_MACHINE_ID`、`TRAE_CACHE_KEY`（必填，用户自生成随机串）、各通知渠道变量（可选）

### 4. `README.md` + `trae_accounts.example.json`

精简使用文档：获取凭据（一条命令）→ 本地运行/定时 → Actions 部署（secrets 清单）→ 常见错误码对照表 → 合规声明（仅限本人账号、不做批量代刷、技术可行≠规则允许）。

### 5. 自检能力（离线可验证）

`trae_checkin.py --selftest`：配置解析、状态读写、错误码映射表、通知文案组装、（有 cryptography 时）ECDSA P-256 签名用 RFC 6979 标准测试向量验证正确性。全程不联网。

## 四、假设与决策记录

| # | 决策 | 理由 |
|---|---|---|
| D1 | 只做 Trae CN，国际版不做 | 用户跳过澄清；CN 侧契约有实测资料，风险最低 |
| D2 | 纯 API 模拟，不做浏览器自动化 | 轻量、适合无人值守定时；浏览器方案重且 Actions/服务器上难跑 |
| D3 | 运行时零第三方依赖，`cryptography` 仅用于「续期签名 + Actions 缓存加密 + 提取助手解密」，缺失时优雅降级（可手动换凭据继续用） | 纯 Python 实现公私钥解析/签名错误率高且难验证；一个 pip 依赖在 Actions/青龙都易装 |
| D4 | 两脚本各自单文件自包含 | 便于青龙 ql repo / 服务器单文件拷贝 |
| D5 | refreshToken 轮换链必须单点运行 | 轮换机制决定：多部署同账号会互踢失效；文档明确警告 |
| D6 | 不做网页 OAuth 登录流程（PKCE+回调端口） | 需要客户端设备身份参与，复杂度高；凭据提取已覆盖凭据获取 |
| D7 | AES 解密细节（header/key/hmac 布局）与设备密钥存储键名，实现时以真机客户端文件验证为准 | 资料来源为单篇实测，版本可能演化；提取助手带诊断输出便于迭代 |

## 五、验证步骤

1. **静态检查**：`python3 -m py_compile trae_checkin.py trae_get_token.py`
2. **离线自检**：`python3 trae_checkin.py --selftest` 全绿（含 RFC 6979 签名向量、AES NIST 向量验证解密实现）
3. **凭据提取验证**（需一台已登录 Trae CN 客户端的电脑）：`python3 trae_get_token.py` 能打印 refreshToken；`--export-keys` 打印设备四件套
4. **首次安全试跑**：`--dry-run` 只查状态，确认 token 复用/续期与 status 响应解析正确
5. **真实签到**：去掉 dry-run 手动跑一次，客户端界面核对积分到账 + 余额一致
6. **幂等验证**：同日重跑 → 输出「今日已签到」且不再提交 claim
7. **Actions 验证**：手动 dispatch → 缓存写入/解密往返成功 → 次日定时触发自动运行成功
8. **通知验证**：三渠道各配一次，成功/失败两种文案均送达；推送失败时退出码为 2

## 六、实施顺序（里程碑）

1. M1：`trae_checkin.py` 骨架 — 配置层 + HTTP 层（重试/业务码判定）+ 状态/claim/余额调用 + 退出码 + 状态持久化
2. M2：token 续期（ExchangeToken + 设备证明签名 + 链式回写）
3. M3：通知三渠道 + 成功/失败文案 + `--selftest`
4. M4：`trae_get_token.py` 凭据提取助手
5. M5：GitHub Actions workflow + 缓存加解密
6. M6：README + 示例配置 + 完整验证清单跑通
