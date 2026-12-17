# 带猫眼的门锁能不能当摄像头取流（2026-12-14 实测）

> **状态：已落地（2026-12-16，仅详情页）**。一句话结论：**能**。可视门铃类门锁走的就是
> 摄像头那条链路——云端 `miss_get_vendor` 照发授权、relay 照握、go2rtc 的 `xiaomi://` 照解，
> 实测拿到 1984×1984 / 15 fps 的 HEVC 实时画面。**不需要新协议，也不需要改 go2rtc**；
> 落地口径 = 规格带视频服务的门锁在**详情页**出画面区块（不建云台），录像回放走
> **云端事件**（独立窗口，不占观看位）；监控页 / 卡片墙 / `is_camera()` 不接，见 §4。

## 1. 规格层：怎么认出「这台锁有画面」

判据不是品类（品类都是 `lock`），而是**服务列表**：

| 型号（公开信息） | 规格 URN 尾段 | 视频相关服务 | 能取画面 |
| --- | --- | --- | --- |
| `loock.lock.401`（鹿客 V6 Max，带猫眼） | `lock:0000A038:loock-401:2` | `video-doorbell`(siid 7) + `p2p-stream`(siid 9) + `motion-detection`(siid 8) + `ai-detection`(siid 14) | **实测能** |
| `xiaomi.lock.s1`（小米智能门锁 4 Pro） | `lock:0000A038:xiaomi-s1:3` | `door-lock-camera`(siid 17，21 个属性 + `wake-up` 动作)、`doorbell`(siid 7 / 21) | 未实测（本机没开实时画面） |
| `loock.lock.t1pro`（小米全自动智能门锁 Pro） | `lock:0000A038:loock-t1pro:1` | 无（只有 `device-information` / `lock` / `battery` / `door`） | 结构上不可能 |

要点：

- `p2p-stream`（云端中文名「P2P视频流」）是**空服务**，只有 `iid 9`、零属性零动作——
  它就是个能力标记，见到它基本等于"这台设备可以被 P2P 拉流"。
- V6 Max 的 `video-doorbell` 里有两个开关值得记：`on`（移动侦测/录像开关）、
  `eco`（**实时画面始终开启 / 发生事件时开启**）；`status` 的注释直接写着
  「省电模式下的设备在线状态」。省电档下按需唤醒，是这类设备"偶尔连不上"的正常来源。
- 4 Pro 的 `door-lock-camera` 更直白：`mode`（0 实时监控 / 1 标准 / 2 省电 /
  3 自定义）、`live-video-streaming`（实时画面）、`live-video-valid-time`
  （1–5 分钟）、`live-video-enable-time-period`（开启时段）、`wake-up` 动作。
  用户说的"我的 4 Pro 没开启实时画面"就落在这两个属性上（`mode` 不在实时档 /
  `live-video-streaming` 为假）。**本轮只读规格，没有对这台锁做任何写入或实测。**
- **4 Pro 的联网是事件驱动的**（2026-12-15 用户实测）：非实时档位下门锁**不连 Wi-Fi**；
  即使在 App 里手动切到实时档，也不会立刻出画面——要先有一个外部事件（门口有人经过、
  按门铃）触发它联网，之后才持续在线、能拉流。所以"写 `mode=0`"并不等于"立刻能看"，
  产品里做只读接入时**"档位对不对"不够，还得看"此刻是否在线"**。

## 2. 实测链路与数字（2026-12-14 23:4x，V6 Max）

和摄像头完全同一条：

```
miss_get_vendor（云端拿 P2P 授权）
  → relay.RelaySession（本机 UDP 桥，handshake 连 TUTK 中继）
  → go2rtc 源 xiaomi://<uid>:CN@127.0.0.1:<relay端口>?did=…&model=…&channel=0&subtype=0
  → rtsp://127.0.0.1:<rtsp端口>/cam_<did>
```

| 环节 | 实测 |
| --- | --- |
| `miss_get_vendor` | 成功；`vendor=4`（`cs2`）、3 个中继服务器、`p2p_id` 17 字符、有效期按云端 `expires` 折出来约 15 天 |
| relay 握手 | 0.98–1.09 s（`relay=(110.43.39.x, 29702/26446)` 这类中继地址） |
| go2rtc 换票 | 896 ms（日志 `xiaomi: warm ticket <did>|127.0.0.1:<port>`） |
| 首帧 | **2.77 s**（从 `player.play()` 起算，含换票与等 GOP） |
| 码流 | HEVC Main / yuv420p / bt709，**1984×1984**、15 fps；22 秒 313 帧（≈14.2 fps） |
| OSD | 画面左上角自带「LOCKIN 鹿客 + 年月日时分秒」，与真实时间同步（证明是直播不是缓存帧） |

