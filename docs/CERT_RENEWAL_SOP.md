# 年度签名证书、描述文件与 TLS 证书续期 SOP

> 适用环境：Apple Team `TEAMID1234` · Mac 签名机 · Unraid `192.168.1.100`  
> 公网证书：`*.example.com`（Let's Encrypt 泛域名证书）

---

## 一、四类生命周期资产总览与预警阈值

| 资产类型 | 当前对象 / 标识 | 当前到期日 | 有效期 | 预警阈值 | 续期方式 | 是否影响存量 App 存档 |
|---|---|---|---|---|---|---|
| 1. iOS 代码签名证书 | `Apple Development: Your Name (CERTID1234)`<br>SHA-1: `0123456789ABCDEF0123456789ABCDEF01234567` | `2027-06-30` | 1 年 | 30d / 14d / 7d | Xcode / Apple Developer 换发新证 | **不变 Team/Bundle ID 则零清档** |
| 2. Xcode Provisioning Profiles | `TEAMID1234.*`（`2027-06-30`）<br>`com.example.mygame`（`2027-06-30`）等 | 按各 App 独立计算 | 1 年 | 30d / 14d / 7d | `-allowProvisioningUpdates` 自动刷新 | **零清档** |
| 3. 公网泛域名 TLS 证书 | `*.example.com`（`openota.example.com:443` & `ota.example.com:20000`） | `2027-03-31` | 90 天 | 30d / 14d / 7d | Unraid NPM / acme 自动续签 + 人工复核 | 不影响已装 App，但过期会导致 OTA 下载失败 |
| 4. Apple Developer 付费会员 | Team `TEAMID1234` 年费 | 每年自动/手动续费 | 1 年 | 30d | App Store / Apple Developer 续费 | 断费会退化为 7 天免费签，**务必提前续费** |

> **铁律（防清档底线）**：  
> iOS 判定是否原地升级（保留 `Documents/` 存档与沙盒）的核心依据是 **`Team ID (TEAMID1234)` + `CFBundleIdentifier` + `CFBundleVersion` 单调递增**。  
> 只要 **Team ID 保持 `TEAMID1234`**、**Bundle ID 绝对不变**、且**绝不卸载旧 App**，换发同 Team 新的 `Apple Development` 证书重新签名发布，手机原地覆盖安装后所有存档（含 `示例游戏` 的 `Documents/profile.json`）100% 保留！

---

## 二、日常巡检与自动预警（LaunchAgent Watchdog）

### 2.1 手动随时执行全链路巡检

```bash
cd /path/to/xiaobai-ota

# 终端可读模式
python3 ops/xb-ota-doctor.py --check-apps-config .local/apps.json

# JSON 模式 + 上报 Unraid 服务端（触发 Telegram @your_ota_bot 到期预警）
python3 ops/xb-ota-doctor.py --check-apps-config .local/apps.json --json --report-to-server
```

退出码含义：
- `0`：全部健康（`ok`）
- `10`：存在预警（`warning`，如剩余 `<= 30` 天、描述文件缺家庭设备或网络未就绪）
- `20`：存在严重/已过期项（`critical`，如剩余 `<= 7` 天、已过期、Keychain 锁定或无有效团队证书）

### 2.2 启用每日 09:00 自动后台巡检（显式 opt-in）

本仓库提供 `ops/com.example.xb-ota-watchdog.plist` 模板，**默认不会自动加载**。需由本人手动激活：

```bash
cd /path/to/xiaobai-ota

# 先确认 .local/ota.env (chmod 600) 已就绪，试跑一次
./ops/install-watchdog.sh test-run --check-apps-config .local/apps.json

# 正式安装并启用每日 09:00 定时任务
./ops/install-watchdog.sh install --apps-config .local/apps.json

# 查看运行状态 / 如需停用卸载
./ops/install-watchdog.sh status
./ops/install-watchdog.sh uninstall
```

---

## 三、SOP A：续期 `Apple Development` 代码签名证书（每年到期前 14–30 天）

