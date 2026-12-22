# Mesh 可行性记录（源码研究版）

两台路由器当时没有连接，本文**没有任何真机结果**，全部来自固件实际使用的源码：ImmortalWrt r44452-78eb1c4aeb2、内核 6.18.67、hostapd 2026.12.03、mt76 2026.12.09、netifd 2026.12.12、ustp 2026.10.28、iw 6.17、dropbear 2026.95、rpcd 2026.10.28。

标记：**[源码]** 源码可以证明；**[很可能]** 源码支持，但取决于运行时行为；**[需真机]** 源码不能证明。文件名后的数字是行号，路径相对各自的源码包。

## 计划里不成立的假设

| # | 计划的假设 | 实际情况 | 改成 | 任务 |
| --- | --- | --- | --- | --- |
| 1 | `iw dev X scan` 会打印厂商标记 | 镜像里是精简版 `iw`，从不打印，加 `-u` 也不行 | 用 ucode 的 `nl80211` 模块写一个小扫描程序；或改装 `iw-full` 并用 `scan -u` | 3、5、6 |
| 2 | 给无线回程口设路径成本 1000（ustp 方法、`bridge link` 或 hotplug） | ustpd 没有这个接口，也不看内核里的成本；它按网口速率自己算：1G 为 20000，无线为 2000000 | 不设，删掉 `MESH_WIRELESS_COST`、hotplug 脚本和 `test_backhaul_port_costs_more` | 5 |
| 3 | WPS 成功后回程自动连上 | 客户端只发出 ubus 事件 `wps_credentials`，不写 UCI，也不连接 | 先监听事件再启动 WPS，收到后自己写 `mesh_bh_sta` | 5 |
| 4 | 回程两端只要 `multi_ap 1` | AP 端没有 `wds 1` 就不建 4 地址接口；客户端没有 `wds 1` 时，进桥失败后不再重试 | `mesh_bh` 设 `wds 1` + `multi_ap 1`；`mesh_bh_sta` 拿到凭据后也设这两项 | 5、6 |
| 5 | 会话的 `values.token` | `session list` 里是 `data.token`（`session get` 才是 `values`），而且输出是多个 JSON 对象，不是数组 | `ubus call session list \| jsonfilter -a -e '@[*].data.token'` | 4 |
| 6 | 160 MHz 必含 DFS | 本固件的 wireless-regdb 补丁去掉了 CN、US 的 DFS；DE 等国家仍有 | 没有 `Radar detection` 的信道一律当可用；CN、US 下 Task 8 不会触发 | 8 |
| 7 | CAC 期间可直接 `switch_chan` 到 36 | 雷达后重启的 AP 还没发信标，内核返回 `ENOTCONN` | 带上 `"force":true`，失败时 hostapd 会在新信道重启 | 8 |
| 8 | 两台都开 `background_radar` 就有零等待 DFS | MT7981（TR3000）驱动固定返回不支持；MT7990（TR3600）看 EEPROM，5G 为 3 收或 3 发时不支持 | mesh 不设这个选项：硬件支持时反而可能让 5G 起不来（见第 6 节）；主路由上用户自己设的值不动 | 5、6、8 |
| 9 | 子路由的 5G AP 只在 CAC 期间晚起 | 回程客户端没连上时，同射频的 AP 全部停止，WPS 期间也一样 | 配对时不能指望子路由的 5G 还在广播；断回程时只剩 2.4G 和有线。只有网线能到主路由时，暂时停用客户端，见第 6 节 | 5、10、12 |
| 10 | `dbclient -y` 总能连上 | `-y` 只接受没见过的主机；同一 IP 换了主机密钥会直接退出，恢复出厂的子路由正是这样 | 配对前从 `known_hosts` 删掉该 IP 的行 | 6 |
| 11 | 删除 `vendor_elements` 用空值即可 | ubus 方法传空串时只改内存，不更新信标 | 随后调用 `update_beacon` | 4、6 |
| 12 | 停用的服务名 `AdGuardHome` | 软件源的脚本叫 `adguardhome`；LuCI 社区版 Tailscale 另有 `tailscale-settings` | 用小写名并加上后者 | 5 |
| 13 | 夹具里可放示例 MAC | `scripts/audit_source.py` 拒绝除全零外的任何 MAC | 夹具用 `@MAC1@` 占位，测试时替换；测试代码也要在运行时拼 MAC | 3 起 |

另外：ustp 已是镜像默认包并常驻，撤销组网时**不要**停用它；usteer 的源码包不在离线缓存里，它的行为未核对。

## 1. 厂商标记

