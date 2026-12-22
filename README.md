# Cudy TR3600 与 TR3000 固件（基于 ImmortalWrt）

同一套源码支持两个机型，各有一个编译工作流，只编译自己需要的那个。TR3600 官方仓库还没有支持，本仓库补齐了硬件适配；TR3000 直接使用 ImmortalWrt 自带的硬件支持。两者共用首页、USB 上网、主题和可选插件。

**想要自己的固件，不用准备编译电脑**：fork 本仓库，在 Actions 里勾选插件，编译完直接下载。步骤见[用 GitHub Actions 编译](#用-github-actions-编译)。

| 项目 | TR3600 | TR3000 |
| --- | --- | --- |
| 适用版本 | 仅 **v1**（R126） | 仅 **v1 的 256 MB 版**（R103），128 MB 版不要刷 |
| 处理器与 Wi‑Fi | MT7987B，MT7990 Wi‑Fi 7 | MT7981B，Wi‑Fi 6 |
| 网口 | 2.5G WAN，2.5G LAN | 2.5G WAN，1G LAN |
| 风扇控制 | 有 | 没有 |
| 默认 Wi‑Fi 名称 | `cudy-tr3600` | `cudy-tr3000` |
| 编译工作流 | `build cudy-tr3600` | `build cudy-tr3000` |

两个机型都使用 ImmortalWrt master `78eb1c4`、内核 6.18.67。管理地址是 `192.168.10.1`，没有初始密码；默认 Wi‑Fi 的 2.4G 和 5G 同名，**没有密码**。

**两个机型的固件不能混刷**，文件名里写有机型。

**两个机型都已经过真机测试**：固件分别刷入 TR3600 v1 和 TR3000 v1（256 MB 版），连续运行一晚，非常稳定。USB 上网卡和有线断网自动切换在两台上都实测通过。

- **TR3600**：还逐项验证过启动、2.5G 网口、2.4G 和 5G Wi‑Fi、首页、风扇控制、中兴 F40 和 F50 Pro 上网，以及 OpenClash 的启动和保存配置。可选的网络加速（WED）还没有上过真机。
- **TR3000**：还逐项检查过刷入和启动、1G 网口、2.4G 和 5G Wi‑Fi、温度读取、首页和各插件页面。

## 做了哪些适配

下表前三项只用于 TR3600，其余两个机型共用。

| 部分 | 内容 |
| --- | --- |
| 设备支持 | 设备树、闪存分区、两个 2.5G 网口、指示灯、按键、USB 3.0 和固件打包，依据 OpenWrt 的[待合并提交](https://github.com/openwrt/openwrt/pull/25860)改进 |
| 有线网口 | 加入针对本机测出的节能以太网（EEE）问题的处理，见 [openwrt#25996](https://github.com/openwrt/openwrt/issues/25996) |
| WAN 网口 | 修复偶尔显示已连接却收不到数据、拿不到地址的问题：两个机型共用的 RTL8221B 芯片复位后，工作模式偶尔会变回默认值。现在按 Cudy 原厂固件的做法关闭芯片与处理器之间的带内协商，两种模式下都能收发 |
| 风扇 | 内核内置 5 档温控，另有可调曲线的控制程序和设置页面 |
| Wi‑Fi | 修复首次启动后 Wi‑Fi 不开启；修复每次扫描 2.4G 时内核报错；2.4G 和 5G 默认同名 |
| USB 上网 | 支持中兴 F40、F50 Pro 等上网卡、手机共享和 USB 网卡，有线断网时自动切换 |
| OpenClash | 修复配置页保存、应用时的报错；自带的 zashboard 和 metacubexd 面板换成两者官方的最新发布版（OpenClash 内置的版本落后约一年）。其余功能和界面与官方发布版相同 |
| 网络向导 | 网口配置页可以把 USB 网卡和网线口一起用作 WAN |
| 界面 | 自有的首页和 fuckme 主题，不安装 Argon |

## 性能与资源占用

**默认启用：**

- **有线转发**：硬件流量分载和全锥形 NAT，沿用 ImmortalWrt 的默认设置；`bridger` 加速局域网内的桥接转发。
- **加解密**：编入 SafeXcel 硬件加密驱动。
- **后台服务按需运行**：网络向导后台、iPhone 共享（usbmuxd）和硬盘健康监测（smartd）平时不运行，用到时才启动。
- **断网检测开销小**：只有网线和上网卡都接通时才运行，平时只有一个常驻的 ping，每 5 秒问一次。
- **页面不卡在 Wi‑Fi 温度上**：读取无线芯片温度改为后台进行，页面不再等待固件回应。
- **减少闪存写入**：首页的流量、负载等历史曲线只存在内存里，重启后清空。

**可选，默认不编译：**

- **网络加速（WED）**：把 Wi‑Fi 与有线之间的转发交给硬件。TR3600 上的支持是为 MT7987 移植的，属于实验功能，编入后也要在“网络”菜单里手动开启，说明见 [docs/wed.md](docs/wed.md)。TR3000 使用 ImmortalWrt 自带的 WED 支持，不打这个移植补丁；ImmortalWrt 默认就开启它，不勾选本项也一样，勾选后只是多一个可以关闭它的页面。

以上改动没有做过系统的前后对比测速，所以这里不给提升数字。

## 支持哪些插件

每一项都能在编译时单独勾选，没勾选的不会进固件。

| 插件 | 用途 | 参数名 | 默认编译 |
| --- | --- | --- | --- |
| OpenClash 0.48.002 | 代理，自带 Meta 内核 1.19.35，面板 zashboard v3.30.0、metacubexd v1.281.0 | `openclash` | 否 |
| Tailscale | 异地组网 | `tailscale` | 否 |
| ZeroTier | 异地组网 | `zerotier` | 否 |
| WireGuard | VPN | `wireguard` | 否 |
| AdGuard Home | 去广告 | `adguardhome` | 否 |
| HTTPS DNS 代理 | 加密 DNS | `https_dns_proxy` | 否 |
| 动态域名（DDNS） | 用域名从外网访问家里，支持 Cloudflare、阿里云、腾讯云 DNSPod 等 | `ddns` | 否 |
| iStore | 应用商店 | `istore` | **是** |
| 网络向导 | 网口配置、磁盘阵列、硬盘健康监测 | `quickstart` | 否 |
| Run 安装器 | 安装 `.run` 软件包 | `run_installer` | **是** |
| USB 上网 | 上网卡、手机共享、USB 网卡，断网自动切换 | `usb_modem` | **是** |
| 磁盘管理 | 分区、格式化、挂载 | `diskman` | **是** |
| 文件管理器 | 在网页里管理文件 | `filemanager` | **是** |
| 网页终端 | 在网页里使用命令行 | `ttyd` | **是** |
| Samba | 局域网文件共享 | `samba` | 否 |
| Mesh 组网 | 主路由搜索并添加子路由，见[组 Mesh](#组-mesh可选) | `mesh` | 否 |
| 网络加速（WED） | 无线硬件加速，实验性 | `acceleration` | 否 |

- 网络向导离不开 iStore，勾选它会自动带上 iStore。
- OpenClash、ZeroTier 和 HTTPS DNS 代理开机默认不启用，配置好后自己打开。
- OpenClash、AdGuard Home 和 HTTPS DNS 代理都会接管 DNS，建议一次只启用一个。
- 首页“网络连接”里的“动态域名”一行，显示第一个已启用的动态域名：先看本固件的动态域名（DDNS），再看从 iStore 安装的 DDNS-Go 和 AliDDNS。都没有启用时，这一行不显示。
- 首页、风扇控制（仅 TR3600）、fuckme 主题、防火墙、软件包管理和 ext4、exFAT、FAT、NTFS 硬盘支持固定编入，不用勾选。

## 用 GitHub Actions 编译

只需要一个 GitHub 账号。公开仓库使用 GitHub 提供的标准机器是免费的；fork 出来的仓库默认也是公开的。

### 1. Fork 仓库

点本页右上角的 **Fork**，再点 **Create fork**，复制到自己的账号下。后面的步骤都在自己的仓库里操作。

### 2. 启用 Actions

打开自己仓库的 **Actions** 页面。第一次会提示工作流没有启用，点绿色按钮 **I understand my workflows, go ahead and enable them**。

### 3. 选择机型和插件并开始编译

1. 左侧点自己机型的工作流：`build cudy-tr3600` 或 `build cudy-tr3000`。两者互不影响，不会多编译另一个机型。
2. 点右侧的 **Run workflow**，在弹出的清单里勾选想要的插件。
3. “编译通过后发布到 Releases”默认勾选，编译好的固件会公开发布在自己仓库的 Releases 里；不想发布就取消勾选。
4. 点绿色的 **Run workflow** 开始。页面没变化时刷新一下。

完整编译需要较长时间，工作流的上限接近 6 小时，可以关掉网页等它跑完。

### 4. 下载固件

等这次运行变成绿色对勾，到自己仓库的 **Releases** 下载。没有勾选发布时，点开这次运行，在页面底部的 **Artifacts** 下载 `机型-firmware-编号` 并解压。里面的文件：

| 文件 | 用途 |
| --- | --- |
| `*-squashfs-sysupgrade.bin` | **刷机用的固件** |
| `SHA256SUMS` | 校验值 |
| `features.txt` | 本次编译的机型和插件清单 |

Releases 里的固件一直保留，不用登录就能下载；Artifacts 只保留 30 天，需要登录 GitHub。

### 编译失败怎么办

- 点开失败的运行，看红叉那一步最后几十行日志。多数是下载源码时网络中断，点 **Re-run jobs** 重试即可。
- 失败时可能留下名称以 `UNVERIFIED` 开头的文件。它们没有通过校验，只用来排查，**不要刷机**。

### 以后更新

在自己仓库的首页点 **Sync fork → Update branch** 同步本仓库的改动，再重新编译一次。

### 用命令行启动

装好 [GitHub CLI](https://cli.github.com/) 后，可以在自己仓库的目录里运行：

```sh
gh workflow run build.yml -f openclash=true -f quickstart=true         # TR3600
gh workflow run build-tr3000.yml -f openclash=true -f quickstart=true  # TR3000
gh run watch
gh run download
```

两条编译命令按机型选一条。不想发布到 Releases 时，给它加上 `-f release=false`。

## 刷入固件

刷机有风险。先确认型号和固件文件名一致：**TR3600 v1** 对应 `cudy_tr3600-v1`，**TR3000 v1 256 MB 版** 对应 `cudy_tr3000-256mb-v1`。备份设置，并准备好恢复手段。升级页面提示固件与设备不匹配时，**不要强制刷入**。

路由器已经在运行 ImmortalWrt 时：

1. 核对固件的 SHA256 与 `SHA256SUMS` 里的一致。
2. 打开“系统 → 备份与更新”，在“刷写新的固件”里上传 `*-squashfs-sysupgrade.bin`。
3. 从本固件升级可以保留设置；从别的固件换过来时，请取消“保留配置”。
4. 等路由器重启，期间不要断电。

本文不包含从 Cudy 原厂固件刷入的步骤。

### 第一次登录后

1. 用网线连接 LAN 口，打开 `http://192.168.10.1`，直接点登录。
2. 在“系统 → 管理权”设置密码。
3. 在“网络 → 无线”给两个频段设置相同的密码。加密方式建议选 WPA2-PSK/WPA3-SAE Compatibility Mode：旧设备看到的是普通 WPA2，支持的新设备使用 WPA3。

两台路由器互相连接时，它们的管理地址相同会冲突，先把其中一台改成别的地址，例如 `192.168.11.1`。组 Mesh 时不用改，按下面的步骤做。

### 组 Mesh（可选）

用一台主路由带一台或多台子路由，扩大 Wi‑Fi 覆盖，所有设置在主路由上做。TR3600 和 TR3000 都能当主路由或子路由，两台都要刷编入了 `mesh` 的本固件，和其他固件或品牌不互通。**Mesh 是新功能，还没有在真机上测试过，本文关于它的说明都是按代码和设计写的。**

1. **准备主路由**：设置管理密码；工作在路由模式并给设备分配地址（旁路由模式或关闭了 DHCP 时不能组网）；2.4G 和 5G Wi‑Fi 都开启，加密用 WPA2/WPA3 个人版（不支持企业认证）。
2. **准备子路由**：不保留配置刷入本固件，或恢复出厂设置。之后**不要登录它，也不要设密码**，通电约 2 分钟后就能被搜到。保留配置升级上来的路由器要先恢复出厂。先不要插网线连接两台路由器。
3. **添加**：在主路由打开“网络 → Mesh 组网”，点“搜索附近的路由器”，再点“添加”。约需 2–5 分钟，期间主路由的 Wi‑Fi 会断开几秒。配对必须走无线，两台先放近一些。
4. **插网线（可选）**：添加完成后，才能用网线把子路由接到主路由的 **LAN 口**（不要接主路由的 WAN 口）。有线优先，拔掉网线后回到无线。

注意：

- 没设密码的全新路由器，附近任何人都可以把它加走。只用 SSH、从没设过密码和 SSH 密钥的路由器也算全新，请设置密码。
- 还没有登录过、也没设密码的新路由器，约每 10–15 秒在 5G 上扫描一次，查看有没有主路由邀请它，这时 5G 可能短暂卡顿。登录管理页后就不再扫描。
- 配对的约 2 分钟里用的是 WPS 按钮配对，有它通常的风险，请在可信的环境里进行。

## 功能说明

- **风扇**（仅 TR3600）：按“温度—转速”曲线无级调速，可拖动、增删 2–8 个点，内置安静、均衡、强力、全速四种预设，默认均衡。曲线缺失或无效（例如配置文件被清空）时全速运行。“自动测试”会测出最低可转输出和转速范围（约 1–2 分钟，超过 80 °C 自动中止）；测不到转速时可手动试转并记录。达到 90 °C 强制全速；控制程序异常时，内核在 95 °C 强制全速。在一台零售机（R126）上，测速脚 GPIO5 在半速和全速时都没有脉冲，读不到转速；该机的原厂固件也没有启用测速。
- **USB 上网**：已用中兴 F40 和 F50 Pro 实测，RNDIS、NCM、ECM 三种模式的驱动都已编入，插入后自动成为第二个 WAN，有线 WAN 优先；没插过时不会有多余的接口。编入网络向导时，在“网络向导 → 网口配置”的 WAN 行可以同时勾选网线口和 USB 网卡，取消勾选即停用，重新插入也保持停用。也支持手机 USB 共享和 Realtek USB 网卡；U 盘、硬盘等其他 USB 设备不受影响。
- **断网自动切换**：网线和上网卡同时接着时，有线上游断网（网线没掉、但上不了网）通常 20 秒内自动改用 USB，有线稳定恢复约半分钟后切回（10 分钟内反复断网时，每次要等更久，最长约 5 分钟）；拔掉网线或上网卡时立即走剩下的那条。切换时已有连接会断开重连。上级路由器重启时，要等它真正连上外网才切回有线；使用上网卡期间，路由器自身不再向有线口查询域名，以免断网的上级路由器返回假地址。默认开启，可在“系统 → USB 管理”关闭。探测大陆和境外共 5 个地址，任意一个连通就不算断网。只有网线和上网卡都拿到地址时检测程序才会启动，少一条就退出，U 盘、硬盘、未开启网络共享的手机和 USB 无线网卡都不会触发。平时只有一个常驻的 ping 每 5 秒经有线口问一次，没有回音才全面复核；USB 待命时不发探测流量。系统自带的切换只看网线和地址是否还在，发现不了上游断网。如果在 OpenClash 里绑定了有线网卡（“绑定网络接口”），代理流量不会跟着切换，请保持默认。
- **省电**：编入网络向导时，它的后台在打开页面时才启动，闲置约 10–20 分钟后退出（旁路由模式或设置了设备分组、配额、访问规则时保持运行）。上级路由与本机 LAN 网段重叠时，它仍会自动改 LAN 地址（通常变为 192.168.100.1，之后用新地址登录），但不再支持“外网不通时从 LAN 口自动获取地址”。iPhone 共享和硬盘健康监测接上对应设备才运行。
- **Mesh 组网**（可选，步骤见[组 Mesh](#组-mesh可选)）：子路由只做扩展的接入点，地址由主路由分配，默认用 5G 无线回程。
  - **会同步**：主路由主 Wi‑Fi 的名称、密码、加密方式、国家代码和管理密码，在线的子路由约 1 分钟内跟着改，离线的上线后补上。主路由关掉 2.4G 时，子路由的 2.4G 仍开着；关掉 5G 时暂停同步。
  - **不同步**：访客网络和其他额外的 Wi‑Fi、信道和频宽。请不要在子路由上改设置。
  - **移除与忘记**：移除、退出组网或按复位键之前，**先拔掉子路由与主路由之间的网线**，重新添加完成前不要插回。恢复出厂后它会改用默认地址，插着网线时可能与主路由的地址冲突，使整个网络时断时续。拔线后它一直离线的，用“忘记”再按复位键。子路由在线时用“移除”，它会恢复出厂；离线时只能“忘记”，只从列表删除，那台路由器仍按原设置运行，直到按它的复位键。
  - **5G 回程断开时**：主路由关掉 5G，无线连接的子路由就会离线。子路由连不上主路由的 5G 时，它自己的 5G 也会停，只剩 2.4G 和有线。插着网线时，约 2 分钟后子路由会停用无线回程，用自己的信道开启 5G；拔掉网线后重新去连主路由的 5G。如果中间隔着交换机，子路由可能看不出网线断了，约 10 分钟后才改回无线。这样的子路由用网线直连主路由时，主路由重启也可能让它的 5G 停几分钟。网线时好时坏时，会逐渐等更久才开启，最长约 32 分钟。
  - **需要处理的情况**：主路由改用子路由原来的国家代码不允许的国家或信道后，只靠无线的子路由会一直离线，用网线接到主路由或恢复出厂。主路由被不保留配置重刷后，子路由要按复位键恢复出厂再重新添加。主路由要改刷没有编入 `mesh` 的固件时，先移除所有子路由，否则它们会继续按原设置运行，不再同步，主路由上也没有页面可以移除，只能在子路由自己的 Mesh 页面退出组网，或按复位键。
  - **雷达检测信道（DFS）**：只在有雷达检测信道的国家代码下出现（本固件里 CN 和 US 没有）。子路由开机后自己的 5G 会晚约 60 秒；遇到雷达时 5G 可能暂时降为 80 MHz，可在 Mesh 页面点“恢复 160 MHz”（5G 会停约 60 秒；刚检测到雷达的约 30 分钟内不能恢复）。
- **主题**：主色和登录页样式在“系统 → fuckme 主题设置”里改，更新或安装 Argon 不会覆盖它。恢复较早版本的备份后，如果界面变成 Bootstrap，运行 `uci set luci.themes.fuckme=/luci-static/fuckme; uci set luci.main.mediaurlbase=/luci-static/fuckme; uci commit luci`。
- **软件源**：使用 ImmortalWrt 官方源；编入 iStore 时，应用商店另用它自己的源。自行编译的内核校验值与官方源不同，不能在线安装 `kmod-*` 内核模块，需要的驱动请加进 `config.seed` 重新编译。

## 在自己电脑上编译

需要 Linux x86_64 和约 35 GB 空间。除 OpenWrt 常规编译依赖外，还要安装 `clang` 和 `llvm`，完整列表见 `.github/workflows/build.yml`。

```sh
python3 scripts/select_features.py                         # 默认组合，机型不变（初始为 TR3600）
python3 scripts/select_features.py --board tr3000          # 改为编译 TR3000
python3 scripts/select_features.py --only openclash samba  # 或只选这些
python3 scripts/prepare.py                                 # 拉取源码并生成配置，不编译
make -C immortalwrt -j"$(nproc)"
python3 scripts/verify.py                                  # 校验固件并整理到 dist/
```

## 修改本仓库

| 路径 | 内容 |
| --- | --- |
| `.github/workflows/` | `build.yml` 编译 TR3600，也包含全部编译步骤；`build-tr3000.yml` 是 TR3000 的入口，调用前者 |
| `sources.json` | 基座、软件源和外部插件的固定提交 |
| `config.seed`、`features.json`、`boards.json` | 固件配置、可选插件清单、支持的机型 |
| `patches/` | 设备支持和上面列出的修复；`patches/wed/` 仅在为 TR3600 选择“网络加速”时使用 |
| `files/` | 首次启动设置 |
| `package/` | 首页、风扇、USB、WED、Mesh 页面，Meta 内核和主题；名称里的 `tr3600` 是历史原因，两个机型共用 |
| `scripts/` | 选择插件、准备源码、检查隐私、校验固件 |
| `tests/` | 单元测试：`python3 -m unittest discover -s tests`；断网切换模拟（Linux）：`sudo sh tests/failover.sh` |

**添加清单以外的软件**：在 `features.json` 里照样添一项，把同样的选项写进 `.github/workflows/` 的两个工作流，再运行 `python3 scripts/select_features.py`；软件不在已有的软件源里时，还要在 `sources.json` 的 `extra_feeds` 里加上它的仓库，并在 `config.seed` 里仿照现有几行写上 `# CONFIG_FEED_名称 is not set`。`python3 -m unittest discover -s tests` 会检查几处是否一致。

**添加机型**：ImmortalWrt 已经支持的 MediaTek Filogic 机型，在 `boards.json` 里添一项，仿照 `build-tr3000.yml` 加一个工作流并登记到 `tests/test_features.py`，再运行 `python3 scripts/select_features.py`；默认名称在 `files/etc/board.d/99-tr3600-names`，首页的温度和网口名称要按硬件核对。

**升级基座**：修改 `sources.json` 里的提交和 `revision`，再运行 `prepare.py`；补丁冲突或配置丢失时它会直接报错。OpenClash 的两个面板在 `sources.json` 的 `dashboards` 里，换版本时连同下载地址和 SHA256 一起改；校验值不符或发布包缺文件时 `prepare.py` 会停下。

**提交前检查**：运行 `python3 scripts/audit_source.py`，它会拦下误写进源码的令牌、邮箱、订阅链接和个人路径。

## 致谢

- [ImmortalWrt](https://github.com/immortalwrt/immortalwrt) 与 [OpenWrt](https://github.com/openwrt/openwrt)
- [OpenClash](https://github.com/vernesong/OpenClash)、[mihomo](https://github.com/MetaCubeX/mihomo)、[iStore 与网络向导](https://github.com/linkease)、[Run 安装器](https://github.com/wukongdaily/luci-app-run)
- fuckme 主题由 [Argon](https://github.com/jerrykuku/luci-theme-argon) 3.2.0 改成（Apache-2.0），外观参照 [MaoFan 主题](https://github.com/huladabang/luci-theme-maofan)
