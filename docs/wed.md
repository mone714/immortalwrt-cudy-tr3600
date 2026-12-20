# WED 无线硬件加速补丁（MT7987 + MT7990）

本文只针对 TR3600。TR3000（MT7981）使用基座自带的 WED 支持，不打这里的补丁；两个机型共用同一个开关页面，TR3000 上对应的驱动是 `mt7915e`，ImmortalWrt 在 `/etc/modules.d/mt7915e` 里默认开启它。

状态：源码移植完成，只做过对象级编译和静态检查，**没有上真机**。默认关闭，需要把 `mt7996e` 的 `wed_enable` 设为 1 才会启用。

## 文件与来源

| 文件 | 应用位置 |
| --- | --- |
| `patches/wed/kernel.patch` | linux-6.18.67，排在 ImmortalWrt 现有 mediatek 补丁之后 |
| `patches/wed/mt76.patch` | mt76 `d51a5f8f`，排在 ImmortalWrt 的 `100-` 补丁之后 |

- ImmortalWrt 基座：`78eb1c4`。
- 厂商来源：`mediatek/mtk-openwrt-feeds` 提交 `c24f2ab0213a1356a4c9d6aade0142c32e44f1e1`，只取 WED 3.1 部分。
- TX token 分区来自厂商 mt76 补丁 0054（标题是 “add debug tools”），这里改为只在 v3.1 attach 成功后生效。
- `struct mtk_wed_device` 有改动，**两个补丁必须一起用、一起编译**。
- 不需要 DTS 补丁，基座的 `mt7987.dtsi` 已有 `mediatek,mt7987-wed` 和 WDMA 节点。

## 背景

MT7987 只有一个 WED，版本 3.1。和 MT7988 的 v3 相比，它没有 WO 固件、没有 RROQM，也没有旧式的 WPDMA RX 数据环。MT7990 的数据经 HW-RRO 3.1 环（RXDMAD_C）进入 WED，再由 WED 放到一条新的主机接收环 `MT_RXQ_WED_RX_DATA`。

## 移植方式

旧内核补丁有 18 个块打不上（`mtk_wed.c` 12 个，寄存器头 3 个，公共头 3 个）。因此没有在旧补丁上修补，而是以基座源码为准重写，v3.1 的行为全部由 `mtk_wed_is_v3_1()` 限定，初始化和 DMA 复位写成独立函数。旧 mt76 补丁能打上，但偏移大，逐处核对后同样按基座重写。

## 冲突与取舍

### 内核

| 冲突点 | 处理 | 理由 |
| --- | --- | --- |
| `mtk_wdma_rx_reset` 判空条件 | 用 6.18.67 自带的 | 修复相同 |
| TX BM 池大小 | 6.18.67 的固定值 32768 不动；v3.1 单独用 `nbuf + 1024` | 旧补丁把 v3 改成 `nbuf * 2`，`nbuf` 为 8192 时池子会缩小一半 |
| `TKID_WO_PYLD` 中断 | v1/v2/v3 用 6.18.67 的；v3.1 只开 `RX_DRV_COHERENT` | 旧补丁对 v3 也去掉了该中断，属于改变其他 SoC |
| 794：RROQM BYPASS、IGRS1 强制目的 | v3 不变；**v3.1 两处都不写** | 794 用 `wlan.hw_rro` 判断，而 v3.1 也有 `hw_rro`，原样保留会误命中。v3.1 没有 RROQM 和旧入口，厂商对应补丁也只针对 v3 |
| 797：`flow_prio`、`flow_flush`、`flow_stats`、带 wcid 的 `ppe_check` | 全部保留，v3.1 复用 | 当前 mt76 已实现这些回调，mt76 侧不用再改；旧补丁的 ops 表缺这些项 |
| 738、799-02、799-03：缓冲区释放后判空、重复分配保护 | 用基座的，页缓冲只在 HW-RRO v3 模式分配 | 旧补丁会回退重复分配保护 |
| 799 的 PCIe 域检查、`start` 中补建 WDMA 环、v2 的 `tx_wdma[0]` | 保留 | 旧补丁删除了前两项，也没有最后一项 |
| AMSDU 初始化 | v3 用基座的；v3.1 提前返回，跳过 STA 表和 QMEM | 旧补丁去掉了 v3 的 `STA_RMVL` 位 |
| 复位流程 | v3.1 用独立函数，其他版本保持原函数 | 旧补丁的公共重构丢了 `busy` 状态，v3 超时后会走错分支 |
| 旧补丁释放环时按 `flags` 判断 | 丢弃 | `rx_ring` 误用了 `tx_ring` 的标志 |
| 复位时释放再分配 TX 缓冲 | 改为只重填描述符 | 内容等价，且不会因分配失败留下空指针 |
| `wpdma_tx` 改为数组 | 保持标量，另加 `wpdma_tx1` | 改数组会破坏 mt7915 |
| SoC 识别 | 按 `mediatek,mt7987-wed` compatible | 不依赖以太网能力位，其他 v3 设备仍是 v3 |

### mt76

