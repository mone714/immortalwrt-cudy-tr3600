#!/bin/sh
# Run the real failover script in network namespaces: a router with a wired
# upstream and a USB modem. Needs root on Linux, nft, dnsmasq and nslookup. Only
# ubus, uci, curl, killall and the conntrack file are replaced, ping is wrapped.
set -eu
FILES=$(cd "$(dirname "$0")/.." && pwd)/package/luci-app-tr3600-usb/files
SCRIPT=$FILES/usr/libexec/tr3600-failover
T=$(mktemp -d)
N=tf$$
PID=
cleanup() {
	[ -z "$PID" ] || kill -9 "$PID" 2>/dev/null || true
	for pid in "$T"/dns-*; do [ ! -s "$pid" ] || kill "$(cat "$pid")" 2>/dev/null || true; done
	for ns in r w m; do ip netns del "$N$ns" 2>/dev/null || true; done
	rm -rf "$T"
}
trap cleanup EXIT
trap 'exit 1' INT TERM

mkdir "$T/bin" "$T/uci"
cat > "$T/bin/ubus" <<EOF
#!/bin/sh
echo "\$*" >> "$T/ubus"
case "\$*" in
	*interface.wan\ *) cat "$T/wandev" 2>/dev/null;;
	*interface.usbwan\ *) cat "$T/usbdev" 2>/dev/null;;
	*'network reload') echo reload >> "$T/reloads"
		ip -4 route del default dev wan0 2>/dev/null
		ip -4 route add default via 10.1.0.1 dev wan0 metric "\$(cat "$T/uci/network.wan.metric")"
		kill -10 "\$(cat "$T/pid")";;
	'call service signal {"name":"tr3600-failover","signal":10}') kill -10 "\$(cat "$T/pid")";;
esac
EOF
# An interface is as old as the file with its name.
cat > "$T/bin/jsonfilter" <<EOF
#!/bin/sh
case "\$*" in
	*uptime*) read -r dev && echo \$((\$(date +%s) - \$(date -r "$T/\${dev%0}dev" +%s)));;
	*) cat;;
esac
EOF
cat > "$T/bin/uci" <<EOF
#!/bin/sh
[ "\$1" = -q ] && shift
case "\$1" in
	get) cat "$T/uci/\$2" 2>/dev/null;;
	set) echo "\${2#*=}" > "$T/uci/\${2%%=*}";;
esac
EOF
# The file "https" names the address that answers, or is empty if all do.
cat > "$T/bin/curl" <<EOF
#!/bin/sh
echo >> "$T/curls"
[ ! -e "$T/hang" ] || sleep 5
[ -e "$T/https" ] || exit 28
case "\$*" in *"\$(cat "$T/https")"*) ;; *) exit 28;; esac
EOF
# The file "pull" unplugs the modem right after it has answered.
cat > "$T/bin/ping" <<EOF
#!/bin/sh
PATH=\${PATH#*:}
[ -e "$T/pull" ] || exec ping "\$@"
case "\$*" in *'-I usb0 '*) ;; *) exec ping "\$@";; esac
ping "\$@" || exit 1
ip link del usb0; : > "$T/usbdev"; rm "$T/pull"
EOF
printf '#!/bin/sh\n' > "$T/bin/logger"
printf '#!/bin/sh\necho "$*" >> "%s"; kill -HUP "$(cat "%s")"\n' "$T/killall" "$T/dns-r" > "$T/bin/killall"
chmod +x "$T"/bin/*
sed -e "s|^STATE=.*|STATE=$T/state|" -e "s|^CONNTRACK=.*|CONNTRACK=$T/conntrack|" "$SCRIPT" > "$T/real"
sed -e 's/^INTERVAL=.*/INTERVAL=1/' -e 's/^PATIENCE=.*/PATIENCE=1/' -e 's/^QUIET_INTERVAL=.*/QUIET_INTERVAL=2/' "$T/real" > "$T/flapping"
sed -e 's/^FLAPPING=.*/FLAPPING=0/' "$T/flapping" > "$T/failover"
sed -e 's/^PINGS=.*/PINGS=3/' "$T/failover" > "$T/short"
# The script needs "read -t", which dash does not have.
ASH=sh; sh -c 'echo | read -r -t 1 _' 2>/dev/null || ASH=bash

