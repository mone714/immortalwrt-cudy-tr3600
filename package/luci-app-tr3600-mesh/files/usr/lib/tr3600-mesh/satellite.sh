# A router that belongs to a mesh: an access point whose settings come from the
# main router. Needs common.sh and fresh.sh; sourced, not run.

# What would compete with the main router, or needs to be one.
SATELLITE_OFF='openclash tr3600-failover quickstart startdhns ddns adguardhome https-dns-proxy tailscale tailscale-settings zerotier odhcpd'

# The payload of the main router: these keys in this order.
SATELLITE_KEYS=' version main_id main_name main_pubkey hostname root_hash country backhaul_ssid backhaul_key fh_2g_ssid fh_2g_encryption fh_2g_key fh_2g_hidden fh_5g_ssid fh_5g_encryption fh_5g_key fh_5g_hidden'

satellite_fail() {
	echo "tr3600-mesh: $1" >&2
	return 1
}

# Forget what is staged but not committed.
satellite_revert() {
	local config
	for config in "$@"; do uci -q revert "$config"; done
	return 1
}

# satellite_convert <token> <country>: turn a fresh router into an access point
# that waits for the credentials of the backhaul. May be run again after it was
# interrupted. The state comes first, so that from then on a time limit applies, and
# Wi-Fi last, so that mesh_bh_sta stands for the whole.
satellite_convert() {
	local radio bridge ports name device option bssid
	radio=$(mesh_radio 5g) && bridge=$(mesh_bridge) || { satellite_fail 'there is no 5 GHz radio or no bridge'; return 1; }
	if [ "$(mesh_state)" != joining ]; then
		# Kept, as the interface may get another address next to that of the backhaul.
		bssid=$(fresh_bssid) || { satellite_fail 'the 5 GHz Wi-Fi is not up'; return 1; }
		uci -q get tr3600_mesh.node >/dev/null || uci -q set tr3600_mesh.node=node
		mesh_set tr3600_mesh.node bssid "$bssid" joining_since "$(date +%s)" state joining && uci -q commit tr3600_mesh ||
			{ satellite_revert tr3600_mesh; return 1; }
	fi

	for name in $SATELLITE_OFF; do
		[ -x "/etc/init.d/$name" ] || continue
		"/etc/init.d/$name" disable
		"/etc/init.d/$name" stop
	done >/dev/null 2>&1

	# The port first: once wan is gone, nothing tells which one it was.
	for name in wan wan6; do
		device=$(uci -q get "network.$name.device")
		ports=$(uci -q get "network.$bridge.ports")
		case "$device" in ''|@*) continue ;; esac
		case " $ports " in *" $device "*) ;; *) uci -q add_list "network.$bridge.ports=$device" || return 1 ;; esac
	done
	for name in wan wan6; do
		! uci -q get "network.$name" >/dev/null || uci -q delete "network.$name" || return 1
	done
	# With DHCP, ipaddr would be the address to ask for.
	for option in ipaddr netmask gateway broadcast dns ip6assign ip6addr; do
		uci -q delete "network.lan.$option"
	done
	mesh_set network.lan proto dhcp hostname "meshjoin-$1" && mesh_set "network.$bridge" stp 1 || return 1
	uci -q get dhcp.lan >/dev/null || uci -q set dhcp.lan=dhcp || return 1
	mesh_set dhcp.lan interface lan ignore 1 dhcpv6 disabled ra disabled &&
		uci -q commit network && uci -q commit dhcp || return 1

	uci -q set wireless.mesh_bh_sta=wifi-iface &&
		mesh_set wireless.mesh_bh_sta device "$radio" mode sta network lan multi_ap 1 encryption wps &&
		mesh_set "wireless.$radio" background_radar 1 || return 1
	# Without a password yet, these would open the LAN of the main router to anybody.
	for name in $(mesh_sections wifi-iface); do
		case "$name" in mesh_*) continue ;; esac
		case "$(uci -q get "wireless.$name.mode")" in
			''|ap) mesh_set "wireless.$name" disabled 1 || return 1 ;;
		esac
	done
	if [ "$2" != 00 ]; then
		# The main router may use a channel that is only allowed in its country.
		for name in 2g 5g; do
			radio=$(mesh_radio "$name") || continue
			mesh_set "wireless.$radio" country "$2" || return 1
		done
	fi
	uci -q commit wireless
}