- **[源码]** UCI 是每个 `wifi-iface` 的 `vendor_elements`，十六进制原样写进 hostapd 配置，同时用于信标和探测响应（`ap.uc:188-197`，`ap_drv_ops.c:222`）。脚本不检查格式，写错会让该射频起不来。
- **[源码]** 不必重载 Wi‑Fi（`src/ap/ubus.c:1585-1640`）：

  ```sh
  ubus call hostapd.<接口> set_vendor_elements '{"vendor_elements":"dd120254526d313b66726573683b747233303030"}'
  # 清除
  ubus call hostapd.<接口> set_vendor_elements '{"vendor_elements":""}'
  ubus call hostapd.<接口> update_beacon
  ```

  它替换该 BSS 的整段内容，hostapd 重载后丢失，所以由 `daemon` 定期补设。建议 Task 4 用这个办法：不动 `/etc/config/wireless`，也不断开用户。
- **[源码]** `iw scan.c:2397`：没有 `IW_FULL` 时 `print_vendor` 直接返回。`iw-full` 需要 `iw dev <接口> scan -u`（`-u` 紧跟 `scan`），格式为：

  ```
  	Vendor specific: OUI 02:54:52, data: 6d 31 3b 66 …
  ```

  `iw` 与 `iw-full` 装的是同一个文件，换用时必须取消 `iw`。
- **推荐**：镜像已有 `nl80211.so`。照 `/usr/share/ucode/iwinfo.uc` 的 `scan()`：发 `NL80211_CMD_TRIGGER_SCAN`（`scan_flags` 带 AP 位 `1<<2`），等 `NEW_SCAN_RESULTS`，再读 `NL80211_CMD_GET_SCAN`；结果里 `information_elements` 是 `{type,data}` 数组。直接输出接口总表的 `<bssid>\t<signal>\t<payload>`。
- **[很可能]** 在 AP 接口上扫描可行：基座的 mac80211 对 AP 不做限制。例外：自己正用需要雷达检测的信道，且法规不允许离开（非 ETSI）时返回 `EBUSY`；正在扫描时也不能开始 CAC。

接口名：TR3600 是一个 phy、多个 radio，接口形如 `phy0.0-ap0`、`phy0.1-ap0`；TR3000 是 `phy0-ap0`、`phy1-ap0`。一律从 `ubus call network.wireless status` 读取。

## 2. WPS Multi‑AP

**[源码]** `wpad-openssl` 编入了 WPS。镜像里没有 `wpa_cli` 和 `hostapd_cli`，都走 ubus。

| 段 | 选项 |
| --- | --- |
| `mesh_bh` | `mode ap`、`network lan`、`encryption psk2`、`key`、`hidden 1`、`multi_ap 1`、`wds 1` |
| `mesh_pair` | `mode ap`、`network lan`、`encryption psk2`、`key`、`multi_ap 2`、`wps_pushbutton 1`、`multi_ap_backhaul_ssid`、`multi_ap_backhaul_key`（8–63 位，或 64 位十六进制） |
| `mesh_bh_sta`，取得凭据前 | `mode sta`、`network lan`、`multi_ap 1`、`encryption wps`，不写 `ssid`、`key`、`wds` |
| `mesh_bh_sta`，取得凭据后 | `mode sta`、`network lan`、`multi_ap 1`、`wds 1`、`encryption psk2`、`ssid`、`key` |

```sh
# 主路由
ubus call hostapd.<mesh_pair 接口> wps_start
ubus call hostapd.<mesh_pair 接口> wps_status     # pbc_status、last_wps_result
# 子路由：监听必须先于 wps_start
ubus -S -t 130 listen wps_credentials
ubus call wpa_supplicant.<客户端接口> wps_start '{"multi_ap":true}'
```

- **[源码]** 事件内容 `{"wps_credentials":{"encryption":"psk2","ssid":"…","key":"…","ifname":"…"}}`。固件自带的处理程序只有 `/etc/rc.wps/50-wps_sta`，由实体按键触发，可参考。`wps_start` 在客户端总是返回 0，不能用来判断成功。窗口 120 秒。
- **[源码]** AP 端：`ap_sta_uses_wds`（`sta_info.c:1778`）同时要求 `multi_ap` 和 `wds_sta`，后者只由 `wds 1` 产生（`ap.uc:162-165`）。4 地址接口叫 `<接口>.staN`，由 netifd 加入网桥。
- **[源码]** 客户端：只有 `multi_ap` 时接口起初是 3 地址，内核拒绝它进桥；netifd 只在 100 ms 后重试一次（`bridge.c:1315`、`2307`），而 4 地址要关联后才打开。加 `wds 1` 则接口一开始就是 4 地址（`supplicant.uc:360-370`）。**[需真机]** 实际进桥。
- **[源码]** `scan_ssid=1` 总是写入，可以加入隐藏的 `mesh_bh`。`mesh_bh` 会拒绝不带 Multi‑AP 标记的普通客户端（`ieee802_11.c` `check_multi_ap`）。
- **[源码]** PBC 重叠只看正处于按键状态的 BSS。`wps_independent` 默认开，所以只在 `mesh_pair` 调 `wps_start` 就不会与同射频的其他 BSS 冲突。附近另一台路由器同时按了 WPS 会失败，提示重试即可。
- **[需真机]** 添加 `mesh_pair` 时同射频其他 BSS 是否断开。

