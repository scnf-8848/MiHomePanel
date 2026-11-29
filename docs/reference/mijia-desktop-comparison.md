# mijia-desktop 的登录 / 轮询 / 卡片适配：与本项目对比

> 2026-11-29 调研对象：<https://github.com/ALittlePandaMan/mijia-desktop>（Tauri 2 + Rust + TypeScript，原创代码 MIT）。
> 本文是 [mijia-desktop-video.md](mijia-desktop-video.md) 的**姊妹篇**：那篇专讲摄像头取流，这篇只讲
> **非摄像头**的四件事——登录、设备获取、卡片/详情页适配，外加几个工程取舍。
> 四档状态：**仅参考**（纯对比，不产生功能改动，也不改变任何既有结论）。
> 落点：本文件 + `docs/reference/README.md`「四、仅参考」索引 + `TODO.md`「最近完成」。
> 证据来自本地 clone 的源码快照（仓库外，不是交付物），下文只给**仓库相对路径 + 函数名**，
> 不写本机绝对路径。

## 0. 一句话总览

| 维度 | 本项目 | mijia-desktop | 差异性质 |
| --- | --- | --- | --- |
| 登录方式 | 米家 App 扫码（mijiaAPI 上游 `QRlogin`） | 米家 App 扫码（Rust 自研 `auth.rs`） | **同**（都只有扫码，都单账号） |
| 凭据落地 | `~/.config/mijia-api/auth.json` 明文 JSON，与 CLI 共用 | OS keyring（Windows 凭据管理器），JSON + zeroize 清零，前端只见 `SessionView` | **不同**（安全性差别，非功能差别） |
| 地区 | 固定大陆（`cn`），上游无 region 概念 | 8 个地区可选（`cn/de/us/ru/tw/sg/in/i2`） | 不同 |
| token 刷新 | 上游每次请求前 `_refresh_token()` 自动续期 | 主 serviceToken **不刷新**，过期重扫；助手 token 单独 refresh | 不同 |
| 设备列表 | 启动拉一次 + 每 5 分钟拓扑重拉 | 进家庭拉一次 + 每 30 秒全量重拉 | 不同（对方勤快 10 倍） |
| 属性轮询 | 前台 3 秒 / 托盘 15 秒，批量每片 300 条 | 可见卡 10 秒 / 详情 5～10 秒，批量每片 64 台 · 90 属性 | 不同（我们前台快 3 倍） |
| 推送 | 无（MQTT 实测可通但许可受限，仅个人自用） | 无（`PERFORMANCE.md` 明说桌面登录未验证推送鉴权） | **同**（都靠批量补读） |
| 能力来源 | 本地声明式 `PROFILES`/`SLOTS`/`STYLES` + 4 条型号特判 | 云端拉米家 App 配置（卡片布局）+ 本地 167 条 category 能力规则 + 1 条 model 覆盖 | 不同（本地可控 vs 跟随 App） |
| 详情页 | 统一 `DetailDialog` 数据驱动拼装，仅摄像头按品类分支 | 按 category/型号选 `PanelLayout`，控件按能力拼装 + schema 兜底，多个专用页 | 不同（一页通用 vs 多壳专用） |

## 1. 登录：方式一样，凭据管理是两套哲学

### 1.1 扫码是唯一入口，两边都没有密码/验证码/token 登录

- 对方：`src/ui/login-page.ts` 只渲染二维码（`aria-label='扫码登录'`），Tauri 命令只有
  `start_login` / `poll_login` / `cancel_login` / `logout`（`src-tauri/src/lib.rs`）。
  二维码来自 `account.xiaomi.com/longPolling/loginUrl`，后端长轮询 `lp`、前端 1.3 秒查一次
  （`src/main.ts::scheduleLoginPoll`）。
