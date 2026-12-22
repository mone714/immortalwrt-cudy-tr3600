'use strict';
'require view';
'require rpc';
'require poll';

const call = method => rpc.declare({ object: 'tr3600.home', method, reject: true });
const getStatus = call('status'), getHistory = call('history');

const SVG = 'http://www.w3.org/2000/svg';
const LIVE = 180000, DAY = 86400000, MB = 1048576;

const ICONS = {
	cable: '<rect x="5" y="4" width="14" height="11" rx="1.5"/><path d="M9 15v5M15 15v5M9 4v4M12 4v4M15 4v4"/>',
	usb: '<rect x="7" y="9" width="10" height="11" rx="2"/><path d="M9 9V4h6v5M11 6h.01M13 6h.01M10 14h4"/>',
	router: '<rect x="2.5" y="13" width="19" height="6.5" rx="2"/><path d="M6.5 16.3h.01M9.5 16.3h.01M15 16.3h2.5M6 13V4.5M18 13V4.5M12 13V8"/>',
	wifi: '<path d="M3.5 9.5a12 12 0 0 1 17 0M6.5 12.8a7.8 7.8 0 0 1 11 0M9.4 16a3.8 3.8 0 0 1 5.2 0M12 19h.01"/>',
	pc: '<rect x="3" y="4" width="18" height="12" rx="1.5"/><path d="M9 20h6M12 16v4"/>',
	laptop: '<rect x="5" y="5" width="14" height="10" rx="1.5"/><path d="M2.5 19h19"/>',
	phone: '<rect x="7" y="3" width="10" height="18" rx="2"/><path d="M11 18h2"/>',
	tablet: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M11 18h2"/>',
	tv: '<rect x="2.5" y="5" width="19" height="12" rx="1.5"/><path d="M8 20h8"/>',
	cam: '<circle cx="12" cy="10" r="6"/><circle cx="12" cy="10" r="2"/><path d="M8 20h8M12 16v4"/>',
	nas: '<rect x="4" y="4" width="16" height="7" rx="1.5"/><rect x="4" y="13" width="16" height="7" rx="1.5"/><path d="M8 7.5h.01M8 16.5h.01"/>',
	clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.2V12l3 2"/>',
	plug: '<path d="M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4"/>'
};
// Guessed from the name only; anything else gets the icon of its link.
const KINDS = [
	['tablet', /ipad|tablet|matepad|平板/i], ['laptop', /macbook|laptop|notebook|thinkpad|笔记本/i],
	['phone', /iphone|phone|pixel|galaxy|redmi|手机/i], ['tv', /\btv\b|[-_]tv|tv[-_]|电视|投影/i],
	['nas', /\bnas\b|synology|diskstation|qnap|存储/i], ['cam', /camera|ipcam|摄像|监控/i],
	['plug', /plug|switch|lamp|light|插座|开关|空调|灯|机器人/i], ['pc', /desktop|imac|mac-?mini|\bpc\b|[-_]pc|电脑|主机/i]
];
const BANDS = { mlo: 'MLO 无线', '6g': '6 GHz 无线', '5g': '5 GHz 无线', '2g': '2.4 GHz 无线' };
const LINES = { wan: ['有线', 'wan'], usb: ['USB', 'usb'], off: ['断网', 'bad'] };

// The chart card: one entry per tab. A series is [ key, label, width ] and takes its colour from --key.
const VIEWS = {
	band: {
		label: '带宽', series: [['down', '下载', 1.6], ['up', '上传', 1.6]], area: true, floor: 20 * 1024,
		icon: '<g style="stroke:var(--down)"><path d="M8 4v15M4 15l4 4 4-4"/></g><g style="stroke:var(--up)"><path d="M16 20V5M12 9l4-4 4 4"/></g>'
	},
	load: {
		label: '负载', series: [['load1', '1 分钟', 2.4], ['load5', '5 分钟', 1.7], ['load15', '15 分钟', 1.2]], floor: 1,
		icon: '<g style="stroke:var(--load1)"><path d="M4.5 18a9 9 0 1 1 15 0M12 14l4-5"/><circle cx="12" cy="14" r="1.3"/></g>'
	},
	conn: {
		label: '连接', series: [['tcp', 'TCP', 1.6], ['udp', 'UDP', 1.6], ['other', '其他', 1.6]], floor: 20,
		icon: '<g style="stroke:var(--tcp)"><circle cx="6" cy="12" r="2.6"/><circle cx="18" cy="5.5" r="2.6"/><circle cx="18" cy="18.5" r="2.6"/><path d="M8.4 10.8l7.2-4M8.4 13.2l7.2 4"/></g>'
	}
};

const icon = name => `<svg class="ic" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name]}</svg>`;
const node = (id, name, label) => `<div data-k="${id}" class="node"><span class="ico">${icon(name)}</span><div>` +
	`<b>${label}<span class="st" data-k="${id}State"></span></b><div class="v sm" data-k="${id}Text"></div></div></div>`;
const entry = (label, key) => `<div data-r="${key}"><dt>${label}</dt><dd><span data-k="${key}"></span></dd></div>`;

const VIEW_TABS = Object.entries(VIEWS).map(([id, view]) => `<button type="button" role="tab" id="tr3600-${id}" data-view="${id}" aria-controls="tr3600-panel">` +
	`<svg class="ic" viewBox="0 0 24 24" aria-hidden="true">${view.icon}</svg>${view.label}</button>`).join('');

const PAGE = `<p class="msg" data-k="wait" role="status"></p>
<div class="in" data-k="page" hidden>
<div class="hd"><h2 data-k="title"></h2>
<p class="bar" data-k="bar"><b data-k="state" role="status"></b><span>${icon('pc')}<span data-k="online"></span></span><span>${icon('clock')}已运行<span data-k="uptime"></span></span></p></div>
<section class="p topo" data-k="topo"><svg class="w" data-k="svg" aria-hidden="true"></svg>
<div class="sats" data-k="sats" hidden></div>
<div class="up3">${node('wan', 'cable', '有线 WAN')}
<div class="rt" data-k="router">${icon('router')}<b data-k="router_name"></b><em class="role" data-k="role" hidden></em><span data-k="address"></span></div>
${node('usb', 'usb', 'USB 上网')}</div>
<div class="gs" data-k="groups"></div><span class="chip" data-k="wanChip"></span><span class="chip" data-k="usbChip" title="USB 接口速率"></span>
<p class="msg" data-k="msg" role="status"></p></section>
<section class="p net"><div class="ch"><div class="views" role="tablist" aria-label="图表">${VIEW_TABS}</div>
<div class="seg" role="group" aria-label="时段"><button type="button" data-range="live" aria-pressed="false">实时</button><button type="button" data-range="day" aria-pressed="true">24 小时</button></div></div>
<div class="panel" role="tabpanel" id="tr3600-panel" data-k="panel"><div class="now"><span class="vals" data-k="values"></span><span class="mu sm" data-k="note"></span></div>
<div class="plot" data-k="plot" tabindex="0" role="img"><svg data-k="chart"></svg><div class="tip" data-k="tip" aria-live="polite" hidden></div></div>
<div class="sum" data-k="summary"></div><div class="foot" data-k="foot"><div class="t" data-k="strip"></div><div class="lg" data-k="legend"></div></div></div></section>
<div class="two"><section class="p"><h3>网络连接</h3><dl class="kv">
${entry('当前出口', 'exit')}${entry('外网 IPv4', 'ipv4')}${entry('IPv6', 'ipv6')}${entry('DNS', 'dns')}${entry('动态域名', 'domain')}</dl></section>
<section class="p"><h3>路由器</h3><dl class="kv">
${entry('设备型号', 'model')}${entry('系统时间', 'time')}${entry('占用', 'load')}${entry('温度', 'heat')}${entry('风扇', 'fan')}${entry('USB 硬盘', 'disks')}
<div><dt>固件</dt><dd><span data-k="firmware"></span><small data-k="kernel"></small></dd></div></dl></section></div></div>`;