## 3. 空密码 SSH

**[源码]** 可行。服务端补丁 `600-allow-blank-root-password.patch` 让空密码的 root 通过 `none` 认证，前提是 dropbear 未关闭 `PasswordAuth` 与 `RootPasswordAuth`（默认都开）。客户端先试 `none`，不需要终端，也不会询问。

```sh
export HOME=/etc/tr3600-mesh
sed -i "/^<IP，点要转义> /d" "$HOME/.ssh/known_hosts"
dbclient -y -o BatchMode=yes -i "$HOME/id_ed25519" root@<IP> '<命令>'
```

实际实现不删行，而是固定主机密钥：只在配对时用 `-y`，把得到的密钥存进该子路由的 UCI 节；以后每次连接用一个临时的 `$HOME`，其中 `known_hosts` 只有“当前 IP + 该密钥”一行。用镜像里的 dropbear 在回环接口实测：密钥相符时执行命令，不符或没有时在登录前就退出（状态 1）。

`$HOME` 目录必须先存在；`.ssh/known_hosts` 会自动创建。下发 root 密码后空密码登录即失效，之后只靠 `/etc/dropbear/authorized_keys`，所以密钥要在同一次 `apply` 里写好。

## 4. LuCI 登录会话

**[源码]** `rpcd session.c` `rpc_handle_list`：不带参数时逐个输出所有会话，每个是独立对象，字段 `ubus_rpc_session`、`timeout`、`expires`、`acls`、`data`。总有一个全零 ID 的默认会话。`token` 只由 LuCI 登录写入（`dispatcher.uc:498-510`）；直接调用 `session login` 只有 `username`；SSH 登录不产生会话。

```sh
[ -n "$(ubus call session list | jsonfilter -a -e '@[*].data.token')" ]   # 有人登录过网页
```

会话会过期且只在内存里，所以要在 `fresh` 期间持续检查。

## 5. RSTP（ustp）

```sh
uci set network.<br-lan 的 device 段>.stp=1
uci set network.<br-lan 的 device 段>.priority=4096   # 仅主路由；默认 28672
```

- **[源码]** netifd 建桥前发出 `stp_init`，内核再调用 `/sbin/bridge-stp`。ustpd 在运行就由它处理，默认 RSTP；调用失败则退回内核 STP（`br_stp_if.c:148-175`），那时普通终端要等 forward_delay（默认 8 秒）的两倍。
- **[源码]** 成本 `20000000 / 速率`（`mstp.c:98`）：2.5G 为 8000，1G 为 20000，100M 为 200000。无线口读不到速率，按 10M 计为 2000000。有线自然优先。
- **[源码]** 读端口状态：`cat /sys/class/net/<接口>/brport/state`，3 转发、4 阻塞、2 学习、1 监听、0 停用。镜像里没有 `bridge` 命令。
- **[源码]** 普通终端插线后约 3 秒被认作边缘口并放行（`Migrate_Time` 3 秒，`mstp.c:3083`）。
- **[源码]** 普通 AP 接口自动过滤 BPDU；回程的 `.staN` 和客户端接口不过滤（`wireless-device.uc:122-150`、`handle_wds_sta_links`），所以环路能被发现。
- **[源码]** 改 `stp` 或 `priority` 会重建 br‑lan，LAN 短暂中断。
- **[源码]** 两个机型的 LAN、WAN 是独立网口 `eth1`、`eth0`，不经过 DSA 交换。bridger 只加速处于转发状态的端口（`flow.c:182`）；流表补丁 708 在终端换端口时拆除旧流。**[需真机]** 硬件分载下的切换。
- **[很可能]** 拔线立即切换；链路没断但不通时约 3 秒。**[需真机]** 实际耗时与有无广播风暴。

## 6. DFS

**法规 [源码]**（`600-custom-change-txpower-and-dfs.patch` 后的 `db.txt`）：

