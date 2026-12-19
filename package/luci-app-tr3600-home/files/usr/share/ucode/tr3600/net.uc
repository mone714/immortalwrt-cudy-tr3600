// Shared by the home page backend and its history recorder.
'use strict';

import { basename, glob, open, readfile } from 'fs';
import { connect } from 'ubus';

export const NET = '/sys/class/net';

// Monotonic milliseconds
export function now() {
	const t = clock(true);
	return t[0] * 1000 + int(t[1] / 1000000);
};

let bus, silent = 0;

// The answer of another daemon, or null. All questions share one connection:
// ucode never closes one by itself, not even when nothing refers to it.
export function ask(object, method, args) {
	const started = now();
	if (started < silent)
		return null;
	bus ??= connect(null, 3);
	const answer = bus?.call(object, method, args);
	if (answer == null) {
		// ubusd may have been restarted: connect again next time.
		bus?.disconnect();
		bus = null;
		// All of rpcd waits along, so leave a daemon that hangs alone for a while.
		if (now() - started > 1000)
			silent = now() + 10000;
	}
	return answer;
};

export function text(path) {
	return trim(readfile(path) ?? '');
};

export function lines(path) {
	return map(split(readfile(path) ?? '', '\n'), line => trim(line));
};

// The port below a VLAN or bridge. Only its counters include packets forwarded
// by the hardware.
export function physical(device) {
	for (let lower = glob(`${NET}/${device}/lower_*`)[0]; lower; lower = glob(`${NET}/${device}/lower_*`)[0])
		device = substr(basename(lower), 6);
	return device;
};

// Where new connections leave, from the routing table in use
export function default_device() {
	let device, best;
	for (let line in lines('/proc/net/route')) {
		const route = split(line, '\t');
		if (route[1] == '00000000' && route[7] == '00000000' && route[0] != '*' && (best == null || +route[6] < best)) {
			device = route[0];
			best = +route[6];
		}
	}
	if (device)
		return device;

	// A line may offer IPv6 only. Flags: 0x2 has a gateway, 0x200 refuses.
	for (let line in lines('/proc/net/ipv6_route')) {
		const route = split(line, /[ ]+/), metric = hex(route[5]), flags = hex(route[8]);
		// tr3600-failover refuses 2000::/3 while the modem is in use.
		if (substr(route[0], 0, 4) == '2000' && route[1] == '03' && flags & 0x200)
			return null;
		if (route[1] == '00' && (flags & 0x202) == 0x2 && (best == null || metric < best)) {
			device = route[9];
			best = metric;
		}
	}
	return device;
};

// The interface a device belongs to. An IPv6 one may share it under any name.
export function owner(interfaces, device) {
	const same = filter(interfaces, item => item.up && !item.dynamic && item.l3_device == device);
	return filter(same, item => item.interface in [ 'wan', 'usbwan' ])[0] ?? same[0];
};

// With a single line a dead upstream goes unnoticed, as tr3600-failover only
// probes when there is a choice.
export function line_in_use(device, usb) {
	if (!device || text('/var/run/tr3600-failover') in [ 'offline', 'blocked' ])
		return 'off';
	return usb ? 'usb' : 'wan';
};

// Means over 1, 5 and 15 minutes
export function load() {
	const values = match(readfile('/proc/loadavg') ?? '', /^([0-9.]+) ([0-9.]+) ([0-9.]+) /);
	return values && map(slice(values, 1), value => +value);
};

// "tcp", "udp" or "other" for an entry of nf_conntrack. The same entries count
// as on LuCI's own connection page: not those closing or inside the router.
export function connection_kind(line) {
	if (substr(line, 0, 3) != 'ipv' || index(line, 'TIME_WAIT') >= 0 ||
		index(line, 'src=127.0.0.1 ') >= 0 && index(line, 'dst=127.0.0.1 ') >= 0)
		return null;
	// "ipv4     2 tcp      6 ..." and "ipv6     10 tcp      6 ..."
	const name = substr(line, ord(line, 3) == 54 ? 12 : 11, 4);
	return name == 'tcp ' ? 'tcp' : name == 'udp ' ? 'udp' : 'other';
};

export function connections() {
	const table = open('/proc/net/nf_conntrack');
	if (!table)
		return null;
	const found = { tcp: 0, udp: 0, other: 0 };
	for (let line = table.read('line'); length(line); line = table.read('line')) {
		const kind = connection_kind(line);
		if (kind)
			found[kind]++;
	}
	table.close();
	return found;
};

/* One entry covers about five minutes:
 * [ end, down, up, devices, seconds on wan, usb, off, times usb and off began,
 *   load over 1, 5, 15 minutes in hundredths, connections tcp, udp, other ]
 * end is in monotonic seconds, speeds in bytes/s; null stands for unknown.
 * Entries written by an earlier version end after the ninth value. */
export const RECORD = '/var/run/tr3600-home.json';

export function read_record() {
	let entries;
	try {
		entries = json(readfile(RECORD));
	}
	catch (e) {}
	return type(entries) == 'array' ? filter(entries, entry => type(entry) == 'array' && length(entry) >= 9 &&
		!length(filter(slice(entry, 0, 9), (value, i) => type(value) != 'int' && !(value == null && i == 3)))) : [];
};
