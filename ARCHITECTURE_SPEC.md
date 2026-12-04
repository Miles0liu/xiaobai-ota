# Xiaobai Family iOS OTA — 架构设计与模块接口契约（Single Source of Truth）

> 版本：v1.0 · 创建日期：2026-12-02 · 架构师：Orchestrator
> 所有并行模块（A/B/C/D/E）及独立验证 Agent 必须严格遵守本契约，严禁私自破坏字段名、路径约定、HMAC 算法或安全红线。

---

## 1. 架构决策摘要（用户已确认）

| 维度 | 决策 | 依据 |
|---|---|---|
| 核心路线 | 自建家庭私人 iOS OTA 分发体系（`itms-services://`）+ 预留可选 TestFlight 扩展点 | 改代码到手机可装 < 60 秒；免 Apple 审核与 90 天过期；支持所有私人/实验性多 App；成员端零 VPN 零门槛 |
| 域名与公网通道 | 示例域名 `ota.example.com`；双公网入口：<br>1) IPv4 `:443`（FRP / 反向代理）→ `https://openota.example.com`（独立应用鉴权，不套外层网关）<br>2) IPv6 `:20000` → `https://ota.example.com:20000`（可选直连通道）<br>内网/管理入口：LAN `https://ota.example.com`、Tailscale `https://ota-t.example.com`、宿主端口 `18820` | 兼顾 5G IPv6 直连高带宽与外出纯 IPv4 Wi-Fi 全场景可达；复用自动续签的 `*.example.com` Let's Encrypt 证书；管理/发布接口彻底隔离在公网之外 |
| iOS 签名模式 | 默认 `debugging`（本机付费 `Apple Development` 证书，Team `TEAMID1234`），CLI 架构原生支持 `release-testing`（Ad-Hoc）；默认开启 `embedOnDemandResourcesAssetPacksInBundle=true` | 与既有 Xcode / `devicectl` 安装签名一致，零清档风险；付费账号 1 年有效而非 7 天；自动内嵌 ODR 资源包 |
| 通知渠道 | 支持 Telegram Bot（只读挂载 `/opt/xiaobai-ota/secrets/` 凭据或环境变量）、Bark 与通用 Webhook 通知管理员；成员端通过 App 内/商店无感弹窗提示 | 成员零打扰；管理员实时获知构建与证书到期预警 |
| 项目与部署路径 | 本机仓库：`/path/to/xiaobai-ota`<br>服务端部署：`/opt/xiaobai-ota`（支持任意 Linux Docker / NAS / Unraid）<br>备份目录：`/opt/xiaobai-ota/backups/` | 独立低耦合部署，单容器 + SQLite WAL 极简运维 |

---

## 2. 目录结构与模块所有权（防冲突边界）

```text
/path/to/xiaobai-ota/
├── ARCHITECTURE_SPEC.md          # 本契约（只读基准）
├── AGENTS.md                     # 项目运维与安全红线
├── .gitignore                    # 严格忽略 .local/、*.ipa、*.p12、*.p8、*.env
├── .local/                       # 本机私有凭据、测试输出、QA 产物（不入库、不入镜像）
├── server/                       # [Module A] FastAPI OTA 后端 + SQLite WAL + Dockerfile + pytest
├── deploy/                       # [Module A] Unraid Compose、Nginx/Ingress 模板、部署与回滚脚本
├── cli/                          # [Module B] 纯 Python 3 无头构建/签名/审计/发布 CLI (xb-ota) + tests
├── canary-app/                   # [Module B] 金丝雀 iOS App (XBOTACanary, com.example.ota.canary)
├── skill/xb-ota-release/         # [Module B] 供远程 AI Agent 调用的标准化发包 Skill
├── portal/                       # [Module C] 家庭私人 App Store PWA（静态 HTML/CSS/JS，零外部 CDN）
├── notify/                       # [Module C] 可插拔通知派发器（Telegram / Bark / Webhook）+ tests
├── ios-sdk/                      # [Module D] Swift Package FamilyOTAUpdater (SwiftUI + UIKit/SpriteKit) + SaveDataSafetySpec.md
├── ops/                          # [Module E] 证书/Profile/TLS Watchdog、健康检查、回滚工具、LaunchAgent
├── docs/                         # [Module E] SOP 手册（新增 App/设备、续期、排障、MyGame 接入指南）
├── verification/                 # [Phase 3] 独立对抗验证 Agent 产出的结构化 JSON/日志报告
└── dashboard/                    # [Phase 4] 人类交互式验收总控台 HTML
```

