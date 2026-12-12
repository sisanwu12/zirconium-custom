# FlClash 运行但没有窗口

本机 FlClash `0.9.5+2026112607` 在 niri Wayland 会话中进程和托盘仍在运行，
但没有窗口，应用激活调用超时。重启界面进程并以 `GDK_BACKEND=x11` 启动后，
窗口、仪表盘和激活响应恢复正常；TUN 辅助服务仍正常运行。
这与[上游同版本 Wayland 渲染问题](https://github.com/concord-net/FlClash/issues/3124)一致。

安装用户级兼容设置：

```bash
python3 desktop/install-flclash-x11.py
```

安装器为菜单入口和已有的 `flclash-url-handler.desktop` 添加 X11 环境变量，
并为 `app-FlClash@autostart.service` 添加独立的环境变量 drop-in。
应用重写自启动入口后 drop-in 仍然有效。安装器不启用原本关闭的自启动，
也不修改订阅、节点或代理设置。不同内容的现有文件会先备份为
`*.before-flclash-x11-*`；重复运行不会重复添加参数。

安装后需完全退出旧界面进程，再从菜单启动；若旧界面已卡死，先核对 PID
和可执行文件，再终止该界面进程。重启界面期间代理可能短暂重连。
不要停止 `flclash-helper.service` 或删除应用数据。

```bash
systemctl --user show app-FlClash@autostart.service -p Environment
niri msg windows
```

修复后的窗口 app-id 为 `Com.follow.clash`。应用开启了“静默启动”时，
登录后仍会隐藏窗口，从菜单或托盘激活即可显示。

升级后如需恢复原生 Wayland：退出 FlClash，恢复两个桌面入口的备份
（本次新建的 `~/.local/share/applications/FlClash.desktop` 可直接删除），
删除 `~/.config/systemd/user/app-FlClash@autostart.service.d/20-x11.conf`，
再运行 `update-desktop-database ~/.local/share/applications` 和
`systemctl --user daemon-reload`，最后重新启动 FlClash。

# Bitwarden 自启动后托盘缺失

若 `app-com.bitwarden.desktop@autostart.service` 正在运行，但 DMS 托盘没有图标，
先检查应用日志。当前安装包创建托盘时使用
`org.freedesktop.StatusNotifierItem-2-1`，而包内仅有对
`org.kde.StatusNotifierWatcher` 的访问权限。实际观察到的错误：

```text
Failed to get the ownership of org.freedesktop.StatusNotifierItem-2-1
org.freedesktop.StatusNotifierItem-2-1 is not owned by the bus
```

可针对该名称增加用户级权限（这是持久的 Flatpak 权限变更，应确认后执行）：

```bash
flatpak override --user --own-name=org.freedesktop.StatusNotifierItem-2-1 com.bitwarden.desktop
```

修改后需完全退出并重新启动 Bitwarden。只重启自启动服务可能留下 Flatpak
scope 中的旧进程；必要时停止该服务、执行 `flatpak kill com.bitwarden.desktop`，
再启动该服务。不要清空全部用户 override：本机还有浏览器原生通信目录等独立设置。

# Rayburst Flatpak 登录自启动

Rayburst 的应用内“登录时启动”会把 `Rayburst.desktop` 写到
`~/.var/app/dev.aninsomniacy.rayburst/config/autostart/`，其中 `Exec` 也是沙箱内的
`/app/extra/rayburst/usr/bin/rayburst`。宿主桌面既不扫描该目录，也不能直接执行此路径。

安装宿主机入口：

```bash
python3 desktop/install-rayburst-autostart.py
```

入口写入 `~/.config/autostart/Rayburst.desktop`，通过 `flatpak run --command=rayburst`
使用包内包装脚本启动，并保留 `--autostart`，让应用按自启动设置决定窗口是否显示。
安装会刷新用户服务，不重启应用；已有不同内容的入口会先备份。

```bash
systemctl --user cat app-Rayburst@autostart.service
# 关闭这个宿主机入口（应用内开关只管理沙箱内入口）：
rm ~/.config/autostart/Rayburst.desktop
systemctl --user daemon-reload
```

# chat 容器打开宿主机浏览器

在宿主机运行，修复现有 `chat` 容器的网页打开入口：

```bash
sh desktop/install-chat-browser.sh
```

Distrobox 默认的 `xdg-open` 转发会把容器当前目录传给宿主机。如果从 `/opt/wechat` 等宿主机不存在的目录打开链接，或当前目录带有容器专用的 `/run/host` 前缀，`host-spawn` 会返回 127。新入口移除该前缀，并在目录不共享时改用共享主目录，再调用宿主机 `/usr/bin/xdg-open`，由宿主默认关联选择 Helium。相对文件路径会先转换为宿主路径；容器独有文件会明确报错。

安装器备份并原子替换容器的 `/usr/local/bin/xdg-open`，不跟随原有的 `distrobox-host-exec` 符号链接。无需重启应用或容器，常规容器重启和 APT 更新后保留；重建容器后需要重新安装。

验证（会打开测试网页）：

```bash
distrobox enter chat -- sh -c 'cd /opt/wechat && xdg-open https://example.com'
```

备份位于容器 `/usr/local/bin/xdg-open.before-chat-browser-*`。需要恢复时，在容器内用 `sudo mv -Tf <备份路径> /usr/local/bin/xdg-open` 恢复对应备份。

# 飞书输入法候选框黑色圆角

在 niri + 较旧 xwayland-satellite 下，如果 X11 合成器选择 `_NET_WM_CM_S0` 没有所有者，Fcitx 会创建不透明候选窗，主题的透明圆角就会显示为黑色。[上游修复](https://github.com/Supreeeme/xwayland-satellite/pull/381)是在 satellite 中声明该选择的所有权。

当前桌面会话中安装兼容服务：

```bash
python3 desktop/install-xwayland-compositor-compat.py
```

服务只在 niri 下启用，为已有的 XWayland 合成能力补上声明。检测到已有所有者时直接退出，不替换它；收到所有权接管通知也会退出。升级到已修复的 satellite 后无需继续持有声明。脚本保存在 `~/.local/bin/`，用户服务在登录后启动，适用于 chat 容器内通过 XIM 使用宿主 Fcitx 的飞书。

飞书保留 X11 启动。不要通过强制 `--ozone-platform=wayland` 解决黑角：本机飞书 7.72.23 在 1.75 倍缩放下会出现鼠标点击位置偏移。

检查与撤销：

```bash
python3 desktop/xwayland-compositor-compat.py --check
systemctl --user status xwayland-compositor-compat.service
# 撤销兼容声明，并停止登录自启
systemctl --user disable --now xwayland-compositor-compat.service
```

停止服务即可释放声明，不需要重启桌面。原有脚本或服务如有差异，会备份为同目录的 `*.before-ime-fix-*`。验证时在飞书搜索框输入拼音，确认候选框圆角透明，并检查鼠标点击位置正常。

# DMS 登录界面壁纸同步

在当前桌面用户的终端运行：

```bash
python3 desktop/install-desktop-sync.py
```

安装器备份原有脚本和用户服务，通过系统认证窗口更新 greeter 缓存链接，随后启动同步。不会重启 greetd、退出桌面或重启系统。系统链接和 greetd 原配置备份位于 `/etc/greetd/desktop-sync-backup-*`。

旧方案的 `wallpapers.json` 依赖定制 QML。新版 dms-greeter 使用内嵌界面，不再读取该映射。现在把桌面 session、settings 和配色生成快照，将壁纸路径改写为 `/var/cache/dms-greeter/wallpaper-cache/<用户名>/` 内的图片，并把根缓存和当前用户缓存指向这些快照。开机显示壁纸不再依赖访问用户主目录。

用户 path 单元监测 `~/.local/state/dms/session.json`、`~/.config/dms/settings.json`、`~/.cache/dms/dms-colors.json`；定时器每五分钟补充同步。状态和图片保存在 `/var`，脚本和服务保存在用户主目录，常规 bootc 更新后继续保留。重新运行 DMS 自带的 greeter sync 可能重建链接，届时需重新运行本安装器。

检查：

```bash
systemctl --user status dms-greeter-wallpapers.path dms-greeter-wallpapers.timer
journalctl --user -u dms-greeter-wallpapers.service -n 20
dms-greeter status
```

`dms-greeter status` 的“symlink points to wrong location”在此方案下是预期结果：它只认可直接链接到主目录，此处有意链接到快照。不要按其提示运行 `sync`，否则会恢复直接链接。可用 `readlink /var/cache/dms-greeter/session.json` 确认目标位于 `wallpaper-cache`。

登录密码环仍由 `/etc/pam.d/greetd` 的 `pam_gnome_keyring.so` 处理。本安装器不修改认证栈或密码环。用密码登录应能解锁同密码的 login 密码环；指纹或自动登录不提供解密密码。

## 登录后提示“Authentication is required to update software”

这是更新操作的 polkit 授权提示。当前 DMS 2.0 的后台检查会调用 rpm-ostree 的 `AutomaticUpdateTrigger`，即使手动更新命令已经配置为 `update`，也可能在登录后弹出认证窗口。可关闭 DMS 自带后台检查：

```bash
dms ipc call settings set updaterCheckOnStart false
dms ipc call settings set updaterNotify false
```

前者关闭启动检查，后者在更新页面未打开时停止后台轮询。仓库的 `opt-updater.timer`、`zirconium-custom-update-notify.timer` 和手动 `update` 不受影响。主动打开 DMS 软件更新页面仍可能触发其自带检查，日常系统更新请使用 `update system`。
