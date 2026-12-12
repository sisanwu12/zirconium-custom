# Steam / Wallpaper Engine / we-layerd

适用本机 Zirconium 45 bootc、niri + DMS、AMD 880M/890M。Steam 使用已有 Flathub，we-layerd 使用上游正式版 AppImage，校验 SHA-256 后解包一次运行，保留宿主 Mesa/Vulkan 驱动。无需为播放器修改系统镜像、安装 Wine 或启动 Windows 版 Wallpaper Engine。

## 安装与位置

```bash
flatpak install --system flathub com.valvesoftware.Steam
python3 desktop/wallpaper-engine/install.py --version 0.2.10
```

已下载上游 AppImage 和 `SHA256SUMS` 时，可加 `--download-dir /path/to/downloads`。安装器只安装程序、启动入口、独立 niri 规则和未启用的用户服务，不选择壁纸或开启自启动。

- 程序：`~/.local/opt/we-layerd/<版本>/AppDir/`，`current` 指向当前版本；保留原 AppImage、校验文件和安装记录。
- 启动入口：`~/.local/bin/we-layerd`、`~/.local/bin/we-gui`、`~/.local/bin/wallpaper-mode`；主题钩子：`~/.local/bin/we-theme-sync`。
- 应用菜单：Wallpaper Engine (we-layerd)、恢复 DMS 静态壁纸。
- 配置：`~/.config/we-layerd/config.toml`；缓存：`~/.cache/we-layerd/`。
- 用户服务：`~/.config/systemd/user/we-layerd.service`。
- niri：`~/.config/niri/we-layerd.kdl`。
- DMS 静态背景同步插件：`~/.config/dms/plugins/weWallpaperSync/`。
- 首帧导出助手：`~/.local/libexec/we-layerd/capture-frame.py`，使用当前 AppImage 自带的渲染库，不需要额外安装播放器或编译工具。

本机 `niri/local.kdl` 由 Home Manager 管理。在其源文件 `~/.config/home-manager/modules/core.nix` 的 `"niri/local.kdl".text` 内加入：

```kdl
include optional=true "we-layerd.kdl"
```

随后 `home-manager switch --flake ~/.config/home-manager#ssw12`，再执行 `niri validate`。不要修改 Nix store 链接目标或 `~/.config/niri/dms/*.kdl` 自动生成文件。本次已备份源文件并完成激活。

## 正版资源与 Flatpak

Steam 登录、Steam Guard 和购买由用户完成。在 Steam 安装已拥有的 Wallpaper Engine（App ID `431960`）；必要时在其“属性 → 兼容性”选择 Proton，让 Steam 下载 Windows 资源。原生播放不运行 Proton。

本次依用户要求，只下载两个 Scene 场景，工坊目录共约 **21 MiB**，保留原 497 个订阅。Steam 已退出；`appmanifest_431960.acf` 的 `AutoUpdateBehavior` 已备份后设为 `1`（仅启动时更新），避免日常触发全量同步。不要从 Steam 启动 Windows 版 Wallpaper Engine；日常打开下面的原生播放器即可。若以后启动 Steam，先核实下载队列仍暂停。

| 壁纸 | 工坊 ID | 页面标示大小 |
| --- | --- | --- |
| Neon Sunset | `1548688862` | 约 1.4 MB |
| NieR:Automata [Become as Gods] | `1845706469` | 约 18.5 MB |

需要只拉取某个壁纸时，可在 Steam 打开 `steam://open/console`，逐项输入：

```text
workshop_download_item 431960 1548688862
workshop_download_item 431960 1845706469
```

等 Steam 报告下载成功后退出客户端，并检查没有恢复全量工坊队列。这种逐项下载不需要取消原订阅。

本机默认库的路径：

```text
~/.var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/common/wallpaper_engine/assets
~/.var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/workshop/content/431960/<壁纸ID>/project.json
```

