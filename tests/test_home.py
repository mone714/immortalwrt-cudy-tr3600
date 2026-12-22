"""Run the home page backend against a fake router; needs the ucode interpreter.

Set UCODE to a command if it is not in PATH, e.g. "docker run ... ucode".
Set ROUTER to a command that runs a shell on a disposable system with rpcd and
netifd, e.g. "docker exec -i NAME", to test for leaks as well. The package is
copied to it and its network is stopped for a moment.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / 'package/luci-app-tr3600-home/files'
BACKEND = (FILES / 'usr/share/rpcd/ucode/tr3600.home').read_text(encoding='utf-8')
RECORDER = (FILES / 'usr/libexec/tr3600-home-history').read_text(encoding='utf-8')
SHARED = (FILES / 'usr/share/ucode/tr3600/net.uc').read_text(encoding='utf-8')
UCODE = shlex.split(os.environ.get('UCODE', 'ucode'))
ROUTER = shlex.split(os.environ.get('ROUTER', ''))

FAKES = """
const RT = { RTM_GETNEIGH: 30, NLM_F_DUMP: 768, AF_BRIDGE: 7 };
const NL = { NL80211_CMD_GET_INTERFACE: 5, NL80211_CMD_GET_STATION: 17, NLM_F_DUMP: 768 };
const rtnl = (command, flags, query) => query.family == 7 ? FAKE.fdb : FAKE.neighbours;
const nl80211 = (command, flags, query) => command == 5 ? FAKE.radios : FAKE.stations[query.dev];
const cursor = () => ({
	get: (config, section, option) => option ? FAKE.uci[config]?.[section]?.[option] : FAKE.uci[config]?.[section]?.['.type'],
	get_first: (config, type) => filter(keys(FAKE.uci[config] ?? {}), name => FAKE.uci[config][name]['.type'] == type)[0],
	foreach: (config, type, callback) => {
		for (let name, section in FAKE.uci[config])
			if (section['.type'] == type)
				callback(section);
	}
});
"""
DRIVER = """
import { readfile, writefile } from 'fs';
const steps = json(readfile('%s/steps.json'));
global.clock = () => [ int(FAKE.clock / 1000), FAKE.clock %% 1000 * 1000000 ];
global.FAKE = steps[0];
let opened = 0, timeouts = {};
global.CONNECT = (socket, timeout) => {
	opened++;
	timeouts[timeout ?? 30] = true;
	return {
		call: (object, method, args) => object == 'usteer' ? FAKE.usteer?.[method] : object == 'network.interface'
			? FAKE.interfaces && { interface: FAKE.interfaces } : FAKE.modes && { 'link-supported': FAKE.modes[args.name] },
		disconnect: () => { opened--; }
	};
};
const api = loadfile('%s/backend.uc')();
const results = map(steps, step => {
	global.FAKE = step;
	for (let path, content in step.files)
		writefile('%s' + path, content);
	return api['tr3600.home'][step.method ?? 'status'].call();
});
print({ results, opened, timeouts: keys(timeouts) });
"""
RECORDER_DRIVER = """
import { readfile, unlink, writefile } from 'fs';
const steps = json(readfile('%s/steps.json')), saved = [], calls = {};
let step = 0, time = 0, opened = 0;
function enter() {
	time += steps[step].after;
	for (let path, content in steps[step].files)
		content == null ? unlink('%s' + path) : writefile('%s' + path, content);
}
global.clock = () => [ int(time / 1000), time %% 1000 * 1000000 ];
global.CONNECT = () => {
	opened++;
	return {
		call: object => {
			calls[object] = (calls[object] ?? 0) + 1;
			const interfaces = steps[step].interfaces;
			return !interfaces ? null : object == 'tr3600.home' ? { devices: [ 1, 2, 3 ] } : { interface: interfaces };
		},
		disconnect: () => { opened--; }
	};
};
global.LOOP = tick => {
	while (true) {
		enter();
		tick();
		push(saved, readfile('%s/var/run/tr3600-home.json'));
		if (++step == length(steps))
			break;
	}
	print({ saved, calls, opened });
};
loadfile('%s/recorder.uc')();
"""


def under(root, source):
    """Point the system paths of a script, and its shared module, below root."""
    source = source.replace("from 'tr3600.net'", "from './net.uc'")
    source = source.replace("import { connect } from 'ubus';\n", 'const connect = (...args) => CONNECT(...args);\n')
    return re.sub(r"(['`])/(?=(?:sys|proc|etc|tmp|var|usr/libexec)/)", rf'\1{root}/', source)


# Documentation addresses; the locally administered MACs are assembled to
# keep device identifiers out of the sources.
PC, NAS, PHONE, GONE = (':'.join(['02', '00', '00', '00', '00', n]) for n in ('0A', '0B', '0C', '0D'))
REACHABLE, STALE, FAILED = 2, 4, 32
WAN_IP, SERVER = '203.0.113.5', '198.51.100.9'


def flow(source, target, up, down, sport=5000, dport=443, reply=None, protocol='tcp', tail='[HW_OFFLOAD] mark=0 use=2'):
    back, to = reply or (target, WAN_IP)
    family = 'ipv6     10' if ':' in source else 'ipv4     2'
    number, timer = ('6', '7000 ESTABLISHED ') if protocol == 'tcp' else ('17', '60 ')
    return (f'{family} {protocol:<8} {number} {timer}src={source} dst={target} sport={sport} dport={dport} packets=3 bytes={up} '
            f'src={back} dst={to} sport={dport} dport={sport} packets=4 bytes={down} {tail}\n')


# Two of each kind, next to lines LuCI leaves out and lines that make no sense
CONNTRACK = (
    flow('192.168.10.10', SERVER, 1, 1) + flow('2001:0db8:0000:0000:0000:0000:0000:000a', '2606:4700:0000:0000:0000:0000:0000:1111', 1, 1)
    + flow('192.168.10.10', SERVER, 1, 1, protocol='udp') + flow('2001:0db8:0000:0000:0000:0000:0000:000a', '2606:4700:0000:0000:0000:0000:0000:1111', 1, 1, protocol='udp')
    + 'ipv4     2 icmp     1 29 src=192.168.10.10 dst=1.1.1.1 type=8 code=0 id=1 packets=1 bytes=84 src=1.1.1.1 dst=192.168.10.10 type=0 code=0 id=1 packets=1 bytes=84 mark=0 use=2\n'
    + 'ipv6     10 icmpv6   58 29 src=fd00:0000 dst=fd00:0001 type=128 code=0 id=1 packets=1 bytes=84 [UNREPLIED] src=fd00:0001 dst=fd00:0000 type=129 code=0 id=1 packets=0 bytes=0 mark=0 use=2\n'
    + flow('192.168.10.10', SERVER, 1, 1).replace('ESTABLISHED', 'TIME_WAIT') + flow('127.0.0.1', '127.0.0.1', 1, 1, reply=('127.0.0.1', '127.0.0.1'))
    + 'nonsense\nsrc= dst=\n')


def route6(device, metric, flags=0x450003, target='0' * 32 + ' 00'):
    return f"{target} {'0' * 32} 00 {'fe80'.ljust(32, '0')} {metric:08x} 00000001 00000000 {flags:08x} {device:>8}\n"


# What tr3600-failover adds while the modem is in use
NO_IPV6 = ('lo', 1, 0x200200, '2'.ljust(32, '0') + ' 03')


def neighbour(ip, mac, state=REACHABLE, dev='br-lan'):
    return {'dst': ip, 'lladdr': mac.lower(), 'state': state, 'dev': dev}


def bridged(mac, dev, state=REACHABLE):
    return {'lladdr': mac.lower(), 'master': 'br-lan', 'dev': dev, 'state': state}


@unittest.skipUnless(shutil.which(UCODE[0]), 'ucode interpreter not found')
class Backend(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        for name, speed, down, up in (('eth0', 2500, 9000, 800), ('eth1', 1000, 70, 60)):
            self.netdev(name, speed, down, up)
        for name in ('br-lan', 'phy0.0-ap0', 'phy0.1-ap0'):
            self.netdev(name)
        for name in ('phy0.0-ap0', 'phy0.1-ap0'):
            self.write(f'sys/class/net/{name}/phy80211/name', 'phy0')
        for name in ('eth1', 'phy0.0-ap0', 'phy0.1-ap0'):
            self.write(f'sys/class/net/br-lan/brif/{name}/state', '3')
        self.routes(('eth0', 100))
        (self.root / 'var/run').mkdir(parents=True)
        for path, text in {
            'proc/stat': 'cpu  10 0 10 70 10 0 0 0 0 0\ncpu0 1 1 1 1\ncpu1 1 1 1 1\nintr 1\n', 'proc/loadavg': '0.42 1.05 12.30 1/99 4242\n', 'proc/uptime': '3600.12 1.0\n',
            'proc/meminfo': 'MemTotal:         500000 kB\nMemFree:  1 kB\nMemAvailable:     300000 kB\n',
            'proc/sys/net/netfilter/nf_conntrack_acct': '1\n', 'proc/net/nf_conntrack': '',
            'etc/openwrt_release': "DISTRIB_DESCRIPTION='ImmortalWrt SNAPSHOT r1-abc'\n",
            'proc/sys/kernel/osrelease': '6.18.67\n', 'tmp/sysinfo/model': 'Cudy TR3600 v1\n',
        }.items():
            self.write(path, text)
        self.state = {
            'clock': 100000, 'neighbours': [], 'fdb': [], 'radios': [], 'stations': {}, 'files': {},
            'modes': {'eth0': ['10baseT-H', '1000baseT-F', '2500baseT-F'], 'eth1': ['100baseT-F', '2500baseT-F']},
            'uci': {'network': {'usbwan': {'.type': 'interface', 'device': 'eth2'}}, 'dhcp': {'main': {'.type': 'dnsmasq'}}},
            'interfaces': [
                {'interface': 'lan', 'up': True, 'proto': 'static', 'device': 'br-lan', 'l3_device': 'br-lan',
                 'ipv4-address': [{'address': '192.168.10.1', 'mask': 24}],
                 'ipv6-prefix-assignment': [{'local-address': {'address': 'fd00::1'}}]},
                {'interface': 'wan', 'up': True, 'proto': 'dhcp', 'device': 'eth0', 'l3_device': 'eth0',
                 'ipv4-address': [{'address': WAN_IP, 'mask': 24}], 'route': [{'target': '0.0.0.0', 'mask': 0}],
                 'dns-server': ['192.0.2.53']},
                {'interface': 'wan6', 'up': True, 'proto': 'dhcpv6', 'device': 'eth0', 'l3_device': 'eth0',
                 'ipv6-address': [{'address': '2001:db8::5', 'mask': 64}], 'dns-server': ['2001:db8::53', '192.0.2.53']},
            ],
        }

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')

    def link(self, path, target):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).symlink_to(self.root / target)

    def netdev(self, name, speed=None, down=0, up=0):
        for path, value in (('carrier', 1), ('speed', speed), ('statistics/rx_bytes', down), ('statistics/tx_bytes', up)):
            if value is not None:
                self.write(f'sys/class/net/{name}/{path}', f'{value}\n')

    def routes(self, *lines):
        self.write('proc/net/route', 'Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n' + ''.join(
            f'{device}\t00000000\t0100000A\t0003\t0\t0\t{metric}\t00000000\t0\t0\t0\n' for device, metric in lines))

    def routes6(self, *lines):
        self.write('proc/net/ipv6_route', route6('lo', 0xffffffff, 0x200200) + ''.join(route6(*line) for line in lines))

    def modem(self):
        self.netdev('eth2', down=5000, up=400)
        usb = 'sys/devices/soc/usb2/2-1'
        for name, value in (('speed', '480'), ('product', 'F40'), ('manufacturer', 'ZTE')):
            self.write(f'{usb}/{name}', value + '\n')
        self.write(f'{usb}/2-1:1.0/bInterfaceClass', 'e0')
        self.link('sys/class/net/eth2/device', f'{usb}/2-1:1.0')
        self.state['interfaces'].append(
            {'interface': 'usbwan', 'up': True, 'proto': 'dhcp', 'device': 'eth2', 'l3_device': 'eth2',
             'ipv4-address': [{'address': '192.168.0.9'}], 'route': [{'mask': 0}], 'dns-server': ['192.168.0.1']})

    def run_steps(self, *changes, driver=DRIVER):
        source = re.sub(r"^import .* from '(?:uci|rtnl|nl80211)';\n", '', BACKEND, flags=re.M)
        source = source.replace("from 'fs';\n", "from 'fs';\n" + FAKES, 1)
        # A new folder each time: a container may cache files rewritten on the host.
        run = Path(tempfile.mkdtemp(dir=self.root))
        (run / 'backend.uc').write_text(under(self.root, source), encoding='utf-8')
        (run / 'net.uc').write_text(under(self.root, SHARED), encoding='utf-8')
        (run / 'run.uc').write_text(driver % (run, run, self.root))
        (run / 'steps.json').write_text(json.dumps([{**self.state, **change} for change in changes or [{}]]))
        done = subprocess.run([*UCODE, str(run / 'run.uc')], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        result = json.loads(done.stdout)
        self.opened, self.timeouts = result['opened'], result['timeouts']
        return result['results']

    def conntrack(self, *tables, step=3000):
        return self.run_steps(*({'clock': 100000 + index * step, 'files': {'/proc/net/nf_conntrack': ''.join(table)}}
                                for index, table in enumerate(tables)))

    def wired(self, *macs):
        hosts = {PC: '192.168.10.10', NAS: '192.168.10.20'}
        self.state['neighbours'] = [neighbour(hosts[mac], mac) for mac in macs]
        self.state['fdb'] = [bridged(mac, 'eth1') for mac in macs]

    def traffic(self, results, mac=PC):
        return [[(d['down'], d['up']) for d in result['devices'] if d['mac'] == mac][0] for result in results]

    def test_wired_line_and_exit(self):
        result, = self.run_steps()
        self.assertEqual({key: result['wan'][key] for key in ('connected', 'carrier', 'speed', 'max', 'down', 'up', 't')},
                         {'connected': True, 'carrier': True, 'speed': 2500, 'max': 2500, 'down': 9000, 'up': 800, 't': 100000})
        self.assertEqual(result['exit']['interface'], 'wan')
        self.assertEqual(result['exit']['ipv6'], ['2001:db8::5'])
        self.assertEqual(result['exit']['dns'], ['192.0.2.53', '2001:db8::53'])
        self.assertEqual([result['usb']['present'], result['failover'], result['domain']], [False, None, None])
        self.assertEqual(result['links'], [{'id': 'eth1', 'wired': True, 'carrier': True, 'speed': 1000, 'max': 2500}])
        self.assertEqual([result['line'], result['address']], ['wan', '192.168.10.1'])
        self.assertEqual(result['devices'], [])

    def test_pppoe_is_counted_on_the_port_below(self):
        self.netdev('pppoe-wan', down=1, up=1)
        self.state['interfaces'][1].update(proto='pppoe', l3_device='pppoe-wan')
        self.routes(('pppoe-wan', 100))
        self.state['interfaces'].append({'interface': 'wan_6', 'up': True, 'dynamic': True, 'device': 'pppoe-wan', 'l3_device': 'pppoe-wan'})
        self.state['interfaces'].append({'interface': 'WAN6', 'up': True, 'device': 'pppoe-wan', 'l3_device': 'pppoe-wan'})
        self.state['interfaces'].reverse()
        result, = self.run_steps()
        self.assertEqual([result['exit'][key] for key in ('interface', 'device', 'down')], ['wan', 'eth0', 9000])

    def test_vlan_is_counted_on_the_port_below(self):
        self.netdev('eth0.35', down=1, up=1)
        self.state['interfaces'][1].update(device='eth0.35', l3_device='eth0.35')
        self.link('sys/class/net/eth0.35/lower_eth0', 'sys/class/net/eth0')
        self.routes(('eth0.35', 100))
        result, = self.run_steps()
        self.assertEqual([result[key]['down'] for key in ('exit', 'wan')], [9000, 9000])

    def domain(self, uci, files={}):
        for path, text in files.items():
            self.write(path, text)
        self.state['uci'].update(uci)
        result, = self.run_steps()
        return result['domain']

    def test_domain_of_the_luci_ddns_client(self):
        sample = {'.type': 'service', 'lookup_host': 'yourhost.example.com'}
        self.assertIsNone(self.domain({'ddns': {'myddns_ipv4': sample}}))
        self.assertEqual(self.domain({'ddns': {'myddns_ipv4': sample, 'home': {
            '.type': 'service', 'enabled': '1', 'lookup_host': 'home.example.com'}}}), 'home.example.com')

    # As DDNS-Go 6 writes it: the first entry is switched off, the second
    # names its root domain apart and carries settings for the provider.
    DDNS_GO = """dnsconf:
    - name: ""
      ipv4:
        enable: false
        domains:
            - off.example.com
      ipv6:
        enable: false
        domains:
            - ""
      dns:
        name: alidns
    - name: second
      ipv4:
        enable: true
        gettype: url
        url: https://example.org/ip#addr
        domains:
            - "nas:example.net?Line=default"
            - other.example.net
      ipv6:
        enable: true
        domains: []
