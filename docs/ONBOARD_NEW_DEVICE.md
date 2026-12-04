# 新增家庭成员 iPhone / iPad 设备接入指南

> 适用环境：Apple Team `TEAMID1234` · 付费个人开发者账号（每设备类型每年上限 100 台）  
> 当前已登记家庭核心设备：
> - `Owner-iPhone`：`00008150-0000000000000001`
> - `Family-iPhone`：`00008150-0000000000000002`

---

## 一、为什么必须先登记设备 UDID？

家庭私人 OTA 使用 Apple 付费开发者签名（默认 `debugging` Development 模式，可选 `release-testing` Ad-Hoc 模式）。iOS 系统安装前会校验 `.ipa` 内嵌的 `embedded.mobileprovision` 是否包含当前手机的 **UDID**：
- 未包含 UDID 的设备点击安装会在进度到约 80% 时报错「**无法验证完整性**」；
- 一旦将新设备注册进 Team `TEAMID1234` 并刷新描述文件后，重新打包发布即可安装。

---

## 二、第 1 步：获取新设备的 UDID

### 方法 A：数据线连接本机 Mac（最稳妥，推荐）

1. 用数据线连接新 iPhone / iPad 到这台 Mac，在手机上点「信任此电脑」。
2. 在终端运行：

```bash
xcrun devicectl list devices
```

输出中的 **Identifier / UDID**（形如 `00008150-0000000000000002`，注意取 24/25 位硬件 UDID，不是 CoreDevice 的 UUID；如不确定可同时运行下面命令查看精准 UDID）：

```bash
system_profiler SPUSBDataType | grep -A 12 -E "iPhone|iPad" | grep -E "iPhone|iPad|Serial Number"
```

> 注：iPhone X 及以后机型 `Serial Number` 呈现为 24 位无横杠十六进制，Apple UDID 格式为「前 8 位 + `-` + 后 16 位」，例如 `00008150-0000000000000002`；或者直接在 **Finder 边栏点击该设备 → 连续点击顶部机型名称下方小字** 即可复制带横杠的标准 UDID。

### 方法 B：新设备不在 Mac 身边（远程获取）

- 如果对方手边有任意 Mac / Windows（iTunes/Apple Devices），可在设备信息栏点击序列号切换出 UDID 发给你；
- 或通过 Apple Configurator / 信任的描述文件查询工具读取并核对 25 位格式（`8位-16位`）。

---

## 三、第 2 步：将设备注册到 Apple Developer 账号（Team `TEAMID1234`）

### 方式 1：Apple Developer 网页端（无需手机插在 Mac 上）

