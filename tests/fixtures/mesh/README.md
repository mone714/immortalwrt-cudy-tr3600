# Synthetic mesh fixtures

Nobody captured these files on a router. They were written by hand from the code
that prints the real output, until real captures replace them (see the last
section of `docs/mesh-hardware-notes.md`). Names, values and session ids are made up.

`@MAC1@` to `@MAC5@` stand for addresses, because `scripts/audit_source.py` allows no
MAC address in the sources. Tests must replace them before parsing, for example
`re.sub('@MAC(.)@', lambda m: ':'.join(['02', '00', '00', '00', '00', '0' + m[1]]), text)`.

| File | Format from | Notes |
| --- | --- | --- |
| `iw-scan-tr3600.txt`, `iw-scan-tr3000.txt` | iw 6.17 `scan.c`: `print_bss_handler`, `print_vendor` | `iw-full` with `scan -u`, shortened. The image's tiny `iw` never prints the `Vendor specific` lines. One marked router in each file. |
| `iw-phy-channels-tr3600.txt` | iw 6.17 `phy.c`: `print_channels_handler` | Both bands, because the TR3600 is one phy. German rules, with 36-64 and 100-112 `available`, 116-128 `usable`, 132-140 `unavailable`. |
| `iw-phy-channels-tr3000.txt` | same | 5 GHz phy only. This firmware's rules for CN, which need no DFS. |
| `session-list-luci.json` | rpcd `session.c`: `rpc_session_to_blob` | `ubus call session list` prints one object per session, not an array. In order: the default session, a login without LuCI, a LuCI login. ACLs shortened. |
| `hostapd-status-dfs.json` | hostapd `src/ap/ubus.c`: `hostapd_bss_get_status` | During the CAC on channel 100 at 160 MHz. The value of `phy` is a guess. |
