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

# Keep the services above off, now ("stop") or from the first start of a new image on.
# The network wizard needs more, as its pages in LuCI start it again: its DHCP helper is
# for a router that gets the address of its LAN from another one, as this one does, and
# keeps it running.
satellite_services_off() {
	local name
	for name in $SATELLITE_OFF; do
		[ -x "/etc/init.d/$name" ] || continue
		"/etc/init.d/$name" disable
		# One that hangs must not hold up the time limit of joining.
		[ "$1" != stop ] || timeout 20 "/etc/init.d/$name" stop
	done >/dev/null 2>&1
	uci -q get quickstart.main >/dev/null || return 0
	mesh_set quickstart.main disable_dhns 1 && uci -q commit quickstart || satellite_revert quickstart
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

	satellite_services_off stop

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
		# With it the access point would start on another channel than the backhaul, or not at all.
		mesh_set "wireless.$radio" background_radar '' || return 1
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
	# LuCI keeps its menu here until a restart, also what a page for the login has made of the
	# state before. With it nobody would see that this is a satellite now.
	rm -f /tmp/luci-indexcache.*
	reload_config
	# It may take a while to start, so not before the rest.
	[ ! -x /etc/init.d/usteer ] || /etc/init.d/usteer start
	rm -f "$MESH_RUN/reloading"
}

# The daemon of a satellite. It does the reload because procd starts it again
# whatever happens, while everything that began in an SSH session, setsid or not, is
# killed with the cgroup of dropbear when that stops, as it does when the LAN goes down.
satellite_loop() {
	local round=0 silent=0 cabled= patience=120 out= ports= pulled=0 quiet=
	while [ "$(mesh_state)" = satellite ]; do
		satellite_reload
		satellite_backhaul
		round=$((round + 1))
		[ $((round % 12)) -ne 0 ] || satellite_address
		sleep 5
	done
}

# The main router was here: it asks every minute, and only it has the key for that.
satellite_contact() { [ -z "$SSH_CLIENT" ] || fresh_note contact "$(fresh_uptime)"; }

# Once a minute: has the main router got another address in the LAN? The bridge stays up
# when the backhaul comes back, so the old lease would be kept for hours. The sign is a
# connected backhaul on which the main router has not asked for 180 seconds and then nobody
# is at the old address for three minutes. While the main router is off there is no
# connection, and this one keeps its address.
# Uses the variable silent of satellite_loop.
satellite_address() {
	local contact server ifname
	contact=$(cat "$MESH_RUN/contact" 2>/dev/null)
	if { [ -n "$contact" ] && [ $(($(fresh_uptime) - contact)) -lt 180 ]; } ||
		! ifname=$(mesh_ifname mesh_bh_sta) || ! iw dev "$ifname" link 2>/dev/null | grep -q '^Connected' ||
		! server=$(ubus call network.interface.lan status 2>/dev/null | jsonfilter -q -e '@.data.dhcpserver') ||
		ping -c 1 -W 2 "$server" >/dev/null 2>&1; then
		silent=0
		return 0
	fi
	silent=$((silent + 1))
	# If the old server does not answer, udhcpc drops the lease and asks anybody. The bridge
	# stays up, unlike with ifup. If it does answer, nothing changes.
	[ $((silent % 3)) -ne 0 ] || ubus call network.interface renew '{"interface":"lan"}' >/dev/null 2>&1
	return 0
}

# Whether the main router answers.
satellite_answered() {
	local server
	server=$(ubus call network.interface.lan status 2>/dev/null | jsonfilter -q -e '@.data.dhcpserver') &&
		ping -c 1 -W 2 "$server" >/dev/null 2>&1
}

# One that blocks ping still asks every minute. What is older may have come over a
# wireless connection that is gone.
satellite_asked() {
	local contact
	contact=$(cat "$MESH_RUN/contact" 2>/dev/null)
	[ -n "$contact" ] && [ $(($(fresh_uptime) - contact)) -lt 90 ]
}

# Reading fails for a port that is down.
satellite_linked() {
	local carrier=
	{ read -r carrier < "/sys/class/net/$1/carrier"; } 2>/dev/null
	[ "$carrier" = 1 ]
}

