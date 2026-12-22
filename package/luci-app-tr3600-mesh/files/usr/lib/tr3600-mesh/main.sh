# The main router: finds fresh routers, adds them to its mesh and sends them its
# settings. Needs common.sh and dfs.sh; adding one also needs fresh.sh. Sourced, not run.
# What the user gets to read is on stderr or in pair.json, in Chinese.

MAIN_HOME=/etc/tr3600-mesh
MAIN_KEY=$MAIN_HOME/id_ed25519

# Pairing is a service of its own for procd. It kills everything in the cgroup of a
# service that stops, also after setsid, and both rpcd and our daemon may be
# restarted while a router is added.
MAIN_SERVICE=tr3600-mesh-pair

# When adding failed, but the router is in the list and may have the settings.
MAIN_KEPT='设置可能没有发送完，子路由已留在列表中，稍后会自动同步；若一直离线，请点“忘记”，再按它的复位键'

MAIN_BUSY='正在添加或移除另一台路由器，请等它完成'

MAIN_PAUSED='无线或系统设置里有命令行留下的未保存更改，暂不同步，请先用 uci commit 或 uci revert 处理'

main_fail() {
	echo "$1" >&2
	return 1
}

# A switch of uci as 0 or 1.
main_switch() { case "$(uci -q get "$1")" in 1|on|true|yes|enabled) echo 1 ;; *) echo 0 ;; esac; }

# main_line <option>: a value that fits in a line of the payload. Fails if it has a
# line break; a plain $(uci get) would hide one at the end.
main_line() {
	[ "$(uci -q get "$1" | wc -l)" -le 1 ] || return 1
	uci -q get "$1"
	return 0
}

# main_random <bytes>: as hexadecimal digits.
main_random() { head -c "$1" /dev/urandom | hexdump -v -e '/1 "%02x"'; }

# Does it give out addresses in the LAN? Like dnsmasq of this image, which takes a
# missing dhcpv4 for "disabled". The default settings have "server".
main_serves() {
	local section
	for section in $(mesh_sections dhcp dhcp); do
		[ "$(uci -q get "dhcp.$section.interface")" = lan ] && [ "$(main_switch "dhcp.$section.ignore")" = 0 ] || continue
		case "$(uci -q get "dhcp.$section.dhcpv4")" in ''|disabled) ;; *) return 0 ;; esac
	done
	return 1
}

# Can this router lead a mesh?
main_eligible() {
	[ "$(uci -q get network.lan.proto)" = static ] && main_serves ||
		main_fail '主路由需工作在路由模式并分配地址才能组网'
}

# Settings for the satellites

# main_band <2g|5g> [on]: the lines of the payload about the main Wi-Fi of a band. Without
# "on", 2.4 GHz may be off: the satellites have it on and still need the rest.
main_band() {
	local label=2.4G radio section ssid encryption key= hidden
	[ "$1" = 2g ] || label=5G
	radio=$(mesh_radio "$1") && section=$(mesh_fronthaul "$1") || { main_fail "没有找到 $label 的主 Wi-Fi，请先添加并启用"; return 1; }
	[ "$1$2" = 2g ] || [ "$(main_switch "wireless.$radio.disabled")$(main_switch "wireless.$section.disabled")" = 00 ] ||
		{ main_fail "$label 的主 Wi-Fi 已关闭，请先启用"; return 1; }
	encryption=$(uci -q get "wireless.$section.encryption")
	encryption=${encryption:-none}
	ssid=$(main_line "wireless.$section.ssid") || { main_fail "$label 的 Wi-Fi 名称含有换行，请先修改"; return 1; }
	case "$encryption" in
		# A key that was left behind is of no use there.
		none|owe*) ;;
		psk*|sae*) key=$(main_line "wireless.$section.key") || { main_fail "$label 的 Wi-Fi 密码含有换行，请先修改"; return 1; } ;;
		*) main_fail "$label 的 Wi-Fi 加密方式不支持组网，请改用 WPA2/WPA3 个人版"; return 1 ;;
	esac
	hidden=$(main_switch "wireless.$section.hidden")
	mesh_network "$ssid" "$encryption" "$key" "$hidden" || { main_fail "$label 的 Wi-Fi 名称、密码或加密方式无效，请先修改"; return 1; }
	printf "fh_$1_%s=%s\n" ssid "$ssid" encryption "$encryption" key "$key" hidden "$hidden"
}

main_country() {
	local LC_ALL=C country
	country=$(uci -q get "wireless.$(mesh_radio 5g).country" | tr 'a-z' 'A-Z')
	case "${country:=00}" in 00|[A-Z][A-Z]) echo "$country" ;; *) main_fail '5G 的国家代码无效，请先修改' ;; esac
}

main_name() {
	local name
	name=$(main_line 'system.@system[0].hostname') && [ -n "$name" ] || { main_fail '主机名为空或含有换行，请先修改'; return 1; }
	printf '%s\n' "$name"
}

main_root_hash() { sed -n 's/^root:\([^:]*\):.*/\1/p' /etc/shadow; }

# Is there anything that a satellite could not take over? Says what, and changes nothing.
main_check() {
	main_band 2g on >/dev/null && main_band 5g on >/dev/null && main_country >/dev/null && main_name >/dev/null || return 1
	mesh_bridge >/dev/null || { main_fail '没有找到 LAN 的网桥，无法组网'; return 1; }
	# The satellite would let everybody in the LAN log in as root for good.
	[ -n "$(main_root_hash)" ] || main_fail '请先设置主路由的管理密码，再添加子路由'
}

