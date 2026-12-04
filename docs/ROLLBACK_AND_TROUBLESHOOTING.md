# 一键版本回滚与常见故障排障速查表

> 适用环境：Unraid `192.168.1.100:18820`（Tailscale `100.64.0.10:18820`）  
> 公网入口：`https://openota.example.com`（IPv4 FRP `:443`）· `https://ota.example.com:20000`（IPv6 直连）

---

## 一、一键版本回滚（3 种方式）

服务端回滚操作是**原子指针切换**（修改 `apps.current_release_id` 指向历史未撤销版本），**不会删除旧 `.ipa` 文件**，毫秒级生效，立刻阻断尚未更新的家人继续下载问题版本。

### 方式 1：使用 `xb-ota rollback`（推荐）

```bash
cd /path/to/xiaobai-ota

# 按历史 Build 号回滚
./cli/xb-ota rollback canary --to-build 1 --json

# 或按历史 Release ID 回滚
./cli/xb-ota rollback canary --to-release rel_20261202_b0001_a1b2c3d4 --json
```

### 方式 2：使用独立运维助手 `ops/xb-ota-rollback.py`（零依赖备用工具）

```bash
cd /path/to/xiaobai-ota

# 查看所有注册应用当前生效指针
python3 ops/xb-ota-rollback.py --list-apps

# 预演回滚（不发请求）
python3 ops/xb-ota-rollback.py canary --to-build 1 --dry-run

# 正式执行回滚
python3 ops/xb-ota-rollback.py canary --to-build 1 --json
```

### 方式 3：通过家庭门户（Owner 视角历史版本安装）

1. 用 Owner 账号登录内网门户 `https://ota.example.com`（或公网门户）。
2. 进入目标 App 的「历史版本」列表，可为任意未撤销历史版本直接签发短时效 `itms-services://` 安装链接。
3. 如需彻底废弃坏版本（禁止任何已签发短链继续下载），调用内网撤销接口：
   ```bash
   set -a && source /path/to/xiaobai-ota/.local/ota.env && set +a
   curl -sS -X POST "${OTA_SERVER_URL}/api/v1/admin/apps/<slug>/releases/<bad_release_id>/revoke" \
     -H "Authorization: Bearer ${OTA_ADMIN_TOKEN}"
   ```

> **⚠️ iOS 降级与零清档重要提醒（必读！）**：
> - **尚未升级坏版本的设备**：执行服务端回滚后，门户与 App 内更新检查立即不再推送坏版本，零风险。
> - **已经安装了更高 Build 坏版本的手机**：iOS 不鼓励甚至可能拒绝通过 `itms-services://` 原地覆盖降级为更低 `CFBundleVersion` 的包。**绝对不要让家人卸载重装 App（卸载会立刻删除 `Documents/` 存档！）**。
> - **正确止血姿势**：
>   1. 立即执行 `xb-ota rollback <slug> --to-build <good_build>` 止血（防止其他设备装到坏版本）；
>   2. 在代码库 `git revert <bad_commit>`（回退有问题的提交），用 `xb-ota release <slug> --notes "修复回退版本"` 发出一个 **更高 Build（`bad_build + 1`）** 的修复包；
>   3. 已中招的手机原地升级到 `bad_build + 1` —— **零卸载、零清档、秒恢复**！

---

## 二、常见故障排障速查表

### 1. 安装到 80% 提示「无法验证完整性」（Unable to Verify App）

| 可能根因 | 快速排查命令 / 方法 | 解决方案 |
|---|---|---|
| 当前手机 UDID 不在 `.ipa` 的 `embedded.mobileprovision` 中 | `./cli/xb-ota verify-ipa <ipa> --expected-bundle-id <bid> --expected-team-id TEAMID1234 --require-udid <udid>` | 按 `docs/ONBOARD_NEW_DEVICE.md` 注册 UDID → 刷新 Profile → 重新发包 |
| 签名证书或描述文件已过期 | `python3 ops/xb-ota-doctor.py --check-apps-config .local/apps.json --skip-network` | 按 `docs/CERT_RENEWAL_SOP.md` 续期证书/描述文件并重签发布 |
| 手机未开启 iOS「开发者模式」（`debugging` 模式必选） | 手机打开 **设置 → 隐私与安全性 → 开发者模式** | 开启开关并重启手机；如首次启动提示不受信任，前往 **设置 → 通用 → VPN与设备管理** 信任 `Your Name` |
| 手机网络无法连通 Apple 验签服务器（`ppq.apple.com`） | 切换 5G 蜂窝网络或暂时关闭异常代理规则后重试 | 确保 `ppq.apple.com` / `ocsp.apple.com` 直连放行 |