---

## 3. 安全模型与端口/路径隔离契约

### 3.1 端口与网络隔离
- 容器内监听：`0.0.0.0:8080`（单 Uvicorn worker，保证写入串行与 SQLite WAL 安全）。
- Unraid 宿主映射（`18796-18799` 现场已占用，实机锁定空闲端口 `18820`）：
  - `192.168.1.100:18820 -> 8080`
  - `100.64.0.10:18820 -> 8080`
  - `127.0.0.1:18820 -> 8080`
- **公网反代层（`openota.example.com` FRP 与 `ota.example.com:20000` IPv6 NPM）强约束**：
  - 仅放行面向家庭门户与 `itunesstored` 的路径：
    - `GET /` 及 `/assets/*`, `/manifest.webmanifest`, `/sw.js`, `/favicon*`（仅静态前端外壳，未登录不含任何 App 名称或数据）
    - `POST /api/v1/auth/login`, `POST /api/v1/auth/magic`, `POST /api/v1/auth/logout`, `GET /api/v1/auth/me`
    - `GET /api/v1/portal/apps`, `GET /api/v1/portal/apps/{slug}/releases`, `POST /api/v1/portal/apps/{slug}/install-link`（须持有有效 Family/Owner 会话 Cookie）
    - `GET /api/v1/apps/{slug}/check`（须持有该 App 专属只读 `X-App-Token`）
    - `GET /ota/m/{slug}/{release_id}.plist`（须通过 HMAC-SHA256 签名与有效期校验，无 Cookie）
    - `GET /ota/dl/{slug}/{release_id}/{nonce}.ipa`（须通过 HMAC-SHA256 签名与有效期校验，无 Cookie，支持 `Range`）
    - `GET /ota/icon/{slug}/{release_id}/{size}.png`（须通过 HMAC-SHA256 签名与有效期校验，无 Cookie）
    - `GET /healthz`（仅返回 `{"status":"ok"}`，不泄露内部版本号、路径或证书细节）
  - **严格阻断**（公网反代层直接返回 `403` **且** 后端应用层双重校验内网来源 + Owner Admin Token）：
    - `/api/v1/admin/*`（发布、回滚、注册/修改 App、管理成员 Token、上报本机证书健康状态）
    - `/api/v1/publish`（Alias/主发布入口）
    - `/docs`, `/redoc`, `/openapi.json`（生产环境禁用 Swagger UI 暴露）
- **通用安全响应头**：
  - `X-Robots-Tag: noindex, nofollow, noarchive`
  - `X-Content-Type-Options: nosniff`
  - `X-Frame-Options: DENY`
  - `Referrer-Policy: no-referrer`
  - `Cache-Control: no-store`（针对所有 JSON API、manifest `.plist` 和 HTML 入口；静态 icon/asset 可缓存）
  - `robots.txt` 返回 `User-agent: *\nDisallow: /`

### 3.2 凭据与令牌体系（严禁明文入库）
所有密钥仅存在于 Unraid `/opt/xiaobai-ota/secrets.env`（权限 `600`）与本机 `/path/to/xiaobai-ota/.local/ota.env`（权限 `600`）：
- `OTA_HMAC_SECRET`：64 字节十六进制高熵密钥，用于签发/验签所有短时效 OTA 下载链接。
- `OTA_ADMIN_TOKEN`：高熵 Owner 管理/发布 Bearer Token（用于 `xb-ota` CLI 及 Owner 内网管理）。
- `OTA_FAMILY_PIN` / `OTA_OWNER_PIN`：门户访问码（服务端仅比对恒定时间哈希或内存中加盐哈希，防暴力破解限流：单 IP 每 5 分钟最多 10 次失败，超限 429）。
- **App-Scoped Read-Only Token (`client_token`)**：每个 App 独立生成（存入 SQLite 哈希值，发布/注册时分配），**仅可用于该 App 自己的 `/api/v1/apps/{slug}/check`**，绝不能越权查询其他 App 或写入任何数据。
- **Family Magic Link Token**：可撤销的家庭成员登录凭证（如 `family` / `owner` 角色），首次打开自动兑换为 `HttpOnly; Secure; SameSite=Lax` 长效会话 Cookie（默认 180 天，可在 Owner 后台随时一键吊销）。