r() { ip netns exec "${N}r" "$@"; }
pids() { ip netns pids "${N}r" | grep -vx "$(cat "$T/dns-r")" || true; }
dns() { # r|w|m, options
	local ns=$1; shift
	ip netns exec "$N$ns" dnsmasq --conf-file=/dev/null --no-hosts --no-resolv --user=root --pid-file="$T/dns-$ns" "$@"
}
name() { r nslookup -type=a "$1" 127.0.0.1 2>/dev/null | sed -n 's/^Address[ 0-9]*: \([0-9.]*\)$/\1/p' | tail -n 1; }
routes() { r ip -4 route show default; }
upstream() { # w|m up|down [address]
	for target in ${3:-223.5.5.5 119.29.29.29 180.76.76.76 1.1.1.1 8.8.8.8}; do
		if [ "$2" = up ]; then
			ip netns exec "$N$1" ip route del blackhole "$target" 2>/dev/null || true
			ip netns exec "$N$1" ip addr replace "$target/32" dev lo
		else
			ip netns exec "$N$1" ip addr del "$target/32" dev lo 2>/dev/null || true
			ip netns exec "$N$1" ip route replace blackhole "$target"
		fi
	done
}
plug() {
	ip link add "${N}u" type veth peer name "${N}v"
	ip link set "${N}u" netns "${N}r"; ip link set "${N}v" netns "${N}m"
	r ip link set "${N}u" name usb0
	ip netns exec "${N}m" ip addr add 192.168.0.1/24 dev "${N}v"
	ip netns exec "${N}m" ip link set "${N}v" up
	r ip addr add 192.168.0.2/24 dev usb0; r ip link set usb0 up
	r ip route add default via 192.168.0.1 dev usb0 metric 200
	echo usb0 > "$T/usbdev"
}
# TOOLS may name a directory with other ip and ping versions for the script.
start() { # script
	ip netns exec "${N}r" env PATH="$T/bin:${TOOLS:+$TOOLS:}$PATH" $ASH "$T/${1:-failover}" & PID=$!
	echo "$PID" > "$T/pid"
}
stop() {
	kill "$PID"; wait "$PID" || true
	PID=
	check '[ -z "$(pids)" ]' # no probe is left running
}
# What the hotplug script, the init script and procd do after an event of netifd.
event() {
	case "$1" in wan|usbwan) ;; *) return 0 ;; esac
	if r env PATH="$T/bin:$PATH" $ASH "$T/failover" lines; then
		if [ -n "$PID" ]; then kill -10 "$PID"; else start; fi
	elif [ -n "$PID" ]; then
		stop
	fi
}
lookups() { grep -c interface "$T/ubus"; }
gone() { [ -z "$PID" ] && [ ! -e "$T/state" ]; } # stopped, no second line
state() { cat "$T/state" 2>/dev/null || true; }
wait_for() { # seconds, condition
	began=$(date +%s)
	until eval "$2"; do
		[ $(($(date +%s) - began)) -le "$1" ] || { echo "FAIL: $3 (state=$(state))"; routes; exit 1; }
		sleep 0.2
	done
	echo "ok: $3 ($(($(date +%s) - began))s)"
}
out() { r ip -4 route get 223.5.5.5 | sed -n 's/.* dev \([^ ]*\).*/\1/p'; }
clean() { ! r nft list tables | grep -q tr3600_failover && ! routes | grep -qE ' metric 1( |$)' && ! r ip -6 route show | grep -q '^unreachable 2000'; }
probes() { ip netns exec "$N$1" sed -n 's/^Icmp: \([0-9][0-9]*\).*/\1/p' /proc/net/snmp; }
check() { eval "$1" || { echo "FAIL: $1 (state=$(state))"; routes; exit 1; }; }

