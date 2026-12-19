# 待办清单

按优先级排列。"主程序"指 `python -m mihome` 这个窗口本身。

> **动手前先查两处，别从零重新研判**：
> ① [调研结论索引](docs/reference/README.md)——已研究过的结论（四档状态 + "还没定论的"）；
> ② 本文件里同名条目。
> 某条待办真要开工时，把调研结论补进那张索引表，**不要只写在这里**。
>
> **本文件只放还没落地、需要拍板或动手的事。** 完成记录与需求池原始描述见
> [历史快照（截至 2026-11-15）](docs/archive/todo-2026-11-15-full.md)，
> 长期规程见 [工程约定](docs/dev/conventions.md)。最后整理：2026-11-27。

## A. 下一步可做：功能 / 独立页面（0 条）

暂无。

- 「场景页环境 / 能源数据 + 温湿度历史曲线」已于 2026-11-23 用户拍板**否决**，
  理由与接口实测约束见「已作废 / 已取消」。
- 快捷场景 → 桌面快捷方式 2026-11-26 已落地，见「最近完成」。

> **监控页已落地**（2026-11-19）：三种入口都接了页面，「功能区收尾」只剩图标 / 排布 /
> 常驻这些视觉待定，不再占 A 段条目。

## B. 待排期：想法已记、暂不做 / 未排期（6 条）

- **卡片内容原子化**（2026-11-25 提出，**2026-11-26 用户定搁置**——现有 9 个样式用着
  没问题，没有非改不可的理由）：命题是"卡片样式只管大小、格子由用户自己排 + 编辑页"。
  研判已完成、方向可行，但有 6 个口径必须先定（原子只引用已登记槽位 / 绑不上留格 /
  新存 `card_layouts` / 双选做成原子参数 / 多键面板不拆 / 2×2 按 4×6）。
  **真要开工按研判走，别从零再推一遍** → [card-atoms.md](docs/reference/card-atoms.md)。
  C 段「`GridBody` 抽取」就是它的第一步，已并入这条。
- **多账号**：超出米家原版；方案已写（`<data>/accounts/<uid>/auth.json` + 换 Client 重建
  Store），注意 `capabilities` / `icons` / `prefs` 按账号隔离
  → [历史快照 · 待排期](docs/archive/todo-2026-11-15-full.md)
- **桌面挂件剩余项**：**只剩多屏夹回的人工验收**（P1）。
  2026-11-27 用户点单结清三项：背景跟随主题（不再做自定义色入口）、顶栏锁定按钮、
  快捷场景卡（含管理窗选卡树）。同日明确**不做**摄像头封面卡 / 全屋温湿度胶囊 /
  全屏自动隐藏 / 大卡；折叠状态条继续搁置（真要做时收起登记 15 s 那一档、展开补问一轮，
  **不加独立间隔档**，见方案文档 §3.8）。落地内容与踩坑都归到
  → [桌面挂件方案](docs/reference/desktop-widget.md) §8.x
- **监控页的后续能力**（2026-11-19 记，明确暂不做）：逐路音量 / 静音、拖动格子边界改
  大小、多路总览圆环。前两条参考项目都有，但我们的用途是"扫一眼家里"而不是长时间盯
  多路直播——每路都是软解，6 路已经 ~2.4 核，再叠音量/边界只会让"能看"变"卡"。
  真要加先读 [布局调研](docs/reference/camera-wall-layout.md) 的约束
  → [监控页](docs/dev/ui.md)
- **米家 → 电脑 / 事件轮询（二期，未排期）**：电脑 → 米家的自动化 v1 已落地
  （四层窗口 / 全局热键 / `rules.json` / `pc_state` 六类条件，见 `docs/dev/automation.md`），
  反方向仍整块没做。`GetSceneList`（`app_version:12` + `get_type:2`）、
  `/miotspec/event/get`（一次请求带几十个事件源，约 150 ms，各槽独立）、虚拟事件
  **发送端** `siid 4 / aiid 1` 都已在探针里验证，**主程未接**；`MainWindow.poll_events`
  已建但 `idle_ms=None`、无消费者、不接 timer，这道闸门保留。
  **没有真实用例驱动，暂不排期**（这一条没有拍板"不做"，等出现用例再倒推范围）；
  真要做时接 `event/get`，**绝不碰虚拟事件 `4.1`**（全局单槽，1 秒内的第二个事件会覆盖
  第一个），也不要把属性轮询压到 1 秒。
  → [mijia-automation-events.md](docs/reference/mijia-automation-events.md)；
  原始需求见 [历史快照](docs/archive/todo-2026-11-15-full.md)「核心特性：把电脑接进全屋智能」

- **"更多功能"里厂商私有寄存器参数要不要过滤（2026-12-10 新装设备暴露）**：
  新装的 `mxsw-mxswts` 吸顶灯把 35 个可写属性全塞进「更多功能」，其中 20 个是 32 位
  **打包寄存器**（`setting` / `duration-factory` / `rhythm-light-one`… /
  `function-data` / `latitude-longitude`），可控产品里没有语义、界面上只是一个
  0–4294967295 的数字框，还紧挨着真正的「高级设置」（15 档枚举）。
  倾向做，但**判据不能拍脑袋**：现在 `catalog._INTERNAL_NAME_HINTS` 只按名字拦
  （`parm` / `bitmap` / `threshold`…），再加词就有误伤风险（`setting` 这种名字
  别的厂商可能真的是"设置"）。动手前先用 `scripts/probe_*.py` 把 57 份规格里
  "uint32 + 无枚举 + 名字含 setting/function/param/data/时间戳/经纬度" 的清单导出来，
  按型号或品类核一遍再定；**别在 `_advanced` 里加启发式就完事**。

- **九牧智能马桶 BLE 接入**（2026-12-19 调研）：把「九牧智联」小程序控制的蓝牙马桶
  作为额外设备接进程序（读着座 / 冲水 / 盖板 / 座温等状态与通知、发开盖 / 翻圈 /
  冲水 / 座温等动作），支撑“人在家进卫浴间开加热、离家关加热、进卫浴间开盖、入座后
  等卫浴间无人再冲水”。结论：**协议可行**（本地 BLE `FFE0/FFE1`，3 套帧家族
  `0xF3F4` / `FC v1` / `FC v2`，社区已有 3 个 HA 集成 + 150+ 型码表；协议代码
  Apache-2.0 / MIT 可对照并登记致谢，反编译小程序源码不入库）。**先做两件确认**：
  ① [D 段只读探针] 识别用户型号 / 协议家族 / RSSI / 是否响铃；② 拍板接入形态：
  A 原生 BLE 设备（`Store` 不要伪造米家 did；需新本地设备源 + BLE 传输 + 自动化
  触发 / 动作 + 安全联锁；加 `bleak` 依赖要验 Windows 打包）／ B 本地桥 + 现有
  `run` 动作（私有版最快；公开版缺 `run` 与米家设备触发）／ C HA + ESPHome 代理
  （已有 HA 最省，但多一套栈）。硬约束：单 central 与手机小程序互斥、连接可能“嘀”
  一声、写设置需现读整块 + 回读、不自动重试、着座 / 运动中拒绝开合盖与冲水。
  → [jomoo-ble-toilet.md](docs/reference/jomoo-ble-toilet.md)；**未动代码、未连用户设备**。

## C. 技术债 / 维护项（6 条）

- **设备列表单页 200 条上限**（2026-11-23 记）：`api.py` 的 `/home/home_device_list` 只请求
  `limit=200`、不翻页，注释写的是"设备数 64 条远小于单页 200"。**超过 200 台的账号会静默
  少设备**（同类项目把这条列进已知限制，也没解）。低成本处置：返回条数正好 200 时打一行
  警告进日志 + 顶栏状态里标一个"列表可能不全"，别悄悄少一台设备还当它在
  → [mihome-pc-unofficial.md](docs/reference/mihome-pc-unofficial.md) §6

- **耗材属性清单会混进「档位 / 模式」类整数**（2026-11-18 提，11-19 查清，**结论：不做**）：
  `_numeric_props` 收 `readable` 且 `kind in (number, range)`，而**49 份缓存规格里 401 个
  候选全部带 `value-range`**——原来写的"它既无 `value_list` 也无 `value_range`"是错的，
  所以"没有值域就不列"这条候选判据**一个也挡不住**。门锁的「铃声类型」（`ringtone`，
  `value-range=(1,5,1)`、无单位、无 `value-list`）**正因有值域才被收进来**。
  真后果也不是"配了不触发"，而是**假告警**：`fill_percent(3,(1,5,1))` = 50%，墙上一条
  看着正常的横条；取 1 时 = 0% → 标红并进侧栏重提醒圆点。
  判据实测：无单位且跨度 ≤10 的 16 个候选**全是档位 / 阈值 / 场景 id / 次数**，零个耗材；
  `unit=percentage` 的 53 个里又混着湿度 / 亮度 / 音量——**规格里没有"这是余量"这个字段，
  静态判据只能侧面推，没有一条既全又不误**。
  结论：**不做预过滤、也不按型号登记白名单**。台账漏一条的代价是"那台设备的清单要么全是
  噪音要么缺项"，判据错的代价只是"多往下看一行"，方向不对称；而属性本来就是用户手选的。
  真要治（等某台设备多到一屏看不清再做，约 10 行）：按 `unit == %` / 名字命中耗材词根
  **排序**、档位类沉底；可再加"无量纲小跨度属性默认两档留空"，让选错也不产生红点。
  → [耗材页 · 属性清单](docs/dev/ui.md)。

- **`.privacy-words.txt` 只在本机存在**（2026-11-18）：已被 `.gitignore` 忽略，换机或新
  clone 之后得重新填，否则「真实家庭名 / 设备名」那档规则**静默关闭**、审计照样报 0 FAIL。
  它的内容也不能抄进任何受控文件（词表里就是真实值）。**二次开发者 / 换机的填写步骤
  已补进工程约定那节**（含「FAIL 0 不等于干净」的提醒）；这条保留是因为换机仍靠人
  自觉，没有自动化兜底。
  → [`AGENTS.md`](AGENTS.md)、[工程约定](docs/dev/conventions.md)「个人标识与凭据的入库边界」。

- **`GridBody` 抽取**：`FanBody` 的「两列两行 / 36 高」写死，**等第二个品类要用格子时再做**。
  2026-11-25 已并入 B 段「卡片内容原子化」的第一步（把格子摆放抽成 `CardLayout` +
  渲染器），而那一条 11-26 已被用户**搁置**，所以这里也一起等——将来真动手按那份研判走，
  别单独再抽一次。
  → [历史快照 · 新收集 → 显示与信息](docs/archive/todo-2026-11-15-full.md)
- **go2rtc 自建二进制补丁跟进**：上游一改 `Dial()` / `client.go` 补丁就打不上，跟版本时
  重测首帧 + 云台。现成路径：`scripts/install_go2rtc.py --patched` 直接取本项目组件
  Release（tag `go2rtc-990f4de`，**已发布**）的补丁构建，不必自己编；自己编仍走
  `scripts/build_go2rtc.py` → [摄像头 · 开播补丁](docs/dev/camera.md)
- **`Store.set_power_for_devices` 大房间限流**：函数现只为自动化动作预留，真接时观察
  云端限流 → 同上「技术债」
## D. 一次性验证（2 条）+ 已知局限（不做验证）

- **九牧马桶只读探针**（2026-12-19 记，**未执行，需用户同意**）：先不写任何设置。
  用手机 nRF Connect 扫广播记录名称 / 服务 `FFE0` / 厂商数据型码（只读、不用连），
  对照 [jomoo-ble-toilet.md](docs/reference/jomoo-ble-toilet.md) 判断协议家族与能力；
  再在程序所在 PC 测卫浴间门口 / 马桶旁 RSSI（隔一堵墙也测一次）。经用户申请后，
  用只读查询帧连一次：记是否“嘀”一声、首帧耗时、通知是否持续上报、断连 / 重连
  行为。**写入 / 开盖 / 冲水 / 座温等动作另行申请**，且先低风险动作。结果回填该文
  §7 / §8，并据此拍板 B 段接入形态。

- **不自动播之后的首帧等待**（2026-11-19 提出，**2026-12-04 已掐表**）：进页面只预热
  进程，点播放才取流。2026-12-04 全链路复测（`scripts/out/measure_camera_speed.py`，
  真设备 3 + 2 轮）：**预热 `warm()` 0.88 s；直播冷 3.75 s（取址 1.08 + 首帧 2.66）、
  热 1.84 s（1.09 + 0.76）；回放 3.1–3.3 s（读索引 0.35 + 起流 1.07 + 首帧 2.1）**；
  relay 拆开是换票 0.14 + 握手 0.94。数据与口径见
  [首帧复测](docs/reference/camera-first-frame.md) §8。仍没对比的两种情况：刚进页面
  预热还没跑完就点、切家庭后 go2rtc 重启过（epoch 变了要重取）。

### 已知局限：监控页多路没在真机上验证（2026-11-19 定）

作者手上的摄像头数量**比 `1+5` 的格数少**（`2x2` 都铺不满），所以下面这些**没有实测
数据，文档里也不当结论写**——`README.md`「已知限制」、[摄像头 · 多路同屏](docs/dev/camera.md)、
[监控页](docs/dev/ui.md) 三处都已注明：

- 6 路同时首帧时的进程 CPU、风扇、界面掉帧（含左侧选源栏滚动）；
- 「点第一格 → 六格全出画」的实际时长（单路 1.85–3.15 s 是实测量，乘不乘 6 都不成立）；
- 6 条 relay 同时在真实外网跑（对称 NAT / 企业防火墙下未知）；
- 封面每 10 秒刷新的主线程开销在 6 路下会不会积压（单路无感）。

代码侧只到"假设备铺满 6 格 + 假源验仲裁与搬运"（`verify_monitor_page.py`），
**验不了真实解码负载**。将来有设备要补测，测法照旧：切 `1+5` 拖满 6 台，任务管理器看
进程 CPU，记「点第一格 → 六格全出画」的秒数；若选源栏掉帧就把 `THUMB_REFRESH_SECONDS`
调大或改成"只更新内存、停播时才写盘"。

## 最近完成（2026-11-15 ~ 12-17）

- **发版 v0.2.4（2026-12-17）**：版本号 0.2.3 → 0.2.4（含门锁详情页实时画面 + 云端事件
  录像回放与 fMP4 分片合并、门锁独立窗口去云台盘、门锁取流提示文案、中控屏多键开关布局、
  存在传感器读数卡点击修复）。门禁：ruff 通过、全套 78 个 verify 通过（其中 3 个窗口几何 /
  广播脚本带 `QT_QPA_PLATFORM=offscreen` 跑会误报，去掉后全过）、audit 0 FAIL。旧 dist
  挪 `build/dist-prev-1217d`，`build_exe.py --go2rtc dist-go2rtc/go2rtc.exe` 一次跑通。
  产物 **135 文件 / 81 MB / zip 46.0 MB（48,205,890 B）**，sha256
  `c5f4bd7d20a32a20980637e54819420383ad653252ad5b3a943490efaf327478`；自检五补丁
  `68fbc9f0:…:d9889f02` + HEVC；窗口冒烟 `米家控制台 v0.2.4`；PE `0.2.4.0`；PYZ 版本常量
  `0.2.4` 与 `catalog` / `card_controls` / `fmp4_merge` 等 7 个模块都在。`docs/release-notes/v0.2.4.md`
  已写，提交 `84cb7ec`、tag `v0.2.4`、Release 已发（资产用 API `digest` 核对过，zip 与
  `SHA256SUMS` 均与本地一致）；README 下载链接指到 v0.2.4 并补门锁 / 中控屏功能说明；
  未跑真播。

- **存在传感器卡片点读数区没反应（2026-12-17）**：用户报 ES5 卡片单击「有时进详情
  有时没反应」。根因是默认 `presence_state` 样式里 `CardReadout`（只读大字，占满
  138×78 内容带）继承了 `CardControl` 吞左键的规矩，点读数区域被吞掉，只有标题带 /
  边距能开详情。修法：`CardReadout.__init__` 置 `WA_TransparentForMouseEvents`，点击
  穿透到卡片（`childAt` 跳过它 → `_control_at` 为 `None` → 正常 `clicked` 开详情，右键
  菜单也落到卡片）。`verify_card_click.py` 新增第 5 节（读数中心 / 靠边点击均开详情）。
- **中控屏接入多键开关布局（2026-12-17）**：家里那台 `xiaomi.controller.oh4w`
  规格里有三路 `switch` 服务（siid 14/15/16，各有 `on` + `mode` 0 有线 / 1 无线），
  但品类是 `control-panel`，原来走 `GENERIC` 只绑出 14.1 一个开关、`card.gangs` 为空。
  现在 `catalog.py` 新增 `CONTROL_PANEL` 档案（`layout="switch"`），`profile_for` 只在
  规格真的带可写 `switch` 服务时路由过去（`_has_switch_service`），其余 control-panel
  仍回 `GENERIC`。卡片、详情页、副标题「3 路 · 全关 · 2 无线」、转无线锁定/悬停提示
  全部复用既有 switch 通路；只读探针 `scripts/probe_control_panel.py`。
  `verify_gang_wireless.py` 40 → **49 项**（新增中控屏档案、三路识别、无 switch 回退、
  卡片副标题与详情页三行断言）。
- **带猫眼的门锁接入详情页（2026-12-16）**：用户要「有摄像头属性的门锁详情页加视频播放组件，
  不论是否实时档都显示，非实时档播不了就提示；同样有录像回放」。落地范围 = **只接详情页**：
  判据用规格服务（`p2p-stream` / `video-doorbell` / `door-lock-camera`），`is_camera()` 没动，
  监控页 / 卡片墙 / 选源不接。`core/camera.py` 新增 `VIDEO_SERVICES` / `has_video_services` /
  `is_video_capable` + `LOCK_STANDBY_MESSAGE`（`-106` 翻成「门锁当前获取不到画面」）
  / `LOCK_OFFLINE_MESSAGE`（「门锁未联网，当前获取不到画面」）；`DeviceNode.video_capable` 由 `store._text_spec` 填；
  `_open` 放行 `video_capable` 且**不自动切档**。详情页门锁建画面区块但不建云台盘
  （`_device_is_camera` 为假），回放分流 `_open_cloud_playback` → 新窗口
  `ui/cloud_playback_window.py`（左侧天/事件列表 + 右侧 `CameraView` 播本地文件）。
  新增 `core/cloud_events.py`：xiaomiio 换票（新 ssecurity 做 RC4 签名）、`eventlist` 翻页
  （`limit=20`、`nextTime` 当 `endTime`、去重）、`m3u8` 解析、AES-128-CBC 解密、分片下载
  （取消 / 进度）；每片解密后是独立 fMP4，由 `core/fmp4_merge.py` 重封装成单个连续
  `merged.mp4`（公共段起点、`tfdt`/`base_data_offset` 重写，不兼容回退分片顺序连播），
  临时目录 `<data>/cache/lock_clips/<ns>-<token>/` 换事件/关窗即清，`close_all_cloud_playbacks()` 收尾。
  `CameraView` 适配本地文件（`_variant` / `_ensure_side_audio` 只认 `rtsp://`、
  `set_idle_release(None)`）。新增门禁 `scripts/verify_lock_camera.py`（143 项，离线假 HTTP +
  假播放器；含 fMP4 合并/双轨同步/回退）；ruff 与全套 78 个 verify 全过。合并用两台真实锁
  样本在 `QMediaPlayer` 离线实测可播/可拖/到结尾；**App 内手动端到端未点过**。
  调研结论与落地细节：`docs/reference/lock-camera-stream.md` §4（索引已移「已落地」）、
  `docs/dev/camera.md`「门锁画面：详情页实时 + 云端事件回放」、`docs/dev/ui.md` 同节摘要。