# The wired ports of the bridge with a link.
satellite_ports() {
	local port
	for port in /sys/class/net/*/brport; do
		port=${port%/brport}
		[ ! -e "$port/phy80211" ] && satellite_linked "${port##*/}" && echo "${port##*/}"
	done
}

# satellite_client out|back: run the 5 GHz radio without the client of the backhaul, or
# with it again. Only staged, which netifd reads as well, so a restart undoes it, unless
# somebody has saved it with other changes. "back" cleans that up too. The radio of
# 2.4 GHz goes on, as nothing changes there. Fails while settings are applied.
satellite_client() {
	local others
	mesh_run_dir || return 1
	( flock -n 9 && ! satellite_pending || exit 1
		if [ "$1" = out ]; then
			uci -q set wireless.mesh_bh_sta.disabled=1
		else
			uci -q revert wireless.mesh_bh_sta.disabled
			if uci -q get wireless.mesh_bh_sta.disabled >/dev/null; then
				others=$(uci -q changes wireless)
				uci -q delete wireless.mesh_bh_sta.disabled
				# The client comes back in any case, but changes of others are not to be saved.
				[ -n "$others" ] || uci -q commit wireless
			fi
			exit 0
		fi ) 9> "$MESH_RUN/lock" && wifi reload
}

# Once after a restart: the client starts with it, whatever was saved. Fails if that has
# to be tried again.
satellite_started() {
	[ ! -e "$MESH_RUN/started" ] || return 0
	! uci -q get wireless.mesh_bh_sta.disabled >/dev/null || satellite_client back || return 1
	mesh_run_dir && : > "$MESH_RUN/started"
}

