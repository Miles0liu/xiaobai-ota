# iOS OTA 原地升级存档安全规范（Save-Data Safety Specification）

> 适用范围：Xiaobai Family iOS OTA 分发体系下的全部私有 iOS App 与本地离线游戏（以示例应用 `MyGame, com.example.mygame` 为基准说明）。

---

## 1. 核心原则：为什么原地 OTA 升级不会清档

iOS 每个 App 的磁盘空间分为两个完全隔离的容器：
1. **Bundle Container**（`<UUID>/MyApp.app`）：存放可执行文件、资源、内嵌描述文件；升级时由系统整体替换为新版。
2. **Data Container**（`<DataUUID>/Documents`、`Library/Preferences`、`Library/Application Support`、`Library/Caches`、`tmp`）：存放用户存档、偏好设置与本地数据库。

当用户通过 `itms-services://` 安装新版本 `.ipa` 时，只要新旧版本满足下述 **5 项硬性不变量**，iOS（`installd` / `itunesstored`）会执行 **原地覆盖升级（In-Place Upgrade）**：
- **只替换 Bundle Container**，**原封不动保留 Data Container 与匹配的 Keychain 条目**；
- 用户**绝不需要**卸载旧版（**警告：手动卸载旧版会立即永久销毁本地 Data Container！**）。

---

## 2. 接入前持久化基线审计清单（通用模板）

在将任何存有重要本地进度（游戏存档、笔记、记账数据）的既有 App 首次接入 OTA 之前，建议完成以下只读审计：

### 2.1 签名与工程基线（不可漂移锁定参数）

| 构建/签名属性 | 示例基线 | 锁定策略 |
|---|---|---|
| `PRODUCT_BUNDLE_IDENTIFIER` | `com.example.mygame` | **永久锁定，严禁变更** |
| `DEVELOPMENT_TEAM` | `TEAMID1234` | **永久锁定，严禁变更** |
| `application-identifier` | `TEAMID1234.com.example.mygame` | **永久锁定，严禁变更** |
| `MARKETING_VERSION` (`CFBundleShortVersionString`) | `1.0` | 展示版本号 |
| `CURRENT_PROJECT_VERSION` (`CFBundleVersion`) | `1` → `2` → … | **只增不减**（每次 OTA 发版必须严格递增） |
| `CODE_SIGN_STYLE` | `Automatic` | 与既有安装方式保持一致（如付费 `Apple Development` 对应 OTA `debugging` 模式） |
| `CODE_SIGN_ENTITLEMENTS` | 检查 `.entitlements` | Keychain 组 / App Group / iCloud 容器集合只增不减 |

### 2.2 常见持久化位置与资源包风险核对

| 类别 | 典型路径 / 机制 | OTA 升级安全性与要求 |
|---|---|---|
| **主业务存档（JSON / Plist）** | `<Sandbox>/Documents/profile.json` | **100% 原地保留**。建议使用 `.atomic` 原子写入与 `decodeIfPresent` 向后兼容解码。 |
| **偏好设置** | `UserDefaults.standard` (`Library/Preferences/<bundle_id>.plist`) | **100% 原地保留**。 |
| **本地数据库** | `Library/Application Support/<AppName>/*.sqlite` | **100% 原地保留**。升级迁移前先留快照，严禁失败时删库重建。 |
| **On-Demand Resources (ODR)** | `NSBundleResourceRequest` | **关键约束**：自建 OTA 没有 Apple ODR CDN。打包导出 `ExportOptions.plist` **必须强制开启** `<key>embedOnDemandResourcesAssetPacksInBundle</key><true/>`，将全部 ODR 资产内嵌进 `.app/OnDemandResources/`；否则运行时下载资源包必然失败。 |

---

## 3. 五项硬性保档不变量（OTA 发布门禁）

任何通过 `xb-ota` 发布到 OTA 服务器的 `.ipa`，在 **Mac 端 CLI 审计器** 与 **服务端 `/api/v1/admin/publish`** 双重校验中必须 100% 满足以下 5 项不变量；任意一项失败必须硬拒绝发布（HTTP `409 Conflict`）：