# satellite_credentials <ssid> <key>: connect to the backhaul of the main router.
satellite_credentials() {
	[ -n "$1" ] && [ -n "$2" ] || return 1
	# The name last: for a daemon that starts after an interruption it stands for the whole.
	mesh_set wireless.mesh_bh_sta key "$2" encryption psk2 wds 1 multi_ap 1 ssid "$1" && uci -q commit wireless ||
		{ satellite_revert wireless; return 1; }
	wifi reload
}

# satellite_received <interface>: use the first event on stdin that has credentials for it.
satellite_received() {
	local event ssid key
	while IFS= read -r event; do
		[ "$(printf '%s\n' "$event" | jsonfilter -q -e '@.wps_credentials.ifname')" = "$1" ] || continue
		# The backhaul has a password, so this is from somebody else.
		[ "$(printf '%s\n' "$event" | jsonfilter -q -e '@.wps_credentials.encryption')" = psk2 ] || continue
		ssid=$(printf '%s\n' "$event" | jsonfilter -q -e '@.wps_credentials.ssid')
		key=$(printf '%s\n' "$event" | jsonfilter -q -e '@.wps_credentials.key')
		# A line break would end up as another line in the configuration of the supplicant.
		case "$ssid$key" in *'
'*) continue ;; esac
		satellite_credentials "$ssid" "$key" && return 0
	done
	return 1
}

# One round of WPS. Fails if there are no credentials after it. The supplicant
# reports them only as an event, so somebody has to listen before WPS starts.
satellite_pair() {
	local ifname radio events="$MESH_RUN/credentials" listener end alive status=1
	# It takes a while until the interface is there, and a reload would end WPS.
	ifname=$(mesh_ifname mesh_bh_sta) && radio=$(mesh_radio 5g) || return 1
	[ "$(ubus call network.wireless status 2>/dev/null | jsonfilter -q -e "@.$radio.pending")" = false ] || return 1
	mesh_run_dir && rm -f "$events" && ( umask 077; : > "$events" ) || return 1
	ubus -S -t 130 listen wps_credentials > "$events" 2>/dev/null &
	listener=$!
	trap 'kill "$listener" 2>/dev/null; wait "$listener" 2>/dev/null; rm -f "$events"; exit 143' TERM INT HUP
	end=$(($(fresh_uptime) + 130))
	sleep 1
	# It says 0 whatever comes of it, but anything else means that WPS does not run.
	if ubus -t 5 call "wpa_supplicant.$ifname" wps_start '{"multi_ap":true}' >/dev/null 2>&1; then
		while :; do
			alive=1
			kill -0 "$listener" 2>/dev/null || alive=
			if satellite_received "$ifname" < "$events"; then
				status=0
				break
			fi
			[ -n "$alive" ] && [ "$(fresh_uptime)" -lt "$end" ] && [ "$(mesh_state)" = joining ] && ! fresh_expired || break
			sleep 1
		done
	fi
	kill "$listener" 2>/dev/null
	wait "$listener" 2>/dev/null
	trap - TERM INT HUP
	rm -f "$events"
	return $status
}

# Settings are saved but not all in effect: "reload" until the daemon starts on
# it, "reloading" until it is done. Both are gone after a restart, like the need for them.
satellite_pending() { [ -e "$MESH_RUN/reload" ] || [ -e "$MESH_RUN/reloading" ]; }

