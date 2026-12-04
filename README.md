# Xiaobai Family iOS OTA (`xiaobai-ota`)

> 自托管、零依赖、防清档的私有 iOS 多应用无头构建与 OTA 分发全家桶（含原生 SwiftUI「小白商店」App、零依赖 iOS 应用内更新 SDK、移动 PWA 门户、Mac 无头打包审计 CLI 与证书巡检看门狗）。
>
> A self-hosted, save-data-safe private iOS OTA distribution stack (`itms-services://`) built for indie developers, families, and small circles — featuring a FastAPI + SQLite server, mobile PWA portal, native SwiftUI App Store client (**XiaobaiStore**), zero-dependency in-app updater SDK (**FamilyOTAUpdater**), pure-stdlib macOS headless build/sign/audit CLI (**xb-ota**), pluggable notifier, and lifecycle watchdog.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](server/)
[![Swift 6 / iOS 16+](https://img.shields.io/badge/Swift-6%20%7C%20iOS%2016%2B-F05138.svg)](ios-sdk/FamilyOTAUpdater/)

---

## 核心特性 / Highlights

- **零 VPN、60 秒发版上线**：Mac 上执行一条 `xb-ota release <slug>`（或让远程 AI Agent 执行），自动完成 `xcodebuild archive` → 签名导出 → IPA 防清档审计 → 上传私有服务器 → 推送通知；构建完成后 Mac 即可休眠，由 NAS / Linux 服务器 24×7 提供下载。
- **100% 原地升级保存档（Save-Data Safety Gate）**：
  - 双重硬校验（Mac CLI 审计器 + 服务端 CMS 解析器）：锁定 `CFBundleIdentifier`、`TeamIdentifier`、`application-identifier`，强制 `CFBundleVersion` 严格单调递增，验证目标设备 UDID 与描述文件有效期，并默认开启 `embedOnDemandResourcesAssetPacksInBundle = true`（彻底解决自建 OTA 下 ODR 资源包丢失问题）。
  - 详见 [iOS OTA 原地升级存档安全规范](ios-sdk/SaveDataSafetySpec.md)。
- **原生 SwiftUI「小白商店」客户端（`store-app/`）**：
  - 为 20–30+ 自研 App 矩阵打造：实时搜索、精选推荐卡片、分类筛选、列表/双列网格切换、置顶收藏、更新徽标、历史版本与主人端一键回滚、Keychain 跨通道自动会话漫游、原生扫码免密登录与多通道测速自动容灾。
- **零外部依赖应用内更新 SDK（`ios-sdk/FamilyOTAUpdater/`）**：
  - 支持 SwiftUI `.otaUpdateAlert(updater:)` / `OTAUpdateBannerView` 与 UIKit / SpriteKit `OTAUpdatePresenter`，内置双通道自动容灾（IPv4 + IPv6）与严格 `itms-services://` 安全校验。
- **零 CDN 移动端 PWA 门户（`portal/`）**：
  - 无需安装原生商店也能在 Safari 直接打开安装，内置纯 JS ISO/IEC 18004 二维码生成、Magic Invite Link 一键免密登录、`family` / `owner` 两级权限隔离。
- **纵深安全防护**：
  - 公网反向代理 + 应用层双重封锁 `/api/v1/admin/*` 与 `/api/v1/publish`（`403`）；
  - `manifest.plist` 与 `.ipa` 全部走短效 HMAC-SHA256 签名链接（支持 `itunesstored` 无 Cookie 下载与 HTTP `Range 206` 断点续传）；
  - `security -i` stdin 解锁 Keychain（绝不经由命令行参数暴露密码）；
  - 防 Host 头注入、防路径穿越、防重定向劫持、自动脱敏日志。
- **全生命周期看门狗与 AI Agent Skill**：
  - `ops/xb-ota-doctor.py` 巡检 Keychain 签名证书、Xcode Provisioning Profile、公网 TLS 证书与 `/healthz`；
  - `skill/xb-ota-release/SKILL.md` 可直接作为 AI Coding Agent Skill，实现出差远程一句话构建与发版。

---

## 系统架构 / Architecture

```text
┌──────────────────────────────┐        LAN / Tailscale (Bearer Admin Token)
│  macOS Build Host (Headless) │ ──────────────────────────────────────────────┐
│  • cli/xb-ota (stdlib)       │                                               ▼
│  • xcodebuild + codesign     │                              ┌─────────────────────────────────┐
│  • Save-Safety IPA Auditor   │                              │  Self-Hosted OTA Server (Docker)│
│  • ops/xb-ota-doctor.py      │                              │  • FastAPI + SQLite WAL (1 wrk) │
└──────────────────────────────┘                              │  • Dynamic manifest.plist XML   │
                                                              │  • HMAC-SHA256 Signed Downloads │
                                                              │  • PWA Portal + Notify Dispatch │
                                                              └───────────┬─────────────────────┘
                                                                          │
                      ┌───────────────────────────────────────────────────┴───────────────────┐
                      ▼ Public IPv4 HTTPS (443)                         ▼ Public IPv6 HTTPS (20000)
          https://openota.example.com                            https://ota.example.com:20000
          (admin/publish blocked 403)                            (admin/publish blocked 403)
                      └───────────────────────────┬───────────────────────┘
                                                  ▼ Automatic Dual-Channel Failover
                      ┌───────────────────────────────────────────────────┐
                      │  iOS Devices (Registered UDIDs, Zero VPN Needed)  │
                      │  • XiaobaiStore (Native SwiftUI App Store)        │
                      │  • FamilyOTAUpdater SDK (In-App Auto-Update)      │
                      │  • Safari Mobile PWA Portal (Magic Link / PIN)    │
                      └───────────────────────────────────────────────────┘
```

详细模块接口契约见 [ARCHITECTURE_SPEC.md](ARCHITECTURE_SPEC.md)。

---

## 目录结构 / Repository Layout

| 目录 / 文件 | 说明 |
|---|---|
| [`server/`](server/) | FastAPI 单 Worker 服务端、SQLite WAL 数据库、纯 Python CMS 描述文件解析器、HMAC 签名下载与测试 |
| [`portal/`](portal/) | 零外部 CDN 的移动端中文 PWA 应用中心（支持 Magic Link、PIN、二维码、主人运维视图） |
| [`store-app/`](store-app/) | 原生 SwiftUI iOS 应用商店客户端 `XiaobaiStore` + 独立可测试 `StoreCore` Swift Package |
| [`ios-sdk/FamilyOTAUpdater/`](ios-sdk/FamilyOTAUpdater/) | 零依赖 Swift Package，一行接入 SwiftUI / UIKit / SpriteKit 应用内自动更新 |
| [`cli/`](cli/) | 纯 Python 3 标准库无头构建、签名、IPA 防清档审计、上传与回滚 CLI（`xb-ota`） |
| [`canary-app/`](canary-app/) | 金丝雀真机验收 App（内置哨兵存档，用于首次部署或换签前验证零清档覆盖升级） |
| [`notify/`](notify/) | 零依赖、永不阻塞发版的通知分发器（Telegram Bot / Bark / Generic Webhook） |
| [`ops/`](ops/) | 证书/Profile/TLS/服务全链路巡检脚本（`xb-ota-doctor.py`）、回滚工具与 macOS LaunchAgent 模板 |
| [`deploy/`](deploy/) | Docker Compose 模板与 Nginx / NPM / FRP 双通道反向代理配置片段 |
| [`docs/`](docs/) | 完整运维 SOP：新应用接入、新设备登记、证书续期、回滚排障、AI Agent 远程发版 |
| [`skill/xb-ota-release/`](skill/xb-ota-release/) | AI Agent Skill 模板（支持远程无头构建与发版工作流） |

---

## 快速开始 / Quick Start

### 1. 前置条件

- **Apple Developer 付费账号**（\$99/年，个人或团队均可；免费账号签名仅 7 天有效且不支持完整 OTA 分发体验）
- **一台 macOS 构建机**（安装 Xcode，并登录对应 Apple Developer 账号；支持自动管理描述文件）
- **一台 24×7 运行的 Linux 服务器 / NAS**（支持 Docker Compose + 有效 HTTPS 证书，如 Let's Encrypt；Apple `itms-services://` 强依赖受信任的 HTTPS 证书）

### 2. 部署服务端（Docker Compose）

```bash
# 1. 准备密钥文件（chmod 600）
mkdir -p /opt/xiaobai-ota/data
cp .env.example /opt/xiaobai-ota/secrets.env
chmod 600 /opt/xiaobai-ota/secrets.env
# 编辑 /opt/xiaobai-ota/secrets.env，填入强随机 OTA_HMAC_SECRET / OTA_ADMIN_TOKEN / PIN

# 2. 编辑 deploy/compose.yaml 中的域名与内网绑定 IP，构建并启动
docker compose -f deploy/compose.yaml up -d --build
```

配置反向代理并开启公网 HTTPS（参考 [`deploy/README.md`](deploy/README.md) 及 `deploy/*.conf.snippet`），确保公网入口对 `/api/v1/admin/*` 与 `/api/v1/publish` 返回 `403`。

### 3. 配置 Mac 构建机（`xb-ota` CLI）

```bash
mkdir -p .local
cp .env.example .local/ota.env
cp cli/apps.example.json .local/apps.json
chmod 600 .local/ota.env .local/apps.json
```

编辑 `.local/ota.env`（设置 `OTA_SERVER_URL` 与 `OTA_ADMIN_TOKEN`）和 `.local/apps.json`（填入你的 `team_id`、设备 UDID 与 Xcode 工程路径），然后运行体检：

```bash
./cli/xb-ota doctor --json
```

### 4. 发布你的第一个应用

```bash
# 先干跑验证构建计划与防清档参数
./cli/xb-ota release canary --notes "首次 OTA 验收测试" --dry-run --json

# 正式构建、签名、审计并发布
./cli/xb-ota release canary --notes "首次 OTA 验收测试" --json
```

### 5. 编译你自己的原生「小白商店」（可选）

打开 `store-app/XiaobaiStore.xcodeproj`：
1. 将 `store-app/StoreCore/Sources/StoreCore/Networking/ChannelModels.swift`、`store-app/XiaobaiStore/Info.plist` 与 `store-app/XiaobaiStore/Views/Account/QRShareSheet.swift` 中的 `example.com` 替换为你的真实域名；
2. 在 Xcode Signing & Capabilities 中替换为你的 Team ID 与 Bundle ID；
3. 使用 `./cli/xb-ota release store` 发布并通过 Safari / Xcode 安装到设备，之后即可自更新！

---

## 给家人或朋友使用的前置步骤

由于采用 Apple 官方个人签名分发（无需越狱、无需企业签、免 App Store 审核），新增一台 iOS 设备只需一次性完成以下 4 步（详参 [`docs/ONBOARD_NEW_DEVICE.md`](docs/ONBOARD_NEW_DEVICE.md)）：

1. **收集设备 UDID**并在 Apple Developer 后台（Devices）登记（付费账号每年每类设备最多 100 台）；
2. **重新执行一次 `xb-ota release <slug>`**，Xcode 自动将新 UDID 写入 `embedded.mobileprovision` 并通过审计门禁；
3. **发放专属可撤销 Magic Invite Link**（或家庭 PIN），成员在 Safari 打开或扫码登录「小白商店」一键安装；
4. 若使用默认 `debugging`（Development）签名模式，成员需在 iPhone `设置 → 隐私与安全性 → 开发者模式` 中一次性开启并重启；若在构建机配置了 `Apple Distribution` 证书并改用 `--method release-testing`（Ad-Hoc），则无需开启开发者模式。

---

## 运行全部自动化测试 / Running Tests

```bash
# Python 服务端测试（需先安装 server/requirements-dev.txt 或使用 uv）
uv run --with-requirements server/requirements-dev.txt pytest -q server/tests

# CLI / 通知器 / 运维看门狗测试（纯 Python 3 标准库，零外部依赖）
python3 -m unittest discover -s cli/tests -q
python3 -m unittest discover -s notify/tests -q
python3 -m unittest discover -s ops/tests -q

# Swift Package 测试（macOS + Xcode）
DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer swift test --package-path ios-sdk/FamilyOTAUpdater
DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer swift test --package-path store-app/StoreCore
```

---

## 安全注意事项 / Security Notes

- **切勿**将 `.local/`、`.env`、签名私钥（`.p12`/`.p8`）、描述文件（`.mobileprovision`）或含真实 `OTAClientToken` 的构建产物提交到公开仓库。
- **切勿**将服务端管理端口直接绑定 `0.0.0.0` 暴露在公网，始终保持管理接口仅限 LAN / Tailscale 私有来源访问。
- 如发现安全问题，请通过 GitHub Issues 或私信反馈。

---

## License

Released under the [MIT License](LICENSE).
