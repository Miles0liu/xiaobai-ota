# 2 分钟接入一个新自研 iOS App（家庭 OTA 接入指南）

> 适用环境：Apple Team `TEAMID1234` · 家庭 OTA 服务端 Unraid `192.168.1.100:18820` / Tailscale `100.64.0.10:18820`  
> 公网双入口：IPv4 FRP `https://openota.example.com` · IPv6 直连 `https://ota.example.com:20000`  
> 工具链：`/path/to/xiaobai-ota/cli/xb-ota` · 本地 Swift Package `/path/to/xiaobai-ota/ios-sdk/FamilyOTAUpdater`

---

## 一、接入前 30 秒核对清单

| 检查项 | 要求 | 说明 |
|---|---|---|
| Apple Team ID | `TEAMID1234` | 与本机 `Apple Development: Your Name (CERTID1234)` 一致 |
| Bundle ID | 固定、唯一（如 `com.example.myapp`） | 注册后**绝对不可更改**，修改会导致 iOS 沙盒容器变化而清档 |
| iOS 最低版本 | `>= iOS 16.0` | `FamilyOTAUpdater` 零第三方依赖，支持 iOS 16+ |
| 目标设备覆盖 | `Owner-iPhone`（`00008150-0000000000000001`）<br>`Family-iPhone`（`00008150-0000000000000002`） | `audience=family` 的 App 必须覆盖两位家庭成员 UDID |
| 本机凭据 | `.local/ota.env`（权限 `600`）已配置 `OTA_SERVER_URL` 与 `OTA_ADMIN_TOKEN` | 严禁将任何 Token 写入代码或 Git 仓库 |

先跑一次只读体检，确认本机签名证书、描述文件与服务端均正常：

```bash
cd /path/to/xiaobai-ota
./cli/xb-ota doctor --json
```

---

## 二、第 1 步：注册并锁定 App 元信息（30 秒）

使用 `xb-ota apps register` 同时写入本机 `.local/apps.json` 并同步注册到 Unraid 服务端（`--sync-remote`）：

```bash
cd /path/to/xiaobai-ota

./cli/xb-ota apps register \
  --slug myapp \
  --display-name "我的自研 App" \
  --bundle-id com.example.myapp \
  --team-id TEAMID1234 \
  --project "/Users/yourname/work/myapp/MyApp.xcodeproj" \
  --scheme MyApp \
  --configuration Release \
  --audience family \
  --method debugging \
  --channel stable \
  --required-udid 00008150-0000000000000001 \
  --required-udid 00008150-0000000000000002 \
  --client-token-file "/path/to/xiaobai-ota/.local/myapp-client-token" \
  --sync-remote
```

关键参数说明：
- `--slug`：全小写字母/数字/连字符（`^[a-z0-9][a-z0-9-]{1,31}$`），作为 URL 与发布标识。
- `--audience`：
  - `family`：成员端门户与主人端均可见。
  - `owner_only`：仅主人端可见（适合个人实验性工具 App，可仅传 `Owner-iPhone` 的 UDID）。
- `--method`：默认 `debugging`（复用 1 年期付费 `Apple Development` 证书，与 Xcode 真机调试无缝覆盖、零清档）；如需无开发者模式分发，可显式设为 `release-testing`（Ad-Hoc）。
- **防漂移锁定**：一旦注册成功，服务端与本地均锁定 `bundle_id` 和 `team_id`，后续任何企图修改都会返回 `409 Conflict` 阻断，防止误清档。

确认注册表：

```bash
./cli/xb-ota apps list --remote
```

---

## 三、第 2 步：保存 App 专属只读 `client_token`（15 秒）

首次 `--sync-remote` 注册时，服务端会生成该 App 专属的只读 `client_token`（服务端仅存 SHA-256 哈希）：
- 该 Token **仅允许调用该 App 自己的** `GET /api/v1/apps/<slug>/check` 接口；
- **不能**查询其他 App、**不能**发布、**不能**回滚或访问管理接口。

将拿到的只读 `client_token` 保存到 `.local/<slug>-client-token`（权限 `600`），**切勿提交到任何 Git 仓库**。构建时 `xb-ota release` 会自动读取 `--client-token-file` 并通过临时 `0600` xcconfig 注入编译期构建变量 `OTA_CLIENT_TOKEN`（不会出现在进程命令行参数或代码库中）：

```bash
chmod 600 /path/to/xiaobai-ota/.local/myapp-client-token
```

---

## 四、第 3 步：接入 `FamilyOTAUpdater` Swift Package（45 秒）

### 4.1 在 Xcode 中添加本地包依赖与 Info.plist 映射