# Put saved settings into effect. A daemon that is killed in the middle leaves the
# note, and the next one does it again.
satellite_reload() {
	satellite_pending || return 0
	# Not while satellite_apply is at work: it leaves the note before it has saved everything.
	( flock -n 9 || exit 1
		[ ! -e "$MESH_RUN/reload" ] || mv "$MESH_RUN/reload" "$MESH_RUN/reloading" ) 9> "$MESH_RUN/lock" || return 0
	# The answer to the main router has to get out first: its connection goes away now.
	sleep 2
	reload_config
	# It may take a while to start, so not before the rest.
	[ ! -x /etc/init.d/usteer ] || /etc/init.d/usteer start
	rm -f "$MESH_RUN/reloading"
}

# The daemon of a satellite. It does the reload because procd starts it again
# whatever happens, while everything that began in an SSH session, setsid or not, is
# killed with the cgroup of dropbear when that stops, as it does when the LAN goes down.
satellite_loop() {
	local round=0 lost=0 world=0
	while [ "$(mesh_state)" = satellite ]; do
		satellite_reload
		round=$((round + 1))
		[ $((round % 12)) -ne 0 ] || satellite_search
		# hostapd sets the saved country again when the backhaul comes back.
		[ "$world" -eq 0 ] || iw reg set 00 2>/dev/null
		sleep 5
	done
}

# The main router was here: it asks every minute, and only it has the key for that.
satellite_contact() { [ -z "$SSH_CLIENT" ] || fresh_note contact "$(fresh_uptime)"; }

# Once a minute: is the main router still there? It may just be off or not answer a ping,
# so nothing here may disturb the devices that use this router: no reload of Wi-Fi, and
# the bridge stays up. After about 5, 15 and 60 minutes, then once an hour, do what helps
# if its settings changed while this one could not get them.
# Uses the variables lost and world of satellite_loop.
satellite_search() {
	local contact server ifname
	[ "$world" -eq 0 ] || world=$((world - 1))
	contact=$(cat "$MESH_RUN/contact" 2>/dev/null)
	server=$(ubus call network.interface.lan status 2>/dev/null | jsonfilter -q -e '@.data.dhcpserver')
	if [ -n "$contact" ] && [ $(($(fresh_uptime) - contact)) -lt 180 ]; then
		lost=0
		world=0
	elif [ -n "$server" ] && ping -c 1 -W 2 "$server" >/dev/null 2>&1; then
		lost=0
	else
		lost=$((lost + 1))
		if [ "$lost" -eq 5 ] || [ "$lost" -eq 15 ] || [ $((lost % 60)) -eq 0 ]; then
			# It may have another address now. If the old one does not answer, udhcpc drops the
			# lease within a minute and asks anybody. Without a lease it does so all the time.
			[ -z "$server" ] || ubus call network.interface renew '{"interface":"lan"}' >/dev/null 2>&1
			ifname=$(mesh_ifname mesh_bh_sta) && iw dev "$ifname" link 2>/dev/null | grep -q '^Connected' || satellite_listen
		fi
	fi
	[ "$world" -gt 0 ] || satellite_home
}

# The main router may use a channel now that the country here does not allow. For some
# minutes tell the kernel that the country is unknown: then the backhaul client, which
# searches all the time, may at least listen on all channels.
satellite_listen() {
	[ -n "$(uci -q get "wireless.$(mesh_radio 5g).country")" ] || return 0
	# The kernel would stop an access point on these channels.
	! iw dev 2>/dev/null | grep -q 'channel 1[234] ' || return 0
	: > "$MESH_RUN/world"
	world=4
}

# Back to the saved country, which may be a new one.
satellite_home() {
	local country
	[ -e "$MESH_RUN/world" ] || return 0
	country=$(uci -q get "wireless.$(mesh_radio 5g).country")
	[ -z "$country" ] || iw reg set "$country" 2>/dev/null
	rm -f "$MESH_RUN/world"
}