---

### 2. 点击安装立刻提示「无法安装 `<App名称>`」（Unable to Install）

| 可能根因 | 快速排查命令 / 方法 | 解决方案 |
|---|---|---|
| 短链已过期（Manifest 有效期 15 分钟，IPA 有效期 30 分钟） | 检查响应是否为 `403 Forbidden` | 刷新门户页面重新点击「安装」获取新签发短链 |
| `itms-services://` 中 `url=` 未做完整百分号编码（`&sig=` 被截断） | 检查 `install_url` 中 `?` 和 `&` 是否已编码为 `%3F` 和 `%26` | 门户与 SDK 已强制 `urllib.parse.quote(..., safe="")`；严禁手工拼接裸 URL |
| TLS 证书过期或不受 iOS 信任（如用了自签名证书） | `python3 ops/xb-ota-doctor.py` 查看 Layer 3 `trusted` 与 `days_remaining` | 必须通过 `https://openota.example.com` 或 `https://ota.example.com:20000`（受信任 Let's Encrypt 证书）；iOS `itunesstored` 拒绝 HTTP 与自签名 HTTPS |
| 设备上已装同 Bundle ID 但不同 Team ID / App Store 版 App | 核对目标 App 是否曾从 App Store 或其他 Team 安装 | 确认现有安装属于 Team `TEAMID1234`；如跨来源迁移须先备份数据 |
| 手机剩余存储空间不足（需要约为 `.ipa` 体积的 2–3 倍） | 手机 **设置 → 通用 → iPhone 储存空间** | 清理至少 1–2 GB 空间（尤其是含 ODR 资源包的大游戏）后重试 |
| 服务端 IPA 下载不支持 `Range` 或网络中途断流 | `curl -I -r 0-1023 "<signed_ipa_url>"` 应返回 `206 Partial Content` | 检查反代是否关闭了缓冲超时限制，或切换另一个公网入口（FRP ↔ IPv6）重试 |

---

### 3. 微信 / QQ / 钉钉内置浏览器点击「安装」毫无反应

- **现象**：在微信聊天里直接点开门户链接或安装按钮，点「立即安装」没弹窗、没反应。
- **根因**：微信/QQ/钉钉等 App 的内置 WebView（`WKWebView`）默认拦截 `itms-services://` 自定义协议跳转。
- **解决方案**：
  1. 家庭门户 PWA 已内置自动识别微信/内置浏览器横幅提示；
  2. 点击右上角 **`…`** → 选择 **「在默认浏览器中打开」（Safari）**；
  3. 强烈建议在 Safari 底部点分享图标 → **「添加到主屏幕」**，以后直接从桌面打开家庭 App Store 图标，彻底告别浏览器跳转。

---

### 4. 外出纯 IPv4 Wi-Fi vs 5G IPv6 访问异常

| 场景 | 推荐入口 | 连通性排查命令 |
|---|---|---|
| 外出酒店/商场/公司纯 IPv4 Wi-Fi | `https://openota.example.com`（FRP IPv4 `:443`） | `curl -4 -fsS https://openota.example.com/healthz` |
| 国内 5G / 支持 IPv6 的家庭宽带（高带宽直连） | `https://ota.example.com:20000`（Unraid IPv6 `:20000`） | `curl -6 -fsS https://ota.example.com:20000/healthz` |
| 家里局域网（管理/发包） | `https://ota.example.com` 或 `http://192.168.1.100:18820` | `curl -fsS http://192.168.1.100:18820/healthz` |
| 外出连 Tailscale（管理/发包） | `https://ota-t.example.com` 或 `http://100.64.0.10:18820` | `curl -fsS http://100.64.0.10:18820/healthz` |