### 3.3 统一 HMAC-SHA256 短链签名算法（Module A 与独立验证器必须 100% 一致）
为兼容 `itunesstored` 无 Cookie 拉取，所有 `/ota/*` 资源使用 URL Query 签名：
- 参数：`?exp=<unix_epoch_int>&sig=<urlsafe_base64_no_pad_or_hex>`
- **规范签名字符串（Canonical Payload）**：
  ```text
  "{kind}:{slug}:{release_id}:{resource}:{exp}"
  ```
  其中：
  - Manifest `.plist`：`kind="manifest"`, `resource="manifest.plist"`，默认 TTL = `900` 秒（15 分钟）
  - IPA 下载：`kind="ipa"`, `resource="{artifact_nonce}.ipa"`，默认 TTL = `1800` 秒（30 分钟，保障 5G 大包断点续传）
  - Icon 图片：`kind="icon"`, `resource="{size}.png"`（`size` 仅允许 `57` 或 `512`），默认 TTL = `1800` 秒
- **签名计算**：
  ```python
  sig = hmac.new(OTA_HMAC_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
  ```
- **验签规则**：
  1. `slug` 严格匹配 `^[a-z0-9][a-z0-9-]{1,31}$`；`release_id` 严格匹配 `^[a-zA-Z0-9_-]{6,64}$`；`nonce` 严格匹配 `^[a-f0-9]{16,64}$`（彻底杜绝路径遍历 `..`）。
  2. `exp` 必须为整数且 `int(time.time()) <= exp`。
  3. 使用 `hmac.compare_digest(actual_sig, expected_sig)` 恒定时间比对。
  4. 查库确认该 `release_id` 存在且 `revoked == 0`。
  5. 任一失败统一返回 `403 Forbidden`（不透露具体哪个字段不匹配）。

### 3.4 允许的 Origin 白名单（防 Host Header 注入）
环境变量 `OTA_ALLOWED_ORIGINS`（逗号分隔）：
```text
https://openota.example.com,https://ota.example.com:20000,https://ota.example.com,https://ota-t.example.com
```
开发/本机测试时允许通过环境变量追加 `http://127.0.0.1:18820,http://192.168.1.100:18820,http://100.64.0.10:18820`。
`OTA_DEFAULT_PUBLIC_ORIGIN=https://openota.example.com`。
动态生成 `manifest.plist` 与 `itms-services://` 链接时：
- 从请求头 `X-Forwarded-Proto` + `X-Forwarded-Host`（仅在受信任代理头或直接 `Host` 下）组装候选 Origin，**仅当精确命中 `OTA_ALLOWED_ORIGINS` 时采用**，否则回落到 `OTA_DEFAULT_PUBLIC_ORIGIN`。

---

## 4. 数据模型与 HTTP API 契约

### 4.1 App 与 Release 数据结构（SQLite WAL）
- **`apps` 表**：
  - `slug` (PK, TEXT, e.g. `canary`, `mygame`, `mymusic`)
  - `display_name` (TEXT, e.g. `OTA 金丝雀测试`, `示例游戏`)
  - `bundle_id` (TEXT, UNIQUE, **不可漂移锁定**, e.g. `com.example.ota.canary`)
  - `team_id` (TEXT, **锁定**, e.g. `TEAMID1234`)
  - `audience` (TEXT: `family` | `owner_only` —— 控制成员端门户可见性)
  - `client_token_hash` (TEXT, SHA-256 of app-scoped read-only token)
  - `current_release_id` (TEXT, nullable — 指向当前生效版本，回滚只需原子改此指针)
  - `min_supported_build` (INTEGER, default 0)
  - `created_at`, `updated_at` (ISO-8601 UTC)
