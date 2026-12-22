# Radar on the 5 GHz channel of the main router. Needs common.sh, fresh.sh and main.sh;
# sourced, not run.
#
# After a radar hostapd moves by itself. If the new channel needs a check for radar first,
# all of 5 GHz is silent for a minute or more. Only then this moves it to a channel that
# needs none, with 80 MHz at most, and notes in tr3600_mesh.main.dfs_home what the settings
# ask for. The settings themselves stay, so a restart of the radio also undoes it.
#
# All goes through the interface of the backhaul: each network of the radio gets the same
# events, and this one is sure to exist, and to be on this radio only.

# What the settings ask for: "<channel> <htmode>".
dfs_configured() {
	local radio channel htmode
	radio=$(mesh_radio 5g) || return 1
	channel=$(uci -q get "wireless.$radio.channel")
	case "$channel" in ''|0) channel=auto ;; esac
	htmode=$(uci -q get "wireless.$radio.htmode")
	echo "$channel ${htmode:-NOHT}"
}

# dfs_width <htmode>: in MHz.
dfs_width() {
	case "$1" in
		*320*) return 1 ;;
		*160*) echo 160 ;;
		*80*) echo 80 ;;
		*40*) echo 40 ;;
		*) echo 20 ;;
	esac
}

# dfs_block <channel> <MHz>: set first and last to the 20 MHz channels at its ends.
dfs_block() {
	local base
	case "$1" in ''|*[!0-9]*) return 1 ;; esac
	if [ "$1" -ge 36 ] && [ "$1" -le 64 ]; then base=36
	elif [ "$1" -ge 100 ] && [ "$1" -le 144 ]; then base=100
	elif [ "$1" -ge 149 ] && [ "$1" -le 177 ]; then base=149
	else return 1
	fi
	[ $((($1 - base) % 4)) = 0 ] || return 1
	first=$((base + ($1 - base) / ($2 / 5) * ($2 / 5)))
	last=$((first + $2 / 5 - 4))
}

dfs_channels() { iw phy "$(cat "/sys/class/net/$1/phy80211/name" 2>/dev/null)" channels 2>/dev/null; }

# dfs_state <interface> <channel> <MHz>: the worst of the 20 MHz channels in there: free
# (needs no check), available (checked), usable (needs a check), unavailable (had a radar in
# the last 30 minutes) or forbidden.
dfs_state() {
	local first last
	dfs_block "$2" "$3" || return 1
	dfs_channels "$1" | awk -v first="$first" -v last="$last" '
		$1 == "*" && $3 == "MHz" {
			channel = substr($4, 2) + 0
			inside = channel >= first && channel <= last && (channel - first) % 4 == 0
			if (inside) state[channel] = $5 == "(disabled)" ? "forbidden" : "free"
			next
		}
		!inside { next }
		/No IR|Passive scan|No IBSS/ { state[channel] = "forbidden" }
		# It may send there after the check.
		/Radar detection/ { state[channel] = "usable" }
		$1 == "DFS" && $2 == "state:" { state[channel] = $3 }
		END {
			split("free available usable unavailable forbidden", names, " ")
			for (n = 1; n <= 5; n++) rank[names[n]] = n
			worst = 1
			for (channel = first; channel <= last; channel += 4) {
				n = channel in state && state[channel] in rank ? rank[state[channel]] : 5
				if (n > worst) worst = n
			}
			print names[worst]
		}'
}

# dfs_move <interface> <channel> <MHz> [force]: move the whole radio. "force" starts it
# again on the new channel if it cannot announce a switch, as while it is silent.
dfs_move() {
	local first last offset=0
	dfs_block "$2" "$3" || return 1
	[ "$3" = 20 ] || { offset=1; [ $((($2 - first) / 4 % 2)) = 0 ] || offset=-1; }
	ubus -t 5 call "hostapd.$1" switch_chan "{\"freq\":$((5000 + 5 * $2)),\"bcn_count\":10,\"center_freq1\":$((5000 + 5 * (first + last) / 2)),\"bandwidth\":$3,\"sec_channel_offset\":$offset${4:+,\"force\":true}}" >/dev/null 2>&1
}

# dfs_radio <interface>: "<status> <frequency> <operating class>" of the radio.
dfs_radio() { echo $(ubus -t 5 call "hostapd.$1" get_status 2>/dev/null | jsonfilter -q -e '@.status' -e '@.freq' -e '@.op_class'); }

