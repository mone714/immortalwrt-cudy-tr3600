'use strict';
'require view';
'require rpc';
'require poll';
'require ui';

// The slow ones only start a job; "progress" tells how it goes and what came of it.
const calls = {
	status: rpc.declare({ object: 'tr3600.mesh', method: 'status', reject: true }),
	progress: rpc.declare({ object: 'tr3600.mesh', method: 'progress', reject: true }),
	scan: rpc.declare({ object: 'tr3600.mesh', method: 'scan', reject: true }),
	add: rpc.declare({ object: 'tr3600.mesh', method: 'add', params: ['bssid'], reject: true }),
	reboot: rpc.declare({ object: 'tr3600.mesh', method: 'reboot', params: ['id'], reject: true }),
	remove: rpc.declare({ object: 'tr3600.mesh', method: 'remove', params: ['id'], reject: true }),
	forget: rpc.declare({ object: 'tr3600.mesh', method: 'forget', params: ['id'], reject: true }),
	restore160: rpc.declare({ object: 'tr3600.mesh', method: 'restore160', reject: true }),
	leave: rpc.declare({ object: 'tr3600.mesh', method: 'leave', reject: true })
};

const STYLE = `
.tr3600-mesh .mesh-parts { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--section-gap, 1rem); }
.tr3600-mesh .mesh-parts:empty { display: none; }
.tr3600-mesh .mesh-parts > * { margin: 0; }
.tr3600-mesh .cbi-section { padding-bottom: .75rem; }
.tr3600-mesh .cbi-section:has(> .table:last-child) { padding-bottom: 0; }
.tr3600-mesh .mesh-note { white-space: pre-line; overflow-wrap: anywhere; }
.tr3600-mesh .mesh-muted { color: var(--muted-text, #626c78); }
.tr3600-mesh .mesh-small { display: block; font-size: .875em; }
.tr3600-mesh .mesh-on { color: var(--ok-text, #197d42); font-weight: 600; }
.tr3600-mesh .mesh-off { color: var(--red-text, #c0242c); font-weight: 600; }
.tr3600-mesh .td { overflow-wrap: anywhere; }
.tr3600-mesh .mesh-actions { display: flex; flex-wrap: wrap; gap: .5rem; }
.tr3600-mesh .mesh-steps { display: flex; flex-wrap: wrap; gap: .5rem 1.5rem; margin: .75rem 0; padding: 0 var(--section-inset, 1rem); list-style: none; }
.tr3600-mesh .mesh-failed { color: var(--red-text, #c0242c); }
.tr3600-mesh .mesh-steps li { color: var(--muted-text, #626c78); }
.tr3600-mesh .mesh-steps li[aria-current] { color: var(--text-strong, inherit); font-weight: 600; }
.tr3600-mesh .mesh-steps li.mesh-done { color: var(--ok-text, #197d42); }
.tr3600-mesh ul.mesh-hints { margin: .25rem 0; padding: 0 var(--section-inset, 1rem) 0 calc(var(--section-inset, 1rem) + 1.25rem); list-style: disc; }
.tr3600-mesh ul.mesh-hints li { list-style: inherit; margin: .25rem 0; }`;

/* ---- pure part: what is shown, and when */

const MODELS = { tr3600: 'Cudy TR3600', tr3000: 'Cudy TR3000' };

const JOBS = {
	scan: { busy: '正在搜索附近的路由器，通常需要十几秒，请稍候…', failed: '搜索失败' },
	add: { busy: '正在开始添加…', failed: '无法添加' },
	reboot: { busy: '正在通知子路由重启…', failed: '重启失败', done: '子路由正在重启，约 2 分钟后恢复在线。' },
	remove: { busy: '正在移除子路由，最长约 1 分钟…', failed: '移除失败', done: '已移除。这台路由器正在恢复出厂设置并重启，几分钟后可以重新搜索到它。' },
	forget: { busy: '正在从列表中删除…', failed: '操作失败', done: '已从列表中删除。' },
	restore160: { busy: '正在重新启动 5G…', failed: '无法恢复', done: '5G 正在按原来的设置重新启动，约 60 秒后可用。如果又检测到雷达，会再次更换信道。' },
	leave: { busy: '正在恢复出厂设置…', failed: '退出失败', done: '本机正在恢复出厂设置并重启，这个页面将无法继续访问。主路由的列表里可能还留着它，请在那里点“忘记”。' }
};

// A string that is not in a list would be taken as HTML by E(), and names come from other routers.
const el = (tag, attrs, ...children) => E(tag, attrs, children.flat(Infinity).filter(child => child != null && child !== false));

