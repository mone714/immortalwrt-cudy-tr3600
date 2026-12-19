#!/bin/sh
# Run the scripts that make a USB network card a second WAN, and the port page's
# middle layer, on real uci and Lua. They write to /etc/config, so this only runs
# in a throwaway container of the firmware's own root file system:
#   docker run --rm -v "$PWD:/src:ro" IMAGE sh /src/tests/usb_wan.sh
set -eu
[ -e /.dockerenv ] || { echo 'needs a throwaway container' >&2; exit 2; }
FILES=$(cd "$(dirname "$0")/.." && pwd)/package/luci-app-tr3600-usb/files
T=$(mktemp -d)
mkdir -p "$T/net" "$T/bin" /var/lock /etc/config
for tool in ubus fw4 ifup ifdown logger; do
	printf '#!/bin/sh\necho "%s $*" >> %s\n' "$tool" "$T/calls" > "$T/bin/$tool"
	chmod 755 "$T/bin/$tool"
done
printf '#!/bin/sh\n' > /etc/init.d/firewall
sed "s#/sys/class/net#$T/net#g; s#/var/run/#$T/#; s#^export PATH=#&$T/bin:#" "$FILES/usr/libexec/rpcd/tr3600.usb" > "$T/usb"
chmod 755 "$T/usb"
mkdir -p "$T/lua/luci"
sed "s#/sys/class/net#$T/net#" "$FILES/usr/lib/lua/luci/tr3600_ports.lua" > "$T/lua/luci/tr3600_ports.lua"
cat > "$T/page.lua" <<END
-- page.lua view|save: what the page or the backend gets; "finish" runs the rest
package.path = "$T/lua/?.lua;" .. package.path
local jsonc, util = require "luci.jsonc", require "luci.util"
util.ubus = function(_, method, args)
  local input = os.tmpname()
  local file = io.open(input, "w"); file:write(jsonc.stringify(args), "\n"); file:close()
  -- What hotplug does between the first look and the answer of the backend
  asked = (asked or 0) + 1
  if asked == 2 and os.getenv("MEANWHILE") then os.execute(os.getenv("MEANWHILE")) end
  local pipe = io.popen("$T/usb call " .. method .. " < " .. input)
  local answer = jsonc.parse(pipe:read("*a")); pipe:close(); os.remove(input)
  return answer
end
local ports = require "luci.tr3600_ports"
if arg[1] == "view" then return print(ports.view(arg[2])) end
local body, finish = ports.save(arg[2])
if not body then return print("refused " .. finish) end
print(body)
if arg[3] == "finish" then local failed = finish(); if failed then print("failed " .. failed) end end
END

n=0
check() { # name, expected, actual
	n=$((n + 1))
	if [ "$2" = "$3" ]; then echo "ok $n $1"; else printf 'not ok %s %s\n  expected: %s\n  actual:   %s\n' "$n" "$1" "$2" "$3"; exit 1; fi
}
card() { mkdir -p "$T/usb1/1-1/1-1:1.0" "$T/net/$1"; ln -sfn "$T/usb1/1-1/1-1:1.0" "$T/net/$1/device"; }
pull() { rm -rf "$T/net/$1"; }
fresh() {
	rm -rf "$T/net" /tmp/.uci; mkdir -p "$T/net/eth0" "$T/net/eth1"; : > "$T/calls"
	printf 'config system\n' > /etc/config/system
	cat > /etc/config/network <<-END
		config device
			option name br-lan
			option type bridge
			list ports eth1
		config interface lan
			option device br-lan
			option proto static
		config interface wan
			option device eth0
			option proto dhcp
	END
	cat > /etc/config/firewall <<-END
		config zone
			option name lan
			list network lan
			option input ACCEPT
		config zone
			option name wan
			list network wan
			list network wan6
			option input REJECT
			option masq 1
	END
}
get() { uci -q get "network.$1" || echo -; }
line() { echo "$(get usbwan) $(get usbwan.device) $(get usbwan.disabled) $(get usbwan.metric)"; }
zones() { uci show firewall | sed -n 's/.*network=//p' | tr -d "'" | tr '\n' ';'; }
defaults() { (. "$FILES/etc/uci-defaults/90-tr3600-usb"); }
auto() { "$T/usb" auto "$1"; }
quiet() { : > "$T/calls"; "$@" > /dev/null; grep -c 'network reload' "$T/calls" || true; }
rows() { # name=device,device ...
	local out= row devices
	for row in "$@"; do
		devices=$(echo "${row#*=}" | sed 's/[^,]\{1,\}/"&"/g')
		out="$out${out:+,}{\"name\":\"${row%%=*}\",\"proto\":\"dhcp\",\"firewallType\":\"x\",\"devices\":[$devices]}"
	done
	echo "$out"
}
save() { # seen row...
	local seen=$(echo "$1" | sed 's/[^,]\{1,\}/"&"/g')
	shift
	lua "$T/page.lua" save "{\"configs\":[$(rows "$@")],\"seen\":[$seen]}" finish
}
sent() { echo "$1" | head -n 1 | jsonfilter -e '@.configs[*]' | while read -r row; do
	echo "$(echo "$row" | jsonfilter -e @.name)=$(echo "$row" | jsonfilter -e '@.devices[*]' | tr '\n' ',')"; done | tr '\n' ' '; }