1. 打开目标 App 的 `.xcodeproj` / `.xcworkspace`。
2. 顶部菜单：**File → Add Package Dependencies… → Add Local…**
3. 选择目录：`/path/to/xiaobai-ota/ios-sdk/FamilyOTAUpdater`
4. 将 `FamilyOTAUpdater` 库链接到你的主 App Target。
5. 在主 App Target 的 `Info.plist`（或 Build Settings 的 `INFOPLIST_KEY_*`）中配置两项（与 `canary-app/XBOTACanary/Info.plist` 完全一致）：
   - `OTAClientToken` = `$(OTA_CLIENT_TOKEN)`（由 `xb-ota release` 根据 `--client-token-file` 自动注入）
   - `LSApplicationQueriesSchemes` 数组加入 `itms-services`

### 4.2 接入方式 A：SwiftUI App（推荐，5 行代码，兼容 iOS 16+）

```swift
import FamilyOTAUpdater
import SwiftUI

@main
struct MyApp: App {
    @StateObject private var updater = FamilyOTAUpdater(
        config: OTAUpdateConfiguration(
            appSlug: "myapp",
            clientToken: Bundle.main.object(forInfoDictionaryKey: "OTAClientToken") as? String ?? ""
            // 默认 endpoints = [https://openota.example.com, https://ota.example.com:20000]
            // 默认 channel = "stable", minimumCheckInterval = 1800 (30 分钟防打扰)
        )
    )
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            ContentView()
                .otaUpdateAlert(updater: updater) // 有新版自动弹出温和更新弹窗
                .onChange(of: scenePhase) { phase in
                    if phase == .active {
                        Task { _ = await updater.checkIfNeeded() }
                    }
                }
        }
    }
}
```

如果更希望顶部轻量横幅而非弹窗，可在主页顶部放置 `OTAUpdateBannerView(updater: updater)`。

### 4.3 接入方式 B：UIKit / SpriteKit App

```swift
import FamilyOTAUpdater
import UIKit

@MainActor
final class MainViewController: UIViewController {
    private lazy var updater = FamilyOTAUpdater(
        config: OTAUpdateConfiguration(
            appSlug: "myapp",
            clientToken: Bundle.main.object(forInfoDictionaryKey: "OTAClientToken") as? String ?? ""
        )
    )

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        Task {
            if await updater.checkIfNeeded() != nil {
                OTAUpdatePresenter.presentIfAvailable(from: self, updater: updater)
            }
        }
    }
}
```

> 离线/断网静默保证：`FamilyOTAUpdater` 内置 6 秒超时与双入口自动切换（先 `openota.example.com`，失败切 `ota.example.com:20000`），网络不通时完全静默、不弹窗、不阻塞启动。

---

## 五、第 4 步：首次构建、审计与发包（30 秒）

### 5.1 先做一次 Dry-Run 预检（不构建、不上传）

```bash
cd /path/to/xiaobai-ota
./cli/xb-ota release myapp --notes "v1.0.0 首次接入家庭 OTA" --dry-run --json
```

确认输出中：
- `bundle_id` 与 `team_id` 精确匹配；
- `target_build` 单调递增；
- `export_options.embedOnDemandResourcesAssetPacksInBundle` 为 `true`（如使用了 ODR）。

### 5.2 校验描述文件与设备覆盖

```bash
python3 ops/xb-ota-doctor.py --check-apps-config .local/apps.json --skip-network
```

如提示某台家庭设备缺失，先用 Xcode 打开项目对真机刷新一次描述文件（或执行 `xcodebuild -allowProvisioningUpdates`），再复检。

### 5.3 正式一键构建、审计并发布

```bash
./cli/xb-ota release myapp --notes "v1.0.0 首次接入家庭 OTA" --json
```

`xb-ota release` 会自动完成：
1. 计算严格递增 Build 号；
2. 无头 `xcodebuild archive -allowProvisioningUpdates` + `-exportArchive`；
3. **IPA Save-Safety Auditor** 校验（Bundle ID、Team ID、Codesign、UDID 覆盖、Profile 有效期、提取 57/512 图标）；
4. 上传至 Unraid 内网 `/api/v1/admin/publish` 并二次校验 SHA-256 与内嵌签名；
5. 自动通过 `@your_ota_bot` 给主人发送 Telegram 发包回执。

### 5.4 真机验收

1. 在 `Owner-iPhone`（以及家庭成员 `Family-iPhone`）用 **Safari** 打开 `https://openota.example.com`（或 5G 下 `https://ota.example.com:20000`）。
2. 使用家庭访问码或 Magic Invite Link 登录门户，点击新 App 的「安装」。
3. 确认桌面图标与版本正确安装并正常启动；发第二个小版本（`Build + 1`）确认 App 内自动弹窗提示更新且数据原地保留。