const model = name => MODELS[name] || '路由器';

const isIPv4 = text => /^(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?:\.(?!$)|$)){4}$/.test(text || '');

// The page of another router. Without a valid address there is only the text.
const routerLink = (ip, text, style) => isIPv4(ip) ?
	el('a', { 'class': style, href: `http://${ip}/`, target: '_blank', rel: 'noopener noreferrer' }, text) : text;

const isNumber = value => typeof value === 'number' && isFinite(value);

function signalText(signal) {
	if (!isNumber(signal)) return '—';
	return `${signal} dBm（${signal >= -60 ? '强' : signal >= -70 ? '中' : '弱，建议放近一些'}）`;
}

// Seen from the satellite, so what it receives comes from the main router.
const rateText = item => [['↓', item.rx_rate], ['↑', item.tx_rate]].filter(([, rate]) => isNumber(rate))
	.map(([arrow, rate]) => `${arrow} ${Math.round(rate)} Mbps`).join(' ') || '—';

const isPairing = pair => !!pair && (pair.stage === 'pairing' || pair.stage === 'provisioning');

const isBusy = view => !!(view.over || view.pending || view.job || isPairing(view.pair));

const button = (text, style, click, disabled) =>
	el('button', { type: 'button', 'class': `cbi-button cbi-button-${style}`, click, disabled: disabled ? '' : null }, text);

const section = (part, title, ...children) => el('div', { 'class': 'cbi-section', 'data-part': part }, title && el('h3', {}, title), children);

const notice = (part, kind, ...children) => el('div', { 'class': `alert-message mesh-note ${kind}`, 'data-part': part, role: kind === 'error' ? 'alert' : 'status' }, children);

const row = (label, content) => el('div', { 'class': 'cbi-value' }, el('label', { 'class': 'cbi-value-title' }, label), el('div', { 'class': 'cbi-value-field' }, content));

const table = (headings, rows) => el('table', { 'class': 'table' },
	el('tr', { 'class': 'tr table-titles' }, headings.map(heading => el('th', { 'class': 'th' }, heading))),
	rows.map(([id, cells]) => el('tr', { 'class': 'tr', 'data-id': id }, cells.map((cell, index) => el('td', { 'class': 'td', 'data-title': headings[index] }, cell)))));

function renderSatellite(item, view) {
	const act = name => () => view.act(name, item), busy = isBusy(view), wireless = item.online && item.backhaul === 'wireless';
	return [item.id, [
		[el('strong', {}, item.name || item.id), el('span', { 'class': 'mesh-muted mesh-small' }, model(item.model))],
		item.online ? el('span', { 'class': 'mesh-on' }, '在线') :
			// Nobody has asked it since this router started or it was added.
			item.age == null ? el('span', { 'class': 'mesh-muted' }, '等待连接') : el('span', { 'class': 'mesh-off' }, '离线'),
		!item.online ? '—' : wireless ? '无线（5G）' : '有线',
		wireless ? [signalText(item.signal), rateText(item) !== '—' && el('span', { 'class': 'mesh-muted mesh-small' }, rateText(item))] : '—',
		item.online && isNumber(item.clients) ? `${item.clients} 台` : '—',
		el('div', { 'class': 'mesh-actions' },
			item.online && isIPv4(item.ip) && routerLink(item.ip, '管理页', 'cbi-button cbi-button-action'),
			item.online && button('重启', 'neutral', act('reboot'), busy),
			button('移除', 'negative', act('remove'), busy),
			!item.online && button('忘记', 'neutral', act('forget'), busy))
	]];
}

function renderDfs(dfs, view) {
	if (!dfs || !dfs.downgraded) return null;
	const [channel, htmode] = (dfs.home || '').split(' '), wide = /160/.test(htmode || '');
	const what = wide ? '5G 因雷达暂时降为 80 MHz' : '5G 因雷达暂时换了信道';
	if (dfs.auto) return notice('dfs', 'warning', `${what}。原来的信道已经可以使用，稍后会自动切回。`);
	return notice('dfs', 'warning', el('p', {}, `${what}，网络可以正常使用。它不会自动恢复；恢复时 5G 会停约 60 秒，请在方便的时候操作。`),
		button(wide ? '恢复 160 MHz' : `恢复原来的信道${/^\d+$/.test(channel) ? ` ${channel}` : ''}`, 'action', () => view.act('restore160', dfs), isBusy(view)));
}