fresh; defaults
check 'nothing is made in advance' '- - - - 100' "$(line) $(get wan.metric)"
auto eth1; auto wlan0
check 'only USB cards count' '- - - -' "$(line)"
card eth2; auto eth2
check 'a card becomes the second WAN' 'interface eth2 0 200 lan;wan wan6 usbwan;' "$(line) $(zones)"
check 'and changes nothing the second time' 0 "$(quiet auto eth2)"
pull eth2; card usb0; auto usb0
check 'one of another name takes its place' 'interface usb0 0 200' "$(line)"
defaults
check 'an upgrade happens once' 'interface usb0 0 200' "$(line)"

fresh; uci set network.wan.metric=300; uci commit network; card eth2; auto eth2
check 'it stays behind the wired WAN' 'interface eth2 0 400' "$(line)"

fresh; card eth2; uci add_list network.@device[0].ports=eth2; uci commit network; auto eth2
check 'a card of the LAN stays there' '- - - -' "$(line)"

fresh; mv /etc/config/network "$T/network"; : > /etc/config/network; card eth2; auto eth2
check 'nothing happens before the settings exist' '- - - -' "$(line)"

fresh; card eth2; auto eth2; uci -q delete system.@imm_init[0].tr3600_usbwan || true; defaults
check 'the interface an earlier version made is taken back' '- - - - lan;wan wan6;' "$(line) $(zones)"
fresh; card eth2; auto eth2; uci set network.usbwan.metric=250; uci commit network; defaults
check 'unless it was changed' 'interface eth2 0 250' "$(line)"
fresh; card eth2; auto eth2; uci set network.usbwan.disabled=1; uci commit network; defaults; auto eth2
check 'or turned off' 'interface eth2 1 200' "$(line)"

fresh; card eth2; auto eth2
answer='{"result":{"devices":[{"name":"eth0"},{"name":"eth1"},{"name":"eth2"}],"interfaces":[{"name":"lan","deviceNames":["eth1"],"ports":[]},{"name":"usbwan","deviceNames":["eth2"]},{"name":"wan","deviceNames":["eth0"]}]}}'
view() { lua "$T/page.lua" view "$answer"; }
wan() { view | jsonfilter -e '@.result.interfaces[@.name="wan"].deviceNames[*]' | tr '\n' ' '; }
check 'the page shows the card with the WAN' 'eth0 eth2 ' "$(wan)"
check 'as a USB card, without a row of its own' 'true lan wan ' "$(view | jsonfilter -e '@.result.devices[@.name="eth2"].usb') $(view | jsonfilter -e '@.result.interfaces[*].name' | tr '\n' ' ')"
check 'empty lists stay lists' 1 "$(view | grep -c '"ports": *\[ *\]')"
check 'errors pass unchanged' '{"error":"Forbidden"}' "$(lua "$T/page.lua" view '{"error":"Forbidden"}')"