# main_settings <hostname>: the payload for the satellite of that name.
main_settings() {
	local band2 band5 country name pubkey ssid key
	band2=$(main_band 2g) && band5=$(main_band 5g) && country=$(main_country) && name=$(main_name) || return 1
	# Without the comment, which has the name of the router at that time.
	pubkey=$(dropbearkey -y -f "$MAIN_KEY" 2>/dev/null | awk '$1 == "ssh-ed25519" { print $1, $2; exit }')
	ssid=$(mesh_saved main.backhaul_ssid) && key=$(mesh_saved main.backhaul_key) && [ -n "$pubkey" ] ||
		{ main_fail '回程设置或 SSH 密钥缺失'; return 1; }
	# The id is the random part of the name of the backhaul: unlike the address of
	# the bridge it never changes by itself, which would look like new settings.
	printf '%s=%s\n' version 1 main_id "${ssid#TR-MESH-}" main_name "$name" main_pubkey "$pubkey" hostname "$1" \
		root_hash "$(main_root_hash)" country "$country" backhaul_ssid "$ssid" backhaul_key "$key"
	printf '%s\n' "$band2" "$band5"
}

# main_payload <id>: what this satellite should have.
main_payload() {
	[ "$(mesh_saved "$1")" = satellite ] || { main_fail '没有这台子路由'; return 1; }
	main_settings "$(mesh_saved "$1.name")"
}

# Talking to satellites

# main_lease <mac|name> <value>: "<mac> <ip>" of the last lease with it. Any device
# can choose its name, and lines for IPv6 look different.
main_lease() {
	awk -v field="$1" -v value="$2" '
		BEGIN { h = "[0-9a-f][0-9a-f]"; mac = "^" h ":" h ":" h ":" h ":" h ":" h "$" }
		$(field == "mac" ? 2 : 4) != value || $2 !~ mac || split($3, part, ".") != 4 { next }
		{ for (n = 1; n <= 4; n++) if (part[n] !~ /^[0-9][0-9]?[0-9]?$/ || part[n] > 255) next; found = $2 " " $3 }
		END { if (found == "") exit 1; print found }' /tmp/dhcp.leases 2>/dev/null
}

# The address of a satellite. Its name may be that of an old lease, so the MAC goes first.
# The leases are gone after a restart of this router, but a satellite may only ask again
# hours later; until then it is where it was. Its host key tells if that is wrong.
main_address() {
	local lease mac ip
	[ "$(mesh_saved "$1")" = satellite ] || return 1
	mac=$(mesh_saved "$1.mac")
	lease=$([ -n "$mac" ] && main_lease mac "$mac") || lease=$(main_lease name "$(mesh_saved "$1.name")") || {
		ip=$(cat "$MAIN_HOME/$1.ip" 2>/dev/null)
		case "$ip" in ''|*[!0-9.]*) return 1 ;; esac
		lease=" $ip"
	}
	echo "${lease#* }"
}

# main_connect <ip> <host key> <command...>: with this stdin. dbclient looks for the key
# of a host by its address, which may change, so each connection has a list of its own.
main_connect() {
	local ip=$1 home status
	mesh_run_dir && home=$(mktemp -d "$MESH_RUN/ssh.XXXXXX") && mkdir "$home/.ssh" && printf '%s %s\n' "$ip" "$2" > "$home/.ssh/known_hosts" || return 1
	shift 2
	# The timeout of BusyBox leaves a process for a moment, which must not keep a lock.
	HOME=$home timeout "${main_limit:-30}" dbclient -o BatchMode=yes -i "$MAIN_KEY" "root@$ip" "$@" 8>&- 9>&-
	status=$?
	rm -rf "$home"
	return $status
}

# main_ssh <id> <command...>: run it on a satellite, with this stdin. Fails if there
# is no address, or if somebody else answers there.
main_ssh() {
	local ip hostkey
	ip=$(main_address "$1") && hostkey=$(mesh_saved "$1.hostkey") || return 1
	shift
	main_connect "$ip" "$hostkey" "$@"
}

# main_prove <ip>: anybody in the LAN can take the name that is waited for. Print the
# host key if the router there has the credentials that WPS gave out.
main_prove() {
	local nonce wanted home reply hostkey=
	nonce=$(main_random 16) && wanted=$(mesh_proof "$nonce" "$(mesh_saved main.backhaul_ssid)" "$(mesh_saved main.backhaul_key)") &&
		mesh_run_dir && home=$(mktemp -d "$MESH_RUN/ssh.XXXXXX") || return 1
	reply=$(HOME=$home timeout 10 dbclient -y -o BatchMode=yes -i "$MAIN_KEY" "root@$1" "/usr/libexec/tr3600-mesh proof $nonce" </dev/null 9>&-)
	[ "$reply" != "$wanted" ] || hostkey=$(awk -v ip="$1" '$1 == ip { print $2, $3; exit }' "$home/.ssh/known_hosts")
	rm -rf "$home"
	[ -n "$hostkey" ] && echo "$hostkey"
}

# Searching

# main_nearby <interface>: "<bssid> <signal> <model>" of each fresh router. Anybody can send a mark.
main_nearby() {
	local found
	found=$(mesh_scan "$1") || return 1
	printf '%s\n' "$found" | awk -F '\t' '
		BEGIN { h = "[0-9a-f][0-9a-f]"; mac = "^" h ":" h ":" h ":" h ":" h ":" h "$" }
		NF == 3 && $1 ~ mac && $2 ~ /^-?[0-9][0-9]?[0-9]?$/ && $3 ~ /^1;fresh;tr3[06]00$/ && !seen[$1]++ { print $1, $2, substr($3, 9) }'
}

