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

# Fails if the router is still fresh after this; then it has to be tried again.
fresh_end() {
	local tries=5
	# A change that is not saved must not hide the state from the next try.
	uci -q set tr3600_mesh.node.state=standalone && uci -q commit tr3600_mesh || uci -q revert tr3600_mesh
	# Cutting the power now must not bring the state back.
	sync
	# Nothing would clear the mark later, but a mark that stays must not keep the state.
	until mesh_advertise off; do
		tries=$((tries - 1))
		[ "$tries" -gt 0 ] || { echo 'tr3600-mesh: the mark in the beacons could not be cleared' >&2; break; }
		sleep 1
	done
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

fresh_loop() {
	while ! fresh_should_end; do
		mesh_advertise on
		sleep 5
	done
	fresh_end
}