# While the client of the backhaul looks for the main router, hostapd keeps the access
# point on the same radio off. That would be for good where only a cable reaches the main
# router, so there the client is taken out after two minutes. A client that is connected
# is left alone: RSTP chooses between it and a cable.
# Without the cable the client has to come back. A port that lost its link tells that at
# once, though not if a switch is in between, and a main router that restarts may drop the
# link for a moment too. So the loss has to be seen twice in a row, and without it the
# client comes back after ten minutes of silence, which is longer than a restart.
# It never goes out before the main router is reached again, and each return doubles
# the two minutes, up to 32, until it was out for an hour: a bad cable cannot make the
# radio start over and over.
# Uses the variables cabled to quiet of satellite_loop.
satellite_backhaul() {
	local now ifname radio status port lost=
	satellite_started || return 0
	now=$(fresh_uptime)
	if ifname=$(mesh_ifname mesh_bh_sta); then
		if iw dev "$ifname" link 2>/dev/null | grep -q '^Connected' || ! { satellite_answered || satellite_asked; }; then
			cabled=
			return 0
		fi
		[ -n "$cabled" ] || cabled=$now
		[ $((now - cabled)) -ge "$patience" ] && satellite_client out || return 0
		cabled= out=$now pulled=0 quiet=
		ports=$(satellite_ports)
		return 0
	fi
	cabled=
	[ -n "$out" ] || out=$now
	if satellite_answered; then
		pulled=0 quiet=
		ports=$(satellite_ports)
		return 0
	fi
	# No name is not enough: it has none either while the radio starts or is off.
	radio=$(mesh_radio 5g) && status=$(ubus call network.wireless status 2>/dev/null) &&
		[ "$(printf '%s\n' "$status" | jsonfilter -q -e "@.$radio.up")" = true ] &&
		[ "$(printf '%s\n' "$status" | jsonfilter -q -e "@.$radio.pending")" = false ] &&
		! printf '%s\n' "$status" | jsonfilter -q -e '@[*].interfaces[@.section="mesh_bh_sta"].section' >/dev/null || return 0
	for port in $ports; do satellite_linked "$port" || lost=1; done
	if [ -n "$lost" ]; then
		# Whatever it has asked before that.
		pulled=$((pulled + 1))
	else
		pulled=0
		! satellite_asked || { quiet=; return 0; }
	fi
	[ -n "$quiet" ] || quiet=$now
	[ "$pulled" -ge 2 ] || [ $((now - quiet)) -ge 600 ] || return 0
	satellite_client back || return 0
	if [ $((now - out)) -ge 3600 ]; then patience=120; elif [ "$patience" -lt 1920 ]; then patience=$((patience * 2)); fi
	out=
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
	local LC_ALL=C line key value seen= hash ip out radio2 radio5 band2 band5 changed='usteer system network wireless' config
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

	# Without a client only for now, see satellite_client: that is not to be saved.
	out=$(uci -q get wireless.mesh_bh_sta.disabled)
	[ "$country" != 00 ] || country=
	mesh_set 'usteer.@usteer[0]' network lan &&
		mesh_set 'system.@system[0]' hostname "$hostname" &&
		mesh_set network.lan hostname "$hostname" &&
		mesh_set "wireless.$radio2" country "$country" &&
		mesh_set "wireless.$radio5" country "$country" &&
		mesh_set "wireless.$band2" ssid "$ssid2" encryption "$encryption2" key "$key2" hidden "${hidden2:-0}" disabled '' ieee80211k 1 bss_transition 1 &&
		mesh_set "wireless.$band5" ssid "$ssid5" encryption "$encryption5" key "$key5" hidden "${hidden5:-0}" disabled '' ieee80211k 1 bss_transition 1 &&
		mesh_set wireless.mesh_bh_sta ssid "$backhaul_ssid" key "$backhaul_key" encryption psk2 wds 1 multi_ap 1 disabled '' ||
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
	[ "$out" != 1 ] || uci -q set wireless.mesh_bh_sta.disabled=1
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

# Every address this router may use in the LAN, so that the main router shows them as one device.
satellite_macs() { cat /sys/class/net/*/address 2>/dev/null | sort -u | grep -v '^00:00:00:00:00:00$' | head -n 16 | tr '\n' ',' | sed 's/,$//'; }

# The devices plugged into this router: the wireless ones are known to the main router
# through usteer. The port that leads to the main router has all of its devices as well.
satellite_wired() {
	local gateway up port number
	gateway=$(ip -4 route show default dev br-lan 2>/dev/null | awk '{ print $3; exit }')
	[ -z "$gateway" ] || gateway=$(ip -4 neigh show "$gateway" dev br-lan 2>/dev/null | awk '{ for (n = 1; n < NF; n++) if ($n == "lladdr") print $(n + 1) }')
	[ -n "$gateway" ] || return 0
	up=$(brctl showmacs br-lan 2>/dev/null | awk -v mac="$gateway" '$2 == mac { print $1; exit }')
	for port in /sys/class/net/br-lan/brif/*; do
		port=${port##*/}
		[ ! -e "/sys/class/net/$port/phy80211" ] && number=$(($(cat "/sys/class/net/$port/brport/port_no" 2>/dev/null))) &&
			[ "$number" != 0 ] && [ -n "$up" ] && [ "$number" != "$up" ] || continue
		brctl showmacs br-lan | awk -v port="$number" '$1 == port && $3 == "no" { print $2 }'
	done | sort -u | head -n 40 | tr '\n' ',' | sed 's/,$//'
}

# satellite_clock <seconds since 1970>: set the clock by the main router. Time servers may
# not answer from here, as with a proxy on the main router that hands out fake addresses.
# A router that does not know the time since its start is behind, so never go back.
satellite_clock() {
	case "$1" in ''|*[!0-9]*) return 0 ;; esac
	[ "${#1}" -eq 10 ] && [ $(($1 - $(date +%s))) -gt 5 ] || return 0
	date -s "@$1" >/dev/null 2>&1 || :
}

# What the main router shows about this one, as JSON. "applied" is empty while
# saved settings are not in effect yet.
satellite_report() {
	local section ifname last= clients=0 count band backhaul=wired link= applied
	satellite_contact
	satellite_clock "$1"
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
	printf '{"id":"%s","model":"%s","hostname":"%s","applied":"%s","backhaul":"%s","signal":%s,"rx_rate":%s,"tx_rate":%s,"clients":%s,"macs":"%s","wired":"%s"}\n' \
		"$(uci -q get tr3600_mesh.node.bssid | tr -d ':')" "$(mesh_model)" "$(uci -q get 'system.@system[0].hostname' | sed 's/[\\"]/\\&/g')" "$applied" "$backhaul" \
		"$(printf '%s\n' "$link" | satellite_number signal)" "$(printf '%s\n' "$link" | satellite_number 'rx bitrate')" \
		"$(printf '%s\n' "$link" | satellite_number 'tx bitrate')" "$clients" "$(satellite_macs)" "$(satellite_wired)"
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