const HINTS = ['那台路由器装的是带 Mesh 功能的本固件', '它已恢复出厂设置，之后没有登录过它的管理页，也没有设置过密码', '它已通电，并且开机超过 2 分钟', '它就在附近；添加时可以先放在同一个房间，完成后再移走'];

const hints = lead => [el('p', {}, lead), el('ul', { 'class': 'mesh-hints' }, HINTS.map(hint => el('li', {}, hint)))];

function renderSearch(status, view) {
	const off = !status.eligible || isBusy(view), routers = view.routers;
	return section('search', '搜索附近的路由器',
		el('p', {}, '在这里找到另一台路由器并把它加为子路由，不需要登录那台路由器。搜索时 5G 可能会短暂卡顿。'),
		el('p', {}, button('搜索附近的路由器', 'apply', () => view.act('scan'), off)),
		routers && (routers.length ? table(['机型', 'MAC 末 4 位', '信号', '操作'], routers.map(router => [router.bssid, [
			model(router.model), String(router.bssid).slice(-5).toUpperCase(), signalText(router.signal),
			el('div', { 'class': 'mesh-actions' }, button('添加', 'apply', () => view.act('add', router), off))
		]])) : hints('没有找到可以添加的路由器。请检查：')));
}

function renderMain(status, view) {
	const satellites = status.satellites || [];
	return [
		renderDfs(status.dfs, view),
		section('satellites', '子路由', satellites.length ? table(['名称', '状态', '回程', '信号 / 速率', '连接设备', '操作'], satellites.map(item => renderSatellite(item, view))) :
			// The same hints are below after a search without a result.
			view.routers && !view.routers.length ? el('p', {}, '还没有子路由。') : hints('还没有子路由。准备好另一台路由器后，点下面的“搜索附近的路由器”：')),
		renderSearch(status, view)
	];
}

function renderManaged(status, view) {
	const wireless = status.backhaul === 'wireless';
	return [section('managed', '本机是子路由',
		el('p', {}, '由 ', routerLink(status.main_ip, status.main_name || '主路由'), ' 管理'),
		el('p', {}, 'Wi-Fi 名称、密码和管理密码都跟随主路由。请在主路由上修改，不要在本机改，否则两台的设置会不一致。'),
		row('回程', !status.backhaul ? '未知' : wireless ? '无线（5G）' : '有线'),
		wireless && row('信号', signalText(status.signal)),
		wireless && row('速率', rateText(status)),
		row('连接设备', isNumber(status.clients) ? `${status.clients} 台` : '—')
	), section('leave', '退出组网',
		el('p', {}, '建议在主路由的 Mesh 组网页移除本机。只有主路由已经不用时，才需要在这里退出。'),
		el('p', {}, button('退出组网（恢复出厂）', 'negative', () => view.act('leave'), isBusy(view))))];
}

// The page for an answer of "status", as a list of its parts.
function renderState(status, view = {}) {
	view = { act: () => {}, ...view };
	if (!status || status.ok === false)
		return [notice('message', 'error', (status && status.message) || '暂时无法读取 Mesh 状态，正在自动重试。')];
	const message = status.message ? notice('message', 'warning', status.message) : null;
	const parts = status.role === 'satellite' ? renderManaged(status, view) :
		status.role === 'joining' ? [notice('role', 'info', '本机正在加入另一台路由器的 Mesh，请不要断电。如果没有成功，它会自动恢复出厂设置。')] :
		status.role === 'fresh' ? [notice('role', 'info', '本机刚开始使用，正在准备，几秒后即可搜索子路由。'), ...renderMain(status, view)] :
		renderMain(status, view);
	return [message, ...parts].filter(Boolean);
}

const STEPS = ['连接子路由', '发送设置', '完成'];