// The browser may refuse storage; the page then just forgets.
function recall(key) {
	try {
		return localStorage.getItem(key);
	}
	catch (e) {
		return null;
	}
}

function remember(key, value) {
	try {
		localStorage.setItem(key, value);
	}
	catch (e) {}
}

let root, ui = {}, status, received, resumed = 0, failed = false, paused = false, busy = false;

// html() is for constants and numbers. Anything the network supplies, such as
// device names, goes through text().
function html(target, value) {
	if (target._value !== value)
		target.innerHTML = target._value = value;
}

function text(target, value) {
	if (target.textContent !== value)
		target.textContent = value;
}

function bps(bytes, up) {
	const cls = up ? 's u' : 's', kb = bytes / 1024;
	if (bytes == null)
		return `<span class="${cls} z">—</span>`;
	const [value, unit] = kb >= 1024 ? [(kb / 1024).toFixed(kb >= 10240 ? 1 : 2), 'MB/s'] : [Math.round(kb), 'KB/s'];
	return `<span class="${cls}${kb < .5 ? ' z' : ''}">${value}<small>${unit}</small></span>`;
}

const both = rate => bps(rate?.down) + bps(rate?.up, true);

function size(bytes) {
	const units = ['MB', 'GB', 'TB'];
	let value = bytes / 1e6, unit = 0;
	for (; value >= 1000 && unit < 2; unit++)
		value /= 1000;
	return `${+value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
}

function duration(seconds) {
	const days = Math.floor(seconds / 86400), hours = Math.floor(seconds / 3600) % 24, minutes = Math.floor(seconds / 60) % 60;
	if (seconds < 60)
		return `${Math.round(seconds)} 秒`;
	if (days)
		return `${days} 天 ${hours} 小时`;
	return (hours ? `${hours} 小时` : '') + (hours && minutes ? ' ' : '') + (minutes ? `${minutes} 分钟` : '');
}

const link = mbps => !mbps ? '' : mbps >= 1000 ? `${mbps / 1000} Gbps` : `${mbps} Mbps`;

/* ---- clock: everything is placed on performance.now() and labelled with the router's time ---- */

let clock;

function setClock(time) {
	const offset = Date.parse(time.replace(' ', 'T') + 'Z') - performance.now();
	// It comes in whole seconds; do not let the display jump back and forth.
	if (clock == null || Math.abs(offset - clock) > 1500)
		clock = offset;
}

const wall = (t, from, to) => new Date(t + clock).toISOString().slice(from, to);

function tick() {
	if (!status || document.hidden)
		return;
	const t = performance.now();
	text(ui.time, wall(t, 0, 19).replace('T', ' '));
	text(ui.uptime, duration(status.system.uptime + (t - received) / 1000));
	// A request to a router that has gone may take long to fail.
	// Nothing was asked while updates were paused.
	if (!failed && !paused && t - Math.max(received, resumed) > 10000) {
		failed = true;
		update();
	}
}

/* ---- speeds from counters ---- */

let meters = new Map();

function meter(old, key, sample, span) {
	let samples = old.get(key)?.samples ?? [];
	const last = samples.at(-1);
	if (sample?.t == null || sample.down == null)
		return null;
	if (last && (sample.down < last.down || sample.up < last.up))
		samples = [];
	if (samples.at(-1)?.t !== sample.t)
		samples.push({ t: sample.t, down: sample.down, up: sample.up });
	while (samples.length > 2 && sample.t - samples[1].t >= span)
		samples.shift();
	const first = samples[0], seconds = (sample.t - first.t) / 1000;
	const rate = seconds ? { down: (sample.down - first.down) / seconds, up: (sample.up - first.up) / seconds } : null;
	meters.set(key, { samples, rate });
	return rate;
}

function measure() {
	const old = meters;
	meters = new Map();
	status.rate = status.exit && meter(old, `exit ${status.exit.device}`, status.exit, 0);
	for (const device of status.devices) {
		const wired = !BANDS[device.link];
		// The router reads the wired counters every three seconds, or less often
		// when its connection table is huge.
		device.rate_now = meter(old, `${device.mac} ${device.link}`, device, wired ? 9000 : 4000);
	}
}

/* ---- topology ---- */

let groups = [];
const order = {}, OPEN = 'tr3600-home-open';
const open = new Set((recall(OPEN) ?? '').split(' '));

function listLinks() {
	const found = Object.fromEntries(status.links.map(item => [item.id, item]));
	const list = status.links.filter(item => item.wired).map(item => ({
		id: item.id, name: item.max >= 1000 ? `${item.max / 1000}G 网口` : '有线网口',
		label: item.carrier ? link(item.speed) : '未接网线', on: item.carrier
	}));
	for (const id in BANDS)
		if (found[id] || !found.mlo && (id == '5g' || id == '2g'))
			list.push({ id, name: BANDS[id], label: !found[id] ? '未开启' : found[id].width ? `${found[id].width} MHz` : '', on: !!found[id] });
	return list;
}

function buildGroups(list) {
	ui.groups.replaceChildren();
	root.querySelectorAll('.chip.c').forEach(chip => chip.remove());
	ui.groups.style.setProperty('--n', list.length);
	groups = list.map(item => {
		const box = document.createElement('div'), chip = document.createElement('span');
		box.className = 'g';
		box.innerHTML = '<h4><span><span></span><i></i></span><span class="v"></span></h4><div class="ls"></div>';
		chip.className = 'chip c';
		ui.msg.before(chip);
		ui.groups.append(box);
		return { id: item.id, box, chip, title: box.querySelector('h4 span span'), note: box.querySelector('i'), rate: box.querySelector('.v'), list: box.querySelector('.ls') };
	});
	wires.forEach(wire => wire.remove());
	wires = [];
}

const address = device => (device.ips[0] ?? '').split('.').reduce((sum, part) => sum * 256 + +part, 0) || Infinity;
const volume = device => (device.down ?? 0) + (device.up ?? 0);

// The busiest so far come first when the page opens; after that nobody moves.
function arrange(id, devices) {
	const present = new Map(devices.map(device => [device.mac, device])), known = (order[id] ?? []).filter(mac => present.has(mac));
	const fresh = devices.filter(device => !known.includes(device.mac))
		.sort((a, b) => volume(b) - volume(a) || address(a) - address(b) || (a.mac < b.mac ? -1 : 1));
	order[id] = [...known, ...fresh.map(device => device.mac)];
	return order[id].map(mac => present.get(mac));
}

/* ---- satellites of a mesh, above the main router ---- */

const PLACES = { wired: '网口', '6g': '6 GHz', '5g': '5 GHz', '2g': '2.4 GHz' };
let satellites = [];

function buildSatellites(list) {
	satellites.forEach(satellite => satellite.chip.remove());
	satellites = list.map(item => {
		const box = document.createElement('div'), chip = document.createElement('span');
		box.className = 'sat';
		box.innerHTML = `<div class="sh">${icon('router')}<div><b></b><small></small></div><span class="role">子路由</span><span class="st"></span></div><div class="ls"></div>`;
		chip.className = 'chip';
		ui.msg.before(chip);
		return { id: item.id, box, chip, name: box.querySelector('b'), address: box.querySelector('small'), state: box.querySelector('.st'), list: box.querySelector('.ls') };
	});
	ui.sats.replaceChildren(...satellites.map(satellite => satellite.box));
	ui.sats.hidden = !list.length;
	ui.sats.style.setProperty('--n', list.length);
	wires.forEach(wire => wire.remove());
	wires = [];
}

// What the line between the two routers is like: [ text, state ]
function linkState(item) {
	if (!item.online)
		return ['离线', 'err'];
	if (item.link == 'wired')
		return [['有线回程', link(item.speed)].filter(Boolean).join(' · '), 'on'];
	return [['无线回程', item.rate && `${Math.round(item.rate)} Mbps`, item.signal && `${item.signal} dBm`].filter(Boolean).join(' · '), item.signal < -72 ? 'weak' : 'on'];
}

function updateSatellite(satellite, item, all) {
	const devices = item.online ? arrange(`sat ${item.id}`, all) : [], [label, state] = linkState(item);
	text(satellite.name, item.name);
	text(satellite.address, item.ips[0] ?? '');
	const title = [item.name, ...item.ips].join('\n');
	if (satellite.box.title !== title)
		satellite.box.title = title;
	text(satellite.state, item.online ? '在线' : '离线');
	satellite.state.className = `st ${item.online ? 'okt' : 'badt'}`;
	satellite.box.classList.toggle('off', !item.online);
	text(satellite.chip, label);
	satellite.chip.className = `chip ${state == 'err' ? 'err' : state == 'weak' ? 'weak' : ''}`;
	satellite.line = state;
	satellite.flow = { down: 0, up: 0 };
	for (const device of devices)
		for (const key in satellite.flow)
			satellite.flow[key] += device.rate_now?.[key] ?? 0;
	fillList(satellite, `sat ${item.id}`, devices, 4, item.online ? '没有设备' : '连接不上这台子路由');
}

function row(device) {
	const item = document.createElement('div'), name = document.createElement('span'), detail = document.createElement('small');
	const label = device.name || device.ips[0] || device.mac, wireless = device.link != 'wired' && !!BANDS[device.link];
	const kind = KINDS.find(([, pattern]) => pattern.test(device.name ?? ''))?.[0] ?? (wireless ? 'wifi' : 'cable');
	item.className = 'dv';
	item.innerHTML = icon(kind);
	name.className = 'n';
	detail.className = 'detail';
	name.append(label, detail);
	item.append(name);
	for (const key of ['down', 'up']) {
		const value = document.createElement('span');
		value.style.display = 'contents';
		value.className = key;
		item.append(value);
	}
	return item;
}

function fillRow(item, device) {
	const label = device.name || device.ips[0] || device.mac;
	const place = device.via && PLACES[device.link];
	text(item.querySelector('.detail'), (label == device.ips[0] ? device.mac : device.ips[0] ?? device.mac) + (place ? ` · ${place}` : ''));
	const title = [device.name, ...device.ips, device.mac, device.signal && `信号 ${device.signal} dBm`, device.rate && `连接速率 ${Math.round(device.rate)} Mbps`].filter(Boolean).join('\n');
	if (item.title !== title)
		item.title = title;
	html(item.querySelector('.down'), bps(device.rate_now?.down));
	html(item.querySelector('.up'), bps(device.rate_now?.up, true));
}

function updateGroup(group, info, all) {
	const devices = arrange(group.id, all), width = root.offsetWidth, cap = width <= 760 ? 4 : width >= 2000 ? 8 : 6;
	text(group.title, info.name);
	text(group.note, info.label);
	text(group.chip, info.label);
	group.chip.hidden = !info.label;
	group.chip.classList.toggle('off', !info.on);

	const known = devices.filter(device => device.rate_now);
	group.flow = { down: 0, up: 0 };
	for (const device of known)
		for (const key in group.flow)
			group.flow[key] += device.rate_now[key];
	group.on = info.on && devices.length > 0;
	html(group.rate, !devices.length ? '' : known.length ? both(group.flow) : both());
	fillList(group, group.id, devices, cap, '没有设备');
}

// The rows of a group or a satellite, the last ones folded away if there are many
function fillList(group, id, devices, cap, empty) {
	const more = devices.length > cap + 1, shown = more && !open.has(id) ? devices.slice(0, cap) : devices;
	const key = JSON.stringify([shown.map(device => [device.mac, device.name, device.ips[0]]), more && devices.length, more && open.has(id), empty]);
	if (group.key !== key) {
		const focused = group.list.contains(document.activeElement);
		group.key = key;
		group.list.replaceChildren(...shown.map(row));
		if (!devices.length)
			group.list.innerHTML = `<div class="none">${empty}</div>`;
		if (more) {
			const button = document.createElement('button');
			button.type = 'button';
			button.className = 'more';
			button.setAttribute('aria-expanded', open.has(id));
			button.textContent = open.has(id) ? '收起' : `展开其余 ${devices.length - cap} 台`;
			button.onclick = () => {
				if (!open.delete(id))
					open.add(id);
				remember(OPEN, [...open].join(' ').trim());
				update();
			};
			group.list.append(button);
			if (focused)
				button.focus();
		}
	}
	shown.forEach((device, i) => fillRow(group.list.children[i], device));
}

function activeLine() {
	if (status.line != 'wan')
		return status.line;
	// wan6 leaves through the same port.
	return status.exit.interface == 'wan' || status.exit.device == status.wan.device ? 'wan' : 'other';
}

const modem = () => [status.usb.vendor, status.usb.product].filter(Boolean).join(' ');

// [ state, colour, detail ]; a detail of null stands for the speed.
function wanState(active) {
	const wan = status.wan;
	if (!wan.configured)
		return ['未设置', 'mu', ''];
	if (!wan.carrier)
		return ['未接网线', 'mu', ''];
	if (active == 'wan')
		// Only a router with two lines checks the one in use.
		return [status.failover == 'wan' ? '已联网' : '已连接', 'okt', null];
	if (!wan.connected)
		return ['未连接', 'ambt', '网线已接，正在获取地址'];
	if (['usb', 'offline', 'blocked'].includes(status.failover))
		return ['上游断网', 'badt', '网线已接，没有流量'];
	return active == 'off' ? ['不能上网', 'badt', '没有默认路由'] : ['待命', 'mu', wan.address ?? ''];
}

function usbState(active) {
	const usb = status.usb;
	if (!usb.present)
		return ['未插入', 'mu', ''];
	if (!usb.configured)
		return ['未设置', 'mu', modem()];
	if (usb.disabled)
		return ['已停用', 'mu', modem()];
	if (!usb.connected)
		return ['未连接', 'ambt', '已插入，正在获取地址'];
	if (active == 'usb')
		return ['正在使用', 'ambt', null];
	return status.failover == 'offline' ? ['不能上网', 'badt', modem()] : ['待命', 'mu', modem()];
}

function notice(active) {
	if (failed)
		return `连接不上路由器，以下是 ${wall(received, 11, 19)} 的数据，正在重试。`;
	if (status.failover == 'blocked')
		return '有线上游断网。网络设置里有未应用的改动，暂时不能切换到 USB，请先应用或撤销。';
	if (status.failover == 'offline')
		return '有线和 USB 都不能上网，正在自动重试。';
	if (active == 'usb')
		return status.failover == 'usb' ? '有线上游断网，已自动改用 USB。恢复后会自动切回。'
			: status.wan.configured ? '有线没有连接，正在使用 USB 上网。' : '';
	if (active == 'other')
		return `正在通过接口 ${status.exit.interface} 上网。`;
	if (active == 'off' && !status.wan.connected && !status.usb.connected)
		return '没有可用的上网线路。';
	return '';
}

const exitName = active => ({ wan: '有线 WAN', usb: 'USB 上网', off: '没有可用线路' })[active] ?? status.exit.interface;

// [ text, colour ] for the bar under the title
function health(active) {
	if (failed)
		return ['连接不上路由器', 'amb'];
	if (status.failover == 'blocked')
		return ['有线上游断网', 'bad'];
	if (active == 'off' || status.failover == 'offline')
		return ['不能上网', 'bad'];
	if (active == 'usb')
		return ['正在使用 USB 上网', status.wan.configured ? 'amb' : 'ok'];
	// Only the failover check has tried the line; otherwise there is just a route.
	return [active == 'wan' && status.failover == 'wan' ? '网络正常' : '已连接', 'ok'];
}

function updateBar() {
	const [state, colour] = health(activeLine());
	text(ui.state, state);
	ui.bar.className = `bar ${colour}`;
	text(ui.online, `${status.devices.length} 台设备在线`);
}

function updateTopology() {
	const active = activeLine(), list = listLinks();
	if (list.map(item => item.id).join() != groups.map(group => group.id).join())
		buildGroups(list);
	const mesh = status.satellites ?? [], role = { main: '主路由', satellite: '子路由' }[status.role] ?? '';
	if (mesh.map(item => item.id).join() != satellites.map(item => item.id).join())
		buildSatellites(mesh);
	text(ui.role, role);
	ui.role.hidden = !role;
	const above = new Set(mesh.map(item => item.id)), at = id => status.devices.filter(device => device.via == id);
	satellites.forEach((satellite, i) => updateSatellite(satellite, mesh[i], at(satellite.id)));
	const here = status.devices.filter(device => !above.has(device.via));
	for (const [id, [state, colour, detail], chip] of [['wan', wanState(active), status.wan.carrier && status.wan.speed], ['usb', usbState(active), status.usb.present && status.usb.speed]]) {
		ui[id].className = `node ${active == id ? 'on' : colour == 'badt' ? 'err' : ''}`;
		text(ui[`${id}State`], state);
		ui[`${id}State`].className = `st ${colour}`;
		if (detail == null)
			html(ui[`${id}Text`], both(status.rate));
		else {
			ui[`${id}Text`]._value = null;
			text(ui[`${id}Text`], detail);
		}
		text(ui[`${id}Chip`], link(chip));
		ui[`${id}Chip`].hidden = !chip;
		ui[`${id}Chip`].className = `chip ${colour == 'badt' ? 'err' : active == id ? '' : 'off'}`;
	}
	text(ui.address, status.address ?? '');
	text(ui.msg, notice(active));
	groups.forEach((group, i) => updateGroup(group, list[i],
		// A device on an unknown port still belongs to the wired side.
		here.filter(device => device.link == group.id || !i && !list.some(item => item.id == device.link))));
}

/* ---- wires with a comet for each direction ---- */

// [ length, opacity, width ]: the overlapping dashes fade out towards the tail.
const TAIL = [[74, .08], [64, .08], [54, .1], [44, .12], [34, .16], [24, .22], [14, .35], [5, 1]].map(([n, a], i) => [n, a, i < 7 ? 2.4 : 3.4]);
const GAP = 230, RADIUS = 20;
let wires = [];

// A polyline with rounded corners
function route(points) {
	let path = `M${points[0]}`;
	for (let i = 1; i < points.length - 1; i++) {
		const corner = points[i], towards = point => {
			const dx = point[0] - corner[0], dy = point[1] - corner[1], length = Math.hypot(dx, dy) || 1, r = Math.min(RADIUS, length / 2);
			return [corner[0] + dx / length * r, corner[1] + dy / length * r];
		};
		path += `L${towards(points[i - 1])}Q${corner} ${towards(points[i + 1])}`;
	}
	return path + `L${points.at(-1)}`;
}

function newWire(i) {
	const path = cls => {
		const element = document.createElementNS(SVG, 'path');
		element.setAttribute('class', cls);
		ui.svg.append(element);
		return element;
	};
	const line = path('wire'), flows = {};
	for (const key of ['down', 'up']) {
		flows[key] = { speed: 0, position: (i * 67 + (key == 'up' ? 105 : 0)) % GAP, parts: TAIL.map(([length, opacity, width]) => {
			const part = path(`comet ${key == 'up' ? 'u' : 'd'}`);
			part.style.cssText = `stroke-width:${width};opacity:${opacity};stroke-dasharray:${length} ${GAP - length}`;
			return part;
		}) };
	}
	return { line, flows, remove() {
		line.remove();
		for (const key in flows)
			flows[key].parts.forEach(part => part.remove());
	} };
}

function updateWires() {
	const origin = ui.topo.getBoundingClientRect(), active = activeLine();
	if (!origin.width)
		return;
	const box = element => {
		const r = element.getBoundingClientRect();
		return { l: r.left - origin.left, r: r.right - origin.left, t: r.top - origin.top, b: r.bottom - origin.top, x: (r.left + r.right) / 2 - origin.left };
	};
	const wan = box(ui.wan), usb = box(ui.usb), router = box(ui.router), boxes = groups.map(group => box(group.box));
	const middle = (router.t + router.b) / 2, half = (router.b + boxes[0].t) / 2, spread = i => router.x + (i - (groups.length - 1) / 2) * 34;
	// Stacked groups hang on a rail at their left.
	const narrow = root.offsetWidth <= 760, above = (wan.b + router.t) / 2, rail = boxes[0].l - 10;
	// Satellites are above. On a small screen they are stacked, with the rail at their right.
	const tops = satellites.map(satellite => box(satellite.box)), under = tops.length ? Math.max(...tops.map(top => top.b)) : 0;
	const joint = tops.length ? narrow ? (under + wan.t) / 2 : (under + router.t) / 2 : 0, fan = i => router.x + (i - (tops.length - 1) / 2) * 34;
	// From the main router up, as downloads go.
	const meshPaths = tops.map((top, i) => (narrow
		? i == tops.length - 1 ? [[router.x, top.b], [router.x, router.t]]
			: [[top.r, top.t + 26], [top.r + 9, top.t + 26], [top.r + 9, joint], [router.x, joint], [router.x, router.t]]
		: Math.abs(top.x - fan(i)) < 3 ? [[top.x, top.b], [top.x, router.t]] : [[top.x, top.b], [top.x, joint], [fan(i), joint], [fan(i), router.t]]).reverse());
	const paths = narrow ? [
		[[wan.x, wan.b], [wan.x, above], [router.x - 24, above], [router.x - 24, router.t]],
		[[usb.x, usb.b], [usb.x, above], [router.x + 24, above], [router.x + 24, router.t]],
		...boxes.map(g => [[router.x, router.b], [router.x, router.b + 16], [rail, router.b + 16], [rail, g.t + 23], [g.l, g.t + 23]])
	] : [
		[[wan.r, middle], [router.l, middle]], [[usb.l, middle], [router.r, middle]],
		...boxes.map((g, i) => Math.abs(g.x - spread(i)) < 3 ? [[g.x, router.b], [g.x, g.t]] : [[spread(i), router.b], [spread(i), half], [g.x, half], [g.x, g.t]])
	];
	paths.push(...meshPaths);
	const place = (chip, x, y) => {
		chip.style.left = `${x}px`;
		chip.style.top = `${y}px`;
	};
	place(ui.wanChip, narrow ? (wan.x + router.x - 24) / 2 : (wan.r + router.l) / 2, narrow ? above : middle);
	place(ui.usbChip, narrow ? (usb.x + router.x + 24) / 2 : (usb.l + router.r) / 2, narrow ? above : middle);
	groups.forEach((group, i) => place(group.chip, (boxes[i].x + spread(i)) / 2, half));
	satellites.forEach((satellite, i) => narrow ? place(satellite.chip, tops[i].x, tops[i].b) : place(satellite.chip, (tops[i].x + fan(i)) / 2, joint));

	const on = [active == 'wan', active == 'usb', ...groups.map(group => group.on && active != 'off'), ...satellites.map(satellite => satellite.line != 'err')];
	const rates = [status.rate, status.rate, ...groups.map(group => group.flow), ...satellites.map(satellite => satellite.flow)];
	paths.forEach((points, i) => {
		const wire = wires[i] ??= newWire(i), d = route(points), dead = !i && ui.wan.classList.contains('err') || i == 1 && ui.usb.classList.contains('err') ||
			satellites[i - 2 - groups.length]?.line == 'err';
		wire.line.setAttribute('d', d);
		wire.line.setAttribute('class', `wire ${satellites[i - 2 - groups.length]?.line == 'weak' ? 'weak' : on[i] ? 'on' : dead ? 'err' : 'idle'}`);
		for (const key in wire.flows) {
			const flow = wire.flows[key], kb = on[i] && !failed ? (rates[i]?.[key] ?? 0) / 1024 : 0;
			flow.speed = kb < 1 ? 0 : 34 + Math.min(150, Math.log2(1 + kb / 12) * 15);
			flow.parts.forEach(part => {
				part.setAttribute('d', d);
				part.style.display = flow.speed ? '' : 'none';
			});
		}
	});
	moveComets(0);
	animate();
}

function moveComets(seconds) {
	for (const wire of wires)
		for (const key in wire.flows) {
			const flow = wire.flows[key];
			if (!flow.speed)
				continue;
			flow.position = (flow.position + flow.speed * seconds) % GAP;
			flow.parts.forEach((part, i) => part.style.strokeDashoffset = key == 'down' ? TAIL[i][0] - flow.position : flow.position);
		}
}

const still = matchMedia('(prefers-reduced-motion: reduce)');
let frame = 0, visible = true;

const moving = () => !still.matches && !paused && !document.hidden && visible && wires.some(wire => wire.flows.down.speed || wire.flows.up.speed);

function animate() {
	if (frame || !moving())
		return;
	let last;
	const step = time => {
		// 30 frames a second look the same here and cost half, or a quarter on fast screens.
		if (last == null || time - last > 30) {
			moveComets(last == null ? 0 : Math.min(.1, (time - last) / 1000));
			last = time;
		}
		frame = moving() ? requestAnimationFrame(step) : 0;
	};
	frame = requestAnimationFrame(step);
}

/* ---- chart ---- */

const VIEW = 'tr3600-home-view';
let chosen = VIEWS[recall(VIEW)] ? recall(VIEW) : 'band', range = 'day', history, live = [], cursor;

// The plot inside its box; the strip below uses the same left and right edge.
const EDGE = { l: 42, r: 2, t: 10, b: 24 };

// At most four even steps of 1, 2, 2.5 or 5. The floors keep idle noise small
// and the steps of connections whole.
function scale(peak) {
	const value = Math.max(peak, VIEWS[chosen].floor), bytes = chosen != 'band' ? 1 : value < MB ? 1024 : MB;
	const power = 10 ** Math.floor(Math.log10(value / bytes / 4)), step = [1, 2, 2.5, 5, 10].map(n => n * power).find(n => n >= value / bytes / 4);
	const marks = Array.from({ length: Math.ceil(value / bytes / step) + 1 }, (_, i) => +(i * step).toFixed(2));
	return { unit: chosen != 'band' ? '' : bytes == MB ? 'MB/s' : 'KB/s', marks, top: marks.at(-1) * bytes, bytes };
}

// Narrow plots show fewer points, each the mean of a longer stretch of time:
// the finest of these that leaves every point about five pixels, or three on a
// desktop, where the recorded points fit as they are. 0 keeps them that way.
const CELLS = { day: [0, 10, 15, 20, 30, 60].map(minutes => minutes * 60000), live: [0, 4, 6, 10].map(seconds => seconds * 1000) };
const NATIVE = { day: 300000, live: 2000 }, minPoint = width => width > 800 ? 3 : 5;

const pickCell = (range, width, span) => CELLS[range].find(cell => width * (cell || NATIVE[range]) / span >= minPoint(width)) ?? CELLS[range].at(-1);

// Means weighted by time over fixed cells. They sit on the clock ("offset" is what
// turns a point's time into it), so a finished cell never changes while the chart
// moves on. A value missing from every part of a cell stays missing.
function merge(points, cell, offset, keys) {
	const cells = new Map();
	for (const point of points) {
		for (let n = Math.floor((point.from + offset) / cell); n * cell - offset < point.t; n++) {
			const from = Math.max(point.from, n * cell - offset), t = Math.min(point.t, (n + 1) * cell - offset), part = t - from;
			if (part <= 0)
				continue;
			if (!cells.has(n))
				cells.set(n, { n, from, t, top: {}, weight: {}, total: {} });
			const into = cells.get(n);
			into.from = Math.min(into.from, from);
			into.t = Math.max(into.t, t);
			for (const key of keys) {
				if (point[key] == null)
					continue;
				into.total[key] = (into.total[key] ?? 0) + point[key] * part;
				into.weight[key] = (into.weight[key] ?? 0) + part;
				into.top[key] = Math.max(into.top[key] ?? 0, point[key]);
			}
		}
	}
	return [...cells.values()].sort((a, b) => a.n - b.n).map(({ n, from, t, top, weight, total }) =>
		({ n, from, t, top, ...Object.fromEntries(keys.map(key => [key, weight[key] ? total[key] / weight[key] : null])) }));
}

async function refreshHistory() {
	if (document.hidden)
		return;
	const record = await getHistory().catch(() => null), read = performance.now();
	if (record?.points) {
		// See tr3600/net.uc. Entries from an earlier version lack the later values.
		history = record.points.map(([end, down, up, count, wan, usb, off, toUsb, toOff, load1, load5, load15, tcp, udp, other]) => {
			const t = read - (record.now - end) * 1000, hundredth = value => value == null ? null : value / 100;
			return {
				t, from: t - (wan + usb + off) * 1000, down, up, count, lines: { wan, usb, off }, toUsb, toOff,
				load1: hundredth(load1), load5: hundredth(load5), load15: hundredth(load15), tcp, udp, other
			};
		});
		history.read = read;
	}
	if (status && range == 'day')
		draw();
}

// Everything the three tabs show about this moment; null where it is unknown
function present() {
	const [load1, load5, load15] = status.system.load ?? [], idle = status.line == 'off' ? 0 : null;
	return { down: status.rate?.down ?? idle, up: status.rate?.up ?? idle, load1, load5, load15, ...status.connections };
}

function recordLive() {
	const t = received, before = live.at(-1), joined = before && t - before.t < 8000, from = joined ? before.t : t - 2000;
	live.push({
		t, from, ...present(), count: status.devices.length, lines: { [status.line]: (t - from) / 1000 },
		toUsb: +(joined && status.line == 'usb' && !before.lines.usb), toOff: +(joined && status.line == 'off' && !before.lines.off)
	});
	live = live.filter(point => t - point.t < LIVE);
}

// [ line, from, to ]. The order inside one point is not recorded: it began on the line before.
function lineRuns(points) {
	const runs = [];
	let last = 'wan';
	for (const point of points) {
		let from = point.from;
		for (const line of new Set([last, 'off', 'wan', 'usb'])) {
			if (!point.lines[line])
				continue;
			const to = from + point.lines[line] * 1000, run = runs.at(-1);
			if (run?.[0] == line && from - run[2] < 60000)
				run[2] = to;
			else
				runs.push([line, from, to]);
			from = to;
			last = line;
		}
	}
	return runs;
}

const sum = (points, value) => points.reduce((total, point) => total + (value(point) || 0), 0);

function summariseLines(points) {
	const [wan, usb, off] = ['wan', 'usb', 'off'].map(line => sum(points, point => point.lines[line]));
	const toUsb = sum(points, point => point.toUsb), toOff = sum(points, point => point.toOff), parts = [];
	if (usb)
		parts.push(toUsb ? `USB 接替 ${toUsb} 次，共 ${duration(usb)}` : wan ? `使用 USB ${duration(usb)}` : '使用 USB');
	if (off)
		parts.push(toOff ? `断网 ${toOff} 次，共 ${duration(off)}` : `断网 ${duration(off)}`);
	return parts.join('；') || '有线正常';
}

const amount = (value, digits) => value == null ? '—' : value.toFixed(digits);

// [ key, label, text ] for the headline and the reading
function figures(point) {
	if (chosen == 'band')
		return null;
	return VIEWS[chosen].series.map(([key, label]) => [key, label, amount(point[key], chosen == 'load' ? 2 : 0)]);
}

const all = point => point.tcp == null ? null : point.tcp + point.udp + point.other;

const swatch = (key, id = chosen) => `<i style="background:var(--${key});height:${VIEWS[id].series.find(item => item[0] == key)[2] * 1.6}px"></i>`;

let aside = '';

function headline() {
	const now = present();
	html(ui.values, figures(now)?.map(([key, label, value]) => `<span class="fig">${swatch(key)}<em>${label}</em><b>${value}</b></span>`).join('') ?? '');
	text(ui.note, [chosen == 'conn' && `合计 ${amount(all(now), 0)}`, aside].filter(Boolean).join('，'));
}

function draw() {
	const { series, area } = VIEWS[chosen], band = chosen == 'band', day = range == 'day';
	const foot = unit => html(ui.legend, VIEWS.band.series.map(([key, name]) => `<span>${swatch(key, 'band')}${name}（${unit}）</span>`).join('') +
		(day ? '<span><i class="b"></i>在线设备数</span>' : '') + Object.values(LINES).map(([name, colour]) => `<span><i style="background:var(--${colour})"></i>${name}</span>`).join(''));
	if (!ui.legend._value || !band)
		foot('MB/s');
	// The other tabs give the height of the strip and its legend to the plot, so the card stays as tall.
	ui.panel.style.setProperty('--foot', band ? '0px' : `${ui.foot.offsetHeight}px`);
	const width = ui.plot.clientWidth, height = ui.plot.clientHeight;
	if (!width || clock == null)
		return;
	const span = day ? DAY : LIVE, now = day ? performance.now() : live.at(-1)?.t ?? performance.now(), start = now - span;
	const points = ((day ? history : live) ?? []).filter(point => point.t > start), gap = day ? 90000 : 4000;
	const runs = band ? lineRuns(points) : [];
	const l = EDGE.l, r = width - EDGE.r, t = EDGE.t, b = height - EDGE.b;
	const keys = series.map(([key]) => key), cell = pickCell(range, r - l, span);
	const shown = (cell ? merge(points, cell, clock, [...keys, 'count']) : points).filter(point => keys.some(key => point[key] != null));
	const joined = (before, point) => cell ? point.n == before.n + 1 : point.from - before.t < gap;
	const axis = scale(Math.max(0, ...shown.flatMap(point => series.map(([key]) => point[key] ?? 0))));
	const middle = point => (Math.max(point.from, start) + point.t) / 2;
	const x = time => +(l + Math.max(0, time - start) / span * (r - l)).toFixed(1), y = value => +(b - value / axis.top * (b - t)).toFixed(1);

	let columns = '';
	if (band && day) {
		const full = Math.max(16, ...points.map(point => point.count * 1.25)), hour = [1, 2, 3, 4, 6].find(hours => (r - l) * hours / 24 >= 16) * 3600000;
		for (let from = Math.floor((start + clock) / hour) * hour - clock; from < now; from += hour) {
			const inside = points.filter(point => point.count != null && point.t > from && point.t <= from + hour);
			if (!inside.length)
				continue;
			const count = sum(inside, point => point.count) / inside.length, h = Math.round((b - t) * count / full / 4) * 4;
			const x1 = x(Math.max(from, inside[0].from)), x2 = x(Math.min(from + hour, now));
			columns += `<rect x="${x1}" y="${b - h}" width="${Math.max(0, x2 - x1)}" height="${h}" fill="url(#tr3600-cells)"/>`;
		}
	}

	const shape = ([key, , stroke]) => {
		const pieces = [];
		for (const point of shown) {
			const run = pieces.at(-1);
			if (point[key] == null)
				continue;
			if (run && joined(run.at(-1), point))
				run.push(point);
			else
				pieces.push([point]);
		}
		let fill = '', line = '';
		for (const run of pieces) {
			// each value in the middle of its time, held to both ends of the run
			const x0 = x(run[0].from), x1 = x(run.at(-1).t);
			const path = `${x0} ${y(run[0][key])}` + run.map(point => `L${x(middle(point))} ${y(point[key])}`).join('') + `L${x1} ${y(run.at(-1)[key])}`;
			line += `M${path}`;
			fill += `M${x0} ${b}L${path}L${x1} ${b}Z`;
		}
		return (area ? `<path d="${fill}" fill="url(#tr3600-${key})"/>` : '') + `<path class="la" d="${line}" style="stroke:var(--${key});stroke-width:${stroke}"/>`;
	};
	const grid = axis.marks.map(mark => {
		const at = Math.round(y(mark * axis.bytes));
		return `<path class="gl" d="M${l} ${at}H${r}"/><text x="${l - 8}" y="${at + 4}" text-anchor="end">${mark >= 10000 ? `${mark / 10000}万` : mark}</text>`;
	}).join('');

	// Full load only where it is in range: it must not flatten the curves.
	const cores = status.system.cores, full = chosen == 'load' && cores <= axis.top;
	const limit = full ? `<path class="lim" d="M${l} ${y(cores)}H${r}"/><text x="${r - 4}" y="${y(cores) + (y(cores) - t < 18 ? 14 : -6)}" text-anchor="end">${cores} 核满载</text>` : '';

	let ticks = '';
	const step = day ? [6, 8, 12].find(hours => (r - l) * hours / 24 >= 90 || hours == 12) * 3600000 : 60000, base = day ? Math.ceil((start + clock) / step) * step - clock : start;
	for (let at = base; at < now - span * .02; at += step)
		if (r - x(at) > 50)
			ticks += `<text x="${x(at)}" y="${height - 4}" text-anchor="${x(at) - l < 24 ? 'start' : 'middle'}">${day ? wall(at, 11, 16) : wall(at, 11, 19)}</text>`;

	const near = cursor == null ? null : shown.reduce((best, point) => !best || Math.abs(middle(point) - cursor) < Math.abs(middle(best) - cursor) ? point : best, null);
	const picked = near && Math.abs(middle(near) - cursor) < span * .03 ? near : null;
	const mark = picked ? `<path class="cur" d="M${x(middle(picked))} ${t}V${b}"/>` + series.filter(([key]) => picked[key] != null).map(([key]) =>
		`<circle class="dot" r="4.5" cx="${x(middle(picked))}" cy="${y(picked[key])}" style="fill:var(--${key})"/>`).join('') : '';
	const empty = shown.length ? '' : !day ? { band: '正在测速', load: '读不到系统负载', conn: '读不到连接数' }[chosen]
		: !history ? '记录暂时读不到，正在重试' : points.length ? '这段时间没有这项记录' : '还没有记录，开机约 1 分钟后开始显示';

	ui.chart.innerHTML = `<defs><pattern id="tr3600-cells" width="8" height="4" patternUnits="userSpaceOnUse" y="${b % 4}"><rect width="8" height="3" fill="var(--col)"/></pattern>` +
		(area ? series : []).map(([key]) => `<linearGradient id="tr3600-${key}" x1="0" x2="0" y1="0" y2="1"><stop offset="0" style="stop-color:var(--${key});stop-opacity:.2"/><stop offset="1" style="stop-color:var(--${key});stop-opacity:.07"/></linearGradient>`).join('') +
		// the shortest mean is drawn last, on top of the others
		`</defs>${columns}${grid}${limit}${[...series].reverse().map(shape).join('')}${mark}${ticks}${empty && `<text x="${(l + r) / 2}" y="${(t + b) / 2 - 18}" text-anchor="middle">${empty}</text>`}<text x="${r}" y="${height - 4}" text-anchor="end">现在</text>`;

	ui.tip.hidden = !picked;
	if (picked) {
		// taken from the strip, so both always tell the same
		const spent = {};
		for (const [line, from, to] of runs)
			spent[line] = (spent[line] ?? 0) + Math.max(0, Math.min(to, picked.t) - Math.max(from, picked.from)) / 1000;
		const used = Object.keys(LINES).filter(line => spent[line] >= .5);
		html(ui.tip, `<span class="mu">${day ? `${wall(picked.from, 11, 16)} – ${wall(picked.t, 11, 16)}` : wall(picked.t, 11, 19)}${cell ? ' 平均' : ''}</span>` + (band ?
			`${both(picked)}${cell ? `<span class="mu">最高</span>${both(picked.top)}` : ''}${picked.count == null ? '' : `<span class="mu">在线 ${Math.round(picked.count)} 台</span>`}<span class="mu">${used.map(line => LINES[line][0] + (used.length > 1 ? ` ${duration(spent[line])}` : '')).join('，')}</span>`
			: figures(picked).map(([key, label, value]) => `<span class="fig">${swatch(key)}<em>${label}</em><b>${value}</b></span>`).join('') + (chosen == 'conn' ? `<span class="fig"><em>合计</em><b>${amount(all(picked), 0)}</b></span>` : '')));
		const at = x(middle(picked));
		ui.tip.style.left = `${at > width / 2 ? at - ui.tip.offsetWidth - 14 : at + 14}px`;
	}
	ui.plot.at = px => start + (px - l) / (r - l) * span;
	ui.plot.points = shown;
	ui.plot.stops = shown.map(middle);

	const partial = day && points.length > 0 && points[0].from - start > 600000, since = partial ? `从 ${wall(points[0].from, 11, 16)} 开始记录` : '';
	const moved = key => size(sum(points, point => point[key] * (point.t - point.from) / 1000));
	const bound = cores && !full ? `${cores} 核满载时为 ${cores}` : '';
	aside = [since, ...(band ? day && points.length ? [`${partial ? '' : '24 小时'}下载 ${moved('down')}`, `上传 ${moved('up')}`] : [] : chosen == 'load' ? [bound] : [])].filter(Boolean).join('，');
	headline();

	const when = !day ? '' : partial ? '记录以来，' : '最近 24 小时，', weight = point => (chosen == 'load' ? point.load1 : all(point)) ?? -1;
	const peak = !band && shown.length ? points.reduce((best, point) => weight(point) > weight(best) ? point : best) : null;
	text(ui.summary, !shown.length ? '' : band ? `线路：${when}${summariseLines(points)}`
		: `${when}${chosen == 'load' ? '1 分钟负载' : '连接'}${day ? '每 5 分钟平均' : ''}最高 ${amount(weight(peak), chosen == 'load' ? 2 : 0)}${chosen == 'conn' ? ' 条' : ''}，在 ${wall(peak.t, 11, day ? 16 : 19)}`);

	if (band) {
		foot(axis.unit);
		// Placed by time like the curve above; short outages keep a visible width.
		const place = time => (Math.max(0, time - start) / span * 100).toFixed(3);
		html(ui.strip, runs.map(([line, from, to]) =>
			`<i style="left:${place(from)}%;width:${(place(to) - place(from)).toFixed(3)}%;background:var(--${LINES[line][1]});z-index:${{ off: 2, usb: 1 }[line] ?? 0}"></i>`).join('') +
			(picked ? `<b style="left:${place(middle(picked))}%"></b>` : ''));
	}
}

function choose(id) {
	chosen = id;
	cursor = null;
	remember(VIEW, id);
	root.querySelectorAll('[data-view]').forEach(tab => {
		tab.setAttribute('aria-selected', tab.dataset.view == id);
		tab.tabIndex = tab.dataset.view == id ? 0 : -1;
	});
	ui.panel.dataset.show = id;
	ui.panel.setAttribute('aria-labelledby', `tr3600-${id}`);
	ui.plot.setAttribute('aria-label', `${VIEWS[id].label}曲线，左右方向键查看各时间点`);
	if (status)
		draw();
}

function bindChart() {
	const plot = ui.plot, set = value => {
		cursor = value;
		if (status)
			draw();
	};
	const read = event => set(plot.at?.(event.clientX - plot.getBoundingClientRect().left));
	plot.addEventListener('pointerdown', read);
	plot.addEventListener('pointermove', read);
	// After a touch the reading stays until something else is touched.
	plot.addEventListener('pointerleave', event => event.pointerType != 'touch' && set(null));
	plot.addEventListener('blur', () => set(null));
	plot.addEventListener('keydown', event => {
		const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key], stops = plot.stops;
		if (!move || !stops?.length)
			return;
		event.preventDefault();
		const current = cursor == null ? -1 : stops.findIndex(stop => stop >= cursor - 1);
		set(stops[current < 0 ? stops.length - 1 : Math.max(0, Math.min(stops.length - 1, current + move))]);
	});
	root.querySelector('.seg').addEventListener('click', event => {
		if (!event.target.dataset.range)
			return;
		range = event.target.dataset.range;
		root.querySelectorAll('.seg button').forEach(button => button.setAttribute('aria-pressed', button == event.target));
		set(null);
	});
	const tabs = [...root.querySelectorAll('[data-view]')];
	tabs.forEach((tab, i) => {
		tab.addEventListener('click', () => choose(tab.dataset.view));
		tab.addEventListener('keydown', event => {
			const next = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: tabs.length - 1 }[event.key];
			if (next == null)
				return;
			event.preventDefault();
			const target = tabs[(next + tabs.length) % tabs.length];
			choose(target.dataset.view);
			target.focus();
		});
	});
	choose(chosen);
}

/* ---- cards ---- */

let ticks;

function share(label, value) {
	const percent = value == null ? null : Math.round(Math.max(0, Math.min(1, value)) * 100);
	return `<span><em>${label}</em>${percent == null ? '—' : `${percent}%`}<i style="--p:${percent ?? 0}%"></i></span>`;
}

// Addresses of the line, global ones first. Without any, the delegated prefixes.
function ipv6Lines(exit) {
	const global = address => /^[23]/i.test(address);
	const addresses = [...new Set(exit?.ipv6 ?? [])].sort((a, b) => global(b) - global(a));
	if (addresses.length)
		return { lines: addresses, prefix: false };
	return { lines: [...new Set(exit?.ipv6_prefix ?? [])], prefix: true };
}

function updateCards() {
	const { system, exit } = status, active = activeLine(), heat = system.temperatures;
	const show = (key, shown) => root.querySelectorAll(`[data-r="${key}"]`).forEach(element => element.hidden = !shown);
	text(ui.title, (system.model || '路由器').replace(/ v\d+$/, ''));
	text(ui.router_name, system.model?.match(/TR\d+/)?.[0] ?? '路由器');
	text(ui.exit, exitName(active) + (active == 'usb' && modem() ? `（${modem()}）` : ''));
	ui.exit.className = `pill ${active == 'off' ? 'bad' : active == 'usb' && status.wan.configured ? 'amb' : 'ok'}`;
	text(ui.ipv4, exit?.address ?? '未获取');
	const v6 = ipv6Lines(exit), v6key = v6.prefix + v6.lines.join();
	// Left alone while unchanged, so that an address can be selected.
	if (ui.ipv6._value !== v6key) {
		ui.ipv6._value = v6key;
		ui.ipv6.replaceChildren(...(v6.lines.length ? v6.lines : ['未获取']).map(line => Object.assign(document.createElement('span'), { className: 'v6', textContent: line })),
			...(v6.prefix && v6.lines.length ? [Object.assign(document.createElement('small'), { textContent: 'WAN 口只获取到前缀' })] : []));
	}
	const servers = exit?.dns ?? [], joined = servers.join();
	// Left alone while unchanged, so that an address can be selected.
	if (ui.dns._value !== joined) {
		ui.dns._value = joined;
		ui.dns.replaceChildren(...(servers.length ? servers : ['未获取']).map(server => Object.assign(document.createElement('span'), { className: servers.length ? 'pill' : '', textContent: server })));
	}
	text(ui.domain, status.domain ?? '');
	show('domain', !!status.domain);

	text(ui.model, system.model);
	const spent = ticks && system.cpu.total - ticks.total;
	html(ui.load, share('处理器', spent > 0 ? 1 - (system.cpu.idle - ticks.idle) / spent : null) +
		share('内存', system.memory.total ? 1 - system.memory.available / system.memory.total : null));
	ticks = system.cpu;
	const sensors = [['cpu', 'CPU'], ['ethernet', '网口'], ['wifi_2g', '2.4G'], ['wifi_5g', '5G']].filter(([key]) => heat[key] != null);
	html(ui.heat, sensors.map(([key, label]) =>
		`<span${key == 'ethernet' ? ' title="WAN 口芯片的温度，LAN 口没有传感器"' : ''}><em>${label}</em>${Math.round(heat[key])} °C</span>`).join(''));
	show('heat', sensors.length);
	if (system.fan)
		text(ui.fan, !system.fan.percent ? '停转' : system.fan.rpm ? `${system.fan.percent}%，${system.fan.rpm} 转/分` : `${system.fan.percent}%`);
	show('fan', system.fan);
	text(ui.disks, system.disks.map(disk => disk.mounted ? `已用 ${size(disk.used)} / ${size(disk.total)}` : `${size(disk.size)}，未挂载`).join('；'));
	show('disks', system.disks.length);
	text(ui.firmware, system.firmware ?? '');
	text(ui.kernel, `内核 ${system.kernel}`);
}

/* ---- life cycle ---- */

function update() {
	ui.wait.hidden = !!status;
	ui.page.hidden = !status;
	if (!status) {
		if (failed)
			text(ui.wait, '暂时连接不上路由器，正在重试。');
		return;
	}
	updateBar();
	updateTopology();
	updateWires();
	headline();
	if (range == 'live')
		draw();
}

async function refresh() {
	if (document.hidden || busy)
		return;
	busy = true;
	const next = await getStatus().catch(() => null);
	busy = false;
	failed = !next?.system;
	if (!failed) {
		const first = !status;
		status = next;
		const read = performance.now();
		// After a break the old counters say nothing about the speed now.
		if (read - received > 10000)
			meters.clear();
		received = read;
		setClock(status.system.time);
		measure();
		recordLive();
		updateCards();
		tick();
		update();
		if (first)
			draw();
	}
	else
		update();
}

// Resolves either way: the page still works without its looks.
const loadStyle = () => new Promise(resolve => document.head.append(E('link', {
	rel: 'stylesheet', href: `${L.resource('view/tr3600-home.css')}?v=${L.env.resource_version ?? ''}`, load: resolve, error: resolve
})));

return view.extend({
	load: loadStyle,

	render() {
		root = E('div', { 'class': 'tr3600-home' });
		root.innerHTML = PAGE;
		root.querySelectorAll('[data-k]').forEach(element => ui[element.dataset.k] = element);
		bindChart();
		root.addEventListener('click', event => {
			// Touch screens have no tooltip: a tap shows the whole name.
			if (event.target.closest('.dv')?.classList.toggle('full') != null)
				updateWires();
		});

		new ResizeObserver(() => {
			if (status) {
				update();
				draw();
			}
		}).observe(root);
		new IntersectionObserver(entries => {
			visible = entries.at(-1).isIntersecting;
			animate();
		}).observe(ui.topo);
		document.addEventListener('visibilitychange', () => {
			resumed = performance.now();
			refresh();
			if (!history || performance.now() - history.read > 60000)
				refreshHistory();
			animate();
		});
		// LuCI's own switch for automatic updates, in the page header
		document.addEventListener('poll-stop', () => paused = true);
		document.addEventListener('poll-start', () => {
			paused = false;
			resumed = performance.now();
			animate();
		});
		poll.add(refresh, 2);
		poll.add(refreshHistory, 60);
		poll.add(tick, 1);
		// The first regular turn may be up to a full interval away.
		refresh();
		refreshHistory();
		return root;
	},

	handleSaveApply: null,
	handleSave: null,
	handleReset: null
});