`renderer.assets_path` 指向 `assets`；`renderer.source` 指向包含 `project.json` 的壁纸目录。we-gui 会探测该 Flatpak 路径，GUI 内 Assets 设置显示 Wallpaper Engine 安装根目录。宿主原生 we-layerd 可读取同一用户的 Flatpak 数据，不需要为 Steam 授予整个 home/host 权限。若以后迁移 Steam 库，应重新核实路径和新位置对应的精确 Flatpak 访问权限。

## 播放、切换与恢复

```bash
wallpaper-mode dynamic       # 启动，验证呈帧后保持运行；不改变自启动状态
we-gui                       # 启动原生服务后打开壁纸库，可应用壁纸和播放列表
we-layerd ctl status
we-layerd ctl pause
we-layerd ctl resume
wallpaper-mode static        # 停止播放器、关闭自启动、恢复 DMS 静态壁纸
```

切到动态壁纸前，辅助脚本备份 DMS 用户设置，禁用 Wallpaper Carousel 和旧 linuxWallpaperEngine 插件，停用 DMS 静态壁纸绘制、轮播及静态概览模糊层。面板、启动器、锁屏和更新设置保留。此 DMS 版本的 IPC 不支持设置对象，`screenPreferences.wallpaper=[]` 使用 DMS 支持热重载的用户 `settings.json` 原子写入。

停止或启动失败时，服务恢复备份中的壁纸相关设置及 Wallpaper Carousel，不覆盖其它面板／锁屏显示选择。完整备份位于 `~/.local/state/we-layerd-desktop/backup-*/`；活动快照是 `active-static-settings.json`。原静态图片不删除，原背景和锁屏路径保存在恢复快照中；动态模式下使用下述实际渲染首帧同步。

niri 只对 `^wallpaper-engine-renderer$` 设置 `place-within-backdrop true`。配置 `interactive=true`、`input_mode="background_proxy"` 时，输入代理 `we-layerd-input-proxy` 保留在普通背景层；概览本身按上游设计不支持壁纸交互。

正式壁纸通过播放、切换、概览和资源检查后，才执行：

```bash
systemctl --user enable we-layerd.service
```

服务安装到 `dms.service.wants/`，在图形会话和 DMS 就绪后运行，并随 DMS 停止／重启。启动前还会等待 DMS IPC；启动后确认每个活动输出至少呈现三帧。失败或停止自动恢复静态设置，DMS 已退出时也能恢复持久配置。此检查验证启动时状态，不能保证所有创意工坊壁纸兼容。原生解析器对某些特效可能有差异。

### 2026-11-27 重启后 DMS 未启动的修复

旧壁纸单元安装在 `graphical-session.target.wants/`，同时要求排在 DMS 之后；本机 DMS 又要求排在 `graphical-session.target` 之后，形成启动顺序循环。首次重启日志明确显示 systemd 为打破循环删除了 DMS 的启动任务。已移除旧链接，将壁纸安装目标改为 `dms.service`，明确排在图形会话和 DMS 之后，并加入 DMS IPC 就绪检查。安装器会迁移旧链接，更新后不会重新引入这个问题。

已实际恢复 DMS 并重启 DMS 验证：面板服务恢复后，动态壁纸自动启动、持续呈帧且主题同步正常；两者自启动均启用，重启过程中没有新的 ordering-cycle 日志。完整电脑重启未由助手触发。验证记录在 `~/.local/state/we-layerd-desktop/startup-fix-validation-20261127.txt`。

回归测试使用 systemd 的离线事务验证器，能复现旧循环并验证新依赖关系；同时检查 IPC 不可用时的静态恢复：

```bash
python3 -B desktop/wallpaper-engine/test_session_startup.py -v
```

注意 systemd 验证器即使删除了循环中的启动任务，也可能返回成功；测试会检查循环诊断，不仅检查退出码。