# Do not claim to have the settings of the last time any more.
satellite_unapplied() {
	[ -n "$(mesh_saved link.applied)" ] || return 0
	uci -q delete tr3600_mesh.link.applied && uci -q commit tr3600_mesh || satellite_revert tr3600_mesh
}

# satellite_proof <nonce>: show the main router that this is the router that did WPS
# with it. Only while it waits for the settings, and once it can.
satellite_proof() {
	local LC_ALL=C ssid key
	case "$1" in *[!0-9a-f]*) satellite_fail 'the nonce is not valid'; return 1 ;; esac
	[ "${#1}" = 32 ] || { satellite_fail 'the nonce is not valid'; return 1; }
	[ "$(mesh_state)" = joining ] && ssid=$(uci -q get wireless.mesh_bh_sta.ssid) && key=$(uci -q get wireless.mesh_bh_sta.key) ||
		{ satellite_fail 'this router has no credentials to prove'; return 1; }
	mesh_proof "$1" "$ssid" "$key"
}

# Take over the settings on stdin and print "ok <hash>". Nothing changes unless all
# of them are fine. An access point that has them already reloads nothing.
satellite_apply() {
	local payload="$MESH_RUN/payload.$$" keys=/etc/dropbear/authorized_keys.new shadow=/etc/shadow.mesh tries=5 status
	mesh_run_dir || return 1
	satellite_contact
	( umask 077; cat > "$payload" ) || { rm -f "$payload"; return 1; }
	# One at a time. The lock goes away with this process, however it ends.
	exec 9> "$MESH_RUN/lock"
	until flock -n 9; do
		tries=$((tries - 1))
		[ "$tries" -gt 0 ] || { rm -f "$payload"; satellite_fail 'other settings are being applied'; return 1; }
		sleep 1
	done
	# What one that was killed has left.
	uci -q revert tr3600_mesh
	case "$(mesh_state)" in
		joining|satellite) satellite_take; status=$? ;;
		*) satellite_fail 'this router is not in a mesh'; status=1 ;;
	esac
	rm -f "$payload" "$keys" "$shadow"
	return $status
}