方画幅 + 鱼眼（猫眼镜头），画面是门外走廊/门厅；`image-distortion-correction`
属性就是给这种画面做畸变矫正用的。

## 2.1 4 Pro 非实时档实测：云端直接拒绝，走不到拨流（2026-12-15 02:0x，只读）

当时状态（只读属性，`datasource=1` 是云端缓存）：`mode=3`（自定义档，
`17.16`）、`live-video-streaming=false`（`17.23`）、`on=true`（`17.1`）、
`live-video-valid-time=1`（`17.11`，1 分钟）；`mode` 上次变化在约 2.5 天前、
`live-video-streaming` 约 108 天前（≈ 从来没过）。

| 步骤 | 结果 |
| --- | --- |
| 设备清单 `isOnline` | `true`（云端清单口径；低功耗设备的心跳 / BLE 网关也算，**不等于 Wi‑Fi 在线**） |
| 读 4 个属性 | `code=0`，回的是缓存旧值（`updated_ago` 以天计；离线设备也回 `code=0`） |
| `miss_get_vendor` | **拒绝**：`code=-106`、`message="rpc response code error"`，0.17–0.21 s 返回 |
| relay / go2rtc / 播放 | 没走到（拿不到 `p2p_id` / `init_string`，无从拨起） |

结论：非实时档时不是"能拨但没画面"，而是**授权那一步就被云端挡回来**，失败是立刻的
（< 0.3 s），不是超时。要接进产品，错误文案得把 `-106` 翻成人话：只说当前拿不到
画面（「门锁当前获取不到画面」），别写成"授权失败请重试"；**也不要写"等有人经过 /
按门铃再试"这类触发条件**——不同门锁唤醒 / 出流的条件不一定一样，不能替用户保证。

## 2.2 云端事件录像：两台锁都能拿到（2026-12-15 02:2x，只读）

**和实时画面是两条独立的路**：4 Pro 实时授权被 `-106` 拒了，但它的**事件录像照样在云上**。
视频按事件保存在 `business.smartcamera.api.io.mi.com`（就是摄像头云事件那套），
账号 `vipStatusEnum=NONE_VIP`、`freeHomSurStatus=false`，却**有数据**——免费滚动约 72 小时。

链路（全部 GET，未写任何属性）：

1. 换票：用现有 `passToken`/`cUserId`/`serviceToken` 走
   `account.xiaomi.com/pass/serviceLogin?sid=xiaomiio&_json=true` → 拿新 `ssecurity` + `location`，
   GET `location`（sts）拿新 `serviceToken`（236 字符）。**必须用新 `ssecurity` 做 RC4 签名**，
   cookie 同时带 `serviceToken`（旧）和 `yetAnotherServiceToken`（新）。
   `business.smartcamera` 的签名 path 用原样（`/common/app/...`）。
2. 列表：`GET /common/app/get/eventlist`，参数
   `did / model / doorBell=true / eventType=Default / needMerge=true / sortType=DESC / region=CN /
   language=zh_CN / beginTime / endTime（毫秒）/ limit=20`。
   返回 `data.thirdPartPlayUnits[]`（每条：`fileId`、`videoStoreId`、`imgStoreId`、`eventType`、
   `duration`、`createTime`、`expireTime`、`isAlarm`、`channel`、`extraInfo`）+
   `isContinue` / `nextTime`（翻页：把 `nextTime` 当新 `endTime` 继续问）。
   `limit=100` 会回 `code=400201`，别把页开太大。`/miot/camera/app/v1/alarm/playlist/limit`
   对这两台锁只回 `playUnits: []`（空），列表得走 `eventlist`。
3. 播放列表：`GET /common/app/m3u8`（`did / model / fileId / isAlarm / videoCodec=H265`）→
   标准 HLS：`#EXT-X-KEY:METHOD=AES-128,URI=…,IV=0x…` + 若干 `#EXTINF` 分片（3~4 秒一段）。
4. 解密：key URI 原样 GET 回 16 字节；分片用 AES-128-CBC（该 key + 该 IV）解出 **fMP4**
   （`ftypisom…moov`）。实测首个事件：4 Pro 3 段（337 KB / 279 KB / 369 KB）、
   V6 Max 2 段（716 KB / 572 KB），逐段头都是 `ftyp`。

