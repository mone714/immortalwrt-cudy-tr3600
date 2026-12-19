'use strict';
'require view';
'require rpc';
'require poll';
'require ui';

var getStatus = rpc.declare({ object: 'tr3600.fan', method: 'status', expect: { '': {} }, reject: true });
var saveCurve = rpc.declare({ object: 'tr3600.fan', method: 'save', params: ['curve'], expect: { '': {} }, reject: true });
var calibrate = rpc.declare({ object: 'tr3600.fan', method: 'calibrate', expect: { '': {} }, reject: true });
var cancel = rpc.declare({ object: 'tr3600.fan', method: 'cancel', expect: { '': {} }, reject: true });
var tryOutput = rpc.declare({ object: 'tr3600.fan', method: 'output', params: ['pwm'], expect: { '': {} }, reject: true });
var record = rpc.declare({ object: 'tr3600.fan', method: 'record', params: ['pwm'], expect: { '': {} }, reject: true });

var presetNames = { quiet: '安静', balanced: '均衡', strong: '强力', full: '全速' };
var sensorNames = { cpu_thermal: 'CPU', 'mdio_bus:01': '网口 PHY', 'mt7996_phy0.0': '2.4 GHz 无线', 'mt7996_phy0.1': '5 GHz 无线' };
var phases = {
	done: '测试完成，结果已保存。',
	nofeedback: '这台风扇没有可用的转速信号，无法自动测试。请用下面的手动方式。',
	hot: '温度达到 80 °C 或无法读取，测试已中止。',
	interrupted: '测试被中断，未保存结果。',
	failed: '测试完成，但结果保存失败。',
	manual: '正在手动试转，2 分钟无操作自动恢复。'
};
var T0 = 30, T1 = 100, MAX_POINTS = 8, HEIGHT = 300;
var margin = { left: 48, right: 16, top: 24, bottom: 38 };

var css = '' +
'.fan-chart{display:block;width:calc(100% - 2.5rem);max-width:860px;margin:0 1.25rem;height:' + HEIGHT + 'px;user-select:none;-webkit-user-select:none}' +
'.fan-chart text{fill:var(--muted-text,currentColor);font-size:12px}' +
'.fan-chart .grid{stroke:var(--muted-text,currentColor);stroke-opacity:.25}' +
'.fan-chart .zone{fill:var(--muted-text,currentColor);fill-opacity:.12}' +
'.fan-chart .floor{stroke:var(--muted-text,currentColor);stroke-dasharray:3 4}' +
'.fan-chart .curve{fill:none;stroke:var(--accent,var(--primary,currentColor));stroke-width:2;stroke-linejoin:round}' +
'.fan-chart .now{stroke:var(--danger,currentColor);stroke-width:2;stroke-dasharray:5 4}' +
'.fan-chart .now-dot{fill:var(--danger,currentColor);stroke:var(--surface-color,Canvas);stroke-width:2}' +
'.fan-chart .now-text{fill:var(--text-strong,currentColor);font-weight:600}' +
'.fan-chart .point{cursor:grab;outline:none}' +
'.fan-chart .point .hit{fill:transparent}' +
'.fan-chart .point .dot{fill:var(--accent,var(--primary,currentColor));stroke:var(--surface-color,Canvas);stroke-width:2}' +
'.fan-chart .point .ring{fill:none;stroke:var(--accent,var(--primary,currentColor));stroke-width:2;visibility:hidden}' +
'.fan-chart .point.selected .ring,.fan-chart .point:focus-visible .ring{visibility:visible}' +
'.fan-row{display:flex;flex-wrap:wrap;align-items:center;gap:.5rem;margin:.75rem 1.25rem}' +
'.fan-row input[type=number]{width:5rem;min-width:0;margin:0}' +
'.fan-row input[type=range]{flex:1 1 12rem;max-width:30rem;margin:0}' +
'.fan-row button{margin:0}' +
'.fan-row button[aria-pressed=true]{outline:2px solid var(--accent,var(--primary,currentColor));outline-offset:1px}';