# Does the radio also run a client, as for an uplink through Wi-Fi? Then the access points go
# where that is, with a check for radar there, and another channel would cut it off. So all is
# left to hostapd and the uplink.
dfs_follows() {
	local radio section
	radio=$(mesh_radio 5g) || return 1
	for section in $(mesh_sections wifi-iface); do
		case "$(uci -q get "wireless.$section.mode")" in sta|mesh|adhoc) ;; *) continue ;; esac
		case "$(uci -q get "wireless.$section.disabled")" in 1|true) continue ;; esac
		case " $(uci -q get "wireless.$section.device") " in *" $radio "*) return 0 ;; esac
	done
	return 1
}

# Is the radio on a channel that dfs_on_radar chose? 1: no, it has started again or is about
# to, or it follows a client. 2: nobody can tell now.
dfs_lowered() {
	local ifname status freq class
	! dfs_follows || return 1
	ifname=$(mesh_ifname mesh_bh) || return 2
	read -r status freq class <<-END
		$(dfs_radio "$ifname")
	END
	case "$status" in ENABLED) ;; DFS) return 1 ;; *) return 2 ;; esac
	# 129 is 160 MHz.
	case "$freq" in 5180|5745) [ "$class" != 129 ] ;; *) return 1 ;; esac
}

# What the settings asked for when the radio was moved, if it was. The run file has it from
# before the move until it is saved, so it is the newer one. A restart of the router ends both
# the file and the need.
dfs_home() { cat "$MESH_RUN/lowered" 2>/dev/null || mesh_saved main.dfs_home; }

# dfs_save <home>: save dfs_home, or delete it with ''. The caller has the lock. Nothing starts
# again for that: procd only looks at the file when somebody sends config.change, which this
# does not. If it does so later, the daemon starts again and does its round early.
dfs_save() {
	[ "$(mesh_saved main.dfs_home)" = "$1" ] || {
		# A commit would also save these.
		[ -z "$(uci -q changes tr3600_mesh)" ] || return 1
		mesh_set tr3600_mesh.main dfs_home "$1" && uci -q commit tr3600_mesh || { uci -q revert tr3600_mesh; return 1; }
	}
	rm -f "$MESH_RUN/lowered"
}

# dfs_note <home>: the same for who does not have the lock. A pairing has it for minutes.
dfs_note() { mesh_run_dir && ( main_lock && dfs_save "$1" ) 9> "$MESH_RUN/pair.lock"; }

# hostapd has told of a radar. It does its part before it answers anybody, so mostly the
# first look tells whether 5 GHz is silent now.
dfs_on_radar() {
	local ifname home full width channel status note=1 waited=0
	mesh_has_satellites && ! dfs_follows && home=$(dfs_configured) && full=$(dfs_width "${home#* }") || return 0
	while :; do
		status=
		! ifname=$(mesh_ifname mesh_bh) || status=$(dfs_radio "$ifname")
		case "$status" in
			DFS*) break ;;
			ENABLED*) [ "$waited" -lt 3 ] || return 0 ;;
			# It starts again.
			*) [ "$waited" -lt 15 ] || return 0 ;;
		esac
		waited=$((waited + 1))
		sleep 1
	done
	# Then it is silent because of other settings.
	[ "$(dfs_configured)" = "$home" ] || return 0
	width=$full
	[ "$width" -le 80 ] || width=80
	for channel in 36 149 ''; do
		[ -n "$channel" ] || { echo 'tr3600-mesh: radar at 5 GHz, and there is no channel without radar detection to go to' >&2; return 0; }
		[ "$(dfs_state "$ifname" "$channel" "$width")" != free ] || break
	done
	# This is as good as any other channel that hostapd may choose.
	[ "$home" = "${home#auto }" ] || [ "$full" -gt 80 ] || note=
	# If this is stopped or cannot save it, dfs_check does.
	[ -z "$note" ] || fresh_note lowered "$home"
	dfs_move "$ifname" "$channel" "$width" force ||
		{ rm -f "$MESH_RUN/lowered"; echo "tr3600-mesh: radar at 5 GHz, and hostapd refused channel $channel" >&2; return 1; }
	# Saved only when it is there, as dfs_check takes a silent radio for one that has started again.
	waited=0
	until dfs_lowered; do
		[ "$waited" -lt 15 ] || { echo "tr3600-mesh: radar at 5 GHz, and the switch to channel $channel did not work" >&2; return 1; }
		waited=$((waited + 1))
		sleep 1
	done
	[ -n "$note" ] || return 0
	dfs_note "$home" || {
		fresh_note lowered "$home"
		echo 'tr3600-mesh: 5 GHz is lowered after a radar, which could not be saved yet' >&2
		return 1
	}
}