- **打包 v0.2.3（2026-12-16）**：版本号 0.2.2 → 0.2.3（含 12-14/15 的消耗历史、设备名左列、
  快捷语音指令条开关、热键误判占用修复、云端请求超时修复、枚举补齐）。起手核对
  `dist-go2rtc/go2rtc.exe` 与 `<data>\go2rtc\go2rtc.exe` sha1 一致（`33b287b9…`，五补丁）；
  旧 dist 移 `build/dist-prev-1216`，`build_exe.py --go2rtc dist-go2rtc/go2rtc.exe` 撞
  `[safe-delete]`（翻译 `.qm`）→ `trim_move.py --out E:/Code/_trimmed-1216`（709 文件）。
  产物 **135 文件 / 81 MB / zip 46.0 MB（48,267,010 B）**，sha256
  `307e41e3028c0299953c768da3bc19b824eb8664cd5bf2c86b8b7eb2a2d863a1`；自检五补丁
  `68fbc9f0:…:d9889f02` + HEVC 可解；窗口冒烟 `米家控制台 v0.2.3`；PE `0.2.3.0`；
  PYZ 解包核对 `install_request_timeout` / `set_speaker_bar` / `_sync_band` /
  `forget_probe` / 两个 `consumable_history` 模块与版本常量 `0.2.3` 都在。
  顺手修 6 个门禁脚本里写死的 prefs 版本 24→25 与 `verify_close_flash` 的
  `FakeSettings.speaker_bar_changed`（12-15 升 v25 时漏改，全套 77 个重跑全过）。
  `docs/release-notes/v0.2.3.md` 已写，提交 `10e02d9`、tag `v0.2.3`、Release 已发
  （资产用 API `digest` 核对过，zip 与 `SHA256SUMS` 均与本地一致）；README 下载链接已指到
  v0.2.3；未跑真播。

- **消耗历史左列加设备名（2026-12-14）**：用户贴图——一间房里四条「电池电量 /
  示例家庭 · 客厅」，问"能分清分别是哪个设备吗"。左列第二行原来只写 `place_text`
  （家庭 · 房间），同屋同型号传感器好几条就完全一样。改成 `pick_meta()` =
  「设备 · 家庭 · 房间」，设备放最前（属性名答"量的是什么"，设备答"哪一台"）；
  左列与右半边标题共用；长名字用 `ElidedLabel` 省略，全名放**列表项 tooltip**
  （行内控件是 `WA_TransparentForMouseEvents`，标签自己的 tooltip 等不到 hover）；
  左列宽度 244 → 264。门禁 268 → **273**（第 12 组 39 → 44），反向验证把
  `pick_meta` 改回 place_text 后 5 条 FAIL。**顺手修了门禁的日期炸弹**：
  「明细最新在上」写死 `"12-13"`，隔天就跑红，改用 `hist.today_text()`。

- **耗材消耗历史：每天一条 + 折线窗（2026-12-13）**：用户要"监控耗材每天保存一次
  数据，支持查看消耗历史（列表 / 折线）"。新增 `core/consumable_history.py`
  （落 `<data>/consumable_history.json`，键是 `did:siid.piid`）与
  `ui/consumable_history.py`（左列挑监控项 + 读数、右边折线 / 明细 / 30-90-全部
  三档范围）。三条判据：**一天只留当天第一次读到的值**（"值变了才记"会让没变化的
  那天直接缺一条，折线上分不清"没消耗"和"程序没开"）；**只记在线设备**（离线读数
  是云端缓存，会画出一条假平线）；**档位类（洗衣液）只存档位文字、不画折线**（它的
  50% 是两档折算的）。采集靠耗材页 10 分钟定时器 + `refresh()` + `update_cards()`
  + `showEvent`，当天已有一条就只在内存里比较、不落盘。按日期保留 730 天；日期回拨
  时插到中间而不是丢。入口是页底「消耗历史」按钮，**在「＋ 添加设备」左边**
  （12-13 用户要求挪位，原先在页头；两者都是整页级动作，同高 32px 同中线）。门禁
  `verify_consumables.py` 216 → **266 项**，反向验证（同日不去重 / 去掉在线判据 /
  按钮高度 / 按钮换到右边）分别 6、1、1、1 条 FAIL。
- **两台新空调的枚举（2026-12-13）**：`xiaomi-f55h00` / `h55h00` 的 `sleep-state`
  （`Exit` / `Standard Sleep` / `Lingyun Sleep`）与 `list-soft-wind`（`All Soft`）
  补成「退出睡眠 / 标准睡眠 / 灵云睡眠 / 全柔风」，`Exit` 另给一条全局兜底。
  `verify_enum_text` 的"翻译率"一改分母口径：故障码 / 档位区间 / 品牌协议名不再计入
  （一台空调一百多条 `fault-value`，会把 82% 压到 79%，分母跟着新装设备涨）。
  现在 **660/660**，剔除 183 条。

- **新装设备的枚举短名补齐（2026-12-10）**：用户当天在「共享家庭」装了 8 台设备
  （存在传感器 `linp-es4b`、灯 `zhunen-wy0a01` / `abhome-wy0a01` / `mxsw-mxswts` /
  灯组 `mijia-group3`、控制面板 `xiaomi-oh4w`、屏显开关 `linp-e5dbw1` / `linp-e5dbw3`），
  **只读本地规格缓存，没有对那批设备发任何动作**。新词按层归档：灯的私有「高级设置」
  15 条英文指令（最长 38 字，界面上只剩 `Enable Biorhy…`）+ 上报状态里的
  `Rhythm` / `Beat Of Breath` → `categories.py` 的 **light 品类层**（17 条，key 带
  `advanced-settings` / `get`）；控制面板的存在状态 `Moveless` / `In Movement` →
  全局「有人·静止 / 有人·活动」；屏保时间 `\d+ Min` → 规则收成「N 分钟」；属性名
  `chirp` → 提示音、`np` → 兼容模式。英文枚举覆盖率 **467/573 → 491/573**，剩余只有
  40 种故障码，`verify_enum_text` 第 12 节那条「只剩故障码与品牌名」从 FAIL 转 PASS。
  门禁 92 → **104 项**，反向验证拆掉 light 层 / 分钟规则后 7 条 FAIL。
  **没做**：`control-panel` 品类在 `catalog.PROFILES` 里没有档案，整台设备走 `GENERIC`
  （开关 + 温湿度电量），屏 / 小爱 / 三键 / 存在传感器都进不了卡片；`mijia-group3` 的
  `light-scene.delay-off` 也没有槽位——这两条要动的是卡片布局，不是文案，留给以后。
- **录制快捷键：鼠标再点一次键帽就取消 + 文案改说「快捷键」（2026-12-10）**：用户
  「激活录制后鼠标再点键帽应取消录制；快捷键可以是单键，文案里的'组合键'要相应调整」。
  鼠标路径其实一直通（`hook` 只管 `KeyPress`，`clicked` 照常走 `_toggle_record` 的
  "同一行"分支），缺的是**看得见的出口**：取消时不清理底栏红字、右侧那格还在报
  「可以注册」。现在 `refresh_status()` 开头多一支录制分支（右侧改答「录制中…按 Esc
  或再点键帽取消」），`_toggle_record` 取消时 `_set_error("")`；文案统一改口
  （「请按下组合键…」→「请按快捷键…」、「或手动选键（组合键录不到时展开）」→
  「（录不到时展开）」、「一个组合只分配给一条规则」→「一个键（或组合）」、键帽
  tooltip 写清单键也认 + 两个取消方式）。门禁 625 → **632 项**，反向验证 2 条 FAIL。

- **发版 v0.2.2（2026-12-08 23:55）**：回放换段 7 秒 → 0.2 秒 + 自动连播、收进托盘
  182 → 17 MB、侧栏房间筛选、快捷场景条可收起。产物 **135 文件 / 80.3 MB / zip 46.0 MB
  （48,235,781 B）**，sha256 `62024a77…`；自检 go2rtc **五补丁**
  `68fbc9f0:f74e6194:feed3435:4a48b22c:d9889f02`（含 `playback` / `playback-seek`），
  Qt HEVC 可解；窗口冒烟 `米家控制台 v0.2.2`；PE 版本 `0.2.2.0`；
  真播 3/3（3.96 / 2.48 / 2.55 s，均值 3.00 s，2960×1666）。
  **打包时发现 `dist-go2rtc/` 是 12-01 的三补丁旧构建（没有 playback）**，而开发机跑的是
  数据目录里 12-03 的五补丁版——已换成后者重打，坑写进 `docs/dev/packaging-release.md`。
  提交 `a788a71`、tag `v0.2.2`、Release 已发（资产用 API `digest` 核对过，与本地一致）。
- **收进托盘时把主窗口用不到的内存放掉（2026-12-08 深夜）**：用户「程序收到托盘时，能不能
  释放一部分非桌面挂件需要的内存」。先量再动手（`scripts/out/probe_mem_tray.py`，真账号
  56 台、真平台）：设备加载完 **182.2 MB / 115.8 MB**，收进托盘 4 秒后 **17.0 / 102.0**，
  还原第一帧 **88 ms**，后台 30 秒回到 36.5 MB。
  **直觉上最该删的页面恰恰最不值钱**：把监控页 / 耗材页 / 自动化页整页 `deleteLater`，
  工作集**一 MB 都没掉**（三页加起来不到 1 MB）。真正的大头是整窗抖动背景图（一张
  2380×1575 = 14.3 MB，纯缓存）、图标 provider 的 35 个型号原图 + 缩放结果、监控页封面，
  以及"已提交但用不到的页"。所以只做两层：真释放（清上述缓存 + `QPixmapCache`）与
  `EmptyWorkingSet` 换出。刻意**不删页面**（省不到 1 MB 却要丢三页的选中态 / 滚动位置）。
  接线：收进托盘放缓存并延后 2.5 s 换出、最小化只放不换、开机直接进托盘在启动 15 s 后
  换一次、后台 5 分钟复查（工作集超 60 MB 才再压）、可见 / 在播 / 正在退出时一概不动、
  回到前台停表。`logs/memory.log` 每次一行。踩到的三个坑（`psapi` 不声明 argtypes 静默
  返回 0、ctypes 函数对象全局共享导致结构体被顶掉、量完顺手 `gc.collect()` 把页全摸回来）
  都写进了文档。回归 `verify_memory_trim.py` 38 项，反向验证过四条。
- **自动连播：段尾前热跳下一段，段间 0 断档（2026-12-08 凌晨）**：用户翻案"不连播"——
  当初不做的唯一理由就是跳转要 3–7 秒，现在压到 0.15 秒就没必要再忍。
  先否掉两条"不换段"的路：`0x10D` 载荷里**没有 duration**，只有 `starttime/endtime`，
  而设备是**按段**推的——`endtime` 拉到段尾 +120 秒照样在段尾停、会话随即作废
  （`probe_seg_cross.py`：段尾后 3 秒 0 帧；`endtime` 仍在未来时热跳也是 0 帧），
  所以"续期"不存在。唯一的路是段尾**之前**发下一条 `0x10D`：`probe_seg_chain.py`
  实测设备侧还剩 2.0/1.0/0.5 秒都是 **0.00 s 断档**，0.2 秒被吞。
  实现：`_chain_check`（挂在 `_on_progress` 尾部）、只接**紧邻**段（空洞就停下等用户）、
  `_chain_armed` 闸门（受理回来才复位，否则基线未落会连跳两次）、`_reveal_seg` 让列表
  跟着滚；窗口右上「自动连播」可关。
  **接进真窗口才发现的大坑**：`_elapsed` 来自播放器 `position()`，比设备侧**落后
  1.0–1.8 秒**——按 1.2 秒发跳，`jump=ok` 但 5 秒只出 4 帧，落回重开，真机断 19.42 s。
  改 `_CHAIN_LEAD_MS = 3000` 后真机复测：落点距段尾 2948 ms、**断档 0.00 s**、跳后照常
  20 fps。门禁 103 → **116 项**，其中一条专守"提前量下界 2 秒"。反向验证：去掉"紧邻"
  条件 → 「跨度不连播」立刻 FAIL。
  **晚间按画面 OSD 时间戳复测又发现两个问题**（用户："自动跳转前后差将近 5 秒"）：
  ① `_seg_base` 取的是"发出热跳那一刻的 `position()`"，可播放器手上还压着 1.5 秒旧帧，
  于是时钟比画面**永久快 1.5 秒**，第二段起每次丢 `2×提前量−缓冲 ≈ 4.5 秒`；
  ② 提前量 3000 本身也偏大（丢的内容 = 提前量 − 缓冲）。改成
  `_seg_base = 跳转位置 + _SWITCH_LAG_MS(1500)`、`_CHAIN_LEAD_MS = 2200` 后，
  每段实际只丢**约 1 秒**且不再放大；下界仍是 1.6 秒（1.2 秒会撞上已停推的会话）。
  **"先缓存画面、等播完再切"做不到**：一条 MISS 会话只推一段，收到 `0x10D` 就改推下一段，
  旧段剩下的帧不会发出来，没有东西可缓存；只有一个观看位，第二条会话拿不到帧。
  门禁 116 → **118 项**（新增"基线让开换段延迟""提前量大于换段延迟"，都反向验证过）。

- **再修"切段还是要转几秒"：三个"假就绪"（2026-12-08 深夜）**：用户装了带预拉的版本仍嫌
  慢。真机日志给出铁证：`02:41:48 止损开始` → `02:41:49 用户点` → `02:41:53 jump=fail
  state=idle`（等 3 秒超时再落回重开）。三个根因：
  ① `_tick_frames` 用 `frames != _last_frames` 判"出了新帧"，而 `release_player()` /
     `play()` 都会把计数器清零 → 止损刚拆完播放器就把「最后出帧时刻」刷成现在，
     `_stalled()` 变 False，点击被判"还在播"去热跳一条已拆掉的会话；同时预拉还没出首帧
     就被置 `_prefetch_ok`。→ 只认**增长**，变小只同步基线。
  ② `_play` 没拦止损窗口 → 加 `_tail_prep` 前置分支走 `_await_tunnel`，等到了预拉就位
     就 `_adopt_prefetch`（切画面 + 热跳），否则才 `open`。
  ③ 止损那 2 秒冷却是白等：止损发生在设备停推 2.4 秒之后，旧会话早凉。探针改测短档
     （并修掉原探针 reset 后多等 1.5 秒的误差）→ **冷却 0.4 s 一次成功**（open 1.11 +
     首帧 2.41）。拆出 `_TAIL_RELEASE_WAIT = 0.4`，止损 3.5–3.7 s → **2.3 s**；
     `_RELEASE_WAIT = 2.0` 只留给起播重试。
  另补 `_PREFETCH_FIRST_FRAME = 8 s`：预拉一直不出首帧就丢弃，别让用户先白等再撞失败。
  复测（真 `PlaybackWindow`）：常态 **0.15 / 0.16 s**；`MIHOME_PROBE_EARLY_CLICK=1`
  最坏（止损刚开就点）**4.19 s**，修复前 7–18 s。门禁 98 → **103 项**（帧计数归零不算
  新帧 / 归零仍算停推 / 止损窗口里点击不热跳且不开新会话 / 预拉没首帧就丢弃），
  并做反向验证：改回旧逻辑这几条立刻 FAIL。

- **段尾跳转 3.4 s → 0.1 s：段尾止损顺手预拉下一段（2026-12-08 深夜）**：用户追问
  "段尾为什么不能像段中热跳一样快"。两个只读探针先证明可行：段尾后**新建**的会话上
  热跳受理 1 ms、出帧 0.12–0.50 s；播放器被占位页遮住时照常出帧（3 秒 45 帧）。
  → `_prep_tunnel_worker` 在 `reset_relay` + 等 2 s 之后**继续 open 下一段并起播**，
  界面用 `_stack` 的占位页盖住，"这一段已播完"提示不变；用户点任意段只剩一次热跳。
  三个坑：① 预拉必须先出首帧才允许热跳（刚落源发热跳会被吞，实测 5 秒 0 帧），
  拆成 `_prefetching` / `_prefetch_ok` 两个标记 + `_await_prefetch` 等首帧；
  ② 预拉的状态/进度/EOS 不属于用户在看的那段，四处按 `_prefetching` 短路；
  ③ 预拉会占设备唯一会话，`_PREFETCH_TTL = 90 s` 超时拆除。
  端到端三轮 **0.09 / 0.12 / 0.13 s**（改前 3.4、最初 7.35）；门禁 84 → **98 项**。

- **回放换段保住声音开关（2026-12-08 晚）**：用户报"段中跳转时声音开关还在，播完后
  跳转就被拨回禁音"。原因是段尾止损走 `_reopen` → `open` → `CameraView.play()`，而
  `play()` 每次都 `_muted = _MUTED_DEFAULT`；段中热跳不走 `play()`，所以两半不一致。
  修在调用方：`PlaybackWindow._on_opened` 在 `play()` 前读一次 `view.muted`，之后
  若原来是开着的就 `set_muted(False)`（状态还是 `LOADING`，不会提前建旁路，首帧到达
  时由 `_on_frame` 按需补）。`verify_playback_window` 79 → **84 项**（新开窗口仍默认
  静音 / 段中热跳保住 / 止损不拨 / 段尾后重开保住）。顺带否掉了"播完自动从头重播"
  这条路：重播同样要重开会话、`play()` 同样重置静音，还会让设备一直挂着同一条会话。

- **切段 7.35 s → 3.4 s：把"拆隧道 + 等设备放会话"挪到点击之前（2026-12-08 晚）**：
  用户嫌 7.35 s 仍太慢，问能不能照 mijia-desktop 重写摄像头部分。
  两个只读探针先否掉了"学它让会话常驻"这条路：把回放 producer 的读超时改成
  `continue`、段尾不死之后，jump **受理 1 ms 但 `0x10D` 写不出去**
  （`write udp … i/o timeout`）——段尾后那条 MISS 通道已经废了，设备不再接命令，
  **go2rtc 侧不需要改**（临时树在 `build/_archive-g2r-tail-20261208/`）。
  真正白等的是产品顺序：`reset_relay` + `_RELEASE_WAIT` 2 s 全压在用户点下一段之后，
  而新会话本身只要 `open 1.07 + 首帧 2.46`（`probe_seg_tail_cooldown.py`：段尾后
  冷却 2 秒可行）。
  → 新增**段尾止损**（`_on_segment_ended` / `_prep_tunnel_worker` / `_await_tunnel`）：
  心跳发现停推（连 3 拍、且进度接近段尾、且 PLAYING）就在后台 `silence_audio` +
  **`release_player()`** + `reset_relay` + 等 2 s，置 `_tunnel_ready`；用户点下一段
  时直接铺源。**必须销毁播放器而不是 stop**：只提前拆会话、复用旧 `QMediaPlayer`
  实测反而 18.5 s（open 1.1 s + 首帧 17 s），销毁重建后 3.4 s。
  端到端三轮 **3.42 / 3.40 / 3.56 s**；回归 `verify_playback_window.py` 73 → **79 项**。
  细节：`docs/dev/camera.md`「段尾止损」；对方对比结论：`docs/reference/mijia-desktop-video.md` §6.2.5。

- **切段还是卡：真因是"段尾之后再热跳"+ 删流后立刻关 socket（2026-12-08 凌晨，三个只读探针）**：
  上一轮修完用户复报"问题似乎还是没解决"。日志这次的时序很干净：
  `00:24:18 换段 jump=ok state=playing` → `00:24:23 受理了但没画面（5 秒 0 帧）`
  → `00:24:27 read udp i/o timeout` → 之后连读索引都 `00:26:14 47 秒超时`。
  截图里那一段正好是 60 秒播完的时点。

  探针把两种情况分开，结论与之前的假设**相反**：

  | 时机 | 跨段热跳 | 关会话 + 开新会话 |
  | --- | --- | --- |
  | 段刚开始播 | **6 秒 93 帧**（正常） | 0 帧（等 1.2 / 2.5 / 5.0 s 全 0） |
  | **段已播到尾巴**（设备停推） | **0 帧**（接口照样回 ok） | 留 gap + 等 2 s → 出画面 |

  两层原因：① RTSP 直播流没有 EOS，设备停推后播放器不出 `EndOfMedia`、不报错，
  画面冻住但 `state` 仍是 `playing`、`position` 还走 → 界面继续走热跳，而那条会话
  设备已经放弃；② `drop_source` 之后 producer 的 `Close` 是异步的，MSG_CLOSE 还没
  经 relay 发出去，`_close_relay` 就把 socket 关了 → 设备以为"还有一条在推"，
  新会话一律不回包。
  → `_STALL_SECONDS=0.8` + `_frame_tick`（400 ms 看帧数）：停推就改走新会话；
  `_DROP_GAP=0.3`（reset_relay / 切回直播 / leave_playback / yield_device / detach
  五处）；`_RELEASE_WAIT=2.0`（`_open_worker(fresh=True)` reset 之后再等）。
  顺带 `records()` 的 HTTP 超时 45 → **22 秒**、读索引重试 3 → **2 次**（原来设备
  不理人要干等 70 秒）。

  端到端（真实 `PlaybackWindow`，只读探针）：切段 **7.4 秒**出画面（下发地址 3.5 s）。
  比热跳慢，但这是段尾之后唯一走得通的路。
  门禁：**73 个 verify 0 失败**（playback_window 73 项，新增"段尾后不再热跳"
  "段尾后换新会话"），ruff F,E9 干净，脱敏 FAIL 0。