- **`releases` 表**：
  - `release_id` (PK, TEXT, e.g. `rel_20261202_b0002_a1b2c3d4`)
  - `slug` (FK -> `apps.slug`)
  - `version` (TEXT, `CFBundleShortVersionString`, e.g. `1.0.0`)
  - `build_number` (INTEGER, `CFBundleVersion`, 严格单调递增校验)
  - `channel` (TEXT: `stable` | `beta`, default `stable`)
  - `signing_method` (TEXT: `debugging` | `release-testing`)
  - `signing_identity` (TEXT, e.g. `Apple Development: Your Name (CERTID1234)`)
  - `bundle_id` (TEXT, 从 `.ipa` 实际解析并强制等于 `apps.bundle_id`)
  - `team_id` (TEXT, 从 `.ipa` 实际解析并强制等于 `apps.team_id`)
  - `provisioned_devices_json` (TEXT, JSON 数组，记录内嵌描述文件覆盖的 UDID)
  - `profile_expires_at` (TEXT, ISO-8601 UTC)
  - `ipa_sha256` (TEXT)
  - `ipa_size_bytes` (INTEGER)
  - `artifact_nonce` (TEXT, 32 hex chars 随机高熵文件名标识)
  - `release_notes` (TEXT)
  - `git_commit` (TEXT, optional)
  - `revoked` (INTEGER, 0 or 1)
  - `created_at` (ISO-8601 UTC)
- **`member_sessions` / `magic_tokens` 表**：支持独立吊销家人/主人会话。
- **`health_reports` 表**：存储 Mac Watchdog 上报的签名证书、描述文件与 TLS 到期状态快照。

### 4.2 核心 API 契约

#### (1) 健康探针（公开，极简）
`GET /healthz` → `200 OK`
```json
{"status": "ok"}
```

#### (2) App 内无感检查更新（公开可达，需 App 专属只读 Token）
`GET /api/v1/apps/{slug}/check?build=<int>&version=<str>&channel=stable`
Header: `X-App-Token: <app_client_token>`
- Token 错误或与 `{slug}` 不匹配 → `401 Unauthorized`
- 成功 `200 OK`：
```json
{
  "slug": "canary",
  "display_name": "OTA 金丝雀测试",
  "bundle_id": "com.example.ota.canary",
  "current_build": 1,
  "latest_version": "1.0.0",
  "latest_build": 2,
  "update_available": true,
  "force_update": false,
  "release_id": "rel_20261202_b0002_...",
  "release_notes": "v2：新增功能并验证原地升级存档完好",
  "ipa_size_bytes": 1234567,
  "published_at": "2026-12-02T07:00:00Z",
  "manifest_url": "https://openota.example.com/ota/m/canary/rel_...?exp=...&sig=...",
  "install_url": "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fota%2Fm%2Fcanary%2Frel_...%3Fexp%3D...%26sig%3D...",
  "expires_at": "2026-12-02T07:15:00Z"
}
```
> 注意：`itms-services://?action=download-manifest&url=...` 中的 `url` 参数**必须经过完整 URL 百分号编码（`urllib.parse.quote(..., safe="")`）**，防止 `?exp=...&sig=...` 中的 `&` 被 iOS 解析成外层参数而截断签名！这是 `itms-services://` 经典大坑，所有模块必须严格编码！

#### (3) 动态 Manifest Plist（无 Cookie，HMAC 校验）
`GET /ota/m/{slug}/{release_id}.plist?exp=<int>&sig=<hex>`
- 响应头：
  - `Content-Type: application/xml; charset=utf-8`
  - `Cache-Control: no-store`
  - `X-Robots-Tag: noindex, nofollow`
