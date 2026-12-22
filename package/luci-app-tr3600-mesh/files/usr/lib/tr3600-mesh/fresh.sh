# A router nobody uses yet may be found and added to a mesh. It has no password,
# so this must end for good with the first sign of use. Needs common.sh; sourced, not run.

# Nobody has set a password or an SSH key. A file that cannot be read is no
# proof that there is no password.
fresh_open() {
	grep -q '^root::' /etc/shadow 2>/dev/null &&
		! grep -q '^[[:space:]]*[^#[:space:]]' /etc/dropbear/authorized_keys 2>/dev/null
}

# Settings kept by sysupgrade lie here as an archive until the end of the first
# start, whatever firmware they are from.
fresh_kept_settings() { [ -e /sysupgrade.tgz ] || [ -e /tmp/sysupgrade.tar ]; }

# 99-tr3600 and the default settings of ImmortalWrt leave a note.
fresh_ran_before() {
	fresh_kept_settings ||
		uci -q get 'system.@imm_init[0].tr3600_doh' >/dev/null ||
		uci -q get 'system.@imm_init[0].lang' >/dev/null
}

# On the first start after a flash: decide, unless that was done before.
fresh_detect() {
	local state=standalone
	case "$(mesh_state)" in
		'') ;;
		# Somebody was logged in to start the upgrade, if only over SSH.
		fresh) fresh_kept_settings || return 0 ;;
		*) return 0 ;;
	esac
	! fresh_open || fresh_ran_before || state=fresh
	uci -q get tr3600_mesh.node >/dev/null || uci -q set tr3600_mesh.node=node
	uci -q set "tr3600_mesh.node.state=$state" && uci -q commit tr3600_mesh
}

# Sessions are gone after a restart, so this has to be asked all the time. Only
# a login to the web pages has a token. Without rpcd nobody can be logged in.
fresh_should_end() {
	fresh_open || return 0
	[ -n "$(ubus call session list 2>/dev/null | jsonfilter -q -a -e '@[*].data.token')" ]
}

# Nothing would clear the mark later, but a mark that stays must not stop what comes next.
fresh_clear_mark() {
	local tries=5
	until mesh_advertise off; do
		tries=$((tries - 1))
		[ "$tries" -gt 0 ] || { echo 'tr3600-mesh: the mark in the beacons could not be cleared' >&2; break; }
		sleep 1
	done
}

# Fails if the router is still fresh after this; then it has to be tried again.
fresh_end() {
	# A change that is not saved must not hide the state from the next try.
	uci -q set tr3600_mesh.node.state=standalone && uci -q commit tr3600_mesh || uci -q revert tr3600_mesh
	# Cutting the power now must not bring the state back.
	sync
	fresh_clear_mark
	[ "$(mesh_state)" != fresh ] || return 1
	# Only now, as procd stops the daemon for it. reload_config would send this
	# event for every other config with a change that is not applied yet.
	ubus call service event '{"type":"config.change","data":{"package":"tr3600_mesh"}}'
	return 0
}

# An interface that hostapd does not run (4, not found) has no mark.
fresh_hostapd() {
	ubus -t 3 call "hostapd.$1" "$2" ${3:+"$3"} >/dev/null 2>&1
	case $? in 0|4) return 0 ;; esac
	return 1
}

# Set or clear the mark in the beacons of the main Wi-Fi. hostapd only keeps it
# in memory: no settings change and nobody is disconnected, but a reload of
# Wi-Fi may drop it, or keep it if the interface did not change. A band that is
# not up is left out. Fails if the beacons may not be as wanted.
mesh_advertise() {
	local hex= failed=0 band section ifname
	case "$1" in
		on)
			[ "$(mesh_state)" = fresh ] || return 1
			hex=$(mesh_ie_hex "1;fresh;$(mesh_model)") || return 1 ;;
		off) ;;
		*) return 1 ;;
	esac
	for band in 2g 5g; do
		section=$(mesh_fronthaul "$band") || continue
		ifname=$(mesh_ifname "$section")
		if [ -z "$ifname" ]; then
			# During a reload hostapd may still run what netifd does not list.
			[ "$(ubus call network.wireless status 2>/dev/null | jsonfilter -q -e "@.$(mesh_radio "$band").pending")" = false ] || failed=1
			continue
		fi
		fresh_hostapd "$ifname" set_vendor_elements "{\"vendor_elements\":\"$hex\"}" || failed=1
		# Empty elements do not reach the beacon by themselves.
		[ -n "$hex" ] || fresh_hostapd "$ifname" update_beacon || failed=1
	done
	return $failed
}

# The 5 GHz BSSID, by which the main router finds and names this one. Only a
# fresh router is sure to have it: later its Wi-Fi is off for a while.
fresh_bssid() {
	local section ifname address
	section=$(mesh_fronthaul 5g) && ifname=$(mesh_ifname "$section") || return 1
	address=$(cat "/sys/class/net/$ifname/address" 2>/dev/null)
	[ -n "$address" ] && echo "$address"
}