0.2.10 GUI 在“应用”时可能把系统服务替换成自己管理的子进程。安装器保留原始 `we-layerd.real` 二进制，在解包目录加入启动脚本，仅将 GUI 发起的 `run` 转交给用户服务；CLI 及原始 AppImage 不变。这样应用壁纸后退出 GUI，壁纸仍由 systemd 管理。

## 随动态壁纸同步 DMS 主题色

已启用官方 `wallpaper_applied` 钩子：

```toml
[hooks.wallpaper_applied]
command = "/home/ssw12/.local/bin/we-theme-sync"
args = []
```

壁纸成功呈现第一帧后，脚本导出同一壁纸的实际渲染首帧，使用宿主 Matugen 的只读模式从此 PNG 提取种子色，再通过 DMS 官方 IPC 设置 `matugenSeedColor` 和动态主题。DMS 自行生成明暗色板并运行已有应用主题模板；保留当前明暗模式、配色方案和对比度。此操作不修改 DMS 自动生成文件。

仅在启动／切换成功后运行一次，不持续截图或逐帧取色。导出或取色失败时保留最近成功的背景和主题，不影响壁纸播放。本机当前使用 DMS 的 dominant 取色模式。已保存的自定义场景属性会传入导出渲染器；音乐频谱、实时媒体、鼠标位置等瞬时输入不从正在播放的进程复制。

当前羽毛笔场景的实际首帧种子色为 `#5c6468`。原先的 `theme-validation.json` 记录的是预览图取色；最新记录见 `first-frame-validation-20261203.json`。

`wallpaper-mode static` 会恢复进入动态模式之前的主题及种子色，`wallpaper-mode dynamic` 会重新按当前动态壁纸取色。已经验证服务停止和重启后的恢复，登录自启动保留。当前同步状态位于 `~/.local/state/we-layerd-desktop/theme-sync.json`。主题应用与恢复共用文件锁，耗时的首帧导出在该锁外执行，完成后重新核对活动壁纸与渲染配置，避免停止服务后旧钩子把主题改回去。

如需关闭自动取色并继续播放动态壁纸，先备份并移除 `config.toml` 的 `[hooks.wallpaper_applied]` 段，再执行 `wallpaper-mode static`、`wallpaper-mode dynamic`；按需重新启用自启动。这样会恢复原主题，之后不再跟随壁纸。安装器会为没有此钩子的现有配置添加默认主题同步，更新后如需保持关闭，可将该段设为 `command = ""`、`args = []`。

## 同步桌面和锁屏的实际渲染首帧（2026-12-03）

已按用户最新选择改成实际渲染首帧。在成功应用动态壁纸后，同一钩子会启动短时离屏渲染进程，以活动输出的实际渲染尺寸导出第一张可用画面，生成单帧 PNG，保存在 `~/.local/state/we-layerd-desktop/wallpaper-stills/`，并同步为 DMS 的静态桌面背景及锁屏壁纸。动态播放继续由 we-layerd 提供，DMS 静态背景层在动态模式下仍保持关闭，不覆盖动画；需要静态图的 DMS 界面可读取此背景。

导出助手通过原生渲染库的 C ABI 请求 SHM/BGRA 帧，复制完成即销毁渲染会话退出，不创建 Wayland 窗口，不执行屏幕截图，因此不会把普通窗口或面板截进背景。导出进程强制静音，外层最多等待 30 秒；失败时不影响原播放进程。PNG 使用壁纸文件元数据、显示分辨率、渲染属性和播放器版本的摘要命名，条件不变时复用缓存，变更时生成新路径，避免 Qt 缓存旧图。

使用活动输出的 `runtime.source`，而不是可能过期的全局 `renderer.source`；带入用户属性、缩放方式、旋转、MSAA 等参数。图片分辨率与实际渲染尺寸一致，本机为 **2880×1800**，不再受当前项目 160×160 GIF 预览的限制。它是独立渲染会话的第一帧，不是任意时刻的桌面截图。