function parse(text) {
	return text.split(' ').filter(Boolean).map(function(p) { return p.split(':').map(Number); });
}
function format(points) {
	return points.map(function(p) { return p.join(':'); }).join(' ');
}
function clamp(v, low, high) { return Math.max(low, Math.min(high, v)); }
function celsius(t) { return t === undefined ? '无法读取' : (t / 1000).toFixed(1) + ' °C'; }
// LuCI appends a stack trace to the message.
function reason(e) { return e.message.split('\n')[0]; }
function percent(pwm) { return Math.round(pwm / 255 * 100); }
// Linear between [x, y] pairs, flat outside of them.
function interpolate(pairs, x) {
	var i = pairs.findIndex(function(p) { return p[0] >= x; });
	if (i === 0) return pairs[0][1];
	if (i < 0) return pairs[pairs.length - 1][1];
	var a = pairs[i - 1], b = pairs[i];
	return a[1] + (b[1] - a[1]) * (x - a[0]) / (b[0] - a[0]);
}
function svg(tag, attributes, children) {
	var node = document.createElementNS('http://www.w3.org/2000/svg', tag);
	for (var name in attributes) node.setAttribute(name, attributes[name]);
	(children || []).forEach(function(c) { node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c); });
	return node;
}
function button(style, text, click) {
	return E('button', { 'class': 'cbi-button cbi-button-' + style, type: 'button', click: click }, text);
}
function row(label, content) {
	return E('div', { 'class': 'cbi-value' }, [
		E('label', { 'class': 'cbi-value-title' }, label), E('div', { 'class': 'cbi-value-field' }, content)
	]);
}