# Print the fresh routers as a JSON array.
main_scan() {
	local ifname found bssid signal model
	ifname=$(mesh_ifname "$(mesh_fronthaul 5g)") || { main_fail '5G Wi-Fi 没有运行，无法搜索'; return 1; }
	found=$(main_nearby "$ifname") || { main_fail '搜索失败，请稍后重试'; return 1; }
	# For main_add, which only gets the address.
	mesh_run_dir && printf '%s\n' "$found" > "$MESH_RUN/found.$$" && mv "$MESH_RUN/found.$$" "$MESH_RUN/found"
	. /usr/share/libubox/jshn.sh
	json_init
	json_add_array routers
	while read -r bssid signal model; do
		[ -n "$bssid" ] || continue
		json_add_object
		json_add_string bssid "$bssid"
		json_add_string model "$model"
		json_add_int signal "$signal"
		json_close_object
	done <<-END
		$found
	END
	json_close_array
	# jshn only makes objects.
	json_dump | jsonfilter -e '@.routers'
}

# Forming the mesh

# A commit would also save what somebody else has staged and not saved yet.
main_unstaged() {
	[ -z "$(uci -q changes wireless)$(uci -q changes network)" ] ||
		main_fail '无线或网络设置里有命令行留下的未保存更改，请先用 uci commit 或 uci revert 处理'
}

# Make this router the main router of a mesh, unless it is. The old values are saved
# first, so that main_teardown can always go back; one without an old value was not set.
main_form() {
	local radio bridge band section option ssid key usteer=
	! uci -q get wireless.mesh_bh >/dev/null || ! mesh_saved main.backhaul_ssid >/dev/null || return 0
	radio=$(mesh_radio 5g) && bridge=$(mesh_bridge) || return 1
	if ! mesh_saved main.backhaul_ssid >/dev/null; then
		ssid=$(main_random 3) && key=$(main_random 32) && [ "${#ssid}" = 6 ] && [ "${#key}" = 64 ] || return 1
		! /etc/init.d/usteer enabled 2>/dev/null || usteer=1
		chmod 0600 /etc/config/tr3600_mesh
		{ uci -q get tr3600_mesh.main >/dev/null || uci -q set tr3600_mesh.main=main; } &&
			mesh_set tr3600_mesh.main backhaul_ssid "TR-MESH-$ssid" backhaul_key "${key%?}" saved_usteer "$usteer" \
				saved_stp "$(uci -q get "network.$bridge.stp")" saved_priority "$(uci -q get "network.$bridge.priority")" || { uci -q revert tr3600_mesh; return 1; }
		for band in 2g 5g; do
			section=$(mesh_fronthaul "$band") && mesh_set tr3600_mesh.main "saved_$band" "$section" || { uci -q revert tr3600_mesh; return 1; }
			for option in ieee80211k bss_transition; do
				mesh_set tr3600_mesh.main "saved_${band}_$option" "$(uci -q get "wireless.$section.$option")" ||
					{ uci -q revert tr3600_mesh; return 1; }
			done
		done
		uci -q commit tr3600_mesh || { uci -q revert tr3600_mesh; return 1; }
		sync
	fi
	# Until this is gone, all that is staged is from here.
	mesh_run_dir && : > "$MESH_RUN/forming" || return 1
	uci -q set wireless.mesh_bh=wifi-iface &&
		mesh_set wireless.mesh_bh device "$radio" mode ap network lan ssid "$(mesh_saved main.backhaul_ssid)" hidden 1 \
			encryption psk2 key "$(mesh_saved main.backhaul_key)" multi_ap 1 wds 1 &&
		mesh_set "wireless.$(mesh_fronthaul 2g)" ieee80211k 1 bss_transition 1 &&
		mesh_set "wireless.$(mesh_fronthaul 5g)" ieee80211k 1 bss_transition 1 &&
		mesh_set "network.$bridge" stp 1 priority 4096 &&
		uci -q commit wireless && uci -q commit network ||
		{ uci -q revert wireless; uci -q revert network; rm -f "$MESH_RUN/forming"; return 1; }
	rm -f "$MESH_RUN/forming"
	[ ! -x /etc/init.d/usteer ] || { /etc/init.d/usteer enable; /etc/init.d/usteer start; } >/dev/null 2>&1
}

# Undo main_form. The caller reloads Wi-Fi, which also reloads the network. If it is
# interrupted or fails, the saved values stay and main_recover does it again. It fails
# before it changes anything if somebody else has staged changes.
main_teardown() {
	local bridge band section option
	mesh_saved main.backhaul_ssid >/dev/null || return 0
	main_unstaged || return 1
	! bridge=$(mesh_bridge) || mesh_set "network.$bridge" stp "$(mesh_saved main.saved_stp)" priority "$(mesh_saved main.saved_priority)"
	for band in 2g 5g; do
		# Sections without a name get another one from uci with every change.
		section=$(mesh_saved "main.saved_$band")
		[ -n "$section" ] && [ "$(uci -q get "wireless.$section")" = wifi-iface ] || section=$(mesh_fronthaul "$band") || continue
		for option in ieee80211k bss_transition; do
			mesh_set "wireless.$section" "$option" "$(mesh_saved "main.saved_${band}_$option")"
		done
	done
	! uci -q get wireless.mesh_bh >/dev/null || uci -q delete wireless.mesh_bh
	uci -q commit wireless && uci -q commit network || return 1
	[ -n "$(mesh_saved main.saved_usteer)" ] || [ ! -x /etc/init.d/usteer ] || { /etc/init.d/usteer disable; /etc/init.d/usteer stop; } >/dev/null 2>&1
	sync
	mesh_set tr3600_mesh.main backhaul_ssid '' backhaul_key '' dfs_home '' saved_usteer '' saved_stp '' saved_priority '' \
		saved_2g '' saved_2g_ieee80211k '' saved_2g_bss_transition '' saved_5g '' saved_5g_ieee80211k '' saved_5g_bss_transition '' &&
		uci -q commit tr3600_mesh || { uci -q revert tr3600_mesh; return 1; }
	rm -f "$MESH_RUN/lowered"
}

