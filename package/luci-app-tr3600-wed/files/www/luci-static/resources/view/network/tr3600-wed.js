'use strict';
'require view';
'require fs';
'require ui';

var backend = '/usr/libexec/tr3600-wed';

function call(args) {
	return fs.exec(backend, args).then(function(r) {
		if (r.code !== 0) throw new Error(r.stderr || '读取 WED 状态失败');
		return JSON.parse(r.stdout);
	});
}

function state(d) {
	if (!d.supported) return '不可用：无线驱动未加载';
	if (!d.running) return '未启用';
	return d.attached ? '已启用，无线设备已接入 WED' : '已启用，但无线设备未接入，请查看下方日志';
}

return view.extend({
	load: function() { return call(['status']); },
	render: function(data) {
		var body = E('div'), log = E('pre', { style: 'white-space:pre-wrap;max-height:18em;overflow:auto' });
		var button = E('button', { 'class': 'cbi-button cbi-button-apply', type: 'button' });
		var current = data;
		var row = function(label, value) {
			return E('div', { 'class': 'cbi-value' }, [
				E('label', { 'class': 'cbi-value-title' }, label),
				E('div', { 'class': 'cbi-value-field' }, value)
			]);
		};
		var update = function(d) {
			current = d;
			body.replaceChildren(
				row('当前状态', state(d)),
				row('重启后', (d.configured ? '启用' : '关闭') + (d.configured !== d.running ? '（重启后生效）' : '')),
				row('硬件流量分载', d.hw_offload ? '已开启' : '未开启，WED 不会加速流量')
			);
			log.textContent = d.log || '暂无相关日志';
			button.textContent = d.configured ? '关闭 WED' : '启用 WED';
			button.disabled = !d.supported;
		};
		button.addEventListener('click', function() {
			button.disabled = true;
			call(['set', current.configured ? '0' : '1']).then(function(d) {
				update(d);
				ui.addNotification(null, E('p', '已保存，重启路由器后生效。'), 'info');
			}).catch(function(e) {
				button.disabled = false;
				ui.addNotification(null, E('p', e.message), 'error');
			});
		});
		update(data);
		return E('div', {}, [
			E('h2', {}, '网络加速'),
			E('div', { 'class': 'cbi-section' }, [
				E('h3', {}, 'WED 无线硬件加速'),
				E('p', {}, '让 Wi‑Fi 流量也走 MediaTek 硬件转发，降低 CPU 占用。TR3000 默认开启；TR3600 默认关闭，属于实验功能。如启用后无线异常，请用网线进入本页关闭并重启。'),
				body,
				E('p', {}, [button, ' ', E('a', { 'class': 'cbi-button cbi-button-action', href: L.url('admin', 'system', 'reboot') }, '前往重启')])
			]),
			E('div', { 'class': 'cbi-section' }, [
				E('h3', {}, '流量分载与全锥形 NAT'),
				E('p', {}, '这两项由 ImmortalWrt 自带，在防火墙的“常规设置”里调整。经过代理的流量不走硬件加速。'),
				E('p', {}, E('a', { 'class': 'cbi-button cbi-button-action', href: L.url('admin', 'network', 'firewall') }, '防火墙设置'))
			]),
			E('div', { 'class': 'cbi-section' }, [E('h3', {}, '驱动日志'), log])
		]);
	},
	handleSaveApply: null,
	handleSave: null,
	handleReset: null
});