| 国家 | 160 MHz |
| --- | --- |
| CN | 36–64，无 DFS；100–144 禁用 |
| US | 36–64 与 100 起，均无 DFS |
| DE 等 ETSI | 36–64（52–64 需 DFS）、100–128（需 DFS） |
| 未设置（00） | 没有可用的；AP 只能用 36–48，最宽 80 MHz |

固件默认不设国家，5G 默认最宽 80 MHz。降级目标 149 只在允许它的国家可用（00 不行）。

**状态 [源码]**：`ubus call hostapd.<接口> get_status` 的 `status` 为 `UNINITIALIZED`、`DISABLED`、`COUNTRY_UPDATE`、`ACS`、`HT_SCAN`、`DFS`、`NO_IR`、`ENABLED`；CAC 中是 `DFS`，并有 `dfs.cac_active`、`dfs.cac_seconds`、`dfs.cac_seconds_left`。

**雷达事件 [源码]**：订阅 `hostapd.<接口>`，同射频每个 BSS 都会发（`ubus.c:4236-4254`）：

```
{ "radar-detected": {"frequency":5500,"width":5,"center1":5570,"center2":0} }
```

`width` 是枚举：3 为 80 MHz，5 为 160 MHz。后台链路发现的雷达也发同一事件。

**hostapd 自己的处理 [源码]**（`dfs.c` `hostapd_dfs_radar_detected`）：先发上面的事件，再处理，处理完才回答其他 ubus 请求，所以事件后的第一次 `get_status` 一般就是结果。

- 有后台雷达且备用信道已检测好：立即切过去，状态一直是 `ENABLED`。
- 否则选一个同宽度的信道。ETSI 国家从全部未禁用的信道里随机选，其他国家先找不需 CAC 的。选中的信道不需 CAC 就按 CSA 切换（10 个信标以上，约 1 秒）；要 CAC 时内核拒绝 CSA，于是重启整个射频，状态变为 `DFS`，5G 停 60 秒（天气雷达信道也是 60 秒：本固件的 regdb 没有写 CAC 时长，内核用默认值）。同宽度的都不行才缩窄。
- 全部信道都不可用时状态也是 `DFS`，但没有 CAC，要等 30 分钟禁用期结束。
- 本固件另有“切换后再做 CAC”的补丁（mac80211 597、hostapd 965），需要驱动声明 `DFS_CAC_AFTER_CSA`；mt76 没有声明，所以不影响这里。
- UCI 不变，hostapd 保存的配置也不变。

**`ubus subscribe` 不会随对象消失而退出 [源码]**（`cli.c` 没有设 `remove_cb`）：射频重启或 Wi‑Fi 重载后，旧的订阅还在，但再也收不到事件。所以 `radar` 用 `ubus -t 30 subscribe`，每半分钟重新查接口名并订阅；处理过一次雷达后也马上重新订阅。接口还没起来、读不到信道表或订阅提前结束时，5 秒后再试。

每次订阅前先补查漏掉的雷达：固定信道、而且同射频没有客户端时，hostapd 只会因为雷达自己离开，所以状态为 `DFS`、频率又不在设置的信道段内，就按雷达处理。设置的信道段内的 `DFS` 是每次启动都有的普通 CAC，不处理。为了不把刚改的设置当成雷达，还要求 netifd 已把现在的信道和频宽下发（`network.wireless status` 的 `config` 与 UCI 相同、`pending` 为假），并在 2 秒后再看一次。信道为 `auto` 时无法这样判断，漏掉的雷达按 hostapd 自己的办法处理。

同一射频上有启用的客户端（`mode` 为 `sta`，`mesh`、`adhoc` 也一样，例如主路由用 5G 无线上网）时，AP 会跟到客户端的信道并在那里做 CAC（`hostapd.uc` `apsta_state`），状态同样是设置的信道段外的 `DFS`；强行切走会断开上级网络，5G 也可能停掉。所以这种射频完全交给 hostapd 和上级网络：不订阅、不处理雷达，也不算降频，不会自动切回或重启。

设置的信道段不需要雷达检测时不订阅，每分钟看一次；Wi‑Fi 设置变化后 procd 会重启 `radar`。

**`wifi reload` 不能让射频回到 UCI 的信道 [源码]**：设置没变时 netifd 什么都不做（`wireless-device.uc` `update`），即使重新下发，hostapd 也把相同的射频配置当作没有变化（`hostapd.uc` `radio_reload_class`）。要用 `wifi up <射频>`，它先停再启动这一个射频。所以 `restore160` 用后者，最后一台子路由在降频期间被移除时也用它恢复；重启路由器或改了信道、频宽后，射频自然从 UCI 的信道开始，剩下的 `dfs_home` 由 `dfs_check` 识别并清除。