: > "$T/calls"
out=$(save eth0,eth1,eth2 wan=eth0,eth2 lan=eth1)
check 'the backend never sees two devices on a WAN' 'wan=eth0, lan=eth1, usbwan=eth2, ' "$(sent "$out")"
check 'nor the list of what was seen' 0 "$(echo "$out" | grep -c seen)"
check 'an unchanged page does not interrupt the line' 0 "$(grep -c . "$T/calls")"
out=$(save eth0,eth1 wan=eth0 lan=eth1)
check 'a card the page did not show yet stays on' 'interface eth2 0 200' "$(line)"
out=$(save eth0,eth1,eth2 wan=eth0 lan=eth1)
check 'unchecking turns it off' 'interface eth2 1 200 eth0 ' "$(line) $(wan)"
auto eth2
check 'also for the next time it is plugged in' 'interface eth2 1 200' "$(line)"
out=$(save eth0,eth1,eth2 wan=eth0,eth2 lan=eth1)
check 'checking turns it on again' 'interface eth2 0 200 eth0 eth2 ' "$(line) $(wan)"
out=$(save eth0,eth1,eth2 wan=eth0 lan=eth1,eth2)
check 'the LAN may have it' 'wan=eth0, lan=eth1,eth2, usbwan= ' "$(sent "$out")"
uci -q del_list network.@device[0].ports=eth2; uci -q delete network.usbwan.device; uci commit network
out=$(save eth0,eth1,eth2 wan=eth0 lan=eth1)
auto eth2
check 'and is not a WAN again once the LAN lets go' 'interface eth2 1 200' "$(line)"
out=$(save eth0,eth1,eth2 wan=eth0,eth2 lan=eth1)
pull eth2
out=$(save eth0,eth1,eth2 wan=eth0,eth2 lan=eth1)
check 'a card that left while the page was open is no wired port' 'wan=eth0, lan=eth1, usbwan=eth2, interface eth2 0 200' "$(sent "$out")$(line)"
card usb0; auto usb0
out=$(save eth0,eth1,eth2 wan=eth0,eth2 lan=eth1)
check 'nor one that came back with another name' 'wan=eth0, lan=eth1, usbwan=usb0, interface usb0 0 200' "$(sent "$out")$(line)"
pull usb0; card eth2; auto eth2; pull eth2
out=$(save eth0,eth1 wan=eth0 lan=eth1)
check 'an absent card keeps its interface' 'wan=eth0, lan=eth1, usbwan=eth2, interface eth2 0 200' "$(sent "$out")$(line)"
card eth2
uci delete network.usbwan; uci delete network.wan.device; uci commit network
out=$(save eth0,eth1,eth2 wan=eth2 lan=eth0,eth1)
check 'it may be the only WAN' 'wan= lan=eth0,eth1, interface eth2 0 200' "$(sent "$out")$(line)"
check 'and the backend finds a device to take away' none "$(get wan.device)"
uci set network.usbwan.usb_manager=0; uci commit network
before=$(uci show network)
check 'an interface of the user is refused' refused "$(save eth0,eth1,eth2 wan=eth0,eth2 lan=eth1 | cut -d' ' -f1)"
check 'and left as it is' "$before" "$(uci show network)"
check 'nothing is left unsaved' '' "$(uci changes)"