| # | 不变量 | 校验对象 | 必须满足的条件 | 破坏后果 |
|---|---|---|---|---|
| **I-1** | **Bundle ID 不可漂移** | `.ipa` 内 `Payload/*.app/Info.plist` → `CFBundleIdentifier` | 必须严格等于服务端 `apps.bundle_id` | iOS 视作全新独立 App，旧存档不可见；用户误删旧版即永久清档 |
| **I-2** | **Team ID & App Identifier 不可漂移** | `embedded.mobileprovision` → `TeamIdentifier[0]` 与 `Entitlements.application-identifier`；`codesign -d --entitlements` | 必须严格等于服务端 `apps.team_id` 且 `application-identifier == "<team_id>.<bundle_id>"` | iOS 拒绝覆盖安装，或导致 Keychain 访问组不匹配 |
| **I-3** | **Build 号严格单调递增** | `Info.plist` → `CFBundleVersion`（解析为整数） | 必须满足 `new_build > max_existing_build_number(slug)`；客户端 `FamilyOTAUpdater` 额外校验 `latestBuild > currentBuild` | 同号或降级可能导致覆盖失败、行为不确定或新旧存档 Schema 倒挂 |
| **I-4** | **目标设备与描述文件有效** | `embedded.mobileprovision` → `ProvisionedDevices` & `ExpirationDate` | 必须覆盖所有已登记目标设备 UDID，且距离过期有安全余量 | 手机下载完 IPA 后在桌面卡住“无法安装，完整性无法验证” |
| **I-5** | **ODR 资产包强制内嵌** | `ExportOptions.plist` 与 `.ipa` 包内结构 | 若工程含任何 `on-demand-resource-tags`，`embedOnDemandResourcesAssetPacksInBundle` 必须为 `true`，且 `.app` 内包含 `OnDemandResources/` 或内嵌 `AssetPackManifest.plist` | 自建 OTA 下运行时 ODR 下载 100% 失败 |

---

## 4. 签名类型与升级路径兼容性矩阵

| 已安装旧版来源 | OTA 新版签名模式 | 原地覆盖是否允许 | `Documents` / `Library` / `UserDefaults` | Keychain / App Group / iCloud 注意事项 | 风险等级与建议 |
|---|---|---|---|---|---|
| **Xcode / `devicectl` 直装**（`Apple Development`，`get-task-allow=true`，付费 Team） | **OTA `debugging`**（同一付费 `Apple Development` 证书 + 同 Team） | **允许（原生一致）** | **100% 保留** | Entitlements 完全一致，零差异；有效周期 1 年（非免费账号 7 天） | **推荐默认路线** |
| **OTA `debugging`** | **OTA `debugging`** | **允许** | **100% 保留** | 只要证书/Profile 续期保持同一 Team ID，换新证书后依然原地保留 | **推荐默认路线** |
| **Xcode / OTA `debugging`** | **OTA `release-testing` (Ad-Hoc)**（同 Team + 同 Bundle ID） | 通常允许（同 `application-identifier`） | 保留（前提：不卸载旧版） | `get-task-allow` 由 `true` → `false`；**若 App 使用 CloudKit / APNs，环境会从 `Development` 切到 `Production`（数据隔离！）**；建议先在金丝雀 App 实测再迁移正式 App | **谨慎切换**（无 CloudKit/APNs 且经金丝雀验证后可行） |
| **OTA `release-testing` (Ad-Hoc)** | **OTA `release-testing` (Ad-Hoc)** | **允许** | **100% 保留** | 需注意 Ad-Hoc Profile 同样按年续期且绑定设备 UDID 列表；免开开发者模式 | **推荐**（适合面向亲友的新 App） |
| **Development / Ad-Hoc** | **TestFlight / App Store**（同 Team + 同 Bundle ID） | 允许向前覆盖 | 保留 | 切换到 `Production` 推送/CloudKit 环境；**不可逆**：之后再想切回自建 OTA 通常会被系统拒绝，只能卸载（会清档！） | **单向不可逆**，仅在决定正式上架后使用 |
| **任意旧版** | **不同 Team ID / 不同 Bundle ID / 免费个人账号（7天）** | **拒绝或安装为第二个 App** | **不共享，卸载旧版必丢档！** | 沙盒 UUID 与 `application-identifier` 彻底隔离 | **严禁使用** |