**为什么 mesh 不设 `background_radar` [源码]**：开了它、硬件又支持、设置的信道段还没做完 CAC 时，`hostapd_handle_dfs` 要先找一个同宽度、不需 CAC 的临时信道；找不到就返回 -1，射频启动失败，状态停在 `DISABLED`，5G 不会起来。

- 160 MHz：凡是这一段含 DFS 的国家都没有这样的信道，包括 00、全部 ETSI 国家、JP、KR、CA、AU、TW。CN、US、RU、GT、ID、PA 不受影响。
- 80 MHz 以下：只有 AM、BH、TG；另外，`channels` 只列了 DFS 信道时，任何频宽都会失败。
- ETSI 国家的 `available` 在射频重启后仍有效，所以可能到下次重启路由器才发作。
- 子路由在任何频宽都有问题：AP 会被放到随机的临时信道，而回程客户端占着射频，一个射频只能有一个信道。

TR3000 不支持后台雷达，不受影响；TR3600 取决于检查 6。不设的代价只在硬件支持的 TR3600、80 MHz 以下的 DFS 信道上：开机要静默做 CAC，雷达后先降到不需检测的信道，也不会自动切回。

**切换**（对射频上所有 BSS 生效；`sec_channel_offset` 要写明，36、44、52、100、149 为 1，40、48 为 -1）：

```sh
# 36 信道 80 MHz
ubus call hostapd.<接口> switch_chan '{"freq":5180,"bcn_count":10,"center_freq1":5210,"bandwidth":80,"sec_channel_offset":1,"force":true}'
```

| 目标 | `freq` | `center_freq1` | `bandwidth` |
| --- | --- | --- | --- |
| 36 / 80 | 5180 | 5210 | 80 |
| 149 / 80 | 5745 | 5775 | 80 |
| 36 / 160 | 5180 | 5250 | 160 |
| 100 / 160 | 5500 | 5570 | 160 |

HT、VHT、HE 沿用当前配置，EHT 跟随 HE，不必传。CAC 期间内核拒绝切换（`nl80211.c:12794`），`force` 让 hostapd 改为在新信道重启（`ubus.c:1572-1577`）：停用再启用整个射频，包括 `mesh_bh` 在内的所有 BSS；目标不需 CAC，所以直接开始发信标。

**回到原信道 [源码]**：雷达后信道 30 分钟为 `unavailable`，之后是 `usable`，只有做完 CAC 才是 `available`。没有后台雷达就不会自己变成 `available`，所以不会自动切回，由页面上的按钮来做。mesh 不开后台雷达；用户自己开了、硬件又支持时，信道变成 `available` 后 `dfs_check` 会自动切回，但 hostapd 一次也只检测一个备用信道，整段 160 MHz 都变成 `available` 的机会不大。

**[很可能]** 主路由重启射频后，子路由的回程断开，扫描所在国家允许的全部 5G 信道（`supplicant.uc` 的 `freq_list`），在 36 上重新连上。耗时 **[需真机]**。

**后台雷达 [源码]**：`mt7915/eeprom.c:369` 对 0x7981 返回 false；`mt7996/eeprom.c:427` 对 MT7990 看 EEPROM。不支持时 hostapd 脚本忽略 `background_radar`。检查：`iw phy | grep RADAR_BACKGROUND`。

**`iw phy <phy> channels` [源码]**（精简版也打印；格式见夹具）：TR3600 一次列出两个频段。不需 DFS 的信道没有 `DFS state` 行；`[52] ` 后有一个空格；状态为 `usable`、`available`、`unavailable`，后跟 `(for N sec)`。

**模拟雷达 [源码]**：`echo 1 > /sys/kernel/debug/ieee80211/<phy>/mt76/radar_trigger`，2 为后台链路。TR3600 当前信道不需 DFS 时写入没有效果，扫描时返回 `EBUSY`。

**回程客户端与 AP 同射频 [源码]**：客户端未连接时 AP 停止；连上后 AP 在同一信道启动，宽度取两者较小值；主路由切信道时一起跟随（`hostapd.uc` `apsta_state`）。DFS 信道上子路由 AP 仍要自己做 CAC。**[需真机]** 客户端在线时 CAC 能否完成。