- 本项目：`mihome/ui/login.py` 把上游 `mijiaAPI.QRlogin()` 拆成 `_fetch()`（取二维码）
  和 `_wait()`（worker 线程里阻塞长轮询，上游上限 120 秒），适配 GUI。
- 两边都**不支持多账号**：对方 keyring 条目固定 `account="active"`，换号覆盖；
  本项目只有一份 `auth.json`，设置页明写"目前同一时间只支持一个账号"。

### 1.2 凭据落地：keyring + zeroize vs 明文 JSON

| | 本项目 | mijia-desktop |
| --- | --- | --- |
| 位置 | `~/.config/mijia-api/auth.json`（上游默认，与 mijiaAPI CLI 共用） | OS keyring：`io.mijiadesktop.client.session.v1` / `active` |
| 格式 | 明文 JSON（`ssecurity`、`serviceToken`、`passToken` 等直接落盘） | JSON，但依赖系统凭据存储加密 |
| 内存 hygiene | 无专门处理 | `Credentials` 不实现 `Debug`、不进日志/前端；`Drop` 用 `zeroize` 清零 |
| 前端可见 | — | 只暴露 `SessionView{logged_in,user_id,region}`，无 token |
| URL 白名单 | 上游控制 | `allowed_auth_url()` 只允许 HTTPS:443 且 host 为 `xiaomi.com` / `mi.com` / `mijia.tech` 及子域 |

**这是本轮最有价值的一条差异**：对方把凭据当"绝不外泄的原子"处理，我们从上游库继承了一份
明文文件。但要注意——本项目与 mijiaAPI CLI 共用凭据是有意设计（README 第 19–25 行），
改成 keyring 要自己接管上游的登录态读写，属于"改凭据链路"的中等工程，**本轮不动**。

### 1.3 token 刷新与地区

- 对方：主 `serviceToken` **不刷新**，401 / 426+`SERVICETOKEN_EXPIRED` / code=3 直接判失效、
  删凭据、前端切回登录页；只有"智能家居助手"的 token 有 `refresh_access()`。
  地区 8 个（`src-tauri/src/auth.rs::validate_region`），但登录页没有地区选择器（默认 `cn`，
  登录后被会话覆盖）。
- 本项目：上游 `mijiaAPI._request()` 默认 `refresh_token=True`，每次请求前 `_refresh_token()`
  用 `passToken` 换新 cookies；失效由 `core/health.py` 归为 `AUTH`、顶部红条提示手动重扫，
  **不自动弹登录窗**。无 region 概念，固定大陆。

## 2. 设备获取：都是轮询，节奏与省请求的方式不同

### 2.1 两边都没有推送（结论一致）

- 对方 `docs/PERFORMANCE.md` 原文："米家 APK 的 MQTT／Android 推送使用宿主订阅链路，
  当前桌面登录尚未验证可用的推送鉴权，因此客户端使用批量补读。"
  `Cargo.toml` 无 mqtt/websocket 依赖。
- 本项目同样无推送：我们的 MQTT 实测可通（端到端 < 1 秒，见 [mijia-mqtt-push.md](mijia-mqtt-push.md)），
  但许可与账号风险决定只作个人自用存档、不进发行包；`core/messages.py`、`main_window.py`
  里的 `poll_events` 都是预留、无消费者。

**所以"对方是不是也轮询"——是，而且它自己也承认是批量补读，不是推送。**

### 2.2 频率对照