本地 DMS 插件 `weWallpaperSync` 提供 `we-wallpaper-sync` IPC，调用 SessionData 的原生接口同步亮色和暗色背景，并设置 `lockScreenWallpaperPath`。原来的按明暗模式／显示器选择背景的开关不变。只写会话原生设置，避免外部直接写 `session.json` 后与 DMS 内存状态不同步。

```bash
dms ipc call we-wallpaper-sync status
```

`wallpaper-mode static` 仍是恢复原静态壁纸的入口：它恢复同步前的亮色、暗色背景路径、锁屏路径及主题设置。原图没有删除。恢复快照新增了这些字段，已有活动快照也会在首次同步前补充备份。重新启用动态模式后会再次自动同步当前壁纸首帧。

首帧导出适配当前安装的 we-layerd **0.2.10** 及其打包渲染库 ABI；更新播放器版本前需核对适配器，版本不匹配时停止同步、保留最近成功图片，原生播放不受影响。代码对应上游 renderer 提交 `cc8b2c74db77e45598b15408def2d7ee149cdc4b` 的 `include/wallpaper/abi/WeRenderer.h`。当前实现接受 Scene 和 Video 项目，实际验证重点为本机 Scene；Web 暂不导出。其它原生渲染器不支持的工坊特效仍可能有差异。

已实测 Neon Sunset → 羽毛笔的自动同步，两张均为 2880×1800 单帧 PNG。Neon 首次导出与同步约 1.59 秒，羽毛笔缓存同步约 0.27 秒，停止服务后原背景／锁屏路径恢复，再启动后重新同步约 0.53 秒。两个导出的帧均为 `serial=1`、`pts_ns=0`。原用户配置逐字恢复，DMS 与播放器继续运行，自启动保留，导出助手已退出。6 项回归检查通过。实际锁屏演示截图已检查并关闭，没有锁定会话；DMS 原有锁屏模糊效果保留。完整记录：`~/.local/state/we-layerd-desktop/first-frame-validation-20261203.json`；锁屏截图：`validation-20261203/lock-first-frame.png`；导出日志：`last-frame-export.log`。未为此重启整台电脑。

回归检查包括 SHM 行填充与 BGRA 通道、旋转、自定义属性、慢导出期间静态恢复锁仍可用、壁纸变化后丢弃旧结果，以及原有登录依赖和离线恢复：

```bash
python3 -B -m unittest discover -s desktop/wallpaper-engine -p 'test_*.py'
```

## 本机实际验证（2026-11-27）

- 已安装 Steam Flatpak 1.0.0.87；Steam 自更新客户端，用户自行登录并确认已拥有 Wallpaper Engine。
- Wallpaper Engine 正版 assets 已安装。Steam 选择并下载了 Proton Experimental、Steam Linux Runtime 4.0；安装脚本求值器有报错，但 Windows 资源完整下载、原生场景实际可播放，无需运行该求值器或 Windows 播放器。
- we-layerd 官方 0.2.10 AppImage：`a3390e161febbf838ba2b25e3a50c8301dde76347436197eafbe6c3167527861`，与发布的 SHA256SUMS 一致。保留原包及校验记录，程序与原包共约 867 MiB。
- GPU 实际识别为 `AMD Radeon 880M Graphics (RADV STRIX1)`；2880×1800、1.75 缩放、30 FPS，DMA-BUF 呈帧。
- 两个指定工坊 Scene 已完成下载，目录共约 21 MiB。Neon Sunset 与 NieR 均播放、切换成功；当前保存为 NieR，二者各自保存 30 FPS、静音设置。
- niri 概览只有一份壁纸背景，没有重复到工作区卡片上。暂停／恢复、窗口全屏自动暂停和静态壁纸恢复均已实际验证。
- DMS 静态恢复后 `screenPreferences.wallpaper=["all"]`、Wallpaper Carousel 已重新加载、原静态壁纸可见；动态模式下其静态壁纸及模糊层关闭，面板仍正常显示。
- GUI 启动适配已实际测试：GUI 发起 `run` 后播放器位于 `we-layerd.service` cgroup；打开和退出 GUI 后播放器 PID 保持一致，持续呈帧。
- 最终 `we-layerd.service` 为 `enabled`、`active`，`last_error` 为空。已验证服务重启；没有为此注销会话，完整注销后重新登录仍待用户正常登录时确认。
- Steam 已退出；Wallpaper Engine 仅启动时更新，原订阅保留。以后打开 Steam 仍应核实下载队列，避免手动恢复全量同步。