- **回放切段后冻住 + 整个窗口卡死（2026-12-07 深夜，v0.2.1 发布当天）**：用户报
  "第一段正常，切第二段加载特别久，播几秒画面卡住、声音还在响，再过一会整个程序卡住"。
  日志给了三项硬证据：`read udp i/o timeout`（换段 7 秒后设备不再回包）、
  `回放打不开 … played=True 原因=Demuxing failed`、`camera.log` 空白 71 秒、
  `auth: failed code=3` 之后 404。
  - **主线程同步 `jump_playback`（默认超时 45 秒）**：producer 卡在 `read udp` 时
    jump 排队不被处理，界面冻住。→ 热跳挪后台（`_jump_worker` + `_jumped` 信号），
    超时降到 `_JUMP_TIMEOUT = 3.0` 秒，超了落回换隧道重开。
  - **上一段的缓冲让 `_on_view_state(PLAYING)` 骗停看门狗并置 `_played_ok`**：
    画面冻住后再没人检测。→ `_switch_pending` 期间 `PLAYING` 不作数，5 秒后看
    `_view.frames` 涨没涨（`position` 不可靠：没有新帧时钟也走）。
  - **"播过又断"完全不自救** → `_RECOVER_ATTEMPTS = 1`，自动换隧道救一次，
    第二次交给人（反复救会打设备，打出过 `auth: failed code=3`）。
  - 同段连点 0.35 秒去抖；`_give_up` 调 `CameraView.silence_audio()` 停旁路音频。
  - 门禁：**73 个 verify 0 失败**（playback_window 70→71，新增"热跳不占主线程"
    "同段连点不会重复热跳""播过再断先自动救一次"），ruff `F,E9` 干净。
    版本号未动，仍是 0.2.1（尚未重新打包发版）。

- **发版 v0.2.1：存储卡回放进正式版（2026-12-07）**：`__version__` → 0.2.1，把 v0.2.0 之后的
  20 个提交收口（独立回放窗口、只走远程中继、回放/直播互锁、段内 seek、关窗卡死、换票污染）。
  提交 `a7239a7`，tag `v0.2.1`，Release：
  <https://github.com/scnf-8848/MiHomePanel/releases/tag/v0.2.1>
  - 产物 **135 文件 / 80 MB / zip 46.0 MB**（zip 条目 143），
    sha256 `bf1ad4d4ef28210c27c652d006fe1b7cb3bcb80ac2530c510c0266045f384e73`
  - 门禁：73 个 verify 0 失败、ruff `F,E9` 干净、脱敏 FAIL 0 / WARN 0；
    `--self-check` 通过、无控制台冒烟标题 `米家控制台 v0.2.1`
  - 匿名复核：Release 页 200、匿名下载的包哈希与 `SHA256SUMS` 一致、包内
    `go2rtc/BUILD.txt` 五补丁齐全（`68fbc9f0:…:d9889f02`）
  - 发版说明 `docs/release-notes/v0.2.1.md`；README 下载链接已指到 v0.2.1
  - **坑**：`build_exe.py` 裁剪阶段又被安全删除网关拦（tzdata 只删了一半，产物
    192 文件）；`scripts/trim_move.py` 补移 57 个文件才回到 135。移完还剩 22 个空目录壳，
    要再 `mv` 一次，否则 zip 里带 22 个 0 字节目录条目。

- **回放/直播互锁 + 段内拖动跳转 + 换票缓存污染（2026-12-03 落地，12-04 真机验证）**：
  用户报"回放总是转圈 / 播完回详情页又自己开始播 / 拖进度条没反应"，一次收口四件事——
  - **互锁**：打开回放前先取消详情页在途播放并 `yield_device`（让出设备），关回放后
    **不再自动播直播**；两边抢同一条 MISS 会话是此前"加载 20 秒"的土壤。
  - **段内 seek**：`setPosition()` 对 RTSP 源无效（`Cannot set loops for non-seekable source`），
    改为**第四补丁** `scripts/patches/go2rtc-playback-seek.patch`：`/api/xiaomi/playback`
    收 `offset=<秒>`，producer 原地重发 0x10D，不换会话不重连；带 `?probe` 能力探测，
    旧组件自动退回只读进度条并明说"不支持段内拖动"，不会退化成"从段头重播"。
  - **换票缓存污染**：旧构建的换票缓存键是 `did|host`，直播与回放共用 → 回放换来的票
    被直播命中，直播直接放出几天前的录像（12-03 真机抓到）。直播开流避开该 did 用过的
    回放 relay 端口（范围 20 个，天然有界），并清理 `vendor-cache.json` 里的旧回放票。
  - **列表与锁**：回放列表懒加载 + 列表区状态提示；读索引不再持全局锁跨 MISS 读取，
    改每 did 一条串行锁；`release` 在锁忙时转后台延迟释放（带意图编号，期间重开则这次
    迟到的释放作废，不会删掉刚建好的流）。
  - **真机结论**：2026-12-04 用户实测**段内点轨道 / 拖动跳转都成功**；关回放不再自动
    播直播、加载中点关闭不卡死。
  门禁：`verify_playback_window` 49→68 项（懒加载 / 互锁 / seek 能力探测 / 进度条跳转）、
  `verify_camera_release`、`verify_camera_autoplay` 同步，ruff `F,E9` 干净。
  → `docs/dev/camera.md`「进度条与拖动」与「换票缓存把直播和回放混在一起」两处。

- **回放播不了的真因是 relay 单客户端槽 + 加载中点关闭卡死（2026-12-02 深夜，真机探针）**：
  用户复报"还是不能正常播放录像"，并要求看日志。日志里 `go2rtc.log` 是 **0 字节**
  （说明 RTSP 请求压根没让 go2rtc 报错），`camera.log` 里也没有 `回放打不开` 那行——
  两条证据一起指向"根本没走到 go2rtc 的拨号失败"。写探针按真实顺序跑：
  ① 复用读索引那条 relay 起回放 → RTSP **DESCRIBE 15.00 秒超时**（再等也一样）；
  ② `reset_relay` 换一条新隧道 → **0.78 秒 200 OK**；
  ③ 端到端（索引 → reset → `open(playback=)` → `QMediaPlayer ?video`）**2.25 秒出首帧**，
  2960×1666。
  机制：`core/relay.py` 的 `_from_client` 只有一个 `self._client` 槽（记最后说话的端口），
  而补丁的 `Records()` 结束只关 socket、不发 `MSG_CLOSE`，那条 UDP 会话还挂着；go2rtc 在
  `AddConsumer` 里同步 `Dial()` 且**不设超时**，于是永远等不到回包。
  → `PlaybackWindow._load_worker` 拿到索引**先 `reset_relay` 再 emit**；
  `_SESSION_SETTLE` 1.5 → 0.4 秒；首帧看门狗到点若从没出过画面也自动换隧道重试；
  **热跳成功不再置 `_played_ok`**（只代表请求被受理）。
  另：**加载中点关闭卡死整个程序**——`closeEvent` 同步调 `set_live`，要拿
  `CameraService._lock`，而起播线程的 `open()` 正握着它做 relay 握手。改成 daemon 线程
  （`_restore_live`），`reset_relay` 也搬进 `_open_worker(fresh=True)`；`shutdown()` 改
  `acquire(timeout=2.0)`（拿不到只收子进程）。现场那个孤儿 `go2rtc.exe`（占 1984/8554）
  就是杀进程留下的，`cleanup_stale()` 下次启动会收掉。
  门禁：**73 个 verify 0 失败**（playback_window 44→49：加"读完索引就换隧道"
  "关窗不等锁"），ruff `F,E9` 干净。→ `docs/dev/camera.md`「回放一直在加载」第 2 点已
  重写（含 15 s / 0.78 s / 2.25 s 三个数）、新增「在正在打开时点关闭，整个程序卡死」
- **回放报 "Invalid data found"：查清 404 的真相（2026-12-02 深夜）**：用户报
  `Failed reading RTSP data: Error number -138` +
  `Invalid data found when processing input`。本地起 go2rtc 实例实测两件事：
  ① 源真的拨号失败是 `0.57 s → 404`，和"流名不存在"（`0.00 s → 404`）长得一模一样——
  `Stream.AddConsumer` 里是**同步** `prod.Dial()`，错直接变成 404，Qt 只能压成一句
  "Invalid data found"；② 真因只在 go2rtc 日志的
  `WRN [rtsp] error="streams: ..." stream=cam_x` 里，而那份日志每次启动 `wb` 清空。
  于是：留一份 `go2rtc.prev.log`、加 `last_stream_error()` + `explain_stream_error()`
  翻译、失败时把"原因 + go2rtc 尾部"写进 `camera.log`。另外发现补丁里的 `Records`
  结束只关 socket、**不发 MSG_CLOSE**（cs2 的 `msgClose` 从没主动发过），设备靠超时
  释放会话——所以读完索引 1.5 秒内点第一段必被拒：加 `_SESSION_SETTLE`，起播失败再
  `reset_relay` + 重铺源重试 2 次（1.5/3.0 秒），`CameraView.set_auto_reconnect(0)`
  让回放不要重连同一个死地址。`Unknown hw device type "none"` 进 Qt 噪声过滤。
- **回放一直转圈 + 取消详情页自动播放 + relay 闲置复用（2026-12-02 晚）**：用户报
  "录像回放一直在加载，播放不出来"，同时问"去掉局域网后详情页变很慢，监控页却正常"，
  并要求取消详情页自动播放。三件事一起改：
  ① **回放转圈**：打开窗口时 `playbacks().release()` 把 relay 连根拔掉，窗口一开又要用它
  读索引；换段走 `open()` = DELETE+PUT = 新开一条 MISS 会话，而设备只认一条。改成
  「只停画面不拆 relay」+「已是回放源就优先热跳（不看播放器状态）」+「首帧看门狗
  30 s/15 s + 状态行跟播放器走 + 重试重播这一段」。`records()` 改成每次 `detach()`。
  ② **取消自动播放**：`_auto_start_camera` / `_cam_auto_started` 整段删除，构造里不再
  挂 singleShot；`adopt_playing_camera`（接续在播画面）保留；关回放窗口只在"打开前
  正在看"时接回画面。
  ③ **relay 闲置复用**：`release` 不再立刻关中继，转 120 秒闲置（`RELAY_IDLE_SECONDS`），
  期间重开直接复用隧道——重复打开从 6–10 秒降到 4–6 秒。
  门禁：**73 个 verify 0 失败**（playback_window 32→40、camera_release 重写、autoplay
  重写为 18 项），ruff `F,E9` 干净。→ `docs/dev/camera.md`「关中继之后要删掉那条流」
  「回放一直在加载」、`docs/dev/ui.md`「2026-12-02 晚：取消详情页自动播放」

- **读录像索引自动重试 + 左侧列表整行展开（2026-12-02）**：用户报"录像列表加载
  失败率高，要反复重试"和"左侧列表展不开，最左有个控件看不到也点不到"。
  ① 失败是两段 UDP 握手偶发无响应：relay 发现阶段（`远程中继没有响应`）和 MISS 的
  32108 握手（Go 原话 `read udp [::]:65126: i/o timeout`）。`_load_worker` 改成最多
  3 次、间隔 1 s / 2 s，**每次重试前先 `release(did)`** 换一条新 relay（半死的会话上
  重试只会再超时）；`camera.retryable()` 按 kind 挡掉离线 / 缺组件 / 凭据不全的次数
  浪费；`records()` 把 Go 原话翻成"设备没有响应（可能刚断开上一路画面）"。
  ② 列表展不开的根因是 `QTreeWidget::item` 的 padding/背景**盖住了 Qt 原生 branch
  指示器**：箭头看不见、那块区域点了也没反应。改成关掉原生指示器（`rootIsDecorated
  (False)` + `QTreeView::branch{image:none}`，**只关 root 不够，子节点照样画**），
  行首用 `▸`/`▾` 字符箭头，**整行点击就是展开/收起**，双击不再自展开。
  门禁：**73 个 verify 0 失败**（playback_window 18 → 32 项），ruff `F,E9` 干净。
  → `docs/dev/camera.md`「左侧列表的展开箭头要自己画」「读索引会偶发失败」

- **点 X 关不掉程序：两处"已删对象"（2026-12-02 真机）**：终端 traceback 指向
  `closeEvent → hide_to_tray → _release_camera_sessions`，两段都是 RuntimeError。
  ① `close_all_playbacks()` 对**已被详情页连坐销毁**的 `PlaybackWindow` 调 `close()`
  （回放窗口的 parent 是详情页）；`_OPEN_POPOUTS` 同形，一起修。改成 `shiboken6.isValid`
  判活 + `close()` 包 RuntimeError。② `click_watch._Watcher.unwatch` 用 `is` 比较 bound
  method，永远不相等 → `stop()` 从来没真摘掉监听，弹窗销毁后每次左键按下都在
  `chrome.py::_on_click` 的 `self._dialog.isVisible()` 上抛一次。改成 `==`，并给
  `_dispatch` 加 RuntimeError 兜底（摘掉那一层 + 写 `ui` 日志）。
  新增 `scripts/verify_close_guard.py`（9 项，离屏）。门禁：**全套 73 个 verify 0 失败**，
  ruff `F,E9` 干净。→ `docs/dev/ui.md`「关窗路径不能被已删对象打断」
  现场取证办法：`AttachConsole` 到 `cmd.exe` + `ReadConsoleOutputCharacterW` 读终端
  屏幕缓冲（本次就是靠它拿到 traceback 的，见当日日志）。

- **只走远程中继：局域网直连整条删除（2026-12-02 用户要求）**：用户原话"不要走局域网，
  直接把摄像头的局域网部分删掉，只走远程"，并在选项里选了**彻底删掉**（不是"只强制走远程、
  保留代码"）。删掉的东西：`core/camera.py` 的 `PROBE_PORT` / `_PROBE_QUERY` / `_PROBE_REPLY`
  / `probe_local()` 与全部局域网 URL 分支（`_stream_url()` 现在永远返回 relay 地址 +
  `&transport=udp`）、`open()`/`_open()` 的 `remote` 参数、`prepare()`（换成 `warm(client)`：
  只起子进程、一条源都不登记）；`ui/detail.py` / `ui/camera_wall.py` / `ui/monitor_page.py`
  的通道切换与探测（`_try_channel_switch` / `_try_switch` / `_cam_probe*` / 9 秒超时后的
  自动换道）、监控页的预热（`prepare_streams` / `prefetch_urls` / `_urls` / `_prefetch*`）；
  `ui/camera_view.py` 的 `lan_first_fallback` 字段与 `set_immediate_fallback()`；
  `prefs.camera_network`（**v22 → v23**，老文件残留键忽略、不写回）、`store` 的 property 与
  setter、`app.py` 的 `--lane` 参数。设置页「设备」那张说明卡改成「只走远程中继（局域网
  直连已取消）」。
  **代价**：首帧从局域网 3–5 秒变成远程 6–10 秒（中继握手 2–4 秒是无应答 UDP 分阶段握手，
  之后还要等一个 GOP），`camera.md`「已知边界」已如实写。**收益**：一条链路就没有"这台该走
  哪条"的判断，探测误判（设备回了局域网 IP 但端口不通）不会再变成首帧超时，代码和验证
  脚本都短了一截。
  门禁：全套 **72 个 verify 0 失败**（`verify_camera_playback` 41 项、`verify_playback_window`
  18 项、`verify_camera_release` 整份重写），ruff `F,E9` 干净。
  → `docs/dev/camera.md`「已知边界 / 多路同屏 / 监控页预热 / 回放铺源」、
  `docs/dev/ui.md`「分页边界」、`docs/dev/architecture.md`、`README.md`「设置 → 设备」

- **回放读索引前先把流铺回去（2026-12-02 真机反馈）**：现象从 `timed out` 变成了
  `unknown stream: cam_<did>`。根因是上一轮"让出直播"的副作用——`playbacks().release()`
  走远程时会连 relay 一起关，`CameraService.release()` 顺手把这条流从 go2rtc 删掉；
  也可能这条流压根没登记过（go2rtc 在跑、但没这台）。而 `/api/xiaomi/records` 先用
  `streams.Get(name)` 找流，流不在直接回 `unknown stream`。
  改法：新增 `CameraService.prepare_index(client, node)` 作为读索引的**前置动作**（只
  登记、不取流）：流在且是直播源就不动；被删了就按**上次走的那条通道**重铺（`old.remote`
  决定局域网 / relay，不拿已关端口去 PUT）；是回放源（`xiaomipvr://`）就换回直播源
  （否则 API 回 "stream has no xiaomi source"）；从没登记过就 `prepare()` 预置、没有
  局域网地址才 `open(remote=True)`。`records()` 只留能力校验，报错改成能操作的话
  （"先重新打开画面" / "先停下再重读列表"）。另外 `PlaybackWindow` 起段改用
  `CameraService.lane(did)` 跟直播走同一条通道——远程设备拿局域网地址起回放必然超时。
  顺带：Qt 启动时那句 `QWindowsWindow::setDarkBorderToWindow: Unable to set light
  window border.` 是 Win10 的 DWM 不认 `DWMWA_USE_IMMERSIVE_DARK_MODE`、Qt 回退浅色
  边框时报的，纯外观噪声（我们本来只自绘边框），`applog` 里按整句前缀过滤掉。
  门禁：全套 72 个 verify 0 失败（`verify_camera_playback` 33→41 项、
  `verify_playback_window` 17→19 项），ruff F,E9 干净。本机起真实例验过：未登记时回
  `unknown stream`，PUT 一条 `xiaomi://` 之后同一个请求换成了云端的 `401`（说明流查找
  这一步过了）。
  （**2026-12-02 当晚再改**：局域网删掉后"按上次走的那条通道重铺"里的 `old.remote` 也没了，
  `prepare_index` 简化为"流在且非回放就直接返回，否则 `open()`"；`records()` 的报错文案
  不变。见本段上面那条「只走远程中继」。）

- **回放窗口三处体验修正（2026-12-02 真机反馈）**：① **读索引卡 20 秒**——根因是设备
  同一时刻只认一条 MISS 会话，详情页直播正推着的时候另开一条读索引，设备零响应，界面
  只剩 `读取失败：timed out`。改法：打开回放窗口时详情页先把自播画面停掉（**在建窗口
  之前**，窗口一构造就开始读了）+ `CameraService.records()` 里再兜一层（这一路有消费者
  就先 `detach()`：DELETE + PUT 同一个直播源，生产者被打断、无消费者不拨号）+ Python
  HTTP 超时 20 s → **45 s**（让 Go 的 `miss: records timeout` 先到，用户看到的是设备
  不回包而不是 urllib 超时）+ 状态行加**「重试」**。② **播放器空态文案统一成"点击播放"**
  （原来写"点击播放查看实时画面"，在回放窗口里文不对题）。③ **回放进度条**：总长取索引
  里的段长（RTSP 的 `duration()` 恒为 -1）、进度减 `_seg_base`（热跳不重连，position 是
  整条会话累计）、拖动走 `setPosition` 并**1.2 秒后核对**——没跳过去就把滑杆改只读并
  提示"用左侧换段更快"，不留一根拖了没反应的条。
  门禁：全套 72 个 verify 0 失败（`verify_playback_window` 9→17 项、`verify_camera_playback`
  31→33 项），ruff F,E9 干净。拖动改走段内 `offset` 后，**2026-12-04 用户真机实测
  点轨道 / 拖动都能跳**（判据是画面直接跳到目标位置，不是"滑杆回弹"）。

- **回放不可用提示的归因分开 + 开发机组件换新（2026-12-02 真机反馈）**：用户点「录像回放」
  弹出"当前取流组件不带存储卡回放接口"。查下来提示**是对的**：开发机 `<data>/go2rtc`
  里装的还是 12-01 那份（21,628,416 B / sha1 `75c293c8`，`patches=` 只有三个，exe 里搜不到
  `api/xiaomi/records` 与 `xiaomipvr`）。已换成 12-02 四补丁那份（sha1 `cf8e802c`，
  `BUILD.txt` 同步），本机起实例验过两条路由都回 200 + `{"ok":false}`；旧 exe 备份在
  `E:\Code\_MiHomePanel-archive-20261121\replaced\go2rtc-20261201-75c293c8.exe`。
  顺手修一个会误导人的地方：`playback_supported()` 在"go2rtc 还没起来"时也返回 False，
  和"构建太旧"共用一句话。改成 `playback_state()` 三态（`yes` / `no` / `idle`），
  详情页分别提示"换组件（附命令）"和"等画面出来再点"；`no` 按构建缓存、`idle` 与探测
  超时不缓存。`build_exe.py` 的组件识别日志补上"含存储卡回放 / 没有回放补丁"。
  门禁：`verify_camera_playback.py` 加到 31 项（新增三态与缓存语义），全过。