1. 登录 [https://developer.apple.com/account/resources/devices/list](https://developer.apple.com/account/resources/devices/list)（确认右上角 Team 为 `TEAMID1234`）。
2. 点击 **+**（Register a Device）。
3. 选择平台 **iOS, tvOS, watchOS**，填写易辨认的 `Device Name`（如 `Bama-iPad`）与刚获取的 `Device ID (UDID)`。
4. 点击 **Continue → Register** 完成登记。

### 方式 2：Xcode 自动注册（手机插在 Mac 上时）

1. 打开 Xcode → **Window → Devices and Simulators**。
2. 选中新连接的设备，若提示「Use for Development」点击确认，Xcode 会自动把 UDID 注册到 `TEAMID1234`。

---

## 四、第 3 步：刷新本机 Provisioning Profiles

新设备注册到 Apple 后台后，本机旧的 `.mobileprovision` **不会**自动多出这台设备，必须刷新：

1. **自动签名项目（如 `canary`、`mygame`）**：
   - 打开 Xcode → **Settings (⌘,) → Accounts → 选中 Team `TEAMID1234` → 点击 Download Manual Profiles**；
   - 或直接执行一次 `xb-ota release <slug>`（内部带有 `xcodebuild -allowProvisioningUpdates`，Xcode 会自动从 Apple 拉取包含新 UDID 的新版 Team Provisioning Profile！）。
2. **手动/Ad-Hoc 描述文件项目**：
   - 前往 Apple Developer Portal → **Profiles** → 编辑对应 Profile → 勾选新设备 → **Save → Download** → 双击导入（自动落盘到 `~/Library/Developer/Xcode/UserData/Provisioning Profiles/`）。

---

## 五、第 4 步：更新本地配置并运行 Watchdog 验证覆盖

### 5.1 更新本机 `.local/apps.json`

在 `/path/to/xiaobai-ota/.local/apps.json` 中，把新设备加入：
- `default_required_udids`
- `device_labels`（如 `"<新UDID>": "妈妈的iPad"`）
- 对应 `family` 应用的 `required_udids`

### 5.2 用 `xb-ota-doctor.py` 验证新 UDID 已真正覆盖

```bash
cd /path/to/xiaobai-ota

python3 ops/xb-ota-doctor.py \
  --check-apps-config .local/apps.json \
  --device "XiaoBai=00008150-0000000000000001" \
  --device "Family-iPhone=00008150-0000000000000002" \
  --device "新成员设备=<新UDID>" \
  --skip-network
```

如果某应用仍显示 `MISSING:新成员设备`，说明该应用的 `.mobileprovision` 尚未刷新，重新执行一次该项目的 `-allowProvisioningUpdates` 归档或手动刷新 Profile 后再跑一次上述命令，直到所有 `family` 应用显示 `[OK]`。

---

## 六、第 5 步：目标设备端一次性准备

### 6.1 默认 `debugging` 模式：开启「开发者模式」（仅需一次）

iOS 16+ 安装 `Apple Development` 签名的 App 需要开启系统开发者模式：
1. 若从未装过开发版 App，可先从家庭门户点击安装一次（安装后首次打开会触发系统显示「开发者模式」入口，或用数据线连 Mac 打开一次 Xcode Devices）。
2. 在手机打开：**设置 → 隐私与安全性 → 拉到最底部「开发者模式」→ 打开开关 → 按提示重启手机 → 重启后确认开启**。
3. 首次启动 App 如提示「不受信任的开发者」，前往 **设置 → 通用 → VPN与设备管理 → 开发者 App → 信任 `Your Name`**。

### 6.2 可选：免开开发者模式（切换 Ad-Hoc `release-testing`）

如果希望长辈/新成员完全免去「开发者模式」重启步骤，可以为**新建的** App 使用 Ad-Hoc 模式：
- 在 Apple Developer 创建 `Apple Distribution` 证书与 `Ad Hoc` Profile（或启用 Automatic Signing + `method = release-testing`）；
- 发包时指定 `--method release-testing`（或在 `.local/apps.json` 将该 App 的 `method` 设为 `release-testing`）。

> **重要防清档提醒**：对于**已在手机上以 `debugging` 模式安装并存有重要进度**的旧 App（例如家人手机上的 `示例游戏 MyGame`），请继续保持 `debugging` 模式！切勿在未先备份存档（`Documents/profile.json`）及未在金丝雀测试验证的情况下贸然跨证书类型切换。

### 6.3 生成该家庭成员专属 Magic Invite Link

在内网或 Tailscale 环境通过管理 API 生成一条可独立吊销的邀请链接（严禁在终端打印或留存明文 Token 到日志）：

```bash
set -a && source /path/to/xiaobai-ota/.local/ota.env && set +a

curl -sS -X POST "${OTA_SERVER_URL}/api/v1/admin/magic-tokens" \
  -H "Authorization: Bearer ${OTA_ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"role":"family","label":"新家庭成员设备","expires_in_days":30}'
```

将返回的门户魔法链接发给家人，请对方使用 **Safari** 打开即可自动登录并记住 180 天会话，并可添加到主屏幕变成私人 App Store PWA 图标。

---

## 七、第 6 步：发包并真机验收

1. 为目标 App 执行一次重新发包（`./cli/xb-ota release <slug> --notes "支持新家庭设备安装" --json`）。
2. 核对输出 JSON 中 `release.provisioned_devices` 已包含新设备 UDID，且 `audit_summary.provisioned_device_count` 与预期设备总数一致。
3. 在新设备 Safari 打开 `https://openota.example.com`（或 5G 下 `https://ota.example.com:20000`），点击安装并验证正常打开。