| 冲突点 | 处理 | 理由 |
| --- | --- | --- |
| 大偏移 `tx.c` | 落在 `mt76_token_consume` / `mt76_token_release` | 给 WED token 加上界，旧驱动的范围本来就到上限，结果不变 |
| 大偏移 `mac.c` | 落在 `mt7996_mac_restart` 的 RRO 环重置循环 | 该循环需要包含 RXDMAD_C |
| 大偏移 `regs.h` | 落在中断位定义区 | 新中断另外加入 `MT_INT_RX_DONE_ALL`，否则 NAPI 运行时不会屏蔽它 |
| token 分区 | 只在 v3.1 attach 成功后生效：WED 0–16383，主机 16384–31743 | 旧补丁无论 WED 是否启用都把主机池缩到 15360 |
| `TX_DONE_BAND0/1` 中断 | 仅 v3.1 生效时常开；v3 保持原来的临时掩码 | 与基座一致 |
| `hwrro_mode` | 仍在 attach 成功后设置 | 旧补丁提前设置，失败时还要撤回 |
| attach 失败 | 打印警告，返回软件路径，不改 `wed_enable` | 旧补丁会改全局参数，影响其他网卡 |
| 双 PCIe + v3.1 | 拒绝启用，走软件路径 | 只有一个 WED，第二路中断无人处理。TR3600 是单 PCIe，不受影响 |
| MT7990 的 `RRO_BAND1` 环 | 仅 v3.1 分配 | 基座只为 MT7992 分配 |

## 省略的内容

- `rro_mode` 模块参数：它在 WED 关闭时开启 RRO，与本功能无关，基座默认不走这条路。
- `intr_mode`、`set_pcie_mask`：mt76 从未启用，还会写硬编码物理地址。
- `fc_disable`、`pg_ring_num`：只服务于双 PCIe，或可由现有信息得出。
- 厂商的大型 debugfs 表。只给 v3.1 的 `rxinfo` 加了必要的环信息，`txinfo` 不变。
- 厂商的 WMM/TID、PPE 丢包等独立改动。
- 厂商 0054 的 RED（固件丢包队列管理）配置：启用 WED 时把每个来源的 token 上限设为 16384。这里仍用基座的设置，固件默认上限若偏小，可能丢包或吞吐偏低。**真机吞吐异常时先补这一项。**
- 厂商 0041：L1 SER 时不再先停 WED。这里保留基座的停止流程。
- 厂商 `999-wed-13`：复位期间关断 WDMA 端口。厂商称缺少它时，残包可能卡在 PSE，并波及有线转发。

## 语义自查

- `wed_enable=0`：不调用 attach；token 池仍是 16384、起点 0；新接收环不配置，其中断位为 0；TX 完成中断不变。
- MT7622、MT7986、MT7988：把 v3.1 判断强制为假后编译，与基座比较机器码。`mtk_wed_reset_dma` 只差一个对齐用 `nop`。其余差异是 `wo_support`、RRO 模式分支和环循环；这些分支在旧 SoC 上走原路径。此后只加了下文的 AMSDU 缓冲修复和一条错误日志，前者对 MT7988 也生效。
- MT7988 + mt7996e：token 范围、中断掩码、RRO 设置不变；流全部移除后仍恢复 16384 个 token。
- attach 失败：内核释放已分配资源并清空 ops，mt76 申请普通 PCIe 中断，HW-RRO 保持关闭。

## 启动阶段内存不足

attach 成功后，启动时还要分配约 48 MiB 接收缓冲。分配失败不会退回软件路径，Wi‑Fi 会不通；内核日志有 `WED rx buffer allocation failed`。处理办法是用网线进入“网络加速”页面关闭 WED，再重启。

另外顺带修了基座 AMSDU 缓冲的两个问题：分配中途失败时漏掉释放页面，以及释放后没有清空指针，重新加载驱动时可能重复释放。

## 已验证

- 两个补丁对原始树副本 `patch -F0` 与 `git apply --check` 均通过，零 fuzz、零偏移；打完后的文件与编译所用文件逐个一致。
- `W=1` 编译 `mtk_wed`、`mtk_wed_wo`、`mtk_wed_mcu`、`mtk_wed_debugfs`、`mtk_eth_soc`、`mtk_ppe`、`mtk_ppe_offload`，以及 backports 下的 `mt76`、`mt76-connac-lib`、`mt7996e`：0 错误、0 告警，与基线相同。内核与驱动使用同一份头文件。
- 额外编译 `mt7915e`，以及关闭 `CONFIG_NET_MEDIATEK_SOC_WED` 的 `mt7996e`：通过，无告警。
- `test_wed_tokens.py` 对新 mt76 树通过。它只检查 token 分配逻辑。

## 未验证

- 没有编译固件，没有链接完整内核或模块，没有做模块符号检查。
- attach、认证、双向转发、加速命中和吞吐都没有在真机上测过。旧补丁首次真机测试时 attach 成功，但认证和转发失败，token 分区就是为此加的，**所以 attach 成功不代表可用**。
- SER / 固件崩溃恢复、以太网复位与 WED 联动、反复加载驱动。v3.1 的复位序列来自厂商代码，只核对过顺序。
- 内存：启用后约多占 84 MiB（TX 34、RX 48、AMSDU 2，按缓冲数量估算）。
- 基座已有现象，只读码得出：MT7988 搭配 MT7992/MT7990 且启用 WED 时，驱动选 HW-RRO 3.1，而 WED v3 不支持该环，初始化会返回 `-EINVAL`。本补丁没有改变它。

## 首次真机测试建议

1. 先确认 `wed_enable=0` 时无线与原固件一致。
2. 设为 1 后重启，日志应有 `attaching wed device 0 version 5` 和硬件版本行，不应有 `WED attach failed`。
3. 依次测关联、DHCP、上下行，再看 `/sys/kernel/debug/wed0/txinfo`、`rxinfo` 计数是否增长。
4. 最后测长时间满载和固件恢复。异常时把 `wed_enable` 改回 0 并重启。