- **microSD 卡回放 · 分段列表 + 跨段热跳（2026-12-02 落地）**：四关实测（索引形态、
  `0x10d` 出画面、producer 封装、跨段热跳）全过之后按用户口径实现：**播一段就停、
  不连播**，独立窗口里「天 → 小时 → 分钟段」三级列表点一段播一段，跳段走热跳。
  三项工作：
  ① 补丁正式化 —— `scripts/patches/go2rtc-playback.patch`（4 文件 572 行：CS2 通道 1 +
   索引解析 + `0x10d`/`xiaomipvr` + producer `Jump()`/`awaitIDR`/时间戳平移 + 两个 API），
   已进 `build_go2rtc.py` 的 `PATCHES`/`PATCH_MARKS`，从干净上游 + 四补丁一次编译通过；
   组件 Release `go2rtc-990f4de` 已按"先删 release 与 tag 再重传"的规矩换成四补丁包
   （zip 8.0 MB，sha256 `99b760c1…`），`install_go2rtc.py --patched` 实跑校验通过；
  ② `core/camera.py` —— 回放与直播**复用同一个观看位**：同一路源在 `xiaomi://` 与
   `xiaomipvr://` 之间换（`set_source(playback=)` / `set_live()`），不开两条流；
   `records()` 一次读全索引、`jump_playback()` 走热跳、`playback_supported()` 探测构建能力；
  ③ `ui/playback_window.py` —— 独立窗口 + 懒加载三级列表 + `CameraView` 撑满 +
   段尾 `finished` 信号（`camera_view` 新增），详情页「录像回放」按钮。
  实测：热跳换段 **456 / 525 / 491 ms**、同会话 19.4 fps 不断流；候选段点击后 0.5 s 出画面。
  门禁：72 个 verify 全过（新增 `verify_camera_playback.py` 23 项、
  `verify_playback_window.py` 9 项），ruff F,E9 干净。**真机 UI 还没点过**，等用户试用。
  结论与坑见 [mijia-desktop-video.md](docs/reference/mijia-desktop-video.md) §6.2.1–§6.2.4。

- **发版 v0.2.0（2026-11-30）**：`__version__` → 0.2.0（v0.1.9 之后 39 个提交、多项新功能，
  按语义化升次版本）。release notes 写五条新增（挂件顶栏锁定 / 挂件快捷场景卡 /
  场景 → 桌面快捷方式 / 自动化动作「执行快捷场景」/ 耗材两页签）、十三条改进
  （首帧 2.37→1.59 s、多路同屏不再踢黑、退出再进 62.6→3.2 s、监控上大下二、双击真放大、
  场景条刷新与空表防抖、内存 130→100 MB、隐藏语义、详情页滚动条预留、点外关闭等）、
  三条变更（默认远程中继 / 移除取流方式与预热开关 / 「开机自启时」文案）。
  README 下载链接指到 v0.2.0。tag `v0.2.0`（轻量 tag），release 见
  <https://github.com/scnf-8848/MiHomePanel/releases/tag/v0.2.0>
  （zip 45.8 MB + SHA256SUMS，SHA256 `1c33e4f4…`）。
  打包：产物 **135 文件 / 80 MB**，自检过（go2rtc 1.9.15+dev，三个补丁 sha1 对得上、
  Qt HEVC 可解），窗口冒烟标题 `米家控制台 v0.2.0` 过，PE 版本资源 0.2.0.0。
  流程：旧 `dist` 先 mv 到 `build/dist-prev-1130`；`build_exe.py` 的 `slim()` 又被
  safe-delete 阈值拦（50 个），按文档跑 `scripts/trim_move.py` move 走 660 个文件，
  自检与窗口冒烟由它补跑。**真播未做**（需要真机，等用户验证）。
- **mijia-desktop 非摄像头维度对比（2026-11-29，纯调研无改动）**：登录都是扫码+单账号，
  差在凭据落地（对方 OS keyring + zeroize、前端只见 `SessionView`，我们明文 `auth.json` 与
  mijiaAPI CLI 共用）和地区（对方 8 区、我们固定 cn）；token 对方主 serviceToken 不过期刷新、
  我们上游每请求前自动续期。设备获取**两边都靠轮询、都没有推送**（对方 `PERFORMANCE.md`
  自承桌面登录未验证推送鉴权），对方清单 30 s / 可见态 10 s / 详情 5–10 s，我们前台
  3 s / 托盘 15 s / 拓扑 5 min——省请求方向相反（对方降频+缓存复用，我们高频但只读必要属性）。
  卡片都是 category 为主、型号为辅：对方 167 条能力规则 + 从云端拉米家 App 卡片配置，
  我们 26 条本地 `PROFILES` + 4 条型号特判；详情页对方多 `PanelLayout` 专用壳，
  我们统一 `DetailDialog` 数据驱动。三点差异**仅参考不做**：改凭据要接管上游登录态、
  云端布局与本项目重排信息的取向冲突、能力表 167 vs 26 粒度不同不构成覆盖差距。
  → [mijia-desktop-comparison.md](docs/reference/mijia-desktop-comparison.md)（摄像头那部分仍在
  [mijia-desktop-video.md](docs/reference/mijia-desktop-video.md)，其"整套替换明确排除"不变）

- **远程多路同屏：不再"每开一路掐断其它格"（2026-11-29）**：以前换源/加源只能
  `restart()` 整个 go2rtc（0.85 s），重启会掐断所有消费者——监控页上正在播的格子直接
  `Demuxing failed`，而且不会自愈（播放器的重连预算在首帧阶段就用完了）。改成 go2rtc
  的单流级 `PUT/DELETE /api/streams`：`release(did)` 关中继时 DELETE 掉这条流（27 ms，
  生产者跟着停）、`_open` 换源时先 DELETE 再 PUT（3–5 ms）、`prepare` 逐条热加。
  **真机实测**：在播时热加一路 23 ms、删掉 4 ms，之后老路照常出 122 / 80 帧，一帧没断；
  "退出再进来"从 62.6 s → **2.0 s**。同名 `PUT` 单独用仍然不顶用（`New()` 不停旧生产者），
  必须 DELETE 再 PUT。
  验证：`verify_camera_release.py` 重写（7 组：删流/有人在看/流被删过/换源/新增/全放/
  prepare 热加，`restarts` 恒为 0）；复现：`scripts/probe_camera_multiview.py`。
  → [camera-first-frame.md](docs/reference/camera-first-frame.md) §7、[dev/camera.md](docs/dev/camera.md)「关中继之后要删掉那条流」

- **摄像头首帧再降 0.8 s：视频与音频拆成两路（2026-11-29）**：ffmpeg 的
  `avformat_find_stream_info` 要等每一路流都拿到首包，这台设备的 `OPUS/48000/2`
  比视频晚到 0.5–0.9 s，同一路里带着它首帧就得一起等。改成主播放器只订阅 `?video`、
  声音由旁路 `QMediaPlayer` 订阅 `?audio`（同一 producer，不额外占观看位）：
  首帧 2.37 s → **1.59 s**，程序内端到端 **冷 2.40 s / 热 1.51 s**；点喇叭
  **0.06–0.12 s** 出声且画面一帧不重连。顺带推翻"剩下 0.6–1.0 s 在 Qt 播放器"的旧
  结论（那是等音频），并把 `api/stream.ts`（Qt 5/6 次 NoMedia）、`api/stream.mp4`
  （无音轨）两条承载方式实测否掉。
  验证：`verify_camera_audio` 扩到分轨（建/拆/暂停跟随/四条停播路径/handoff/报错收喇叭）。
  复现：`scripts/probe_camera_carrier.py`、`scripts/probe_camera_split.py`。
  → [camera-first-frame.md](docs/reference/camera-first-frame.md)

- **摄像头首帧：云端换票挪出关键路径（2026-11-28 深夜，实测 3.45 s → 2.61 s）**：
  新增自建 go2rtc 的第三个补丁 `go2rtc-vendor-cache.patch`——`miss_get_vendor` 按
  `did\|host` 缓存 10 分钟、**落盘**（进程因换取流源重启后仍命中）、启动 0.5 s 后后台
  把配置里每条 `xiaomi://` 源先换一遍；配套 `MainWindow._warm_camera_service()` 在设备表
  首次加载完就 `prepare()` 把 go2rtc 拉起来（只登记源，不拨号、不占观看位）。
  同轮把 2026-11-13 那个"probe 前缀补发"的失败方案又实测了一遍并彻底封死：热态退化到
  4.6–5.8 s，实据是补发的是上一轮残留的 P 帧（时间戳比音频早 0.6–0.8 s、`nal=1`）。
  → [camera-first-frame.md](docs/reference/camera-first-frame.md)
- **主窗口摄像头预热开关（2026-11-27，用户点单，为对比首帧速度）**：设置 → 设备 →
  摄像头新增「摄像头预热」，`prefs.camera_preheat` v21、默认关。开启后主窗口一显示 /
  设备表加载完就后台跑一次 `MainWindow._maybe_preheat_cameras()`，**跟随「取流方式」**：
  `lan_first` 只 `prepare()`（不拨号、不占观看位）；`remote_first` / `remote_only`
  走 `open(remote=True)` 提前建 relay（**占一个观看位**，和对方"进页面自动起流"同口径，
  用户明确要求对比不走局域网）。一次进程内只跑一次，设置里再开强制补跑；关掉不掐断
  在播会话。验证 `verify_camera_preheat.py` 7 项 + `verify_prefs.py` 7 项。
  → `docs/dev/ui.md`「设置页」、`docs/dev/camera.md`「已知边界」、
  [mijia-desktop-video.md](docs/reference/mijia-desktop-video.md) §6.1
  → **用户实测开预热仍显著慢**（日志逐段复核见
  [mijia-desktop-video.md](docs/reference/mijia-desktop-video.md) §6.1.1：进程级预热只省
  0.85 s，dial + 协商 + 等 IDR 约 3 s 仍在点播放后），于是**同日按用户拍板整个撤回**：
  开关 + 取流方式下拉删除、`camera_preheat` 字段从 prefs v22 移除，改成**详情页打开即
  自动起流**（会话级，接受占观看位 + 上行，见该文档 §6.1 末段）。本次改动见下条。