// What is going on now, and what came of the last action.
function renderProgress(view) {
	const pair = view.pair, name = view.pending || (view.job && view.job.method), parts = [];
	if (pair) {
		const active = isPairing(pair), step = pair.stage === 'pairing' ? 0 : pair.stage === 'provisioning' ? 1 : 3;
		parts.push(el('div', { 'class': 'cbi-section', 'data-part': 'pair', role: 'status' },
			el('h3', {}, active ? '正在添加子路由' : pair.stage === 'done' ? '添加完成' : '添加失败'),
			pair.stage !== 'failed' && el('ol', { 'class': 'mesh-steps' }, STEPS.map((text, index) =>
				el('li', { 'class': index < step ? 'mesh-done' : null, 'aria-current': index === step ? 'step' : null }, `${index < step ? '✓' : index + 1} ${text}`))),
			el('p', { 'class': pair.stage === 'failed' ? 'mesh-note mesh-failed' : 'mesh-note' }, active ? el('span', { 'class': 'spinning' }, pair.message || '') : pair.message),
			active && el('p', { 'class': 'mesh-muted' }, '全程约 2–5 分钟。期间 Wi-Fi 会断开几秒，连接恢复后本页自动继续；关闭页面也不影响添加。请不要给两台路由器断电，也不要在其他设备上按 WPS。'),
			pair.stage === 'done' && el('p', { 'class': 'mesh-muted' }, '它的 Wi-Fi 正在启动，列表约 1 分钟后显示在线，5G 可能再晚一些。之后可以把它移到需要的位置。')));
	}
	if (name)
		parts.push(notice('job', 'info', el('span', { 'class': 'spinning' }, (JOBS[name] || { busy: '正在处理…' }).busy)));
	if (view.note)
		parts.push(notice('note', view.note.kind, view.note.text));
	if (view.lost)
		parts.push(notice('lost', 'info', isBusy(view) ? '与路由器的连接暂时中断，正在自动重连。操作仍在路由器上继续，5G 重启时这是正常的。' : '与路由器的连接暂时中断，正在自动重连。下面是上一次的状态。'));
	return parts;
}

// The view before the first look. What ended earlier is no news, unless a pairing has just failed.
function firstView(progress) {
	const { job = {}, pair = {} } = progress;
	return { seen: job.state === 'running' ? null : job.id, watched: !!progress.recent && pair.stage === 'failed' };
}

// The view after an answer of "progress". The job or the pairing may be from another page, or
// the answer to our own call may have been lost: each job that is new here is ours to show.
function advance(view, progress) {
	const { job = {}, pair = {} } = progress, next = { ...view, lost: false, pending: null, unsure: false, refresh: false, job: null };
	if (job.state === 'running') {
		next.job = job;
	} else if (job.id && job.id !== view.seen) {
		const text = JOBS[job.method] || { failed: '操作失败', done: '操作完成。' };
		next.seen = job.id;
		next.refresh = true;
		if (job.state === 'failed')
			next.note = { kind: 'error', text: `${text.failed}：${job.message}` };
		else if (job.method === 'scan')
			next.routers = job.routers || [];
		else if (job.method === 'add')
			next.watched = true;
		else
			next.note = { kind: 'success', text: [text.done, job.message].filter(Boolean).join('\n') };
	} else if (view.unsure) {
		next.note = { kind: 'error', text: '路由器没有收到请求，请重试。' };
	}
	if (isPairing(pair)) {
		Object.assign(next, { pair, watched: true, routers: null });
	} else if (next.watched && pair.stage) {
		if (!view.pair || view.pair.stage !== pair.stage) next.refresh = true;
		next.pair = pair;
	}
	return next;
}

// The view when somebody has started something.
const begin = (view, method) => ({ ...view, pending: method, unsure: false, note: null, pair: null, watched: false, routers: method === 'scan' ? null : view.routers });

// What to confirm before something starts: [title, button, dangerous, lines].
function question(method, item, status) {
	const name = item && (item.name || item.id), last = status && (status.satellites || []).length === 1;
	switch (method) {
	case 'add':
		return ['添加子路由', '开始添加', false, [
			`将把 ${model(item.model)}（MAC 末 4 位 ${String(item.bssid).slice(-5).toUpperCase()}）加为子路由。它会使用本机的 Wi-Fi 名称、密码和管理密码。`,
			'添加需要约 2–5 分钟。开始后本机的 Wi-Fi 会断开几秒，然后自动恢复。',
			'添加期间请不要在其他设备上按 WPS，也不要给两台路由器断电。',
			'添加完成之前，请不要用网线连接这两台路由器。']];
	case 'reboot':
		return ['重启子路由', '重启', false, [`${name} 将重启，连接在它上面的设备会断网约 2 分钟。`]];
	case 'remove':
		return ['移除子路由', '移除并恢复出厂', true, [
			`${name} 将退出组网并恢复出厂设置，它上面的所有设置都会清除，连接在它上面的设备会断开。`,
			'它必须在线才能移除。之后可以重新搜索并添加。',
			last && '这是最后一台子路由，移除后本机的 Wi-Fi 会断开几秒。']];
	case 'forget':
		return ['忘记子路由', '忘记', true, [
			`只把 ${name} 从本机的列表中删除，不会改动那台路由器。`,
			'如果它其实还在运行，它可能仍然连着本机的网络，但不再同步设置。要让它真正退出，请等它在线后用“移除”。',
			'如果已经联系不上它，请按它的复位键恢复出厂。',
			last && '这是列表里最后一台子路由，删除后本机的 Wi-Fi 会断开几秒。']];
	case 'restore160':
		return ['恢复 5G 设置', '现在恢复', false, [
			'本机的 5G 会停约 60 秒来检测雷达，5G 设备和无线连接的子路由会断开，之后自动重连。',
			'如果检测时又发现雷达，5G 会再次更换信道，不能保证一定恢复成功。']];
	case 'leave':
		return ['退出组网', '恢复出厂并退出', true, [
			'本机将恢复出厂设置并重启，所有设置都会清除，连接在它上面的设备会断开。',
			'之后它不再提供现在的 Wi-Fi。要再次使用，请在主路由上重新添加。']];
	}
	return null;
}

