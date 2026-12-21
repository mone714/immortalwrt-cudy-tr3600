# A router nobody uses yet may be found and added to a mesh. It has no password,
# so this must end for good with the first sign of use. Needs common.sh; sourced, not run.

# A file that cannot be read is no proof that there is no password.
fresh_without_password() { grep -q '^root::' /etc/shadow 2>/dev/null; }

# Whether this router ran before: 99-tr3600 and the default settings of
# ImmortalWrt leave a note, and settings kept by sysupgrade lie here as an
# archive until the end of the first start, whatever firmware they are from.
fresh_ran_before() {
	[ -e /sysupgrade.tgz ] || [ -e /tmp/sysupgrade.tar ] ||
		uci -q get 'system.@imm_init[0].tr3600_doh' >/dev/null ||
		uci -q get 'system.@imm_init[0].lang' >/dev/null
}

# On the first start after a flash: decide, unless that was done before.
fresh_detect() {
	local state=standalone
	[ -z "$(mesh_state)" ] || return 0
	! fresh_without_password || fresh_ran_before || state=fresh
	uci -q get tr3600_mesh.node >/dev/null || uci -q set tr3600_mesh.node=node
	uci -q set "tr3600_mesh.node.state=$state" && uci -q commit tr3600_mesh
}

# Sessions are gone after a restart, so this has to be asked all the time. Only
# a login to the web pages has a token. Without rpcd nobody can be logged in.
fresh_should_end() {
	fresh_without_password || return 0
	[ -n "$(ubus call session list 2>/dev/null | jsonfilter -q -a -e '@[*].data.token')" ]
}

# Fails if the router is still fresh after this; then it has to be tried again.
fresh_end() {
	# A change that is not saved must not hide the state from the next try.
	uci -q set tr3600_mesh.node.state=standalone && uci -q commit tr3600_mesh || uci -q revert tr3600_mesh
	mesh_advertise off
	[ "$(mesh_state)" != fresh ] || return 1
	# Cutting the power now must not bring the state back.
	sync
	reload_config
}

# Set or clear the mark in the beacons of the main Wi-Fi. hostapd only keeps it
# in memory: no settings change and nobody is disconnected, but a reload of
# Wi-Fi drops it. A band that is not up is left out.
mesh_advertise() {
	local hex= band section ifname
	case "$1" in
		on)
			[ "$(mesh_state)" = fresh ] || return 1
			hex=$(mesh_ie_hex "1;fresh;$(mesh_model)") || return 1 ;;
		off) ;;
		*) return 1 ;;
	esac
	for band in 2g 5g; do
		section=$(mesh_fronthaul "$band") && ifname=$(mesh_ifname "$section") && [ -n "$ifname" ] || continue
		ubus call "hostapd.$ifname" set_vendor_elements "{\"vendor_elements\":\"$hex\"}" >/dev/null 2>&1
		# Empty elements do not reach the beacon by themselves.
		[ -n "$hex" ] || ubus call "hostapd.$ifname" update_beacon >/dev/null 2>&1
	done
	return 0
}

fresh_loop() {
	while ! fresh_should_end; do
		mesh_advertise on
		sleep 5
	done
	fresh_end
}