| 数据 | 本项目 | mijia-desktop |
| --- | --- | --- |
| 设备清单 / 家庭拓扑 | 5 分钟（`TOPOLOGY_MS`）+ 启动/F5 | 30 秒（`main.ts::scheduleHomeRefresh`） |
| 在线状态 | 15 秒（`ONLINE_MS`，挂在轮询 tick 上） | 随设备列表的 `isOnline` 字段 |
| 属性（可见卡） | 前台 3 秒 / 托盘 15 秒（`POLL_MS` / `POLL_HIDDEN_MS`） | 10 秒（`stateDelay`），每批 64 台 |
| 通用详情 | 跟着同一份 `Store` 快照（600 ms 同步），不单独发请求 | 5 秒；专用 10 秒；窗帘等 2 秒 |
| 能耗 / 历史 | 按需加载 | 5 分钟节流 |
| 摄像头电量 / 监控事件 | — | 5 秒 / 100 ms（积压时 16 ms） |
| 读失败退避 | `6s × 连续失败数`，上限 30 秒 | `2s → 4s → 8s → 16s → 30s` |
| 批量大小 | 300 条属性/请求（实测最优） | 90 条属性/请求（APK 上限），64 台/批 |

### 2.3 省请求的思路不同

- 对方：隐藏区域暂停常规读；2 秒读值缓存（`observed_properties.rs`，`LIFETIME=2s`、
  `LIMIT=4096`、信号限流 3）、120 秒保留、按 `(did,siid,piid)` `HashSet` 去重、
  `revision` 单调合并 + `generation` 作废旧上下文。
- 本项目：只轮询"卡片上真会显示的属性"（`poll_refs()`：controls + metrics + gangs +
  型号级 extra + 耗材订阅），advanced 不参与；300 条一批；上一轮没回来就跳过（`polling` 闸门）；
  写入后 mute 3 秒（避免读到云缓存旧值）。

**判断**：两条路都绕开了频控，但方向相反——对方"降频 + 缓存复用"，我们"高频但只读必要的"。
本项目 3 秒 vs 对方 10 秒，前台响应其实更快；代价是 1200 轮/小时的请求量，
这一点托盘 15 秒降频已经兜住（详见 [../dev/data-polling.md](../dev/data-polling.md)）。

## 3. 卡片 / 详情页：理念一致（品类为主、型号为辅），落点不同

### 3.1 能力表的规模与来源

| | 本项目 | mijia-desktop |
| --- | --- | --- |
| 品类规则 | `core/catalog.py::PROFILES` **26 个**（light/switch/fan/…/water-purifier）+ `GENERIC` 兜底 | `src/device-capability-rules.json` **167 个 category** |
| 型号规则 | `core/adapters/` **4 条**精确 model 特判 | 同上 JSON 仅 **1 条**（`chunmi.i_stove.x1`） |
| 能力来源 | **本地写死**：`SLOTS`（槽位→属性名候选）→ `build_card()` 绑定 `DeviceSpec` | 卡片快捷开关布局**从云端拉**：`getappconfig` 的 `card_control_miotspec_config` v7 + `card_control_config` v13（缓存 `public-home-cards-v1.json`）；能力表本地 JSON，前后端共用 |
| 型号特判原则 | 只在"通用逻辑解释不了"时用；完整 model 精确匹配，**不按品类推广** | 同样以 category 为主，model 作例外/白名单/专用协议 |
| 最终绑定 | `SLOTS[slot]` 候选名在设备 spec 里找，绑定不上且 critical 记 `card.missing` | `capabilities.rs::resolve_device_capabilities()` 必须把配置里的 `prop_key` 绑定到该型号 `DevicePanel` 中唯一 service/property，校验 kind/range/choices/读写权限 |

注意：167 与 26 **不是同一粒度的东西**——对方 167 是"能力规则"条数，我们 26 是"卡片画像"条数，
不能直接比覆盖度。但"布局从云端配置拉"这一条是实质差异：对方能跟随米家 App 的卡片改版自动适配，
我们新品类要手动加 `PROFILES` + `SLOTS` + `STYLES`。

### 3.2 详情页：一个通用页 vs 多个专用壳