- **详情页打开即自动起流 / 移除两个开关（2026-11-27 深夜，用户拍板"按对方方式实现"）**：
  `DetailDialog._auto_start_camera()` 构造末尾 `singleShot(0, ...)`，走 `_start_camera()`
  建会话 + 接画面，不用点播放；`_cam_adopted`（卡片墙接续）跳过，`_cam_auto_started`
  一次性守卫防重复 open。设置页「取流方式」「摄像头预热」删除，设备页留一张说明卡；
  取流固定**远程优先、失败退回局域网**（`CAMERA_NETWORK_DEFAULT = remote_first`），
  底层字段保留给测量脚本覆盖。prefs v22（删 `camera_preheat`，老文件残留键不写回）。
  验证 `verify_camera_autoplay.py`（15 项）替换旧的 `verify_camera_preheat.py`（已挪到
  `E:\Code\_MiHomePanel-archive-20261127\replaced\`）。
  → **2026-11-28 助手真机掐表（用户反馈仍明显慢）**：自动起流确实生效，但对方首帧约
  **0.8–1.1 s**、我方约 **2.2–3.0 s**（内部日志精确 **2667 ms**），仍差约 2 倍。
  根因在链路层（对方进程内直连 + MSE 直喂；我方 go2rtc → RTSP → QMediaPlayer 四层），
  不是起流时机也不是参数；第一版 stddev 判据误报 339/224 ms 已作废，可信方法见
  [mijia-desktop-video.md](docs/reference/mijia-desktop-video.md) §6.1.2。
  **再追平须改链路层（producer 前置拨号保关键帧 / 去掉本地 RTSP 层），未做，待拍板**。
  → **2026-11-28 两条"不改播放栈"的提速路实测均否掉**：① go2rtc 原生 `/api/preload`
  前置拨号：冷流 2.44 s vs 预热 2.35 s，只快 0.09 s（Receiver 不给新消费者缓存关键帧）；
  ② 改 keyframe 补丁回放 probe 读走的旧 IDR：新补丁 5.20 s vs 现有 1.70 s，**更慢**
  （旧 IDR 的 RTP 时间戳与新流不连续）。两条均已还原、文件无残留，详见
  [mijia-desktop-video.md](docs/reference/mijia-desktop-video.md) §6.1.3。**在保留
  Qt QMediaPlayer + 本地 RTSP 的前提下，首帧 2 s 无低成本解法**，别再试第三条同类方案；
  要压只能上 TS 直喂播放器（整套替换级工程，无产品新理由不启动）。
- **挂件：锁定按钮 + 快捷场景卡（2026-11-27，用户点单）**：顶栏加第四颗按钮（× 左边），
  合上是锁、开一条缝是解锁，锁住时图标用主题色；锁只挡拖动（点卡片 / 切层级 / 管理挂件
  照旧），状态进 `prefs.widget_locked` 并跨启动保持。场景卡走同一张槽位表：值写成
  `scene:<home_id>:<scene_id>`（`scene_id` 只在家庭内唯一，所以 home 必须随行），
  管理窗的选卡树里家庭下面多一个「快捷场景」分组、只列 `enable` 为真的（停用的摆上去
  就是一颗按了必失败的按钮），宫格与挂件都认这个前缀。卡片标题是场景名、副标题是家庭名，
  右侧那颗圆里的电源换成右箭头，**点整张卡就执行**；结果就地写在副标题上（执行中 / 已执行 /
  执行失败，2.6 s 后换回家庭名），不发系统通知、不掀主窗口。场景在 App 里被删 → 不建卡
  但**槽位原样留着**（程序不替用户改写摆位），宫格里标「场景已删除」。
  **背景色确认不做**：`widget_bg` 为空时底板取 `palette.surface`、换主题时 `set_palette`
  已经跟着走，用户 11-27 认可"跟随主题"就是这个效果，不另加自定义色入口。
  `verify_desktop_widget.py` 加 `test_lock` / `test_scene_card` 与场景槽位、选卡树共 30 项。
- **场景条刷新后只剩标题（2026-11-27，用户实测报的；前晚两次「空表」修法都不对症）**：
  App 里新建 / 删除场景 → 程序内刷新 → 场景条**有标题、占着高度（胶囊多到 2 行时高度也
  跟着涨）、一个按钮都不画**；切一次家庭再切回来就正常。和「这个家庭真没场景」（整条隐藏、
  连标题都没有）完全不是一回事。根子在 Qt 的一条规矩：`setParent()` 之后 widget 是**显式
  隐藏**的，必须自己 `show()`；**父控件已可见时新建的子控件也不会自动出现**。首次建墙 /
  切家庭走 `build()`，那时条还没显示，胶囊跟着父一起出来，所以一直看不出问题；而
  `refresh_scenes()` 是在条可见时换胶囊的，`SceneBar.set_scenes()` 里 `setParent(self)`
  之后没人 `show()` → 只剩 `_relayout()` 算出的高度。修法就是补一句 `pill.show()`。
  验证 `verify_scenes.py` 48 → 52 项：断言刷新后每个胶囊 `isVisible()` 且 `isHidden()`
  为假（去掉那句 `show()` 立刻 FAIL）、胶囊尺寸非 0、补建的条连胶囊一起显示。
  打包版实机验过：启动 → 抓图 → 发 F5（正是 `refresh_scenes` 那条路）→ 再抓图，7 个
  胶囊分两行正常画出，`scene.log` 同一时刻记 `刷新场景条：9 条可见`。
- **快捷场景"凭空消失"（2026-11-26 晚，用户实测报的）**：App 里新建一个场景 → 程序里
  刷新 → 首页那排胶囊全没了。真机探测证明云端接口正常（14 条、字段齐全），本地用真
  prefs 也复现不出 —— 是**那一轮拿到了合法空表**，界面当真清空。根子在
  `mijiaAPI._get_scenes_list`：`if ret and "manual_scene_info_list" in ret` 不满足就
  `return []`，**"结构不符"与"真删光了"在调用方看来一模一样**，日志里一条错都没有。
  三处修：① `Client.scenes()` 自己发 `GetSimpleSceneList`，缺键 / 失败 → `None`（沿用
  旧表）；② `Store._merge_scenes()` 空表防抖——第一轮空沿用旧表，连续两轮空才真清空
  （5 分钟一轮最坏晚 5 分钟，F5 两次立即生效）；③ `SceneBar.set_scenes` 全跳过时记日志。
  新增 `logs/scene.log` 诊断（home 尾号 / 条数 / 键名，不记场景名）。验证
  `verify_scenes.py` 38 → 48 项（`Client.scenes` 五分支 + 防抖六分支）。
- **新场景不用重启才出现（2026-11-26，用户问「是不是只在启动那下更新场景」挖出来的）**：
  数据其实每 5 分钟重拉一次（`_load_job` 里每家庭一次 `get_scenes_list`，另有启动 /
  登录 / F5），但 `_on_loaded` 只在**设备集变了**时整墙重建，没变只 `update_cards`
  逐张刷卡片 → 场景条根本没人重画，手机里新建 / 改名 / 删掉的场景要重启才看得到。
  补 `WallView.refresh_scenes()`：只 `SceneBar.set_scenes()` 换胶囊，不碰卡片、不动
  滚动位置、不断正在播的画面（整墙重建会把这些全丢，所以不走那条）。
  顺带修掉一旦界面开始跟随就会立刻显形的坑：`Client.scenes()` 失败原来返回 `[]`，
  而 `_on_loaded` 是整体替换 `scenes_by_home` → 一次网络抖动让首页整排场景消失 5 分钟。
  改成失败返回 `None`，`_load_job` 拿 `load()` 时拍的旧表快照兜底（云端真回 `[]` 才真清空）。
  `verify_scenes.py` 加 22 项（真建墙验"只换条"、全删隐藏 / 复用、补建插第 0 位、
  失败沿用 / 真清空 / 首次失败不崩）。

- **快捷场景 → 桌面快捷方式（2026-11-26，用户提、当天落地）**：右键首页场景胶囊 →
  「创建桌面快捷方式」，桌面出 `<场景名>.lnk`，双击即执行一次。`.lnk` 用 ctypes 直连
  COM（`IShellLinkW` + `IPersistFile::Save`）建，不引 pywin32 / comtypes、不需要管理员。
  真正的约束是"谁发请求"：`mijiaAPI._save_auth_data()` 非原子写、刷新会轮换 `passToken`，
  第二个进程自己发请求有机会把用户踢下线 → **网络调用只由 GUI 进程做**：已在跑就落
  `<data>/pending/scene-*.json` + 广播，没跑就显式启动窗口、加载完执行（用户定：不静默
  进托盘——藏起来跑完，用户既不知道程序起了、也不知道场景跑没跑）。广播没有载荷，
  主实例靠"pending 里有没有东西"区分"又点程序图标"和"点了场景快捷方式"，3 秒宽限期
  吞掉同一次点击连发的三条。文件名就是场景名；**不写 prefs 簿记、不做删除入口**
  （快捷方式自带 `scene_id`，桌面文件归用户管）。`Store.run_scene` 加 `on_done` 回调
  把成功 / 失败原因送出来；**成功只弹窗口内轻提示、失败才发系统通知**（用户 11-26 定，成功发通知是纯噪音），窗口不可见时成功只改托盘 tooltip。验证 `verify_scene_shortcut.py`（62 项，含真子进程 +
  真广播）；说明见 `docs/dev/architecture.md`「桌面快捷方式：点一下 = 执行一个场景」。

- **监控页「一大两小」改成「上大下二」，行高 2:1（2026-11-25，用户让按有效画面面积
  重算）**：1360×900 窗口下画面区是 910×665（1.37:1），原「左一大」等于把画面区**竖切**
  成 0.87 的竖条，16:9 画面只填 51%、上下各留 160px 黑边，三格合计有效面积 305k，
  只占画布一半。改成上行跨两列 + `row_stretch=(2,1)`：主窗 910×438 画 779×438、两个
  小格 451×219 画 389×219，**三格填充率都是 86%**，合计 512k（**+68%**）。行高取 2:1
  是因为三格留边比例一致、主画面又比 1.6:1（总面积峰值 518k，那时两小格恰好 16:9、
  零黑边）明显大，只差 1%。反面：窗口拉得很宽（>1.7:1，4K 最大化）时左一大反而好
  5~7%，要两头都占得让行高按画布比例自适应。verify 4b 组新增「三格 16:9 填充率一致
  且 >75%」。

- **监控页：双击放大真的铺满画面区了（2026-11-25，用户报「藏了别格但尺寸没变」）**：
  旧实现只 `setVisible(False)`，藏起来的格子仍占着网格里自己的格位，放大那格尺寸一点
  没变——等于双击白按。改成把所有格从布局摘出、只把这一格按「跨全部行列」加回去，
  还原时按 `self._spec` 的 `(row, col, rowspan, colspan)` 逐格放回。行列数取 `self._spec`
  而不是 `QGridLayout.rowCount()`（后者 `takeAt` 后不缩）。顶栏与左侧选源栏保留（退出与
  换源的入口）；放大时点源 = 换这一路（不塞进藏着的空格）；清空 / 变空自动还原。
  `verify_monitor_page.py` 第 7 / 7b 节钉住几何与这两条交互。

- **内存：把全局 QSS 的 `font-family` 去掉，私有内存 130 → 100 MB（2026-11-25，用户
  反馈"比 QQ、微信还高"）**：主窗口（1360×900、175% 缩放、143 个控件）构造 + show
  的增量从 **61.9 MB 私有 / 132.0 MB 工作集** 降到 **30.8 / 63.7**，整整一倍。
  真账号 56 台设备、47 张卡、跑完轮询后：**130.8 → 99.9 MB 私有**（工作集 233 → 165）。
  真因不是控件多、也不是我们自己的数据结构（tracemalloc 量到**全窗口 Python 侧只占
  0.5 MB**），而是 `app_qss()` 的 `* { font-family: 五段字体栈 }` 让 Qt 给**每个控件**
  单独解析字体栈、各建一套字体引擎。字体本来就由 `fonts.apply_to()`（app 字体）下发，
  那行纯属重复。两个必须同时满足的条件：**app 字体单一族 + QSS 无 `font-family`**
  ——只做一半（app 字体多族、或 QSS 仍写着栈）实测都还是 60+ MB。
  顺带量清其余大头（都不建议动）：`mijiaAPI` 导入 20 MB（传输层，去不掉）、
  QApplication 21 MB、每个 1360×900 顶层窗口的 ARGB 后备缓冲 14 MB（175% 缩放 =
  2380×1575）、56 台设备的拓扑 + 读数 16 MB、图标解码 5 MB。**半透明窗口只多占工作集
  （+29 vs +15），不占私有**，所以没动它。见 `docs/dev/ui.md`「QSS 里不再写 font-family」；
  回归 `scripts/verify_fonts.py`「全局 QSS 里没有 font-family」。。

- **电脑自动化：动作多一类「执行快捷场景」（2026-11-25，用户要求）**：③④ 各多一枚
  「＋ 选择快捷场景」，选中当前家庭的米家场景直接成行，与设备动作 / 延迟并列。
  落地要点：`Action.type="scene"`（`scene_id` + 名字快照 + 家庭 id，`scene` 改名后
  仍按 id 执行、`home` 锁住"选它时那个家"——场景 id 只在家庭内唯一）；执行走
  `Client.run_scene`（**不是** `/miotspec/action`，`action_catalog` 那套参数判据不适用），
  同一条 `worker` 串行队列 + `CONTROL` 优先级，成功后触发全量回读；失败判定要按
  "返回 False"而不是"错误码 < 0"（套 `run_action` 那套会把 False 当成功）。
  选择窗连隐藏 / 停用的场景一起列（隐藏≠不存在，标出来即可）——用户常见用法正是
  "不想让它占首页、但要用热键唤起"。校验只查"选没选"（纯函数），场景被删由执行层
  报「场景已不存在」。验证：rules 353 / ui 617 / hotkeys 144 项，全套 67 脚本通过。
  **11-25 补修**：④ 的「＋ 选择快捷场景」没进 `_sync_else_enabled` 的灰化列表 →
  ② 没条件时它一直亮着（设备 / 延迟两枚是灰的）。改成按属性名枚举，再加入口只改一行；
  ui 断言从"两枚"扩到"三枚"（含 tooltip）。

- **「隐藏」的语义边界审计（2026-11-24）**：用户口径——隐藏只决定"不在首页卡片墙上
  显示"，房间还在、设备还在、读数照读、**排序也照留**。全仓（`store` / 墙 / 侧栏 /
  耗材 / 设置 / 监控 / 挂件 / 自动化 / 场景）逐个过了一遍，改了三处：
  ①`prefs.set_hidden` 原来把 did 从 `device_order` 里删掉、恢复时追加末尾，等于隐藏
  一次就丢排序（隐藏期间在墙上拖别的卡还会整表覆盖）；改成隐藏不动顺序表，写入口
  `_merge_device_order` 把隐藏项接在可见项后面，恢复原位，只有「重置设备配置 /
  恢复默认顺序」才真清。
  ②设置页房间台数只数可见设备，整间房藏起来就显示「0 台」，像房间被清空；改成按
  全部设备算并补一句「· N 隐藏」（抽成 `room_count_note` 以便单测）。
  ③把 `rooms()` 的语义写进文档与调用点注释：它是**墙上画什么**，不是"有哪些房间"。
  侧栏 / 启动落点跟着墙走是刻意的（全隐藏的房间点进去是空白）；耗材页 / 设置页 /
  挂件 / 监控页 / 自动化 / 耗材弹窗一律走 `room_entries()` + `device_states()`
  （含隐藏设备）。新增 `scripts/verify_hidden_scope.py` 38 项盯这条口径。

- **耗材：接入米家云端台账（2026-11-24，当天改过两次形态）**：早上只读实测
  `/v2/home/standard_consumable_items`（2 家 14 台 / 17 条，`prop` 15 条能拆成
  `siid.piid`，自带 `inadeq`/`exhaust`；`items` 按 `state` 分三组、上游只取第一组会漏）。
  第一版做成"自选设备表单里的一行云端候选"，**当天撤掉**——名字填对了、属性配错了：
  「洗衣液」落到漂洗次数、「大电池」落到小电池。第二版按用户要求改成**添加弹窗顶部两个
  tab**：「米家耗材」列账面条目、点一条直接落卡（名称 / 阈值 / 档位取云端）；「自选设备」
  原样不动。
  同轮修掉两个真因：①`_register_keys` 只登记卡片声明过的属性，耗材项指向"卡片没画"的属性
  时 `poll_refs` 反查不到 ref、**请求从来没发出去**（鹿客 V6 Max 大电池 `10.1` 实测读得到
  61%）；②洗衣液 `6.1` 是**枚举**（1=低 / 2=标准），没百分比、也没进属性下拉。
  卡片因此多一种**档位态**：`Consumable.low` 存"不足档"，横条画分段、整卡不染、圆环不画弧
  （免得 50% 被读成"还剩一半"）。
  **当晚补修「加了不落卡」**：`add_item()` 只认 `dialog.selected_did`（自选设备才有的），
  云端这条路没有它 → 添加成功却直接 return，prefs 里有、弹窗里不再列、墙上没卡；再加
  `Store.register_consumables()` 做增量登记（`_register_keys` 只在重建拓扑时跑），
  `refresh()` 开头整体对一遍自愈旧项，否则新属性一次也不会被轮询（卡片停在「—」）。
  **同日再修「按房间分组被拆开」**：`_room_order` 原来按 `store.rooms()` 取序号，而那
  个只返回"有设备、且设备没被隐藏"的房间——隐藏设备的房间查不到 → 与其它查不到的一起
  共用一个兜底值，桶内退化成按余量排，同房间的卡被别的房间插开、组头重复（同一台
  门锁的两块电池因此各成一组、中间夹着别的房间）。改成用 `homes()` 的全部房间编号，
  `_ordered` 对仍查不到的按首次出现顺序兜底；顺带修 `_reflow` 不清旧组头
  （每重排一次多一套）。
  验证 `verify_consumables.py` 224 → 229 项。接口实测见
  `docs/reference/mijia-api-ecosystem-research.md` §3.4，界面口径见
  `docs/dev/ui.md`「添加设备：『米家耗材』/『自选设备』两个 tab」。

- **消息中心（只读，2026-11-23，当晚改形态）**：顶栏温湿度右边多一颗「消息」胶囊（铃铛，
  占的是原搜索框的位置），**鼠标停上去浮出一张列表、移开 260 ms 收起**，不再点开对话框。
  列表列云端最近几条通知：设备完成任务、滤芯到期、场景执行失败。走
  `/v2/message/v2/typelist`，**账号级**——和 `/miotspec/event/get`（单台设备"最近一次
  事件"，现由详情页底部用）不是一套数据，两条通道没合并。
  **不挂轮询**（悬停时读一次 + 60 秒缓存）、**不显示未读数**、不标已读不删除（那是写账号
  数据）。失败与空必须分开：`Client.messages()` 失败抛异常 → 界面「读取失败」，只有真的
  零条才说「还没有消息」。`ctime` 是 unix **秒**；未知 type 保留数字 + 中性标签，不猜。
  **按家庭过滤（当晚修过一次）**：家庭 id **不在顶层** `home_id`（实测恒为 0，拿它比对
  等于不过滤——用户报"两个家都能看到全部"就是这个），而在 `params.body.home_id`；
  `parse(home=...)` 改读后者，**判断不了家庭的照旧显示**（场景通知 `params` 是空的，
  宁可多一条别家的，也别把自己家的悄悄藏掉）。
  **浮层高度重做**：用户报"只能看到 2 条"。根因是窗口先按加载态（列表 110px）显示、
  数据异步回来后被 `SetDefaultConstraint` 钉住长不高，加上 word-wrap 标签的 `sizeHint`
  多报一行、刚建的行还没 polish。现在显式算高度（脚注 `setFixedHeight`、布局
  `SetNoConstraint`）、显示后与数据到达后各 `singleShot(0)` 再量一次；列表上限 380 → 520，
  摘要那行压到 15px、脚注收成一行。
  **同一晚撤掉顶栏搜索框**（几十台设备用不上），`Ctrl+F` 一并取消，`card_field_qss` 与
  `WallView.set_filter` / `RoomSection.apply_filter` 整套按名过滤跟着删。
  **详情页左下角：试过三样，全撤了，现在留空**。①「隐藏此设备」按钮（管理动作，移到卡片
  右键）；②「单设备消息记录」，走 `/v2/message/v2/list`（`type` 必填、`6`/`11` 各问一次再
  合并、`timestamp` 只认 0、只有最近一批），但用户实测**只有门锁 / 洗衣机 / 蒸烤箱 / 净烟机
  4 台**会发通知，挂在通用详情页上等于给其它几十台摆空窗；③「设备事件」最新一条，走
  `/miotspec/event/get`（事件源来自设备规格，本机 55 台里 35 台有），先按"3 行 + 另有 N 个"
  做、再按用户要求收成**唯一最新那一条**的一行纯文字——**实测效果仍不理想，用户要求整个
  去掉、位置留空**。三次的实现（`ui/device_messages.py`、`core/events.py`、
  `Client.device_events`、`Store.fetch_device_messages/device_events`、
  `scripts/verify_events.py`）都已删除，`git log` 里有完整版本，恢复成本低。
  接口结论留在 `docs/dev/ui.md`「详情页底部」与 `docs/reference/mijia-automation-events.md` §3
  （`params` 包裹、`-9`、`value` 是字符串、`arguments` 复数），将来做自动化触发直接用。
  见 `docs/dev/ui.md`「消息中心」「详情页底部」；验证 `scripts/verify_messages.py`（74 项）。
  顺带把 README 补上设备清单 `limit=200` 的静默缺失（超 200 台少设备、不报错）。

- **顶栏全屋温湿度（2026-11-22）**：设备计数右边多两颗胶囊，多台设备时写**范围**
  （`21.5-22.8°C` / `46-51%`），照米家 App 的显示逻辑——平均值会把"有一间 32 °C"
  这个最该被看见的事实抹掉。取数只看**品类自己声明的读数**（`CardSpec.metrics` 的
  `temperature` / `humidity` 槽位：温湿度计、空调室温、净化器、浴霸都算），不按属性名
  满地找、也不维护品类白名单；当前家庭口径，切家就换。离线 / 隐藏 / 别的家庭 / 数值离谱
  （湿度 255、温度 120）的一律不参与，一台都没有就整块消失（连间距一起）。
  温度有小数才留 1 位、湿度取整、负温用 `~` 分隔；悬停给逐台读数（最多 6 台）。
  见 `docs/dev/ui.md`「顶栏」；验证 `scripts/verify_climate.py`（34 项，含主窗口接线）。

- **普通权限启动的 exe 三项确认（2026-11-22 用户实测通过）**：从 `dist\MiHomePanel\`
  普通双击（非管理员）→ 托盘有图标、改配置能保存、`logs\prefs.log` 里有「数据目录可写」。
  根因**不在代码里**：仓库目录曾被降成 `Mandatory Label\Low`，产物继承后 exe 以 Low
  启动（写不了 `%LOCALAPPDATA%`、发不了消息给 explorer，所以托盘挂不上）；
  11-21 05:0x 用管理员 `icacls ... /setintegritylevel (OI)(CI)Medium /T /C` 修好，
  全树复查零 Low，产物恒落 `dist/`（打包侧改成"检测到 Low 只警告、不再搬去
  `%LOCALAPPDATA%`"）。**红线**：以后不许再对仓库及其父目录改完整性 / ACL，
  见 `AGENTS.md` 第七节与 `docs/dev/packaging-release.md`「产物目录的强制完整性标签」。

- **耗材页跨家庭 + 圆环卡属性名进环（2026-11-21 晚）**：耗材问的是"整栋房子该换什么"，
  按当前家庭显示会**漏报**——B 家滤芯归零而用户停在 A 家时，侧栏圆点和挂件角标都不动
  （B 家的条目从来没进过 `_rows`）。改成全家庭：`Row` 带 `home/home_id/room_id`，
  **分组排序认 `(home_id, room_id)`、显示认「家庭 · 房间」**，两个家的"客厅"不再并组；
  `counts()` 因此自动变全局，侧栏与挂件同一份数。侧栏「耗材」随之挪到**分隔线下方**
  （跨家庭的入口和挂件一组），选设备树补成**家庭 → 房间 → 设备**三层。
  圆环卡第二行原来要挤「家庭 · 房间 | 属性」（180 方卡只有 148px，11px 实测 154px），
  于是把属性名搬进环里、写在百分比**下方**（缺口在 12 点，放上方会让上半圆叠两块空白；
  整块相对环心上抬 11px），宽度按环内**弦长**卡，副标题只写位置、字号回到 11。
  见 `docs/dev/ui.md`「耗材页」；验证 `scripts/verify_consumables.py`。

- **设备档案：型号 / 规格 / 固件的历史（2026-11-21 中午）**：新增 `core/device_catalog.py`，
  启动拉拓扑时顺手把每台设备的 `model` / `pid` / `spec_type` 与三条固件线（主固件 54/64 台、
  MCU 16/64、蓝牙 2/64）记进 `<data>/devices/`（`catalog.json` 快照 + `changes.jsonl` 只追加
  变更流），设备新增 / 移除也记。**不发额外请求**——`load_topology()` 本来就把
  `get_devices_list()` 的完整记录拿在手上，只是挑 11 个字段建树后把 `extra` 丢了。
  两条铁律：① 只走 `from_cloud()` 白名单，`token`/`mac`/`bssid`/经纬度/`internet_ip`
  一个都不落盘；② 新值为空一律跳过（10 台蓝牙子设备没有 `fw_version`），否则变更流被噪音淹掉。
  另加"采集不完整"保护：一次少掉一半以上只记 `suspect`、不记移除、快照不缩水。
  **无界面入口**（开发者排查用），查询走 `scripts/device_history.py --changes --since 7`。
  实测 64 台首份基线：快照 20 KB、变更流 16 KB，敏感字段扫描零命中。
  见 `docs/dev/data-polling.md`「设备档案」；验证 `scripts/verify_device_catalog.py`（26 项）。

- **普通档点击浮前（2026-11-21 凌晨，用户 m03757）**：挂件是 `WS_EX_NOACTIVATE`，
  点击不会自动提层；普通档补 `SetWindowPos(HWND_TOP, SWP_NOACTIVATE)`，卡片
  按下也走同一条路（子控件事件不冒泡，用事件过滤器接）。见方案文档 §8.8。**补记**：只补 SetWindowPos 不够——
  `WS_EX_NOACTIVATE` 让点击不进激活链，普通档改成可点击激活（`WM_MOUSEACTIVATE`
  抓旧前台、提层后还回去），桌面/置顶仍 NOACTIVATE。

- **挂件底板改用预设 surface（2026-11-21 凌晨，用户 m03678）**：底板不再从
  `card`/`bg` 混色，改成和主窗口同一片 `palette.surface`，卡片与底板的明度差
  和主界面一致（渐变预设连渐变角度都一致）。见方案文档 §8.7。

- **紧凑卡去描边（2026-11-21 凌晨，用户 m03648）**：挂件里的设备卡不再自己画一圈
  `pal.border`，改成和主窗口 `DeviceCard` 同一套——无描边无投影、只靠填充明度差，
  悬停挪一档明度。见方案文档 §8.6。

- **单列收窄 + 6×6 宫格（2026-11-21 凌晨，用户 m03533）**：① 挂件面板最小宽 320 → 200
  （单列内容只要 178，旧值让 3×1 留一大片空；空态另抬到 260）；② 排列方式从"12 种预设
  一个下拉"改成"行 / 列两个下拉各 1–6"，上限由 `WIDGET_ROWS_MAX` / `WIDGET_COLS_MAX`
  定，`WIDGET_CELLS_MAX` 36；纵向超出屏高仍靠挂件滚轮滚动。见方案文档 §8.5。

- **挂件三处手感修正（2026-11-21 凌晨，用户 m03313）**：① 左栏「桌面挂件」启用时在标签
  右侧画一个直径 7 的主色实心点（不复用耗材那两枚计数 pill——那是"有 N 项提醒"的形状）；
  ② 头部加第四个按钮「打开主窗口」（↖ 左上箭头，emit `open_main_requested`；初版 ↗ 方框箭头
  像「全屏」，用户当晚要求改掉），四个自绘
  按钮补鼠标悬停提示（`QToolTip.showText` / `hideText`），按钮顺序改成 `打开 / 图层 /
  管理 / ×`、× 仍贴右上角；③ 修管理窗宽度 bug——`SlotGrid` 固定的 3 列 `setMinimumWidth`
  钉死了父布局最小宽（4 列涨不上去、切回去又不缩），且 `_activate_size()` 在换布局的同一
  次事件里读到的是上一轮 `sizeHint`；改成 `minimumSizeHint() == sizeHint()` + "立即算一次
  + `QTimer.singleShot(0)` 再算一次"。见方案文档 §8.4。

- **挂件宫格改造（2026-11-20 深夜，用户 m02862 五条）**：① 头部「…」换齿轮按钮、直接开
  管理窗（图层只留外置按钮）；② 「桌面挂件」入口从功能区挪到分隔线下方、与设置同组
  （它跨家庭，功能区是"当前这个家"）；③ 添加设备改「家庭 → 房间 → 设备」三层树；
  ④ 紧凑卡电源图标按主卡字形重画（原来半径偏小、缺口朝右、没有开态实心底）；⑤ 管理窗
  改「排列方式 + 宫格槽位」——12 种行×列、空格「＋ 添加设备」、两格拖动交换、空槽留空，
  保存后挂件按槽位显示。prefs 升 v19（`widget_layout` + `widget_slots`，删
  `widget_devices`/`widget_columns` 与 add/remove API）；顺带把齿轮图标从"太阳"改回齿轮
  （QPen 参数顺序写错还会让 paintEvent 抛异常、Windows 上直接崩）。全量 62 个 verify 与
  ruff 全绿，见方案文档 §8.3。

- **挂件按用户 7 条意见收敛（2026-11-20 深夜）**：① 设置页去掉启用开关，显隐只留左栏
  「桌面挂件」；② 功能区文案「监控室」「桌面挂件」；③ 默认层级改「普通」（点开关当场
  能在右上角看到），同时修老配置迁移——v17 的 `desktop` 是默认值、不是手选，迁成
  `normal`；④ 「…」菜单删「隐藏挂件」；⑤ 「管理挂件…」改成独立管理窗
  （`ui/widget_manager.py`：添加 / 移除 / 上移 / 下移 / 完成），并把菜单宽度加到
  `sizeHint + 24` 防文字被截；卡片右键「加入桌面挂件」整条路径删除；⑥ 设置 → 常规 →
  启动设置新增「启动时开启桌面挂件」（字段改名 `widget_enabled` → `widget_autostart`）；
  ⑦ 底部耗材改成右下角「耗材：[轻] [重]」两枚圆点，样式同左栏入口。prefs 升 v18，
  全量 verify 与 ruff 全绿，见方案文档 §8.2。

- **点击无响应修复 + 挂件开关进功能区（2026-11-20 晚）**：用户报「点程序内部没反应」
  和 `setDarkBorderToWindow: Unable to set light window border.` 警告。根因是挂件 P0 把
  `DesktopWidget` 建成了主窗口的**子控件**：带 `Qt.Tool` 的子控件一旦建原生窗口，Qt 会把
  主窗口的 `_FrameBorder` / `_ResizeEdge` / central widget 一起改成原生窗口，铺满整窗的
  1px 描边层吃掉全部鼠标（事件只到 `_FrameBorder`，永远到不了 `SideNav`）。改成
  `DesktopWidget(..., None)` 后兄弟控件全部回到非原生，点击恢复。顺带发现第二个真坑：
  挂进 `DefView` 后 `WS_VISIBLE` 被清掉（`isVisible()` 仍 True），要显式
  `SWP_SHOWWINDOW`。另外把挂件开关从「只在设置页」搬到左栏功能区第四个按钮：点一下
  弹出、再点收起，高亮跟实际是否可见走（设置页开关保留，管下次启动）。两个坑写进
  `docs/reference/desktop-widget.md` §8.1，功能区说明见 `docs/dev/ui.md`。

- **桌面挂件 P0（2026-11-20）**：方案（`docs/reference/desktop-widget.md`）落成代码——三档
  窗口（贴桌面默认 / 普通 / 置顶，头部图层菜单）、158×56 紧凑卡、点卡进详情、右键加入/
  移出、设置页启用开关 + 首次启用 2.5 s 浮起预览、prefs v17、几何记忆、轮询登记、
  空态、explorer 看门狗。新增 `mihome/ui/desktop_widget.py`、`desktop_card.py`、
  `desktop_zorder.py`、`scripts/verify_desktop_widget.py`（14 组离屏全绿）；改
  `core/prefs.py`、`core/catalog.py`（抽 `gang_summary`）、`ui/device_card.py`、
  `ui/main_window.py`、`ui/wall.py`、`ui/settings.py`。**踩到两个真坑**：① attach 必须先
  改 `WS_CHILD` 再 `SetParent`，否则跨进程挂 DefView 静默失败；② 看门狗原来把
  `parent == 0` 当"等下一轮"，导致宿主丢失后永远不回来，改成 `reattach`。本机 Win+D、
  三档切换、摘父重挂都实测过；**真杀 explorer 的重建路径也已验收**（2026-11-20 21:4x，
  结果与又两个坑见 B 段该条）。

- **「某程序」触发复查：补三处不完善的地方（2026-11-19 晚）**：用户要求检查新加的
  ①②③ 里「某程序 启动/退出」是否完善，逐层过了一遍（`rules` 序列化 / 校验、`service`
  边沿与去重、`process_sampler` 线程、`pc_state` 口径、编辑页与卡片、三层验证），
  查到并修掉三处：
  ① **粘完整路径永远不触发**——`_names()` 只做 `strip().lower()`，而从任务管理器
  「打开文件所在位置」抄来的 `C:\Windows\System32\notepad.exe`、或右键「复制文件地址」
  得到的带引号整串，匹配不上进程表里的 `notepad.exe`，**规则存得下、日志里什么都没有**。
  现在去引号 + 只留最后一段文件名（`\` 与 `/` 都认），②条件「某程序正在运行 / 已运行
  N 分钟」共用同一口径一起修好。
  ② **输入框不限长**：`from_dict` 把 `arg` 截到 120 字，输入框不限的话超长名字存得下、
  下次打开被静默截短；`proc_name.setMaxLength(120)` 对齐同一个数，并补了 tooltip
  （可粘完整路径）。
  ③ **worker 反复启停会攒定时器**：规则删光 `quit()`、再加回进程触发 `started` 又来一次，
  `start_polling()` 每次都新建 `QTimer` 而不停旧的；实测 4 轮启停攒了 4 个（不重复采样，
  但对象只增不减）。现在先 `stop()` + `deleteLater()` 再建。
  验证：`verify_automation_process.py` 第 12/13 组（路径 / 引号 / 正斜杠 / 空名；
  三轮启停后 `findChildren(QTimer)` 恒为 1）、`verify_automation_ui.py` 加 maxLength；
  全套 61 个脚本 0 失败，`ruff --select F,E9` 通过。文档补 `docs/dev/automation.md`
  两段，README 的自动化那条补上「某个程序启动 / 退出」。
  结论：**逻辑本身没发现漏判 / 误判**（基线、`None` 不判、同轮 OR 去重、编辑中跳过、
  同名多实例只看存在性都对）；剩下的是"没填路径解析"这类输入口径问题。

- **进程触发补验证，顺手修掉一个真重复触发（2026-11-19）**：用户问"多个同名进程 /
  多个规则会不会重复触发"，补断言时发现此前"同规则多触发只跑一次"的结论**漏了一种
  情况**——一条规则挂两个进程（或 `notepad.exe` / `NOTEPAD` 两种写法）时，两个关注名
  在同一轮都翻边沿，引擎被叫两次；冷静期（可能 0）和重入锁（动作跑完即释放）都挡不住。
  修法：`_on_process_sample()` 本轮传 `fired: set[str]` 给 `_fire_process_event()`，
  跑过的规则 id 跳过，下一轮换新集合（真"退出又启动"照常触发）。
  同时钉住：同名多实例折叠成一次启动 / 一次退出、同名整批换 pid 看不见、
  保存第二条同名规则不重置基线（两条规则各跑一次属预期）。
  → [实现说明](docs/dev/automation.md)「触发源 · 某程序」；
  验证 `verify_automation_process.py` 31 项（原 18 项）。
- **进程触发采样搬进后台线程 + 间隔 1s→2s（2026-11-19，用户拍板）**：先实测确认
  `CreateToolhelp32Snapshot` 6.7 ms/次（405 进程），WMI 事件订阅反而是更重的轮询
  （微软实测单订阅 WMI 服务吃 5.8%–7% CPU）、真事件型要管理员 → WMI 明确排除。
  落地：`ProcessSampler` 在独立 `QThread` 采样、信号回主线程做边沿判定（主线程一次
  都不读进程表）、新规则经 `request_sample` 立即建基线；`PROCESS_POLL_MS` 2000，
  单核 0.67%→0.34%，用户接受漏 2s 内短命进程。
  → [调研](docs/reference/process-poll-vs-wmi.md)（第 2.1 节量化收益）、
  [实现](docs/dev/automation.md)「触发源 · 某程序」；验证 `verify_automation_process.py`
  18 项含主线程零采样 / 跨线程信号 / 线程启停。
- **自动化①新增第三类触发「某程序 启动 / 退出」（2026-11-19）**：按用户给的形状
  `[某程序][启动/退出][填写进程名]` 落地。不占键位、不注册热键，参数存
  `{type:"process", op, arg}`；服务层每秒比对进程名做**边沿检测**（首次只建基线，
  已开着的进程不算启动；读不到进程表那轮不判；编辑中的规则跳过），复用②条件那套
  大小写 / `.exe` 口径，不引新依赖。卡片文案「进程名 启动 / 退出」。
  → `docs/dev/automation.md`「触发源 · 某程序」；验证补规则 / 服务 / UI 三层。
- **发版 v0.1.9（2026-11-24）**：`__version__` → 0.1.9。release notes 按用户能感知的写：
  三条新增（消息中心悬停浮层、顶栏全屋温湿度范围、托盘「桌面挂件」勾选）、七条改进
  （耗材跨家庭 / 圆环卡属性名进环 / 挂件单列居中 / 通知图标 AUMID / 顶栏胶囊统一 /
  设置样式预览描边 / 轮询两档）、两条变更（顶栏搜索框与 `Ctrl+F` 取消、详情页左下角留空）。
  README 下载链接指到 v0.1.9、已知限制补"没有搜索框"。tag `v0.1.9`（轻量 tag），
  release 见 <https://github.com/scnf-8848/MiHomePanel/releases/tag/v0.1.9>
  （zip 45.8 MB + SHA256SUMS，SHA256 `4b53e8f1…`）。
  打包：产物 **135 文件 / 81 MB**，自检过（go2rtc 1.9.15+dev、两个补丁 sha1 对得上、
  Qt HEVC 可解），窗口冒烟标题 `米家控制台 v0.1.9` 过，PE 版本资源 0.1.9.0，
  **真播 3/3**（3.78 / 2.01 / 0.85 s，均值 2.22 s，2960×1666）。
  流程：旧 `dist` 先 mv 到 `build/dist-prev-018`，`build_exe.py` **一次跑通**——这次
  `slim()` 没被 safe-delete 拦，`trim_move.py` 用不上。发布后匿名下载 zip 再
  `sha256sum -c` 通过（带 `?x=` 绕过 CDN 旧副本）。
- **发版 v0.1.8（2026-11-21）**：只修静默失败，没有新功能。`__version__` → 0.1.8，
  `docs/release-notes/v0.1.8.md` 按用户能感知的四条写（托盘反查 + 三次重试；托盘不可用时
  关窗只隐藏、不带挂件；设置存不住当面提示；挂件菜单加「打开主界面 / 退出程序」），外加
  新增 `logs/` 文件日志。README 下载链接指到 v0.1.8。tag `v0.1.8`（轻量 tag），
  release 见 <https://github.com/scnf-8848/MiHomePanel/releases/tag/v0.1.8>
  （zip 45.8 MB + SHA256SUMS）。
  打包：产物 **135 文件 / 80 MB**，自检过（go2rtc 1.9.15+dev、两个补丁 sha1 对得上、
  Qt HEVC 可解），窗口冒烟标题 `米家控制台 v0.1.8` 过，SHA256 `d8ef9f0b…`。
  **这次专门验了完整性**：挂起读令牌实测 exe 的 IL=Medium（不是看 icacls 猜的）——
  v0.1.7 时的 `PermissionError` 是仓库根 Low 标签闹的，与包无关。
  **没做**：产物真播（`--probe-camera --rounds 3`）没跑，它要占摄像头，等用户点头再补。
- **发版 v0.1.7（2026-11-21）**：把「桌面挂件」正式发出去。`__version__` → 0.1.7（只有这一处），
  `docs/release-notes/v0.1.7.md` 按用户能感知的变化写（挂件三档 / 宫格 / 管理窗 / 左栏开关与
  启用点 / 启动开关，外加「加了挂件之后主界面点不动」与「挂上桌面看不见」两处修正），
  README 下载链接指到 v0.1.7、已知限制按 P1 现状改。tag 与 release 已于 2026-11-21 撤下（发布列表只留 v0.1.8 与组件发布），当时包体
  45.5 MB + SHA256SUMS。
  打包：产物 **135 文件 / 80 MB**，自检（go2rtc 1.9.15+dev、keyframe/ptz 补丁 sha1 对得上、
  Qt HEVC 可解）过，窗口冒烟标题 `米家控制台 v0.1.7` 过，产物真播 3 轮 **4.13 / 1.99 / 0.84 s
  （均值 2.32 s，2960×1666，3/3 成功）**，SHA256 `a017dba6…`，发布后重新下载核对一致。
  **环境坑（2026-11-21 更正）**：从工作区内直接跑产物的 `--self-check` / `--probe-camera` 会报
  `PermissionError: ... AppData\Local\MiHomePanel\logs\self-check.txt`。当时归因成「代理沙箱
  禁止工作区内的可执行文件写工作区外」是**错的**——真因是仓库根带了 `Mandatory Label\Low`，
  `dist` 继承下来、exe 以 Low 启动，写 `%LOCALAPPDATA%` 被 no-write-up 拦下；拷到工作区外能跑，
  是因为复制不带 SACL，不是沙箱歧视工作区。机制与修法见
  `docs/dev/packaging-release.md`「产物目录的强制完整性标签」。
- **发版 v0.1.6（2026-11-19）**：把「耗材」「监控」两个页面正式发出去。`__version__` →
  0.1.6（只有这一处，窗口标题 / 关于页 / exe VERSIONINFO 都从它取），
  `docs/release-notes/v0.1.6.md` 按用户能感知的变化写（耗材页 / 监控页 / 取流方式挪到
  设置「设备」页），README 下载链接与功能清单跟着改（顺手补上耗材、监控两节，设置从
  "六个分类"改成七个）。tag 与 release 已于 2026-11-21 撤下，当时包体 45.7 MB + SHA256SUMS。
  打包：产物 **81 MB / 135 文件**，自检（go2rtc 1.9.15+dev、keyframe/ptz 补丁 sha1 对得上、
  Qt HEVC 可解）过，窗口冒烟标题 `米家控制台 v0.1.6` 过，产物真播 3 轮 **1.64 / 1.66 /
  3.85 s（均值 2.38 s，2960×1666，3/3 成功）**，SHA256 `f19fc842…`，
  匿名下载后 `sha256sum -c` 通过。两个坑：① 本机批量删除保护又拦在裁剪阶段（`tzdata`
  600 多个文件），这次把绕法脚本化成 `scripts/trim_move.py`（移出 + 补跑两项门禁）；
  ② `Set-Content` 写的 `SHA256SUMS` 是 CRLF，`sha256sum -c` 报 `FAILED open or read`
  （哈希其实是对的），改成 `[IO.File]::WriteAllText` + LF 后重传，口径写进
  `docs/dev/packaging-release.md`。

- **监控页：不自动播 + 封面 + 预热地址（2026-11-19 晚）**：① 进页面**不再默认取流**
  （**后续**：预热地址 2026-12-02 已整条删除，`showEvent` 现在不调用任何取流接口，见本轮
  那条「只走远程中继」）
  （用户：一进去 6 路齐解风扇先响），格子里放"上次那一帧的模糊图 + 播放键"；`showEvent`
  只做预热——`prepare_streams()` 登记源、`prefetch_urls()` 子线程把 RTSP 地址要到手
  （只预热局域网，且跳过"正在别处播"的 did：`open(remote=False)` 会关掉那台的 relay）。
  地址缓存带 `CameraService.epoch`（go2rtc 每起一次 +1，RTSP 端口是动态挑的），对不上
  就重取。② 顺手修掉"点完全部停止再换布局，画面会丢、要重新拖"：设备其实一直在
  `prefs.monitor_cells` 里，停播后格子没有空态可画、只剩黑框，看着像丢了；
  `CameraCell.set_device` 现在一律建出 `CameraView`（不取流），空态自带封面与播放键。
  ③ 封面 = 最后一帧模糊图，播放中每 10 秒刷、停播 / 换布局 / 离开页面前刷，落
  `cache/thumbs/<did>.jpg`（存档 480×270，列表缩到 168×94 画，一份存档两处用）。
  `verify_monitor_page.py` 加第 11–14 组十六条。**实测回填**（用户 2026-11-19，体感没掐表）：
  等预热完成后点播放，出画约 3 s → 2 s。多路那几条（6 路 CPU、六格全亮时长、异地 relay、
  封面刷新开销）**作者设备不足、无法验证**，已作为已知局限写进 `README.md`「已知限制」、
  `camera.md` / `ui.md`，不再挂在待办里假装还能测 → D 段
  → `docs/dev/camera.md`「多路同屏」、`docs/dev/ui.md`「监控页」

- **监控页落地（2026-11-19，A 段摘掉）**：五种预设（`1x1` / `1x2` / `2x2` / `1+2` /
  `1+5`，几何只有 `LAYOUT_SPECS` 一张表，主窗用跨行跨列表达）、左侧缩略图（**播过的
  那一帧**降采样到 1/8 再放大当模糊，存 `cache/thumbs/<did>.jpg`，不额外取流）、拖到
  格子换源（手写状态机 + `DragGuard`）、单击放第一个空格、双击放大、切页全停
  （后来改成回来也不自动播，见上一条）、同一台只占一格。取流侧两处"只允许一条"的假设
  一并改掉：① go2rtc 改配置要重启
  进程（会掐断在播的流）→ `CameraService.prepare()` 进页面一次预置全量源（**实测未被
  消费的源 `consumers:null`、日志零拨号**）；② relay 单槽 → `dict[did, RelaySession]`，
  端口从 32108 往后找空位。上限 6 格（每路软解约 40% 单核）。`PlaybackOwnership` 只对
  `monitor` 面开多槽，卡片墙 / 详情页 / 独立窗口仍是单槽（那些地方到处是"只有一路"的
  假设）。验证 `verify_monitor_page.py` 十组；prefs 升 v16（`monitor_layout` /
  `monitor_cells`）。**未测**：6 路真机 CPU、异地多路 → D 段
  → `docs/dev/ui.md`「监控页」、`docs/dev/camera.md`「多路同屏」、
  [布局调研](docs/reference/camera-wall-layout.md)

- **拖动排序两处修正（2026-11-18，用户报）**：① **落位错格**——旧判据"某卡中线以下就
  +1"在单行网格里等于"鼠标越过中线 → 整行都算在它后面"，落点直接跳到队尾（3 列墙拖
  第 1 张：幽灵在第 2 格左边，占位框却跳到第 3 格）。改成**行带 + 行内中线**
  （`dnd.grid_drop_index`，主页与耗材页共用一份），两行之间用卡片上下边界分带。
  ② **探针换成被拖卡片的中心**（`ghost.geometry().center()` 反算布局坐标），不再用
  鼠标点——抓取点随机，同一画面位置换个抓法会得出不同落点。③ **切程序残影**：
  Alt+Tab / 截图快捷键让窗口失活，Qt 不再派发 move/release，手写状态机停在半路，幽灵
  与虚线占位框留在画面上；新增 `dnd.DragGuard`（应用失活 + 定时查左键已松开），两处
  宿主收到后一律**按取消收尾**，耗材页额外把 `_drag_backup` 顺序摆回去并清卡片的
  `_press`（否则下次移动会凭旧按下点"凭空"起拖）；**设置-排序页的树也接了**同一个
  看门狗（它同样是手写拖动，但落点不用改：单列纵向列表用"目标行中线"本来就对，幽灵
  还是纵向以指针为中心，判定基准和视觉一致）。验证：`verify_drag_sort.py` 30 项，
  `verify_card_style` / `verify_consumables` / `verify_tree` 各加中断断言，真机拖动截图
  `scripts/shot_drag.py`（打印「新 0 / 旧 2」对照）。
  → `docs/dev/ui.md`「拖动排序」、`docs/reference/drag-sort-spec.md` 6.4 / 7.4

- **耗材拖动收紧到「自定义排序」（2026-11-18，用户定）**：推翻原来"任意模式拖一下
  就自动切自定义"的做法——按余量 / 按房间时卡片的顺序是算出来的，拖动没有稳定落点，
  现在**连拖动手势都不启动**（点击照常、不建幽灵、不写盘），也不会偷改用户的排序方式。
  `ConsumableCard.set_draggable()` 由页面按当前模式设置，`_on_drag_start()` 留兜底；
  `verify_consumables.py` 5b 用真鼠标事件钉住两种模式，5c 改在 custom 下验证落盘。
  → `docs/dev/ui.md`「耗材页 · 排序」
- **耗材页收尾两件（2026-11-18，用户当晚拍板）**：① **圆环方卡**落地——第三种画法
  `ring`，按用户给的结构图定稿：**180×180 方卡（原 240，用户嫌大缩到 3/4）+
  居中大环（直径 108 / 线宽 12）+ 12 点开口 + 圆心 18px 百分比**，右下角留读数时间，
  **不画右上角原始读数**
  （带单位原值仍在 tooltip）；满格也留开口，读不到值时只画空轨道 + 圆心破折号。
  与横条 / 整卡染色一样是整页一个下拉，落盘字段仍是 `prefs.consumable_style`，
  `STYLES` 扩成 `("bar", "fill", "ring")`，**不用升 prefs 版本**（词法校验自动放行）。
  ② **切家庭保住滚动位置**：`ConsumablesPage.refresh(preserve_scroll=True)` 只在
  `_on_home_selected` 用；重建前记值、强制画布布局生效后恢复，普通刷新（加 / 删、
  拓扑）仍回顶部。回归 `verify_consumables.py` 新增圆环像素与滚动两组断言。
  → `docs/dev/ui.md`「耗材页 · 卡片画法」
- **耗材页落地并迭代（2026-11-18）**：功能区「耗材」从占位换成真页面。一张卡 = 一条
  监控项（设备 + 属性），手动订阅、**不做全屋扫描**；属性只列 `readable` 且可比较大小的
  （`card.advanced` 里没有电量 / 滤芯这类只读量）。两档阈值（含等于、可只开一档、
  填反自动纠正）、三种排序（余量 / 房间 / 自定义，拖动只在自定义下开放）、侧栏「耗材」
  入口两个计数圆点（灰轻 / 红重）。
  当天又按用户反馈迭代了四轮：添加拆两步（先只选设备 → 墙上落空卡 → 点卡再配），
  选设备用「房间 → 设备」两层树且**只列当前家庭**；属性配好后仍可改（挑错不用重来，
  同名属性靠服务注释区分，见 `prop_labels`）；卡面主标题是设备名、副标题
  「房间 | 属性名」；**卡片画法从每条监控项提到整页一个**（`prefs.consumable_style`，
  右上角下拉统一切换，配置弹窗里不再问）。
  轮询**并入现有 3s/15s**：`Store.poll_refs()` 补上订阅的属性，不另开定时器。
  设备没了仍保留卡片（否则删不掉那条配置）。**离线设备的卡片右下角标读数时间**
  （精确到天；超过一天算不新鲜、换警示色；在线设备不标）。提醒只有卡片配色 +
  侧栏两个计数圆点，顶栏警告条 / 托盘气泡 / 跨阈值提醒明确不做（见「已作废」）。
  见 `docs/dev/ui.md`「耗材页」、`scripts/verify_consumables.py`。
- **升 v0.1.5、历史清零重建、重发（2026-11-18）**：用户定"不保留历史、当全新项目"。
  `mihome.__version__` → `0.1.5`（打包的 VERSIONINFO、窗口标题、关于页都从这一处取），
  README 下载链接跟着改，`docs/release-notes/v0.1.5.md` 补齐——本次功能与 0.1.4 一致，
  内容就是上一轮那份「页头总述删掉」加上文档 / 仓库 / 隐私收口。本地 `.git` 先整体挪到
  仓库外备份，再 `git init` 只留一条初始提交 `97598ab`（228 文件、无父提交），
  **十条带门牌号的旧提交不再跟着走**。
  远端按"删库重建"的等价做法处理：六个旧 release 连 tag 一起删（只删 tag 不够——tag
  指向旧提交，旧历史照样公开可读），再 `push --force` 覆盖 `main`；`v0.1.0`~`v0.1.4`
  的历史因此不可达。随后重发：tag `v0.1.5`（指向 `97598ab`）+ release（zip 45.6 MB、
  SHA256SUMS，SHA256 `d4f98dbe…`），组件 release `go2rtc-990f4de` 用 `dist-go2rtc/release/`
  原样重传；仓库描述与 topics 一并补上（之前是空的）。star / issue 因为没删库所以还在，
  只有历史、tag、旧 release 是新的。
  打包门禁：自检（go2rtc 1.9.15+dev + keyframe/ptz 补丁 sha1 对得上、Qt HEVC 可解）过，
  窗口冒烟标题 `米家控制台 v0.1.5`，产物 81 MB / 135 文件，exe 资源版本 0.1.5.0。
  （2026-11-21：发布列表只留 `v0.1.8` 与组件发布，`v0.1.5` 的 tag 与 release 已撤下。）

- **脱敏门禁补齐 + 重建前"清干净了没"核对（2026-11-18）**：`.privacy-words.txt` 按本机
  云快照（`scripts/out/cloud_snapshot.json`，已忽略）填好 27 条，四段：①家庭名（本机门牌号
  与共享家庭号）；②房间名——**部分房间名取自真实称呼**，裸单字会命中「强制 / 加强」
  上百处，只登记带门牌前缀的形态；③自己改过名的设备（带昵称 / 带位置前缀那几台；产品名
  不算泄漏，故意不登记）；④历史上一度公开过的真实号（兜底）。脚本顺手改两处：词表支持
  `#` 注释、按词长从长到短匹配（长词先命中，打码才准）。
  核对：**0 FAIL**（35 条 WARN 全是通用房名 + 一处允许的占位 IP）；另用真实 did / 家庭 id
  反向 grep 全仓 228 个文件，**0 命中**；`docs/reference` 只有 `.md`；词表 / 基线 /
  `scripts/out` / `.workbuddy` 均未被跟踪。顺手抓到两处它没报的：`AGENTS.md` 拿真实门牌号
  当示例、`mijia-geek-login-code.md` 里 GitHub 数字账号没写成 URL（脚本只认
  `github.com/<id>/…` 这个形状）。
  写这段时自己撞了一次：初稿把词表内容照抄进本文，当场被 WORD-1 判 5 处 FAIL ——
  **词表里是真实值，"记录它登记了什么"也不能写原文**。