| 2026-12-15 02:2x 统计（7 / 30 / 180 天窗口结果相同） | 小米门锁 4 Pro | 鹿客 V6 Max |
| --- | --- | --- |
| 可见事件片段 | **88 条** | **73 条** |
| 时间跨度 | 12-12 04:53 → 12-14 22:25 | 12-12 07:13 → 12-14 18:53 |
| 保留期 | `expireTime − createTime` = 259,205,000 ms ≈ **3.0 天**（72 小时滚动） | 同 |
| 单条时长 | 9.0–24.2 s（`Pass`、`FaceUnlock:Pass`、`Pass:UnlockFromInside:Stay:FaceUnlock` 等） | 6.15–25.35 s（`Pass`） |
| 字段 | `channel=0`、`isAlarm=true`、`isCloud=false` | 无 `channel`、`isAlarm=true`、`extraInfo` 里有 `video_time` |

注意：`isCloud=false` + `expireTime≈3 天后` 说明这是**事件触发**的免费短视频，不是付费全时段云存
（账号确实没 VIP）；`thirdPartPlayUnits` 的 `needMerge=true` 已把同一事件的多段并成一条。
探针：`scripts/out/probe_lock_cloud.py`（列表）、`probe_lock_clip.py`（取 key + 截首片解密），均不入库。

## 3. 踩过的坑（下次探针直接照着避）

1. **`/api/frame.jpeg` 报 500 不等于取流失败**：这台机器没装系统 ffmpeg，go2rtc 的
   抓帧端点回的是 `exec: "ffmpeg": executable file not found`。同一时刻 producer
   只活了 0.6 秒就 stop，看着像"拨不通"。要抓帧得用程序自己的播放栈
   （PySide6 `QMediaPlayer` + `QVideoSink`），别拿 go2rtc 那个端点判死。
2. **relay 会「远程中继拒绝注册」**：同一台设备刚被上一轮探针用过，隔 0–10 秒内
   再握手会被拒。等约 12 秒、用新票重试即可——和摄像头"一台只有有限观看位"是同一件事。
3. **探针别写真实数据目录**：`Go2rtcRuntime` 把 `go2rtc.yaml` / 日志 / 换票缓存写在
   `<data>/go2rtc/` 下。探针先把 `MIHOME_DATA_DIR` 指到临时目录，再显式把
   `go2rtc.exe` 路径传进 `find_binary()`，就不会碰到正在运行的那份配置。
4. `channel=0&subtype=0` 直接可用；`audio=0` 是探针为了不等音轨自己加的，
   **声音有没有、能不能对讲没测**。

## 4. 接入产品（2026-12-16 已落地，只接详情页）

用户口径（2026-12-16）：**给有摄像头属性的门锁的详情页增加视频播放组件，不论是否为实时档位
都显示播放组件，非实时档无法播放时给出提示；同样提供录像回放。**

1. **判据**（`core/camera.py`）：`VIDEO_SERVICES = ("p2p-stream", "video-doorbell",
   "door-lock-camera")`，`has_video_services(spec)` 查 `spec.service(name)`；
   `is_video_capable(node, category, spec)` 汇总。**`is_camera()` 一行没改**——监控页 /
   摄像头墙 / 卡片墙的选源还是只认摄像头品类，门锁卡片仍是门锁卡片。
   `store._text_spec` 拿到规格时把能力位写到 `DeviceNode.video_capable`
   （`CameraService._open` 只拿得到 node，拿不到规格）。
2. **`CameraService._open`**：`is_camera(model) or node.video_capable` 放行。
   离线时门锁给 `LOCK_OFFLINE_MESSAGE`，摄像头沿用原文案；`_ensure_relay` 抛的
   `-106` 对门锁翻成 `LOCK_STANDBY_MESSAGE`（kind `lock_standby`，文案见 §2.1 的口径），
   别的错误原样上抛。**不自动切档**（§5 的定论不变）。
3. **详情页**（`ui/detail.py`）：`_build_camera` 的判据是
   `is_camera(...) or has_video_services(self.state.spec)`——**不看档位 / 在线状态**，
   门锁永远出画面区块，点播放才取流（和其它画面一样不自动起流）。门锁**不建云台盘**
   （`_ptz_host` / `_ptz` 只有摄像头建），`_camera_open_worker` 也只给摄像头探
   `ptz_supported()`；`_device_is_camera` 记这台是不是摄像头品类。点画面弹出独立窗口
   （`CameraPopoutWindow`）时同样不建云台圆盘：`allow_ptz=self._device_is_camera`，
   为假时 `_ensure_ptz` 直接返回、不探能力（2026-12-16 用户报修）。