# Take the Wi-Fi for pairing away. It is only ever staged: netifd reads staged
# changes too, and they are gone after a restart. But anybody's "uci commit
# wireless" would save it.
main_unpair() {
	uci -q revert wireless.mesh_pair
	uci -q get wireless.mesh_pair >/dev/null || return 0
	main_unstaged && uci -q delete wireless.mesh_pair && uci -q commit wireless
}

# Remove what a pairing has left, and the mesh if it has no satellite. The caller has
# the lock. What has to wait for changes of somebody else is done at another time.
main_tidy() {
	local changed= lowered= status=0
	if [ -e "$MESH_RUN/forming" ]; then
		uci -q revert wireless
		uci -q revert network
		rm -f "$MESH_RUN/forming"
	fi
	if uci -q get wireless.mesh_pair >/dev/null; then
		main_unpair || status=1
		changed=1
	fi
	if mesh_saved main.backhaul_ssid >/dev/null && ! mesh_has_satellites; then
		lowered=$(dfs_leftover)
		main_teardown || { status=1; lowered=; }
		changed=1
	fi
	[ -z "$changed" ] || wifi reload
	# That leaves the radio on the channel it went to after a radar, and nothing would show it any more.
	[ -z "$lowered" ] || wifi up "$lowered"
	return $status
}

# Let the init script start or stop the daemon.
main_announce() { ubus call service event '{"type":"config.change","data":{"package":"tr3600_mesh"}}'; }

# For the init script: tidy up, unless a router is being added now.
main_recover() {
	uci -q get wireless.mesh_pair >/dev/null || [ -e "$MESH_RUN/forming" ] ||
		{ mesh_saved main.backhaul_ssid >/dev/null && ! mesh_has_satellites; } || return 0
	mesh_run_dir || return 1
	( flock -n 9 && ! main_pairing || exit 0
		main_tidy ) 9> "$MESH_RUN/pair.lock"
}

# Adding a router

# Does procd run a pairing?
main_pairing() {
	[ "$(ubus call service list "{\"name\":\"$MAIN_SERVICE\"}" 2>/dev/null |
		jsonfilter -q -e "@[\"$MAIN_SERVICE\"].instances.pair.running")" = true ]
}

# main_note <stage> <message>: tell the page how it goes.
main_note() {
	. /usr/share/libubox/jshn.sh
	json_init
	json_add_string stage "$1"
	json_add_string message "$2"
	fresh_note pair.json "$(json_dump)"
}

main_progress() {
	[ -e "$MESH_RUN/pair.json" ] || { echo '{}'; return 0; }
	! main_unfinished || (
		# While main_add has the lock, procd may not know of the pairing yet.
		flock -n 9 && ! main_pairing && main_unfinished || exit 0
		main_tidy
		! mesh_has_satellites || main_announce
		if main_listed; then main_note failed "$MAIN_KEPT"; else main_note failed '添加过程意外中断，请重试'; fi
	) 9> "$MESH_RUN/pair.lock"
	cat "$MESH_RUN/pair.json"
}

# Did the pairing that was killed save its satellite? An older section of the same
# router does not count, so this compares the time, too.
main_listed() {
	local id added
	read -r id added 2>/dev/null < "$MESH_RUN/adding" && [ -n "$added" ] && [ "$(mesh_saved "$id.added")" = "$added" ]
}

# Does the page still wait for the end of a pairing?
main_unfinished() { case "$(jsonfilter -q -i "$MESH_RUN/pair.json" -e '@.stage')" in pairing|provisioning) ;; *) return 1 ;; esac; }

# main_lock [descriptor]: wait a little for a lock. Most only have one for a moment.
main_lock() {
	local tries=5
	until flock -n "${1:-9}"; do
		tries=$((tries - 1))
		[ "$tries" -gt 0 ] || return 1
		sleep 1
	done
}

# main_start <bssid>: let procd run main_pair.
main_start() {
	. /usr/share/libubox/jshn.sh
	json_init
	json_add_string name "$MAIN_SERVICE"
	json_add_object instances
	json_add_object pair
	json_add_array command
	json_add_string '' /usr/libexec/tr3600-mesh
	json_add_string '' pair
	json_add_string '' "$1"
	json_close_array
	json_add_boolean stderr 1
	json_close_object
	json_close_object
	ubus call service set "$(json_dump)" >/dev/null
}

# Can satellites be added now? Says why not.
main_ready() {
	[ "$(mesh_state)" = standalone ] || { main_fail '本机不是主路由或尚未就绪，不能添加子路由'; return 1; }
	main_eligible && main_check
}

# main_add <bssid>: check whether that router can be added, and start with it in the background.
main_add() {
	local LC_ALL=C hex='[0-9a-f][0-9a-f]'
	case "$1" in $hex:$hex:$hex:$hex:$hex:$hex) ;; *) main_fail '路由器地址无效，请重新搜索'; return 1 ;; esac
	main_ready && mesh_run_dir || return 1
	(
		! main_pairing && main_lock && ! main_pairing || { main_fail "$MAIN_BUSY"; exit 1; }
		main_tidy && main_unstaged || exit 1
		rm -f "$MESH_RUN/adding"
		# The page takes what is noted after this for the outcome of this one.
		main_note pairing '正在准备回程 Wi-Fi，5G 设备会短暂断开' && main_start "$1" ||
			{ main_note failed '无法开始添加，请重试'; main_fail '无法开始添加，请重试'; exit 1; }
	) 9> "$MESH_RUN/pair.lock"
}