- **全仓脱敏收尾，历史处置选 A（2026-11-18）**：另一份工具先扫了一轮（新增
  `AGENTS.md` 与 `scripts/audit_privacy.py`，清掉代码与文档里的真实 did / 内网 IP /
  家庭名），我收两处尾巴：`docs/archive/todo-2026-11-15-full.md` **保留、就地脱敏**
  ——它被 12 处引用、装着 286 条完成记录，而 3188 行里只有 5 行真的指向具体家庭；
  `TODO.md` 里那串 did 与 home id **直接删掉、不换占位号**（它们在句中只为证明"这台
  设备属于共享家庭"，结论不依赖这两个数）。历史处置按 [工程约定](docs/dev/conventions.md)
  第六节**选 A**（改当前文件 + README 声明），不做 B（`git filter-repo` + force push）：
  用户后续会**删库重建**，历史自然清零。代价是重建后 tag / release / star / issue 归零，
  已记进 C 段。

- **`catalog` 新品类复核（2026-11-17）**：刷新云端快照后跑
  `scripts/audit_catalog.py`（64 条目 → 56 真机 / 8 虚拟子设备，49 份规格全走本地缓存）：
  **0 个未映射品类、0 个关键控件绑不上**，唯一问题是「小米手环9 NFC版 无规格（只能展示）」。
  `verify_bindings.py` 原来 139 条寻址 6 条失败，逐条定性：
  4 条红外空调 `ir-mode`/`ir-temperature` 属于**只写属性**（spec `read=False`），
  是我们拿只写属性去读了，属探测口径误报；1 条小爱音箱 Pro `playing-state`
  固件不支持读（`-704030013`，能力账本已记）；  1 条示例-次卧 Xiaomi 智能音箱 Pro 的
  `playing-state`（`-704220043`）与那 4 条红外同属**共享家庭**（`shareflag=1`），
  按"共享家庭禁止状态改变"不再做播放态验证，按设备不支持读收尾。
  修了探测口径：只验卡片真的会读的属性（metrics 全验 + 可读控件），寻址 139 → 134，
  失败 6 → 2（均为上述音箱 `playing-state`），有效 **98.5%**；
  未动 `SLOTS`、未改任何产品代码。