**只有网线能到主路由时 [源码]**：客户端状态为 `SCANNING`、`DISCONNECTED`、`AUTHENTICATING` 时，`wpa_supplicant.uc` `iface_hostapd_notify` 通知 hostapd 停止 AP，没有时限；只有 `COMPLETED`（跟随信道）、`INACTIVE`、`INTERFACE_DISABLED` 才启动。主路由的 5G 收不到或关着时，子路由的 5G 就一直不开。所以 `satellite_backhaul` 在两分钟内一直没连上、而主路由一直能到达时停用客户端：

- 只暂存 `wireless.mesh_bh_sta.disabled=1`，再 `wifi reload`。netifd 读得到暂存的值，重启后消失；`satellite_apply` 提交时去掉它，提交后重新暂存。命令行的 `uci commit wireless`，或插入新的 USB 无线网卡时的 `wifi config`，会把它写进文件；重启后的第一轮和恢复客户端时会删掉并提交，若 `wireless` 里还有别人暂存的更改则只暂存删除。
- 没有用 `wpa_supplicant.<接口> control` 的 `DISABLE_NETWORK`：那样 AP 也会启动，但 hostapd 的配置里留着上次跟随的信道和频宽（`ucode.c` `uc_hostapd_iface_start` 直接改 `conf`）。去掉客户端则 `channel_follow` 改变，`radio_reload_class` 返回 `restart`，按子路由自己的设置重建。
- 2.4G 的设置没变，netifd 不动它（`wireless-device.uc` `update`）。
- 首次启动时 5G 的信道是第一个可用信道，即 36，80 MHz（`mac80211.uc`、`wifi-detect.uc`）。信道 `auto` 时 hostapd 自己选（编入了 ACS）。国家为 CN、US、多数 ETSI 国家或未设置时直接可用；AM、BH、EC、TG 要先做 CAC；BD、BO、BZ、NG、PK、DZ、YE 不允许 36，CU 不允许在 36 上开 AP，CF、GU、KP、KR、SV、WS 在 36 上不到 80 MHz，这些国家要在子路由上自己改信道或频宽，否则 5G 可能仍不开。`apply` 不改信道和频宽。
- 恢复客户端：主路由不再回应，并且原来有链路的网口连续两次（约 5–14 秒）没有链路。网线直连时，主路由重启也会让链路断开，**[需真机]** 断多久；超过这个时间就恢复一次客户端，主路由回来后再等两分钟以上。中间有交换机时看不到链路变化，10 分钟没有回应才恢复。每恢复一次，下次停用前的等待加倍（2、4……最长 32 分钟），停用满一小时后重新从 2 分钟算起。
- 环路：停用时没有无线口。恢复时它像开机时一样作为新端口加入网桥，内核先置为阻塞（`br_stp_if.c` `br_init_port`），由 ustpd 决定是否放行，与网线哪个先回来无关。

## 7. netifd、procd 与首次启动