return view.extend({
	// A slow answer must not leave the whole page blank.
	load: function() {
		return Promise.race([getStatus().catch(function() {}), new Promise(function(done) { setTimeout(done, 3000); })]);
	},
	render: function(data) {
		if (data) return this.page(data);
		var page = this.page, waiting = E('div', {}, [
			E('h2', {}, '散热风扇控制'),
			E('div', { 'class': 'cbi-section' }, E('p', { role: 'status' }, '暂时读不到风扇状态，正在重试。'))
		]);
		var retry = function() {
			return getStatus().then(function(status) {
				var ready = page(status);
				poll.remove(retry);
				waiting.replaceWith(ready);
			}).catch(function() {});
		};
		poll.add(retry, 2);
		return waiting;
	},
	page: function(data) {
		var state = data, saved = data.curve, points = parse(data.curve || data.presets.balanced);
		var selected = 0, width = 0, handles = [], busy = false;
		var speeds = [];

		// ---- Curve editor ----
		var chart = svg('svg', { 'class': 'fan-chart', role: 'group', 'aria-label': '温度与风扇转速曲线' });
		var line, marker, dot, markerText;
		var X = function(t) { return margin.left + (t - T0) / (T1 - T0) * (width - margin.left - margin.right); };
		var Y = function(p) { return HEIGHT - margin.bottom - p / 100 * (HEIGHT - margin.top - margin.bottom); };
		var rpm = function(p) { return Math.round(interpolate(speeds, p * 2.55) / 10) * 10; };
		var describe = function(p) { return p[0] + ' °C，' + p[1] + '%' + (speeds.length && p[1] ? '，约 ' + rpm(p[1]) + ' RPM' : ''); };

		var temperature = E('input', { 'class': 'cbi-input-text', type: 'number', 'aria-label': '所选点温度' });
		var speed = E('input', { 'class': 'cbi-input-text', type: 'number', 'aria-label': '所选点转速' });
		var speedNote = E('span');
		var presets = E('div', { 'class': 'fan-row' });
		var add = button('neutral', '添加点', function() {
			var at = 0;
			for (var i = 1; i < points.length - 1; i++)
				if (points[i + 1][0] - points[i][0] > points[at + 1][0] - points[at][0]) at = i;
			var t = Math.round((points[at][0] + points[at + 1][0]) / 2);
			points.splice(at + 1, 0, [t, Math.round(interpolate(points, t))]);
			selected = at + 1;
			layout();
		});
		var remove = button('neutral', '删除所选点', function() { removePoint(selected); });
		var apply = button('apply', '保存曲线', function() { invoke(function() { return saveCurve(format(points)); }); });
		var reset = button('reset', '恢复默认', function() {
			ui.showModal('恢复默认曲线', [
				E('p', {}, '将当前曲线替换为“均衡”并立即生效，测试结果保留。'),
				E('div', { 'class': 'right' }, [
					button('neutral', '取消', ui.hideModal), ' ',
					button('apply', '恢复默认', function() {
						ui.hideModal();
						points = parse(state.presets.balanced);
						layout();
						invoke(function() { return saveCurve(state.presets.balanced); });
					})
				])
			]);
		});

		// The neighbours bound a point, so the curve always stays valid.
		var limits = function(i) {
			return {
				low: i ? points[i - 1][0] + 1 : T0, high: i < points.length - 1 ? points[i + 1][0] - 1 : T1,
				slow: i ? points[i - 1][1] : 0, fast: i < points.length - 1 ? points[i + 1][1] : 100
			};
		};
		var move = function(i, t, p) {
			var l = limits(i);
			points[i] = [clamp(Math.round(t), l.low, l.high), clamp(Math.round(p), l.slow, l.fast)];
			selected = i;
			paint();
		};
		var removePoint = function(i) {
			if (points.length <= 2) return;
			points.splice(i, 1);
			selected = Math.min(i, points.length - 1);
			layout();
		};
		var handle = function(i) {
			var g = svg('g', { 'class': 'point', tabindex: 0, role: 'slider', 'aria-valuemin': 0, 'aria-valuemax': 100 }, [
				svg('circle', { 'class': 'hit', r: 20 }), svg('circle', { 'class': 'ring', r: 11 }), svg('circle', { 'class': 'dot', r: 7 })
			]);
			// Chrome ignores touch-action inside an SVG and would scroll the page instead.
			g.addEventListener('touchstart', function(ev) { ev.preventDefault(); }, { passive: false });
			g.addEventListener('pointerdown', function(ev) {
				if (ev.button) return;
				g.setPointerCapture(ev.pointerId);
				selected = i;
				paint();
			});
			g.addEventListener('pointermove', function(ev) {
				if (!g.hasPointerCapture(ev.pointerId)) return;
				var box = chart.getBoundingClientRect();
				move(i, T0 + (ev.clientX - box.left - margin.left) / (width - margin.left - margin.right) * (T1 - T0),
					(HEIGHT - margin.bottom - ev.clientY + box.top) / (HEIGHT - margin.top - margin.bottom) * 100);
			});
			g.addEventListener('focus', function() { selected = i; paint(); });
			g.addEventListener('keydown', function(ev) {
				var step = ev.shiftKey ? 5 : 1;
				var by = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] }[ev.key];
				if (by) move(i, points[i][0] + by[0], points[i][1] + by[1]);
				else if (ev.key === 'Delete' || ev.key === 'Backspace') { removePoint(i); handles[selected].focus(); }
				else return;
				ev.preventDefault();
			});
			return g;
		};
		var paint = function() {
			line.setAttribute('d', 'M' + [[T0, points[0][1]]].concat(points, [[T1, points[points.length - 1][1]]]).map(function(p) {
				return X(p[0]).toFixed(1) + ',' + Y(p[1]).toFixed(1);
			}).join('L'));
			handles.forEach(function(g, i) {
				g.setAttribute('transform', 'translate(' + X(points[i][0]) + ',' + Y(points[i][1]) + ')');
				g.setAttribute('class', i === selected ? 'point selected' : 'point');
				g.setAttribute('aria-label', '曲线点 ' + (i + 1));
				g.setAttribute('aria-valuenow', points[i][1]);
				g.setAttribute('aria-valuetext', describe(points[i]));
			});
			var l = limits(selected), p = points[selected], text = format(points);
			temperature.min = l.low; temperature.max = l.high; temperature.value = p[0];
			speed.min = l.slow; speed.max = l.fast; speed.value = p[1];
			speedNote.textContent = speeds.length && p[1] ? '（约 ' + rpm(p[1]) + ' RPM）' : '';
			presets.querySelectorAll('button').forEach(function(b) {
				b.setAttribute('aria-pressed', state.presets[b.dataset.preset] === text);
			});
			buttons();
			paintNow();
		};
		var buttons = function() {
			add.disabled = points.length >= MAX_POINTS || !points.some(function(q, i) { return i && q[0] - points[i - 1][0] > 1; });
			remove.disabled = points.length <= 2;
			apply.disabled = busy || format(points) === saved;
			reset.disabled = busy;
		};
		var paintNow = function() {
			var shown = state.temp !== undefined && state.pwm !== undefined;
			[marker, dot, markerText].forEach(function(n) { n.style.display = shown ? '' : 'none'; });
			if (!shown) return;
			var x = X(clamp(state.temp / 1000, T0, T1)), right = x > width / 2;
			marker.setAttribute('x1', x); marker.setAttribute('x2', x);
			dot.setAttribute('cx', x); dot.setAttribute('cy', Y(state.pwm / 2.55));
			markerText.setAttribute('x', clamp(x, margin.left, width - margin.right));
			markerText.setAttribute('text-anchor', right ? 'end' : 'start');
			markerText.textContent = '当前 ' + (state.temp / 1000).toFixed(1) + ' °C · ' + percent(state.pwm) + '%';
		};
		var layout = function() {
			if (!width) return;
			var bottom = HEIGHT - margin.bottom, nodes = [];
			chart.setAttribute('viewBox', '0 0 ' + width + ' ' + HEIGHT);
			nodes.push(svg('rect', { 'class': 'zone', x: X(90), y: margin.top, width: X(T1) - X(90), height: bottom - margin.top }));
			[0, 25, 50, 75, 100].forEach(function(p) {
				nodes.push(svg('line', { 'class': 'grid', x1: margin.left, x2: width - margin.right, y1: Y(p), y2: Y(p) }));
				nodes.push(svg('text', { x: margin.left - 8, y: Y(p) + 4, 'text-anchor': 'end' }, [speeds.length ? String(rpm(p)) : p + '%']));
			});
			for (var t = T0; t <= T1; t += 10) {
				nodes.push(svg('line', { 'class': 'grid', x1: X(t), x2: X(t), y1: margin.top, y2: bottom }));
				nodes.push(svg('text', { x: X(t), y: bottom + 16, 'text-anchor': 'middle' }, [String(t)]));
			}
			nodes.push(svg('text', { x: (margin.left + width - margin.right) / 2, y: HEIGHT - 4, 'text-anchor': 'middle' }, ['CPU 温度（°C）']));
			nodes.push(svg('text', { x: margin.left - 8, y: 11, 'text-anchor': 'end' }, [speeds.length ? 'RPM' : '转速']));
			if (state.calibration) {
				var floor = Y(state.calibration.min_pwm / 2.55);
				nodes.push(svg('line', { 'class': 'floor', x1: margin.left, x2: width - margin.right, y1: floor, y2: floor }));
			}
			line = svg('path', { 'class': 'curve' });
			marker = svg('line', { 'class': 'now', y1: margin.top, y2: bottom });
			dot = svg('circle', { 'class': 'now-dot', r: 5 });
			markerText = svg('text', { 'class': 'now-text', y: 14 });
			handles = points.map(function(_, i) { return handle(i); });
			chart.replaceChildren.apply(chart, nodes.concat([line, marker, dot, markerText], handles));
			selected = Math.min(selected, points.length - 1);
			paint();
		};
		new ResizeObserver(function() {
			if (chart.clientWidth !== width) { width = chart.clientWidth; layout(); }
		}).observe(chart);
		[temperature, speed].forEach(function(input) {
			input.addEventListener('change', function() {
				move(selected, input === temperature && input.value ? Number(input.value) : points[selected][0],
					input === speed && input.value ? Number(input.value) : points[selected][1]);
			});
		});
		Object.keys(presetNames).forEach(function(name) {
			var b = button('neutral', presetNames[name], function() { points = parse(state.presets[name]); layout(); });
			b.dataset.preset = name;
			presets.appendChild(b);
		});

		// ---- Speed test ----
		var result = E('div'), testNote = E('p', { 'aria-live': 'polite' }), bar = E('div'), track = E('div', { 'class': 'cbi-progressbar' }, bar);
		var progress = E('div', { style: 'padding:0 1.25rem' }, track);
		var start = button('action', '自动测试', function() { invoke(calibrate); });
		var stop = button('neutral', '取消测试', function() { invoke(cancel); });
		var slider = E('input', { type: 'range', min: 0, max: 255, value: data.pwm === undefined ? 255 : data.pwm, 'aria-label': '试转输出' });
		var sliderText = E('span', {}, percent(slider.value) + '%');
		var keep = button('apply', '记为最低可转输出', function() { invoke(function() { return record(Number(slider.value)); }); });
		var end = button('neutral', '结束试转', function() { invoke(cancel); });
		var manual = E('div', {}, [
			E('p', {}, '手动测试：向左拖动滑块，听到风扇停转后再向右调到刚好能稳定转动，然后记录。'),
			E('div', { 'class': 'fan-row' }, [slider, sliderText]),
			E('div', { 'class': 'fan-row' }, [keep, end])
		]);
		// One request at a time; the last position always gets through.
		var sending = false, wanted = null;
		var send = function() {
			if (sending || wanted === null) return;
			var pwm = wanted;
			wanted = null; sending = true;
			tryOutput(pwm).then(function(r) {
				if (!r.ok) throw new Error(r.message);
			}).catch(function(e) { ui.addNotification(null, E('p', reason(e)), 'error'); })
			.then(refresh).finally(function() { sending = false; send(); });
		};
		slider.addEventListener('input', function() {
			sliderText.textContent = percent(slider.value) + '%';
			wanted = Number(slider.value);
			send();
		});

		var summary = E('div'), sensors = E('div'), captions = E('p', { 'class': 'cbi-section-description' });
		var freshness = E('p', { 'class': 'cbi-section-description' });
		var update = function(d) {
			if (!Array.isArray(d.sensors) || !d.presets) throw new Error('状态数据不完整');
			var c = d.calibration, testing = d.phase === 'running', hot = d.temp === undefined || d.temp >= 80000;
			var redraw = JSON.stringify(c) !== JSON.stringify(state.calibration);
			// Follow a curve saved elsewhere, unless this one has been edited.
			if (d.curve && d.curve !== saved && format(points) === saved) { points = parse(d.curve); redraw = true; }
			saved = d.curve;
			state = d;
			speeds = c && c.speeds ? [[0, 0]].concat(parse(c.speeds)) : [];
			if (redraw) layout();
			buttons();
			if (line) paintNow();

			summary.replaceChildren(
				row('CPU 温度', celsius(d.temp)),
				row('风扇转速', d.pwm === undefined ? '未检测到风扇' : (d.rpm && d.rpm <= 20000 ? d.rpm + ' RPM，' : '') + '输出 ' + percent(d.pwm) + '%'),
				row('控制状态', !d.running ? '服务未运行，由内核温控接管' : testing ? '正在测试' : d.phase === 'manual' ? '正在手动试转' :
					!d.curve ? '保存的曲线无效，正在全速运行' : '按曲线自动调速')
			);
			sensors.replaceChildren.apply(sensors, d.sensors.map(function(s) {
				return row(sensorNames[s.name] || s.name, celsius(s.temp));
			}));
			captions.textContent = '拖动圆点调整，也可用方向键微调。灰色区域：达到 90 °C 强制全速。' +
				(c ? '横向虚线：最低可转输出 ' + percent(c.min_pwm) + '%，更低的非零设定按它运行。' : '');

			result.replaceChildren(row('上次结果', !c ? '尚未测试' : c.speeds ?
				'转速 ' + speeds[1][1] + '–' + speeds[speeds.length - 1][1] + ' RPM，最低可转 ' + percent(c.min_pwm) + '%，起转 ' + percent(c.start_pwm) + '%' :
				'最低可转 ' + percent(c.min_pwm) + '%（手动记录）'));
			testNote.textContent = testing ? '正在测试 ' + d.progress + '%，风扇会忽快忽慢并短暂停转。' :
				hot && d.phase !== 'hot' ? 'CPU 温度达到 80 °C 或无法读取，暂时不能测试。' : phases[d.phase] || '';
			progress.style.display = testing ? '' : 'none';
			track.title = d.progress + '%';
			bar.style.width = d.progress + '%';
			manual.style.display = !testing && (!speeds.length || d.phase === 'nofeedback' || d.phase === 'manual') ? '' : 'none';
			start.style.display = testing ? 'none' : '';
			stop.style.display = testing ? '' : 'none';
			start.disabled = busy || !d.running || hot || d.phase === 'manual';
			stop.disabled = busy;
			slider.disabled = !d.running || hot;
			if (slider.disabled) wanted = null;
			keep.disabled = busy || d.phase !== 'manual' || slider.value === '0';
			end.disabled = busy || d.phase !== 'manual';
		};
		var refresh = function() {
			return getStatus().then(function(d) {
				update(d);
				freshness.textContent = '每 2 秒刷新 · 最近更新 ' + new Date().toLocaleTimeString();
			}).catch(function(e) {
				freshness.textContent = '刷新失败：' + reason(e) + '（显示上一次读数）';
			});
		};
		var invoke = function(fn) {
			busy = true; update(state);
			return fn().then(function(r) {
				if (!r.ok) throw new Error(r.message || '操作失败');
				if (r.message) ui.addNotification(null, E('p', r.message), 'info');
			}).catch(function(e) { ui.addNotification(null, E('p', reason(e)), 'error'); })
			.then(refresh).finally(function() { busy = false; update(state); });
		};
		update(data);
		poll.add(function() {
			return busy || document.hidden ? Promise.resolve() : refresh();
		}, 2);

		return E('div', {}, [
			E('style', {}, css),
			E('h2', {}, '散热风扇控制'),
			E('div', { 'class': 'cbi-section' }, [E('h3', {}, '实时状态'), summary, freshness]),
			E('div', { 'class': 'cbi-section' }, [
				E('h3', {}, '转速曲线'), presets, chart, captions,
				E('div', { 'class': 'fan-row' }, ['所选点', temperature, '°C', speed, '%', speedNote]),
				E('div', { 'class': 'fan-row' }, [add, remove]),
				E('div', { 'class': 'fan-row' }, [apply, reset])
			]),
			E('div', { 'class': 'cbi-section' }, [
				E('h3', {}, '风扇转速测试'),
				E('p', {}, '测出风扇能稳定转动的最低输出和实际转速范围，约 1–2 分钟。超过 80 °C 会自动中止。'),
				result, testNote, progress,
				E('div', { 'class': 'fan-row' }, [start, stop]),
				manual
			]),
			E('div', { 'class': 'cbi-section' }, [E('h3', {}, '温度传感器'), sensors])
		]);
	},
	handleSaveApply: null,
	handleSave: null,
	handleReset: null
});