1. **确保 Apple Developer 付费会员仍处于 Active 状态**（[https://developer.apple.com/account](https://developer.apple.com/account)）。
2. **通过 Xcode 生成新证书**（推荐，私钥自动保存在本机登录钥匙串 `login.keychain-db`）：
   - 打开 Xcode → **Settings (⌘,) → Accounts → 选中账号 → Team `TEAMID1234` → Manage Certificates…**
   - 点击左下角 **+** → 选择 **Apple Development**。
3. **验证新证书已生效**：

```bash
security find-identity -v -p codesigning
```

4. **清理过期旧证书（防止同名证书干扰 `codesign`）**：
   - 待旧证书过期后（或完成下方「零清档换签验证」后），打开「钥匙串访问 (Keychain Access)」→ 登录 → 我的证书 → 删除已过期的旧 `Apple Development` 证书及对应废弃私钥。
   - **切记不要在未验证新证书可用前删除仍在有效期内的旧证书！**
5. **允许无头工具访问新私钥**：
   - 如后续 SSH / AI Agent 无头构建报 Keychain 授权弹窗，参考 `docs/ROLLBACK_AND_TROUBLESHOOTING.md` 第 6 节刷新 partition list。

---

## 四、SOP B：刷新 Xcode Provisioning Profiles（每年或换证后必做）

换发新签名证书后，旧的 `.mobileprovision` 只信任旧证书指纹，**必须刷新描述文件**：

1. Xcode → **Settings → Accounts → `TEAMID1234` → Download Manual Profiles**。
2. 对已登记的 OTA App 执行一次预检或打包（`xb-ota release` 内置 `-allowProvisioningUpdates`，Xcode 会自动向 Apple 重签包含新证书与全部家庭 UDID 的描述文件）。
3. 清理历史已过期僵尸描述文件（例如 2025 年过期的旧项目 profile）：

```bash
# 只读查看当前所有已过期的 .mobileprovision 路径
python3 ops/xb-ota-doctor.py --json --skip-network | python3 -c '
import json, sys
r = json.load(sys.stdin)
for p in r["profiles"]["items"]:
    if p["status"] == "expired":
        print(p["expiration_date"], p["name"], "->", p["path"])
'
```

确认无误后再手动删除过期 `.mobileprovision` 文件（仅删除确认已过期且不再使用的旧文件）。

---

## 五、SOP C：零清档换签验证流程（换证后强制必做！）

**严禁换完证书直接发正式游戏（如 `示例游戏`）！必须先走金丝雀验证：**

1. **检查本机签名健康度**：
   ```bash
   python3 ops/xb-ota-doctor.py --check-apps-config .local/apps.json --skip-network
   ```
   确认新证书 `status=ok` 且 `canary`、`mygame` 匹配到新描述文件并覆盖 `Owner-iPhone` 与 `Family-iPhone`。
2. **在 `Owner-iPhone` 真机记录当前 `XBOTACanary` 持久化计数器与写入的测试标记**（确认升级前数据状态）。
3. **用新证书发布一版金丝雀 App**：
   ```bash
   ./cli/xb-ota release canary --notes "年度新证书零清档换签验证" --json
   ```
4. **离线双包对比审计**（如留有旧 IPA，可校验 Team ID 与 Bundle ID 100% 一致）：
   ```bash
   ./cli/xb-ota verify-ipa <new-canary.ipa> \
     --expected-bundle-id com.example.ota.canary \
     --expected-team-id TEAMID1234 \
     --require-udid 00008150-0000000000000001 \
     --require-udid 00008150-0000000000000002 \
     --expected-method debugging
   ```
5. **在 `Owner-iPhone` 原地覆盖安装新 `canary`**（不卸载旧版！）：
   - 验证打开 App 后原有持久化计数与测试标记**100% 完好未清空**；
   - 验证版本号已更新到最新 Build。
6. **推广到正式 App**：金丝雀验收通过后，在备份 `profile.json` 的前提下为 `mygame` 等正式 App 发一版新签名包，确保在旧证书彻底过期前完成全员平滑换签。

---

## 六、SOP D：`*.example.com` Let's Encrypt TLS 证书续期与核查

`*.example.com` 证书当前到期时间为 **`2027-03-31`**（正常情况下在到期前约 30 天由 Nginx Proxy Manager / acme 自动续期）。由于 iOS `itunesstored` 严格校验证书有效期与可信链，一旦 TLS 过期，**所有公网 OTA 安装会立即失效**。

### 6.1 检查双公网入口实际下发的证书到期日

```bash
cd /path/to/xiaobai-ota
python3 ops/xb-ota-doctor.py \
  --tls-target "public_frp=openota.example.com:443" \
  --tls-target "public_ipv6=ota.example.com:20000" \
  --include-internal-tls
```

重点核对：
- `openota.example.com:443`（FRP IPv4 公网入口）与 `ota.example.com:20000`（Unraid `npm-public` IPv6 入口）的 `not_after` 是否**同步更新**到新到期日（约 90 天后）！
- `trusted` 必须为 `true`，`SANs` 包含 `*.example.com`。

### 6.2 若距到期 `<= 14` 天仍未自动续签（应急排查）

1. 检查负责签发 `*.example.com` DNS-01 证书的反向代理（如 Nginx Proxy Manager / Caddy / acme.sh）管理界面与续签日志，确认 Cloudflare/DNS API 续签是否报错。
2. 如 FRP 服务端独立持有证书副本，确认证书续签后同步重载了 FRP 入口的 TLS 证书，避免出现「IPv6 20000 已续签但 FRP 443 仍挂旧证书」的分裂状态。
3. 续期完成后立刻复跑一次 Watchdog 并上报服务端：
   ```bash
   python3 ops/xb-ota-doctor.py --check-apps-config .local/apps.json --json --report-to-server
   ```
   确认 `tls_ok` 全部变绿、`overall_status` 恢复 `ok`。