# The key by which the satellites know this router.
main_make_key() {
	[ ! -s "$MAIN_KEY" ] || return 0
	mkdir -p "$MAIN_HOME" && chmod 700 "$MAIN_HOME" && rm -f "$MAIN_KEY.new" &&
		( umask 077; dropbearkey -t ed25519 -f "$MAIN_KEY.new" ) >/dev/null 2>&1 && mv "$MAIN_KEY.new" "$MAIN_KEY" || return 1
	rm -f "$MAIN_KEY.new.pub"
	sync
}

# main_model <bssid>: as the last search found it, or a new one.
main_model() {
	local model
	model=$(awk -v bssid="$1" '$1 == bssid { print $3 }' "$MESH_RUN/found" 2>/dev/null)
	[ -n "$model" ] || model=$(main_nearby "$(mesh_ifname "$(mesh_fronthaul 5g)")" 2>/dev/null | awk -v bssid="$1" '$1 == bssid { print $3 }')
	[ -n "$model" ] && echo "$model"
}

# main_open_pairing <bssid> <token>: a Wi-Fi that invites this router and gives it the
# credentials of the backhaul by WPS. Not the user's own, as SAE has no WPS.
main_open_pairing() {
	local mark key
	mark=$(mesh_ie_hex "1;invite;$1;$2;$(main_country)") && key=$(main_random 32) && [ "${#key}" = 64 ] || return 1
	uci -q set wireless.mesh_pair=wifi-iface &&
		mesh_set wireless.mesh_pair device "$(mesh_radio 5g)" mode ap network lan ssid "TR-PAIR-$2" encryption psk2 key "${key%?}" \
			multi_ap 2 wps_pushbutton 1 multi_ap_backhaul_ssid "$(mesh_saved main.backhaul_ssid)" \
			multi_ap_backhaul_key "$(mesh_saved main.backhaul_key)" vendor_elements "$mark" &&
		wifi reload
}

# The two that wait set a variable of main_pair_steps instead of printing: in a
# subshell they would go on after procd has asked this process to stop.

# Wait for the interface, and set ifname. Channels with radar detection take a minute.
main_wait_ifname() {
	local radio end=$(($(fresh_uptime) + 180))
	radio=$(mesh_radio 5g)
	while :; do
		# While a reload is pending, this may be the interface of an earlier pairing.
		[ "$(ubus call network.wireless status 2>/dev/null | jsonfilter -q -e "@.$radio.pending")" != false ] || ! ifname=$(mesh_ifname mesh_pair) ||
			[ "$(ubus call "hostapd.$ifname" get_status 2>/dev/null | jsonfilter -q -e '@.status')" != ENABLED ] || return 0
		[ "$(fresh_uptime)" -lt "$end" ] || return 1
		sleep 2
	done
}

# main_wait_lease <token>: wait until the router is in the LAN and has proved that it is
# the one, and set lease and hostkey. Others may take its name before or after it.
main_wait_lease() {
	local end=$(($(fresh_uptime) + ${MESH_PAIR_TIMEOUT:-120})) late=
	until lease=$(main_lease name "meshjoin-$1") && hostkey=$(main_prove "${lease#* }"); do
		if [ "$(fresh_uptime)" -ge "$end" ]; then
			# With the credentials it still has to connect and to ask for an address.
			[ -z "$late" ] && [ "$(ubus call "hostapd.$ifname" wps_status 2>/dev/null | jsonfilter -q -e '@.last_wps_result')" = Success ] || return 1
			late=1
			end=$((end + 90))
		fi
		sleep 3
	done
}

# main_provision <id>: send the settings. An answer may get lost, or the router may be
# busy, so more than once; the address may change in between.
main_provision() {
	local payload wanted ip hostkey tries=5
	payload=$(main_payload "$1") && hostkey=$(mesh_saved "$1.hostkey") || return 1
	wanted=$(printf '%s\n' "$payload" | md5sum) && wanted="ok ${wanted%% *}"
	while :; do
		if ip=$(main_address "$1"); then
			main_sent=1
			[ "$(printf '%s\n' "$payload" | main_connect "$ip" "$hostkey" '/usr/libexec/tr3600-mesh apply')" != "$wanted" ] || { main_note_sent "$1" "${wanted#ok }"; return 0; }
		fi
		tries=$((tries - 1))
		[ "$tries" -gt 0 ] || return 1
		sleep 3
	done
}

# main_drop <id>: forget a router that did not take the settings. It may have, and only the
# answer was lost: then it has no time limit any more and must be told to leave. Fails if
# that is not certain; the router stays in the list, where it can be sent the settings later.
main_drop() {
	[ -z "$main_sent" ] || main_reset "$1" || return 1
	uci -q delete "tr3600_mesh.$1" && uci -q commit tr3600_mesh || { uci -q revert tr3600_mesh; return 1; }
	main_forget_notes "$1"
}