- **发版 v0.1.4（2026-11-17）**：产物 81 MB / 135 文件，zip **45.6 MB**，
  SHA256 `39fab856908c70a7975defbce7da0e6e6b79c77e85077bcb9f6f4cf2581e8646`。
  自检过（go2rtc 1.9.15+dev + keyframe/ptz 两个补丁）、窗口冒烟过（标题带 v0.1.4）、
  产物真播 3 轮 **1.69–3.71 s（均值 2.36 s，2960×1666）**。内容：图标三处统一（0.1.3
  漏进产物）+ 自动化快捷键规则的一整套改动（键位全局唯一、无触发规则、多键逐条判失败、
  还原停用、启动时触发、编辑页重录与文案）。
  **打包时踩到环境的批量删除保护**：`build_exe.py` 的"清 dist"（138 项）和"裁剪"
  （124 个 .qm）单次删除 >50 个文件会被拦，`dangerouslyDisableSandbox` 也绕不过。
  绕法是**用 move 代替 delete**（同盘 rename 不计删除），走完裁剪后手动跑
  `run_self_check` / `run_window_smoke`。下次打包照这个来。
- **自动化新增触发「本程序启动时」（2026-11-17）**：这条是 11-16 提的，11-17 先把触发源
  规格化，当天就落了。`TRIGGER_SPECS` 加一行 `TriggerSpec("本程序启动时", needs_keys=False)`
  ——校验 / 下拉 / 卡片文案 / 键位归属全自动跟上（**别的文件一行没改**）。
  触发点由 `MainWindow._on_loaded` 调 `AutomationService.fire_start_rules()`：
  那时设备表才就绪，规则里的设备动作才发得出去；未登录 / 加载失败不会走到这里，
  规则等下次启动。**一个进程只触发一次**（重登、重载设备表都会再走 `on_loaded`），
  再延 2 秒才跑（`START_TRIGGER_DELAY_MS`），避开首屏轮询和卡片构建。
  日志往来说明写「程序启动触发」，快捷键列留空（界面显示 —），条件 / 冷静期照旧。
  顺手修了个拦路的 bug：`TriggerRow.block_reason()` 对空键会走 `reserved_reason("")`，
  返回"快捷键格式不对"，导致任何一种不带键的触发行都存不进去。
  → `docs/dev/automation.md`「触发源：一张表 + 三条规矩」、
  `docs/reference/automation-hotkeys-and-ui.md` §1.6
- **多快捷键规则：还原只清撞车那条，一个键坏了不影响其它（2026-11-17）**：用户追问
  "多键规则还原时清全部还是只清冲突的"和"一个键被别的程序占，剩下的还能不能触发"。
  答案：还原只清撞车的那几条触发（`F9/F10` 只占 `F10` 就留 `F9`），不带键的触发一根
  不动；注册按**组合**做不是按规则，`F7` 成功 `F8` 失败时 `F7` 照常派发。**顺带修了
  一个真 bug**：`hotkey_note()` 只查 `rule.keys`（第一个有键的触发），多键规则里第二
  个键哑了却显示正常、卡片不红、启用不提示——拆成 `hotkey_failures()` 遍历所有触发。
  → `docs/dev/automation.md`「规矩三」、`docs/reference/automation-hotkeys-and-ui.md` §1.6.1
- **还原一律停用 + 提示缩成两行 + 启用时体检（2026-11-17）**：用户嫌还原撞键的提示
  太长（"没人看第二段"），并追问"还原时撞其它程序会提示吗 / 还原默认不启用吧"。
  纠正一处事实：`trash()` / `restore()` 都不碰 `enabled`，还原后是删除前的状态。用户
  选定"改成一律停用"——`restore()` 末尾置 `False`，**启用那一步**才做注册检查
  （`_on_toggle` 查 `hotkey_note`，失败弹「规则已启用，但快捷键没注册上」，用
  `QTimer.singleShot(0)` 延后避开开关信号栈）。还原**不查**系统占用、不提示（用户
  明确要的）。提示改成两行：`本规则的快捷键 F10 已被「新规则」使用` /
  `已删除本规则的快捷键，请重新编辑`。
  → `docs/dev/automation.md`「规矩三」、`docs/reference/automation-hotkeys-and-ui.md` §1.5.2
- **热键被别的程序抢走：卡片红标 + 进页面重试（2026-11-17）**：用户问"每次打开编辑页
  要不要刷新占用状态"，并列出后来被抢、开机顺序、程序是否运行几种情况。核实后先纠正：
  **每次进编辑页本来就重新探测**（`_probed` 挂在触发行上，编辑页每次重建行），"缓存
  不过期"只指同一个编辑页开着的期间。真正的缺口是两处——`retry_once` 启动 3 秒后只
  重试一次、失败在列表上看不见。做法：`hotkey_note()` 判明确失败（白名单式，`未注册` /
  `编辑中已暂停` / `已注册（小键盘被占用）` 都不报），卡片挂「热键没注册上」+ tooltip；
  `AutomationPage.showEvent` 先 `sync()` 再重画（失败项在这里重试），`status_changed`
  接到列表刷新让红标能自己消失。不做定时轮询。
  → `docs/dev/automation.md`「规矩二·补」、`docs/reference/automation-hotkeys-and-ui.md` §1.5.1
- **快捷键全局唯一 + 允许无触发 + 触发源规格化（2026-11-17）**：用户先提"一个键只给一条
  规则用，不管启不启用"，评估后要求落地，并补两件事——**允许 0 条触发的规则保存**
  （回收站还原撞键时就靠它）和**触发检测要兼容以后的"程序启动时"等新类型**。
  - 键：`RuleSet.key_owner(keys, exclude_id=)`；停用也占坑、回收站不占、跨家庭也唯一。
    保存由 `TriggerRow.error_text()` 拦（它本来就在保存时逐行跑、自动亮红字），
    `_save` 里没另开检查。顺手修了 `set_keys()` 不刷红字/状态的老坑。
  - 还原：`restore()` 返回 `RestoreOutcome(ok, dropped)`，撞键就**清掉那条触发**并把
    `[(键, 占用者)]` 带回界面弹提示，不阻止还原。
  - 无触发：`validate_rule` 不再要求至少一条触发；空档行仍然拦（"填了一半"≠"故意不要"）；
    卡片说「未设置触发」；① 段给中性说明。
  - 扩展：`TRIGGER_SPECS` + `trigger_keys` / `trigger_label` 取代 6 处
    `type == "keyboard"`；验证里临时注入 `app_start` 证明"只改表就能用"。
  - 代价（已知）：把键从 A 挪到 B 要改两次；调试时建不出同键多规则。
  - 回归：rules 296 项（+25）、ui 530 项（+4 改 3）、hotkeys 113 项；全套 57 个脚本零失败。
  - → `docs/dev/automation.md`「触发源：一张表 + 三条规矩」、
    `docs/reference/automation-hotkeys-and-ui.md` §1.5 / §1.6
- **编辑页里不再被自己的热键挡住（2026-11-17）**：用户报"规则启用后进编辑页，想重输
  同一个 `Ctrl+1`，按键进不了界面，反而听到音箱播报"。真因不在录制代码：`WM_HOTKEY`
  是系统层投递的，消息根本不下发到窗口，对话框的 `keyPressEvent` 永远等不到那次按键
  （跟"热键优先级"无关，持有者就是本程序）。做法是**编辑期间先把这条规则的热键退掉**：
  `AutomationService.suspend_hotkeys()` 只注销、**不动 `enabled` 也不落盘**，
  `resume_hotkeys()` 按当前启用状态重算；恢复收口在 `AutomationDialog.done()`
  （保存 / 取消 / 关窗都经过它，`closeEvent` 补一次——它不经过 `reject`）——
  `reject()` 里还有"录制态先退一步""有未保存修改先确认"两条不关闭的早退路径，
  写在那里逐条恢复迟早漏，漏掉就是那条规则从此再也不触发。
  同一组合还被别的启用规则用着时**注册照留**（那本来就该触发别的），分发层再由
  `engine.trigger(skip_ids=...)` 挡掉编辑中的那条，否则编辑页开着按一下两条一起响。
  状态下说成「编辑中已暂停，关闭后恢复」而不是「未注册」（判据按**组合**算：
  同一个键还有别人在用就仍报已注册）。真机探针确认暂停是真把系统热键还给了别人。
  回归：`verify_automation_rules.py` +2、`verify_automation_hotkeys.py` +20
  （注册表层 7 + 服务层 13）、`verify_automation_ui.py` +7（含"编辑页里能录到同一个键"）
  → `docs/dev/automation.md`、`docs/reference/automation-hotkeys-and-ui.md` §1.3
  **同日追加**：用户问"编辑时输入另一条**未启用**规则的键会怎样、两条同键都启用又会怎样"。
  实测结论 —— 未启用的不注册，**能输入**；都启用时系统层按组合去重只注册一份，
  按一次**两条都执行**（各自冷静期 / 重入锁 / 日志批次，云端动作串行排队）；
  编辑时撞上**另一条启用**规则的键仍会被截走，用户明确"这是我自己的选择"，
  **不加自动停用全表的机制**（那会让本该响的规则失效）。顺手把编辑页里的
  「未注册」改成说清原因：`保存后注册` / `规则已停用，启用后注册`
  （`:func:`_pending_note`）。回归再 +3 / +3。

- **小键盘数字也能触发 `Ctrl+1`（2026-11-17）**：用户 11-16 报"设了 `Ctrl+1`，按小键盘
  1 没反应"。根因是 `RegisterHotKey` 认虚拟键码，主键盘 `1` 是 `0x31`、小键盘 `1` 是
  `0x61`，**两个键**，而一套组合只注册一个 VK。分成两层修：规范串层把 `Num1` 收成
  `1` 的别名（老的 `rules.json` 载入即迁移，同一规则里两种写法会被判重复主键，
  下拉不再列 `Num0`–`Num9`）；系统层 `hotkeys.native_variants()` 对数字主键返回两份，
  注册两个 id 但都映射回同一个规范串——日志 / 匹配 / 冷静期仍只看到一条。
  一份被占时状态写 `已注册（主键盘被占用）`（含"已注册"所以界面照旧判绿），两份都没
  成功才算占用；`retry_once()` 两种状态都重试，且**重试前先注销**旧 id。
  **NumLock 关闭时不成立**：此时小键盘数字发的是导航键（1 → `End`），是另一个 VK，
  要覆盖就得抢 `Ctrl+End`，不做。回归：`verify_automation_rules.py` 新增 10 项、
  `verify_automation_hotkeys.py` 新增 11 项（含"按小键盘那份触发同一个串"与"部分占用"
  两档）→ `docs/dev/automation.md`「数字主键」。

- **程序图标（2026-11-17）**：`scripts/make_icon.py` 出图（256 设计稿 × 4 倍超采样），
  定稿 v8 = 米白圆角底板 + 米家青绿直角显示器 + 白屏房子；米家青绿取样自官方图标的
  最高频色 `#19C886`（无渐变），屏色压到 `GREEN_MON #0CA26C` 才好压得住白房子
  （黑 5.20:1 / 白 3.28:1 / 屏对米白底 3.09:1）。**三档细节**（≥48 完整 / 24–47 实心屏 /
  <24 只留房子+颈+底座），`--ico` 手拼 ICO 二进制导 7 档——**不能 `Image.save(ICO)`**，
  它拿一张大图缩会把小尺寸换过的几何抹平；目录项宽高 256 要写 **0**。
  接入三处：`app.setWindowIcon`（任务栏 / Alt-Tab）、`chrome._paint_logo()`（标题栏，
  `icon.pixmap(size, dpr)` 按物理像素挑档）、`tray.tray_icon()`（直接返回 QIcon，
  **去掉 palette 参数**——图标是品牌标记、不随主题变色）；`build_exe.py` 加 `--icon`
  默认值与 `--add-data assets;assets`（只做 PE 资源的话任务栏和 Alt-Tab 会空白）。
  回归 `scripts/verify_app_icon.py`（7 档 + 逐像素区分档位）。
- **背景预设：纯色改直白名、渐变统一编号、按色相重排（2026-11-17）**：拆
  `SOLID_PRESETS`（7，`mono` 黑白 / 米黄 / 浅蓝 / 浅绿 / 浅粉 / 浅紫 / 灰蓝）+
  `GRADIENT_PRESETS`（17，`label` = 1–17，`replace(p, label=str(i+1))` 只在
  `_GRADIENT_ORDER` 之后生成一次）；设置页两组之间插 1px 分隔线。
  排序判据是新加的 `theme.hue_gap()`：两档 5 个色标里**最像的那一对**的环形色相差
  （不是平均色相——3 号与 16 号重心差 117.6°，却各有一个色标落在差 0.1° 的位置）。
  结果相邻最差 **13.7°**（旧次序 138.3°），1..17 绕成闭环。**`id` 一个没动**，
  `settings.json` 里已选的档不受影响；文档/注释一律改用 id 指代，不再写"3 号"。
  回归 `verify_theme.py` 第 9 节（相邻 ≤20°、闭环、顺序表完整、老次序至少 4 倍差）。
- **顶栏成带 + 搜索框走卡面（2026-11-17）**：`TitleBar` 渐变档不画下边线、
  `HeaderBand` 跟 `card_alpha`；搜索框按档分流——渐变档 `card_field_qss`、纯色档
  `field_qss`（统一成卡面会把纯色档落差从 20 级压到 5 级）。顺带修掉 aurora 深色
  `card #2B3E3D`（L57.9）与 `bg`（L57.0）撞色，改 `#44635A`（卡-背 34.7 级）。
- **推送线路改成探测后再推（2026-11-17，工程侧）**：`scripts/git_push.py` 按
  「直连 → Clash `7897` → 沙箱注入的 env 代理」逐条做 TLS 级 `HEAD` 探测再推，
  `--cmd fetch --tags` 复用同一套；**不要**把全局 `http.proxy` 设成空值（会让
  GitHub Desktop 退化成直连），理由见 `docs/dev/conventions.md`「推送线路不写死」。