- 响应体（标准 Apple OTA XML Plist）：
  - `assets[0]`: `kind = software-package`, `url = <origin>/ota/dl/{slug}/{release_id}/{artifact_nonce}.ipa?exp=<ipa_exp>&sig=<ipa_sig>`
  - `assets[1]`: `kind = display-image`, `needs-shine = false`, `url = <origin>/ota/icon/{slug}/{release_id}/57.png?exp=<icon_exp>&sig=<icon_sig>`
  - `assets[2]`: `kind = full-size-image`, `needs-shine = false`, `url = <origin>/ota/icon/{slug}/{release_id}/512.png?exp=<icon_exp>&sig=<icon_sig>`
  - `metadata`: `bundle-identifier`, `bundle-version` (字符串形式 `CFBundleVersion` 或 `CFBundleShortVersionString` —— 推荐填 `version` 展示，且与 `Info.plist` 匹配；注意 Apple 规范 `bundle-version` 推荐与 `CFBundleShortVersionString` 一致，同时 `title` 展示 `display_name`), `kind = software`, `title = display_name`。

#### (4) IPA 二进制下载（无 Cookie，HMAC 校验，强制支持 Range）
`GET /ota/dl/{slug}/{release_id}/{artifact_nonce}.ipa?exp=<int>&sig=<hex>`
- 支持 `HEAD` 与 `GET`
- 必须支持标准 HTTP `Range: bytes=start-end`（返回 `206 Partial Content` + `Content-Range` + `Accept-Ranges: bytes`），无 Range 时返回 `200 OK` + `Content-Length` + `Accept-Ranges: bytes` + `Content-Type: application/octet-stream` + `ETag: "<ipa_sha256>"`。

#### (5) 门户认证与数据接口（供 Module C PWA 使用）
- `POST /api/v1/auth/login` Body: `{"pin": "..."}` → 设置 `HttpOnly; Secure; SameSite=Lax` Cookie（`xb_ota_session`），返回 `{"role": "family"|"owner", "member_name": "..."}`。
- `POST /api/v1/auth/magic` Body: `{"token": "..."}` → 校验一次性/可撤销 Magic Invite Token，设置长效会话 Cookie。
- `POST /api/v1/auth/logout` → 清除会话 Cookie。
- `GET /api/v1/auth/me` → 未登录返回 `401`（不泄露任何业务字段）；已登录返回 `{"authenticated": true, "role": "family"|"owner", "member_name": "...", "origin": "..."}`。
- `GET /api/v1/portal/apps`（需已登录会话）：
  - `family` 角色仅返回 `audience == "family"` 的 App 列表及其当前生效 release 摘要（不含敏感内部路径或 token）。
  - `owner` 角色返回全部 App + 最近健康状态摘要。
- `GET /api/v1/portal/apps/{slug}/releases`（需已登录会话，遵守角色可见性）：返回版本历史列表（含是否当前活跃 `is_current`、build、version、notes、size、signing_method、created_at）。
- `POST /api/v1/portal/apps/{slug}/install-link`（需已登录会话），Body: `{"release_id": "<optional, defaults to current>"}` → 动态签发短时效 `manifest_url`、`install_url`（完整 URL 编码）与 `expires_at`。

#### (6) 管理与发布接口（仅限内网/Tailscale + `Authorization: Bearer <OTA_ADMIN_TOKEN>`，公网反代层直接 403）
- `GET /api/v1/admin/apps` → 列出全部注册 App、最新 build、设备覆盖与锁定参数。
- `POST /api/v1/admin/apps` → 注册或更新 App 锁定元信息（**禁止修改已有 App 的 `bundle_id` 和 `team_id`**，除非显式传 `allow_destructive_override=true`，默认拒绝返回 `409 Conflict`！）。支持返回/轮换该 App 的只读 `client_token`。
- `POST /api/v1/admin/publish`（`multipart/form-data`）：
  - 字段：`slug`, `version`, `build_number`, `channel`, `signing_method`, `signing_identity`, `bundle_id`, `team_id`, `provisioned_devices_json`, `profile_expires_at`, `ipa_sha256`, `release_notes`, `git_commit` + 文件 `ipa` + 可选文件 `icon_57` / `icon_512`。
  - **服务端强校验（防清档双重防线）**：
    1. 校验上传 `ipa` 的实际 SHA-256 等于 `ipa_sha256`。
    2. 服务端独立解压检查 `.ipa` 内 `Payload/*.app/Info.plist` 与 `embedded.mobileprovision`：验证真实 `CFBundleIdentifier == apps.bundle_id`、真实 Team ID == `apps.team_id`、真实 `CFBundleVersion == build_number`。
    3. 强制 `build_number > max_existing_build_number(slug)`（拒绝版本号倒退，返回 `409 Conflict`）。
    4. 原子写入存储文件 → 更新 SQLite `releases` 与 `apps.current_release_id` → 异步触发 Module C `NotifyDispatcher` 发版通知。
  - 返回 `201 Created`（含 `release_id`, `version`, `build_number`, `install_url_public`, `install_url_ipv6`, `portal_url`, `notified`）。