# The steps of adding a router. Sets main_reason if one of them fails.
main_pair_steps() {
	local id model name token ifname lease hostkey added
	main_reason='没有找到这台路由器，请重新搜索'
	model=$(main_model "$1") || return 1
	id=$(echo "$1" | tr -d ':')
	name="cudy-$model-${id#????????}"
	main_reason='无法保存组网设置，请重试'
	main_make_key && main_form && token=$(main_random 4) && [ "${#token}" = 8 ] && main_open_pairing "$1" "$token" || return 1
	main_reason='配对 Wi-Fi 没有启动，请检查 5G 设置后重试'
	main_wait_ifname && ubus call "hostapd.$ifname" wps_start >/dev/null || return 1
	main_note pairing '正在等待子路由连接，最长约 3 分钟'
	main_reason='子路由没有响应，请确认它已通电、在附近且没有登录过，然后重试。如果它已经开始加入，会自动恢复出厂，请约 7 分钟后再搜索'
	main_wait_lease "$token" || return 1
	# Before the settings: from then on it may be a satellite that waits for nobody, and
	# without this nothing would know of it after a power cut.
	main_reason='无法保存子路由，它将自动恢复，请几分钟后重试'
	added=$(date +%s)
	main_forget_notes "$id"
	# For main_listed, in case this is killed.
	fresh_note adding "$id $added" && uci -q set "tr3600_mesh.$id=satellite" &&
		mesh_set "tr3600_mesh.$id" bssid "$1" model "$model" name "$name" mac "${lease% *}" hostkey "$hostkey" added "$added" &&
		uci -q commit tr3600_mesh || return 1
	sync
	main_note_added "$id"
	main_kept=$MAIN_KEPT
	main_note provisioning '子路由已连接，正在发送设置'
	if ! main_provision "$id"; then
		! main_drop "$id" || main_kept=
		main_reason='设置没有发送成功，子路由将自动恢复，请几分钟后重试'
		return 1
	fi
	main_added=$name
}

# However the pairing ended.
main_pair_end() {
	trap '' TERM INT HUP
	trap - EXIT
	uci -q revert tr3600_mesh
	main_tidy
	! mesh_has_satellites || main_announce
	if [ -n "$main_added" ]; then
		main_note 'done' "已添加 $main_added"
	else
		main_note failed "${main_kept:-$main_reason}"
	fi
}

# main_pair <bssid>: the background part of main_add, run by procd.
main_pair() {
	mesh_run_dir && exec 9> "$MESH_RUN/pair.lock" || return 1
	# main_add is about to let go of it.
	main_lock || { main_fail 'another router is being added'; return 1; }
	main_added= main_kept= main_sent=
	main_reason='添加过程被中断，请重试'
	trap main_pair_end EXIT
	trap "main_reason='添加过程被中断，请重试'; exit 143" TERM INT HUP
	# What a script that was killed has left.
	uci -q revert tr3600_mesh
	main_pair_steps "$1"
}

# Keeping satellites in step

# The satellite with this id, or a message.
main_known() {
	local LC_ALL=C
	case "$1" in *[!0-9a-f]*) ;; ????????????) [ "$(mesh_saved "$1")" != satellite ] || return 0 ;; esac
	main_fail '没有这台子路由'
}

# Has somebody else staged changes in these configs? A pairing always has some.
main_staged() {
	local config
	for config in "$@"; do uci -q changes "$config"; done | grep -qv '^-\{0,1\}wireless\.mesh_pair'
}

# Forget what is noted about a satellite that is new or gone.
main_forget_notes() { rm -f "$MESH_RUN/$1.json" "$MESH_RUN/$1.sent" "$MESH_RUN/$1.added" "$MAIN_HOME/$1.ip"; }

# main_note_added <id>: as an uptime, as the clock may jump. After a restart main_missing
# counts from the start of this router anyway.
main_note_added() { fresh_note "$1.added" "$(fresh_uptime)"; }

# main_note_sent <id> <hash>: the satellite has saved these settings, but still has to put them into effect.
main_note_sent() { fresh_note "$1.sent" "$2 $(fresh_uptime)"; }

# main_waiting <id> <hash>: has it got them so recently that it may still be at that?
main_waiting() {
	local hash since
	read -r hash since 2>/dev/null < "$MESH_RUN/$1.sent" && [ "$hash" = "$2" ] && [ $(($(fresh_uptime) - since)) -lt 120 ]
}

# A report on stdin as the inside of a JSON object. It is from another router, so nothing
# is passed on that is not of the expected form. Fails if it is no report.
main_report() {
	local LC_ALL=C report name
	report=$(head -c 2049)
	[ "${#report}" -le 2048 ] || return 1
	for name in model hostname applied backhaul signal rx_rate tx_rate clients macs wired; do
		printf '%s=%s\n' "$name" "$(printf '%s\n' "$report" | jsonfilter -q -l 1 -e "@.$name" 2>/dev/null | head -n 1)"
	done | awk '
		function text(name, good) { return "\"" name "\":\"" (good ? got[name] : "") "\"," }
		function number(name) { return "\"" name "\":" (length(got[name]) <= 12 && got[name] ~ /^-?(0|[1-9][0-9]*)([.][0-9]+)?$/ ? got[name] : "null") }
		function addresses(value, part, n) {
			for (n = split(value, part, ","); n; n--) if (part[n] !~ /^[0-9a-f][0-9a-f](:[0-9a-f][0-9a-f])+$/ || length(part[n]) != 17) return ""
			return value
		}
		{ at = index($0, "="); got[substr($0, 1, at - 1)] = substr($0, at + 1) }
		END {
			if (got["backhaul"] !~ /^(wired|wireless)$/ || got["applied"] != "" && (length(got["applied"]) != 32 || got["applied"] ~ /[^0-9a-f]/)) exit 1
			print text("model", got["model"] ~ /^tr3[06]00$/) text("hostname", length(got["hostname"]) <= 63 && got["hostname"] !~ /[^A-Za-z0-9-]/) \
				text("applied", 1) text("backhaul", 1) number("signal") "," number("rx_rate") "," number("tx_rate") "," number("clients") ",\"macs\":\"" addresses(got["macs"]) "\",\"wired\":\"" addresses(got["wired"]) "\""
		}'
}

