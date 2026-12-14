# 带猫眼的门锁能不能当摄像头取流（2026-12-14 实测）

> **状态：待排期**（能力已用探针验证，程序里没有接入）。
> 一句话结论：**能**。可视门铃类门锁走的就是摄像头那条链路——云端
> `miss_get_vendor` 照发授权、relay 照握、go2rtc 的 `xiaomi://` 照解，
> 实测拿到 1984×1984 / 15 fps 的 HEVC 实时画面。**不需要新协议，也不需要
> 改 go2rtc**；要接进产品，改的是「谁能算摄像头」这条判据和选源入口。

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
（< 0.3 s），不是超时。要接进产品，错误文案得把 `-106` 翻成人话：
「门锁不在实时画面档 / 未联网，等门口有人经过或按门铃唤醒后再试」，
别写成"授权失败请重试"。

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

## 4. 要接进产品，得改哪几处（未动手）

1. **判据**：`core/camera.py` 的 `is_camera(model)` 现在是
   `category == "camera" or "camera" in model`——门锁两条都不满足，`CameraService.open()`
   会直接抛「这不是摄像头」。按规格服务判更稳：`p2p-stream` / `video-doorbell` /
   `door-lock-camera` 任一存在即可。规格在 `DeviceSpec` 里现成（`spec.service(name)`）。
2. **谁进选源**：监控页 / 摄像头墙 / 详情页的播放键都按品类筛 `camera`。要接就得让
   这类锁进同一份"可播设备"集合，且卡片不能因此变成摄像头卡片（门锁还是门锁卡片，
   只是多一个「看门口」入口）。
3. **回放不适用**：这类设备没有存储卡，`records()` / `0x10d` 那套别接；`0x10e` 之类
   的探测也没做过。
4. **省电档：不自动切档，这是定论**（2026-12-15 用户否决）。V6 Max 有 `eco`、4 Pro 有
   `mode` / `live-video-streaming`，但**不写**：① 写属性是改设备；② 4 Pro 上即使写对了
   档位也未必立刻能看（非实时档不连 Wi-Fi，要事件触发联网，见 §1）；③ 用户明确不要。
   接入时只做**只读**：设备 `online` 且规格带视频服务才给播放入口，离线就提示
   「门锁未联网，等一次事件（有人经过 / 按门铃）后再试」，别替用户拨开关。
5. 并发与稳定性没测：一台锁同时开两路、连播 10 分钟以上、弱网断线重连，都还是空白。

## 5. 明确没做的

- 没有对任何门锁写属性、没有改 `mode` / `eco` / `live-video-streaming`。
- **定论：不做「开播前自动切实时档」**（2026-12-15 用户否决，理由见 §4 第 4 条）。
- 没有把锁加进程序的摄像头列表，`ui/` 一行没动。
- 没测 4 Pro 取流：非实时档下 `miss_get_vendor` 直接 `-106`，没得拨（§2.1）。
- 没测声音 / 双向对讲 / 云存 / SD 回放。

## 6. 探针与产物（都不入库）

- `scripts/out/probe_lock_stream.py`：只问云端要授权（`--vendor-only`）或走完 relay + go2rtc。
- `scripts/out/probe_lock_frame.py`：Go2rtcRuntime + `QMediaPlayer` 抓一帧存
  `scripts/out/_lock_frame.png`。
- 抓到的帧含真实走廊画面，**只留在本机**，按 `AGENTS.md` 第二节不入库、不进文档。

## 7. 关联

- 取流主链路与踩坑：`docs/dev/camera.md`、`docs/reference/mijia-desktop-video.md`
- 换票缓存与补丁：`scripts/patches/go2rtc-vendor-cache.patch`
- 门锁的另一条调研（双电池）：`docs/reference/lock-dual-battery.md`
