# Shared by the fan daemon and its rpcd plugin.
RUN=/var/run/tr3600-fan
LOCK=/var/lock/tr3600-fan.lock
CONFIG=/etc/config/tr3600_fan
# On the same filesystem, but where neither uci nor sysupgrade picks it up.
BACKUP=/etc/tr3600_fan.backup

# "temperature:percent" points. Below the first and above the last the curve is flat.
# Balanced and strong pass through the five speeds of the device tree curve.
QUIET='48:0 50:25 70:35 80:60 88:100'
BALANCED='38:0 40:25 65:44 72:63 80:82 88:100'
STRONG='38:0 40:25 55:44 62:63 70:82 78:100'
FULL='30:100 100:100'

find_hardware() {
	local d name
	ZONE= FAN=
	for d in /sys/class/thermal/thermal_zone* /sys/class/hwmon/hwmon*; do
		name=
		[ -f "$d/type" ] && read -r name < "$d/type"
		[ -f "$d/name" ] && read -r name < "$d/name"
		case "$name" in
			cpu-thermal) ZONE=$d;;
			pwmfan) FAN=$d;;
		esac
	done
	[ -n "$ZONE" ] && [ -n "$FAN" ]
}

# 2-8 points, 30-100 C strictly rising, 0-100% never falling.
valid_curve() {
	local point n=0 temp=29 percent=0
	case "$1" in ''|*[!0-9:\ ]*) return 1;; esac
	for point in $1; do
		case "$point" in
			[1-9][0-9]:[0-9]|[1-9][0-9]:[1-9][0-9]|[1-9][0-9]:100|100:[0-9]|100:[1-9][0-9]|100:100) ;;
			*) return 1;;
		esac
		[ "${point%:*}" -gt "$temp" ] && [ "${point#*:}" -ge "$percent" ] || return 1
		temp=${point%:*} percent=${point#*:} n=$((n + 1))
	done
	[ "$n" -ge 2 ] && [ "$n" -le 8 ]
}

valid_pwm() {
	case "$1" in ''|*[!0-9]*|0?*|????*) return 1;; esac
	[ "$1" -le 255 ]
}

# CURVE is empty if the saved one is missing or unusable. The previous version saved a
# mode instead. Without a calibration, assume the lowest device tree level turns the
# fan and start it at full output.
load_config() {
	CURVE=$(uci -q get tr3600_fan.main.curve)
	if [ -z "$CURVE" ]; then
		case "$(uci -q get tr3600_fan.main.mode)" in
			auto) CURVE=$BALANCED;;
			boost) CURVE=$STRONG;;
			full) CURVE=$FULL;;
		esac
	fi
	valid_curve "$CURVE" || CURVE=
	MIN_PWM=$(uci -q get tr3600_fan.calibration.min_pwm)
	valid_pwm "$MIN_PWM" || MIN_PWM=64
	START_PWM=$(uci -q get tr3600_fan.calibration.start_pwm)
	valid_pwm "$START_PWM" || START_PWM=255
	SPEEDS=$(uci -q get tr3600_fan.calibration.speeds)
}

# BusyBox flock has no timeout.
lock() {
	local n=0
	until flock -n 9; do
		n=$((n + 1))
		[ "$n" -lt 3 ] || return 1
		sleep 1
	done
}

# Replace a section by "type name value...", or change nothing. uci reports success
# even if /tmp or the disk is full, so compare the result with what it has to be.
# The section moves to the end of the file: if it is complete, so is the rest.
replace() {
	local section=tr3600_fan.$1 wanted
	shift
	cp "$CONFIG" "$BACKUP" 2>/dev/null || { rm -f "$BACKUP"; return 1; }
	wanted="$section=$1"
	uci -q delete "$section"
	uci -q set "$wanted"
	shift
	while [ $# -gt 0 ]; do
		uci -q set "$section.$1=$2"
		wanted="$wanted
$section.$1='$2'"
		shift 2
	done
	if uci -q commit tr3600_fan && [ "$(uci -q show "$section")" = "$wanted" ]; then
		rm -f "$BACKUP"
		return
	fi
	uci -q revert tr3600_fan
	mv -f "$BACKUP" "$CONFIG"
	return 1
}

# Clean up after a save that was cut short.
repair() {
	if [ -s "$CONFIG" ]; then rm -f "$BACKUP"; else mv -f "$BACKUP" "$CONFIG"; fi
}

store() { (lock && replace "$@") 9>"$LOCK"; }
recover() { [ ! -f "$BACKUP" ] || (lock && repair) 9>"$LOCK"; }