# main_silent <id>: keep the last report, but it is not there now.
main_silent() {
	local line
	line=$(cat "$MESH_RUN/$1.json" 2>/dev/null) && [ -n "$line" ] || return 0
	fresh_note "$1.json" "${line%%,*},\"online\":false,${line#*,*,}"
}

# main_visit <id>: tell a satellite the time, get its report, and send it the settings if it has others.
main_visit() {
	main_known "$1" && mesh_run_dir || return 1
	( main_lock 8 || { main_fail "$1: 正在与这台子路由通信，请稍后再试"; exit 1; }
		main_visit_steps "$1" ) 8> "$MESH_RUN/$1.lock"
}

main_visit_steps() {
	local ip report applied payload wanted answer main_limit=15
	if ! ip=$(main_address "$1") || ! report=$(main_ssh "$1" "/usr/libexec/tr3600-mesh report $(date +%s)" </dev/null 2>/dev/null | main_report); then
		main_silent "$1"
		main_fail "$1: 子路由没有响应"
		return 1
	fi
	# It may have been removed meanwhile.
	main_known "$1" || return 1
	fresh_note "$1.json" "{\"seen\":$(fresh_uptime),\"online\":true,$report}"
	# On the flash, so only if it is new.
	[ "$(cat "$MAIN_HOME/$1.ip" 2>/dev/null)" = "$ip" ] || { echo "$ip" > "$MAIN_HOME/$1.ip.new" && mv "$MAIN_HOME/$1.ip.new" "$MAIN_HOME/$1.ip"; }

	payload=$(main_payload "$1") && wanted=$(printf '%s\n' "$payload" | md5sum) && wanted=${wanted%% *} || return 1
	! main_staged wireless system || { main_fail "$1: $MAIN_PAUSED"; return 1; }
	applied=${report#*\"applied\":\"}
	applied=${applied%%\"*}
	[ "$applied" != "$wanted" ] || return 0
	# Without a hash, either it is about to use what it has got, or it never got anything.
	[ -n "$applied" ] || ! main_waiting "$1" "$wanted" || return 0
	# Somebody may have saved changes while the values were read one after the other.
	[ "$(main_payload "$1")" = "$payload" ] && ! main_staged wireless system || { main_fail "$1: 设置正在变化，稍后同步"; return 1; }
	main_limit=30
	answer=$(printf '%s\n' "$payload" | main_ssh "$1" '/usr/libexec/tr3600-mesh apply' 2>&1 | head -c 200 | LC_ALL=C tr -cd ' -~')
	case "$answer" in
		*"ok $wanted"*) main_note_sent "$1" "$wanted" ;;
		*) main_fail "$1: 设置没有发送成功，稍后会自动重试：$answer" ;;
	esac
}

# main_sync [id]: visit one satellite, or all at once, so that none has to wait for another.
main_sync() {
	local id pid pids= status=0
	[ -z "$1" ] || { main_visit "$1"; return; }
	for id in $(mesh_satellites); do
		main_visit "$id" &
		pids="$pids $!"
	done
	for pid in $pids; do wait "$pid" || status=1; done
	return $status
}

# What satellites need, and a restored backup or a change by hand may have taken away.
main_upkeep() {
	if [ -x /etc/init.d/usteer ]; then
		/etc/init.d/usteer enabled || /etc/init.d/usteer enable
		/etc/init.d/usteer running || /etc/init.d/usteer start
	fi >/dev/null 2>&1
	# Left by a daemon that was stopped during a visit. A connection takes half a minute at most.
	find "$MESH_RUN" -name 'ssh.*' -mmin +5 -exec rm -rf {} + 2>/dev/null
	uci -q get wireless.mesh_bh >/dev/null || ! mesh_saved main.backhaul_ssid >/dev/null || (
		flock -n 9 && ! main_pairing && main_unstaged && main_form && wifi reload
	) 9> "$MESH_RUN/pair.lock"
}

# Put what went wrong in a round into the log, unless it was the same the last time.
main_complain() {
	sort "$MESH_RUN/problems.new" > "$MESH_RUN/problems.now"
	cmp -s "$MESH_RUN/problems.now" "$MESH_RUN/problems" || cat "$MESH_RUN/problems.now" >&2
	mv "$MESH_RUN/problems.now" "$MESH_RUN/problems"
	rm -f "$MESH_RUN/problems.new"
}

# The daemon of a main router. It has nothing to do without satellites. The init script
# starts it again after a change of the settings, so the first round is at once.
main_loop() {
	local round=0 failed
	mesh_run_dir || return 1
	while mesh_has_satellites; do
		failed=
		{ main_upkeep; main_sync || failed=1; } 2> "$MESH_RUN/problems.new"
		main_complain
		! type dfs_check >/dev/null 2>&1 || dfs_check
		[ -z "$MESH_LOOP_ONCE" ] || return 0
		round=$((round + 1))
		# After a change Wi-Fi starts again, here or there, and nobody answers for a moment.
		if [ -n "$failed" ] && [ "$round" -lt 5 ]; then sleep 15; else sleep 60; fi
	done
}

# Showing and managing them

# A string as JSON.
main_quote() { printf '"%s"' "$(printf '%s' "$1" | LC_ALL=C tr -d '\000-\037' | LC_ALL=C sed 's/[\\"]/\\&/g')"; }