- `FamilyOTAUpdater` SDK 已默认按 `[https://openota.example.com, https://ota.example.com:20000]` 顺序自动容灾切换（单点超时 6 秒自动切备线）。
- 如果仅 `openota.example.com` 不通而 `ota.example.com:20000` 正常：检查 FRP 客户端/服务端隧道状态及 FRP 端 `*.example.com` 证书；
- 如果仅 `ota.example.com:20000` 不通：确认测试手机确实拥有公网 IPv6（5G 蜂窝）并检查反向代理 IPv6 映射与防火墙规则。

---

### 5. ODR 按需资源包丢失（运行时贴图/资源无法加载）

- **现象**：App 安装并打开正常，但切换到使用了 `NSBundleResourceRequest` 的按需资源模块（如扩展关卡/章节素材包）时报资源下载失败。
- **根因**：自建 `itms-services://` OTA 没有 App Store ODR 托管服务器；如果导出 `.ipa` 时未开启 `embedOnDemandResourcesAssetPacksInBundle = true`，资源包会被剥离在 `.ipa` 外部！
- **排查方法**：
  ```bash
  # 检查导出 .ipa 内是否包含内嵌的 OnDemandResources 资源包
  unzip -l /path/to/MyGame.ipa | grep -E "OnDemandResources|assetpack" | head -20
  ```
- **解决方案**：
  - 确保 `.local/apps.json` 中该 App 保持 `"embed_odr": true`（`xb-ota` 默认开启，切勿传 `--no-embed-odr`）；
  - 重新执行 `./cli/xb-ota release mygame` 打包发布，并在飞行模式下实测切换章节验证本地秒开。

---

### 6. Mac 无头构建 / SSH / AI Agent 发包报 Keychain 锁定错误

- **典型报错**：
  - `errSecInteractionNotAllowed`
  - `User interaction is not allowed`
  - `Command CodeSign failed with a nonzero exit code`
- **根因**：Mac 在无图形会话（SSH / 后台 LaunchAgent / 锁屏后超时）下，`login.keychain-db` 自动上锁，或签名私钥未授权给 `apple-tool:` / `apple:` / `codesign:` 分区访问。
- **安全解决方案**：
  1. **方式 A（推荐，凭据隔离在 `600` 文件）**：在 `/path/to/xiaobai-ota/.local/ota.env`（`chmod 600`）配置 `OTA_KEYCHAIN_PASSWORD`，`xb-ota` 会通过安全 stdin / 子进程临时解锁 `login.keychain-db` 且绝不回显密码。
  2. **方式 B（本人直接在 Mac 终端交互解锁一次，不留命令历史）**：
     ```bash
     # 交互提示输入登录密码（不把密码写在命令行里！）
     security unlock-keychain ~/Library/Keychains/login.keychain-db
     ```
  3. **如解锁后 `codesign` 仍弹窗拦截**：在本机交互终端运行一次分区授权（仅需新导入证书后做一次）：
     ```bash
     security set-key-partition-list -S apple-tool:,apple:,codesign: -s ~/Library/Keychains/login.keychain-db
     ```
     （命令会交互式询问登录钥匙串密码，切勿将密码明文写入脚本或提交 Git！）

---

### 7. 公网访问 `/api/v1/admin/*` 返回 `403` 或登录门户返回 `429`

- **公网访问 `/api/v1/admin/*`、`/api/v1/publish`、`/docs` 返回 `403 Forbidden`**：
  - 这是**强制安全设计**！所有发布、回滚、注册、健康上报操作**必须**通过内网 `http://192.168.1.100:18820`、`https://ota.example.com` 或 Tailscale `http://100.64.0.10:18820` / `https://ota-t.example.com` 访问。
- **门户输入 PIN 返回 `429 Too Many Requests`**：
  - 触发防暴力破解限流（单 IP 5 分钟内连续失败超过 10 次）。等待 5 分钟后重试，或使用 Owner 后台新签发的 Magic Invite Link 免密登录。

---

## 三、一键诊断信息采集（向 AI / 自己排障提供完整现场）

```bash
cd /path/to/xiaobai-ota

# 1. 4 层全链路健康快照（纯只读、不含任何密钥）
python3 ops/xb-ota-doctor.py --check-apps-config .local/apps.json --json

# 2. 检查 Unraid 容器状态（如连着内网/Tailscale SSH）
# ssh root@192.168.1.100 "docker ps --filter name=xiaobai-ota && docker logs --tail 40 xiaobai-ota"
```