# What netifd has given to hostapd, in the form of dfs_configured. Fails while it changes.
dfs_applied() {
	local radio status channel htmode
	radio=$(mesh_radio 5g) && status=$(ubus call network.wireless status 2>/dev/null) || return 1
	[ "$(jsonfilter -q -s "$status" -e "@.$radio.pending")" = false ] || return 1
	channel=$(jsonfilter -q -s "$status" -e "@.$radio.config.channel")
	htmode=$(jsonfilter -q -s "$status" -e "@.$radio.config.htmode")
	echo "$channel ${htmode:-NOHT}"
}

# dfs_missed <interface>: was there a radar that nobody has told of? Without a client to follow
# (see dfs_needed), hostapd only leaves a fixed channel by itself for that. So this is a silent radio outside of the block in the
# settings. A check for radar inside of it is the usual one of each start.
dfs_missed() {
	local home width first last status freq class again=1
	home=$(dfs_configured) && width=$(dfs_width "${home#* }") && dfs_block "${home% *}" "$width" || return 1
	while :; do
		read -r status freq class <<-END
			$(dfs_radio "$1")
		END
		[ "$status" = DFS ] && { [ $(((freq - 5000) / 5)) -lt "$first" ] || [ $(((freq - 5000) / 5)) -gt "$last" ]; } &&
			[ "$(dfs_applied)" = "$home" ] || return 1
		# Right after other settings the radio may still be at the old ones.
		[ -n "$again" ] || return 0
		again=
		sleep 2
	done
}

# dfs_restorable <channel> <htmode>: can the radio go there without a check for radar? After
# a radar only a check in the background makes that so, and that needs hardware for it.
dfs_restorable() {
	local ifname width
	ifname=$(mesh_ifname mesh_bh) && width=$(dfs_width "$2") || return 1
	case "$(dfs_state "$ifname" "$1" "$width")" in free|available) ;; *) return 1 ;; esac
}

# For each round of the daemon: go back if nobody notices, and forget a dfs_home that is no
# longer true.
dfs_check() {
	local home tries=5
	home=$(dfs_home) && [ -n "$home" ] || return 0
	! main_staged wireless && ! main_pairing || return 0
	if [ "$(dfs_configured)" = "$home" ]; then
		dfs_lowered
		case $? in
			0) [ ! -e "$MESH_RUN/lowered" ] || dfs_note "$home" ;;
			1) dfs_note ''; return ;;
			*) return 0 ;;
		esac
		dfs_restorable "${home% *}" "${home#* }" && dfs_move "$(mesh_ifname mesh_bh)" "${home% *}" "$(dfs_width "${home#* }")" || return 0
		# The announcement takes a second. If it stays or nobody can tell, the next round looks again.
		while :; do
			dfs_lowered
			[ $? != 1 ] || break
			tries=$((tries - 1))
			[ "$tries" -gt 0 ] || return 0
			sleep 1
		done
	fi
	dfs_note ''
}

# For the page. "auto" is only true if the next round goes back by itself.
dfs_status() {
	local home downgraded=false auto=false
	home=$(dfs_home)
	if [ -n "$home" ] && [ "$(dfs_configured)" = "$home" ] && dfs_lowered; then
		downgraded=true
		! dfs_restorable "${home% *}" "${home#* }" || auto=true
	else
		home=
	fi
	printf '{"downgraded":%s,"home":%s,"auto":%s}\n' "$downgraded" "$(main_quote "$home")" "$auto"
}

# The user wants the old channel back, though 5 GHz is silent for a minute or more then.
dfs_restore() {
	local home ifname
	mesh_run_dir || return 1
	(
		main_lock && ! main_pairing || { main_fail "$MAIN_BUSY"; exit 1; }
		# The restart would put them into effect.
		main_unstaged || exit 1
		home=$(dfs_home)
		if [ -n "$home" ] && [ "$(dfs_configured)" = "$home" ]; then
			dfs_lowered
			case $? in
				0) ;;
				1) dfs_save ''; home= ;;
				*) main_fail '5G 正在重新启动，请稍后再试'; exit 1 ;;
			esac
		else
			[ -z "$home" ] || dfs_save ''
			home=
		fi
		[ -n "$home" ] || { main_fail '5G 没有因雷达而降频，无需恢复'; exit 1; }
		ifname=$(mesh_ifname mesh_bh)
		# hostapd would take another channel then, or be silent until the time is over.
		case "$(dfs_state "$ifname" "${home% *}" "$(dfs_width "${home#* }")")" in
			unavailable) main_fail '检测到雷达后 30 分钟内不能使用原来的信道，请稍后再试'; exit 1 ;;
			forbidden) main_fail '原来的信道现在不能使用，请检查 5G 的国家代码和信道'; exit 1 ;;
		esac
		dfs_save '' || { main_fail '无法保存设置，请重试'; exit 1; }
		# "wifi reload" does nothing for a radio whose settings are the same.
		wifi up "$(mesh_radio 5g)" >/dev/null
	) 9> "$MESH_RUN/pair.lock"
}