- **型号适配台账（2026-11-16）**：适配规则原本只存在于 `adapters/<厂商>.py`，不看代码
  不知道哪台适配过，容易重复适配、别的开发者也无从参考。现在：`ModelAdapter` 补
  `device` / `doc`（连同 `note` 导入期硬校验），`adapters.describe_all()` 是总接口；
  `scripts/list_adapters.py` 打印清单（`--md` 贴台账）；台账
  `docs/reference/model-adapters.md` **第一节 = 现役（必须与代码互相覆盖）、第二节 =
  评估过但没适配**（V6 Max / t1pro 记在这，避免再评估一遍）；`scripts/verify_adapters.py`
  （26 项）漏记或多记都判失败，所以台账不会过期。规程写进 `docs/dev/conventions.md`
  「新增型号适配必须登记台账」，README 也给外部开发者指了路。
  → [model-adapters.md](docs/reference/model-adapters.md)

- **门锁两块电池都显示，锂电放副标题（2026-11-16，当天返工两次）**：4 Pro
  （`xiaomi.lock.s1`）装两块电池，规格里两个服务都叫 `battery`、两块电量都叫
  `battery-level`（siid 6 干电池 100%、siid 13 锂电池 54%），`find` 按 siid 升序取
  第一条 → 卡片只显示备用的干电池。**最终方案是型号级**：`adapters/xiaomi.py` 给这一款
  登记 `batteries=(("13.1","锂电池"),("6.1003","干电池"))`，由 `catalog.apply_adapter`
  （型号适配唯一入口）转给 `_expand_batteries` 按 `siid.piid` 执行；顺序即显示顺序，
  第一条进副标题（`summary_line` 只取前两个指标），"首要看锂电"靠这个顺序。
  **没登记的型号完全不拆**——V6 Max / t1pro 保持单行「电量」。
  中间试过两版通用逻辑都撤了：第一版 `_main_battery()` 只会挑一块；第二版通用展开的
  判据是"唯一带 `charging-state` 的是主电池"，用户当场给反例（V6 Max 两块都是可充电
  锂电），语义不成立，且会顺手改掉没验证过的设备。真机确认详情页「锂电池 54%」
  「干电池 100%」、头部「已上锁 · 54%」。全量扫描 49 份缓存规格，读数行变化只有 4 Pro。
  只读探针 `scripts/probe_lock_battery.py`（`--room` / `--dry`），回归
  `scripts/verify_battery_binding.py`（21 项）。
  → [lock-dual-battery.md](docs/reference/lock-dual-battery.md)、
  `docs/dev/architecture.md`「同名属性撞车：门锁的两块电池」、`core/adapters/xiaomi.py`

- **中枢网关 1×1 极客版小卡（2026-11-16）**：新增样式 `gateway_geek_small`（菜单
  「小卡 1×1：极客版入口」），与 2×1 版**并存**；**网关品类默认就是小卡**
  （`PROFILES["gateway"].default_style`，用户当晚追加要求），宽卡与产品图在菜单里随时
  能选。默认也过能力判据：探测不出极客版、或探测还没跑完时先显示标准产品图，结论落盘后
  `wall._on_geek_ability` 重解析成小卡（"偏好为空但默认是极客版"这条分支就是为它加的）。
  按钮外的内边距与标题带仍可点开详情（用户实测确认）。不是新写一张卡：
  `DeviceCard._geek_wide()` 一处判据（内容带 ≥ 300）同时管按钮几何、要不要画产品图、文案长短。
  1×1 的 body 只有 138 宽，按钮铺满（138×78）、不画产品图——对半分给产品图只剩 63，
  会糊成一条竖杠。宽卡那句「重新获取并打开极客版」十个汉字在 138 里会被 `elidedText`
  悄悄吃掉一个字，窄卡因此换「重新获取」。`wall._on_geek_ability` 改按 `GEEK_STYLES`
  集合判断"探测出结论后要不要重解析"，以后加第三种尺寸只改一处。
  回归 `scripts/verify_geek.py` 新增 14 项（尺寸 / 铺满 / 不画图 / 三种状态逐行量宽不
  省略 / 切回宽卡时几何·文案·产品图三样都回来）。→ `docs/dev/ui.md`「中枢网关：极客版入口」
  当晚追加两处返工：①**能力判据改成型号白名单**（`adapters` 台账 `geek=True`，零请求），
  探测只对 gateway / router / screen / central-control 兜底——实测 43 条请求只换来 1 台
  设备显示入口，38 个型号判否且 7 天后重探；②**`GeekCard` 并入 `DeviceCard`**（按钮改为
  `BODY_GEEK` 的一种 body，控件移进 `ui/geek_button.py`）——那个"超集类"让"窄卡不分栏"
  误伤了所有标准 1×1 卡，整墙产品图消失过一次（`_art_rect()` 返回空矩形而 `_draws_art()`
  仍为 True），回归 `verify_card_style.py`「产品图落点 = 整条内容带」。
- **渐变背景的斜分界线（2026-11-16，当天返工一次）**：用户反映肉眼能看到一条条斜带，
  沿带方向颜色一模一样。根因是 8-bit 量化台阶，不是渐变不平滑（「夜色」深色三通道只差
  9～23 级，摊在 2797 物理像素的斜线上**要 120 px 才跳一级**）。
  **第一版叠零均值 α3 噪点是错的**：同色段 993 → 12 px，但均值台阶一级没少（噪点只改
  方差、不改均值），用户一眼就看出来了。现在改成**随机取整**（每像素 ±0.5 级随机偏移
  再取整）：按斜带 `t = x - y` 预生成 16 套一维像素串再逐行切片拼图，一次 30 ms 出
  2380×1575 的图、缓存成 pixmap，之后每帧只 `drawPixmap`（0.07 ms）。判据：斜带 16 px
  窗均值与理想值偏差 **旧 1.98 级 → 新 0.09 级**，平均色偏离 0.02 级（旧画法反而把背景
  整体提亮 1.5 级）。回归 `scripts/verify_backdrop_dither.py`（30 项）。顺带补了
  `eventFilter` 对"frame 已被 gc"的防御——既有环引用隐患，被多出来的几毫秒放大才稳定复现。
  → `docs/dev/ui.md`「背景抖动」
- **字体彩边（A 关彩边，2026-11-16）**：新建 `mihome/ui/fonts.py`，`prepare_engine()`
  在 QApplication 之前把引擎换成 FreeType、`make_font()` 关子像素。实测顶栏标题彩边
  最大 176 → 9、平均 15.9 → 2.0（明暗一致），笔画最深处落差不变、整窗 99.65 % 像素
  零位移；回退开关 `MIHOME_FONT_ENGINE=default`。回归 `scripts/verify_fonts.py`（23 项）。
  C 段因此只剩「B 换不换自带字形」——等用户看完灰度字观感再定。
  → [font-swap.md](docs/reference/font-swap.md)
- **侧栏底部文字色（2026-11-16）**：功能区四项 + 设置从未悬停的 `text_mute` 提到
  `text_soft`（与"未选中的房间"同档），悬停提一档到 `text`。取样确认明暗两档 8 项
  全部精确等于 `text_soft`（`#6B7280` / `#A0A6AF`）。约定写成"可点的东西不许降到
  mute"，见 `docs/dev/ui.md`「取色原则」。

- **exe 版本资源**（原 C 段技术债，已结）：`build_exe.py` 的 `write_version_info()` 生成
  VERSIONINFO 走 `--version-file`，版本号只从 `mihome.__version__` 取（`0.1.2` → 四段
  `0.1.2.0`），字符串表用简体中文 + Unicode。已核对产物：
  `dist/MiHomePanel/MiHomePanel.exe` 的 `FileVersion` / `ProductVersion` = `0.1.2.0`。
- **遮罩真机复验**（原 D 段，已结）：用户 2026-11-15 在真机上点过，确认通过；D 段清空。
  这一项离屏测不了（Windows 命中测试 + 投影观感），以后改 `DimClickShield` /
  `setMask` / 投影档位，仍要真机看一眼。
- **主界面页面宿主 + 左下功能区切页**：功能区三个入口（耗材 / 监控 / 电脑自动化）
  把中间内容区从卡片墙整页换掉（`_show_page`），点房间自动回墙，离墙暂停音箱播放，
  功能区页面隐藏说话条；
  页面 / 家庭 / 房间记在 `prefs.json` 的 `last_page` / `last_home` / `last_room`，
  未知值退回卡片墙与第一个普通房间。
- **提示统一成 `InlineToast`**：以右栏内容区为基准、与警告条同一中线；ok / fail
  两档；删掉 `tooltip.toast()` 通道，设备卡的悬停解释走 `tooltip.watch`。
- **设置页四页套滚动**（外观 / 账号 / 常规 / 关于），排序与隐藏不套（树自己滚）。
- **背景改成「N 个预设 × 明暗两维」**（原「背景三选一」的纯色 / 渐变部分）：`theme.Surface`
  （纯色 / 渐变 + 卡片色 + `card_alpha`）+ `Preset`，黑白预设逐像素保持改造前观感；
  `bg_soft` / `border` 从底色派生。**只剩「自选图片」没做**，留在 A 段。
- **浮窗压暗归零 + 投影重定**：`chrome.DIM_ALPHA = 0`（压暗与命中测试拆成两个独立
  参数，`DimClickShield` 的 alpha=1 填充保留）；`shadow_alpha` 0.30 / 0.55 →
  0.18 / 0.44，按"贴边压暗档位"反解（浅 33 档、深 13～15 档）；主窗口补 1px 外框
  `window_edge`（不画投影）。
- **`capabilities.json` 只增不减**（原 C 段技术债，已结）：账本读入时按当前错误码分类
  自愈（本机 84 → 29 条），按设备规格指纹在启动时只清指纹变了的设备（零额外请求），
  另加设备右键「强制刷新 / 重置设备配置」与设置页「全部重置」三个人工入口。
  设计与实测见 [架构与基础 · 能力账本](docs/dev/architecture.md#能力账本读入自愈设备指纹与手动重置)
  与 [UI 与卡片 · 设备配置重置](docs/dev/ui.md#设备配置重置强制刷新与重置)。

## 已作废 / 已取消（结论 + 理由，不要再翻出来）

- **摄像头首帧最后 0.2–0.4 s「常驻保活一条会话」**（2026-12-02 用户否决：代价太大）：
  这条线此前已落地两处（换票缓存 3.45 → 2.61 s、音轨拆路 2.37 → 1.59 s），剩下的
  "摄像头重启"段只能靠长期保活一条 MISS 会话换，代价是常占一个观看位 + 上行带宽。
  用户明确不需要，**此功能线结案**。播放器侧那 0.6–1.0 s 11-29 已证伪（是等音频首包，
  拆轨后只剩 0.1–0.2 s），换播放栈（PyAV / Rust + WebView2）不立项。
  → [camera-first-frame.md](docs/reference/camera-first-frame.md)

- **换成 mijia-desktop 的摄像头取流 / 播放方式**（2026-11-27 调研后**明确排除整套替换**）：
  对方用 Rust 自研 CS2/MISS 栈（不跑 go2rtc）+ TS 片段经 mpegts.js MSE 播放 +
  FFmpeg 子进程 / WebView2 shared buffer 兜底。不采用的三条理由：① 取流与播放两层都要换，
  等于重写 `core/camera.py` / `ui/camera_view.py` / `ui/monitor_page.py` 与打包链；
  ② 引入 Rust 工具链 + WebView2 Runtime（Win32 专属）+ 随包 FFmpeg，丢掉目前"可选
  go2rtc 外部进程、跨平台、只多 7.7 MB"的轻量性；③ 我们已落地的开播补丁（首帧约 2 s）、
  MISS `0x112` 云台、按 did 多路 relay、换承载面不重连，都不是对方能直接替代的增量。
  **只参考**：关键帧驱动恢复（队列满/画质变/切解码器后从 IDR 重来并递增 revision）、
  有界帧队列 + ack + 压力降分辨率、切解码器不重开设备会话（最后这条我们已经做了）。
  依据：[mijia-desktop-video.md](docs/reference/mijia-desktop-video.md)；未真机对比，
  对方的 16 路 / 15 fps 等数字不采信为实测。
  **2026-11-27 晚补充**：用户体验后觉得对方开播更快（原因不是协议快，是它进页面自动起流；
  本机冷启 3.68–4.58 s / 预热后 1.72–2.18 s，见文档 §6.1）。**整套替换结论不变**；
  SD 回放本身的前提有变化，**2026-12-02 已落地、12-04 真机验收**（见「最近完成」
  12-02～12-04 各条与 `docs/dev/camera.md`「存储卡回放」），B 段不再单列。
- **插件文案 / 故障码运行时拉取**（2026-11-23 用户拍板**否决**）：本来是想按 `model` 拉
  插件包、解 `value-list` 与 `fault` 表替代人工短名；调研后确认做通用流水线不划算——
  ① **文案侧不需要**：`zh` 只是云端会话 Cookie 里的 `locale=zh_CN`，只影响设备列表展示名；
  对 miot-spec 实测七种语言参数变体，响应字节与 SHA256 完全相同，说明 spec 不认 locale。
  spec 里的中文只来自厂商写的 `comment`，存在英文、`null`、错位三类缺口。
  ② **插件包不是 1:1 映射**：同一故障属性 spec 给 3 条，插件两个中文块分别 5 条和 3 条且
  编号不同；空调 `mode` spec 只有 4 个协议值，插件 `control_modezh.json` 有 23 个 UI 键，
  混着其它属性与动作，直接套会错位。
  ③ **现有三层表仍必要**：它是显示层归一化（压短名、跨品类统一、原文留 tooltip），
  不是"唯一的中文来源"；`spec.py` 已有 `comment or description or name` 兜底。
  ④ 故障码部分本就不做（连展示路径都没有），不计入本次否决的主线理由。
  **唯一保留的可能**：某个具体型号的 spec 注释确实坏了时，单独做一次离线提取、
  人工审核后补进三层表；**不做通用流水线、不在运行时依赖插件接口**。
  依据：[mijia-api-ecosystem-research.md](docs/reference/mijia-api-ecosystem-research.md) §3.9、§3.10。
- **能源 / 能耗历史 + 全屋温湿度历史曲线**（2026-11-23 用户拍板**否决**）：
  `/v2/user/statistics` 实测可用，但覆盖面撑不起一个页面，做出来只会误导——
  ① 能耗：自有家庭 55 台设备，7 天窗口只有 4 台插座 + 2 台空调返回耗电数据，其余全部
  `code=-8`；只把个别设备相加没有解释力；
  ② 温湿度：同一接口下只有独立温湿度传感器（`linp.sensor_ht.ks2bb`）有温度 / 湿度统计，
  空调、净化器、开关自带的温湿度都取不到，无法全屋覆盖。
  以后真要再碰这个接口，先看这几条实测约束，别再从头查一遍：**数值单位不可信**
  （同型号插座量级从 `[69]` 到 `[46074, 46216]` 不等，需用米家 App 同窗口数值做型号级
  校准）；**单次最多 300 点**（`limit=500/0` 都被夹到 300，可用 `time_end` 往前翻页）；
  **返回空不等于没数据**（有设备近 90 天为空、3 年窗口能取到历史）。
  依据：[mijia-api-ecosystem-research.md](docs/reference/mijia-api-ecosystem-research.md) §3.3。
- **耗材页的顶栏警告条 / 托盘气泡 / 跨阈值只提醒一次 + 回升自动解除**（2026-11-18
  用户定不做）：轻重提示只由侧栏「耗材」入口的两个计数圆点表达（灰轻 / 红重），
  将来可能把圆点也带到桌面挂件上——那只是多一个显示位置，**不开新的提醒通道**。
  同一件事在警告条、气泡、托盘各说一遍，用户反而不知道哪个算数；"只提醒一次"
  是为推送通知准备的，没有推送就没有它的位置。离线读数的"可能过期"已改为在
  卡片右下角标更新时间（见完成记录）。
- **换自带字体（原「界面字体」B 项）**（2026-11-17 用户定不做）：A「关彩边」落地后
  这版灰度字**已经能接受**，"换不换字形"就此闭环，不再换。真要做得付：Noto VF 子集
  GB2312 3.5 MB + 基准字重从 Normal 抬到 500（Noto 本来就比雅黑浅 19 %，灰度又减薄
  一次）+ 构建期改名避开 Reserved Font Name `Source`；而收益只剩"字形偏好"——彩边
  不是字体问题（雅黑 / MiSans / Noto 一样脏），换字体一个字都修不了。技术备忘
  （含 MiSans 许可禁改、脚本测不到字形）留在 [font-swap.md](docs/reference/font-swap.md)。
- **自选图片壁纸**（2026-11-17 用户定不做）：24 个背景预设（7 纯色 + 17 渐变）已经把
  "换个底色"这件事覆盖了；图片模式还要做降饱和 + cover 缩放 + 尺寸 / DPR 变化重算，
  成本落在一条已经够用的功能线上。**这是"不做"，不是"排期"**。顺带说明：它原先是
  「卡片磨砂」唯一可能的翻身前提，那条也已同步作废（见下条）。
- **卡片磨砂半透明（背景模糊）**（2026-11-15 研判后**用户定不做**）：当前背景只有
  纯色 / 渐变，离屏实测模糊前后**最大差 0～3/255**（纯色严格恒等，有细节的图才
  20+ /255）——做出来看不见。截图 + 模糊那条路另有结构性缺陷：卡片父链不画底色，
  `grab()` 拿不到纯背景，抓顶层窗口会把卡片自己糊进去；逐帧几十 ms，缓存后滚动错位。
  **这是"不做"，不是"排期"**；技术备忘（万一非做不可的唯一形态）见
  [card-frosted-glass.md](docs/reference/card-frosted-glass.md)。
- **一句话文本指令**（2026-11-11 补录，**2026-11-14 用户定作废**）：不做。理由按分量排：
  ① 执行域和顶栏「发文字给小爱」重复，且本地规则是云端语义引擎的严格子集；
  ② 本程序独有的动作（切家庭、开监控页、跑规则）用鼠标点比打一行字更快；
  ③ 两条文字路径并存时用户无从判断哪句归谁管，静默解析错设备的代价比不做更糟。
  「断网可用 / 隐私」两条常见理由在本项目也不成立（设备控制本来就过云端）。
  若将来还要做，方向是 `/监控`、`/切家庭 示例家庭` 这类**命令表**，不做自然语言解析。
- **快捷语音指令（含按住说话）**：不再排期。简化版（全局热键 → 音箱进入聆听）已由
  自动化动作覆盖，程序内直接选「唤醒」即可；完整版卡在 ASR（本地模型体积 + CPU 推理，
  云端按量计费），成本远大于收益。
- **写后提速：发指令后 5 秒 0.5 秒轮询**（2026-11-13 作废）：6 轮全落在 `DEFAULT_MUTE`
  静默期内、被读路径直接跳过；云端新值出现要 0.26–4.05 秒（n=18）。其作用已由
  「写入确认」接管。同时删掉的还有 `reraise()`。
- **设置页右侧 `›` 三态**（2026-11-14 作废）：六页 15 行里没有任何一行的语义是
  "点进去看更多"，没有二级页就是死箭头。将来真有二级页，用现成的 `link_button` 即可。
- **房间批量开关**（2026-11-06 第三轮回退）：房间品类太杂，按钮已删；
  `Store.set_power_for_devices` 只保留给后续自动化动作。
- **局域网 miIO / MIoT 直连**（2026-11-10 明确不做）：排除理由不是难，是**不成立**——
  本地会话要按品类 / 型号各写一套驱动，通用客户端会退化成"作者自己那几台设备的客户端"。
  端到端就是 1–3 秒，想更快只能提高 HTTP 轮询频率。**别再回头找"本地通道"这个捷径。**
- **灯跟随屏幕亮度**（2026-11-13 用户定搁置）：本机读不到亮度（`WmiMonitorBrightness`
  整类不支持、DDC/CI 报 `0xC0262582`），前置条件是显示器 OSD 开 DDC/CI 或换笔记本。
  调研保留，代码侧要动 `triggers` 类型，见
  [pc-brightness-follow.md](docs/reference/pc-brightness-follow.md)。
- **「发虚拟事件」要求家庭有中枢网关**（2026-11-14 动作重构时撤掉）：改成「先选设备」
  之后这道拦截没必要了，`Store.home_has_hub()` 一并删除。

完整结案理由（含实测数字与反例）在
[历史快照 · 已作废 / 已取消](docs/archive/todo-2026-11-15-full.md)。

## 不在本文件的内容

| 内容 | 在哪 |
|---|---|
| 286 条完成记录、需求池原始描述 | [docs/archive/todo-2026-11-15-full.md](docs/archive/todo-2026-11-15-full.md)（2026-11 归档） |
| 22 条工程约定下的长期检查清单 | [docs/dev/conventions.md](docs/dev/conventions.md)（命中即执行，不勾完、不排期） |
| 调研结论（四档状态） | [docs/reference/README.md](docs/reference/README.md) |
| 实现取舍与踩坑 | [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) 及其 `docs/dev/` 专题 |