for ns in r w m; do ip netns add "$N$ns"; ip netns exec "$N$ns" ip link set lo up; done
ip link add "${N}a" type veth peer name "${N}b"
ip link set "${N}a" netns "${N}r"; ip link set "${N}b" netns "${N}w"
r ip link set "${N}a" name wan0
ip netns exec "${N}w" ip addr add 10.1.0.1/24 dev "${N}b"; ip netns exec "${N}w" ip link set "${N}b" up
r ip addr add 10.1.0.2/24 dev wan0; r ip link set wan0 up
r ip route add default via 10.1.0.1 dev wan0 metric 100
echo wan0 > "$T/wandev"; echo 100 > "$T/uci/network.wan.metric"
upstream w up; upstream m up
plug
# Without its upstream, the wired router claims every name for itself.
dns w --address=/#/10.1.0.1 --local-ttl=600
dns r --server=10.1.0.1 --server=192.168.0.1 --listen-address=127.0.0.1 --bind-interfaces
check '[ "$(name early.example)" = 10.1.0.1 ]'
dns m --address=/#/192.0.2.1 --listen-address=192.168.0.1 --bind-dynamic

start
wait_for 10 '[ "$(state)" = wan ]' 'healthy WAN is used'
wait_for 20 '[ "$(probes w)" -ge 4 ]' 'WAN is probed repeatedly'
check '[ "$(probes m)" = 0 ]' # the idle modem carries no probes
seen=$(lookups); sent=$(probes w)
wait_for 20 '[ "$(probes w)" -ge $((sent + 3)) ]' 'a healthy WAN keeps being probed'
check '[ "$(lookups)" = "$seen" ]'
echo 'ok: the lines are only looked up again when something changed'
event lan; check '[ "$(lookups)" = "$seen" ]'
kill -10 "$PID"
wait_for 5 '[ "$(lookups)" -gt "$seen" ]' 'an interface event triggers a lookup'
check '[ "$(state)" = wan ]'

# The upstream is not dead while any one target is in reach.
for only in 1.1.1.1 8.8.8.8 119.29.29.29; do
	upstream w down; upstream w up "$only"
	sent=$(probes w); seen=0
	while [ "$(probes w)" -lt $((sent + 5)) ]; do
		check '[ "$(state)" = wan ]'; check clean
		seen=$((seen + 1)); check '[ "$seen" -lt 200 ]'; sleep 0.2
	done
	echo "ok: the WAN is kept while only $only answers"
done

upstream w down
wait_for 40 '[ "$(state)" = usb ]' 'dead upstream switches to USB'
check '[ "$(out)" = usb0 ]'
check 'r ping -c 1 -W 2 223.5.5.5 >/dev/null'
check 'grep -qx 10.1.0.2 "$T/conntrack"'
for name in early.example one.example two.example; do check '[ "$(name "$name")" = 192.0.2.1 ]'; done
echo 'ok: the dead upstream is not asked for names'
check 'r ip -6 route show | grep -q "^unreachable 2000"'
: > "$T/conntrack"
upstream w up
wait_for 40 '[ "$(state)" = wan ]' 'recovered upstream is used again'
check '[ "$(out)" = wan0 ]'; check clean
check 'grep -qx 192.168.0.2 "$T/conntrack"'

upstream w down; upstream m down
wait_for 60 '[ "$(state)" = offline ]' 'nothing switches while both are dead'
check clean
upstream m up
wait_for 30 '[ "$(state)" = usb ]' 'USB is used once it works'
r ip link del usb0; : > "$T/usbdev"; event usbwan
wait_for 20 'gone' 'unplugged modem is dropped'
check '[ "$(out)" = wan0 ]'; check clean
seen=$(lookups); sent=$(probes w); sleep 5
check '[ "$(lookups)" = "$seen" ]'; check '[ "$(probes w)" = "$sent" ]'
echo 'ok: a single line is left alone'
plug; event usbwan
wait_for 40 '[ "$(state)" = usb ]' 'replugged modem takes over'
r ip route del default dev wan0 metric 100; : > "$T/wandev"; event wan
wait_for 20 'gone' 'lost WAN lease leaves the normal USB route'
check '[ "$(out)" = usb0 ]'; check clean

# The upstream router restarts: its lease is back before its own uplink is.
wan_up() { r ip route add default via 10.1.0.1 dev wan0 metric 100; echo wan0 > "$T/wandev"; event wan; }
wan_down() { r ip route del default dev wan0 metric 100; : > "$T/wandev"; event wan; wait_for 20 'gone' 'the WAN is gone'; }
wan_up; seen=0; missed=0
until [ "$(state)" = usb ]; do
	[ "$(out)" = usb0 ] || missed=$((missed + 1))
	seen=$((seen + 1)); check '[ "$seen" -lt 400 ]'; sleep 0.05
