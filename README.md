# Cudy TR3600 v1 固件（基于 ImmortalWrt master）

为 Cudy TR3600 v1（R126，MT7987B + MT7990 Wi‑Fi，512 MB 内存）编译 ImmortalWrt。官方仓库还没有这个机型；本仓库只保存设备适配、少量自有插件和编译配置，源码在编译时按固定提交拉取。

- 基座：ImmortalWrt master `78eb1c4`，内核 6.18.67
- 默认管理地址：`192.168.10.1`，没有密码，首次登录后请立即设置
- 默认主机名：`cudy-tr3600`；默认 Wi‑Fi 名称也是 `cudy-tr3600`，2.4G 和 5G 同名、默认不加密（首次登录后请在“网络 → 无线”为两个频段设置相同的密码，加密方式建议选 WPA2-PSK/WPA3-SAE Compatibility Mode：旧设备看到的是普通 WPA2，支持的新设备使用 WPA3）；软件源：ImmortalWrt 官方源，外加 iStore 自己的源
- 已在一台 TR3600 v1 上验证启动、2.4G 与 5G Wi‑Fi、首页和风扇控制；USB 上网与断网自动切换只在模拟环境里测过。刷机前请确认型号为 TR3600 v1，并准备好恢复手段

## 固件自带

| 菜单 | 功能 |
| --- | --- |
| 首页 | 网络拓扑、各接口接通速率、每台设备的网速、带宽、负载和连接数曲线（实时与 24 小时，记录只存在内存里，重启后清空）、路由器状态 |
| 状态 | 概览（含 CPU 和 Wi‑Fi 温度）、USB 状态 |
| 系统 | 软件包、Run 安装器、磁盘管理、文件管理器、终端、fuckme 主题设置、散热风扇控制、USB 管理 |
| iStore | 应用商店 |
| 网络 | 接口、无线、路由、DHCP、DNS、诊断、防火墙（硬件流量分载和全锥形 NAT 按 ImmortalWrt 默认开启） |

- **风扇**：按“温度—转速”曲线无级调速，可拖动、增删 2–8 个点，内置安静、均衡、强力、全速四种预设，默认均衡。曲线缺失或无效（例如配置文件被清空）时全速运行。“自动测试”会测出最低可转输出和转速范围（约 1–2 分钟，超过 80 °C 自动中止）；测不到转速时可手动试转并记录。达到 90 °C 强制全速；控制程序异常时，内核在 95 °C 强制全速。在一台零售机（R126）上，测速脚 GPIO5 在半速和全速时都没有脉冲，读不到转速；该机的原厂固件也没有启用测速。
- **USB 上网**：按中兴 F40、F50 Pro 的 RNDIS / NCM / ECM 模式准备了驱动，插入后自动成为第二个 WAN，有线 WAN 优先；没插过时不会有多余的接口。在“网络向导 → 网口配置”的 WAN 行可以同时勾选网线口和 USB 网卡，取消勾选即停用，重新插入也保持停用。也支持手机 USB 共享和 Realtek USB 网卡；U 盘、硬盘等其他 USB 设备不受影响。
- **断网自动切换**：网线和上网卡同时接着时，有线上游断网（网线没掉、但上不了网）通常 20 秒内自动改用 USB，有线稳定恢复约半分钟后切回（10 分钟内反复断网时，每次要等更久，最长约 5 分钟）；拔掉网线或上网卡时立即走剩下的那条。切换时已有连接会断开重连。上级路由器重启时，要等它真正连上外网才切回有线；使用上网卡期间，路由器自身不再向有线口查询域名，以免断网的上级路由器返回假地址。默认开启，可在“系统 → USB 管理”关闭。探测大陆和境外共 5 个地址，任意一个连通就不算断网。只有网线和上网卡都拿到地址时检测程序才会启动，少一条就退出，U 盘、硬盘、未开启网络共享的手机和 USB 无线网卡都不会触发。平时只有一个常驻的 ping 每 5 秒经有线口问一次，没有回音才全面复核；USB 待命时不发探测流量。系统自带的切换只看网线和地址是否还在，发现不了上游断网。如果在 OpenClash 里绑定了有线网卡（“绑定网络接口”），代理流量不会跟着切换，请保持默认。
- **省电**：网络向导的后台在打开页面时才启动，闲置约 10–20 分钟后退出（旁路由模式或设置了设备分组、配额、访问规则时保持运行）。上级路由与本机 LAN 网段重叠时，它仍会自动改 LAN 地址（通常变为 192.168.100.1，之后用新地址登录），但不再支持“外网不通时从 LAN 口自动获取地址”。iPhone 共享和硬盘健康监测接上对应设备才运行。
- **硬盘**：支持 ext4、exFAT、FAT、NTFS，插入后自动挂载。