- **[源码]** 有 `setsid`、`flock`、`md5sum`、`sha256sum`、`awk`、`timeout`、`nc`、`brctl`、`jsonfilter`、`ucode`、`dropbearkey`、`ip`（完整版）；没有 `bridge`、`ethtool`、`wpa_cli`。
- **[源码]** `uci commit` 只写文件。`reload_config` 用 md5 比较每个配置，对变化的发 `config.change`，触发 `procd_add_reload_trigger` 登记过的服务；异步，返回时尚未生效。
- **[源码]** netifd 重载时也读取暂存（未 `uci commit`）的设置：`main.uc` 的 `uci_ctx()` 和 `config.c` 的 `config_init_package()` 都用默认的 `/tmp/.uci`。所以 `mesh_pair` 只暂存、不提交，断电即消失；用镜像里的 ucode 以同样的参数读取，确认能看到该段。LuCI 的提交用会话自己的目录（`rpcd uci.c` `rpc_uci_replace_savedir`），不会带上它；命令行的 `uci commit wireless` 会。
- **[源码]** procd 在实例停止时向整个 cgroup（`/sys/fs/cgroup/services/<服务>/<实例>`）写 `cgroup.kill`（`instance.c` `instance_exit`），`setsid` 躲不开。不同名的服务互不影响，且不需要 init 脚本：`ubus call service set '{"name":…,"instances":{…}}'` 即启动。配对因此是单独的服务 `tr3600-mesh-pair`。
- **[源码]** 没有名字的 uci 段，其 `cfg…` 名由内容的哈希得出（`list.c` `uci_fixup_section`），改了选项并提交后名字会变，不能长期记住。
- **[源码]** 重新运行 init 脚本时，命令没变的实例不会重启；用 `procd_set_param file <文件>` 登记文件后，procd 比较其 md5，内容变了就重启（`instance.c` `instance_config_changed`、`instance_file_cmp`）。主路由的 `daemon` 靠它在设置变化后立即同步。
- **[很可能]** 主路由重启后 `/tmp/dhcp.leases` 是空的，而子路由的网桥没有断开，要到租期过半才续租。主路由因此把子路由最近的地址记在 `/etc/tr3600-mesh/<id>.ip`。
- **[源码]** `ubus call network.interface renew '{"interface":"lan"}'` 向 udhcpc 发 `SIGUSR1`：剩余租期减到 30 秒，先问原服务器，没有回应就广播，再失败则放弃旧地址、重新申请（`dhcpc.c`）。用镜像里的 udhcpc 和 dnsmasq 在虚拟网口实测，服务器换地址后 12 秒换到新地址。网桥不断开（`interface.c` `IFPEV_LINK_LOST` 只撤下地址）；`ifup lan` 则会拆掉网桥。子路由只在回程已连接、而旧的主路由地址连续三分钟没有回应时用它；主路由关机时没有连接，子路由保留自己的地址。
- BusyBox 的 `timeout` 在命令结束后还留一个监视进程约 1 秒，并继承文件描述符（包括 `flock` 的锁）；在镜像的根文件系统里实测。
- **[源码]** 本仓库有 `98-tr3600-feeds` 和 `99-tr3600`，后者写入 `system.@imm_init[0].tr3600_doh=1`。`95-tr3600-mesh` 排在它们之前，判断成立。不能用“没有 `imm_init` 节”判断，因为 11、30、90 号脚本可能已经创建它。
- **补充条件**：从官方 ImmortalWrt 保留配置刷来、又没设密码时，也没有 `tr3600_doh`，会误判为全新。再要求 `system.@imm_init[0].lang` 不存在（它由 `99-default-settings` 写入）。
- **[源码]** 子路由应停用（存在才处理）：`openclash`、`tr3600-failover`、`quickstart`、`startdhns`、`ddns`、`adguardhome`、`https-dns-proxy`、`tailscale`、`tailscale-settings`、`zerotier`、`odhcpd`。`startdhns` 会随网络变化再次启动 `quickstart`，必须一起停；接口 hotplug `21-startdhns` 只对 `wan` 和 `planb` 动作。只停用还不够：打开网络向导等页面会启动 `quickstart`，而 `network.lan.proto=dhcp` 时 `idle-exit.sh` 认为它一直有事可做，不再退出。所以把 `quickstart.main.disable_dhns` 设为 1（在镜像的根文件系统里实测：此时 `quickstart uciChange` 返回 501，`idle-exit.sh` 也读这个名字）。新镜像可能带来旧镜像没有的服务，因此 `95-tr3600-mesh` 在子路由上再停用一遍。

## 8. 升级与恢复出厂

- **[源码]** `firstboot -y` 即 `factoryreset -y`：overlay 已挂载时删除其中全部文件并标记，不会询问。它不重启，要接 `reboot`；或用 `firstboot -y -r`。两机型都有 `rootfs_data`，与复位键走同一程序。**[需真机]** 实际执行一次。
- **[源码]** `/lib/upgrade/keep.d/*` 里的路径在保留配置升级时保留，目录会递归；conffiles 只保留改过的。所以 `/etc/tr3600-mesh/` 要列入 keep.d，`/etc/config/tr3600_mesh` 列为 conffile。
- **[源码]** 不保留配置刷入等同全新首次启动。

## 真机结果（2026-12-22，TR3600 为主路由、TR3000 为子路由，信道 36、80 MHz）

- **搜索**：TR3600 的两个频段共用一个 phy，内核的扫描结果里也有 2.4 GHz 的信标，同一台会出现两次；现在只取 5 GHz 的结果。
- **添加**：WPS、4 地址回程、进网桥、发送设置都成功，第二次添加用了 36 秒。改 LAN 网桥的 `stp` 或 `priority` 时，netifd 会删除并重建 `br-lan`（ifindex 改变）。两个接口事件不到 1 秒，procd 只重载一次，看到命令没变就不重启 dropbear，套接字仍绑在已不存在的设备上。`patches/0007` 和 `patches/packages/ttyd-follow-the-network.patch` 用 procd 的 `netdev` 参数解决。
- **有线优先**：TR3000 的两个网口都试过。插线后约 1 秒改走有线，回程客户端端口的状态为 4；拔线后不到 1 秒转发恢复。用其中一个网口时记录了连续 ping：插线没有中断，拔线中断约 2 秒。没有出现环路。
- **漫游**：手机在两台的 5 GHz 之间来回切换，主路由上为 Wi-Fi 7，子路由上为 Wi-Fi 6。
- **其他**：登录密码自动同步；子路由重启后 44 秒恢复；两台保留设置升级后组网自动恢复；移除后主路由的设置还原，子路由回到初始化状态并能再次添加；子路由经无线回程能上网；隔一个房间时回程为 -60 到 -63 dBm、约 430–650 Mbps。
- **没有测**：DFS 和雷达、160 MHz、两台互换角色、下面第 11 到 13 项。测试夹具还没换成真实输出。