done
check '[ "$missed" -le 5 ]' # at most the moment until the event arrives
check '[ "$(name three.example)" = 192.0.2.1 ]'
echo "ok: a WAN that is back without its upstream is not used ($missed of $seen looks)"
upstream w up
wait_for 40 '[ "$(state)" = wan ]' 'it is used once its upstream is back'; check clean
wan_down; wan_up
wait_for 5 '[ "$(state)" = wan ]' 'a WAN that works is used at once'; check clean; check '[ "$(out)" = wan0 ]'
wan_down; upstream w down; upstream m down; wan_up
wait_for 20 '[ "$(state)" = offline ]' 'a dead modem does not hold the traffic'; check clean
upstream w up
wait_for 10 '[ "$(state)" = wan ]' 'and the WAN recovers at once'
upstream w down; upstream m up
wait_for 40 '[ "$(state)" = usb ]' 'the modem is in use'
r ip link del usb0; : > "$T/usbdev"; event usbwan
wait_for 20 'gone' 'the modem in use drops out'
plug; event usbwan
wait_for 15 '[ "$(state)" = usb ]' 'and takes over again after the first failed probe'
wan_down
: > "$T/pull"; wan_up
wait_for 20 '[ ! -e "$T/pull" ]' 'the modem is pulled while it takes over'
event usbwan
wait_for 10 'gone && clean' 'nothing is left in the way of the WAN'
plug; event usbwan
wait_for 15 '[ "$(state)" = usb ]' 'the modem is back'
wan_down

# The modem leaves after it was held and before the WAN was found dead.
wan_up
wait_for 5 'routes | grep -q "dev usb0 metric 1"' 'the modem is held until the WAN has answered'
r ip link del usb0; : > "$T/usbdev"; kill -10 "$PID"
wait_for 10 'clean' 'the daemon takes everything back by itself'
event usbwan; check gone; check clean
plug; event usbwan
wait_for 15 '[ "$(state)" = usb ]' 'the modem is back again'

# Every fifth ping is lost. The WAN is good enough for that.
ip netns exec "${N}w" nft -f - <<-EOF
	table ip lossy { chain input { type filter hook input priority 0; icmp type echo-request numgen inc mod 5 0 drop; }; }
EOF
upstream w up
wait_for 40 '[ "$(state)" = wan ]' 'a WAN that loses some pings is used again'
ip netns exec "${N}w" nft delete table ip lossy
upstream w down
wait_for 20 '[ "$(state)" = usb ]' 'and left when it is dead'
wan_down

# A WAN without a metric, as a setup wizard writes it.
rm -f "$T/uci/network.wan.metric" "$T/reloads"
r ip route add default via 10.1.0.1 dev wan0; echo wan0 > "$T/wandev"; event wan
wait_for 60 '[ "$(state)" = usb ]' 'WAN without a metric is given one'
check '[ "$(cat "$T/uci/network.wan.metric")" = 100 ]'
check '[ "$(grep -c . "$T/reloads")" = 1 ]'

stop
check '[ ! -e "$T/state" ]'; check clean; check '[ "$(out)" = wan0 ]'
echo 'ok: stopping restores the routes'

# The upstream starts to drop pings but works, until HTTPS fails too.
upstream w up; echo https://8.8.8.8/ > "$T/https"; start
wait_for 30 '[ "$(state)" = wan ]' 'WAN is used after a restart'
upstream w down; : > "$T/curls"
wait_for 90 '[ "$(grep -c "" "$T/curls")" -ge 12 ]' 'dropped pings are checked over HTTPS'
check '[ "$(state)" = wan ]'; check clean
rm "$T/https"
wait_for 60 '[ "$(state)" = usb ]' 'failed HTTPS switches'
: > "$T/https"
wait_for 150 '[ "$(state)" = wan ]' 'HTTPS alone brings the WAN back'
rm "$T/https"
wait_for 60 '[ "$(state)" = usb ]' 'and it can fail again'
kill -9 "$PID"; wait "$PID" 2>/dev/null || true
PID=
check '[ "$(out)" = usb0 ]'
upstream w up
wait_for 10 '[ -z "$(pids)" ]' 'the ping of a killed daemon ends with the next answer'
r ip link del usb0; : > "$T/usbdev"; event usbwan
check '[ -z "$PID" ]'; check '[ ! -e "$T/state" ]'; check clean
echo 'ok: what a killed daemon left is removed when its modem goes'
plug; upstream w down; start
wait_for 20 '[ "$(state)" = usb ]' 'the modem is in use'
kill -9 "$PID"; wait "$PID" 2>/dev/null || true
PID=
upstream w up; start
wait_for 20 '[ "$(state)" = wan ]' 'a crash leaves nothing behind'
check clean
wait_for 10 '[ "$(pids | wc -l)" = 2 ]' 'only the new daemon and its ping are left'