### 4.1 Keychain、App Group 与 iCloud 专项细则

1. **Keychain（`SecItem*`）**：
   - iOS Keychain 条目默认归属于 `<TeamID>.<BundleID>` 访问组（`keychain-access-groups` 第一项）。
   - 只要 `Team ID` 与 `Bundle ID` 不变，原地 OTA 覆盖不会清除 Keychain，且续期/轮换签名证书不影响已存 Keychain 读取。
   - 若 App 声明了自定义共享 `keychain-access-groups`，后续所有版本必须在 `.entitlements` 中保留原有组名。
2. **App Group（`group.*`）**：
   - 共享容器路径由 `com.apple.security.application-groups` entitlement 授权。
   - 若某次发布因导出配置失误丢失了该 entitlement，App 启动时 `containerURL(forSecurityApplicationGroupIdentifier:)` 将返回 `nil`，造成“读不到存档”的假象。
   - **硬规则**：使用 App Group 的 App，必须在发布前比对新旧 `.ipa` 的 `codesign -d --entitlements`，确保既有 `application-groups` 集合只增不减。
3. **iCloud / CloudKit / `NSUbiquitousKeyValueStore`**：
   - **最大陷阱**：`debugging`（Development）签名的 App 写入的是 CloudKit **Development** 容器；`release-testing`（Ad-Hoc）与 App Store 写入的是 CloudKit **Production** 容器，**两套云库完全隔离**！
   - 若 App 引入 iCloud/CloudKit，从建库第一天起就应固定单一签名轨道，严禁中途混切。

---

## 5. 发布前与真机升级验收实操清单

### 5.1 每次发包前必过校验（自动化）

1. **核对包内身份与版本号**（`xb-ota verify-ipa` 或手动命令）：
   ```bash
   # 解压临时目录检查 Info.plist
   plutil -p Payload/*.app/Info.plist | grep -E "CFBundleIdentifier|CFBundleVersion|CFBundleShortVersionString"
   # 检查内嵌描述文件 TeamID、AppID、UDID 列表与过期时间
   security cms -D -i Payload/*.app/embedded.mobileprovision | plutil -p - | grep -A 25 -E "TeamIdentifier|application-identifier|ProvisionedDevices|ExpirationDate|get-task-allow"
   # 检查真实签名 Entitlements
   codesign -d --entitlements - --xml Payload/*.app
   ```
2. **核对 ODR 资源包是否内嵌**（含 ODR 的 App）：
   ```bash
   unzip -l MyApp.ipa | grep -E "OnDemandResources|AssetPackManifest" | head -20
   ```

### 5.2 新 App 首次接入 / 切换签名模式前的金丝雀验收

1. 在目标真机安装金丝雀 App（`XBOTACanary`, `com.example.ota.canary`）**Build 1**，写入哨兵存档（含随机 UUID 与时间戳）。
2. 通过 OTA 通道覆盖安装 **Build 2**（不卸载 Build 1）。
3. 启动 Build 2，验证：
   - 版本号更新为 Build 2；
   - 哨兵存档 UUID 与时间戳 100% 保留；
   - `UserDefaults` 标志位完整保留。

### 5.3 高价值正式存档的额外冷备份（升级正式 App 前的保险栓）