fresh
out=$(MEANWHILE="mkdir -p $T/usb1/1-1/1-1:1.0 $T/net/eth2; ln -s $T/usb1/1-1/1-1:1.0 $T/net/eth2/device" save eth0,eth1 wan=eth0 lan=eth1)
check 'a card plugged in during a save gets its interface' 'interface eth2 0 200' "$(line)"
fresh; card eth2; auto eth2
moved="rm -r $T/net/eth2; mkdir $T/net/usb0; ln -s $T/usb1/1-1/1-1:1.0 $T/net/usb0/device"
out=$(MEANWHILE="$moved" save eth0,eth1,eth2 wan=eth0,eth2 lan=eth1)
check 'one that changed its name during a save is followed' 'interface usb0 0 200' "$(line)"
fresh; card eth2; auto eth2
out=$(MEANWHILE="rm $T/net/eth2/device" save eth0,eth1,eth2 wan=eth0 lan=eth1)
pull eth2; card eth2; auto eth2
check 'one unchecked stays off' 'interface eth2 1 200' "$(line)"
fresh; card eth2; auto eth2; pull eth2
out=$(MEANWHILE="mkdir $T/net/usb0; ln -s $T/usb1/1-1/1-1:1.0 $T/net/usb0/device" save eth0,eth1,eth2 wan=eth0 lan=eth1)
check 'also if it had just left' 'interface eth2 1 200' "$(line)"
fresh; card eth2; auto eth2; uci set network.usbwan.usb_auto=0; uci commit network
out=$(MEANWHILE="$moved" save eth0,eth1,eth2 wan=eth0,eth2 lan=eth1)
check 'unless the user chose the card by name' 'interface eth2 0 200' "$(line)"

fresh; card eth2; auto eth2; uci delete network.wan; uci commit network
out=$(save eth0,eth1,eth2 lan=eth1 usbwan=eth2)
check 'an unchanged page without a wired WAN keeps the line' 'lan=eth1, usbwan=eth2, interface eth2 0 200' "$(sent "$out")$(line)"
out=$(save eth0,eth1,eth2 lan=eth1 usbwan=)
check 'and there it can be turned off' 'interface eth2 1 200' "$(line)"
answer='{"result":{"devices":[{"name":"eth2"}],"interfaces":[{"name":"usbwan","deviceNames":["eth2"]}]}}'
check 'and is shown so' 1 "$(view | grep -c '"deviceNames": *\[ *\]')"
out=$(save eth0,eth1,eth2 lan=eth1 usbwan=)
check 'and stays off' 'lan=eth1, usbwan=eth2, interface eth2 1 200' "$(sent "$out")$(line)"
out=$(save eth0,eth1,eth2 lan=eth1 usbwan=eth2)
check 'and on again' 'interface eth2 0 200' "$(line)"

fresh; card eth2; touch "$T/net/eth2/phy80211"; auto eth2; card wwan0; auto wwan0
check 'radios and QMI modems are left alone' '- - - -' "$(line)"
fresh; card eth2; auto eth2; uci set network.usbwan.peerdns=0; uci commit network; defaults
check 'an interface with own settings survives the upgrade' 'interface eth2 0 200 0' "$(line) $(get usbwan.peerdns)"

# rpcd kills a call that takes too long; a service started by it lives on.
fresh; card eth2
printf '#!/bin/sh\nsleep 30 &\nsleep 30\n' > /etc/init.d/firewall; chmod 755 /etc/init.d/firewall
echo '{"device":"eth2"}' | "$T/usb" call choose > /dev/null & call=$!
until [ "$(uci -q get network.usbwan)" = interface ]; do sleep 1; done; sleep 1
kill -9 "$call" 2> /dev/null; wait "$call" 2> /dev/null || true
printf '#!/bin/sh\n' > /etc/init.d/firewall
uci set network.lan.mtu=1400; auto eth2
check 'and what others have not saved yet is left alone' "network.lan.mtu='1400'" "$(uci changes)"
uci revert network
check 'a killed call leaves no lock behind' true "$(echo '{}' | "$T/usb" call disable | jsonfilter -e @.ok)"

fresh; card eth2; mv "$T/bin/fw4" "$T/fw4"
printf '#!/bin/sh\n: > %s/checking\nsleep 2\n' "$T" > "$T/bin/fw4"; chmod 755 "$T/bin/fw4"
echo '{"device":"eth2"}' | "$T/usb" call choose > /dev/null & call=$!
until [ -e "$T/checking" ]; do sleep 1; done
kill -9 "$call" 2> /dev/null; wait "$call" 2> /dev/null || true
mv "$T/fw4" "$T/bin/fw4"; : > "$T/calls"
check 'one killed before it committed is done over' 'true  interface eth2 0 200 1' "$(echo '{"device":"eth2"}' | "$T/usb" call choose | jsonfilter -e @.ok) $(uci changes) $(line) $(grep -c 'network reload' "$T/calls")"
rm -rf "$T"