/* ---- the page itself */

function confirmed(method, item, status, start) {
	const asked = question(method, item, status);
	if (!asked) return start();
	const [title, label, dangerous, lines] = asked;
	ui.showModal(title, [
		...lines.filter(Boolean).map(line => el('p', {}, line)),
		el('div', { 'class': 'right' }, button('取消', 'neutral', ui.hideModal), ' ',
			button(label, dangerous ? 'negative' : 'apply', () => { ui.hideModal(); start(); }))
	]);
}

// Only the parts that differ, so that the focus stays where it is.
function replaceParts(box, parts) {
	parts.forEach((part, index) => {
		const old = box.children[index];
		if (!old) box.appendChild(part);
		else if (old.outerHTML !== part.outerHTML) box.replaceChild(part, old);
	});
	while (box.children.length > parts.length) box.lastElementChild.remove();
}

return view.extend({
	load: () => Promise.all([calls.status().catch(() => null), calls.progress().catch(() => null)]),

	render: function([firstStatus, firstProgress]) {
		const top = el('div', { 'class': 'mesh-parts' }), body = el('div', { 'class': 'mesh-parts' });
		let status = firstStatus, shown = {}, known = false, calling = false, started = 0, ticks = 0;

		const draw = () => {
			replaceParts(top, renderProgress(shown));
			replaceParts(body, renderState(status, { ...shown, act }));
		};
		const act = (method, item) => confirmed(method, item, status, () => start(method, item));

		// After the reset this router is gone, or has another address.
		const finish = () => {
			poll.remove(tick);
			shown = { ...shown, over: true, pending: null, job: null, lost: false, note: { kind: 'success', text: JOBS.leave.done } };
			draw();
		};

		const learn = progress => {
			if (!known && !shown.pending) shown = { ...shown, ...firstView(progress) };
			known = true;
			shown = advance(shown, progress);
		};

		const look = async all => {
			// An answer from before the last action, or after the end, says nothing any more.
			const now = started, late = () => now !== started || shown.over;
			const leaving = (shown.pending === 'leave' && !shown.unsure) || (shown.job && shown.job.method === 'leave');
			try {
				const progress = await calls.progress();
				if (late()) return;
				if (!progress.ok) throw new Error(progress.message);
				learn(progress);
				if (leaving && !shown.job && shown.note && shown.note.kind === 'success') return finish();
				if (all || shown.refresh) {
					const fresh = await calls.status();
					if (late()) return;
					status = fresh;
				}
			} catch (error) {
				if (late()) return;
				if (leaving) return finish();
				shown = { ...shown, lost: true };
			}
			draw();
		};

		// Every 2 seconds while something is going on, else every 10.
		const tick = () => {
			const all = ++ticks % 5 === 0;
			return !calling && (all || shown.lost || isBusy(shown)) ? look(all) : Promise.resolve();
		};

		const start = async (method, item) => {
			if (calling || isBusy(shown)) return;
			calling = true;
			started++;
			shown = begin(shown, method);
			draw();
			try {
				const reply = method === 'add' ? await calls.add(item.bssid) : ['reboot', 'remove', 'forget'].includes(method) ? await calls[method](item.id) : await calls[method]();
				if (!reply.ok) shown = { ...shown, pending: null, note: { kind: 'error', text: reply.message } };
			} catch (error) {
				// It may have arrived all the same, which the next answer tells.
				shown = { ...shown, unsure: true, lost: true };
			}
			calling = false;
			draw();
			if (shown.pending && !shown.unsure) await look(false);
		};

		if (firstProgress && firstProgress.ok) learn(firstProgress);
		draw();
		poll.add(tick, 2);
		return el('div', { 'class': 'tr3600-mesh' }, el('style', {}, STYLE), el('h2', {}, 'Mesh 组网'), top, body);
	},

	handleSaveApply: null,
	handleSave: null,
	handleReset: null
});