# main_show <id>: a satellite as JSON, from its last report. Asking it would take too long.
main_show() {
	local LC_ALL=C name ip model line seen online=false age=null rest
	name=$(mesh_saved "$1.name")
	model=$(mesh_saved "$1.model")
	case "$model" in tr3600|tr3000) ;; *) model= ;; esac
	ip=$(main_address "$1")
	rest="\"model\":\"$model\",\"hostname\":\"\",\"applied\":\"\",\"backhaul\":null,\"signal\":null,\"rx_rate\":null,\"tx_rate\":null,\"clients\":null}"
	line=$(cat "$MESH_RUN/$1.json" 2>/dev/null)
	if [ -n "$line" ]; then
		seen=${line%%,*}
		age=$(($(fresh_uptime) - ${seen#*:}))
		rest=${line#*,*,}
		# If the daemon does not run, nobody knows.
		case "$line" in *,\"online\":true,*) [ "$age" -gt 180 ] || online=true ;; esac
	fi
	printf '{"id":"%s","name":%s,"ip":"%s","online":%s,"age":%s,%s' "$1" "$(main_quote "${name:-$1}")" "$ip" "$online" "$age" "$rest"
}

# What to do about satellites that have not answered for a quarter of an hour. One may be
# away for good if this router now uses a channel that the country it had does not allow.
main_missing() {
	local id line since added now names=
	now=$(fresh_uptime)
	for id in $(mesh_satellites); do
		# Without a report, the time since it was added counts, or since the start of this router.
		line=$(cat "$MESH_RUN/$id.json" 2>/dev/null)
		since=${line%%,*}
		since=${since#*:}
		added=$(cat "$MESH_RUN/$id.added" 2>/dev/null)
		[ $((now - ${since:-${added:-0}})) -ge 900 ] || continue
		line=$(mesh_saved "$id.name")
		names="$names${names:+、}${line:-$id}"
	done
	[ -z "$names" ] || echo "$names 长时间离线。请确认它已通电；若主路由改过国家代码或信道，请用网线把它接到主路由，它会自动取得新设置"
}

# For the page, which asks all the time. A satellite tells who its main router is and
# how it is connected. "age" is the number of seconds since a satellite answered.
main_status() {
	local role message= eligible=false dfs='{"downgraded":false,"home":"","auto":false}' id comma= own=
	role=$(mesh_state)
	if [ "$role" = standalone ]; then
		! mesh_has_satellites || role=main
		if ! message=$(main_ready 2>&1); then
			:
		elif main_staged wireless network; then
			message=$(main_unstaged 2>&1)
		else
			eligible=true
			if [ "$role" != main ]; then
				:
			elif main_staged system; then
				message=$MAIN_PAUSED
			else
				message=$(main_missing)
			fi
		fi
		! type dfs_status >/dev/null 2>&1 || dfs=$(dfs_status)
	elif [ "$role" = satellite ]; then
		own=$(satellite_report | main_report) && own=",$own"
		own=",\"main_name\":$(main_quote "$(mesh_saved link.main_name)"),\"main_ip\":$(main_quote "$(mesh_saved link.main_ip)")$own"
	fi
	printf '{"role":%s,"eligible":%s,"message":%s,"dfs":%s%s,"satellites":[' "$(main_quote "$role")" "$eligible" "$(main_quote "$message")" "$dfs" "$own"
	[ "$role" != main ] || for id in $(mesh_satellites); do
		printf '%s' "$comma"
		main_show "$id"
		comma=,
	done
	echo ']}'
}

# main_reset <id>: back to a fresh router. Fails unless it says that it is done.
main_reset() { [ "$(main_ssh "$1" '/usr/libexec/tr3600-mesh leave' </dev/null 2>/dev/null)" = ok ]; }

main_reboot() {
	main_known "$1" || return 1
	# Later, as the answer has to get out first.
	main_ssh "$1" '( sleep 1; reboot ) </dev/null >/dev/null 2>&1 &' </dev/null 2>/dev/null || main_fail '子路由没有响应，无法重启'
}

# main_remove <id>: reset a satellite and take it off the list.
main_remove() { main_dismiss "$1" reset; }

# main_forget <id>: only take it off the list.
main_forget() { main_dismiss "$1"; }

# main_dismiss <id> [reset]: the last one takes the mesh with it.
main_dismiss() {
	main_known "$1" && mesh_run_dir || return 1
	(
		! main_pairing && main_lock && ! main_pairing || { main_fail "$MAIN_BUSY"; exit 1; }
		main_known "$1" || exit 1
		# The end of the mesh has to wait for changes of somebody else, and then so does all of this.
		[ "$(mesh_satellites)" != "$1" ] || { main_tidy && main_unstaged; } || exit 1
		if [ "$2" = reset ]; then
			# No settings may arrive in the middle of a reset.
			main_lock 8 || { main_fail '这台子路由正忙或没有响应，请稍后再试；若它一直离线，请改用“忘记”'; exit 1; }
			main_reset "$1" ||
				{ main_fail '子路由没有确认恢复出厂，因此没有移除。若它已离线，请改用“忘记”，之后按它的复位键恢复出厂'; exit 1; }
		fi
		uci -q revert tr3600_mesh
		uci -q delete "tr3600_mesh.$1" && uci -q commit tr3600_mesh ||
			{ uci -q revert tr3600_mesh; main_fail '无法保存设置，子路由仍在列表中，请稍后用“忘记”移除它'; exit 1; }
		sync
		main_forget_notes "$1"
		status=0
		main_tidy || status=1
		main_announce
		[ "$status" = 0 ] || main_fail '子路由已移除，但回程 Wi-Fi 还没有撤掉。处理上面的问题后，重启路由器即可自动完成'
	) 8> "$MESH_RUN/$1.lock" 9> "$MESH_RUN/pair.lock"
}