# dfs_listed <channel>: may hostapd choose it by itself? The option has three names.
dfs_listed() {
	local radio list range
	radio=$(mesh_radio 5g) || return 1
	list=$(uci -q get "wireless.$radio.channels" || uci -q get "wireless.$radio.channel_list" || uci -q get "wireless.$radio.chanlist")
	[ -n "$list" ] || return 0
	for range in $(echo "$list" | tr , ' '); do
		case "$range" in *[!0-9-]*|-*|*-|*-*-*) continue ;; esac
		[ "$1" -lt "${range%-*}" ] || [ "$1" -gt "${range#*-}" ] || return 0
	done
	return 1
}

# For the end of the mesh: the radio, if it has to start again to get back to what the
# settings ask for. Not if hostapd would then find no channel of that width without a recent radar
# and be silent for up to half an hour.
dfs_leftover() {
	local home ifname width channel
	home=$(dfs_home) && [ "$(dfs_configured)" = "$home" ] && dfs_lowered || return 0
	ifname=$(mesh_ifname mesh_bh) && width=$(dfs_width "${home#* }") || return 0
	for channel in "${home% *}" 36 100 149; do
		[ "$channel" = "${home% *}" ] || dfs_listed "$channel" || continue
		case "$(dfs_state "$ifname" "$channel" "$width")" in free|available|usable) mesh_radio 5g; return ;; esac
	done
	echo '5G 因雷达暂时降为 80 MHz，请在 30 分钟后重启路由器以恢复' >&2
}

# dfs_needed <interface>: is there anything to do here after a radar? 1: no, the settings use
# no channel where it matters, or the radio follows a client. 2: nobody can tell yet.
dfs_needed() {
	local home width channels first last
	! dfs_follows || return 1
	channels=$(dfs_channels "$1")
	[ -n "$channels" ] && home=$(dfs_configured) || return 2
	case "$channels" in *'Radar detection'*) ;; *) return 1 ;; esac
	! width=$(dfs_width "${home#* }") || ! dfs_block "${home% *}" "$width" || [ "$(dfs_state "$1" "${home% *}" "$width")" != free ]
}

# Wait for radar. "ubus subscribe" does not end when its object goes, as it does with each
# restart of the radio, and then hears nothing more. So it only gets half a minute each time,
# and before the next one this looks whether a radar was missed. If the channel needs no radar
# detection, there is nothing to wait for; procd starts this again after a change of Wi-Fi.
dfs_watch() {
	local ifname listener= pipe="$MESH_RUN/radar" line radar started pause needed
	mesh_run_dir || return 1
	trap '[ -z "$listener" ] || { kill "$listener"; wait "$listener"; } 2>/dev/null; rm -f "$pipe"; exit 143' TERM INT HUP
	while mesh_has_satellites; do
		radar=
		pause=5
		needed=2
		! ifname=$(mesh_ifname mesh_bh) || { dfs_needed "$ifname"; needed=$?; }
		if [ "$needed" = 1 ]; then
			pause=60
		elif [ "$needed" = 0 ]; then
			! dfs_missed "$ifname" || dfs_on_radar
			started=$(fresh_uptime)
			rm -f "$pipe"
			mkfifo "$pipe" || return 1
			ubus -S -t 30 subscribe "hostapd.$ifname" > "$pipe" 2>/dev/null &
			listener=$!
			while read -r line; do
				# There is a line for each device that looks for a network.
				case "$line" in *'"radar-detected"'*) ;; *) continue ;; esac
				[ -n "$(jsonfilter -q -s "$line" -e '@["radar-detected"].frequency')" ] || continue
				radar=1
				break
			done < "$pipe"
			kill "$listener" 2>/dev/null
			wait "$listener" 2>/dev/null
			listener=
			rm -f "$pipe"
			[ -z "$radar" ] || dfs_on_radar
			# It ended by itself in time.
			[ $(($(fresh_uptime) - started)) -lt 25 ] || pause=
		fi
		[ -z "$MESH_LOOP_ONCE" ] || return 0
		[ -n "$radar" ] || [ -z "$pause" ] || sleep "$pause"
	done
}
