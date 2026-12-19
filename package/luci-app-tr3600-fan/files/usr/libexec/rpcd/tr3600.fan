#!/bin/sh
# LuCI backend. Only the daemon writes the fan; tests are requested from it.
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
. /usr/share/libubox/jshn.sh
. /usr/lib/tr3600-fan.sh
WIFI=/var/run/tr3600-wifi-temp
WIFI_LIMIT=15   # seconds a reading stays good
UNSAVED='保存失败：存储空间已满、只读，或另一项保存正在进行。'

reply() {
	json_init
	json_add_boolean ok "$1"
	json_add_string message "$2"
	json_dump
}
running() { local pid; read -r pid 2>/dev/null < "$RUN/pid" && kill -0 "$pid" 2>/dev/null; }
phase() { PHASE= PROGRESS=; read -r PHASE PROGRESS 2>/dev/null < "$RUN/state"; }
request() {
	echo "$*" 2>/dev/null > "$RUN/request.$$" && mv -f "$RUN/request.$$" "$RUN/request" && return
	rm -f "$RUN/request.$$"
	return 1
}
# Show the phase of a test before the daemon takes the request.
begin() {
	echo "$1" > "$RUN/state"
	shift
	if request "$@"; then reply 1 ''; return; fi
	echo "${PHASE:-idle}" > "$RUN/state"
	reply 0 '请求未送达，请重试。'
}
# Report a readable integer, leave it out otherwise.
add_value() { local value; [ -r "$2" ] && read -r value 2>/dev/null < "$2" && json_add_int "$1" "$value"; }

wifi_age() { local time now; AGE=99; read -r now _ < /proc/uptime; read -r time 2>/dev/null < "$WIFI" && AGE=$((${now%.*} - time)); }
# tr3600-wifi-temp explains why these are not read here.
refresh_wifi() {
	wifi_age
	if [ "$AGE" -ge "$WIFI_LIMIT" ]; then
		/usr/libexec/tr3600-wifi-temp wait
		wifi_age
	elif [ "$AGE" -ge 4 ]; then
		/usr/libexec/tr3600-wifi-temp
	fi
}

status() {
	local d name key value AGE
	find_hardware
	load_config
	phase
	json_init
	json_add_boolean running "$(running && echo 1 || echo 0)"
	add_value temp "$ZONE/temp"
	add_value pwm "$FAN/pwm1"
	add_value rpm "$FAN/fan1_input"
	json_add_string curve "$CURVE"
	json_add_object presets
	json_add_string quiet "$QUIET"
	json_add_string balanced "$BALANCED"
	json_add_string strong "$STRONG"
	json_add_string full "$FULL"
	json_close_object
	if uci -q get tr3600_fan.calibration >/dev/null; then
		json_add_object calibration
		json_add_int min_pwm "$MIN_PWM"
		json_add_int start_pwm "$START_PWM"
		json_add_string speeds "$SPEEDS"
		json_close_object
	fi
	json_add_string phase "${PHASE:-idle}"
	json_add_int progress "${PROGRESS:-0}"
	json_add_array sensors
	refresh_wifi
	for d in /sys/class/hwmon/hwmon*; do
		[ -r "$d/temp1_input" ] || continue
		read -r name < "$d/name"
		json_add_object ''
		json_add_string name "$name"
		case "$name" in
			mt7996_*) [ "$AGE" -ge "$WIFI_LIMIT" ] || while read -r key value; do
				[ "$key" != "$name" ] || json_add_int temp "$value"
			done < "$WIFI";;
			*) add_value temp "$d/temp1_input";;
		esac
		json_close_object
	done
	json_close_array
	json_dump
}

save() {
	local input curve
	IFS= read -r input
	json_load "$input" 2>/dev/null || { reply 0 '请求格式错误'; return; }
	json_get_var curve curve
	valid_curve "$curve" || { reply 0 '曲线无效：需要 2–8 个点，温度 30–100 °C 递增，转速 0–100% 不下降。'; return; }
	store main fan curve "$curve" || { reply 0 "$UNSAVED"; return; }
	/etc/init.d/tr3600-fan reload >/dev/null 2>&1
	running && reply 1 '已保存风扇曲线。' || reply 0 '已保存，但风扇控制服务未运行，曲线尚未生效。'
}

calibrate() {
	running || { reply 0 '风扇控制服务未运行。'; return; }
	phase
	case "$PHASE" in running|manual) reply 0 '已有测试正在进行。'; return;; esac
	begin 'running 0' calibrate
}

cancel() {
	running || { reply 0 '风扇控制服务未运行。'; return; }
	if request cancel; then reply 1 '已恢复自动控制。'; else reply 0 '请求未送达，请重试。'; fi
}

# Try an output, or keep it as the lowest one that turns the fan.
manual() {
	local input pwm
	IFS= read -r input
	json_load "$input" 2>/dev/null || { reply 0 '请求格式错误'; return; }
	json_get_var pwm pwm
	valid_pwm "$pwm" || { reply 0 '输出值无效。'; return; }
	running || { reply 0 '风扇控制服务未运行。'; return; }
	phase
	if [ "$1" = output ]; then
		[ "$PHASE" != running ] || { reply 0 '已有测试正在进行。'; return; }
		begin manual output "$pwm"
		return
	fi
	[ "$PHASE" = manual ] && [ "$pwm" -gt 0 ] || { reply 0 '请先拖动滑块试转。'; return; }
	store calibration calibration min_pwm "$pwm" || { reply 0 "$UNSAVED"; return; }
	/etc/init.d/tr3600-fan reload >/dev/null 2>&1
	if request cancel; then
		reply 1 '已记录最低可转输出，恢复自动控制。'
	else
		reply 0 '已记录最低可转输出，但试转未能结束，请重试。'
	fi
}

case "$1" in
	list) echo '{"status":{},"save":{"curve":""},"calibrate":{},"cancel":{},"output":{"pwm":0},"record":{"pwm":0}}';;
	call) case "$2" in
		status) status;;
		save) save;;
		calibrate) calibrate;;
		cancel) cancel;;
		output|record) manual "$2";;
		*) reply 0 '不支持的操作';;
	esac;;
	*) exit 1;;
esac