## 接上真机后要确认

先征得用户同意，两台各执行 `sysupgrade -b /tmp/backup.tar.gz` 并拷回电脑。两台默认地址都是 192.168.10.1，要先改掉一台。

1. **标记**：在一台的 5G 接口执行第 1 节的 `set_vendor_elements`；另一台用 ucode 扫描程序查看，应得到原载荷。执行清除命令后再扫，标记应消失。两个方向各一次，期间已连接的设备不应断开。
2. **配对**：按第 2 节建三个段并运行命令。确认收到 `wps_credentials`；写入凭据后 `iw dev` 显示客户端 `4addr: on`；主路由出现 `.staN`；`brctl show` 两端都在 br‑lan；子路由下的终端能上网。记录添加 `mesh_pair` 时其他设备断开几秒。两个方向各一次。
3. **SSH**：空密码时运行第 3 节命令并接 `</dev/null`，应直接返回。子路由恢复出厂后不清 `known_hosts` 再试，应失败；清掉后应成功。
4. **会话**：登录网页前后各运行一次第 4 节命令，结果应由空变为有值。
5. **RSTP**：两台开 `stp`，`logread | grep -i stp` 确认 ustpd 接管。连上网线：子路由无线回程口的 `brport/state` 应为 4。拔线，用连续 ping 记录中断时间。再测普通终端插线多久可用，并在硬件分载开启时重复。
6. **后台雷达**：两台运行 `iw phy | grep RADAR_BACKGROUND`。预期 TR3000 没有；TR3600 待定。mesh 不设 `background_radar`，结果只影响用户自己开它的情况。
7. **DFS**：国家设为当地允许且需要 DFS 的，信道 100、160 MHz。记录主路由 CAC 时长、子路由 5G AP 何时出现。再写 `radar_trigger`，用 `ubus subscribe hostapd.<接口>` 记录事件、新信道和中断时间；在 `status` 为 `DFS` 时运行带 `force` 的 `switch_chan`，确认几秒内在 36 恢复，并记录子路由多久后重新连上。组网后再触发一次，确认由 `radar` 服务自动完成，`status` 里 `downgraded` 为真；30 分钟内 `restore160` 应被拒绝，之后应回到 160 MHz。再触发一次并在降频期间移除最后一台子路由，确认 5G 自己回到 160 MHz（雷达后 30 分钟内 hostapd 可能改用另一段 160 MHz）。若检查 6 有后台雷达：手动设 `background_radar 1`，在这个国家和 160 MHz 下重启一次，确认 5G 是否如第 6 节所说起不来，然后删掉该选项。
8. **恢复出厂**：先拔掉两台之间的网线，再在子路由执行 `firstboot -y; reboot`，确认回到初始化状态。
9. **替换夹具**：用真实输出替换 `tests/fixtures/mesh/` 的合成文件，MAC 换成占位符，SSID 和会话 ID 换成虚构值。
10. 用备份 `sysupgrade -r` 还原两台，确认网络恢复。
11. **设置变化后重新连上**：依次改主路由的 5G 信道（子路由的国家允许的）和 LAN 地址，确认只有无线回程的子路由重新在线并同步：改信道后几分钟内，改 LAN 地址后约 8 分钟（180 秒没有联系，再加三分钟没有回应，之后才重新申请地址）。
12. **主路由长时间关机**：关掉主路由一小时以上，子路由 2.4G 和网线上的设备应一直保持连接，子路由的管理页仍能按原地址打开；重新开机后子路由自行恢复。已知限制：主路由改用子路由旧国家不允许的国家和信道后，只有无线回程的子路由会一直离线，直到用网线接到主路由（随即取得新设置）或恢复出厂。
13. **只有网线能到主路由**：关掉主路由的 5G（或把子路由放远），子路由用网线接到主路由。约 2 分钟后子路由自己的 5G 应出现在它自己的信道上，2.4G 的设备不断开，主路由页面显示有线。重新打开主路由的 5G 后拔线，记录多久连上无线回程（目标约 20 秒），再插回网线，确认没有环路。分别在网线直连和中间有交换机时重启主路由，记录子路由网口的 `carrier` 断开多久、5G 是否变化。子路由信道设为 `auto` 再试一次。