- 本项目：统一 `DetailDialog`（`mihome/ui/detail.py`），固定装配顺序
  `_Header → _build_camera() → _build_controls() → _build_metrics() → _build_advanced() → _sync()`。
  控件行按 `card.controls/metrics/gangs` 数据驱动生成；型号规则通过 `CardSpec` 生效
  （`mode_active`、`speed_by_mode`、`batteries` 拆行），**没有按型号写死的专用详情页类**。
  唯一按品类分支是 `_build_camera()`：`is_camera(model, category)` 才建 `CameraView` + `PtzPad`。
- 对方：`DevicePresentationRoute.choose()` → `panelLayout()` 返回
  `switch/light/fan/air-conditioner/air-purifier/outlet/…/generic` 等多种 `PanelLayout`，
  映射到 `device-presenters.ts` 的 `render*Page`；控件按 `resolveDeviceCapabilities()` 拼装，
  另有 `ui-schema.ts::compilePanelDocument()` 从官方 `customizeFuncList` / MIoT 模板兜底。
  专用型号（如 `yeelink.light.wyra01` 灯效、`yeelink.ven_fan.vf3` 吊扇）走独立 Rust 模块。

### 3.3 新设备接入要改什么

- 本项目：属性名落在现有 `SLOTS` 覆盖范围 → **零改动**（`GENERIC` 兜底）；新品类加一条
  `CategoryProfile`；新型号行为特例加一条 `ModelAdapter`（含 `device/note/doc` 强校验 +
  台账 [model-adapters.md](model-adapters.md)）。
- 对方：补 `device-capability-rules.json` 的 category/model 条目 + compatibility 夹具矩阵
  （Rust 测试校验前后端语义一致）；专用页还要加 TS 路由 + `render*Page` + Rust 命令与 `MODEL` 常量。

## 4. 其他工程取舍（顺带记下）

- **凭据安全边界**：对方的 `capabilities.rs` 文件头写明"manifest 只是展示元数据，永远不是写权限"，
  所有写操作再做 `property_write_allowed()` / `action_write_allowed()` 校验。本项目靠
  `CapabilityBook` 与 spec 的 `access` 字段，思路接近。
- **刷新策略的集中度**：对方有独立的 `resource_policy.rs` 管刷新周期、退避、隐藏暂停；
  本项目把常量放 `main_window.py` 顶部 + `core/poll_demand.py` 需求表。对方更内聚，
  我们更贴着 UI 状态走，都属于可维护范围，不构成本轮改动理由。
- **对方独有的功能面**：智能家居助手 OAuth/SSO、云助手、MCP engine、自动更新、桌面 widget、
  多款专用家电页（炸锅/饮水机/冰箱/洗衣机等）。本项目对应的是自动化四层窗口、场景快捷方式、
  桌面挂件、耗材页——覆盖面不同，但都是各自产品取舍，不是"缺了什么"。
- **特定设备的私有协议**：两边都为个别型号写专用模块（对方 `light_modes.rs` 的 `MODEL` 常量，
  我们 `core/adapters/dmaker.py` 的 `speed_by_mode`）。这条思路完全一致。

## 5. 结论与借鉴清单

**本轮无功能改动，不新增待办，也不改变任何既有四档状态。** 值得记的只有三点：

1. **凭据管理**：对方的 keyring + zeroize + 前端不可见，比我们的明文 `auth.json` 稳。
   但要改就得接管 mijiaAPI 上游的登录态，且失去与 CLI 共用的便利——**仅参考，不做**。
2. **卡片布局从云端拉**：对方跟随米家 App 配置，我们本地可控。这是产品取向差异，
   不是技术高低——本地表让我们能按米家 UED 重排信息（架构总览第 41–43 行的起点判断），
   **不借**。
3. **能力表 167 vs 26**：粒度不同，不构成覆盖度差距；本项目"不按品类推广型号行为"的纪律
   与对方一致，已写在 `docs/reference/model-adapters.md`，**保持现状**。

摄像头取流/播放那部分的对比与实测结论仍在 [mijia-desktop-video.md](mijia-desktop-video.md)，
其"整套替换明确排除"的结论不受本文影响。