4. **录像回放**（`core/cloud_events.py` + `ui/cloud_playback_window.py`）：
   门锁的「录像回放」按钮走 `DetailDialog._open_cloud_playback()`（`_device_is_camera`
   为假就分流，不碰 `PlaybackWindow` / `0x10d`）。独立窗口 `CloudPlaybackWindow`：
   左侧按天分组列事件（新→旧，`list_events` 用 `nextTime` 翻页，`limit=20`），
   右侧 `CameraView` 播下载解密后的本地 mp4。纯 HTTP，**不占观看位、不动 go2rtc / relay，
   也不打断详情页正在看的实时画面**。列表失败 / 空列表给提示 + 重试。
   - 每个分片解密后是**独立 fMP4**（`ftyp+moov+(moof+mdat)×N+mfra`，V6 Max 一个 4 秒段里
     有 2–5 组 `moof/mdat`；小米锁时间刻度 90000/48000，鹿客 16000/8000；各段 `tfdt` 从 0
     开始，`moov` 偶有 SPS 两位不同）。**不能按字节直接拼**，但可纯 box 级重封装
     （`core/fmp4_merge.py`，2026-12-16 用户报「每段 3–4 秒，段间切换会闪」后加）：保留首段
     `ftyp+moov`、后续段只取 `moof+mdat`（V6 多组全保留），`mfhd` 序号全局递增，每个 `moof`
     的 `tfdt` 改成「公共段起点 + 段内偏移」，`tfhd.base_data_offset` 改写到新文件偏移，
     丢掉 `mfra`。**同段音视频共用同一个段起点**（取该段最长轨推进；段内两轨时长本就差几
     十毫秒到一百多毫秒，按轨各自累加会让声音逐段漂移），合并成一个 `merged.mp4` 播——
     拖动可跨原分段；`moov` 轨道骨架不同 / 缺 `tfdt` / 截断时返回 `None`，回退按段存
     `seg_NN.mp4` 顺序连播（`CameraView.finished` 接下一段）。
   - 临时文件落 `<data>/cache/lock_clips/<ns>-<token>/`，合并成功即删原始 `seg_NN.mp4`，
     换事件 / 关窗 `shutil.rmtree` 清目录（含门外画面，不长期留盘）；主窗口收会话时
     `close_all_cloud_playbacks()` 一并关。
   - `CameraView` 对非 `rtsp://` 地址：`_variant` 不加 `?video`、不建旁路音频
     （本地文件自带音轨）、`set_idle_release(None)` 关闲置自动释放。
5. 验证：`scripts/verify_lock_camera.py`（143 项，离线假 HTTP + 假播放器，不碰设备；含
   fMP4 合并 / 双轨同步 / 不兼容回退）。合并后的真实样本（小米锁 16 段、鹿客 15 段）用
   `QMediaPlayer` 实测可播、可拖、能到结尾；App 内手动端到端仍未点过。

## 5. 明确没做的 / 边界

- 没有对任何门锁写属性、没有改 `mode` / `eco` / `live-video-streaming`。
- **定论：不做「开播前自动切实时档」**（2026-12-15 用户否决，理由见 §1 / §2.1：
  写属性是改设备，且非实时档不连 Wi-Fi，切了档也要等事件唤醒联网才有画面）。
- **监控页 / 摄像头墙 / 卡片墙不接门锁**：不进选源、不做缩略图、不做多路同屏。
  详情页是唯一入口。
- 云录像合并成功时进度条覆盖整条事件，可跨原分段拖动；只有合并失败退回分片连播时，
  进度条才是按单段 mp4 走（播完一段自动接下段）。合并保留原样本各段首帧时长（鹿客每段
  开头约 178 ms 的帧保持仍在，没有改采样时长）。
- 没测云录像缩略图（`imgStoreId`）、声音轨、并发下载、连续播放 10 分钟以上；
  没测声音 / 双向对讲 / SD 回放（门锁没有存储卡）。
- 4 Pro 的实时取流没测：非实时档只有 `-106`（§2.1）；只有 V6 Max 在共享家庭实测过
  实时画面，本次落地没有对它做真机回归。

## 6. 探针与产物（都不入库）

- `scripts/out/probe_lock_stream.py`：只问云端要授权（`--vendor-only`）或走完 relay + go2rtc。
- `scripts/out/probe_lock_frame.py`：Go2rtcRuntime + `QMediaPlayer` 抓一帧存
  `scripts/out/_lock_frame.png`。
- 抓到的帧含真实走廊画面，**只留在本机**，按 `AGENTS.md` 第二节不入库、不进文档。

## 7. 关联

- 取流主链路与踩坑：`docs/dev/camera.md`、`docs/reference/mijia-desktop-video.md`
- 换票缓存与补丁：`scripts/patches/go2rtc-vendor-cache.patch`
- 门锁的另一条调研（双电池）：`docs/reference/lock-dual-battery.md`