## 可选功能

| 功能 | 默认 |
| --- | --- |
| 网络向导（网口配置、磁盘阵列、S.M.A.R.T.） | 编译 |
| OpenClash（含 Meta 内核 1.19.35） | 编译 |
| 网络加速（WED 无线硬件加速，实验性） | 不编译 |
| Tailscale、ZeroTier、WireGuard、AdGuard Home、Samba、HTTPS DNS 代理 | 不编译 |

OpenClash、ZeroTier 和 HTTPS DNS 代理开机默认不启用，需要自己配置后打开。OpenClash、AdGuard Home 和 HTTPS DNS 代理都会接管 DNS，建议一次只启用一个。WED 即使编译进去也默认关闭，说明见 [docs/wed.md](docs/wed.md)。

## 编译

**GitHub Actions**：把仓库放到自己的账号下，打开 Actions → “编译 TR3600 固件” → Run workflow，勾选功能后运行。完成后在该次运行的 Artifacts 下载，`*-squashfs-sysupgrade.bin` 就是固件。

**本地**（Linux x86_64，约需 45 GB 空间；除 OpenWrt 常规编译依赖外，还要安装 `clang` 和 `llvm`）：

```sh
python3 scripts/select_features.py                     # 默认组合
python3 scripts/select_features.py --only openclash samba  # 或只选这些
python3 scripts/prepare.py                             # 拉取源码并生成配置，不编译
make -C immortalwrt -j"$(nproc)"
python3 scripts/verify.py                              # 校验固件并整理到 dist/
```

自行编译的固件内核校验值与官方软件源不同，因此不能在线安装 `kmod-*` 内核模块；需要的驱动请加进 `config.seed` 重新编译。

## 目录

| 路径 | 内容 |
| --- | --- |
| `sources.json` | 基座、feeds 和外部插件的固定提交 |
| `config.seed`、`features.json` | 固件配置、可选功能清单 |
| `patches/` | TR3600 设备支持；`patches/luci/` 让 OpenClash 能保存配置页、内核没运行时不显示浏览器里留下的旧线路名；`patches/nas_luci/` 隐藏网络向导自带的首页，旧地址转到本固件的首页，并让网口配置页能把 USB 网卡和网线口一起用作 WAN（页面脚本由 `scripts/ports_page.py` 修改）；`patches/nas_packages/`、`patches/packages/` 让网络向导后台、usbmuxd 和 smartd 用到时才运行；`patches/wed/` 仅在选择“网络加速”时使用 |
| `files/` | 首次启动设置 |
| `package/` | 首页、风扇、USB、WED 页面和 Meta 内核；`luci-theme-fuckme` 是默认主题，由 [Argon](https://github.com/jerrykuku/luci-theme-argon) 3.2.0 改成（Apache-2.0），文件和设置都用自己的名字，更新或安装 Argon 不会覆盖它。`css/base.css`、`css/admin.css` 来自 Argon，我们的样式写在 `css/fuckme.css`，外观参照 [MaoFan 主题](https://github.com/huladabang/luci-theme-maofan)。主色和登录页样式可在“系统 → fuckme 主题设置”里改。若在“备份与更新”里恢复第六版或更早的备份后界面变成 Bootstrap，运行 `uci set luci.themes.fuckme=/luci-static/fuckme; uci set luci.main.mediaurlbase=/luci-static/fuckme; uci commit luci` |
| `tests/` | 单元测试：`python3 -m unittest discover -s tests`（首页后端的测试需要 `ucode`，可用环境变量 `UCODE` 指定，没有则跳过）；断网切换模拟（Linux，需 root）：`sudo sh tests/failover.sh`；USB 网卡与网口配置页（在固件根文件系统的一次性容器里运行）：`tests/usb_wan.sh` |

升级基座时，修改 `sources.json` 里的提交和 `revision`，再运行 `prepare.py`；补丁冲突或配置丢失时它会直接报错。