# The work of satellite_apply, with its names of files.
satellite_take() {
	local LC_ALL=C line key value seen= hash ip radio2 radio5 band2 band5 changed='usteer system network wireless' config
	local version main_id main_name main_pubkey hostname root_hash country backhaul_ssid backhaul_key
	local ssid2 encryption2 key2 hidden2 ssid5 encryption5 key5 hidden5
	while IFS= read -r line; do
		case "$line" in *=*) ;; *) satellite_fail 'a line of the settings has no value'; return 1 ;; esac
		key=${line%%=*}
		value=${line#*=}
		seen="$seen $key"
		case "$key" in
			version) version=$value ;;
			main_id) main_id=$value ;;
			main_name) main_name=$value ;;
			main_pubkey) main_pubkey=$value ;;
			hostname) hostname=$value ;;
			root_hash) root_hash=$value ;;
			country) country=$value ;;
			backhaul_ssid) backhaul_ssid=$value ;;
			backhaul_key) backhaul_key=$value ;;
			fh_2g_ssid) ssid2=$value ;;
			fh_2g_encryption) encryption2=$value ;;
			fh_2g_key) key2=$value ;;
			fh_2g_hidden) hidden2=$value ;;
			fh_5g_ssid) ssid5=$value ;;
			fh_5g_encryption) encryption5=$value ;;
			fh_5g_key) key5=$value ;;
			fh_5g_hidden) hidden5=$value ;;
			*) satellite_fail 'the settings have an unknown key'; return 1 ;;
		esac
	done < "$payload"
	# The end of a connection that broke has no line break.
	[ -z "$line" ] && [ "$seen" = "$SATELLITE_KEYS" ] && [ "$version" = 1 ] ||
		{ satellite_fail 'the settings are incomplete or of another version'; return 1; }

	[ -n "$main_id" ] || { satellite_fail 'main_id is not valid'; return 1; }
	case "$main_pubkey" in 'ssh-ed25519 AAAA'*) ;; *) satellite_fail 'main_pubkey is not valid'; return 1 ;; esac
	case "$hostname" in ''|-*|*[!A-Za-z0-9-]*) satellite_fail 'hostname is not valid'; return 1 ;; esac
	[ "${#hostname}" -le 63 ] || { satellite_fail 'hostname is not valid'; return 1; }
	# Empty if the main router has no password either.
	case "$root_hash" in *[!A-Za-z0-9./\$=,*!_-]*) satellite_fail 'root_hash is not valid'; return 1 ;; esac
	case "$country" in 00|[A-Z][A-Z]) ;; *) satellite_fail 'country is not valid'; return 1 ;; esac
	mesh_network "$backhaul_ssid" psk2 "$backhaul_key" 1 && [ "${#backhaul_key}" -ge 8 ] && [ "${#backhaul_key}" -le 64 ] ||
		{ satellite_fail 'the backhaul is not valid'; return 1; }
	mesh_network "$ssid2" "$encryption2" "$key2" "$hidden2" || { satellite_fail 'the Wi-Fi of 2.4 GHz is not valid'; return 1; }
	mesh_network "$ssid5" "$encryption5" "$key5" "$hidden5" || { satellite_fail 'the Wi-Fi of 5 GHz is not valid'; return 1; }

	hash=$(md5sum < "$payload") && hash=${hash%% *} && [ "${#hash}" -eq 32 ] || return 1
	ip=${SSH_CLIENT%% *}
	case "$ip" in ''|*[!0-9.]*) ip=$(ubus call network.interface.lan status 2>/dev/null | jsonfilter -q -e '@.data.dhcpserver') ;; esac

	if [ "$(mesh_state)" = satellite ] && [ "$(mesh_saved link.applied)" = "$hash" ]; then
		if [ -n "$ip" ] && [ "$(uci -q get tr3600_mesh.link.main_ip)" != "$ip" ]; then
			uci -q set "tr3600_mesh.link.main_ip=$ip" && uci -q commit tr3600_mesh || satellite_revert tr3600_mesh
		fi
		echo "ok $hash"
		return 0
	fi

	radio2=$(mesh_radio 2g) && radio5=$(mesh_radio 5g) && band2=$(mesh_fronthaul 2g) && band5=$(mesh_fronthaul 5g) &&
		uci -q get wireless.mesh_bh_sta >/dev/null && uci -q get network.lan >/dev/null &&
		uci -q get 'system.@system[0]' >/dev/null && uci -q get 'usteer.@usteer[0]' >/dev/null && grep -q '^root:[^:]*:' /etc/shadow ||
		{ satellite_fail 'this router lacks a part that the settings are for'; return 1; }
	( umask 077
		# Without a command that would have the hash in its arguments.
		printf '%s\n' "$main_pubkey" > "$keys" && while IFS= read -r line || [ -n "$line" ]; do
			case "$line" in root:*:*) line=${line#root:}; line="root:$root_hash:${line#*:}" ;; esac
			printf '%s\n' "$line" || exit 1
		done < /etc/shadow > "$shadow" ) || return 1

	[ "$country" != 00 ] || country=
	mesh_set 'usteer.@usteer[0]' network lan &&
		mesh_set 'system.@system[0]' hostname "$hostname" &&
		mesh_set network.lan hostname "$hostname" &&
		mesh_set "wireless.$radio2" country "$country" &&
		mesh_set "wireless.$radio5" country "$country" &&
		mesh_set "wireless.$band2" ssid "$ssid2" encryption "$encryption2" key "$key2" hidden "${hidden2:-0}" disabled '' ieee80211k 1 bss_transition 1 &&
		mesh_set "wireless.$band5" ssid "$ssid5" encryption "$encryption5" key "$key5" hidden "${hidden5:-0}" disabled '' ieee80211k 1 bss_transition 1 &&
		mesh_set wireless.mesh_bh_sta ssid "$backhaul_ssid" key "$backhaul_key" encryption psk2 wds 1 multi_ap 1 ||
		{ satellite_revert $changed; return 1; }
	# If this is interrupted, neither the old settings nor the new ones are complete.
	satellite_unapplied || { satellite_revert $changed; return 1; }
	# The key before the password, as without either the main router could not come back.
	mv "$keys" /etc/dropbear/authorized_keys && mv "$shadow" /etc/shadow || { satellite_revert $changed; return 1; }
	# uci writes its files through to the flash. These must not be older than those.
	sync
	for config in $changed; do
		uci -q commit "$config" || { satellite_revert $changed; return 1; }
	done
	[ ! -x /etc/init.d/usteer ] || /etc/init.d/usteer enable
	# The state and the hash last, and only when all the rest is saved: until then a
	# satellite in the making still resets itself, and the main router sends the settings
	# again. The note before them, so that there is no moment in which they lack it.
	: > "$MESH_RUN/reload" && uci -q set tr3600_mesh.link=link &&
		mesh_set tr3600_mesh.link main_id "$main_id" main_name "$main_name" main_ip "$ip" applied "$hash" &&
		mesh_set tr3600_mesh.node joining_since '' state satellite && uci -q commit tr3600_mesh ||
		{ satellite_revert tr3600_mesh; return 1; }
	sync
	echo "ok $hash"
	return 0
}

