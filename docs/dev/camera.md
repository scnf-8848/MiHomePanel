# 摄像头画面

> 专题文档，入口见 [DEVELOPMENT.md](../DEVELOPMENT.md)。
> 本文覆盖：go2rtc 取流、首帧耗时拆解、可选补丁构建、独立窗口、声音、云台、已知边界。

## 摄像头画面

米家摄像头没有 `stream_address`，码流走 TUTK/MISS 私有 P2P（UDP 打洞 + 帧加密），
厂商 SDK 有商业授权、不能进 GPL 发行包。2026-11-07 四轮调研的结论：账号里两台摄像头
都没有 `stream_address`，实时画面只能走 P2P；`miss_get_vendor` 已用本项目凭据实测拿到
`vendor=4`（CS2）的全套取流授权。所以这块**不自研协议栈**，把取流交给可选的
外部进程 [go2rtc](https://github.com/AlexxIT/go2rtc)（MIT）：

1. `core/camera.py` 用登录凭据（`userId` + `passToken`）生成一份只监听 `127.0.0.1`
   的配置，流源是 `xiaomi://<uid>:CN@<localip>?did=…&model=…&channel=0&subtype=0`
2. 起 go2rtc 子进程（端口从 1984 / 8554 往后找空位），等 `/api` 就绪
3. 详情页拿到 `rtsp://127.0.0.1:<port>/cam_<did>`，用 `QMediaPlayer` + `QVideoSink`
   解码，自绘控件按 cover / contain 缩放画出来（圆角、加载态、错误态都在这一层）

### 默认不用显卡解码：显存一紧就会崩，而且接不住

Qt 的 ffmpeg 后端在 Windows 上**默认走 D3D11 硬件解码**，交给应用的帧是从显存纹理
转出来的 `NV12`。显存被别的程序（游戏）吃满时，实测两种后果都不是我们能处理的：

- 轻的：`AVHWFramesContext: Could not create the texture (8007000e)` ——
  `0x8007000e` 就是 `E_OUTOFMEMORY`，纹理建不出来，**一帧都收不到**（当时那次
  `verify_camera` 直接 18/27）
- 重的：`QVideoFrame::toImage()` 里 **access violation**。这一步就是把 GPU 帧回读成
  CPU 图像，失败时 Qt 不是返回空图而是踩空指针，Python 层连异常都看不到，
  整个面板进程直接消失（`exit=139`）

所以 `ui/camera_view.py` 在**导入期**就把硬解关掉（`QT_FFMPEG_DECODING_HW_DEVICE_TYPES
=none`，早于任何 `QMediaPlayer` 创建），帧改从内存里的 `YUV420P` 来，整条链路不碰显存。

代价实测很小，同一路 2960×1666 HEVC、同一台机器：

| | 帧格式 | 帧率 | 进程 CPU（14 秒） |
|---|---|---|---|
| 硬解（Qt 默认） | `NV12` | 20.0 fps | 4.0 s |
| 软解（现在的默认） | `YUV420P` | 19.9 fps | 5.7 s |

帧率没差别，多花约单核 12%。想换回硬解（例如 CPU 很弱、或不打游戏）设
`MIHOME_CAMERA_HW_DECODE=1`，或在环境里自己指定 `QT_FFMPEG_DECODING_HW_DEVICE_TYPES`。

定位过程留个记录，省得下次重新查：`python -X faulthandler` 拿到崩溃时的 Python 栈
（指向 `camera_view.py` 的 `toImage()`）→ 崩溃日志里翻到 `8007000e` → 对比开关硬解
前后帧的 `pixelFormat()`（`NV12` vs `YUV420P`）。排除了两个干扰项：占 10GB 内存 +
8 路 CPU 满载各跑一轮都不复现，说明不是单纯的内存/CPU 压力，而是**显存**。

### 打开页面不取流，点播放才连

首帧要 4.8–6.3 秒（官方 go2rtc 构建、8 次实测；装了开播补丁约 2 秒，见下），自动播等于让
用户盯着黑屏等。所以打开详情页**不建立 RTSP 会话**：只在后台把 go2rtc 和本机地址
准备好（实测 0.85 s，不占观看位、不推流），画面区停在一个播放键上。用户点下去才连
RTSP，加载态只写一句「加载中…」加一条流动的细条——**不写秒数、也不做百分比**。
链路上没有一处能给出可靠的剩余量（等 IDR 的相位完全随机），编个数字只会在某一格
上停住，看着比不写更让人以为卡死。

控件状态机在 `ui/camera_view.py`：`idle → loading → playing ⇄ paused`，另有
`released`（暂停闲置放掉连接）和 `error`。中央只在空闲/暂停/释放时放大播放键（主操作，
大一号）；右下角一排小键**共用一条规则**：有画面（播放 / 暂停）且鼠标在画面上才整排
出现，移开整排消失。首帧之前的 `QMediaPlayer` 报错会自动重连一次，不弹重试给用户。

暂停不是断开：画面停在当前帧，再点立刻续上，不会重新打洞。暂停时设备仍在推流
（实测 ~170 KB/s），所以闲置 3 分钟会主动放掉连接，把观看位腾出来。

### 首帧为什么要 5–7 秒：实测拆解

不是 P2P 打洞慢，局域网下打洞只要 0.3 秒。用
`scripts/measure_camera_startup.py` 把整条链路拆开（Xiaomi Smart Camera 3 / 069a01，
2960×1666 HEVC，局域网）：

| 阶段 | 官方构建 | 开播补丁版 | 能不能省 |
|---|---|---|---|
| go2rtc 子进程启动到 `/api` 就绪 | 0.85 s | 0.85 s | 打开详情页就在后台起，点播放时不用等 |
| 云端 `miss_get_vendor` 换票 | 0.65 s | 0.65 s | **已省（2026-11-28）**：`go2rtc-vendor-cache.patch` 缓存 10 分钟 + 落盘 + 启动后后台预热 |
| MISS 握手 + `probe` 到首个 RTP 包 | 0.55 s | 0.75 s | 补丁多一次 video start，多 0.2 s |
| **等下一个 IDR** | **2.5–3.0 s** | **0** | 补丁把它消掉了，见下 |
| 177–251 KB 的 IDR 传完 + 解码出帧 | ~1.0 s | ~0.7 s | 换子码流能小一截，但画质就没了 |
| **点播放 → 出画面（实测 8 次）** | **4.8–6.3 s** | **1.85–3.15 s** | |

关键在第四行：**摄像头每 3.05 秒才出一个 IDR**（实测 `[5.25, 8.29, 11.29]`，间隔
3.04 / 3.00），而**会话起点那个 IDR 到不了消费者手里**——`pkg/xiaomi/miss/producer.go`
的 `Dial()` 是「先 `StartMedia()` 再 `probe()`」，probe 为了拿 VPS/SPS/PPS 会把开播那一包
读走，而 IDR 切片和参数集恰好在同一个 access unit 里。于是收到的最初 60 帧 POC 从 0 开始
却全是非关键帧，ffmpeg 只能一路报 `Could not find ref with POC 0/1/2…`，直到下一个 IDR
才解得出画面。也就是说**每次打开都要完整等一个 GOP**，而且随相位抖动（4.8–6.3 秒）。

不是「谁先连谁独占」的错觉：让一路先占住生产者，后面接进来的第二、三、四路只要等
**0.94 / 1.17 / 1.46 秒**（随机相位），只有**会话的第一路**固定等满 3 秒。

所以米家 App「感觉秒开」不是因为它连得快，而是它**立刻显示上次的静止画面**，再在背后
慢慢地出实时流。我们不垫旧画面（见下），那 3 秒只能从链路本身消掉——**已经消掉了**：
`scripts/patches/go2rtc-keyframe.patch` 在 probe 之后把流停掉、150 ms 后重起一次
（摄像头每次 video start 都从 IDR 开头），消费者第一包就能解码，补丁只有 12 行。

### 开播补丁（可选，首帧 2 秒）

`scripts/build_go2rtc.py` 自己编一版带补丁的 go2rtc：

```bash
.venv\Scripts\python.exe scripts\build_go2rtc.py
```

这一版同时带**云台接口**（见下一节「云台」）、**换票缓存**（见下下节）和**存储卡回放**
（见「存储卡回放」一节）。四个补丁互相独立：官方构建四个都没有，只打第一个就只有
"不等 GOP"这一项。

- 取上游快照 `990f4de`（验证过的那个）→ `git apply` 四个补丁
  （`go2rtc-keyframe.patch` 开播、`go2rtc-ptz.patch` 云台、
  `go2rtc-vendor-cache.patch` 换票缓存、`go2rtc-playback.patch` 回放 + 热跳）
  → 用 Go 1.27.3 编译（本机没有 Go 会自动下便携版到 `<data>/go/`，76 MB，只下一次）
  → 装到 `<data>/go2rtc/go2rtc.exe`
- `git` 先找 PATH；找不到再自动用 GitHub Desktop 自带的
  `%LOCALAPPDATA%\GitHubDesktop\app-*\resources\app\git\cmd\git.exe`，
  没装独立 Git 的机器也能构建
- 构建环境固定 `CGO_ENABLED=0`，产物是不依赖本机 C 运行库的静态二进制；
  其余参数仍是 `-trimpath -ldflags=-s -w`
- 装之前把原来的官方构建留成 `go2rtc-official.exe`；**想回退把它改名回 `go2rtc.exe` 即可**，
  两个脚本互不干扰
- 实测 8 次：1.85 / 1.87 / 1.89 / 2.15 / 2.16 / 2.25 / 2.64 / 3.15 秒，均值 2.18；
  远程（relay）路径同样受益，端到端 2.86–3.07 秒（多出来的是 relay 握手那 0.9 秒）
- 2026-11-13 用 Go 1.27.3 + `CGO_ENABLED=0` 重打后复测：直接量 RTSP
  2.20 / 2.56 / 3.47 秒（均值 2.74），详情页端到端 2.09 / 3.51 秒（均值 2.80）；
  仍远低于官方 4.8–6.3 秒，云台 `op=1..4` 画面差异 36.1–56.5%
- 代价：**这是一个自建二进制**。上游改了这段代码补丁会打不上，脚本会明确报错并提示手工改；
  想跟进新版本得重跑一遍（补丁与 `producer.go` 的 `Dial()` 一一对应，改动面很小）。
  上游哪天自己修了「probe 吃掉开播 IDR」，删掉补丁和这个脚本即可
- 试过但**不行**的方案记在这里免得重走：把 probe 读到的包缓存起来在 `Start()` 里补发
  （`Producer.cache`，2026-11-13 试过一次，2026-11-28 深夜带调试输出又试了一次，
  两轮结论一致）。**为什么不行**（第二次有实据）：热态下 `StartMedia` 之后先到的是上一轮
  会话残留的包——probe 读到的"首个视频包"时间戳比同时刻音频包早 0.6–0.8 s，紧跟的是
  `nal=1`（非关键帧）；补发出去 ffmpeg 报 `Error constructing the frame RPS` /
  `Skipping invalid undecodable NALU`，只能等下一个 IDR。实测冷启 3.4–5.7 s、
  热态 4.6–5.8 s（现有"停 150 ms 再起"是 3.0–3.6 / 2.4–2.6 s）。
  也就是说 **stop→start 那 150 ms 是在强制摄像头从 IDR 重开一路，不是浪费**。

### 换票缓存：把 0.7–1.0 s 的云端请求挪出关键路径

`miss_get_vendor` 只是换一张几十秒内有效的票，但冷启一次要 **0.7–1.0 s**（TLS + token
登录占大头）。`go2rtc-vendor-cache.patch` 做了三件事：

1. 换票结果按 `did|host` 缓存 **10 分钟**（键里带 host：同一台设备换了中继地址就是另一张
   票，混用拨不通。2026-12-02 起只走远程，host 恒为 `127.0.0.1`，这个维度实际只在换端口时
   起作用）；
2. **落盘**到 go2rtc 工作目录 `vendor-cache.json`（0600，与 `go2rtc.yaml` 同级）。
   本程序会因"换取流源"重启 go2rtc，纯内存缓存在重启后清零，而恰恰是重启后那次开播
   最需要它；
3. 进程启动 0.5 s 后**后台把配置里每条 `xiaomi://` 源先换一遍**（只发 HTTPS，不拨号，
   不占观看位）。拨号失败且用的是缓存票时丢掉该条，让重连走一次真实换票。

配套的程序侧改动：`MainWindow._warm_camera_service()` 在设备表首次加载完就后台跑一次
`camera_service().prepare()`（监控页用的同一个入口，只登记源），把 go2rtc 子进程的
0.85 s 启动也从点击后的关键路径上挪走。

实测（同一台 069a01、局域网、`measure_camera_coldstart.py` 口径）：程序启动 3 s 后再开
同一台摄像头，首帧 **3.45 s → 2.61 s**；同一台设备再开一次 2.2–2.4 s。
**剩下的 0.6–1.0 s 在 Qt 的 FFmpeg 播放器里**（首帧进 receiver 比上屏早这么多），
要再压只能换播放栈，见 `docs/reference/camera-first-frame.md` §5。

#### 补丁版 Release 与 `install_go2rtc.py --patched`

普通用户不必装 Go / git，直接：

```bash
.venv\Scripts\python.exe scripts\install_go2rtc.py --patched
```

- tag **不写死**，由 [build_go2rtc.py](../../scripts/build_go2rtc.py) 的 `REF` 推导成
  `go2rtc-<ref>`（当前 `go2rtc-990f4de`）；安装脚本请求
  `/repos/scnf-8848/MiHomePanel/releases/tags/<tag>`，**不查 `latest`**，避免程序
  自身的 Release 顶掉组件 Release
- 资产名：`go2rtc_<平台>_<架构>_patched.zip`，例如 Windows x64 是
  `go2rtc_win64_patched.zip`，macOS 是 `go2rtc_mac_arm64_patched.zip`，Linux 是
  `go2rtc_linux_amd64_patched.zip`。zip 内**平铺**三件：
  `go2rtc.exe`（非 Windows 为 `go2rtc`）、`BUILD.txt`、`LICENSE`；可再带
  `NOTICE.txt` 说明补丁
- 安装到 `<data>/go2rtc/`；`BUILD.txt` 的 `ref=` 必须等于当前 `REF`，
  Release 若带 `SHA256SUMS` 还会核对 zip 的 sha256
- 失败路径（Release 404、GitHub API 403/限流、断网、资产缺失、ref 不符、哈希不符）
  都会打印中文原因并回退：本地已有 go2rtc 就原样保留（并说明是官方版还是哪个 ref），
  没有就尝试装官方版；官方也装不上时给出目录和手动命令，不静默失败

**发布组件 Release（手动，仓库目前没有 GitHub Actions）**：

```powershell
# 1. 编译到独立的发布目录（--out 不写 BUILD.txt，别用）
.venv\Scripts\python.exe scripts\build_go2rtc.py --dir dist-go2rtc --keep
dist-go2rtc\go2rtc.exe -v

# 2. 验证首帧 / 云台（需要登录态和一台在线摄像头）
.venv\Scripts\python.exe -X utf8 scripts\measure_camera_coldstart.py --binary dist-go2rtc\go2rtc.exe
.venv\Scripts\python.exe -X utf8 scripts\measure_app_play.py --rounds 3
.venv\Scripts\python.exe -X utf8 scripts\probe_ptz.py

# 3. 组包：exe + BUILD.txt + go2rtc 的 MIT 原文
New-Item -ItemType Directory -Force dist-go2rtc\release | Out-Null
Invoke-WebRequest "https://raw.githubusercontent.com/AlexxIT/go2rtc/990f4de/LICENSE" `
    -OutFile dist-go2rtc\LICENSE
Compress-Archive -Path dist-go2rtc\go2rtc.exe,dist-go2rtc\BUILD.txt,dist-go2rtc\LICENSE `
                 -DestinationPath dist-go2rtc\release\go2rtc_win64_patched.zip
Get-FileHash dist-go2rtc\release\go2rtc_win64_patched.zip -Algorithm SHA256 |
    ForEach-Object { "$($_.Hash.ToLower())  go2rtc_win64_patched.zip" } |
    Set-Content dist-go2rtc\release\SHA256SUMS -Encoding ascii

# 4. 发组件 Release（不是程序版本）
gh release create go2rtc-990f4de dist-go2rtc\release\* `
  --title "go2rtc 990f4de + keyframe/PTZ patches" --notes-file dist-go2rtc\release\RELEASE.md
```

已发布（2026-11-13）：<https://github.com/scnf-8848/MiHomePanel/releases/tag/go2rtc-990f4de>。
两个资产为 `go2rtc_win64_patched.zip`（8,460,003 字节，
sha256 `5a14a3af074292021412012c373178a6280ce8e6ac91120378dfd876dd56e232`）与
`SHA256SUMS`（92 字节）；匿名 API、匿名直链下载和哈希都已核对。

> GitHub 匿名 API 是共享的 60 次/小时额度，`--patched` 查询 Release 时可能遇到 403。
> 这是限流不是 Release 缺失：稍后重试即可；脚本会明确提示并回退官方版 / 保留本地副本。

`RELEASE.md` 至少写：上游 `AlexxIT/go2rtc@990f4de`（2026-11-05，晚于 v1.9.15）、
Go 1.27.3、两个补丁各自作用、构建日期、实测首帧区间、安装命令
（`install_go2rtc.py --patched`）、MIT 许可提示，以及「组件 Release，不是 MiHomePanel
程序版本」。`BUILD.txt` 必须和 exe 同层：`build_exe.py` 靠它判断是不是补丁版，
`write_notice()` 也靠它把构建信息写进 `NOTICE.txt`。

**上游升级后重新对齐**：

1. 选新 tag / commit，先 `build_go2rtc.py --ref <sha> --keep` 试编；
2. `git apply` 失败说明上下文变了：在 go2rtc 源码里手工落改动，再用
   `git diff -- <文件>` 重新生成 `scripts/patches/` 下的两个补丁；
3. 确认 `PATCH_MARKS`（`StopMedia()`、`func (c *Client) Motor(`）仍命中；
4. 重跑首帧与云台验证，通过后改 `REF`，再发一个 `go2rtc-<新 ref>` Release；
5. 上游若自己实现了某项，删掉对应补丁和 mark，程序会按能力探测自动退化。

### 为什么不再垫上次的画面

试过把每台摄像头最后一帧缩到 960 宽存成 JPEG（`ui/snapshots.py`、`<data>/snapshots/`）
垫在画面区，让加载"看起来"秒开。但旧画面和实时的门口状态对不上，容易误导；既然改成
用户主动点播放，加载态如实说"在连"就够了（一行字 + 一条流动的细条）。这套缓存已随
`ui/snapshots.py` 一起删掉。

如果确实需要更快，只能从链路本身下手：`MIHOME_CAMERA_SUBTYPE=sd` 换子码流（IDR 从
~177 KB 降到 ~21 KB，画质明显下降，但**GOP 不会变短**），或者装 ffmpeg 让 go2rtc 转码
成短 GOP 的 H.264（依赖多 80 MB、还要吃 CPU）。

「闲置释放」那一档踩过同一个坑的变种：释放后本该是黑底 + 「闲置 N 分钟，连接已释放」。
实际却是一张**静止的旧画面**加一个播放键、一句解释都没有——先是因为详情页拿
`playbacks().release()` 收尾，而那个接口是给卡片墙用的硬重置（`stop()` +
`release_player()` → 回到空态），刚摆好的释放态被抹掉了；接着拆会话期间漏出来的
尾帧又落在空态底下（`_on_frame` 当时只挡 `paused` / `stopped`）。现在释放分支只放
所有权和 go2rtc 会话、控件外观留给自己，`_on_frame` 也改成只在 `loading` / `playing`
收帧，其余状态一律丢弃。

**没装 go2rtc 时不会静默失败**：画面区域直接写「没有找到 go2rtc」，并给出安装命令。
只装一次（7.7MB，MIT）——**官方构建，首帧 4.8–6.3 秒**：

```bash
.venv\Scripts\python.exe scripts\install_go2rtc.py
```

`install_go2rtc.py` 走 GitHub 的 **assets API**，不是
`releases/download`——后者 302 到 `objects.githubusercontent.com`，本机网络下
`github.com` 和几个常见镜像都不通，只有 `api.github.com` 可用。
（`build_go2rtc.py` 取源码用的也是 `api.github.com` 的 zipball；这条不能带
`Accept: application/octet-stream`，会回 415。）

**查找顺序**（`core/camera.py::find_binary`）：显式指定 → `MIHOME_GO2RTC` →
**程序目录**（`go2rtc/`、`tools/go2rtc/`）→ 数据目录 → `PATH`。程序目录排在前面是
为了打包版：把 go2rtc 和 exe 装在一起，它跟着程序版本走，是默认项；数据目录那份
是用户自己下载/编译的，要压过它就用环境变量。打包后 `__file__` 落在 `_internal`
里，`parents[2]` 算回仓库根这条会失效，所以 `program_dirs()` 额外加了
`sys.executable` 所在目录和 `sys._MEIPASS` 两个候选（PyInstaller onedir 把数据放
`_internal`，Nuitka 放在 exe 旁边，两者覆盖）。`verify_camera.py` 第 [13] 项会伪造
一个 frozen 布局守住这条。

**打包成 exe 时**：go2rtc 是外部进程，不会被自动收集，得摆到安装目录的
`go2rtc/go2rtc.exe`（`scripts/build_exe.py` 已经做了）。想让别人也拿到 2 秒，就得
**发补丁后的那一份**（MIT 允许再分发，但要把它的许可证一并带上，脚本会取；致谢表里
也如实登记了这处改动）；只发官方构建的话，别人装完是 4.8–6.3 秒——功能完整，只是慢。
缺件时的提示会区分两种情况：源码运行让你跑 `install_go2rtc.py`，打包版直接告诉你该
放到哪个路径（打包版没有 `scripts/` 目录）。

### 独立窗口

详情页播放中，画面右下角有一个「独立窗口」键：把同一块画面控件弹到一个约 62% 屏宽、
可四边（含右下角）缩放的无边框窗口。切换只做 `setParent` 和尺寸策略切换，
`QMediaPlayer` / `QVideoSink` / RTSP 会话都不动，所以不重连、画面不闪断；关掉独立窗口
画面回到详情页原位。观看位仍按详情页算——独立窗口不算第二路。

### 卡片 ↔ 详情页：画面跟着走，关掉再还回来

同一台摄像头在三个承载面（墙面卡片 / 详情页 / 独立窗口）之间搬，靠
`PlaybackOwnership` 单路仲裁：`claim` 开新会话、`move` 换承载面（只搬
`QMediaPlayer` / `QVideoSink` / `QAudioOutput`，不碰 RTSP）、`release` 真结束。

**去程**：双击卡片 → `wall.hand_off_active_to(dlg.camera_view, did)` →
`playbacks().move(target, "detail")`。源卡片进 `MOVED`，画面上写「画面已在其他窗口中
播放 / 关掉那个窗口即可回到这里」；墙上不再有"活动卡"，滚出视野也不会误停这条会话。

**回程**：详情页关窗时发 `about_to_stop(did)`，`MainWindow` 接到
`wall.adopt_back(did)`——卡片**还看得见**（`_card_on_screen`：可见、
与视口相交）就 `move(card.view, "wall")` 收回去，同一个播放器、帧号连续、声音状态不变；
看不见就不收，交给 `release` 结束，绝不把一条看不见的会话留在墙上占观看位。
收回之后要调 `WallCameraController.take_back()` 重新登记成活动卡，否则"滚出视野就停"
不再管它。

两道保险，缺一条就会重现 2026-11-10 实测的那个 bug（关掉详情页，卡片永久停在提示）：

1. **会话结束要通知**。`PlaybackOwnership.on_finish` 在 `release` / `forget` 之后回调，
   卡片墙据此把还停在 `MOVED` 的卡片 `show_idle()`。MOVED 的卡片已经不是"活动卡"，
   没有任何状态推送会叫醒它，`CameraCard.refresh` 只在 store 推新状态时才跑。
2. **易主要放手**。`closeEvent` 与 `done` 各调一次 `_stop_camera`，第一次已经把会话
   还回去了，第二次看到 `_session_taken_by_other`（所有者是同 did 的另一个承载面）
   就只清本页界面直接 return。少了这一步，兜底的 `camera_service().release(did)`
   会把刚还回墙上的画面掐掉。

一个例外：详情页已经关掉的**独立窗口**再关，等于"用户不想看了"——直接结束会话，
卡片回到空闲等下一次点播放，不再还回去（要还也得重新取流，不符合"关窗就是不想看"）。

验证：`verify_camera_handback.py`（离屏，还回去 / 结束通知 / 易主判定）、
`verify_camera_card_return.py`（真机端到端：卡片播 → 双击进详情 → 关掉 → 卡片继续播）。

### 多路同屏：一次预置 + relay 按设备多会话（2026-11-19）

监控页要把几路画面同时放出来，这条链路上原本有两个"只允许一条"的假设，都得改：

**① go2rtc 的源原先不能逐条加（2026-11-29 已解）。** 当时 `_open()` 发现这台不在配置里
就走 `runtime.restart(sources)`，而 `restart()` = `stop()` + `start()`——**重启进程会把
所有正在播的流一起掐断**。所以"每格播的时候各加一条源"必然第二格一开、第一格就黑。

那时靠的是 `CameraService.prepare(client, nodes)`：进监控页时把**当前家庭全部摄像头**的
局域网源一次性写进配置（该重启只发生这一次，此刻还没人播），之后每格 `open()` 都命中
`_same_source`、直接拿地址。

**现在逐条加已经不踢人了**：单流级 `PUT/DELETE /api/streams`（3–27 ms），换源/加源都
不重启进程，见「关中继之后要删掉那条流」。

**2026-12-02 起 `prepare` 也没了**：只走远程中继，源的地址要现建 relay 才知道，"预置源"
这件事本身失去意义（给 6 台各建一条 relay 反而白占端口和云端会话）。剩下的
`CameraService.warm(client)` 只把子进程和换票缓存暖起来，一条源都不登记；监控页的
`prepare_streams` / `prefetch_urls` 一并删除，点播放就现取一次地址。

**② relay 会话从单槽改按设备多会话。** 原来是 `self._relay` 一条，注释写着"同一时刻
只保留一条"；多路同屏下开第二路远程就把第一路关了。现在：

- `_relays: dict[did, RelaySession]`，`_ensure_relay(client, did)` 只查这台自己的；
- `open()` 里换源时的 `_close_relay(did)`（原来全关，会顺手关掉别人的远程；局域网分支
  2026-12-02 已整条删掉）；
- 切源时"删掉其他设备的远程源"那条逻辑删了——每台各自留着；
- 端口由 `relay._bind_udp` 从 32108 往后找空位，多条会话不撞。

**能开几路。** 每台设备仍是 1 条 P2P、占 1 个观看位（设备侧上限 3 路是**每台**的），
所以 N 台设备同看不会撞那个上限；瓶颈是 CPU（软解一路约 40% 单核）与首帧
（局域网每路 4.8–6.3 秒，带补丁 1.85–3.15 秒，6 路基本同时起步、同时亮）。所以监控页
上限 6 格（= `1+5` 的格数）。

**没做的事**：没有首帧后的 9 秒看门狗、没有逐路自动切通道——6 路各自看门狗互相打断的
复杂度不值，失败就写在格子里让用户点重试。异地多路（6 条 relay 同时）没在真实外网
跑过，只验了协议与端口不冲突。

**没验证到的部分（作者设备不足，2026-11-19 定）。** 上面的"能开几路"是**推算 + 单路实测**
外推出来的：软解 40% 单核是单路量的，首帧数字是单路量的，"6 路基本同时亮"只是按"6 条
各自独立、互不排队"推的，**没有一次真的把 6 格铺满**——作者手上的摄像头数量比 `1+5` 的
格数少，`2x2` 都铺不满。因此下面这些**都没有实测数据，别在文档或回复里当成结论讲**：

- 6 路同时首帧时进程 CPU 的真实占用、风扇表现、界面是否掉帧（含左侧选源栏滚动）；
- "点第一格 → 六格全出画"的实际时长（单路数据见上，多路会受 CPU 争抢影响）；
- 6 条 relay 同时在真实外网跑（对称 NAT / 企业防火墙下行为未知）；
- 封面每 10 秒刷新的主线程开销在 6 路时会不会积压（单路无感）。

结论只到这一步：**代码路径与上限有单元验证（`verify_monitor_page.py` 用假设备铺满 6 格、
用假源验证仲裁与搬运），真机手感未验证**。改这块时不要拿单路数字乘 6 当结论；需要时让
用户按 `TODO.md`「已知局限」里那几条在自己设备上量。同理，异地多路同屏也是未测区
（以前还有"局域网 + 远程混合"，2026-12-02 起只有远程，这条已不存在）。

**换布局要先把旧的行列拉伸归零。** `QGridLayout` 的 `takeAt` 只移走 item，
`setRowStretch` / `setColumnStretch` 是**网格自己的属性**、不会跟着格子一起消失。1×2 设过
"第 1 列也拉伸 1"，切回 1×1 时那半截拉伸还在，网格仍按两列分配——单窗口就只占左半边、
右边一片空白（2026-11-19 用户报"切布局后布局异常"）。所以 `_build_cells` 在重建前先按
当前 `rowCount` / `columnCount` 把拉伸全设回 0，再按新预设设 1。

验证时注意：`columnStretch(i)` 对**不存在的列**会越界读到垃圾值（实测拿到过
`65751360`），别拿它判断"第 5 列没被拉伸"。要么断言 `columnCount()` / `rowCount()`，
要么直接量几何（格子宽 == 网格宽、四格等宽且合起来铺满）。

**拉伸比是"某列更宽 / 某行更高"的唯一写法。** 跨列只合并格子、不改列宽（跨行同理）：
`1+2` 在 2026-11-25 从"左一大（`col_stretch=(2,1)`）"改成"上大下二（`row_stretch=(2,1)`）"，
理由是**有效画面面积**：1360×900 的窗口下，左一大方案的三个格子都是 0.87 的竖条、
16:9 画面只填满 51%，改成上大下二后三格都填 86%、合计 +68%（推导与实测表在
[ui.md](ui.md)「五种预设」）。

**换布局 / 换格子：把播放器搬过去，不重新取流。** 2026-11-19 用户提"参考卡片墙 →
详情页 → 独立窗口那条接续，换布局和拖到另一格也别重新连"。做法和那三处是**同一个
机制**，只是多了一个入口：

- `PlaybackOwnership.replace_view(old, new)`：同一承载面内换控件。`did` / `url` /
  `surface` 全不改，只把 `QMediaPlayer` + `QVideoSink`（连音频输出、帧号、播放状态）
  从旧控件摘下来交给新控件，RTSP 会话原样保留，下一帧直接画上去。
- `_build_cells(layout, handoff=True)`：先按 did 记下在播的 view，**不**调
  `stop_all()`，只清"取址中"的 pending；新格子建好后 `_carry_playbacks()` 逐格搬。
  搬不掉的两类都是**真停**：格数变少时被挤出布局的那几路（`playbacks().release`），
  以及旧会话刚好断了的（退回 `_start` 重开）。
- `_assign()` 拖到另一格：同一台设备原来那格正在播就直接搬，不再
  `other.stop()` + `_start()`。搬不动（旧会话已断）才走老路。

旧控件要**先隐藏再摘父级、最后才删**：`setParent(None)` 会让它短暂变成顶层窗口；删早
了会把还没搬走的播放器一起带走。新建的格子只有"搬过来"或"没人播（空态画封面 + 播放
键）"两种，所以**没有**"回页面自动重播"的入口（`resume_all` 已在 2026-11-19 删掉）。

**进页面不自动播，格子里放"上次那一帧"。** 2026-11-19 用户定：监控页是"进来看一眼"
的地方，一进去 6 路齐解会让风扇先响起来。所以 `showEvent` **不建立任何 RTSP 会话**。

2026-12-02 起连"预热地址"也删了：只走远程中继，地址必须现建 relay 才有，用户还没点
播放就先给 6 台建 6 条 P2P 会话既占观看位、也让设备空跑上行带宽。现在点播放走一遍
`open()`（relay 握手 2–4 秒 + 等 GOP），`_urls` / `_prefetching` / `prefetch_urls` /
`prepare_streams` 全部删除。以前那套的收益记在这里备查：进页面等预热完成再点，出画
从约 3 秒降到约 2 秒——省的是取址那一段，**不包括**播放器连流和等 GOP。

格子里的空态是**封面 + 播放键**。封面 = 这一路播过的最后一帧，模糊后落盘在
`cache/thumbs/<did>.jpg`（`ui/thumbs.py`），所以重启程序后还在。播放中每
`THUMB_REFRESH_SECONDS`（10 秒）把当前帧刷一次；停播 / 换布局 / 离开页面前把最后一帧
存一次。同一张图（480×270）既是左侧列表的缩略图（画的时候缩到 168×94），也是格子的
整幅封面——一份存档两处用，不必为一个画面留两个文件。

这顺带解释了另一个报障：点过「全部停止」再换布局，"画面会丢失、得重新拖"。设备其实
一直留在格子里（`prefs.monitor_cells` 没动过），只是当时格子没有空态可画，停播后只剩
一个黑框，和"这一格本来就是空的"长得一模一样（2026-11-19 用户报）。现在
`CameraCell.set_device()` 一律把 `CameraView` 建出来，空态自带封面与播放键，换布局后
点一下播放就接着看。

**缩放方式按承担的任务定，不能一套走到底。** `CameraView` 的 `paintEvent` 里只有一个
`scale`：`set_contain_fit(True)` 取 `min(宽比, 高比)`（整幅可见、留边），`False` 取
`max`（填满、裁边）。卡片墙与详情页是 `False`——它们是一长条，裁掉上下比两侧留黑好看；
**监控页格子是 `True`**：格子宽高比和 16:9 对不上（单窗口 1.37:1、`1+2` 的格子 2:1），
按 cover 画会裁掉一块（单窗口约裁两侧 23%、`1+2` 主窗约裁上下 14%），多路同看时
"看全"比"填满"重要（2026-11-19 用户报"只按高度拉伸，宽度也要算"）。留边用
`_VIDEO_BG` 兜底，深色主题下看不出来。

**取址结果靠主线程定时器收，它必须被 start。** 监控页每一格的 `open()` 在子线程跑
（可能要重启 go2rtc、要等网络），结果进 `SimpleQueue`，再由一个 **80ms 的 `QTimer`
在主线程**取出、`claim` 所有权、`view.play()`——跨线程不能直接碰 Qt 控件，所以不能省
这一步。`_start()` 里除了起线程，还必须 `self._poll.start()`；最初漏了这一句，真机
表现是**拖进格子后永远停在「正在取流…」**（线程早跑完了、地址也在队列里，就是没人取，
2026-11-19 用户报）。详情页 `_cam_poll.start()` 是同一个模式，两边都要有。
`verify_monitor_page.py` 第 6b 组钉住了"发起取址后定时器在跑、结果取走后清 pending 并
停表、失败原因写进格子"。

**顶栏与另两页是同一套皮肤。** 2026-11-19 用户报"标题字体、右上按钮样式跟耗材页不一样"，
真相不是排布差了，而是本页 `_qss` 里**压根没写 `QLabel#PageTitle` / `QLabel#PageHint`
这两条**——标题退回 13px 正文，统计文字也跟着变成正文色（`monitor_page.py` 里原来只有
`SourceName` / `CellName` 那些页面内小标签）。现在这两条与耗材页逐字相同，三页标题的
字号 / 字重 / 颜色只认它们。

标题仍然包一层容器再 `AlignTop` 贴 8px 顶边：右侧控件（33 高）比 26 高的标题行高，
直接放进 `QHBoxLayout` 会被拉伸到 33 再垂直居中，整行文字低约 3.5px（耗材页 11-18
已经踩过一次）。右上「布局」下拉固定 132 宽，与耗材页那两个下拉同宽；「全部停止」
用下拉同一套皮——`field_bg` 底、`field_border` 描边、9 圆角（原来写的是"透明底 +
通用 border"，深色下几乎看不出是按钮）。**高度不在 QSS 里写 min-height**，代码里取
`cb_layout.sizeHint().height()` 固定：同一套样式在离屏与真机字体行高下会量出两个值
（确认框那次 13 vs 32）。`set_palette` 要重下发 `_qss` 并重设按钮高度，否则换主题后
标题和按钮停在上一个主题。

验证：`scripts/verify_monitor_page.py`（仲裁与页面）、`verify_camera.py`（原有的单路
链路未受影响）、`verify_camera_release.py`（release 删流 / 热加 / 热更都不重启进程）。
顶栏那几条在第十组钉住：标题 20px/Bold、提示 12px、按钮与下拉等高、
下拉 132 宽；第 11–14 组钉住"进页面不自动播 / 「全部停止」后换布局设备不丢 / 封面 10 秒
节流与停播存最后一帧 / 预热地址命中与 epoch 失效后重取"。调研与实测数字见
[`docs/reference/camera-wall-layout.md`](../reference/camera-wall-layout.md)。

### 关中继之后要删掉那条流，改源/加源都不重启进程（2026-11-29）

**症状**：监控页"退出再进来、点播放"偶尔卡在「正在取流…」——实测 **62.6 s** 才出画面；
同一次进程里第一轮只要 3.4 s。局域网偏好下没有这个现象。

**根因**：`PlaybackOwnership._release_one` 停播时会 `camera_service().release(did)`，
把 relay 会话关掉。但 go2rtc 里那条源的生产者不会跟着停（消费者断了它还在，`/api/streams`
里 `producers` 一直在）。于是一个**废掉的生产者**留在 Stream 上：它的 CS2 连的是已经
关掉的 relay 端口，而源 URL 一个字没变——下一次取流照样命中 `_same_source` 的
"复用现有流"，消费者一个包都收不到，直到 ~60 s 后（RTSP `Session: timeout=60` 那一档）
它自己散架、重新拨号才出画面。

**做法**（`core/camera.py`，全部是单流级 `/api/streams` 增删，**不重启进程**）：

1. `release(did)`：`runtime.drop_source(did)` = `DELETE /api/streams?src=cam_<did>`
   （实测 27 ms），生产者跟着停，不会再留着连死端口。放在服务锁里**同步**做——后台删会和
   "用户马上又点开"撞车：PUT 刚把新流建好，迟到的 DELETE 又把它删了。
   **2026-12-02 晚改：流照删，relay 不再立刻关**——转成"闲置"挂一个
   `RELAY_IDLE_SECONDS = 120` 秒的定时器（`_idle_relay` / `_expire_relay`），期间重开
   直接复用那条隧道（`_ensure_relay` 复用时会撤掉定时器）。理由：只走远程之后每条 relay
   都要现做云端授权 + 2–4 秒握手，"关掉页面又点开"是最常见的动作，留着能省 3–6 秒。
   代价是这两分钟里仍占设备一个观看位（上限 3 路）。
2. `_open()`：判据从只看 `_same_source` 变成 `_same_source(...) and has_stream(did)`；
   源变了或流被删过 → `runtime.set_source(src)`（先 `DELETE` 再 `PUT`，3–5 ms）。
3. ~~`prepare()`：进程在跑时逐条热加缺的那几条，不重启~~。**2026-12-02 已无调用者**：
   只走远程后源地址要现建 relay 才知道，`prepare()` 换成了 `warm()`——只暖子进程和换票
   缓存，一条源都不登记，"热加缺的那几条"这件事本身没了意义。
4. ~~`MonitorPage.prepare_streams()` 是后台线程~~（`prepare()` 要拿取流服务那把锁，而它
   可能正被 relay 握手占着几秒，同步调会让进页面卡住，实测 864 ms → 8 ms）。**2026-12-02
   随预热整条删除**，现在 `showEvent` 一个取流调用都不发。

**为什么必须 DELETE 再 PUT**：同名 `PUT` 在 go2rtc 里只是换一个 `Stream` 对象
（`internal/streams/api.go` 的 `New()`），旧生产者 goroutine 不会停，会留着连已废弃的
端口——这正是上面那个 60 s 的坑。`DELETE` 才会真的 `Stop()`。实测：只 `PUT` 同源，
旧生产者照样在，卡 90 s 未恢复；`DELETE` 后 `/api/streams` 里条目直接消失。

**实测**（069a01，远程中继，`scripts/probe_monitor_load.py`）：

| | 改前 | 改后 |
|---|---|---|
| 进页面（show+prepare） | 864 ms / 163 ms | 8 ms / 7 ms |
| 点播放→出画面（第 1 轮） | 3.4–3.9 s | 4.3 s（含冷起 go2rtc） |
| 点播放→出画面（退出再进来） | **62.6 s**（卡死） | **2.0 s** |
| 局域网偏好，第 1 / 2 轮 | 2.5 / 1.6 s | 2.5 / 1.6 s |

**多路同屏（远程）不再是已知代价**：以前每新开一路 relay，`host/port` 变化 = 换源 =
整进程 `restart()` = 正在播的其它格直接 `Demuxing failed`（且不会自愈，得手点重试）。
现在换源只 DELETE+PUT 这一条流。`scripts/probe_camera_multiview.py` 实测：真机在播时
热加一路 **23 ms**、删掉 **4 ms**，那 6 s / 4 s 里老路照常出 122 / 80 帧，一帧没断。

教训：**中继是"进程外的一段传输"，它的生死和 go2rtc 的生产者不是一回事**。凡是
"关闭了某条链路但源还在配置里"的动作，都要问一句 go2rtc 那边是不是留了个僵尸；
只改 Python 侧的对象生命周期是不够的。另外 go2rtc 的 `PUT` 不是"覆盖重建"，
要真正替换一条流必须 `DELETE` 再 `PUT`。

### 声音：go2rtc 一直在取音轨，Qt 只是没接输出设备

`xiaomi://` 的 `audio` 参数是**真参数**（`pkg/xiaomi/miss/client.go` 的 `StartMedia`
直接拼进 MISS 的 `enableaudio`），**不写默认 "1"**。所以以前局域网分支没写它——
音轨其实一直在流里，只是 `QMediaPlayer` 没配 `QAudioOutput`，Qt6 的语义就是"无声"。
跨网分支当时写死了 `&audio=0`，纯粹是因为没人听、省一点带宽。

实测（`chuangmi.camera.069a01`，局域网，`scripts/probe_camera_audio.py`）：

| 事实 | 数据 |
|---|---|
| 音轨格式 | `audio, recvonly, OPUS/48000/2`，Qt 解出来是 `48000Hz 2ch Float` |
| 能不能解 | 一路 8 秒收到 **121 个**音频 buffer（`QAudioBufferOutput` 为证） |
| `hasAudio()` 何时为真 | `LoadingMedia=False → LoadedMedia=True`，**必须挂 `mediaStatusChanged`** |
| 开音频拖不拖首帧 | ~~3.96s vs 3.92s，噪声级差异~~ **这个结论 2026-11-29 被推翻，见下** |
| 关掉音轨（`audio=0`） | 轨道只剩 `video, recvonly, H265`，`hasAudio()` 全程 False |

同一个 medias 里还会有一条 `audio, sendonly, OPUS/48000/2`：那是 go2rtc 默认挂上的
**对讲（backchannel）声明**，不是这台摄像头在发音频。本程序不碰它（只收），看到它
不必以为是 bug。

#### 更正：音轨确实拖慢首帧（2026-11-29）

上面那行"3.96s vs 3.92s"是**实验不够灵敏**时得出的错结论。当时的对照组是
`audio=0`（摄像头根本不发音频），两组首帧都被"等一个 GOP"主导（3.9 s 上下、
相位随机 ±1 s），0.8 s 的差异被波动盖住了。

换成"同一个 producer，只换 consumer 要哪条轨"再量，差异就出来了（局域网、
`scripts/probe_camera_carrier.py`，正序/倒序各跑一遍）：

| consumer 订阅 | 首帧均值 |
| --- | --- |
| 全部（`rtsp://…/cam_x`） | **2.37 s** |
| 只要视频（`?video`） | **1.59 s** |

原因是 ffmpeg 的 `avformat_find_stream_info` 要等**每一路流**都拿到首包才返回，
而这台设备的 OPUS 音轨比视频包晚到 0.5–0.9 s。所以不是"音频占带宽"，是
"播放器在等音频"。

于是实现改成**分轨**（`ui/camera_view.py`）：

- 主播放器 `?video`；点喇叭时才起旁路 `QMediaPlayer` 订阅 `?audio`（同一个 producer，
  不额外占观看位），实测 0.06–0.12 s 出声、画面一帧不重连；
- 静音时旁路不存在；暂停时一起暂停；停播 / 换承载面按既有规则处理；
- 喇叭的显隐不再看 `hasAudio()`（主播放器没有音轨，恒为假），改看 `_audio_ok`：
  默认认为有，旁路真报错才收起。

于是实现（2026-11-29 起是**分轨版**，不是一条流里带音轨）：

- `_ensure_player`：建 `QAudioOutput`、音量固定 1.0。主播放器只订阅视频轨，所以这个
  输出其实不出声——留着是为了换承载面（`take_playback` 要搬它）和旧会话兼容
- 旁路：`_ensure_side_audio()` 建第二个 `QMediaPlayer` 订阅 `?audio`、不设 videoSink；
  `_drop_side_audio()` 停掉并销毁。只在**非静音且已在播**时才建
- 喇叭键：`_RoundButton` 的喇叭图标（静音加一道斜线），显隐看 `_audio_ok`
- 静音 = 把旁路整个扔掉（不是 `setMuted`）；取消静音 = 重新建，0.06–0.12 s 出声。
  这样静音时不多一个解码器、不多一条本地 RTSP 连接

几个刻意的选择：

- **每次开播都从静音开始，而且不落盘**。点播放是为了看画面，不该先把家里/店里的
  声音放到当前环境。声音状态只属于**这一次观看**：`play()` 里重置成静音，而暂停/继续
  （`toggle`）与换承载面（`take_playback` / `adopt_playback`）都不经过 `play()`，所以
  它们保持原状。**回放换段也不该把它拨回去**：段中热跳本来就不经过 `play()`，段尾
  之后重开要经过，所以 `PlaybackWindow._on_opened` 在 `play()` 之后把开关接回来
  （详见下面「声音开关要跨换段保持」）。曾经把它写进偏好（`prefs.camera_muted`），用户实测后否掉了——"昨天
  点过一次喇叭"不该让今天打开就出声，重启、换设备、隔天都一样。偏好里的这个键随
  v8 一起删掉，老文件里读到直接忽略
- **喇叭键在卡片墙也有**。2×2 实时画面卡同样会出声，不给关的地方就只能去关系统音量
- **右下角整排一条显隐规则**，不给任何键开例外：`hover and state in (playing, paused)`。
  曾经让静音时的喇叭常驻、独立窗口键在有画面时常驻，结果是同一排里三个键各有各的
  出现条件——用户学到「这里的键悬停才出」，然后发现有一个不遵守，就会在别处找不到暂停；
  常驻的键还一直挡着画面。整排一起进、一起退，位置靠 `_place_buttons` 按「这套键里会
  出现哪些」算好，所以显隐不会让剩下的键横跳。键内再按语义各让一步：暂停键只在
  `playing` 出现（已暂停时中央已经是播放键），喇叭按 `_audio_ok` 出现（默认认为有，
  旁路报错才收起）
- **三个小键同尺寸**（`_SIDE_BTN` / `_SIDE_BTN_COMPACT`，30 与 34）。26/30/34 混排会
  让人觉得它们权重不同，也让这一排像随手摆的；中央播放键是主操作，才故意大一号
- **`take_playback` 把 `audio_out` 和旁路播放器一起搬**（`side_player` / `side_out` /
  `audio_ok`）。它们都是独立 QObject，不搬的话声音留在旧控件上、新控件以为自己静音了；
  搬漏一个就是「换窗口后没声音」
- 没有音轨（设备没麦克风 / `MIHOME_CAMERA_AUDIO=0`）时按钮直接不出现，不做一个
  点了没反应的按钮

**跨网音频未实测**：relay 是纯 UDP 转发（不解析负载），音频与视频走同一条通道，所以
理论上能过来；但只有离开局域网才能验。出问题时先用 `MIHOME_CAMERA_AUDIO=0` 把音轨
整条关掉，再判断是 relay 的问题还是解码的问题。

不做音量滑杆、不做对讲（go2rtc 有 `backchannel.go`，是另一件事：要麦克风权限与回声
消除）。

### 存储卡回放（2026-12-02）

回放走的是**同一条 MISS 会话**，不是另一套 replay 连接：控制通道 1 读 RDT 索引、
`0x10d` 起一段、媒体包继续走通道 2。设备给的索引本来就是「起点 + 时长」的段列表
（实测 8531 段 / 覆盖 5.9 天，60 s 为主、首尾相接、带事件位）。

**程序侧三块**

| 位置 | 做什么 |
|---|---|
| `Go2rtcRuntime.set_source(src, playback=)` / `set_live()` | 同一路源在 `xiaomi://` 与 `xiaomipvr://` 之间换，**流名不变 → RTSP 地址不变 → 观看位不变** |
| `Go2rtcRuntime.records(did)` | 一次读全索引（0.75 s / 516 KB），回放窗口打开时取一次，不分页 |
| `Go2rtcRuntime.jump_playback(did, start, dur)` | 已经是回放流时换段，不重连（实测 456/525/491 ms） |

**为什么复用观看位**：一台设备只有 3 个位，回放和直播各占一个不划算。用户明确定过
「看录像时把直播断了」——`set_source` 的 DELETE + PUT 天然就是这个语义。UI 上打开回放
窗口会让正在看的实时画面断掉，这是**预期行为**，不是 bug。

**热跳的三个必要条件**（缺一个都会让"以为在放回放、其实画面没动"）

1. `Producer.Jump()` 非阻塞投递，`Start()` 循环里发 `0x10d` 后置 `awaitIDR`，**丢弃
   非 IDR 帧**——设备收到新命令后还会先补 1–6 个上一段的 P 帧，不挡会闪回旧画面。
2. `DropMedia()` 清掉通道里在途的旧包（缓冲可能压着几帧）。
3. **时间戳与序号要平移**：设备在换段首帧给 `Timestamp=0 / Sequence=0`。原样转发时
   RTSP 客户端报 `RTP: PT=61: bad cseq 0000`，实测帧率掉到 7.5 fps。做法是平时完全
   沿用设备值（offset=0，与上游逐字节一致），只在换段第一帧算
   `offset = 上一帧输出 + 3000 − 新段设备值`；音频序号用同一个 offset。

**热跳只在"这一段正在播"时有效**：段尾之后设备已经停推，热跳接口照样回 `ok`、
但一帧都不来，必须换新会话（见下面「段尾之后不能再热跳」）。

**只许点索引里真实存在的段**：给一个不存在的起点，设备不回数据，`SetDeadline` 打在
底层 `net.Conn` 上，cs2 的 worker 一超时就退出，整条连接废掉（之后写命令全失败）。
所以列表是数据驱动的，不提供自由输入时间。

**组件版本要对得上（2026-12-02 真机踩过）**：补丁进了源码不等于机器上的 exe 有这条
路由。开发机装的是 12-01 那份（三个补丁、只有云台），点「录像回放」直接弹"不可用"——
**提示是对的**，`<data>/go2rtc/go2rtc.exe` 里搜不到 `api/xiaomi/records` /
`xiaomipvr`。换组件：`python scripts/install_go2rtc.py --patched --force`，或者直接
把 Release 里那份 exe + `BUILD.txt` 拷进 `<data>/go2rtc/`。核对办法：`BUILD.txt` 的
`patches=` 末尾要有 `go2rtc-playback.patch`，sha1 段最后一段是补丁的 sha1 前 8 位。

探测分三态（`CameraService.playback_state()`），**别把"没起来"说成"不支持"**：

| 答案 | 什么情况 | 界面怎么说 |
|---|---|---|
| `yes` | 路由在（200 + `{"ok":false}`，故意用不存在的流名，不碰真设备） | 开窗口 |
| `no` | 路由 404 = 旧构建 / 官方构建，**按构建缓存一次** | 提示换组件并给出命令 |
| `idle` | go2rtc 还没起（`_runtime` 为空 / 没端口）或探测超时，**不缓存** | 让用户等画面出来再点 |

**窗口**：`ui/playback_window.py`，左侧「天 → 小时 → 分钟段」三级懒加载（8531 段不能
一次全建），右侧 `CameraView` 走 `set_stage_mode(True)` 撑满。播到段尾设备按
`autoswitchtolive=0` 自己停，`CameraView` 新增的 `finished` 信号据此显示"已播完"。
**自动连播是 2026-12-08 才有的**（段尾前 2.2 秒热跳下一段，见「自动连播」那节）：
只接**紧邻**的下一段，中间有空洞就停在「这一段已播完 · 选下一段继续」，窗口右上
可关。原先"不自动播下一段"的理由是跳转要 3–7 秒，段间是 0 断档（只是各少看 3 秒）。

**左侧列表的展开箭头要自己画（2026-12-02 用户报「最左侧有个控件但看不到也交互
不了」）**：`QTreeWidget::item` 设了 `padding` 和 `background`/`selected` 背景之后，
Qt 自带的 branch 指示器（那个小三角）会被**item 背景盖住**——箭头看不见，但它占着
一块 0 宽/被覆盖的区域，点上去也没反应，整张列表等于没法展开。修法不是调 padding，
而是**不用它**：

- `setRootIsDecorated(False)` + 样式表里 `QTreeView::branch{image:none;background:
  transparent;border:none;}`，把三个层级的原生指示器全关掉（只关 root 不够，**子
  节点照样会画**，会出现"我画的箭头 + Qt 箭头"两个并排）；
- 行首用一个字符箭头 `▸` / `▾`（`_ARROW_SHUT` / `_ARROW_OPEN`）画在**文字里**，
  展开/收起时由 `itemExpanded` / `itemCollapsed` 换成另一个字符；不带箭头的原文
  存在 payload 的 `label` 里，段节点没有 `label` 所以行首不留空位；
- **整行点击就是开关**（`_on_item_clicked` 里 `setExpanded(not isExpanded())`），
  没有"只能点小三角"的隐藏区域；`setExpandsOnDoubleClick(False)` 免得双击连开带关。
  段节点点击仍是播放。

**进度条与拖动（2026-12-02 加）**：画面下方一行「进度条 + 00:12 / 01:00」。

- 总长用**索引里的时长**，不用播放器的 `duration()`：RTSP 直播流的 duration 恒为
  `-1`，拿它画进度条会永远不显示。
- 进度要减掉 `_seg_base`：热跳不换 RTSP 会话，`position` 是从整条会话开始累计的，
  不减基线就会显示成"第 8 分钟 / 共 1 分钟"。
- 拖动**不再走 `QMediaPlayer.setPosition()`（2026-12-03 改）**：真机日志证实 RTSP 源不可
  seek（`Cannot set loops for non-seekable source`），`position` 只会照旧往前走。现在改走
  go2rtc 的段内 `offset` 热跳：`POST /api/xiaomi/playback?...&offset=<秒>` 让 producer
  原地重发一条 0x10D（`go2rtc-playback-seek.patch`），不换会话、不重连。
- 旧版（2026-12-02）的"1.2 秒后核对位置、没到就判定不支持"已作废：它面对不可 seek 的
  流永远会失败，只会把滑杆永久置灰。现在改为启动时用 `probe=1` 探测组件能力：旧组件
  明确提示"当前取流组件不支持段内拖动"，新组件才允许拖。
  **2026-12-04 用户真机实测：点轨道 / 拖动都能跳到目标位置**，设备采纳 `offset`；
  这也是"不可 seek 的 RTSP 源也能拖"的最终解法，别再回头试 `setPosition`。
- 未选时间段时右侧**不显示播放器**：占位提示"在左侧选择一段录像开始播放"，进度行仍
  保留但置灰。以前 CameraView 空态自带播放键，点下去没有段可播，只会一直加载
  （2026-12-03 用户报）。
- 进度行**常驻**：换段时不再 hide/show，避免进度条消失—出现的闪烁。
- 滑杆用 `_SeekSlider`（继承 `SafeSlider`：滚轮只滚页面，不悄悄改进度）。**点轨道
  任意位置直接跳到该处**，不用先抓住圆点；抓圆点拖动仍走原生逻辑（2026-12-03 用户要求）。
- 回放窗口的 `CameraView` 传 `allow_popout=False`：右下角不再出现"收回详情页"，
  那里没有详情页可回。摄像头右下角按钮的悬停提示统一走 `ui/tooltip.py` 自绘气泡，
  不再用原生 `setToolTip`（原生方底圆角在 Windows 上盖不住四个角）。
- 暂停中换段/拖动进度：热跳只换 producer，`QMediaPlayer` 还停在 `PAUSED`。
  现在换段后调 `resume_after_switch()` 主动 `play()` 并收回 `LOADING`——用户点
  一个时间段就一定会自动播，暂停键不会把下一段留在"加载中 + 播放键"叠着的状态
  （2026-12-03 用户报）。
- 列表读取每轮都打 `回放读列表 第N次 … prepare=… records=…` 到 `camera.log`；
  第一次 MISS 握手最长等 20 秒，4 秒还没回来时状态行会补一句"设备响应较慢"。

**关闭回放窗口后详情页要回空态（2026-12-03 用户报黑屏）**：打开回放时详情页被 `stop()`
了，状态停在 `STOPPED`（既没有播放键也没有重试键）。关窗后无条件 `show_idle()`；如果
打开前正在看直播，再清掉旧地址重新 `open()`，由 `_open` 确保源已切回直播。

**关闭回放窗口的换源请求必须幂等（2026-12-03 日志定位）**：`_restore_live` 在后台线程
等锁，可能在新一轮回放起播之后才执行；无条件 DELETE+PUT 会掐断正在播的 RTSP 连接
（Qt 只报 `Demuxing failed -10054`，go2rtc 侧没有错误行）。现在关窗只调
`CameraService.leave_playback(did)`：**只在仍是回放源时**才删流 + 关掉这条隧道
（relay 关闭会发 MSG_CLOSE，设备立刻放掉回放会话）。换回直播由随后详情页的
`open()` 在新隧道上重建；`_open` 自身也加了同样的判断——只要这一路还是回放源，
`playback=None` 的取址会先换隧道再 PUT 直播，保证"谁先拿到锁"都不影响结果。
旧 worker 在 `service.open` 前还会用 token guard 再确认一次，避免把源改回旧段。

**读索引前必须让出直播（2026-12-02 真机踩到的坑）**：设备同一时刻只认**一条** MISS
会话。直播正推着的时候另开一条去读索引，设备干脆不回包——实测卡满 20 秒，界面只剩
一句 `读取失败：读录像索引失败：timed out`。所以：

1. 打开回放窗口时，详情页先把**自己的画面停掉**（`playbacks().release()`），
   且必须在**建窗口之前**做——窗口一构造就开始读索引了；
2. `CameraService.records()` 再兜一层：这一路还有消费者就先 `detach()`
   （DELETE + PUT 同一条直播源：生产者被打断，没有消费者的流不会拨号）；
3. Python 侧 HTTP 超时给 **45 秒**，比 Go 里 `Client.Records` 的 20 秒长——
   否则两边同时到点，用户看到的是 urllib 的 `timed out`，而不是 go2rtc 报的
   `miss: records timeout`，两种话该给的下一步动作完全不同；
4. 失败时状态行右侧出现**「重试」**，不用关窗重开。

**读索引会偶发失败，所以要自动重试（2026-12-02 第三次真机，用户报「失败率高、要反复
点重试」）**。失败有两种长相，都在 UDP 握手上，跟"卡里有没有录像"无关：

- `远程中继没有响应（检查网络后重试）`——relay 的 `RLY_TO` 发现阶段没人应答；
- `read udp [::]:65126: i/o timeout`——relay 通了，但设备对 MISS 的 32108 握手
  （`msgLanSearch` → `msgPunchPkt` → `msgP2PRdy`，Go 侧 deadline 5 秒）一个字没回。

两者都是**换个会话再来一次就好**。所以 `PlaybackWindow._load_worker` 自己重试：
最多 3 次，间隔 1 s / 2 s，**每次重试前先 `CameraService.reset_relay(did)`**——上一轮的
relay 可能只是半死（握手成功、上游已断），在它上面重试只会再超时一次。注意是
`reset_relay` 不是 `release`：后者现在只挂一个 120 秒闲置 TTL，会话会被原样复用。
重试时状态行写"没连上，正在重试（2/3）…"，全部失败才露出「重试」按钮并写"已自动重试 N 次"。

哪些失败值得重试由 `CameraError.kind` 决定（`camera.retryable()`）：`offline` /
`no_binary` / `auth` / `not_camera` / `unknown_device` / `cancelled` 一次就停，
重试只是让用户多等十几秒。同时 `records()` 把 Go 那句原话翻译成
"设备没有响应（可能刚断开上一路画面）"并标 `device_timeout`——原来的
`read udp [::]:65126: i/o timeout` 既看不出原因也给不出下一步。

`CameraService.records()` 现在**每次都 `detach()`**（DELETE + PUT 那条直播源，27 ms、
没有消费者就不拨号），不再只按"有没有消费者"判断：刚停掉画面、producer 还挂着的那几秒
消费者是 0，但设备那边的 MISS 会话还在，索引请求照样石沉大海。

**回放一直在加载：别再拆 relay，也别重起第二条 MISS 会话（2026-12-02 晚真机）**。
用户报"点了一段，一直转圈播不出来"，界面停在「正在打开…」+「正在重新连接…」。三处
一起改的，缺一条都会复现：

1. **打开回放窗口前先彻底让出设备（2026-12-03 修正）**：只 `self._camera.stop()` +
   `playbacks().forget()` 不够——播放器停了，go2rtc 的 live producer 和设备侧 MISS
   会话不一定马上散，直接读索引会 20–45 秒零响应。现在详情页还会取消所有在途的
   播放意图（`_cam_wants_play` / `_cam_job_token` / 轮询 / 看门狗），并在传
   `takeover=was_live` 给窗口；窗口的 `_load_worker` 在第一次读之前调用
   `CameraService.yield_device(did)`：删流 + 关 relay（发 MSG_CLOSE），设备立刻
   放掉会话，`prepare_index` 再用新隧道重铺。详情页本来就没在播时不走这一步，
   读索引仍是 1–2 秒。
2. **换段优先热跳，不看播放器状态**：原来只在 `PLAYING/LOADING/PAUSED` 时走
   `jump_playback`，其余情况走 `open()`，而 `open()` 是 `set_source` = DELETE + PUT =
   **新开一条 MISS 会话**。设备同一时刻只认一条，新那条就一直卡在初连上直到超时。
   现在条件加上 `CameraService.is_playback(did)`：只要这一路已经是回放源就先热跳，
   热跳失败（producer 真的没了）才落到 `open()`。
3. **首帧看门狗 + 状态行跟着播放器走**：`go2rtc` 拨号失败时 RTSP 不会报错，播放器
   就一直停在 LOADING，界面是一圈永动的转圈。`_frame_watch`（取址 30 秒 / 起播 15 秒）
   到点没出画面就写"画面没出来，点右侧重试"并露出「重试」；`state_changed` 接进
   `_on_view_state`，出画面后状态行回到"18:01:44 – 18:02:44 · 60 秒"，不再永久停在
   "正在打开…"。`_on_retry` 有当前段就重播这一段（不重读整张索引）。

**起播失败要自动重铺源；go2rtc 的 404 必须翻译（2026-12-02 第四次真机）**。用户报
`[rtsp] Failed reading RTSP data: Error number -138` +
`Could not open media ... Invalid data found when processing input`。查清楚两件事：

1. **那句 "Invalid data found" 里没有任何信息**。go2rtc 在 `Stream.AddConsumer` 里
   **同步** `prod.Dial()`，拨不通就直接让 RTSP 回 404——本地起实例实测：源真的拨号失败
   是 `0.57 s → 404`，和"流名根本不存在"（`0.00 s → 404`）长得一模一样。真正的原因
   只写在 go2rtc 自己的日志里：`WRN [rtsp] error="streams: ..." stream=cam_<did>`。
   而那份日志以前每次启动都用 `wb` 清空，用户一重启证据就没了。
   → 现在启动前把上一份改名 `go2rtc.prev.log`；新增
   `Go2rtcRuntime.last_stream_error(did)`（读尾部 400 行，只认 90 秒内、认流名不串流）
   + `explain_stream_error()` 把 `401` / `i/o timeout` / `no route` 这些翻成人话；
   `_give_up()` 还会把"原因 + go2rtc 尾部 8 行"写进 `logs/camera.log`，用户只要说
   "看不了"就能定位到哪一步断。
2. **读完索引马上起回放，撞的是 relay 的单客户端槽，不只是"设备会话没释放"**（2026-12-02
   深夜实测，推翻上一版"等 1.5 秒就好"的判断）。补丁里的 `Client.Records()` 结束只
   `defer client.Close()`（关 socket），**不发 `MSG_CLOSE`**（`cs2` 的 `msgClose = 0xF0`
   只在收包时被 skip，代码里从来没主动发过）；而 `core/relay.py` 的 `_from_client` 只有
   一个 `self._client` 槽——记住**最后说话的那个** 127.0.0.1 端口，设备回来的包全发给它。
   于是读索引那条 UDP 会话还挂着、紧接着的 producer 拨号就永远收不到回包：
   go2rtc 在 `AddConsumer` 里同步 `Dial()` 且**不设超时**，RTSP 连 DESCRIBE 都不返回。
   → 现在 `PlaybackWindow._load_worker` **拿到索引就先 `reset_relay(did)`**（换一条新
   隧道；`session.close()` 顺手给 relay 发 `MSG_CLOSE`，设备那边才真的放掉会话），
   再 `emit` 把列表交给界面。同一段录像实测：

   | 做法 | RTSP DESCRIBE |
   |---|---|
   | 复用读索引那条隧道 | **15.00 s 超时**（往后再等也一样） |
   | `reset_relay` 换新隧道 | **0.78 s 返回 200 OK** |

   端到端（索引 → reset → open(playback) → QMediaPlayer `?video`）：**2.25 秒出首帧**，
   2960×1666。
   → `_SESSION_SETTLE` 因此从 1.5 秒降到 **0.4 秒**：换隧道已经把设备侧会话主动关掉了，
   不需要再靠超时硬等。**别再把它调回去当"解决方案"**——它治不了单槽冲突。
   → 仍然失败就自动重铺源：`_retry_open()` 里的 `reset_relay` 在**后台线程**做
   （`_open_worker(..., fresh=True)`），主线程只排定时器；在 `closeEvent` 里等这把锁就是
   卡死。最多 2 次、间隔 1.5 / 3.0 秒。
   → 首帧看门狗到点（15 / 20 秒）若**从没出过画面**，也走同一条重试，不再只写一行字
   让人点按钮：Dial 挂在脏隧道上等下去永远没结果。
   → `CameraView.set_auto_reconnect(0)`：回放不要"重连同一个已经死掉的地址"，那次重连
   只会再吃一个 404；换隧道这件事归回放窗口管。只有**从没出过画面**才算"没打开"会重试，
   播过再断是另一回事（`_played_ok`；**热跳成功不再置这个标记**——热跳只代表请求被受理）。

顺带：`[qt WARN] Unknown hw device type "none"` 是 Qt 不认识我们用来关硬解的
`QT_FFMPEG_DECODING_HW_DEVICE_TYPES=none`（见 `ui/camera_view.py` 顶部），纯噪声，
已进 `core/applog.py` 的 `_QT_KNOWN_NOISE`。

**在「正在打开」时点关闭，整个程序卡死（2026-12-02 真机，与上面同一个根）**：
`PlaybackWindow.closeEvent` 原来同步调 `camera_service().set_live(did)`，而它要拿
`CameraService._lock`——那一刻起播线程的 `open()` 正握着这把锁做 relay 握手（正常
2–4 秒，不通时 20 秒）。主线程在关闭路径上等锁 = 窗口关不掉、标题栏点不动、整个程序
像死机，最后只能杀进程（现场留下一个孤儿 `go2rtc.exe`：`runtime.json` 里的 pid 还在
监听 1984/8554，程序却没了）。

- `set_live` 甩到 daemon 线程（`PlaybackWindow._restore_live`，2026-12-03 起换成
  `leave_playback`），关闭路径一步都不等；
  `verify_playback_window.py` 用"让收尾动作睡 1 秒，量 `close()` 耗时 < 0.5 秒"钉住。
- 同一条道理：`_retry_open` 的 `reset_relay` 也搬进后台（`_open_worker(..., fresh=True)`），
  主线程只排 `QTimer`。
- **红线**：主线程（尤其 `closeEvent` / 按钮回调）不许调可能长时间持锁的方法——
  `open` / `reset_relay` / `records` / `prepare_index` / `set_live`。这些都只允许出现在
  工作线程里。`release()` 例外：2026-12-03 起它保证不阻塞（锁忙转后台延迟释放），
  UI 线程可以安全调用。`shutdown()` 已改成 `acquire(timeout=2.0)`：拿不到就只
  收 go2rtc 子进程、跳过 relay（进程都要没了，socket 交给 OS），免得从托盘退出时"点了
  没反应"。

**读索引前还要把流铺回去（2026-12-02 第二次真机，`unknown stream`）**：上面第 1 步的
`playbacks().release()` 走远程时会连 relay 一起关，`CameraService.release()` 顺手把
这条流从 go2rtc 删掉（那是 11-29 的 60 s 卡顿修复）；也可能这条流压根没登记过
（从监控页进详情、go2rtc 在跑但没这台）。而 `/api/xiaomi/records` 是先用
`streams.Get(name)` 找流、再挑 `xiaomi://` 前缀的源，**流不在就回
`unknown stream: cam_<did>`**。所以 `CameraService.prepare_index(client, node)` 成了
读索引的前置动作（只登记、不取流）：

- 流在且是直播源 → 什么都不做；
- 流被删了 → 按**它上次走的那条通道**重铺（`old.remote` 决定 LAN / relay；不能拿
  陈旧的 `127.0.0.1:<已关端口>` 去 PUT）；
- 现在是回放源（`xiaomipvr://`）→ 换回直播源，否则 API 回 "stream has no xiaomi source"；
- 从没登记过 → 走一次 `open()`。

`records()` 自己只做能力校验（流不在 / 是回放源就给一句能操作的话），不再负责铺源。
起段那边同一条通道（只有远程中继），`open(..., playback=...)` 不再需要通道参数。

**验证**：`scripts/verify_camera_playback.py`（URL 拼接 / 换源 / 索引解析 / 超时话术 /
读索引必让出 / 热跳降级 / 三态探测 / 铺源四种情形 / go2rtc 侧真因的读取与翻译，
48 项）、`scripts/verify_playback_window.py`
（三级懒加载 / 点行展开与箭头 / 点段走 open / 在播与"已是回放源"都走热跳 / 首帧看门狗 /
重试重播这一段 / 失败自动重试 / 离线不重试 / **读完索引就换隧道** / 看门狗先自动换隧道 /
**关窗不等锁（set_live 甩到后台）** / 起播失败自动换隧道重铺源 / 重试用完说真原因 /
**列表提示在列表区** / **加载中关窗不卡** / **锁忙时 release 立即返回**，66 项）、
`scripts/verify_camera_release.py`（流立刻删、relay 闲置到期才关、期间重开复用）、
`scripts/verify_camera_autoplay.py`（详情页不自动起流）。
真机协议层结论见 `docs/reference/mijia-desktop-video.md` §6.2。

**加载慢时关窗又卡死：锁还是被长操作占着（2026-12-03 真机第二次）**：
`closeEvent` 里的 `set_live` 早就甩到后台了，但卡死换了个入口——后台加载线程的
`records()` 仍然 `with self._lock: return rt.records(did)`，读索引最长 20 秒；与此同时
UI 线程（关窗后的详情页恢复、`playbacks().claim()`）走 `PlaybackOwnership._release_one`
同步调 `CameraService.release()`，在 `with self._lock` 上干等。窗口关掉了，主线程冻住。

- `CameraService.records()`：全局锁只包住 `rt.detach(did)` 那一下（27 ms），真正的
  `rt.records()` 放到锁外，用每设备一条 `_index_locks[did]` 串行（设备仍只认一条 MISS）。
- `CameraService.prepare_index()`：锁内只做"流在且是直播源"的快速判断，`open()` 放到锁外
  调用（`open()` 自己仍持锁串行化握手，但不再叠一层）。
- `CameraService.release(did)`：改成**非阻塞**——`acquire(blocking=False)` 拿不到锁就丢给
  daemon 线程等，60 秒超时。`__init__` 新增 `_relay_gen`，每次 `open()` 递增；延迟释放
  前比对编号，期间用户重开过就作废，避免迟到的 DELETE 删掉刚建好的新流。
  UI 线程从此可以安全调用 `release()`。
- 回放窗口左侧改成 `QStackedWidget`：读取中 / 响应慢 / 重试中 / 失败 / 无录像的提示都在
  **左侧列表区**（`_list_tip`，失败时带 `_list_retry`），右侧 `_status` 只放播放状态与
  段数摘要。加载慢时用户的注意力在左侧空白区，提示跑到右侧顶部根本看不见。
- 回归：`verify_playback_window.py` 新增"加载中关窗 < 1 秒"（让假 `records` 睡 3 秒）与
  "锁忙时 release 立即返回、迟到释放不删新流"。

**关掉回放窗口后直播播不出来：回放会话没释放，直播复用了同一条隧道（2026-12-03 日志）**。
`camera.log` 里 01:00–01:01 在回放（多次 `jump=ok`），01:01:29 / 01:01:55 的
`qt.log` 连续两次 `Could not open media. FFmpeg error description: Invalid data found`，
紧接着 01:02:25 读列表 45 秒超时。设备侧轮询一直正常（`poll_health.log`），所以不是离线，
而是**回放留下的 MISS 会话没被放掉**：只把 go2rtc 的源换回 `xiaomi://` 仍在同一条
relay 隧道上，设备会把新连接当成"还有一条在推"，直播拨号失败；再叠一条读索引请求，
设备干脆不回包。

- `CameraService.leave_playback(did)`：关窗时若仍是回放源，`drop_source` + 关隧道
  （发 MSG_CLOSE），不再复用旧隧道。
- `_open(...)`：`playback=None` 且这一路还是回放源时，先删流 + 换新隧道再 PUT 直播。
  这样详情页 `open()` 与关窗收尾线程谁先拿到锁都得到同一个结果。
- 读索引同理受益：`prepare_index()` 从回放源切回直播时也会换隧道，避免再次出现
  45 秒零响应。
- 回归：`verify_camera_release.py` 新增 `leave_playback`（回放源拆隧道、直播源不动）；
  `verify_playback_window.py` 关窗用例改为检查 `leave_playback`。

**两个播放器的互锁：同一时刻只允许一处持有设备（2026-12-03 真机）**。用户报
"详情页播着直播时打开回放，列表读不出来；不播直播直接开回放就很快"。日志里能看到
`unknown stream` 与 45 秒超时交替出现：详情页在途的 `open()` / 失败后的 `release()`
还在改流，和回放窗口的读索引互相踩。现在的规则：

- **进入回放**：详情页先取消所有在途播放意图（`_cam_wants_play` / `_cam_job_token`
  / `_cam_poll` / `_cam_watchdog`），`CameraService.open(..., guard=...)` 会在锁内
  再确认一次，被取消的任务不会动手；正在播时才把 `takeover=was_live` 交给窗口，
  窗口读索引前 `yield_device(did)` 删流 + 关隧道。没在播时保留 relay，读得快。
- **退出回放**：窗口后台 `leave_playback(did)` 删回放流 + 关隧道；详情页只把画面
  收回空态，**不再自动播直播**（2026-12-03 用户要求，不论打开回放前是否在播）。
  用户点播放时 `open()` 会在新隧道上重建直播源。
- 失败路径的 `release()` 在 `kind == "cancelled"` 时跳过：guard 取消发生在真正动
  relay 之前，这时去 release 会删掉别的承载面正在用的流。
- 同一时刻只开一个回放窗口：`_open_playback` 发现已有一个就只把它提到前面；
  回放窗口开着时详情页点播放会被挡下（否则 `open()` 会把回放流切回直播）。
- **取消掉的取流结果不留地址**（2026-12-03 真机：详情页播出了回放画面）：
  `_collect_camera` 以前不管 `play` 是不是已经关掉都会 `self._cam_url = url`。
  用户去开回放时 `_cam_wants_play` 已清空，但那个慢线程随后回来把旧地址又写了
  回去；关回放后用户点播放，`_start_camera` 看到地址就直接连，跳过了 `open()`
  的换源检查，连上的是还没被切走的回放流——画面里放的是录像。现在 `play` 为假
  时结果直接丢弃，`_open_playback` / `_stop_camera` 也主动清 `_cam_url`。

**换票缓存把直播和回放混在一起（2026-12-03，真机"详情页放几天前录像"）**。
go2rtc 补丁里的 `vendor-cache.json` 键是 `did|host:port`，而 `host` 是我们自己的
relay 端口。relay 每次都从 32108 起找空位，关掉后几乎必然复用同一个端口，于是
**直播和回放共享同一条缓存**。回放换来的票形如
`xiaomipvr://...?start=1795777630&duration=60`（实测是 5 天前的起点）；之后直播
命中它，`xiaomi` 处理器会把这个 pvr 地址原样拨出去，详情页就直接播录像。

应用侧的兜底（不依赖重新编译 go2rtc）：

- `_purge_playback_tickets()`：go2rtc 启动前把 `vendor-cache.json` 里所有
  `xiaomipvr://` 的票删掉，避免跨进程残留。
- `_pvr_ports`：每次回放开流记下所用 relay 端口；之后直播开流避开这些端口
  （`_ensure_relay(bind_port=...)`），命中不到回放票。端口范围只有 20 个，集合
  天然有界。
- 正在运行的 go2rtc 内存缓存不受文件删除影响，所以端口避让是进程内必需的一步。

根治要改补丁：`vendorKey` 把 scheme 也放进去，并且回放那条路径**不写缓存**
（回放每次现换票，多 0.7 秒；热跳不重拨，不影响换段速度）。改完需
`scripts/build_go2rtc.py` 重新构建。

**切段后播几秒冻住、整个窗口卡死（2026-12-07 真机，v0.2.1 发布后第一天）**。
用户报"第一段正常，切第二段加载特别久，播几秒画面卡住、声音还在响，再过一会整个
程序卡住"。日志把三件事同时摆了出来：

```
00:02:35  换段 jump=ok
00:02:42  go2rtc: miss: read media: cs2: read udp ... i/o timeout
00:04:26  回放打不开 ... played=True 原因=Demuxing failed
00:04:26 → 00:05:37   camera.log 完整空白 71 秒（界面没有任何响应）
00:05:41  go2rtc: [rtsp] error="miss: auth: {"result":"failed","code":3}"
00:05:41  qt.log: Server returned 404 Not Found
```

- **热跳占着主线程等 HTTP**（"整个程序卡住"的唯一解释）。`jump_playback()`
  走 `_call()`，默认超时 **45 秒**；`seek_supported()` 早就专门改成 1.2 秒并注明
  "这段代码在 UI 线程上"，**`jump_playback` 漏了**。producer 卡在 `read udp` 时
  jump 请求排在它后面不被处理，主线程就干等——那 71 秒空白就是这么来的。
  → 热跳**移到后台线程**（`_jump_worker` / `_jumped` 信号），超时降到
  **`_JUMP_TIMEOUT = 3.0` 秒**，超了就当没受理，落回 `_reopen` 换隧道重开。
- **上一段的缓冲会被误当成"切成功了"**（"播几秒就冻住、再也救不回来"）。热跳只换
  producer，`QMediaPlayer` 里还压着上一段的帧，会照常进 `PLAYING`；而
  `_on_view_state` 一看到 `PLAYING` 就 `_frame_watch.stop()` + `_played_ok = True`。
  等那几秒缓冲放完、设备不再回包，画面冻住，但看门狗已经停了、`_played_ok` 又是真，
  `_on_frame_timeout` 的自动重铺源分支永远进不去，只能手点重试。
  → 加 `_switch_pending`：热跳那一刻记下 `_view.frames`，**这期间 `PLAYING` 不作数**；
  `_SWITCH_GRACE = 5` 秒后看帧数涨没涨（`position` 不可靠——播放时钟没有新帧也往前走），
  少于 5 帧就判"受理了但没画面"，换隧道重开。`PLAYING` 状态要等帧数涨了才确认。
- **"播过又断"完全不自救**。设备侧偶发 `read udp i/o timeout` 属于可恢复抖动，
  但旧逻辑把"已经播过"当成"只能人工处理"。
  → `_RECOVER_ATTEMPTS = 1`：一段里允许自动换隧道救**一次**（`_retry_open(force=True)`），
  第二次才交给用户。只给一次是防止反复热跳打设备——日志里那个
  `auth: failed code=3` 就是打崩之后的鉴权拒绝，那时连换隧道都救不回来。
- **同段连点**（点了没反应又点一下）0.35 秒内只认一次，减少无谓的 jump。
- **失败时停旁路音频**：`_give_up` 里调 `CameraView.silence_audio()`。画面已经判死，
  声音还响会让人以为"它还在播"（真机上音频又响了十几秒）。
- 回归：`verify_playback_window.py` 70 → **71 项**，新增"热跳不占主线程"
  （`jump_playback` 故意 sleep 1 秒，断言 `_play` 返回 < 0.2 秒）、"同段连点不会重复
  热跳"、"播过再断先自动救一次"。2026-12-08 又加两条："段尾后不再热跳"、
  "段尾后换新会话（reset + open）"；当晚再加 5 条段尾止损（自己开一轮、真的换了
  隧道、完成标记、止损中报错不重开、点下一段不再换隧道），共 **79 项**。
  段尾预拉之后又加到 **103 项**（见「再压一档」）。

#### 段尾之后不能再热跳：换段必须先让设备放掉会话（2026-12-08）

第一次报"看完一段、切下一段就卡"时，前面那些修复都当成"热跳不稳"在打补丁。
用三个只读探针按真实顺序复现之后，真实情况是**分两种时机**，必须分开处理：

| 时机 | 跨段热跳 | 换新会话（删流 → 关隧道 → 重开） |
| --- | --- | --- |
| 这一段刚开始播（设备还在推） | **6 秒 93 帧**，正常 | 0 帧（等 1.2 / 2.5 / 5.0 秒都试过） |
| 这一段已经播到尾巴（设备按 duration 停推） | **0 帧**，接口照样回 `ok` | 出画面，见下 |

原因有两层，缺一层都不会表现成"卡住"：

1. **RTSP 直播流没有 EOS**。设备按 `duration` 停推之后，播放器既不出 `EndOfMedia`
   也不报错——画面冻住、`state` 仍是 `playing`、`position` 还往前走。界面因此以为
   "还在播"，继续走热跳；可那条会话设备已经放弃了，`0x10d` 发进去没有响应，
   go2rtc 侧只剩 `read udp … i/o timeout`。
   → `_STALL_SECONDS = 0.8`：`_frame_tick` 每 400 ms 看一次 `_view.frames`，到点
   没涨就判"停推"，换段改走新会话。**这是唯一可靠判据**——别用 `position`。
2. **删流与关 socket 之间要留时间**。`drop_source` 只是让 go2rtc DELETE 一条流，
   producer 的 `Close` 是异步的，那条 MSG_CLOSE 要经 relay 才发得出去。紧接着
   `_close_relay` 把 UDP socket 关掉，消息经常还没发出去——设备于是仍认为
   "还有一条在推"，新会话（INIT + `0x10d`）一律不回包。
   → `_DROP_GAP = 0.3` 秒，落在 `CameraService.reset_relay`、`_open` 的"切回直播"、
   `leave_playback`、`yield_device`、`Go2rtcRuntime.detach` 五处。
   → `_RELEASE_WAIT = 2.0` 秒，落在 `_open_worker(fresh=True)`：`reset_relay` 之后
   再等设备真的放掉会话，然后才 PUT 新源。

探针数据（同一台 069a01，段尾之后切下一段，`scripts/out/probe_seg_tail.py`）：

```
gap=0（旧行为）                      → 连续 3 档等待（1.2 / 2.5 / 5.0 s）全 0 帧
gap=0.3 + 等 1.5 s + 停播放器         → 264 帧，open 1.08 s
gap=0.3 + 等 1.5 s + 播放器还在重连   → 0 帧，state=error
```

最后一条是探针自己没设 `set_auto_reconnect(0)` 造成的：删流之后播放器立刻去重连那条
死地址，设备那边就始终"还有人在看"。**写这类探针必须照抄产品的两个条件**——
换段前 `show_progress` 会 `setSource(QUrl())` 断开旧连接，回放窗口还关了自动重连；
否则测出来的失败是假的（这坑本轮踩了两次）。

端到端（走真实 `PlaybackWindow`，`scripts/out/probe_ui_switch.py`，只读）：
点段 → 下发播放地址 **3.5 s** → 出 20 帧 **7.4 s**。比热跳（0.5 s）慢，但这是
"段尾之后"唯一走得通的路；没修复之前是永久转圈。

#### 段尾止损：把这 7.4 秒里"白等的那段"挪到点击之前（2026-12-08 晚）

7.4 秒能出画了，但用户还是嫌慢，问能不能照 mijia-desktop 重写。复核顺序与结论：

**第一问：段尾后能不能让 producer 不死，继续用热跳？——不能，设备已经不收命令了。**

改 go2rtc 的 `miss.Producer.Start()`，把读超时当"暂时没数据"（`continue`，回放模式
无限等），编出临时 exe 跑 `scripts/out/probe_seg_tail_keepalive.py`：

```
段尾后立即热跳          受理=True 1ms  → 10 秒 0 帧
段尾后静置 15 秒再热跳   受理=True 1ms  → 10 秒 0 帧
go2rtc 日志：write udp [::]:54894->127.0.0.1:32108: i/o timeout
```

producer 确实活着、jump 也确实进了 channel，但 `0x10D` **写不出去**——段尾停推之后
那条 MISS 通道已经废了。所以"段尾后热跳 0 帧"从来不是 producer 死得早，是设备侧
不再接命令。**go2rtc 侧不需要改**（改完反而会让 `jump=ok` 白等），临时树已挪到
`build/_archive-g2r-tail-20261208/`。

**第二问：新会话本身多快？——3 秒级，7.4 秒里一半是我们自己压在点击之后的。**

`scripts/out/probe_seg_tail_cooldown.py`（同一台 069a01，段尾后换新会话）：

```
段尾后冷却 2 s → open 1.07 s → 首帧 2.46 s   ✅
```

而产品路径的顺序是：**用户点了下一段** → `reset_relay`（删流 + `_DROP_GAP` + 关
socket + 重开隧道）→ `_RELEASE_WAIT` 2.0 s → 才 `open`。这一整段全在用户的等待里。

**改法：把止损放在"心跳发现停推"那一刻**（`_on_segment_ended`），三件事在后台做：

1. `silence_audio()` + **`release_player()`**——不是 `show_progress()`；
2. 等 0.2 s 让 RTSP 的 TEARDOWN 走到 go2rtc；
3. `reset_relay()` → `_RELEASE_WAIT` 2.0 s → 置 `_tunnel_ready`。

用户点下一段时 `_play` 直接 `_reopen(seg, fresh=False)`，省掉 2.3 s 的拆 + 等。

**三条保护，一个都不能少**（否则会把用户正在看的这一段掐掉）：

- **必须同时接近段尾**：`_elapsed() >= total - 3000`。中继卡 2 秒也会让帧停住，
  只看帧会被误判；
- **只在这一段处于 PLAYING 时触发**：暂停 / 起播中都不算段尾；
- **连续 3 拍心跳**（约 1.2 s）才动手，单次 0.8 s 太敏感。

`_tail_prep` 期间播放器报的错一律忽略（那是拆流引起的，不是这一段坏了），
`_play` 若在止损收尾中会 `_await_tunnel` 等它（上限 3 s）。

**第三个坑：销毁播放器，不是停掉它。** 只提前 reset 与等待、仍复用同一个
`QMediaPlayer` 实例时，实测反而 **18.5 秒**——`open` 只花 1.1 s，剩下 17 s 全卡在
新源 SETUP 反复协商上（内部还留着旧 RTSP 会话的装配状态）。改成 `release_player()`
（销毁重建）后 **3.4 秒**。

端到端实测（`scripts/out/probe_seg_tail_prep.py`，真实 `PlaybackWindow`，三轮）：

| 轮次 | 止损完成（后台） | `open` | **点下一段 → 首帧** |
|---|---|---|---|
| 1 | 2.3 s | 1.26 s | **3.42 s** |
| 2 | 2.5 s | 1.26 s | **3.40 s** |
| 3 | 2.4 s | 1.07 s | **3.56 s** |

剩下的 3.4 秒里，`open` 约 1.2 s（relay join + 换票命中 + 拨号），首帧约 2.1 s
（RTSP DESCRIBE / SETUP、解码器初始化、等 IDR）。这一段属于 Qt `QMediaPlayer` +
本地 RTSP 这条链路的固有成本，与"协议快不快"无关；再往下压只能换播放栈（见
`docs/reference/mijia-desktop-video.md` §4.2 的结论，仍然不做）。

#### 再压一档：止损顺手把"下一段"也拉起来（2026-12-08 深夜）

用户接着问："段尾之后为什么要等好几秒，不能像段中热跳一样快？"——问得对，上面那
3.4 秒里的大部分**不必**压在点击之后。关键实测（`probe_seg_tail_rejump.py`，只读）：

| 场景 | 结果 |
|---|---|
| 段尾后**新建**的会话上热跳 | 受理 1 ms，**出帧 0.12 / 0.50 s** |
| 新建会话本身（可提前付） | `open 1.16 s + 首帧 2.27 s` |
| 播放器被占位页**遮住**时 | 3 秒照涨 45 帧（与显示状态一致），遮住下热跳 0.19 s |

所以段尾的那笔钱可以在"设备停推被检测到"时就付掉：止损后台除了 `reset_relay`
+ 等设备放会话，再**直接 open 下一段并起播**，画面用 `_stack` 的占位页盖住
（用户看到的仍是"这一段已播完 · 选下一段继续"）。用户点任意段时只剩一次热跳。

端到端（`probe_seg_tail_prep.py`，真 `PlaybackWindow`）：

| 版本 | 点下一段 → 首帧 |
|---|---|
| 最初 | 7.35 s |
| 只做止损（提前拆 + 等） | 3.40–3.56 s |
| 止损 + 预拉下一段 | **0.09 / 0.12 / 0.13 s** |

三个必须记住的点：

1. **预拉必须出首帧才算就绪**。会话刚落源、还在等 IDR 时发 `0x10D` 会被吞：
   真机实测点了之后 5 秒 0 帧、落回兜底重开，比不预拉更慢。所以拆成两个标记
   `_prefetching`（已落源）与 `_prefetch_ok`（首帧已到，才允许热跳），点击时若
   还没出帧就走 `_await_prefetch` 等它（最多 3 秒）。
2. **预拉的状态、进度、EOS 都不属于用户在看的那一段**：`_on_view_state` /
   `_on_progress` / `_on_finished` / 段尾判定都要按 `_prefetching` 短路，否则界面会
   显示"下一段正在播"、进度条自己跑，最坏是预拉那段播完时又触发一次止损。
3. **预拉会一直占着设备那条唯一的 MISS 会话**，所以 `_PREFETCH_TTL = 90 s`：
   用户一直不点、或预拉的会话出错，就 `reset_relay` 拆掉；关窗时照常
   `leave_playback`。

**2026-12-08 深夜复测：用户仍嫌慢，是三个"假就绪"在挡路**（真机日志 02:41:53
`回放换段 start=22:20:24 jump=fail state=idle`）：

1. **帧计数器归零被当成"出了新帧"**。`_tick_frames` 原先用 `frames != _last_frames`，
   而 `release_player()` 销毁播放器、`play()` 换源都会把计数器清零。于是
   ①止损刚拆完播放器就把「最后出帧时刻」刷成"现在" → `_stalled()` 变 False →
   用户在这一秒内点击被判成"还在播" → 去热跳一条**已经被拆掉**的会话，3 秒超时
   再落回重开（真机 7 秒）；②预拉刚落源还没出首帧就被置 `_prefetch_ok`，点击立刻
   发热跳，`0x10D` 被吞。改成只认**增长**（`frames > _last_frames`），变小只同步
   基线，不动时刻、不置就绪。
2. **止损窗口里点击没有拦截**。`_play` 只看 `_stalled()`，而那一刻状态是 LOADING、
   `is_playback()` 还 True、播放器已被销毁。现在 `_tail_prep` 直接走 `_await_tunnel`
   等收尾（最多 6 秒），等到了再决定：预拉就位就 `_adopt_prefetch`（切画面 + 热跳），
   否则才 `open`。
3. **止损里那 2 秒冷却有大半是白等**。止损是在设备停推 **2.4 秒之后**才动手的
   （`_STALL_SECONDS` × 3 拍），旧会话早凉了。`probe_seg_tail_cooldown.py` 改测短档
   （reset 后不再额外等 1.5 秒，那是原探针的误差）：**冷却 0.4 s → `open 1.11 s +
   首帧 2.41 s`，一次成功**。于是拆出 `_TAIL_RELEASE_WAIT = 0.4`，止损总耗时
   3.5–3.7 s → **2.3 s**；`_RELEASE_WAIT = 2.0` 只留给起播重试（那条路径没有
   "设备已停推 2.4 秒"这个前提）。

还补了一个兜底：`_PREFETCH_FIRST_FRAME = 8 s`。预拉起播后一直不出首帧就丢弃
（`_on_prefetch_stalled`），否则用户点击时先白等 3 秒再撞一次失败。

复测（`probe_seg_tail_prep.py`，真 `PlaybackWindow`）：

| 场景 | 点下一段 → 首帧 |
|---|---|
| 止损完成后点（常态，预拉已出首帧） | **0.15 / 0.16 s** |
| `MIHOME_PROBE_EARLY_CLICK=1`：止损刚开就点（最坏） | **4.19 s**（修复前 7–18 s） |

**顺手改了显示**：段尾止损会把画面切到"这一段已播完 · 选下一段继续"，不再让冻住的
最后一帧配着"正在播放"的状态行（用户此前就是看着它以为程序卡了）。

**探针口径**（写这类探针必须照抄产品条件，这一轮又踩了一次）：

- 想测"点按钮 → 出画"，必须用真的 `PlaybackWindow`（`probe_seg_tail_prep.py`）；
  只用 `CameraView` 会漏掉 `_SESSION_SETTLE`、`reset_relay` 与隧道就绪这些步骤；
- 想测"冷却多久"，必须让这一段**自然播完**（`probe_seg_tail_cooldown.py` 选 5–20 s
  的短段）。用 `offset` 硬推到段尾会骗不过 `_elapsed()` 的保护条件，止损根本不触发。

#### 声音开关要跨换段保持（2026-12-08 晚）

用户报的下一件事："段中跳转时声音开关还是保住的，但播完（段尾）再跳就把开关拨回
禁音了。" 原因很清楚，两条路的分岔就在这里：

| 换段方式 | 走到 `CameraView.play()`？ | 声音开关 |
|---|---|---|
| 段中热跳（`jump_playback`，只换 producer） | 不经过 | 原样保留 |
| 段尾止损后重开（`_reopen` → `open` → `play`） | **经过** | `play()` 里 `_muted = _MUTED_DEFAULT` → 被拨回静音 |

`play()` 重置静音本身是对的（新开一路不该继承上一次的喇叭，见「声音」那节），
错的是把"段尾之后重开"也算成新的一路——那还是**同一次观看**，用户刚点开的声音
不该自己关掉。所以修在调用方：`PlaybackWindow._on_opened` 在 `play()` 之前读一次
`view.muted`，`play()` 之后若原来是开着的就 `set_muted(False)`。此刻状态是
`LOADING`，`set_muted(False)` 不会去建旁路、也不会多一条本地 RTSP；首帧到达时
`CameraView._on_frame` 按需补上（这条路径本来就是给"换承载面带过来的开声音"用的）。

顺手立住的三条不变量（`verify_playback_window.py` 写这节时 103 项，现在 116）：

- 新开窗口仍然默认静音（不跨会话继承）；
- 段中热跳保住开关（守住"热跳不经过 `play()`"这个前提）；
- 段尾止损拆播放器时不改开关，之后点下一段仍然开着。

**关于"干脆播完自动从头重播"**：不建议。① 重播本身也要重开会话（段尾后热跳无效，
见上一节），`play()` 同样会重置静音，问题只会换个地方出现；② 一段播完就回放自己，
用户没法往下选，还会让设备一直挂着同一条会话（手机米家那边看到的是"一直在播"）。
真想要"自动往下播"，那是另一个功能（连播）——**2026-12-08 已实现，见下一节**：
它走的是"段尾之前热跳下一段"，不经过 `play()`，也不回到段头。

#### 自动连播：在段尾**之前**热跳下一段（2026-12-08 凌晨）

用户："之前说不自动连播就是因为跳转要加载的时间太长了才放弃的，现在能做到很短的
跳转间隔自然可以做自动连播。" 于是先把"能不能不换段地一直推下去"彻底否掉：

**`0x10D` 的载荷里没有 duration 字段**——它是
`{"sessionid","starttime","endtime","offset","speed",...}`，文档里说的"按 duration
停推"实际是"推到 `endtime` 就停"。两个由此引出的问题，各用一份只读探针回答：

| 问题 | 探针 | 结果 |
|---|---|---|
| 起播时就把 `endtime` 拉到段尾 +120 秒，设备会不会跨段接着推 | `probe_seg_cross.py` | **不会**。段尾前 10 秒起播，`t=12s` 只剩 24 帧、`t=14s` 起 0 帧；这段冻结期间 `endtime` 还在未来 |
| 冻结之后（`endtime` 仍将来）热跳能不能用 | 同上 | **不能**，受理 2 ms、12 秒 0 帧 |

所以设备是**按段**推的：一条 `0x10D` 只负责一段，段尾即停、会话随即作废，`endtime`
只是"最多推到哪"。**"续期"这条路不存在**——没有"只延长 endtime 不重开"的指令。

剩下的只有一条：赶在段尾之前发下一条 `0x10D`。提前量实测
（`probe_seg_chain.py`，同一台 069a01，每档采样 20 秒，统计 `frames` 的断档）：

| 提前量 | 结果 |
|---|---|
| 2.0 s | 受理 1 ms，跳后 200 帧，**最大断档 0.00 s** |
| 1.0 s | 受理 2 ms，跳后 175 帧，**最大断档 0.00 s** |
| 0.5 s | 受理 1 ms，跳后 167 帧，**最大断档 0.00 s** |
| 0.2 s | 受理 3 ms，跳后只 28 帧、**冻 10.66 s**——命令到得太晚，设备已停在段尾 |

**注意上表的"提前量"是设备侧还剩多少，不是 `_elapsed()`。** 两者差着一个播放器
缓冲，第一次接进真窗口就栽在这里（`probe_seg_chain_ui.py`，真 `PlaybackWindow`）：
`_elapsed` 显示距段尾 1158 ms 时发跳，`jump=ok` 但 5 秒只出 4 帧，落回重开，
**真机断档 19.42 秒**（`camera.log` 03:31:26「受理了但没画面（5 秒 4 帧）」）。
反推缓冲：1158 ms 失败、2000 ms 成功（上面探针那两档是直接调接口、不经过播放器），
即播放器比设备侧**落后 1.0–1.8 秒**。

所以先取 `_CHAIN_LEAD_MS = 3000`：设备侧实际还剩 1.2–2.0 秒，落在探针验证过的
安全区。改完真机复测（同一份探针、同一台设备）：

| 提前量（按 `_elapsed`） | 落点 | 断档 |
|---|---|---|
| 1.2 秒 | 距段尾 1158 ms | **19.42 s**（jump 受理后无帧，落回重开） |
| 3.0 秒 | 距段尾 2948 ms | **0.00 s**（全程连续，跳后照常 20 fps，列表跟到下一段） |

这个"0 断档"是真的连续——热跳只换 producer，播放器不重连，新段第一帧直接接在
上一段后面。**以后要动这个常量，下界是 1.6 秒左右**（`verify_playback_window.py`
有一条守"提前量 > 换段延迟"），否则真机上会重现那 19 秒。

#### 但"0 断档"只说明帧没停，不等于内容没跳（2026-12-08 晚）

用户装上之后反馈："按视频左上角的时间看，自动跳转前后有将近 5 秒的差距。" 帧计数
看不出这件事——它只数帧有没有来。于是换成**读画面 OSD 时间戳**
（`probe_chain_seq.py`：段尾前 5 秒起每 0.1 秒抓一张 `CameraView.grab()`，裁出左上角
时间戳、二值化去重、竖排拼图，一次看清整条时间轴）：

| 时刻 | 画面 OSD | 说明 |
|---|---|---|
| t=56.7 | 21:18:02 | 触发连播（`_elapsed` 56.65，段 A 全长 59 s） |
| t=56.9 | 21:18:03 | 播放器还在放旧段缓冲 |
| t=58.2 | **21:18:05** | 画面直接换成下一段开头 |

旧段真正有内容的最后一帧是 `21:18:04`（关掉连播让它自然播完量的），所以**实际丢了
约 1 秒**。可用户看到的是 5 秒——差在第二段之后：

**基线算错了。** `_seg_base` 原来取"发出热跳那一刻的 `position()`"，而热跳只换
producer，`QMediaPlayer` 手上还压着约 1.5 秒旧帧，画面要 1.5 秒后才变成新段。于是
播放器时钟比画面**永久快 1.5 秒**，这个差会一路带进整段：进度条比画面快 1.5 秒，
连播判据（挂在 `_elapsed` 上）也跟着快 1.5 秒——第二段起每次丢
`2 × 提前量 − 缓冲 ≈ 4.5 秒`。用户看到的"将近 5 秒"就是它。

修法两条：

- `_SWITCH_LAG_MS = 1500`：热跳基线改成 `跳转位置 + 这个差`，时钟与画面重新对齐
  （`_elapsed` 本来就钳在 `0..总长`，换段后那一秒多显示 0，进度条不会倒退）。
- `_CHAIN_LEAD_MS` 3000 → **2200**：丢的内容 = `提前量 − 播放器缓冲`，提前量每多
  1 秒就是白丢 1 秒画面。2200 时设备侧还剩 0.7 秒余量，仍在安全区。

改完复测（同一台、同一段）：触发 t=56.8 → 画面 t=58.3 换段，丢掉的内容从 2 秒降到
**约 1 秒**，且第二段起不再放大。**下界仍是 1.6 秒左右**（1.2 秒那次会撞上已停推的
会话），所以 1 秒是这条路的物理下限。

**"先把画面缓存起来、等这段播完再切下一段"做不到**，不是没实现，是设备不给：
一条 MISS 会话一次只推一段，收到新的 `0x10D` 就立刻改推下一段，旧段剩下的帧**根本
不会发出来**（所以没有东西可缓存）；而这条摄像头只有一个观看位，开第二条会话拿不到
帧（段尾保活 producer 实测两次 0 帧）。想"内容一点不丢"只能等它自然播完再重开
（`_on_segment_ended` 那条路），代价是边界 3–4 秒黑屏，比丢 1 秒更贵。

实现四处必须一起看：

1. **判据是 `_elapsed()`，不是"帧停了没有"**。帧停了就晚了（会话已作废）。所以挂在
   `_on_progress` 尾部（`_chain_check`），位置来自播放器报告——`_tick_frames` 那套
   停推检测此时还用不上。
2. **只接紧邻的下一段**：`nxt.start == cur.start + cur.duration`。运动检测录像经常
   中间断开几十分钟，硬接过去会让画面莫名跳到另一个时间点。这种情况维持原行为：
   停在「这一段已播完 · 选下一段继续」，等用户点。
3. **`_chain_armed` 是"这一段已经跳过"的闸**。触发时置 False，**只在 `_on_jumped`
   成功（`_seg_base` 已更新）或 `_on_opened`（新会话起播）之后复位**。不能在
   `_play` 里复位：那时基线还是旧值，`_elapsed` 仍顶着上一段的尾巴，会立刻再跳一次。
4. **列表要跟着走**（`_reveal_seg`）：树是惰性填充的，自动连播到下一段时必须按日期/
   小时逐级展开再选中，否则左边高亮的还是上一段。

失败兜底沿用原路径：`jump=fail` → `_on_jumped` 里 `_reopen(fresh=True)`。所以最坏
情况是退回 3.4 秒的老路，不会卡死。

验证（`verify_playback_window.py` 现在 **118 项**，新增 14 条）：段尾前自动跳、换段后
`_current` 跟过去、发出后闸门关闭、段中不跳、跨度不跳、最后一段不跳、关开关不跳、
重新打开能接上、列表选中跟到下一段、受理成功后闸门复位。反向验证过两次：
去掉"紧邻"条件 → 「跨度不连播」FAIL；去掉闸门 → 重跑一遍仍是 0 FAIL（说明这条
空窗期实际由 `_switch_pending` + 基线更新两道一起挡着，闸门是第三道，`_chain_armed`
的断言因此写成**结构性**的"发出后为 False"，不假装能端到端测出来）。


**读索引也吃到同一个修复**：`detach` 之后立刻读同样会撞上"MSG_CLOSE 没发出去"，
那正是日志里"第 1/3 次失败 用时=46.0s"的来源。现在 `detach` 也留 `_DROP_GAP`；
`records()` 的 HTTP 超时从 45 秒降到 **22 秒**（Go 侧 20 秒就放弃，这里只兜
"请求排不上队"）；读索引重试 3 次 → **2 次**（三次意味着设备不理人时干等 70 秒）。

### 门锁画面：详情页实时 + 云端事件回放（2026-12-16）

带猫眼的门锁（品类仍是 `lock`，规格带 `p2p-stream` / `video-doorbell` / `door-lock-camera`）
在**详情页**有画面区块，录像回放走云端事件。调研数据与实测见
[lock-camera-stream.md](../reference/lock-camera-stream.md) §2 / §4；这节只写代码契约。

- **判据只在 `core/camera.py` 一处**：`has_video_services(spec)` 查三个服务名，
  `is_video_capable(node, category, spec)` 汇总；**`is_camera()` 没动**——监控页 / 摄像头墙 /
  卡片墙 / 缩略图都还只认摄像头品类，门锁不进选源、不进多路同屏。
  `store._text_spec` 拿到规格时把能力位写到 `DeviceNode.video_capable`，
  `CameraService._open` 只拿得到 node，用这个位放行（不再回头要规格）。
- **`_open` 的两种门锁文案**：离线给 `LOCK_OFFLINE_MESSAGE`（摄像头沿用「设备离线」）；
  `_ensure_relay` 抛 `-106` 时翻成 `LOCK_STANDBY_MESSAGE`（kind `lock_standby`），
  别的错误原样。**不自动切档、不写 `mode` / `eco` / `live-video-streaming`**（定论，
  详见调研文档 §5）；非实时档门锁不连 Wi-Fi，切档也要等事件唤醒，所以只做只读接入。
- **详情页不论档位都建画面区块**（`_build_camera` 判 `is_camera or has_video_services`，
  不看 `mode` / `online`）。门锁**不建云台盘**：`_ptz_host` / `_ptz` 只在 `is_cam` 时建，
  `_camera_open_worker` 也只给摄像头探 `ptz_supported()`，`_ptz` 相关的调用都先判空。
  `_device_is_camera` 记这台是不是摄像头品类，决定回放走哪条路。
  **独立窗口（`CameraPopoutWindow`）也不建云台圆盘**：`_toggle_camera_popout` 把
  `allow_ptz=self._device_is_camera` 传进去，`_ensure_ptz` 见 `allow_ptz=False` 直接返回
  （连 `ptz_supported()` 都不探）——用户 2026-12-16 报「门锁播放器弹出的独立窗口左下角
  仍有云台圆盘」，就是这里没跟着详情页的 `if is_cam:` 一起收。
- **录像回放分流**：`_open_playback` 在 `_device_is_camera` 为假时转
  `_open_cloud_playback()`，建 `CloudPlaybackWindow`（`parent=self`，同一个详情页只开一个，
  重复点击只提到前面；关窗清引用，详情页关闭时 `_stop_camera` 一并关掉）。
  门锁**没有存储卡**，别接 `PlaybackWindow` / `records()` / `0x10d`。
- **`CloudPlaybackWindow`**（`ui/cloud_playback_window.py`）：左侧天 → 事件两级 `QTreeWidget`
  （点击事件行按索引播、点击天节点手动展收 + 箭头切换，和存储卡回放窗一致），右侧一个
  `CameraView`。数据走 `core/cloud_events.py` 的 `CloudEvents`（`list_events` / `fetch_clip`）：
  列表按 `nextTime` 翻页、去重、新→旧；下载在后台线程，`_listed` / `_clipped` /
  `_clip_progress` 三个信号带 token 回主线程，过期结果丢弃。窗口焦点/关闭后不闻不问即可，
  线程全是 daemon。主窗口收会话时 `close_all_cloud_playbacks()` 一起关。
- **云录像分片重封装成单个连续 fMP4**（`core/fmp4_merge.py`，2026-12-16）：
  每片解密后各自带 `ftyp+moov+(moof+mdat)×N+mfra`、`tfdt` 都从 0 开始（小米锁每片 1 组
  `moof`、鹿客每片 2–5 组，偶有 `moov` 的 SPS 两位不同），不能按字节拼接。`fetch_clip` 仍按段
  存 `seg_NN.mp4`，窗口后台线程用 `_prepare_clip_files` 调 `merge_fragments(files, merged.mp4)`：
  保留首段 `ftyp+moov`，后续只留 `moof+mdat`，`mfhd` 序号全局递增，`tfdt` = 「公共段起点
  + 段内偏移」，带 `base_data_offset` 的 `tfhd` 改写到新 moof 偏移，丢掉失效的 `mfra`。
  **同段音视频共用一个段起点**（按该段最长轨推进；两轨同段本来差几十到一百多毫秒，
  按轨各自累计会让声音逐段漂移）。合并成功删除 segments，窗口只播 `merged.mp4`，进度条
  覆盖整条事件、可跨原分段拖动；`moov` 轨道签名不同（轨道号/尺寸/刻度/编码格式）或结构
  异常则返回 `None`、保留分片走 `CameraView.finished` 逐段连播。标题文案单文件不再写
  「第 1/1 段」，显示事件时长。临时目录 `<data>/cache/lock_clips/<ns>-<token>/`，
  **换事件 / 关窗即 `shutil.rmtree`**（含门外画面，不长期留盘）；下载线程写临时目录、
  主线程只在 token 对上时换 `_clip_files`。
- **`CameraView` 的本地文件适配**：`_variant` 只对 `rtsp://` 加 `?video`；
  `_ensure_side_audio` 只对 `rtsp://` 建旁路（本地文件自带音轨）；
  `set_idle_release(None)` 把 `_idle_ms` 置 0（不自动释放），`_set_state` 与 `handoff`
  两处都加了 `_idle_ms > 0` 判断。云回放窗用 `set_auto_reconnect(0)` + `set_idle_release(None)`。
- **纯 HTTP，不占观看位**：云事件录像不经过 go2rtc / relay，打开窗口不 `release` 详情页画面、
  也不影响正在播的实时流；`_open_cloud_playback` 里没有 `_stop_camera`。
- 验证：`scripts/verify_lock_camera.py`（143 项：判据、`_open` 文案、解析 / m3u8 / 解密、
  假 HTTP 翻页与下载取消、fMP4 合并 / 双轨同步 / 回退与清理、`CameraView` 本地文件、
  详情页建块与分流、窗口列表 / 连播 / 清理）。合并后的两台真实锁样本（小米锁 16 段
  3.0 s、鹿客 15 段多 `moof`）在 `QMediaPlayer` 下实测起播 / 拖动 / 播到结尾无错；
  **App 内手动端到端仍未点过**。

### 云台：规格里没有 ptz 服务，只能走 MISS 的 `0x112`

这台 `chuangmi.camera.069a01`（小米智能摄像机3 云台版）在米家 App 里能转，但
**MIoT 规格里没有任何 ptz / motor 服务**——`miotspec/spec` 列出来的服务只有摄像头、
存储卡、指示灯这些，也没有能拼出来的 action。云台指令走的是**取流那条 MISS 连接**
上的命令帧：`0x112`（上游常量 `cmdMotorReq`），载荷 `{"operation":N}`，
`N` = 1 左 / 2 右 / 3 上 / 4 下 / 5 校准。

上游 go2rtc 只定义了这个常量，没实现、也没有 API 入口。所以
`scripts/patches/go2rtc-ptz.patch` 补三样东西：

1. `Client.Motor(op)`：写一帧 `0x112`。**不等回包**——回包（`0x113` 角度）在
   读循环里会被当成媒体包读走，等它只会把发指令的时间拉长
2. **命令通道常驻读者** `drainCommands()`：CS2 的命令队列只有 **10 格**缓冲，
   没人读的话设备每回一条就少一格。连发十几条云台指令就会把队列撑满，worker
   直接关掉连接——表现是**取流突然中断**，和"观看位满了"长得一样，极难归因。
   所以登录完就起一个常驻读者把回包丢掉；取流走另一个通道，不受影响
3. `GET /api/xiaomi/ptz?name=<流名>&op=<1-5>`：**不带参数就是能力探测**，回
   `{"ok":true,"ptz":true}`；没打补丁的官方构建没有这条路由，直接 404

`scripts/build_go2rtc.py` 现在一次打两个补丁（开播 + 云台），装到
`<data>/go2rtc/go2rtc.exe`；两个补丁各自核对落点，哪个打不上都会明确报错并停下。

程序侧（`core/camera.py`）：

- `ptz_supported()` —— 只缓存**构建层面**的结论：404 记一次 False 就不再问；
  连不上（go2rtc 刚重启、端口还没起）**不缓存**，下次进页面再问
- `ptz(did, op)` —— 打本机 API，超时 2 秒。被拒（`ok:false`）不是异常：没在
  播放时那条流没有 producer，go2rtc 回的是 `stream has no ptz producer`，属于预期
- **官方构建整块退化**：路由 404 → `ptz_supported()` 为 False → 详情页连方向盘
  都不建。不给一个点了没反应的灰圆

界面（`ui/ptz_pad.py`）：画面下方一个圆，切成四块（中心孔不响应，圆外不响应），
按下哪块就往哪边转。

- **点一下 = 一条指令**。`HOLD_MS = 450` 之内松开只发按下那一条；超过它才开始连转，
  之后每 **220 ms**（`INTERVAL_MS`）补一条。两段必须分开：只有一条 220ms 节拍时，
  一次普通点击（按下到松开常常 300 ms 上下）会顺手多发一条，观感就是"点一下转两格"
- **上一条没回来不补下一条**（`_inflight`）。网络一堵就积压一串指令、松手了还在转，
  是这类控件最容易踩的坑；代价是慢网络下转速会自己降下来，这是想要的
- 松手 / 移出控件 / 关页面都停；`MAX_HOLD_S = 12` 秒兜底（收到松开事件才算停，
  收不到就最多转 12 秒）
- 按住拖到另一个方向直接换向，不用松开重按
- 可点性由承载面的 `_sync_ptz` 决定：LOADING / PLAYING / PAUSED 可点，
  IDLE / ERROR / RELEASED 置灰（没画面时发出去也只会被拒）
- **与画面的间隔 = 卡片下边距（14 px）**：圆盘外面包一层 `_ptz_host`，上边距 10，
  加上布局 spacing 4 正好 14。不能直接往布局里塞 `addSpacing`——官方构建里圆盘不建，
  那段空白会留在卡片底部；容器整体显隐，间隔跟着一起消失

**两种形态**（`PtzPad(..., overlay=)`），同一套交互、两套画法：

| | 详情页 | 独立窗口（`overlay=True`） |
|---|---|---|
| 直径 | 132（`SIZE`） | 104（`OVERLAY_SIZE`） |
| 位置 | 进布局，排在画面下方 | **叠在画面上**，贴左下角（`PTZ_MARGIN = 12`） |
| 底盘 | `bg_soft` + 1px 描边（跟着主题走） | 黑色半透明 `OVERLAY_ALPHA = 150`，悬停 +45 |
| 图形 | 主题文字色 / 强调色高亮 | 白色箭头 + 白色扇区高亮 |

- **四角必须真的透出去**：overlay 形态要 `WA_TranslucentBackground`，否则会在画面
  左下角糊出一块方底。离屏验证直接读像素（角上 alpha = 0）
- 为什么不是"和右下角那排圆钮一样的 110"：96 px + alpha 110 在真机上白色箭头会糊进
  白墙里（`scripts/out/camera_popout_ptz.png` 核对过），104 + 150 是"小而不糊"的下限
- 放**左下角**是因为右下角要留给暂停 / 喇叭 / 收回那排键；`_place_ptz` 用
  `_view.geometry()` 而不是窗口几何（上面还有一条标题栏），`resizeEvent` 后重排
- 显隐由 `CameraPopoutWindow._sync_ptz` 管：不支持（官方构建）或没画面就不露；
  关窗 / 收回详情页要 `stop()`，别让连转的定时器继续往摄像头发指令
- 探测走后台线程（`_probe_ptz`）+ `Signal` 回 UI：`ptz_supported()` 是一条 HTTP，
  没命中缓存时最长 0.8 s，开窗不能为了一个可能根本不存在的控件卡住

真机实测（2026-11-11）：

- **单条指令转多少是固件定的**：画面位移约 **10–14%**（`scripts/probe_ptz_step.py`，
  用列灰度剖面的 SAD 估水平位移），从静止起步那一条最大、之后每条约 7–8%。所以
  "点一下够不够"取决于点了几条，界面这一侧的杠杆只有"别多发"
- **固件不接受步长参数**：`{"operation":1}` 加 `step` / `duration` / `speed` / `time`
  试过四种，位移全部与基准一致（13.9% vs 14.2%）；`operation` 只有 1–5 有效，
  6–10 与 0 都无动作。**不要再去猜参数**，想改只能改交互
- 四条指令逐条下发，前后帧差异 74.6% / 74.2% / 33.5% / 35.3%（`scripts/probe_ptz.py`，
  截图在 `scripts/out/ptz_*.png`）
- 详情页端到端：方向盘排在画面下方（画面底 433 / 盘顶 448，上下两个间隔 15 / 14）、
  按住 0.75 秒只发 3 条（0 / 450 / 670 ms）全部 `ok:true`、松手后不再发
  （`scripts/verify_camera_ptz_ui.py`）
- 上下方向的画面变化比左右小（33%/35% 对 74%）：这台机器俯仰行程本来就短，
  不是指令没生效——判定"有没有转"要看成对发（左+右）之后是否回到原位
- 独立窗口端到端：方向盘在 `QRect(12, 404, 104, 104)`，画面 `QRect(0, 38, 760, 482)`
  （标题栏 38 px 被正确扣掉）；点一下只发一条、方向「上」、go2rtc 受理
  （`scripts/verify_camera_ptz_popout_ui.py`）

不做：预置位、巡航、跟随、变焦、画面拖动定位。校准（`op=5`）常量留在
`camera.PTZ_CALIBRATE` 里但界面没入口——误点会把画面拉回原点，不确定该放在哪。

### 已知边界

- 实时画面、声音、云台方向 + **存储卡回放**（2026-12-02 落地、12-04 真机验收，详见本文
  「存储卡回放」「进度条与拖动」）。**画质切换、云存储录像明确取消**
  （理由见 TODO「摄像头二期」）。SD 卡回放曾于 2026-11-08 取消，11-27 重新提出后技术前提
  变了（同一条 MISS 会话即可做，不必换整套取流栈），见
  [mijia-desktop-video.md](../reference/mijia-desktop-video.md) §6.2
- **详情页不自动起流**（2026-11-27 改成自动、**2026-12-02 用户要求取消**）：
  只走远程中继之后，"进页面就拨号"等于每次进页面都白等 6–10 秒、还白占一个观看位，
  所以回到"点播放才连"。`DetailDialog._auto_start_camera()` 与 `_cam_auto_started`
  一起删掉，构造里不再挂 `QTimer.singleShot(0, ...)`；画面停在播放键上等用户点。
  从卡片墙搬过来的在播画面（`_cam_adopted`）仍由 `adopt_playing_camera` 接管——那是
  用户已经点过播放的，不算自动播。
  历史沿革：`prefs.camera_preheat` 主窗口预热开关与设置页「取流方式」下拉
  2026-11-27 **删除**（前者是进程级预热、拨号那 3 秒省不掉）；取流通道固定
  **只走远程中继**（2026-12-02 用户定，局域网直连整条删掉，`camera_network`
  偏好键连同三档一起没了）。见 `docs/dev/ui.md`「设置页」、
  `docs/reference/mijia-desktop-video.md` §6.1.1 与 `scripts/verify_camera_autoplay.py`
- 本程序对一台摄像头只开**一条** P2P 会话（多路观看复用 go2rtc 的 producer）；设备侧
  最多允许 **3 路并发**——实测第 4 路被设备直接掐断（go2rtc 日志 `miss: read media:
  cs2: EOF`），前三路不受影响。所以和米家 App 同看是可以的，占满 3 个观看位时后连的
  那一路才会掉
- **暂停不等于断开，也不等于让位**。实测暂停 4 秒内设备仍以 ~170 KB/s 向本机推流，
  控件只冻结在 1 帧：详情页开着（就绪 / 暂停 / 播放）就一直占着 3 个观看位之一，
  也一直走摄像头的上行带宽。离开详情页才会真正断开
- 所以**闲置 3 分钟会自动释放连接**（就绪和暂停都算闲置，播放不算）：画面变成
  「闲置 3 分钟，连接已释放」，点播放重新取流（远程要先握手 2–4 秒，再等 GOP；
  本机冷启实测 6–10 秒）。阈值见
  `camera_view.IDLE_RELEASE_SECONDS`，测试可用 `MIHOME_CAMERA_IDLE_SECONDS` 调小
- **崩了不会一直占着位**。实测强杀程序后，设备侧的观看位在停止推流后立刻可用
  （新会话 0 秒内就能连上）；但 Windows 不会跟着结束子进程，会留一个 go2rtc 占住
  1984 / 8554。启动时会按 `<data>/go2rtc/runtime.json` 把它清掉——三样都对上才动手：
  pid 还活着、映像名是 `go2rtc.exe`、命令行里有本程序的配置路径，所以不会误杀用户
  自己跑的 go2rtc
- 流被掐断时能分辨原因：go2rtc 日志里 20 秒内出现 `cs2: EOF` / `read media` 就写
  「画面中断：观看位可能已满（最多 3 路）」，否则还是通用文案
- 点播放后才连 RTSP（打开页面只预启动 go2rtc，不建立会话、不占观看位）。远程首帧
  实测 **6–10 秒**：要先建 relay 会话（2–4 秒）再等一个完整 GOP（摄像头 3 秒才出
  一个 IDR）+ 解码
- **只走远程中继（2026-12-02 起）**：局域网直连（`probe_local` 探测、`xiaomi://` 直连
  URL、`lan_first` 回落、`open(remote=)` 参数、`camera_network` 三档偏好）整条删掉。
  实现是 `core/relay.py` 的旁路代理——把 relay 会话伪装成 `127.0.0.1` 上的"设备"交给
  go2rtc，媒体仍是 MISS 加密负载，程序只搬传输层，没有改 go2rtc 源码
  - 远程要先向云端要授权（`miss_get_vendor`），再做分阶段的无应答 UDP 握手
    （`LIST_REQ1` → `RLY_HELLO` → `RLY_PORT` → `RLY_REQ`），一次通常 2–4 秒，
    网络差时更久；加上等 GOP，**远程首帧通常在 6–10 秒**
  - 远程会话同样占一个观看位。只在真正播放时建立；关闭详情页或闲置释放会主动断开，
    不在后台占位。按设备各存一条（多路同屏互不干扰）
  - 失败原因会分开写：relay 没有响应、relay 拒绝注册、relay 没分配端口、
    摄像头没有加入（多半是观看位已满或设备离线）、授权到期
  - **必须真实外网才能验证**：relay 的 `25000/UDP` 要能从当前网络出去，
    `api.mijia.tech` 要能访问。对称 NAT 下走 relay 是设计预期，但不同运营商 / 企业
    防火墙的 UDP 行为可能不同。代码只做了协议函数与离线路径校验，**没有在真实异地
    网络下回归过**
- go2rtc 自身仍然只有"往设备局域网 IP 的 32108/UDP 发 LAN search"这一条路
  （`pkg/xiaomi/miss/cs2/conn.go`）；程序里那条路已经不再使用，全部经由上面那层旁路
- 画面是 2960×1666 的 HEVC，解码靠 Qt 的 FFmpeg 后端。控制台里那几类行都不是故障：
  - `qt.multimedia.playbackengine.codec: "No HW decoder found"` —— 我们主动关了硬解
    （见上文），Qt 例行提示一次。已在 `camera_view.py` 导入期把**这一个类别**关掉
  - `[av1_mf] / [h264_mf] / [hevc_mf] … could not find any MFT` —— ffmpeg 在枚举
    Windows 的 MediaFoundation 编解码器，4 行，一次性
  - `Could not find ref with POC` / `Skipping invalid undecodable NALU` —— 从 GOP 中间
    开始解码的必然结果，每次打开约 60 行，**出画即停**。它和「首帧等 3 秒」是同一个
    原因的两面：那 60 帧本来就解不出来
- 摄像头自带的时间水印会一起显示（那是画面的一部分，去不掉）
