# 出差期间远程指挥 AI Agent 发包工作流

> 场景：你在外地/出差途中，远程发一句话指令给家里 Mac 上的 AI Agent，自动完成代码核对、无头构建签名、防清档 IPA 审计、上传 Unraid OTA 服务端并触发 Telegram 回执，家人在手机端无感弹出更新提示一键升级。

---

## 一、端到端自动链路一览

```text
[你在出差] 发中文指令给家里 Mac 的 AI Agent
    ↓
[家里 Mac AI Agent] 加载 skill/xb-ota-release/SKILL.md
    1) 运行代码单测 & 核对 git 状态
    2) 运行 ops/xb-ota-doctor.py 与 cli/xb-ota doctor --json 预检
    3) 运行 cli/xb-ota release <slug> --dry-run --json 核对版本号与锁定参数
    4) 运行 cli/xb-ota release <slug> --notes "..." --json 无头构建 + 签名 + IPA 防清档审计 + 上传
    ↓
[Unraid OTA 服务端 192.168.1.100:18820]
    - 独立解压验证 .ipa 的 SHA-256、Bundle ID、Team ID、Build 单调递增
    - 原子落盘并更新线上指针
    - 自动通过 Telegram @your_ota_bot 向主人推送发包回执
    ↓
[家人的手机 Family-iPhone]
    - 下次打开 App 时 FamilyOTAUpdater 静默检查并弹出温和中文更新提示
    - 点「立即更新」→ Safari/iOS 原地覆盖安装 → 存档 100% 保留
```

---

## 二、出差前 1 分钟准备工作（在家确认一次）

1. **Mac 电源与唤醒**：确保家里 Mac 插电并关闭自动休眠（或已配置远程唤醒），可正常访问局域网 `192.168.1.100:18820`。
2. **本机凭据就绪**：确认 `/path/to/xiaobai-ota/.local/ota.env`（`chmod 600`）包含：
   - `OTA_SERVER_URL=http://192.168.1.100:18820`
   - `OTA_ADMIN_TOKEN=<owner_admin_token>`
   - `OTA_KEYCHAIN_PASSWORD=<login_keychain_password>`（如无头会话下需要自动解锁登录钥匙串）
3. **跑一次只读体检**：
   ```bash
   cd /path/to/xiaobai-ota
   python3 ops/xb-ota-doctor.py --check-apps-config .local/apps.json
   ```
   确认签名证书、目标 App 描述文件（含 `Owner-iPhone` 与 `Family-iPhone`）、TLS 证书与 Unraid `/healthz` 均为正常状态。
4. **确认每日 09:00 巡检 Watchdog 已按需启用**（可选）：
   ```bash
   ./ops/install-watchdog.sh status
   ```

---

## 三、标准 5 步远程发包 SOP（AI Agent 严格按序执行）

| 步骤 | 执行动作 | 命令 | 门禁要求 |
|---|---|---|---|
| **Step 1** | 体检预检 | `python3 ops/xb-ota-doctor.py --check-apps-config .local/apps.json --json`<br>`./cli/xb-ota doctor --json` | 证书有效、目标 App Profile 覆盖 `Owner-iPhone` + `Family-iPhone`、Unraid 可达 |
| **Step 2** | 代码与单测 | 在目标 App 目录执行 `git status` 与自动化测试 | 无意外脏文件、单测全绿 |
| **Step 3** | Dry-Run 预演 | `./cli/xb-ota release <slug> --notes "<更新说明>" --dry-run --json` | `bundle_id`/`team_id` 精确一致、`target_build > server_max_build`、`embed_odr=true` |
| **Step 4** | 无头构建发布 | `./cli/xb-ota release <slug> --notes "<更新说明>" --json` | 退出码 `0`、IPA 审计全项通过、服务端返回 `201` 且 SHA-256 匹配 |
| **Step 5** | 回执核验 | 核对 JSON 输出中的 `release_id`、`version`、`build_number`、`notified` 及 Telegram 消息 | 向主人汇报简洁发包摘要（绝不回显任何 Token/密钥） |

---

## 四、常用远程指令卡片（直接复制发给家里 AI Agent）

### 卡片 1：只读安全体检（不修改任何文件）
> 请在 `/path/to/xiaobai-ota` 执行只读健康巡检：`python3 ops/xb-ota-doctor.py --check-apps-config .local/apps.json --json`，汇报签名证书、各注册 App 描述文件的设备覆盖与剩余天数、双公网 TLS 证书到期时间，以及 Unraid `/healthz` 状态。不要输出任何密码或 Token。

### 卡片 2：标准发包（以金丝雀或已接入 App 为例）
> 请使用 `/path/to/xiaobai-ota/skill/xb-ota-release/SKILL.md` 的标准流程为 `<slug>` 发布一个新版本：
> 1. 先跑项目测试并确认 `git status` 干净；
> 2. 跑 `./cli/xb-ota doctor --json` 和 `--dry-run --json` 预检；
> 3. 正式执行 `./cli/xb-ota release <slug> --notes "<这里写给家人看的友好中文更新说明>" --json`；
> 4. 汇报新版本号、Build 号、IPA 体积、覆盖设备数量以及 Telegram 是否发送成功。严禁跳过 IPA 审计或修改 Bundle ID / Team ID。

### 卡片 3：仅离线打包审计（暂不上线给家人看）
> 请在 `/path/to/xiaobai-ota` 运行 `./cli/xb-ota release <slug> --export-only .local/qa-export --no-sync-project --json`，仅本地构建导出并执行 IPA 防清档审计，不要上传到 Unraid，把审计报告（Bundle ID、Team ID、UDID 覆盖、ODR 内嵌、体积）汇总给我。

### 卡片 4：发现线上 Bug —— 紧急止血回滚
> 线上 `<slug>` 刚发的版本有问题，请立刻按安全止血流程处理：
> 1. 先执行 `./cli/xb-ota rollback <slug> --to-build <上一个稳定Build号> --json` 切换服务端指针，防止还没更新的手机继续下载；
> 2. 查询 `GET /api/v1/admin/apps` 确认线上指针已切回目标版本；
> 3. 如果有手机已经装了坏版本，等我确认后再 `git revert` 发一个更高 Build 的原地修复包（切勿建议卸载重装）。

### 卡片 5：查询或吊销家庭成员 Magic Link
> 请帮我通过 Unraid 内网管理接口查看当前活跃的家庭成员 Magic Token 列表（使用 `.local/ota.env` 中的凭据，不要打印 Token 明文），并在我确认后吊销指定 ID 的旧链接或签发新的家庭成员邀请链接。

---

## 五、AI Agent 远程执行安全红线

1. **零密钥回显**：任何情况下不得 `cat .local/ota.env`、`echo $OTA_ADMIN_TOKEN` 或将密钥贴进聊天/日志/提交记录。
2. **零清档防线**：绝不传 `--allow-destructive-override`，绝不擅自修改 `bundle_id`、`team_id` (`TEAMID1234`) 或切换已有存量 App 的签名模式。
3. **失败不盲目重放**：若 `xcodebuild` 或上传中途报错或超时，必须先通过 `./cli/xb-ota apps list --remote` 核对服务端当前最高 Build 与已有 release，确认现场状态后再决定下一步，严禁盲目重复发包或并发跑两个发布任务。
4. **公网/内网隔离**：AI Agent 仅可通过内网 `192.168.1.100:18820` 或 Tailscale `100.64.0.10:18820` 调用管理接口，不得尝试通过公网域名绕过限制。