两次 10 秒采样（进程内存不含 GPU 显存；GPU 忙碌率是全系统值，不能全部归因于壁纸）：

| 场景 | CPU（单核百分比） | 服务内存 | 全 GPU 忙碌率 |
| --- | --- | --- | --- |
| Neon Sunset | 约 4.3% | 约 20.5 MiB | 14%～27% |
| NieR:Automata | 约 4.5% | 约 47.4 MiB | 21%～27% |

截图和原始状态、资源采样保存在 `~/.local/state/we-layerd-desktop/validation-20261127/`。安装配置和恢复脚本位于本目录；Home Manager 中本次只增加独立 niri 规则的可选 include，既有未提交修改保留。

## 更新、回退、卸载

Steam / Wallpaper Engine / 创意工坊由 Steam 自行更新；Flatpak 包通过 `flatpak update com.valvesoftware.Steam` 更新。既有系统统一 `update` 流程未修改。

we-layerd 更新前先恢复静态壁纸，查看上游正式版本，再安装指定版本：

```bash
wallpaper-mode static
python3 desktop/wallpaper-engine/install.py --version <新版本>
wallpaper-mode dynamic
# 验证后按需重新启用自启动
systemctl --user enable we-layerd.service
```

安装器下载对应上游 `SHA256SUMS` 并验证，保留旧版本目录。回退时停止服务，把 `current` 链接改回保留的版本，再验证播放。升级前的启动脚本和单元也保留为 `*.before-we-layerd-*`。

卸载前运行 `wallpaper-mode static`，再禁用并移除 DMS 的 `weWallpaperSync` 本地插件，以及本节列出的 we-layerd 程序目录、三个入口及主题钩子、首帧导出助手、两个菜单文件、用户服务及 niri 独立规则；删除 Home Manager 源文件中的可选 include 并重新激活。`systemctl --user daemon-reload`。Steam 独立卸载使用 `flatpak uninstall com.valvesoftware.Steam`；不要自动删除游戏库、订阅或账号数据。

## 诊断与已知限制

```bash
we-layerd doctor --config ~/.config/we-layerd/config.toml
journalctl --user -u we-layerd.service -n 80 --no-pager
niri msg layers
wallpaper-mode status
```

本机上游 0.2.10 AppImage 的 GStreamer 精简包不含 Matroska/WebM 解封装插件：本地 VP8/WebM 测试未能启动，而 H.264/MP4 已实际通过 DMA-BUF 播放。不混装宿主 GStreamer 插件，以免引入 ABI 混用；遇到这类壁纸应换用受支持的版本或重新评估完整 Nix 构建。

开启背景输入代理时，鼠标进入／离开会产生焦点事件。0.2.10 场景后端会把这类事件记为 `runtime.input: scene backend currently supports pointer input only` 诊断。已观察到该提示，场景持续呈帧且 `last_error` 为空；不要把诊断计数为零作为完整兼容性的承诺。键盘或特定交互未作完整验证。

上游：[正式版](https://github.com/Aromatic05/we-layerd/releases)、[安装](https://github.com/Aromatic05/we-layerd/blob/main/docs/BUILDING.md)、[niri 输入代理与配置](https://github.com/Aromatic05/we-layerd/blob/main/docs/CONFIGURATION.md)、[自启动与控制](https://github.com/Aromatic05/we-layerd/blob/main/docs/ADVANCED.md)。