# satellite_number <name>: a value of "iw link" on stdin, or null.
satellite_number() {
	local number
	number=$(sed -n "s/^[[:space:]]*$1: \(-\{0,1\}[0-9][0-9.]*\) .*/\1/p" | head -n 1)
	echo "${number:-null}"
}

# What the main router shows about this one, as JSON. "applied" is empty while
# saved settings are not in effect yet.
satellite_report() {
	local section ifname last= clients=0 count band backhaul=wired link= applied
	satellite_contact
	# In this order: the note is there before the hash is saved.
	applied=$(mesh_saved link.applied)
	! satellite_pending || applied=
	for band in 2g 5g; do
		section=$(mesh_fronthaul "$band") && ifname=$(mesh_ifname "$section") || continue
		[ "$ifname" != "$last" ] || continue
		last=$ifname
		count=$(iw dev "$ifname" station dump 2>/dev/null | grep -c '^Station ')
		clients=$((clients + count))
	done
	if ifname=$(mesh_ifname mesh_bh_sta); then
		link=$(iw dev "$ifname" link 2>/dev/null)
		# The bridge blocks it (4) while a cable leads to the main router. The question
		# got here, so if not over this port, then over a cable.
		[ "$(cat "/sys/class/net/$ifname/brport/state" 2>/dev/null)" != 3 ] || backhaul=wireless
	fi
	printf '{"id":"%s","model":"%s","hostname":"%s","applied":"%s","backhaul":"%s","signal":%s,"rx_rate":%s,"tx_rate":%s,"clients":%s}\n' \
		"$(uci -q get tr3600_mesh.node.bssid | tr -d ':')" "$(mesh_model)" "$(uci -q get 'system.@system[0].hostname' | sed 's/[\\"]/\\&/g')" "$applied" "$backhaul" \
		"$(printf '%s\n' "$link" | satellite_number signal)" "$(printf '%s\n' "$link" | satellite_number 'rx bitrate')" \
		"$(printf '%s\n' "$link" | satellite_number 'tx bitrate')" "$clients"
}

# Back to a fresh router. Never for one that is not in a mesh: it would lose the settings of its owner.
satellite_leave() {
	case "$(mesh_state)" in joining|satellite) ;; *) satellite_fail 'this router is not in a mesh'; return 1 ;; esac
	# The main router forgets this one if this succeeds.
	firstboot -y || { satellite_fail 'the factory reset failed'; return 1; }
	# Before the restart, which may cut the connection before the exit status is sent.
	echo ok
	reboot
}