- `POST /api/v1/admin/apps/{slug}/rollback` Body: `{"release_id": "..."}` 或 `{"build_number": N}` → 原子切换 `apps.current_release_id` 到目标未撤销历史版本，不修改或删除旧 artifact。
- `POST /api/v1/admin/magic-tokens` → 生成家人/家庭成员专属 Magic Invite Link（含 role、label、有效期/可撤销 ID）。
- `GET /api/v1/admin/magic-tokens` & `DELETE /api/v1/admin/magic-tokens/{id}` → 查看与一键吊销。
- `POST /api/v1/admin/health-report` & `GET /api/v1/admin/health` → 接收并查询 Mac Watchdog 上报的证书/描述文件/TLS 到期状态，触发低余量预警通知。

---

## 5. Module B CLI (`xb-ota`) 契约

可执行入口：`/path/to/xiaobai-ota/cli/xb-ota`（Python 3，无需安装第三方包或 Homebrew）。
- 子命令：
  - `xb-ota doctor [--json]`：检查 Keychain 解锁状态、有效签名证书与到期天数、描述文件与已配对设备覆盖、Unraid 连通性。
  - `xb-ota apps list` / `xb-ota apps register ...`：查看与同步本机 `apps.json` 与服务端注册表。
  - `xb-ota release <slug> [--notes "..."] [--version X.Y.Z] [--build N] [--channel stable|beta] [--method debugging|release-testing] [--dry-run] [--json]`：
    1. 校验 Keychain 与证书/描述文件有效性。
    2. 向服务端拉取 `slug` 当前最高 build 与锁定的 `bundle_id`/`team_id`。
    3. 自动计算单调递增 build = `max(project_build, server_max_build) + 1`（或校验用户显式指定的 `--build > server_max_build`）。
    4. 临时/原子更新构建号 → `xcodebuild archive -allowProvisioningUpdates` → `xcodebuild -exportArchive`（自动生成 `ExportOptions.plist`，开启 `embedOnDemandResourcesAssetPacksInBundle = true`）。
    5. **IPA Save-Safety Auditor**：独立解析 `.ipa` 中的 `Info.plist`、`embedded.mobileprovision`、`codesign -dv --entitlements`，校验 Bundle ID、Team ID、Build 单调性、目标家庭 UDID 覆盖、过期时间，并提取 App Icon（57px / 512px）。
    6. 上传至 Unraid 内网/Tailscale `/api/v1/admin/publish` 并核对返回 SHA-256。
    7. 输出结构化 JSON（供远程 AI Agent 直接解析汇报）。
  - `xb-ota rollback <slug> --to-build <N> [--json]`：一键回滚线上版本指针。
  - `xb-ota verify-ipa <path-to.ipa> --expected-bundle-id ... --expected-team-id ...`：独立离线审计任意 IPA。

---

## 6. Module D Swift SDK (`FamilyOTAUpdater`) 契约

