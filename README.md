# Cudy TR3600 v1 固件（基于 ImmortalWrt master）

为 Cudy TR3600 v1（R126，MT7987B + MT7990 Wi‑Fi，512 MB 内存）编译 ImmortalWrt。官方仓库还没有这个机型；本仓库只保存设备适配、少量自有插件和编译配置，源码在编译时按固定提交拉取。

- 基座：ImmortalWrt master `78eb1c4`，内核 6.18.67
- 默认管理地址：`192.168.10.1`，没有密码，首次登录后请立即设置
- 默认主机名：`cudy-tr3600`；默认 Wi‑Fi 名称也是 `cudy-tr3600`，2.4G 和 5G 同名、默认不加密（首次登录后请在“网络 → 无线”为两个频段设置相同的密码，加密方式建议选 WPA2-PSK/WPA3-SAE Compatibility Mode：旧设备看到的是普通 WPA2，支持的新设备使用 WPA3）；软件源：ImmortalWrt 官方源；编入 iStore 时，应用商店另用它自己的源
- 已在一台 TR3600 v1 上验证启动、2.4G 与 5G Wi‑Fi、首页和风扇控制；USB 上网与断网自动切换只在模拟环境里测过。刷机前请确认型号为 TR3600 v1，并准备好恢复手段

## 固件自带

| 菜单 | 功能 |
| --- | --- |
| 首页 | 网络拓扑、各接口接通速率、每台设备的网速、带宽、负载和连接数曲线（实时与 24 小时，记录只存在内存里，重启后清空）、路由器状态 |
| 状态 | 概览（含 CPU 和 Wi‑Fi 温度） |
| 系统 | 软件包、fuckme 主题设置、散热风扇控制 |
| 网络 | 接口、无线、路由、DHCP、DNS、诊断、防火墙（硬件流量分载和全锥形 NAT 按 ImmortalWrt 默认开启） |

- **风扇**：按“温度—转速”曲线无级调速，可拖动、增删 2–8 个点，内置安静、均衡、强力、全速四种预设，默认均衡。曲线缺失或无效（例如配置文件被清空）时全速运行。“自动测试”会测出最低可转输出和转速范围（约 1–2 分钟，超过 80 °C 自动中止）；测不到转速时可手动试转并记录。达到 90 °C 强制全速；控制程序异常时，内核在 95 °C 强制全速。在一台零售机（R126）上，测速脚 GPIO5 在半速和全速时都没有脉冲，读不到转速；该机的原厂固件也没有启用测速。
- **USB 上网**：按中兴 F40、F50 Pro 的 RNDIS / NCM / ECM 模式准备了驱动，插入后自动成为第二个 WAN，有线 WAN 优先；没插过时不会有多余的接口。编入网络向导时，在“网络向导 → 网口配置”的 WAN 行可以同时勾选网线口和 USB 网卡，取消勾选即停用，重新插入也保持停用。也支持手机 USB 共享和 Realtek USB 网卡；U 盘、硬盘等其他 USB 设备不受影响。
- **断网自动切换**：网线和上网卡同时接着时，有线上游断网（网线没掉、但上不了网）通常 20 秒内自动改用 USB，有线稳定恢复约半分钟后切回（10 分钟内反复断网时，每次要等更久，最长约 5 分钟）；拔掉网线或上网卡时立即走剩下的那条。切换时已有连接会断开重连。上级路由器重启时，要等它真正连上外网才切回有线；使用上网卡期间，路由器自身不再向有线口查询域名，以免断网的上级路由器返回假地址。默认开启，可在“系统 → USB 管理”关闭。探测大陆和境外共 5 个地址，任意一个连通就不算断网。只有网线和上网卡都拿到地址时检测程序才会启动，少一条就退出，U 盘、硬盘、未开启网络共享的手机和 USB 无线网卡都不会触发。平时只有一个常驻的 ping 每 5 秒经有线口问一次，没有回音才全面复核；USB 待命时不发探测流量。系统自带的切换只看网线和地址是否还在，发现不了上游断网。如果在 OpenClash 里绑定了有线网卡（“绑定网络接口”），代理流量不会跟着切换，请保持默认。
- **省电**：编入网络向导时，它的后台在打开页面时才启动，闲置约 10–20 分钟后退出（旁路由模式或设置了设备分组、配额、访问规则时保持运行）。上级路由与本机 LAN 网段重叠时，它仍会自动改 LAN 地址（通常变为 192.168.100.1，之后用新地址登录），但不再支持“外网不通时从 LAN 口自动获取地址”。iPhone 共享和硬盘健康监测接上对应设备才运行。
- **硬盘**：支持 ext4、exFAT、FAT、NTFS，插入后自动挂载。

## 可选功能

下面每一项都能在编译时单独勾选，没勾选的不会进固件。界面固定使用本仓库自己的 fuckme 主题，不安装 Argon。