首次把真机上存有重要进度的 App 接入 OTA 之前，建议通过 Mac 连接手机提前冷备一次 `Documents/` 存档到本机安全目录（不入 Git）：
```bash
# 查看设备列表获取 Device ID
xcrun devicectl list devices
# 只读导出 App 沙盒 Documents 目录到本地备份
xcrun devicectl device copy from \
  --device "<DEVICE_ID>" \
  --domain-type appDataContainer \
  --domain-identifier com.example.mygame \
  --source Documents/profile.json \
  --destination "$HOME/Desktop/mygame-backup-$(date +%Y%m%d)/profile.json"
```

---

## 6. 面向自建 App 的存档安全开发最佳实践

无论自建 iOS App 使用 JSON、SQLite、CoreData 还是 SwiftData，统一遵循以下工程规范：

### 6.1 JSON / PropertyList 存档（适用于小游戏、工具类 App）

1. **存放目录**：重要进度放 `FileManager.SearchPathDirectory.documentDirectory` 或 `.applicationSupportDirectory`。**严禁**将不可再生进度放入 `Library/Caches` 或 `tmp`（系统磁盘紧张或升级清理时会直接抹除）。
2. **原子写入 + 双份滚动备份（防写坏 & 防新版本解码失败覆写）**：
   - 每次写入前若存在有效旧文件，先复制/硬链为 `profile.bak.json`；
   - 使用 `data.write(to: url, options: .atomic)`（系统先写临时文件再 `rename(2)` 原子替换）；
   - 启动加载时记录上次成功运行的 `CFBundleVersion`；若检测到版本升级（`currentBuild > lastRunBuild`），先自动留存一份升级前快照 `profile-pre-b<currentBuild>.bak.json`（保留最近 3 份，滚动清理）。
3. **解码失败绝对禁止静默覆写原文件**：
   - 若主文件解码失败：先尝试读取 `profile.bak.json`；
   - 若两者均失败：**先将原文件重命名为 `profile-corrupt-<timestamp>.json` 隔离保护**，再提示降级回滚，绝不在初始化阶段用空白对象覆盖原档！
4. **Codable Schema 演化铁律**：
   - 顶层结构包含 `schemaVersion: Int`；
   - 遵循“只增不删、只宽不严”：新增字段一律提供 `decodeIfPresent` 默认值或声明为 `Optional`；
   - 持久化枚举（`enum`）实现容错解码（未知 `rawValue` 回退安全默认 case，不抛错）；
   - 每次改动模型后补充“历史旧版 JSON fixture 反序列化回归测试”。

### 6.2 SQLite / CoreData / SwiftData（适用于记账、笔记、媒体库等数据密集型 App）

1. **统一放 `Application Support/<AppName>/`**（避免暴露到系统“文件”App 导致误删），且在同目录保留 `-wal` / `-shm` 文件。
2. **升级前快照（SQLite Backup / WAL Checkpoint）**：
   - 检测到 `currentBuild > lastRunBuild` 且尚未打开迁移写入前，先对数据库执行安全备份（如 `sqlite3_backup` 或关闭后复制主库 + WAL/SHM 到 `backups/db-pre-b<build>/`），保留最近 3 个版本快照。
3. **强制使用声明式可迁移 Schema**：
   - **SwiftData**：使用 `VersionedSchema` + `SchemaMigrationPlan`，绝不直接修改线上已发布字段类型或删除非空列；
   - **CoreData**：每次改表新建 `.xcdatamodel` 版本，开启轻量级迁移（`NSMigratePersistentStoresAutomaticallyOption = true`, `NSInferMappingModelAutomaticallyOption = true`）；
   - **裸 SQLite**：使用 `PRAGMA user_version` 维护有序幂等迁移脚本，所有 DDL/数据迁移包裹在单一事务内，失败自动回滚。
4. **严禁破坏性兜底**：
   - **绝对禁止**在生产代码中出现“打开数据库失败 → `removeItem(at: storeURL)` 删库重建”这类模板代码！正确做法是保留原库并让管理员通过 OTA 一键回滚到上一版本（`xb-ota rollback <slug> --to-build <prev>`）。