Swift Package 路径：`/path/to/xiaobai-ota/ios-sdk/FamilyOTAUpdater`（iOS 16+，零第三方依赖）。
核心公开 API：
```swift
public struct OTAUpdateConfiguration: Sendable {
    public let appSlug: String
    public let clientToken: String
    public let endpoints: [URL] // 默认 [https://openota.example.com, https://ota.example.com:20000]
    public let channel: String  // 默认 "stable"
    public let minimumCheckInterval: TimeInterval // 默认 1800s (30min)
}

public struct OTAUpdateInfo: Codable, Sendable, Equatable {
    public let slug: String
    public let displayName: String
    public let bundleId: String
    public let latestVersion: String
    public let latestBuild: Int
    public let updateAvailable: Bool
    public let forceUpdate: Bool
    public let releaseId: String?
    public let releaseNotes: String
    public let ipaSizeBytes: Int64
    public let installURL: URL?
}

@MainActor
public final class FamilyOTAUpdater: ObservableObject {
    @Published public private(set) var availableUpdate: OTAUpdateInfo?
    @Published public private(set) var isChecking: Bool
    public init(config: OTAUpdateConfiguration, ...)
    public func checkIfNeeded(force: Bool = false) async -> OTAUpdateInfo?
    public func startInstall(_ update: OTAUpdateInfo) async -> Bool
    public func dismiss(_ update: OTAUpdateInfo)
}
```
同时提供：
- **SwiftUI 视图修饰符**：`.otaUpdateAlert(updater:)` 与轻量顶栏横幅 `OTAUpdateBannerView`
- **UIKit / SpriteKit 桥接助手**：`OTAUpdatePresenter.presentIfAvailable(from: UIViewController, updater:)`（直接适配 `MyGame` SpriteKit 架构！）

---

## 7. Module C 通知器 (`notify/`) 契约

Python 包路径：`/path/to/xiaobai-ota/notify/`：
```python
class NotifyDispatcher:
    @classmethod
    def from_env(cls) -> "NotifyDispatcher": ...
    def notify_release(self, payload: dict) -> dict: ...
    def notify_expiry_alert(self, payload: dict) -> dict: ...
```
- 环境变量：
  - `OTA_TG_TOKEN_FILE`（默认容器内只读挂载 `/run/xb-tg/telegram-token`）与 `OTA_TG_CHAT_ID_FILE`（`/run/xb-tg/telegram-chat-id`）—— 严禁把 token 写入源码或日志！
  - `OTA_BARK_URL`（可选）
  - `OTA_WEBHOOK_URL`（可选）
- 失败绝不阻断发包主流程，记录结构化回执 `{"telegram": {"sent": bool, "error": ...}, ...}`。

---

## 8. 独立验证（Phase 3）准出红线

每个模块交付后必须由全新独立验证 Agent 执行真实校验，全部输出落盘至 `/path/to/xiaobai-ota/verification/`：
1. **协议与 `itunesstored` 模拟实测**：真实请求 `https://openota.example.com` 与 `https://ota.example.com:20000`（无 Cookie、无 Auth Header），校验 TLS 证书链（Let's Encrypt 有效）、`manifest.plist` XML 结构与 `Content-Type`、`.ipa` `200`/`206 Range` 下载与 SHA-256 100% 一致。
2. **安全对抗实测**：未授权访问 `/` 零信息泄漏、`/api/v1/portal/apps` 返回 401、公网访问 `/api/v1/admin/*` 与 `/api/v1/publish` 返回 403、过期/篡改签名/伪造 Host/路径遍历 `..`/跨 App Token 全部被拒、源码与镜像零密钥泄漏扫描。
3. **无头全链路冒烟实测**：在非交互终端下用 `xb-ota release canary` 真实构建、签名并发布金丝雀 App **v1 (Build 1)** 与 **v2 (Build 2)**，验证无 GUI 弹窗阻断、Build 单调递增、双端可下载。
4. **升级兼容性与家人视角走查**：独立对比 v1 与 v2 `.ipa` 的 Bundle ID、Team ID、Signing Identity、ProvisionedDevices（确认同时覆盖 `Owner-iPhone` 与 `Family-iPhone`）、验证版本回滚指针切换、验证微信浏览器拦截提示、验证 `FamilyOTAUpdater` 离线/超时静默与升级跳转逻辑。