| 功能 | 参数名 | 默认 |
| --- | --- | --- |
| OpenClash 0.48.002（含 Meta 内核 1.19.35） | `openclash` | 不编译 |
| Tailscale 异地组网 | `tailscale` | 不编译 |
| ZeroTier 异地组网 | `zerotier` | 不编译 |
| WireGuard VPN | `wireguard` | 不编译 |
| AdGuard Home 去广告 | `adguardhome` | 不编译 |
| HTTPS DNS 代理 | `https_dns_proxy` | 不编译 |
| iStore 应用商店 | `istore` | 编译 |
| 网络向导（网口配置、磁盘阵列、S.M.A.R.T.） | `quickstart` | 不编译 |
| Run 安装器 | `run_installer` | 编译 |
| USB 上网与断网自动切换 | `usb_modem` | 编译 |
| 磁盘管理 | `diskman` | 编译 |
| 文件管理器 | `filemanager` | 编译 |
| 网页终端 | `ttyd` | 编译 |
| Samba 文件共享 | `samba` | 不编译 |
| 网络加速（WED 无线硬件加速，实验性） | `acceleration` | 不编译 |

网络向导离不开 iStore，勾选它时会自动带上 iStore。上面“USB 上网”“断网自动切换”和网口配置页里的 USB 网卡需要勾选 `usb_modem`。

OpenClash、ZeroTier 和 HTTPS DNS 代理开机默认不启用，需要自己配置后打开。OpenClash、AdGuard Home 和 HTTPS DNS 代理都会接管 DNS，建议一次只启用一个。WED 即使编译进去也默认关闭，说明见 [docs/wed.md](docs/wed.md)。

## 编译

### GitHub Actions（不用自己准备电脑）

1. 点仓库右上角的 **Fork**，复制到自己的账号下。
2. 打开自己仓库的 **Actions** 页面。第一次会提示工作流已停用，点绿色按钮启用。
3. 左侧选“编译 TR3600 固件”，点 **Run workflow**，勾选想要的功能，再点绿色的 **Run workflow**。
4. 等它跑完（全新编译耗时较长，工作流上限接近 6 小时），打开这次运行，在页面底部的 **Artifacts** 下载 `tr3600-firmware-编号`。解压后 `*-squashfs-sysupgrade.bin` 就是固件，`SHA256SUMS` 是校验值，`features.txt` 是本次的功能清单。

勾选“编译通过后发布到 Releases”会同时在自己的仓库里生成一个预发布版本。名称以 `UNVERIFIED` 开头的文件来自没通过校验的编译，只用于排查，不要刷机。

想加清单以外的软件，在 `features.json` 里照样添一项，把同样的选项写进 `.github/workflows/build.yml`，再运行 `python3 scripts/select_features.py`；软件不在已有的软件源里时，还要在 `sources.json` 的 `extra_feeds` 里加上它的仓库，并在 `config.seed` 里仿照现有几行写上 `# CONFIG_FEED_名称 is not set`。`python3 -m unittest discover -s tests` 会检查几处是否一致。

### 本地编译

需要 Linux x86_64 和约 35 GB 空间；除 OpenWrt 常规编译依赖外，还要安装 `clang` 和 `llvm`。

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
| `.github/workflows/` | `build.yml` 手动编译固件，`check.yml` 在推送时检查源码和配置 |
| `sources.json` | 基座、feeds 和外部插件的固定提交 |
| `config.seed`、`features.json` | 固件配置、可选功能清单 |
| `patches/` | TR3600 设备支持，以及消除扫描 2.4G 无线时内核报错的驱动修复；`patches/luci/` 只修复 OpenClash 配置页保存、应用时的报错，其余与官方发布版相同；`patches/nas_luci/` 隐藏网络向导自带的首页，旧地址转到本固件的首页，并让网口配置页能把 USB 网卡和网线口一起用作 WAN（页面脚本由 `scripts/ports_page.py` 修改）；`patches/nas_packages/`、`patches/packages/` 让网络向导后台、usbmuxd 和 smartd 用到时才运行；`patches/wed/` 仅在选择“网络加速”时使用 |
| `files/` | 首次启动设置 |
| `package/` | 首页、风扇、USB、WED 页面和 Meta 内核；`luci-theme-fuckme` 是默认主题，由 [Argon](https://github.com/jerrykuku/luci-theme-argon) 3.2.0 改成（Apache-2.0），文件和设置都用自己的名字，更新或安装 Argon 不会覆盖它。`css/base.css`、`css/admin.css` 来自 Argon，我们的样式写在 `css/fuckme.css`，外观参照 [MaoFan 主题](https://github.com/huladabang/luci-theme-maofan)。主色和登录页样式可在“系统 → fuckme 主题设置”里改。若在“备份与更新”里恢复第六版或更早的备份后界面变成 Bootstrap，运行 `uci set luci.themes.fuckme=/luci-static/fuckme; uci set luci.main.mediaurlbase=/luci-static/fuckme; uci commit luci` |
| `tests/` | 单元测试：`python3 -m unittest discover -s tests`（首页后端的测试需要 `ucode`，可用环境变量 `UCODE` 指定，没有则跳过）；断网切换模拟（Linux，需 root）：`sudo sh tests/failover.sh` |

升级基座时，修改 `sources.json` 里的提交和 `revision`，再运行 `prepare.py`；补丁冲突或配置丢失时它会直接报错。