user:
    username: admin
"""

    def test_domain_of_ddns_go(self):
        on = {'ddns-go': {'config': {'.type': 'ddns-go', 'enabled': '1'}}}
        self.assertEqual(self.domain(on, {'etc/ddns-go/config.yaml': self.DDNS_GO}), 'nas.example.net')
        self.assertIsNone(self.domain({'ddns-go': {'config': {'.type': 'ddns-go', 'enabled': '0'}}}))

    def test_domain_of_ddns_go_from_sirpdboy_in_the_old_layout(self):
        old = 'ipv4:\n  enable: false\n  domains:\n  - v4.example.com\nipv6:\n  enable: true\n  domains:\n  - "@:example.com"\ndns:\n  name: cloudflare\n'
        self.assertEqual(self.domain({'ddns-go': {'config': {'.type': 'basic', 'enabled': '1'}}},
                                     {'etc/ddns-go/ddns-go-config.yaml': old}), 'example.com')

    def test_domain_of_aliddns(self):
        base = {'.type': 'base', 'enable': '1', 'main_domain': 'example.com', 'sub_domain': 'home'}
        self.assertEqual(self.domain({'aliddns': {'base': base}}), 'home.example.com')
        self.assertEqual(self.domain({'aliddns': {'base': {**base, 'sub_domain': '@'}}}), 'example.com')
        self.assertIsNone(self.domain({'aliddns': {'base': {**base, 'enable': '0'}}}))

    def test_luci_ddns_client_comes_first(self):
        self.assertEqual(self.domain({
            'ddns': {'home': {'.type': 'service', 'enabled': '1', 'lookup_host': 'home.example.com'}},
            'aliddns': {'base': {'.type': 'base', 'enable': '1', 'main_domain': 'example.com', 'sub_domain': 'ali'}},
        }), 'home.example.com')

    def test_failover_moves_the_exit_to_the_modem(self):
        self.modem()
        self.routes(('eth0', 100), ('eth2', 200), ('eth2', 1))
        self.write('var/run/tr3600-failover', 'usb\n')
        result, = self.run_steps()
        self.assertEqual([result['usb'][key] for key in ('present', 'connected', 'speed', 'max', 'product', 'down')],
                         [True, True, 480, None, 'F40', 5000])
        self.assertEqual([result['exit'][key] for key in ('interface', 'address', 'ipv6', 'dns')],
                         ['usbwan', '192.168.0.9', [], ['192.168.0.1']])
        self.assertEqual([result['failover'], result['wan']['carrier']], ['usb', True])
        self.assertNotIn('eth2', [link['id'] for link in result['links']])

    def test_fixed_dns_servers_replace_those_of_the_line(self):
        self.state['uci']['dhcp']['main'].update(noresolv='1', server=['/lan/192.0.2.1', '127.0.0.1#7874'])
        self.assertEqual(self.run_steps()[0]['exit']['dns'], ['127.0.0.1#7874'])

    def test_totals_grow_when_connections_close(self):
        self.wired(PC)
        a, b = (lambda up, down: flow('192.168.10.10', SERVER, up, down)), flow('192.168.10.10', SERVER, 5, 50, sport=6000)
        results = self.conntrack([a(1000, 9000)], [a(1500, 19000), b], [b], [b], [a(10, 20), b])
        self.assertEqual(self.traffic(results), [(0, 0), (10050, 505), (10050, 505), (10050, 505), (10070, 515)])

    def test_entry_missed_by_one_read_is_not_counted_again(self):
        self.wired(PC)
        a = flow('192.168.10.10', SERVER, 1000, 9000)
        self.assertEqual(self.traffic(self.conntrack([a], [], [a], [], [], [a])), [(0, 0)] * 6)

    def test_long_gone_connections_are_forgotten(self):
        self.wired(PC)
        a = flow('192.168.10.10', SERVER, 10, 90)
        results = self.conntrack([a], *[[]] * 8, [a])
        self.assertEqual(self.traffic(results)[-1], (90, 10))

    def test_only_traffic_through_the_router_counts(self):
        self.wired(PC, NAS)
        self.state['neighbours'].append(neighbour('2001:db8::a', PC))
        inside = [
            flow('192.168.10.10', '192.168.10.1', 1, 1, reply=('192.168.10.1', '192.168.10.10')),
            flow('192.168.10.10', WAN_IP, 2, 2, reply=('192.168.10.20', '192.168.10.1')),
            flow('192.168.10.10', '192.168.10.20', 4, 4, reply=('192.168.10.20', '192.168.10.10')),
            flow('192.168.10.1', '192.168.10.10', 8, 8, reply=('192.168.10.10', '192.168.10.1')),
        ]
        forwarded = flow(SERVER, WAN_IP, 300, 7000, reply=('192.168.10.20', SERVER))
        proxied = flow('192.168.10.10', '198.18.0.7', 20, 30, reply=('192.168.10.1', '192.168.10.10'))
        v6 = flow('2001:0db8:0000:0000:0000:0000:0000:000a', '2606:4700:0000:0000:0000:0000:0000:1111', 100, 200, protocol='udp')
        ping = 'ipv4     2 icmp     1 29 src=192.168.10.10 dst=1.1.1.1 type=8 code=0 id=1 packets=1 bytes=84 src=1.1.1.1 dst=' \
               f'{WAN_IP} type=0 code=0 id=1 packets=1 bytes=84 mark=0 use=2\n'
        results = self.conntrack([], [*inside, forwarded, proxied, v6, ping])
        self.assertEqual(self.traffic(results)[1], (230, 120))
        self.assertEqual(self.traffic(results, NAS)[1], (300, 7000))

    def test_table_is_shared_and_read_at_most_every_three_seconds(self):
        self.wired(PC)
        tables = [[flow('192.168.10.10', SERVER, 10 * n, 100 * n)] for n in range(1, 6)]
        results = self.conntrack(*tables, step=1000)
        self.assertEqual(self.traffic(results), [(0, 0)] * 3 + [(300, 30)] * 2)
        self.assertEqual([r['devices'][0]['t'] for r in results], [100000] * 3 + [103000] * 2)

    def test_no_wired_rate_without_accounting(self):
        self.wired(PC)
        self.write('proc/sys/net/netfilter/nf_conntrack_acct', '0\n')
        device, = self.run_steps()[0]['devices']
        self.assertNotIn('down', device)

    def wireless(self):
        self.state['radios'] = [
            {'ifname': 'phy0.0-ap0', 'iftype': 3, 'wiphy_freq': 2437, 'channel_width': 2},
            {'ifname': 'phy0.1-ap0', 'iftype': 3, 'wiphy_freq': 5180, 'channel_width': 5},
            {'ifname': 'phy0.1-sta0', 'iftype': 2, 'wiphy_freq': 5180, 'channel_width': 5}]
        self.state['stations'] = {'phy0.1-ap0': [{'mac': PHONE.lower(), 'sta_info': {
            'signal': -48, 'tx_bytes64': 900, 'rx_bytes64': 70, 'tx_bitrate': {'bitrate32': 28823}}}]}

    def test_wireless_devices_and_bands(self):
        self.wireless()
        self.state['neighbours'] = [neighbour('fe80::c', PHONE), neighbour('2001:db8::c', PHONE),
                                    neighbour('192.168.10.30', PHONE, STALE), neighbour('192.168.10.31', GONE, STALE)]
        self.state['fdb'] = [bridged(PHONE, 'phy0.1-ap0'), bridged(GONE, 'phy0.1-ap0')]
        result, = self.run_steps()
        self.assertEqual([(link['id'], link.get('width')) for link in result['links']],
                         [('2g', 40), ('5g', 160), ('eth1', None)])
        self.assertEqual(result['devices'], [{
            'mac': PHONE, 'ips': ['192.168.10.30', '2001:db8::c'], 'name': None, 'link': '5g', 'signal': -48,
            'rate': 2882.3, 'down': 900, 'up': 70, 't': 100000}])

    def test_multi_link_access_point(self):
        self.wireless()
        self.state['radios'] = [{'ifname': 'phy0.1-ap0', 'iftype': 3, 'mlo_links': [
            {'wiphy_freq': 2437, 'channel_width': 2}, {'wiphy_freq': 5180, 'channel_width': 5}]}]
        result, = self.run_steps()
        self.assertIn({'id': 'mlo', 'width': 160}, result['links'])
        self.assertEqual([device['link'] for device in result['devices']], ['mlo'])

    def test_offline_wired_devices_disappear(self):
        self.wired(PC, NAS)
        left = {'fdb': [], 'neighbours': [neighbour('192.168.10.10', PC, STALE), neighbour('192.168.10.20', NAS, FAILED)]}
        busy = {'/proc/net/nf_conntrack': flow('192.168.10.10', SERVER, 10, 10)}
        results = self.run_steps({}, {**left, 'clock': 103000, 'files': busy}, {**left, 'clock': 106000})
        self.assertEqual([[device['mac'] for device in result['devices']] for result in results], [[PC, NAS], [PC], []])

    def test_names(self):
        self.wired(PC, NAS)
        self.state['neighbours'] += [neighbour('192.168.10.30', PHONE), neighbour('192.168.10.31', GONE)]
        self.state['fdb'] += [bridged(PHONE, 'eth1'), bridged(GONE, 'eth1')]
        hostile = '<img/src=x onerror=alert(1)>'
        self.write('tmp/dhcp.leases', ''.join(f'1 {mac.lower()} 192.168.10.{n} {name} *\n' for mac, n, name in (
            (PC, 10, 'lease-pc'), (NAS, 20, 'lease-nas'), (PHONE, 30, hostile.replace(' ', '_')), (GONE, 31, '*'))))
        self.write('etc/ethers', f'{NAS.lower()} ethers-nas\n')
        self.write('etc/hosts', '127.0.0.1 localhost\n192.168.10.31 printer\n')
        self.state['uci']['dhcp']['pc'] = {'.type': 'host', 'name': 'static-pc', 'mac': [PC.lower()]}
        names = lambda: {device['mac']: device['name'] for device in self.run_steps()[0]['devices']}
        self.assertEqual(names(), {PC: 'static-pc', NAS: 'ethers-nas', PHONE: hostile.replace(' ', '_'), GONE: 'printer'})
        self.write('etc/quickstart/device-profiles.json',
                   json.dumps({'version': 3, 'records': {'mac:' + PC.lower(): {'alias': '书房电脑'}, 'mac:' + NAS.lower(): {}}}))
        self.assertEqual([names()[PC], names()[NAS]], ['书房电脑', 'ethers-nas'])

    def mesh(self, port='phy0.1-ap1.sta1', usteer=True, wired=()):
        """A satellite that uses NAS and GONE in the LAN and PHONE for its backhaul, with PC behind it."""
        self.wireless()
        self.state['stations'] = {'phy0.1-ap1.sta1': [{'mac': PHONE.lower(), 'sta_info': {
            'signal': -48, 'tx_bytes64': 900, 'rx_bytes64': 70, 'tx_bitrate': {'bitrate32': 12009}}}]}
        # The kernel lists the interface of the satellite first, without the name of the network.
        for name, kind, ssid in (('phy0.1-ap1', 3, 'TR-MESH-1'), ('phy0.1-ap1.sta1', 4, None)):
            self.state['radios'].insert(0, {'ifname': name, 'iftype': kind, 'wiphy_freq': 5180, 'channel_width': 3, 'ssid': ssid})
            self.write(f'sys/class/net/br-lan/brif/{name}/state', '3')
            self.write(f'sys/class/net/{name}/phy80211/name', 'phy0')
        self.state['fdb'] = [bridged(mac, port) for mac in (NAS, GONE, PC)]
        self.state['neighbours'] = [neighbour('192.168.10.20', NAS), neighbour('fd00::20', GONE), neighbour('fe80::20', GONE), neighbour('192.168.10.10', PC)]
        self.state['uci']['tr3600_mesh'] = {
            'main': {'.type': 'main', 'backhaul_ssid': 'TR-MESH-1'},
            'sat': {'.type': 'satellite', '.name': 'sat', 'name': 'cudy-tr3000-0abc', 'model': 'tr3000', 'mac': NAS.lower()}}
        self.write('etc/tr3600-mesh/sat.ip', '192.168.10.20\n')
        self.report(wired=wired)
        self.state['usteer'] = {
            'remote_hosts': {'192.168.10.20': {'id': 1}}, 'remote_info': {'192.168.10.20#hostapd.phy1-ap0': {'freq': 5180}},
            'get_clients': {PC.lower(): {'192.168.10.20#hostapd.phy1-ap0': {'connected': True, 'signal': -54}, 'hostapd.phy0.1-ap0': {'connected': False, 'signal': -60}}}
        } if usteer else {}

    def report(self, seen=3590, online=True, macs=(NAS, PHONE, GONE), wired=()):
        # Written by the program itself: a container may cache files rewritten on the host.
        (self.root / 'var/run/tr3600-mesh').mkdir(parents=True, exist_ok=True)
        self.state['files']['/var/run/tr3600-mesh/sat.json'] = (json.dumps({'seen': seen, 'online': online, 'macs': ','.join(macs).lower(), 'wired': ','.join(wired).lower()}))

    def test_a_satellite_and_what_is_behind_it(self):
        self.mesh()
        result, = self.run_steps()
        self.assertEqual(result['satellites'], [{'id': NAS, 'name': 'cudy-tr3000-0abc', 'model': 'tr3000', 'online': True,
                                                 'ips': ['192.168.10.20', 'fd00::20'], 'link': '5g', 'signal': -48, 'rate': 1200.9}])
        device, = result['devices']
        self.assertEqual([device[key] for key in ('mac', 'ips', 'via', 'link', 'signal')], [PC, ['192.168.10.10'], NAS, '5g', -54])
        self.assertEqual(result['role'], 'main')
        self.assertEqual([link['id'] for link in result['links']], ['2g', '5g', 'eth1'])

    def test_a_device_that_comes_back_to_the_main_router(self):
        self.mesh()
        home = {'phy0.1-ap0': [{'mac': PC.lower(), 'sta_info': {'signal': -40}}]}
        away, here = self.run_steps({}, {'stations': {**self.state['stations'], **home}, 'clock': 102000})
        self.assertEqual([[(device.get('via'), device['link']) for device in result['devices']] for result in (away, here)], [[(NAS, '5g')], [(None, '5g')]])

    def test_a_device_plugged_into_a_satellite(self):
        self.mesh()
        self.state['usteer']['get_clients'] = {}
        # Whatever comes over the backhaul is there, before any report tells of it.
        self.assertEqual([(d.get('via'), d['link']) for d in self.run_steps()[0]['devices']], [(NAS, 'wired')])
        # A cable may be shared with others, on a switch.
        for wired, wanted in (((PC,), (NAS, 'wired')), ((), (None, 'eth1'))):
            self.mesh(port='eth1', wired=wired)
            self.state['usteer']['get_clients'] = {}
            self.assertEqual([(d.get('via'), d['link']) for d in self.run_steps()[0]['devices']], [wanted])

    def test_a_satellite_on_a_cable(self):
        self.mesh(port='eth1')
        result, = self.run_steps()
        satellite, = result['satellites']
        self.assertEqual([satellite['online'], satellite['link'], satellite['speed'], 'signal' in satellite], [True, 'wired', 1000, False])
        self.assertEqual([(d['via'], d['link']) for d in result['devices']], [(NAS, '5g')])

    def test_a_satellite_that_is_gone(self):
        self.mesh()
        self.state['usteer']['remote_hosts'] = {'192.168.10.99': {}}
        self.assertFalse(self.run_steps()[0]['satellites'][0]['online'])
        self.mesh()
        self.state['fdb'], self.state['neighbours'], self.state['stations'] = [], [], {}
        satellite, = self.run_steps()[0]['satellites']
        self.assertEqual([satellite['name'], satellite['online'], satellite['ips'], 'link' in satellite], ['cudy-tr3000-0abc', False, ['192.168.10.20'], False])

    def test_without_usteer_the_reports_tell(self):
        for changes, online in (({}, True), ({'online': False}, False), ({'seen': 3000}, False)):
            self.mesh(usteer=False)
            self.report(**changes)
            self.assertEqual(self.run_steps()[0]['satellites'][0]['online'], online, changes)

    def test_a_satellite_that_does_not_report_its_addresses(self):
        self.mesh()
        self.state['uci']['tr3600_mesh']['sat']['mac'] = PC.replace('0A', 'FF').lower()
        self.state['files']['/var/run/tr3600-mesh/sat.json'] = '{'
        self.state['fdb'] = self.state['fdb'][:1]
        result, = self.run_steps()
        self.assertEqual([s['ips'] for s in result['satellites']], [['192.168.10.20']])
        self.assertNotIn(NAS, [device['mac'] for device in result['devices']])

    def test_without_a_mesh_nobody_is_asked(self):
        self.wired(PC)
        self.state['usteer'] = {'remote_hosts': 'not asked'}
        result, = self.run_steps()
        self.assertEqual((result['satellites'], result['role']), ([], None))
        self.state['uci']['tr3600_mesh'] = {'node': {'.type': 'node', 'state': 'satellite'}}
        self.assertEqual(self.run_steps()[0]['role'], 'satellite')

    def test_many_devices(self):
        macs = [':'.join(['02', '00', '00', '00', '01', f'{n:02X}']) for n in range(60)]
        self.state['neighbours'] = [neighbour(f'192.168.10.{100 + n}', mac) for n, mac in enumerate(macs)]
        self.state['fdb'] = [bridged(mac, 'eth1') for mac in macs]
        self.assertEqual(len(self.run_steps()[0]['devices']), 60)

    def test_temperatures_are_independent(self):
        self.assertEqual(self.run_steps()[0]['system']['temperatures'], {})
        self.write('sys/class/thermal/thermal_zone0/type', 'cpu-thermal\n')
        self.write('sys/class/thermal/thermal_zone0/temp', '58200\n')
        self.write('var/run/tr3600-wifi-temp', '95\nmt7996_phy0.1 61000\n')
        self.assertEqual(self.run_steps()[0]['system']['temperatures'], {'cpu': 58.2, 'wifi_5g': 61})
        self.write('sys/devices/mdio/hwmon/hwmon1/temp1_input', '52500\n')
        self.link('sys/class/net/eth0/phydev', 'sys/devices/mdio')
        self.assertEqual(self.run_steps()[0]['system']['temperatures'], {'cpu': 58.2, 'ethernet': 52.5, 'wifi_5g': 61})

    def test_temperatures_of_the_tr3000(self):
        # Its two bands are radios of their own.
        self.write('var/run/tr3600-wifi-temp', '95\nmt7915_phy0 52000\nmt7915_phy1 57000\n')
        self.assertEqual(self.run_steps()[0]['system']['temperatures'], {'wifi_2g': 52, 'wifi_5g': 57})

    def test_wifi_temperatures_come_from_their_own_reader(self):
        # Like the real one, which never waits for the radio.
        self.write('usr/libexec/tr3600-wifi-temp', '#!/bin/sh\necho "started $1" >> "${0%/usr/*}/started"\n')
        (self.root / 'usr/libexec/tr3600-wifi-temp').chmod(0o755)
        for number in (0, 1):
            self.write(f'sys/class/hwmon/hwmon{number}/name', f'mt7996_phy0.{number}\n')
            self.write(f'sys/class/hwmon/hwmon{number}/temp1_input', '99000\n')
        answer = {'/var/run/tr3600-wifi-temp': '100\nmt7996_phy0.0 60000\nmt7996_phy0.1 61000\n'}
        results = self.run_steps({'clock': 100000}, {'clock': 101000, 'files': answer}, {'clock': 106000}, {'clock': 120000})
        both = {'wifi_2g': 60, 'wifi_5g': 61}
        self.assertEqual([result['system']['temperatures'] for result in results], [{}, both, both, {}])
        self.assertEqual((self.root / 'started').read_text(), 'started wait\nstarted \nstarted wait\n')

    def test_system_and_fan(self):
        system = self.run_steps()[0]['system']
        self.assertEqual([system[key] for key in ('model', 'firmware', 'kernel', 'uptime', 'fan', 'disks')],
                         ['Cudy TR3600 v1', 'ImmortalWrt SNAPSHOT r1-abc', '6.18.67', 3600, None, []])
        self.assertEqual([system['cpu'], system['memory']], [{'idle': 80, 'total': 100}, {'total': 500000, 'available': 300000}])
        self.write('sys/class/hwmon/hwmon1/name', 'pwmfan\n')
        self.write('sys/class/hwmon/hwmon1/pwm1', '64\n')
        results = self.run_steps(*({'files': {'/sys/class/hwmon/hwmon1/fan1_input': rpm}} for rpm in ('0\n', '2400\n')))
        self.assertEqual([result['system']['fan'] for result in results], [{'percent': 25, 'rpm': None}, {'percent': 25, 'rpm': 2400}])

    def test_usb_disks(self):
        base = 'sys/devices/usb2/2-1/block'
        for name, sectors in (('sda', 2000), ('sda1', 1000), ('sdb', 4000)):
            self.write(f'{base}/{name}/size', f'{sectors}\n')
            self.link(f'sys/class/block/{name}', f'{base}/{name}')
        self.write(f'{base}/sda1/partition', '1\n')
        (self.root / 'my disk').mkdir()
        mount = str(self.root / 'my disk').replace(' ', '\\040')
        self.write('proc/self/mounts', f'/dev/root / squashfs ro 0 0\n/dev/sda1 {mount} ext4 rw 0 0\n/dev/sda1 {mount} ext4 rw 0 0\n')
        first, second = self.run_steps()[0]['system']['disks']
        self.assertEqual([first['device'], first['size'], first['mounted']], ['sda', 1024000, True])
        self.assertTrue(0 < first['used'] < first['total'])
        self.assertEqual(second, {'device': 'sdb', 'size': 2048000, 'mounted': False})

    def test_remote_domain_only_from_enabled_ddns(self):
        self.state['uci']['ddns'] = {'a': {'.type': 'service', 'enabled': '0', 'lookup_host': 'off.example'},
                                     'b': {'.type': 'service', 'enabled': '1', 'lookup_host': 'home.example'}}
        self.assertEqual(self.run_steps()[0]['domain'], 'home.example')


    def test_line_in_use(self):
        self.modem()
        states = {'wan': 'wan', 'single': 'wan', 'blocked': 'off', 'offline': 'off'}
        results = self.run_steps(*({'files': {'/var/run/tr3600-failover': state + '\n'}} for state in states))
        self.assertEqual([result['line'] for result in results], list(states.values()))

    def test_line_in_use_on_the_modem_and_without_any(self):
        self.modem()
        self.routes(('eth2', 200))
        self.assertEqual(self.run_steps()[0]['line'], 'usb')
        self.routes()
        result, = self.run_steps()
        self.assertEqual([result['line'], result['exit']], ['off', None])

    def test_line_without_ipv4(self):
        self.modem()
        self.routes()
        self.state['interfaces'][1].update(up=False)
        self.routes6(('tun0', 10, 0x1), ('eth1', 1024), ('eth0', 512))
        result, = self.run_steps()
        self.assertEqual([result['line'], result['exit']['interface'], result['exit']['device']], ['wan', 'wan6', 'eth0'])
        refused = {'/proc/net/ipv6_route': route6(*NO_IPV6) + route6('eth0', 512)}
        modem = {'/proc/net/route': 'Iface\neth2\t00000000\t0100000A\t0003\t0\t0\t1\t00000000\t0\t0\t0\n'}
        self.assertEqual([step['line'] for step in self.run_steps({}, {'files': refused}, {'files': modem})], ['wan', 'off', 'usb'])

    def test_one_bus_connection_is_enough(self):
        self.run_steps(*[{}] * 20, *[{'interfaces': None}] * 20, *[{'modes': None}] * 20, {})
        self.assertLessEqual(self.opened, 1)
        self.assertLessEqual({int(timeout) for timeout in self.timeouts}, {2, 3})

    def test_nothing_is_made_up_while_netifd_is_away(self):
        self.assertEqual(self.run_steps({'interfaces': None}), [{}])

    def test_failed_lookup_is_repeated(self):
        results = self.run_steps({'modes': None}, {}, {'modes': None})
        self.assertEqual([result['wan']['max'] for result in results], [None, 2500, 2500])

    def test_changing_connections_do_not_slow_it_down(self):
        self.wired(PC)
        # 2000 entries, 400 of them new every time
        line = flow('192.168.10.10', SERVER, 1, 1, sport='PORT')
        source = DRIVER.replace('global.clock =', 'const real = clock;\nglobal.clock =').replace("	return api['tr3600.home'][step.method ?? 'status'].call();", f"""
	let table = '';
	for (let i = 0; i < 2000; i++)
		table += replace('{line[:-1]}\\n', 'PORT', 1024 + step.n * 400 + i);
	writefile('{self.root}/proc/net/nf_conntrack', table);
	const a = real(true); api['tr3600.home'].status.call(); const b = real(true);
	return (b[0] - a[0]) * 1000000 + (b[1] - a[1]) / 1000;""")
        spent = self.run_steps(*({'clock': 100000 + n * 100000, 'n': n} for n in range(240)), driver=source)
        first, last = (sorted(part)[len(part) // 2] for part in (spent[5:35], spent[-30:]))
        self.assertLess(last, 3 * first, spent)

    def test_load_and_cores(self):
        system = self.run_steps()[0]['system']
        self.assertEqual([system['load'], system['cores']], [[0.42, 1.05, 12.3], 2])
        self.write('proc/loadavg', 'garbage')
        self.assertIsNone(self.run_steps()[0]['system']['load'])

    def test_connections_count_like_the_connection_page(self):
        # They do not depend on byte accounting, which the wired speeds need.
        results = self.run_steps({}, {'clock': 103000, 'files': {'/proc/net/nf_conntrack': CONNTRACK}},
                                 {'clock': 106000, 'files': {'/proc/sys/net/netfilter/nf_conntrack_acct': '0\n'}})
        expected = {'tcp': 2, 'udp': 2, 'other': 2}
        self.assertEqual([result['connections'] for result in results], [{'tcp': 0, 'udp': 0, 'other': 0}, expected, expected])

    def test_connections_unknown_without_the_table(self):
        (self.root / 'proc/net/nf_conntrack').unlink()
        self.assertIsNone(self.run_steps()[0]['connections'])

    def test_slow_data_is_read_again_in_time(self):
        self.wired(PC)
        changed = {'/etc/hosts': '192.168.10.10 renamed\n'}
        results = self.run_steps({}, {'clock': 110000, 'files': changed}, {'clock': 115000})
        self.assertEqual([result['devices'][0]['name'] for result in results], [None, None, 'renamed'])

    def test_history_formats(self):
        old, new = [90, 1, 2, 3, 4, 5, 6, 7, 8], [95, 1, 2, None, 4, 5, 6, 7, 8, 42, 40, 39, 9, 8, None]
        self.assertEqual(self.run_steps({'method': 'history'}), [{'now': 100, 'points': []}])
        cases = ((json.dumps([old]), [old]), (json.dumps([old, [1, 2], 'x', None, {}, ['a'] * 9]), [old]), (json.dumps([old, new]), [old, new]),
                 (json.dumps([old])[:-4], []), ('', []), ('{"a":1}', []), ('7', []))
        results = self.run_steps(*({'method': 'history', 'files': {'/var/run/tr3600-home.json': content}} for content, points in cases))
        self.assertEqual([result['points'] for result in results], [points for content, points in cases])


@unittest.skipUnless(shutil.which(UCODE[0]), 'ucode interpreter not found')
class Recorder(unittest.TestCase):
    INTERFACES = [{'interface': name, 'up': True, 'device': port, 'l3_device': device} for name, port, device in (
        ('lan', 'br-lan', 'br-lan'), ('wan', 'eth0', 'eth0'), ('usbwan', 'eth2', 'eth2'))]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()

    def record(self, steps, before=None, full=False):
        # A new folder each time, as above.
        root = Path(tempfile.mkdtemp(dir=self.folder))
        for path in ('var/run', 'proc/net', 'sys/class/net/eth0/statistics', 'sys/class/net/eth2/statistics'):
            (root / path).mkdir(parents=True)
        source = RECORDER.replace("import { init, run, timer } from 'uloop';\n", '''let tick;
const init = () => null, run = () => LOOP(tick), timer = (ms, callback) => { tick = callback; return { set: ms => null }; };
''')
        (root / 'recorder.uc').write_text(under(root, source), encoding='utf-8')
        (root / 'net.uc').write_text(under(root, SHARED), encoding='utf-8')
        (root / 'run.uc').write_text(RECORDER_DRIVER % ((root,) * 5))
        (root / 'steps.json').write_text(json.dumps(steps))
        if before is not None:
            (root / 'var/run/tr3600-home.json').write_text(before)
        if full:
            (root / 'var/run/tr3600-home.json.new').symlink_to('/dev/full')
        done = subprocess.run([*UCODE, str(root / 'run.uc')], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        result = json.loads(done.stdout)
        self.calls, self.opened, self.saved = result['calls'], result['opened'], result['saved']
        return [json.loads(content) if content and content != before else None for content in result['saved']]

    # Ten seconds each on a line moving 1000 bytes/s down and 100 up, from the given counter on
    def samples(self, count, line='wan', start=0, first=10000, interfaces=INTERFACES):
        device = {'wan': 'eth0', 'usb': 'eth2', 'off': None}[line]
        route = f'{device}\t00000000\t0100000A\t0003\t0\t0\t100\t00000000\t0\t0\t0\n' if device else ''
        steps = []
        for n in range(count):
            files = {'/proc/net/route': 'Iface\tDestination\n' + route} if not n else {}
            if device:
                files |= {f'/sys/class/net/{device}/statistics/{name}_bytes': f'{start + n * step}\n' for name, step in (('rx', 10000), ('tx', 1000))}
            steps.append({'after': 10000 if n else first, 'files': files, 'interfaces': interfaces})
        return steps

    def test_one_point_every_five_minutes(self):
        saved = self.record(self.samples(61, first=50000))
        self.assertIsNone(saved[5])
        unknown = [None] * 6
        self.assertEqual(saved[6], [[110, 1000, 100, 3, 60, 0, 0, 0, 0, *unknown]])
        self.assertEqual(saved[-1], [[350, 1000, 100, 3, 300, 0, 0, 0, 0, *unknown], [650, 1000, 100, 3, 300, 0, 0, 0, 0, *unknown]])

    def test_other_daemons_are_left_alone(self):
        self.record(self.samples(360))
        self.assertEqual(self.calls, {'network.interface': 12, 'tr3600.home': 12})

    def test_only_24_hours_are_kept(self):
        points = self.record(self.samples(8641 + 300))[-1]
        self.assertEqual([len(points), points[-1][0] - points[0][0]], [288, 287 * 300])

    def test_load_is_averaged_over_every_sample(self):
        steps = self.samples(31)
        for n, step in enumerate(steps):
            step['files']['/proc/loadavg'] = f'{0.1 if n % 2 else 0.3} 0.05 2.00 1/99 4242\n'
        # sample 0 to 30: one more at 0.3
        self.assertEqual(self.record(steps)[-1][0][9:12], [20, 5, 200])

    def test_connections_are_counted_once_a_minute(self):
        steps = self.samples(31)
        for n, step in enumerate(steps):
            # Only every sixth reading may be seen.
            step['files']['/proc/net/nf_conntrack'] = CONNTRACK if n % 6 == 0 else CONNTRACK * 50
        self.assertEqual(self.record(steps)[-1][0][12:], [2, 2, 2])
        steps[12]['files']['/proc/net/nf_conntrack'] = None
        for step in steps[13:]:
            del step['files']['/proc/net/nf_conntrack']
        self.assertEqual(self.record(steps)[-1][0][12:], [2, 2, 2])

    def test_short_takeover_is_not_averaged_away(self):
        steps = self.samples(10) + self.samples(2, 'off') + self.samples(3, 'usb', 70000) + self.samples(16, start=900000)
        saved = self.record(steps)
        self.assertEqual(saved[10][0][4:9], [100, 0, 0, 0, 1])
        self.assertEqual(saved[-1][0][4:9], [250, 30, 20, 1, 1])
        # 9 + 2 + 15 of the 30 intervals have a usable counter
        self.assertEqual(saved[-1][0][1:3], [26 * 10000 // 300, 26 * 1000 // 300])

    def test_devices_are_unknown_while_rpcd_is_away(self):
        steps = self.samples(7)
        steps[6]['interfaces'] = None
        self.assertIsNone(self.record(steps)[-1][0][3])

    def test_failover_state_is_used(self):
        steps = self.samples(8)
        steps[3]['files']['/var/run/tr3600-failover'] = 'offline\n'
        steps[6]['files']['/var/run/tr3600-failover'] = 'wan\n'
        self.assertEqual(self.record(steps)[-1][0][4:9], [30, 0, 30, 0, 1])

    def test_counter_reset_makes_no_spike(self):
        steps = self.samples(10, start=10**12) + self.samples(10) + self.samples(11, start=10**13)
        steps[20]['files'] = {path: content if 'bytes' not in path else '5\n' for path, content in steps[20]['files'].items()}
        for step in steps[21:]:
            step['files'] = {}
        self.assertEqual(self.record(steps)[-1][0][1:3], [18 * 10000 // 300, 18 * 1000 // 300])

    def test_pppoe_is_counted_on_the_port_below(self):
        interfaces = [{'interface': 'WAN6', 'up': True, 'device': 'pppoe-wan', 'l3_device': 'pppoe-wan'},
                      {'interface': 'wan', 'up': True, 'device': 'eth0', 'l3_device': 'pppoe-wan'},
                      {'interface': 'wan_6', 'up': True, 'dynamic': True, 'device': 'pppoe-wan', 'l3_device': 'pppoe-wan'},
                      {'interface': 'wan6', 'up': True, 'device': 'pppoe-wan', 'l3_device': 'pppoe-wan'}]
        steps = self.samples(31, interfaces=interfaces)
        steps[0]['files']['/proc/net/route'] = steps[0]['files']['/proc/net/route'].replace('eth0', 'pppoe-wan')
        self.assertEqual(self.record(steps)[-1][0][1:3], [1000, 100])

    def test_missing_answers(self):
        # netifd restarts while the line has to be looked up
        steps = self.samples(31)
        steps[0]['interfaces'] = steps[1]['interfaces'] = None
        self.assertEqual(self.record(steps)[-1][0][:5], [270, 1000, 100, 3, 240])
        # A long silence is left out instead of being guessed.
        steps = self.samples(7) + [{**step, 'after': 600000 if not n else 10000} for n, step in enumerate(self.samples(25, start=10**9))]
        self.assertEqual(self.record(steps)[-1][0][:5], [910, 1000, 100, 3, 300])

    def test_failed_questions_leave_no_connection_open(self):
        steps = self.samples(40)
        for step in steps[:30]:
            step['interfaces'] = None
        self.record(steps)
        self.assertLessEqual(self.opened, 1)

    def test_full_memory_does_not_cost_the_history(self):
        before = '[[10,1,1,1,300,0,0,0,0]]'
        self.record(self.samples(13, first=50000), before, full=True)
        # The first attempt fails, the one a minute later does not.
        self.assertEqual(self.saved[11], before)
        self.assertEqual(len(json.loads(self.saved[12])), 2)

    def test_line_without_ipv4(self):
        steps = self.samples(31)
        steps[0]['files']['/proc/net/route'] = 'Iface\tDestination\n'
        steps[0]['files']['/proc/net/ipv6_route'] = route6('lo', 0xffffffff, 0x200200) + route6('eth0', 512)
        self.assertEqual(self.record(steps)[-1][0][1:9], [1000, 100, 3, 300, 0, 0, 0, 0])

    def test_waiting_for_the_first_connection_is_no_outage(self):
        saved = self.record(self.samples(3, 'off') + self.samples(7))
        self.assertEqual(saved[-1][0][4:9], [30, 0, 0, 0, 0])
        # Nor does it hide a router that stays offline.
        self.assertEqual(self.record(self.samples(13, 'off'))[-1][0][4:9], [0, 0, 120, 0, 0])

    def test_history_survives_a_restart_of_the_service(self):
        saved = self.record(self.samples(31, first=90000000), '[[10,1,1,1,300,0,0,0,0],[89999,5,5,5,300,0,0,0,0]]')
        self.assertEqual([(entry[0], len(entry)) for entry in saved[-1]], [(89999, 9), (90300, 15)])
        self.assertEqual(len(self.record(self.samples(31), '[[10,')[-1]), 1)


@unittest.skipUnless(shutil.which('node'), 'node not found')
class Chart(unittest.TestCase):
    """The part of the chart that decides what is drawn, taken out of the page."""

    def merge(self, points, cell, offset=0):
        page = (FILES / 'www/luci-static/resources/view/tr3600-home.js').read_text(encoding='utf-8')
        source = page[page.index('const CELLS'):page.index('async function refreshHistory')]
        code = f"{source}; console.log(JSON.stringify(merge({json.dumps(points)}, {cell}, {offset}, ['down', 'tcp'])))"
        return json.loads(subprocess.run(['node', '-e', code], capture_output=True, text=True, check=True).stdout)

    @staticmethod
    def points(values, start=0, length=300):
        return [{'from': start + n * length, 't': start + (n + 1) * length, 'down': down, 'tcp': tcp}
                for n, (down, tcp) in enumerate(values)]

    def test_mean_keeps_the_total_and_the_highest_value(self):
        raw = self.points([(n * 37 % 91, 5) for n in range(48)], start=120)
        cells = self.merge(raw, 1800)
        self.assertAlmostEqual(sum(c['down'] * (c['t'] - c['from']) for c in cells), sum(p['down'] * 300 for p in raw), 3)
        self.assertEqual(max(c['top']['down'] for c in cells), max(p['down'] for p in raw))
        self.assertEqual({c['tcp'] for c in cells}, {5})

    def test_points_are_weighted_by_their_time(self):
        raw = [{'from': 0, 't': 300, 'down': 10, 'tcp': 1}, {'from': 300, 't': 600, 'down': 20, 'tcp': 1}, {'from': 600, 't': 900, 'down': 90, 'tcp': 1}]
        self.assertEqual([c['down'] for c in self.merge(raw, 750)], [(3000 + 6000 + 13500) / 750, 90])

    def test_unfinished_cell_and_fixed_grid(self):
        values = [(n + 1, 1) for n in range(8)]
        before, after = self.merge(self.points(values[:7]), 1800, 600), self.merge(self.points(values), 1800, 600)
        self.assertEqual([(c['from'], c['t']) for c in after], [(0, 1200), (1200, 2400)])
        self.assertEqual(before[0], after[0])
        self.assertEqual([before[1]['t'], before[1]['down']], [2100, 6])

    def test_gaps_and_unknown_values(self):
        raw = self.points([(4, None)] * 3) + self.points([(8, None), (8, 2)], start=5400)
        cells = self.merge(raw, 1800)
        # the second and third cell have no data at all, the first is only half covered
        self.assertEqual([(c['n'], c['t'] - c['from'], c['down'], c['tcp']) for c in cells], [(0, 900, 4, None), (3, 600, 8, 2)])

    def test_cells_follow_the_width(self):
        page = (FILES / 'www/luci-static/resources/view/tr3600-home.js').read_text(encoding='utf-8')
        source = page[page.index('const CELLS'):page.index('// Means weighted by time')]
        code = source + "; console.log(JSON.stringify([1500, 988, 674, 294, 264, 60].map(w => pickCell('day', w, 864e5) / 6e4).concat([988, 294].map(w => pickCell('live', w, 18e4) / 1e3))))"
        self.assertEqual(json.loads(subprocess.run(['node', '-e', code], capture_output=True, text=True, check=True).stdout), [0, 0, 15, 30, 30, 60, 0, 4])


@unittest.skipUnless(shutil.which('node'), 'node not found')
class Ipv6(unittest.TestCase):
    """The IPv6 row shows the addresses themselves."""

    def lines(self, exit):
        page = (FILES / 'www/luci-static/resources/view/tr3600-home.js').read_text(encoding='utf-8')
        source = page[page.index('function ipv6Lines'):page.index('function updateCards')]
        code = f'{source}; console.log(JSON.stringify(ipv6Lines({json.dumps(exit)})))'
        return json.loads(subprocess.run(['node', '-e', code], capture_output=True, text=True, check=True).stdout)

    def test_addresses_are_shown_global_first_and_once(self):
        exit = {'ipv6': ['fd00::5', '2001:db8::5', '2001:db8::5'], 'ipv6_prefix': ['2001:db8:1::/60']}
        self.assertEqual(self.lines(exit), {'lines': ['2001:db8::5', 'fd00::5'], 'prefix': False})

    def test_prefix_when_the_line_has_no_address(self):
        self.assertEqual(self.lines({'ipv6': [], 'ipv6_prefix': ['2001:db8:1::/60']}), {'lines': ['2001:db8:1::/60'], 'prefix': True})

    def test_nothing_without_a_line(self):
        self.assertEqual(self.lines(None), {'lines': [], 'prefix': True})


@unittest.skipUnless(shutil.which('node'), 'node not found')
class Page(unittest.TestCase):
    """Speeds and the watch over the connection, taken out of the page."""

    def run_page(self, code):
        page = (FILES / 'www/luci-static/resources/view/tr3600-home.js').read_text(encoding='utf-8')
        source = page[page.index('/* ---- clock'):page.index('/* ---- topology')]
        stubs = ('let time = 0, updates = 0; const performance = { now: () => time }, document = { hidden: false }, ui = {}, text = () => 0,'
                 'duration = () => 0, update = () => updates++; let status = { system: { uptime: 1 } }, received = 0, resumed = 0, failed = false, paused = false;')
        done = subprocess.run(['node', '-e', f'{stubs}{source}; clock = 0; {code}'], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_each_router_is_called_by_its_own_name(self):
        page = (FILES / 'www/luci-static/resources/view/tr3600-home.js').read_text(encoding='utf-8')
        self.assertIn('<b data-k="router_name"></b>', page)
        lines = ''.join(re.findall(r'^\ttext\(ui\.(?:title|router_name), .+$', page, re.M))
        models = ['Cudy TR3600 v1', 'Cudy TR3000 256MB v1', None]
        code = f"""const ui = {{ title: 'title', router_name: 'router_name' }}; let shown; const text = (key, value) => shown.push(value);
            console.log(JSON.stringify({json.dumps(models)}.map(model => {{ const system = {{ model }}; shown = []; {lines}; return shown; }})));"""
        result = subprocess.run(['node', '-e', code], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), [['Cudy TR3600', 'TR3600'], ['Cudy TR3000 256MB', 'TR3000'], ['路由器', '路由器']])

    def test_each_device_shows_its_address(self):
        page = (FILES / 'www/luci-static/resources/view/tr3600-home.js').read_text(encoding='utf-8')
        source = page[page.index('function fillRow('):page.index('function updateGroup(')]
        devices = [{'name': 'phone', 'ips': ['192.168.10.30', 'fd00::30'], 'mac': PHONE, 'rate': 2882.4, 'signal': -48},
                   {'name': 'pc', 'ips': ['192.168.10.10'], 'mac': PC}, {'name': None, 'ips': ['192.168.10.20'], 'mac': NAS, 'rate': 100}, {'name': 'new', 'ips': [], 'mac': GONE},
                   {'name': 'nas', 'ips': ['192.168.10.40'], 'mac': NAS, 'via': GONE, 'link': 'wired'}]
        code = f"""const text = (key, value) => {{ if (key == '.detail') shown = value; }}, html = () => 0, bps = () => 0, PLACES = {{ wired: '网口' }}; let shown; {source}
            console.log(JSON.stringify({json.dumps(devices)}.map(device => {{ const item = {{ querySelector: key => key }}; fillRow(item, device); return [shown, item.title]; }})));"""
        shown = json.loads(subprocess.run(['node', '-e', code], capture_output=True, text=True, check=True).stdout)
        self.assertEqual([detail for detail, _ in shown], ['192.168.10.30', '192.168.10.10', NAS, GONE, '192.168.10.40 · 网口'])
        self.assertEqual(shown[0][1], f'phone\n192.168.10.30\nfd00::30\n{PHONE}\n信号 -48 dBm\n连接速率 2882 Mbps')

    def test_rare_samples_still_give_a_speed(self):
        # With a huge table the router reads it less often.
        speeds = self.run_page('''const seen = [];
            for (const t of [0, 0, 30, 30, 60, 90]) { const old = meters; meters = new Map(); seen.push(meter(old, 'a', { t: t * 1000, down: t * 50, up: t }, 9000)); }
            console.log(JSON.stringify(seen));''')
        self.assertEqual(speeds, [None, None] + [{'down': 50, 'up': 1}] * 4)

    def test_silence_counts_from_the_moment_updates_resume(self):
        self.assertEqual(self.run_page('''const seen = [];
            time = 11000; tick(); seen.push(failed); failed = false;
            paused = true; time = 60000; tick(); seen.push(failed);
            paused = false; resumed = time; time = 69000; tick(); seen.push(failed);
            time = 71000; tick(); seen.push(failed);
            console.log(JSON.stringify(seen));'''), [True, False, False, True])


@unittest.skipUnless(ROUTER, 'set ROUTER to a disposable router')
class Leaks(unittest.TestCase):
    """Thousands of calls through the real ubusd, rpcd and netifd."""

    LOOP = '''
import { glob, readfile } from 'fs';
import { connect } from 'ubus';
const bus = connect(), pid = int(readfile('/tmp/rpcd.pid')), reads = %d;
const size = () => [ length(glob(`/proc/${pid}/fd/*`)), int(match(readfile(`/proc/${pid}/status`), /VmRSS:[ \\t]*([0-9]+)/)[1]) ];
const round = () => {
	let good = 0;
	for (let i = 0; i < reads; i++) {
		good += !!bus.call('tr3600.home', 'status')?.system;
		bus.call('tr3600.home', 'history');
	}
	return { good, size: size() };
};
print([ round(), round(), round() ]);
'''
    READS = 2000

    @classmethod
    def shell(cls, script, data=None):
        done = subprocess.run([*ROUTER, 'sh', '-c', script], input=data, capture_output=True)
        if done.returncode:
            raise AssertionError((done.stdout + done.stderr).decode())
        return done.stdout.decode()

    @classmethod
    def setUpClass(cls):
        pack = subprocess.run(['tar', 'cf', '-', '-C', str(FILES), 'usr', 'www', 'etc'], env={**os.environ, 'COPYFILE_DISABLE': '1'},
                              capture_output=True, check=True).stdout
        cls.shell('tar xf - -C / 2>/dev/null; chmod 0755 /usr/libexec/tr3600-home-history /etc/init.d/tr3600-home', pack)

    def setUp(self):
        self.shell('/etc/init.d/rpcd restart; until ubus list tr3600.home; do sleep 1; done; pidof rpcd > /tmp/rpcd.pid')

    def rounds(self):
        rounds = json.loads(self.shell('cat > /tmp/loop.uc; ucode /tmp/loop.uc; rm /tmp/loop.uc', (self.LOOP % self.READS).encode()))
        print('', *(f"good {item['good']}, fds {item['size'][0]}, RSS {item['size'][1]} kB" for item in rounds), sep='\n  ')
        # The first round fills caches and the heap.
        _, before, after = (item['size'] for item in rounds)
        self.assertEqual(after[0], before[0])
        self.assertLess(after[0], 40)
        self.assertLess(after[1] - before[1], 512)
        return [item['good'] for item in rounds]

    def login(self):
        return self.shell("ubus call session create '{\"timeout\":5}' | grep -c ubus_rpc_session").strip()

    def test_status(self):
        self.assertEqual(self.rounds(), [self.READS] * 3)
        self.assertEqual(self.login(), '1')

    def test_status_without_netifd(self):
        self.addCleanup(self.shell, '/etc/init.d/network start; until ubus list network.interface; do sleep 1; done')
        self.shell("ubus call service delete '{\"name\":\"network\"}'; while ubus list network.interface; do sleep 1; done")
        self.assertEqual(self.rounds(), [0] * 3)
        self.assertEqual(self.login(), '1')

    def test_netifd_that_hangs_holds_rpcd_up_only_briefly(self):
        self.addCleanup(self.shell, 'kill -CONT $(pidof netifd)')
        self.shell('kill -STOP $(pidof netifd)')
        started = time.monotonic()
        for _ in range(3):
            self.shell('ubus -t 60 call tr3600.home status')
        self.assertLess(time.monotonic() - started, 6)

    def test_questions_of_the_recorder(self):
        result = self.shell(f'''cat > /tmp/ask.uc <<'E'
import {{ glob, readfile }} from 'fs';
import {{ ask }} from 'tr3600.net';
const size = () => [ length(glob('/proc/self/fd/*')), int(match(readfile('/proc/self/status'), /VmRSS:[ \t]*([0-9]+)/)[1]) ];
const round = object => {{ for (let i = 0; i < {self.READS}; i++) ask(object, 'dump'); return size(); }};
print([ round('network.interface'), round('no.such.object'), round('network.interface'), round('no.such.object') ]);
E
ucode /tmp/ask.uc; rm /tmp/ask.uc''')
        print('', result)
        first, *_, last = json.loads(result)
        self.assertLessEqual(last[0], first[0])
        self.assertLess(last[1] - first[1], 512)


class Integration(unittest.TestCase):
    def test_home_is_the_first_menu_entry_and_read_only(self):
        menu = json.loads((FILES / 'usr/share/luci/menu.d/luci-app-tr3600-home.json').read_text(encoding='utf-8'))
        self.assertEqual((menu['admin/home']['title'], menu['admin/home']['order']), ('首页', 1))
        acl = json.loads((FILES / 'usr/share/rpcd/acl.d/luci-app-tr3600-home.json').read_text())['luci-app-tr3600-home']
        self.assertEqual(acl['read'], {'ubus': {'tr3600.home': ['status', 'history']}})
        self.assertNotIn('write', acl)

    def test_home_is_in_every_image(self):
        base = (ROOT / 'config.seed').read_text(encoding='utf-8').split('# >>> optional features')[0]
        self.assertIn('CONFIG_PACKAGE_luci-app-tr3600-home=y\n', base)

    def test_changed_pages_get_a_new_address(self):
        # v3 had the addresses of v2, so browsers went on showing the pages of v2
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder)
            for name in ('package', 'patches', 'files', 'scripts', 'sources.json', 'features.json', 'boards.json', 'config.seed'):
                source = ROOT / name
                (shutil.copytree if source.is_dir() else shutil.copyfile)(source, copy / name)
            script = 'import prepare; print(prepare.page_version())'
            version = lambda: subprocess.run([sys.executable, '-B', '-c', script], cwd=copy / 'scripts', check=True, capture_output=True, text=True).stdout
            before = version()
            self.assertRegex(before, '^[0-9a-f]{16}\n$')
            self.assertEqual(version(), before)
            page = copy / 'package/luci-app-tr3600-home/files/www/luci-static/resources/view/tr3600-home.js'
            page.write_text(page.read_text(encoding='utf-8') + '//', encoding='utf-8')
            self.assertNotEqual(version(), before)

    def test_quickstart_home_is_replaced(self):
        patch = (ROOT / 'patches/nas_luci/quickstart-home.patch').read_text()
        self.assertIn('+    entry({"admin", "quickstart"}, call("redirect_home")).leaf = true', patch)
        self.assertIn('deleted file mode 100644', patch)
        self.assertRegex((ROOT / 'scripts/prepare.py').read_text(), r"for name in \(.*'nas_luci'.*\):\n\s+for patch in")


if __name__ == '__main__':
    unittest.main()