stop
r ip route del default dev wan0; r ip route add default via 10.1.0.1 dev wan0 metric 1
event wan
wait_for 20 'gone' 'a WAN with metric 1 keeps its route'
check '[ "$(out)" = wan0 ]'

# Changed WAN settings that were not applied cannot be worked around.
r ip route del default dev wan0; r ip route add default via 10.1.0.1 dev wan0
r ip link add wwan0 type dummy; r ip addr add 10.3.0.2/24 dev wwan0; r ip link set wwan0 up
r ip route add default via 10.3.0.1 dev wwan0 metric 1
start
wait_for 20 '[ "$(state)" = wan ]' 'the daemon runs next to a third uplink'
check 'routes | grep -q "dev wwan0 *metric 1"'
upstream w down
wait_for 60 '[ "$(state)" = blocked ]' 'unapplied WAN settings are reported'
stop

# What the README promises, with the real intervals.
r ip link del wwan0; upstream w up
r ip route del default dev wan0; r ip route add default via 10.1.0.1 dev wan0 metric 100
start real
wait_for 10 '[ "$(state)" = wan ]' 'both lines work'
sent=$(probes w); seen=$(pids); sleep 20
check '[ "$(probes w)" -le $((sent + 5)) ]'
check '[ "$(pids)" = "$seen" ]'; check '[ "$(pids | wc -l)" = 2 ]'
echo 'ok: a healthy WAN costs one ping every 5 seconds and no new process'
# At worst every probe runs into its timeout, and the first target never answers.
: > "$T/hang"
upstream m down; upstream m up 8.8.8.8; upstream w down
wait_for 20 '[ "$(state)" = usb ]' 'a dead upstream is left within 20 seconds'
rm "$T/hang"
upstream w up 1.1.1.1
wait_for 75 '[ "$(state)" = wan ]' 'a recovered upstream is used after about a minute'

# A WAN that keeps failing has to answer longer each time.
stop; upstream w up; start flapping
wait_for 10 '[ "$(state)" = wan ]' 'the WAN works'
for least in 5 11 23; do
	upstream w down
	wait_for 30 '[ "$(state)" = usb ]' 'it fails'
	upstream w up; began=$(date +%s)
	wait_for 60 '[ "$(state)" = wan ]' 'it is back'
	check '[ $(($(date +%s) - began)) -ge "$least" ]'
done

upstream w down
wait_for 30 '[ "$(state)" = usb ]' 'it fails'
upstream m down; upstream w up
wait_for 15 '[ "$(state)" = wan ]' 'it need not prove itself any longer if the modem is dead'
upstream m up

# The standing ping ends now and then. That is not a silent WAN.
stop; start short
wait_for 10 '[ "$(state)" = wan ]' 'the WAN works'
seen=$(pids); sent=$(probes w)
wait_for 20 '[ "$(probes w)" -ge $((sent + 8)) ]' 'a new ping follows an ended one'
check '[ "$(pids)" != "$seen" ]'; check '[ "$(state)" = wan ]'
check '[ "$(probes w)" -le $((sent + 9)) ]' # no check of all targets in between
stop; start real
wait_for 10 '[ "$(state)" = wan ]' 'both lines work again'

# Events and a stop in the middle of the probes.
: > "$T/hang"; : > "$T/curls"; upstream w down
wait_for 60 '[ -s "$T/curls" ]' 'HTTPS is asked'
event wan; event wan; stop; check clean
echo 'ok: a stop during the probes leaves nothing behind'
echo 'all failover checks passed'