# Print "<token> <country>" of an invitation for this router. Anybody can send
# one, and the kernel also lists those of a while ago.
fresh_invitation() {
	local LC_ALL=C own bssid signal payload token country
	own=$(fresh_bssid) || return 1
	mesh_scan "$(mesh_ifname "$(mesh_fronthaul 5g)")" 2>/dev/null | while IFS='	' read -r bssid signal payload; do
		case "$payload" in "1;invite;$own;"*) ;; *) continue ;; esac
		payload=${payload#"1;invite;$own;"}
		token=${payload%%;*}
		country=${payload#*;}
		case "$token" in *[!0-9a-f]*) continue ;; ????????) ;; *) continue ;; esac
		case "$country" in 00|[A-Z][A-Z]) ;; *) continue ;; esac
		echo "$token $country"
		break
	done
}

fresh_loop() {
	local round=0 invitation
	while ! fresh_should_end; do
		# A radio that is coming up gets the mark in the next round.
		mesh_advertise on
		if [ $((round % 2)) -eq 0 ]; then
			invitation=$(fresh_invitation)
			if [ -n "$invitation" ]; then
				# Somebody may have logged in during the scan.
				! fresh_should_end || break
				fresh_join "${invitation% *}" "${invitation#* }"
				[ "$(mesh_state)" = fresh ] || return 0
			fi
		fi
		round=$((round + 1))
		sleep 5
	done
	fresh_end
}

fresh_uptime() {
	local up rest
	read -r up rest < /proc/uptime
	echo "${up%%.*}"
}

# Replace a note in one step, so that a daemon that is killed leaves no half of it.
fresh_note() { mesh_run_dir && echo "$2" > "$MESH_RUN/$1.new" && mv "$MESH_RUN/$1.new" "$MESH_RUN/$1"; }

# Whether joining takes too long. The clock is no use for that: it jumps ahead by
# months once the backhaul gives access to a time server. So the end is noted as an
# uptime, and only a restart of the router makes it depend on the clock.
fresh_expired() {
	local now deadline since elapsed=0
	now=$(fresh_uptime)
	deadline=$(cat "$MESH_RUN/deadline" 2>/dev/null)
	case "$deadline" in
		''|*[!0-9]*)
			since=$(mesh_saved node.joining_since)
			case "$since" in ''|*[!0-9]*) ;; *) elapsed=$(($(date +%s) - since)) ;; esac
			# The clock may have started before the time it had then.
			[ "$elapsed" -ge 0 ] || elapsed=0
			deadline=$((now + ${MESH_JOIN_TIMEOUT:-300} - elapsed))
			[ "$deadline" -ge 0 ] || deadline=0
			fresh_note deadline "$deadline" ;;
	esac
	[ "$now" -ge "$deadline" ]
}

# Do what the note about an accepted invitation asks for. The note stays until it
# is done, so that a daemon started in the middle of it does it again.
fresh_convert() {
	local token country
	[ -f "$MESH_RUN/convert" ] || return 0
	read -r token country < "$MESH_RUN/convert"
	satellite_convert "$token" "$country" && reload_config && rm -f "$MESH_RUN/convert"
}

# Accept an invitation. Fails if the router is still fresh.
fresh_join() {
	fresh_clear_mark
	fresh_note deadline $(($(fresh_uptime) + ${MESH_JOIN_TIMEOUT:-300})) && fresh_note convert "$1 $2" || return 1
	fresh_convert
	if [ "$(mesh_state)" != joining ]; then
		rm -f "$MESH_RUN/convert" "$MESH_RUN/deadline"
		return 1
	fi
	# procd does not start the daemon again for the new state, as its command is the same.
	fresh_continue
}

# Join, from wherever an earlier daemon got to, until the main router has sent its
# settings (satellite_apply) or the time is over.
fresh_continue() {
	local connected=
	while [ "$(mesh_state)" = joining ]; do
		if fresh_expired && [ "$(mesh_state)" = joining ]; then
			echo 'tr3600-mesh: no settings from the main router in time, resetting' >&2
			satellite_leave >/dev/null
			return 0
		fi
		if ! fresh_convert; then
			:
		elif ! uci -q get wireless.mesh_bh_sta >/dev/null; then
			echo 'tr3600-mesh: the router restarted before it was an access point, resetting' >&2
			satellite_leave >/dev/null
			return 0
		elif uci -q get wireless.mesh_bh_sta.ssid >/dev/null; then
			# An earlier daemon may not have come to one or both of these. They do nothing if it has.
			[ -n "$connected" ] || { uci -q commit wireless && wifi reload && connected=1; }
		elif satellite_pair; then
			connected=1
		fi
		sleep 2
	done
	rm -f "$MESH_RUN/deadline"
}
