# Shared by the main router and the satellites; sourced, not run.

# Notes that are only of use until the next restart.
MESH_RUN=/var/run/tr3600-mesh

# So whoever writes there makes the folder first: any script may be the first after a
# restart. It is not for others, as credentials pass through it.
mesh_run_dir() { [ -d "$MESH_RUN" ] || mkdir -p -m 0700 "$MESH_RUN"; }

# The vendor element that carries a payload, as hostapd takes it. The scan drops
# everything but printable ASCII, so nothing else may be sent.
mesh_ie_hex() {
	local LC_ALL=C hex
	case "$1" in ''|*[!\ -~]*) return 1 ;; esac
	[ "${#1}" -le 200 ] || return 1
	hex=$(printf '%s' "$1" | hexdump -v -e '/1 "%02x"')
	# hostapd would not start the radio with half an element.
	[ "${#hex}" -eq $((${#1} * 2)) ] || return 1
	printf 'dd%02x0254526d%s\n' $((${#1} + 4)) "$hex"
}

# Marked routers near a 5 GHz interface: <bssid> TAB <signal> TAB <payload>. Fails if it could not look.
mesh_scan() { /usr/libexec/tr3600-mesh-scan "$1"; }

# mesh_saved <section>.<option>: a value of tr3600_mesh as it is on disk. A plain
# "uci get" also shows what some process has staged, even if it was killed before
# the commit. "saved" in this folder is a link to the file, made by the Makefile:
# uci looks up staged changes by the name of the file, and there are none for this
# one. Its -t and -P would not do, as they read the usual changes too.
mesh_saved() { uci -q -c /usr/lib/tr3600-mesh get "saved.$1"; }

mesh_state() { mesh_saved node.state; }

mesh_model() {
	case "$(cat /tmp/sysinfo/board_name 2>/dev/null)" in
		cudy,tr3000-*) echo tr3000 ;;
		*) echo tr3600 ;;
	esac
}

# Sections of a type in their order, of Wi-Fi unless a config is given. -X gives
# sections without a name one that netifd uses too.
mesh_sections() { uci -q -X show "${2:-wireless}" | sed -n "s/^${2:-wireless}\.\([A-Za-z0-9_]*\)=$1\$/\1/p"; }

# The satellites of a main router, as they are on disk; see mesh_saved.
mesh_satellites() { uci -q -X -c /usr/lib/tr3600-mesh show saved | sed -n 's/^saved\.\([A-Za-z0-9_]*\)=satellite$/\1/p'; }

# A main router is a standalone one with satellites.
mesh_has_satellites() { [ -n "$(mesh_satellites)" ]; }

# The wifi-device of a band, 2g or 5g.
mesh_radio() {
	local section
	for section in $(mesh_sections wifi-device); do
		[ "$(uci -q get "wireless.$section.band")" = "$1" ] || continue
		echo "$section"
		return 0
	done
	return 1
}

# The wifi-iface of the user's main Wi-Fi on a band.
mesh_fronthaul() {
	local radio section
	radio=$(mesh_radio "$1") || return 1
	for section in $(mesh_sections wifi-iface); do
		case "$section" in mesh_*) continue ;; esac
		[ "$(uci -q get "wireless.$section.mode")" = ap ] || continue
		# A Wi-Fi 7 network may be on several radios.
		case " $(uci -q get "wireless.$section.device") " in
			*" $radio "*) echo "$section"; return 0 ;;
		esac
	done
	return 1
}

# The interface that runs a wifi-iface. Fails while there is none.
mesh_ifname() { ubus call network.wireless status 2>/dev/null | jsonfilter -q -l 1 -e "@[*].interfaces[@.section=\"$1\"].ifname"; }

# mesh_set <section> <option> <value>...: stage options; an empty value deletes one.
# On stdin, as anybody can read the arguments of a process and some values are keys.
mesh_set() {
	local section=$1 batch= rest value
	shift
	while [ $# -gt 0 ]; do
		rest=$2
		value=
		while :; do
			case "$rest" in *\'*) ;; *) break ;; esac
			value="$value${rest%%\'*}'\\''"
			rest=${rest#*\'}
		done
		batch="${batch}set $section.$1='$value$rest'
"
		shift 2
	done
	# Its exit status says nothing, but errors are the only thing it prints here.
	[ -z "$(printf '%s' "$batch" | uci batch 2>&1)" ]
}

# The section of the bridge of the LAN.
mesh_bridge() {
	local device section
	device=$(uci -q get network.lan.device) || return 1
	for section in $(mesh_sections device network); do
		[ "$(uci -q get "network.$section.name")" = "$device" ] && [ "$(uci -q get "network.$section.type")" = bridge ] || continue
		echo "$section"
		return 0
	done
	return 1
}

# mesh_network <ssid> <encryption> <key> <hidden>: whether these can be the main Wi-Fi of a band.
mesh_network() {
	[ -n "$1" ] && [ "$(printf '%s' "$1" | wc -c)" -le 32 ] || return 1
	case "$2" in *[!a-z0-9+-]*) return 1 ;; esac
	case "$2" in
		none|owe*) ;;
		# With a server for the logins there is more to it than a key.
		psk*|sae*) [ -n "$3" ] || return 1 ;;
		*) return 1 ;;
	esac
	case "$4" in ''|0|1) ;; *) return 1 ;; esac
}

# mesh_proof <nonce> <ssid> <key>: shows that somebody has the credentials of the
# backhaul. None of the three can have a line break, so the lines are unambiguous.
mesh_proof() {
	local hash
	case "$1$2$3" in *'
'*) return 1 ;; esac
	hash=$(printf '%s\n' tr3600-mesh-proof "$1" "$2" "$3" | sha256sum) && hash=${hash%% *} && [ "${#hash}" = 64 ] && echo "$hash"
}
