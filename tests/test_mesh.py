"""Run the mesh scripts on a fake router: its commands and paths are below a temporary folder.

The scan program needs the ucode interpreter; set UCODE to a command if it is not in PATH.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / 'package/luci-app-tr3600-mesh/files'
sys.path.insert(0, str(ROOT / 'scripts'))
from select_features import FEATURES, render, selected

UCODE = shlex.split(os.environ.get('UCODE', 'ucode'))
SEED = (ROOT / 'config.seed').read_text(encoding='utf-8')

# The places the scripts use on a router. Longer names that start with one of them count too.
PLACES = re.compile(r'(?<![\w.])/(?:usr/lib(?:exec)?/tr3600-mesh|etc/(?:tr3600-mesh|shadow|dropbear|init\.d)|var/run/tr3600-mesh'
                    r'|sys/class/net|tmp/(?:sysinfo|dhcp\.leases))')

# Every fake first adds its name and arguments to the calls. One write per call keeps them apart.
FAKE_SHELL = '''#!/bin/sh
printf '%s\\037' "${0##*/}" "$@" "$(printf '\\036')" >> "$MESH_ROOT/calls"
'''
FAKE_PYTHON = r'''#!/usr/bin/env python3
import json, os, re, sys
ROOT = os.environ['MESH_ROOT']
with open(ROOT + '/calls', 'a') as calls:
    calls.write('\037'.join([os.path.basename(sys.argv[0]), *sys.argv[1:], '\036', '']))
'''
# Holds {"config.section": type, "config.section.option": text or list}, once as committed and once with later changes.
FAKE_UCI = FAKE_PYTHON + r'''
path, flags, args = ROOT + '/uci.json', set(), sys.argv[1:]
while args and args[0].startswith('-'):
    flags.add(args.pop(0))
store = json.load(open(path))
data = store['now']

def fail(text):
    if '-q' not in flags:
        print('uci: ' + text, file=sys.stderr)
    sys.exit(1)

def sections(config):
    return [key for key in data if key.count('.') == 1 and key.startswith(config + '.')]

def resolve(key):
    config, _, rest = key.partition('.')
    found = re.fullmatch(r'@(\w[\w-]*)\[(-?\d+)\](.*)', rest)
    if not found:
        return key
    try:
        return [name for name in sections(config) if data[name] == found[1]][int(found[2])] + found[3]
    except IndexError:
        fail('Entry not found')

def shown(key):
    config, name, *option = key.split('.', 2)
    if '-X' in flags or not name.startswith('cfg'):
        return key
    kind = data[config + '.' + name]
    place = [other for other in sections(config) if data[other] == kind].index(config + '.' + name)
    return '.'.join([config, f'@{kind}[{place}]', *option])

quoted = lambda text: "'" + text.replace("'", "'\\''") + "'"
command = args.pop(0)
name, equals, value = args[0].partition('=') if args else ('', '', '')
key = resolve(name)
if command == 'get':
    if key not in data:
        fail('Entry not found')
    print(' '.join(item if re.fullmatch(r'\S+', item) else quoted(item) for item in data[key]) if isinstance(data[key], list) else data[key])
elif command == 'show':
    found = [entry for entry in data if entry == key or entry.startswith(key + '.')]
    if not found:
        fail('Entry not found')
    for entry in found:
        text = data[entry]
        print(shown(entry) + '=' + (text if entry.count('.') == 1 else ' '.join(map(quoted, [text] if isinstance(text, str) else text))))
elif command in ('set', 'add_list'):
    if not equals or key.count('.') == 2 and key.rpartition('.')[0] not in data:
        fail('Invalid argument')
    if command == 'add_list':
        old = data.get(key, [])
        data[key] = ([old] if isinstance(old, str) else old) + [value]
    elif value:
        data[key] = value
    else:
        data.pop(key, None)
elif command == 'delete':
    if key not in data:
        fail('Entry not found')
    for entry in [entry for entry in data if entry == key or entry.startswith(key + '.')]:
        del data[entry]
elif command == 'commit':
    kept = {entry: old for entry, old in store['saved'].items() if name and not entry.startswith(name + '.')}
    store['saved'] = {**kept, **{entry: new for entry, new in data.items() if not name or entry.startswith(name + '.')}}
else:
    sys.exit('the fake uci has no ' + command)
if command not in ('get', 'show'):
    with open(path + '.new', 'w') as output:
        json.dump(store, output)
    os.replace(path + '.new', path)
'''
# Answers are kept by "<object> <method>", or by "list <object>" and the like for other commands.
FAKE_UBUS = FAKE_PYTHON + r'''
args = sys.argv[1:]
while args and args[0].startswith('-'):
    args = args[2 if args[0] in ('-t', '-s') else 1:]
if args and args[0] == 'call':
    args = args[1:3]
answers = json.load(open(ROOT + '/ubus.json'))
key = ' '.join(args)
if key not in answers:
    print('Command failed: Not found', file=sys.stderr)
    sys.exit(4)
answer = answers[key]
if answer is not None:
    print(answer if isinstance(answer, str) else json.dumps(answer))
'''
# The part of jsonfilter the scripts need: names, places, * and comparisons such as [@.section="x"].
FAKE_JSONFILTER = FAKE_PYTHON + r'''
flags, expressions, text, limit, args = set(), [], None, None, sys.argv[1:]
while args:
    flag = args.pop(0)
    if flag == '-e':
        expressions.append(args.pop(0))
    elif flag == '-s':
        text = args.pop(0)
    elif flag == '-i':
        text = open(args.pop(0), encoding='utf-8').read()
    elif flag == '-l':
        limit = int(args.pop(0))
    elif flag in ('-q', '-a'):
        flags.add(flag)
    else:
        sys.exit('the fake jsonfilter has no ' + flag)

def read(text):
    values, place = [], 0
    while text[place:].strip():
        place += len(text[place:]) - len(text[place:].lstrip())
        value, place = json.JSONDecoder().raw_decode(text, place)
        values.append(value)
        if '-a' not in flags:
            return value
    if not values:
        raise ValueError
    return values

inside = lambda value: list(value.values()) if isinstance(value, dict) else value if isinstance(value, list) else []

def step(values, rest):
    """Follow a path from each of these values."""
    while rest:
        if found := re.match(r'\.(\w+)|\[\s*(?:"([^"]*)"|\'([^\']*)\')\s*\]', rest):
            name = next(group for group in found.groups() if group is not None)
            values = [value[name] for value in values if isinstance(value, dict) and name in value]
        elif found := re.match(r'\.\*|\[\s*\*\s*\]', rest):
            values = [item for value in values for item in inside(value)]
        elif found := re.match(r'\[\s*(-?\d+)\s*\]', rest):
            place = int(found[1])
            values = [value[place] for value in values if isinstance(value, list) and -len(value) <= place < len(value)]
        elif found := re.match(r'\[\s*@((?:\.\w+)+)\s*(!?=)\s*("[^"]*"|\'[^\']*\'|-?\d+|true|false)\s*\]', rest):
            wanted = found[3][1:-1] if found[3][0] in '"\'' else json.loads(found[3])
            values = [item for value in values for item in inside(value)
                      if (other := step([item], found[1])) and (other == [wanted]) == (found[2] == '=')]
        else:
            sys.exit('the fake jsonfilter does not know ' + rest)
        rest = rest[found.end():]
    return [value for value in values if value is not None]

def nested(value):
    if isinstance(value, dict):
        return '{ ' + ', '.join(f'{nested(key)}: {nested(item)}' for key, item in value.items()) + ' }' if value else '{ }'
    if isinstance(value, list):
        return '[ ' + ', '.join(map(nested, value)) + ' ]' if value else '[ ]'
    return json.dumps(value, ensure_ascii=False).replace('/', '\\/')

def exported(value):
    if isinstance(value, (bool, int)):
        return str(int(value))
    if isinstance(value, float):
        return f'{value:f}'
    return "'" + (value if isinstance(value, str) else nested(value)).replace("'", "'\"'\"'") + "'"

try:
    data = read(sys.stdin.read() if text is None else text)
except ValueError:
    if '-q' not in flags:
        print('Failed to parse JSON data', file=sys.stderr)
    sys.exit(126)
missing = False
for expression in expressions:
    variable, path = re.fullmatch(r'(?:(\w+)=)?[$@](.*)', expression, re.S).groups()
    values = step([data], path)[:limit]
    missing |= not values
    if variable and values:
        print(f'export {variable}=' + '\\ '.join(map(exported, values)), end='; ')
    elif not variable:
        for value in values:
            print(value if isinstance(value, str) else nested(value))
sys.exit(missing)
'''


class MeshShell(unittest.TestCase):
    """A router with the package installed. Its settings, answers and commands are up to the test."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        for name in ('bin', 'etc/dropbear', 'etc/init.d', 'var/run', 'sys/class/net', 'tmp/sysinfo'):
            (self.root / name).mkdir(parents=True)
        for source in FILES.rglob('*'):
            if source.is_file() and source.name != '.DS_Store':
                self.write(source.relative_to(FILES), PLACES.sub(lambda place: f'{self.root}{place[0]}', source.read_text(encoding='utf-8')), 0o755)
        self.write('etc/shadow', 'root:::0:99999:7:::\n')
        self.write('calls', '')
        self.write('ubus.json', '{}')
        self.write('uci.json', '{"saved": {}, "now": {}}')
        for name, program in (('uci', FAKE_UCI), ('ubus', FAKE_UBUS), ('jsonfilter', FAKE_JSONFILTER)):
            self.write(f'bin/{name}', program, 0o755)
        for name in ('iw', 'dbclient', 'logger', 'wifi', 'reboot', 'firstboot'):
            self.tool(name)

    def write(self, path, text, mode=0o644):
        """Put a file on the router."""
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        path.chmod(mode)

    def tool(self, name, body=''):
        """Replace a command with these lines of shell; its calls are noted."""
        self.write(f'bin/{name}', FAKE_SHELL + body + '\n', 0o755)

    def configure(self, settings):
        """Add committed settings: {'wireless.radio0': 'wifi-device', 'wireless.radio0.band': '2g'}."""
        store = json.loads((self.root / 'uci.json').read_text(encoding='utf-8'))
        data = {**store['saved'], **settings}
        self.write('uci.json', json.dumps({'saved': data, 'now': data}))

    def settings(self, config=''):
        """The committed settings of one config, or all of them."""
        saved = json.loads((self.root / 'uci.json').read_text(encoding='utf-8'))['saved']
        return {key: value for key, value in saved.items() if key.startswith(config and config + '.')}

    def answer(self, answers):
        """Add answers of ubus: {'network.wireless status': {...}}. Text is printed as it is, None prints nothing."""
        old = json.loads((self.root / 'ubus.json').read_text(encoding='utf-8'))
        self.write('ubus.json', json.dumps({**old, **answers}))

    def calls(self, *start):
        """The calls so far that begin with these words, as lists."""
        lines = (self.root / 'calls').read_text(encoding='utf-8').split('\036\037')[:-1]
        return [call for call in (line.split('\037')[:-1] for line in lines) if call[:len(start)] == list(start)]

    def execute(self, *args, stdin=''):
        env = {**os.environ, 'PATH': f"{self.root}/bin:{os.environ['PATH']}", 'MESH_ROOT': str(self.root)}
        return subprocess.run(['sh', *map(str, args)], input=stdin, env=env, capture_output=True, encoding='utf-8', timeout=60)

    def run_mesh(self, command, *args, stdin=''):
        """Run /usr/libexec/tr3600-mesh."""
        return self.execute(self.root / 'usr/libexec/tr3600-mesh', command, *args, stdin=stdin)

    def run_common(self, code, *args, stdin=''):
        """Run a line of shell that uses the functions of common.sh."""
        return self.execute('-c', f'. "{self.root}/usr/lib/tr3600-mesh/common.sh"\n{code}', 'sh', *args, stdin=stdin)


class Package(MeshShell):
    def test_feature_is_optional_and_off_by_default(self):
        self.assertIs(FEATURES['mesh']['default'], False)
        self.assertIn('CONFIG_PACKAGE_luci-app-tr3600-mesh=y\n', render(SEED, {'mesh'}))
        self.assertNotIn('mesh', selected(SEED))

    def test_an_image_without_mesh_keeps_the_packages_of_the_base(self):
        # ustp is in every image of the base; as a package of this feature it would be taken out with it.
        self.assertNotIn('ustp', render(SEED, set()))
        self.assertIn('+ustp', (FILES.parent / 'Makefile').read_text(encoding='utf-8'))

    def test_unknown_command_fails(self):
        for command in ('nope', ''):
            result = self.run_mesh(command)
            self.assertEqual((result.returncode, result.stdout), (2, ''))
            self.assertIn('usage: ', result.stderr)

    def test_settings_survive_an_upgrade(self):
        self.assertIn('/etc/config/tr3600_mesh\n', (FILES.parent / 'Makefile').read_text(encoding='utf-8'))
        self.assertEqual((FILES / 'lib/upgrade/keep.d/luci-app-tr3600-mesh').read_text(), '/etc/tr3600-mesh/\n')


class Common(MeshShell):
    WIRELESS = {
        'wireless.radio0': 'wifi-device', 'wireless.radio0.band': '2g',
        'wireless.radio1': 'wifi-device', 'wireless.radio1.band': '5g',
        'wireless.mesh_pair': 'wifi-iface', 'wireless.mesh_pair.device': 'radio1', 'wireless.mesh_pair.mode': 'ap',
        'wireless.uplink': 'wifi-iface', 'wireless.uplink.device': 'radio1', 'wireless.uplink.mode': 'sta',
        'wireless.default_radio1': 'wifi-iface', 'wireless.default_radio1.device': 'radio1', 'wireless.default_radio1.mode': 'ap',
        'wireless.default_radio1.ssid': "wireless.x=wifi-iface\nit's; a = b",
        'wireless.guest': 'wifi-iface', 'wireless.guest.device': 'radio1', 'wireless.guest.mode': 'ap',
        'wireless.mesh_bh': 'wifi-iface', 'wireless.mesh_bh.device': 'radio1', 'wireless.mesh_bh.mode': 'ap',
    }

    def printed(self, code, *args):
        result = self.run_common(code, *args)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return result.stdout

    def test_ie_hex(self):
        self.assertEqual(self.printed('mesh_ie_hex "$1"', '1;fresh;tr3000').strip(), 'dd120254526d313b66726573683b747233303030')

    def test_payload_with_separators_is_rejected(self):
        longest = self.printed('mesh_ie_hex "$1"', 'x' * 200).strip()
        self.assertEqual((longest[:12], len(longest)), ('ddcc0254526d', 412))
        for payload in ('', 'x' * 201, '1;fresh\n', '1;\nfresh', '1;fresh\ttr3600', '1;路由'):
            with self.subTest(payload=payload):
                result = self.run_common('mesh_ie_hex "$1"', payload)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '')

    def test_scan_passes_the_routers_on(self):
        self.write('usr/libexec/tr3600-mesh-scan', '#!/bin/sh\nprintf "%s\\t-48\\t1;fresh;tr3600\\n" "$1"\n', 0o755)
        self.assertEqual(self.printed('mesh_scan "$1"', 'phy0.1-ap0'), 'phy0.1-ap0\t-48\t1;fresh;tr3600\n')

    def test_scan_failure_is_not_an_empty_result(self):
        self.write('usr/libexec/tr3600-mesh-scan', '#!/bin/sh\nexit 1\n', 0o755)
        self.assertNotEqual(self.run_common('mesh_scan phy0.1-ap0').returncode, 0)

    def test_fronthaul_and_radio_lookup(self):
        self.configure(self.WIRELESS)
        self.assertEqual([self.printed(f'mesh_radio {band}') for band in ('2g', '5g')], ['radio0\n', 'radio1\n'])
        self.assertEqual(self.printed('mesh_fronthaul 5g'), 'default_radio1\n')
        for code in ('mesh_fronthaul 2g', 'mesh_radio 6g', 'mesh_fronthaul 6g'):
            result = self.run_common(code)
            self.assertNotEqual(result.returncode, 0, code)
            self.assertEqual(result.stdout, '')

    def test_fronthaul_without_a_name_or_on_two_radios(self):
        self.configure({**{name: value for name, value in self.WIRELESS.items() if name.startswith('wireless.radio')},
                        'wireless.cfg033579': 'wifi-iface', 'wireless.cfg033579.device': ['radio0', 'radio1'], 'wireless.cfg033579.mode': 'ap'})
        self.assertEqual([self.printed(f'mesh_fronthaul {band}') for band in ('2g', '5g')], ['cfg033579\n'] * 2)

    def test_ifname(self):
        self.answer({'network.wireless status': {
            'radio0': {'up': True, 'interfaces': [{'section': 'default_radio0', 'ifname': 'phy0.0-ap0'}]},
            'radio1': {'up': True, 'interfaces': [{'section': 'default_radio1', 'ifname': 'phy0.1-ap0'}, {'section': 'mesh_bh'}]}}})
        self.assertEqual(self.printed('mesh_ifname default_radio1'), 'phy0.1-ap0\n')
        for section in ('mesh_bh', 'gone'):
            self.assertNotEqual(self.run_common(f'mesh_ifname {section}').returncode, 0)

    def test_model(self):
        for board, model in (('cudy,tr3000-256mb-v1', 'tr3000'), ('cudy,tr3600-v1', 'tr3600'), ('generic', 'tr3600')):
            self.write('tmp/sysinfo/board_name', board + '\n')
            self.assertEqual(self.printed('mesh_model'), model + '\n')

    def test_state(self):
        self.assertNotEqual(self.run_common('mesh_state').returncode, 0)
        self.configure({'tr3600_mesh.node': 'node', 'tr3600_mesh.node.state': 'fresh'})
        self.assertEqual(self.printed('mesh_state'), 'fresh\n')


# Answers of the kernel, one step per attempt to scan. Sleeping only leaves a note.
FAKE_NL80211 = r"""
const FAKE = json(`%s`);
let TRIED = 0, FAILED = null;
const sleep = ms => warn(`sleep ${ms}\n`);
const nl80211 = {
	const: { NLM_F_DUMP: 768, NL80211_CMD_GET_WIPHY: 1, NL80211_CMD_GET_INTERFACE: 5, NL80211_CMD_GET_SCAN: 32,
		NL80211_CMD_TRIGGER_SCAN: 33, NL80211_CMD_NEW_SCAN_RESULTS: 34, NL80211_CMD_SCAN_ABORTED: 35, NL80211_SCAN_FLAG_AP: 4 },
	error: () => { const last = FAILED; FAILED = null; return last; },
	waitfor: (commands, timeout) => {
		if (type(timeout) != 'int')
			die('the timeout must be an integer');
		const event = timeout ? shift(FAKE.events) : null;
		if (!event)
			FAILED = 'No event received';
		return event;
	},
	request: (command, flags, query) => {
		if (command == 5)
			return query.dev == 'phy0.1-ap0' ? { wiphy: 0 } : null;
		if (command == 1)
			return query.wiphy === 0 && flags == 768 && query.split_wiphy_dump ? { wiphy_bands: [ { freqs: [ { freq: 2412 } ] }, { freqs: [ null, { freq: 5180 }, { freq: 5745 } ] } ] } : null;
		if (command == 33) {
			if (sprintf('%%J', query) != '{ "dev": "phy0.1-ap0", "scan_flags": 4, "scan_ssids": [ "" ], "scan_frequencies": [ 5180, 5745 ] }')
				die(sprintf('unexpected scan %%J', query));
			FAILED = FAKE.triggers[TRIED++];
			return FAILED ? null : true;
		}
		FAILED = FAKE.problem;
		return FAILED ? null : FAKE.bss;
	}
};
"""


@unittest.skipUnless(shutil.which(UCODE[0]), 'ucode interpreter not found')
class Scan(MeshShell):
    BSSID = [':'.join(['02', '00', '00', '00', '00', f'{n:02x}']) for n in range(16)]
    DONE = {'cmd': 34, 'msg': {'dev': 'phy0.1-ap0'}}

    def bss(self, number, *elements, signal=-4850):
        return {'bss': {'bssid': self.BSSID[number], 'signal_mbm': signal, 'frequency': 5180, 'information_elements': [
            {'type': 0, 'data': 'Home; "x"'}, *({'type': kind, 'data': data} for kind, data in elements)]}}

    def scan(self, *bss, events=(DONE,), triggers=(None,), problem=None, dev='phy0.1-ap0'):
        source = (self.root / 'usr/libexec/tr3600-mesh-scan').read_text(encoding='utf-8')
        real = "import * as nl80211 from 'nl80211';\n"
        self.assertIn(real, source)
        # Backslashes and ${ mean something inside a template.
        fake = json.dumps({'bss': bss or None, 'events': events, 'triggers': triggers, 'problem': problem}).replace('\\', '\\\\')
        self.write('scan.uc', source.replace(real, FAKE_NL80211 % fake))
        return subprocess.run([*UCODE, str(self.root / 'scan.uc'), dev], capture_output=True, encoding='utf-8', timeout=60)

    def test_scan_finds_only_marked_routers(self):
        invite = f'1;invite;{self.BSSID[9]};0a1b2c3d;00'
        result = self.scan(
            self.bss(1), self.bss(2, (221, '\x02TSm1;fresh;tr3600')), self.bss(3, (221, '\x02TRn1;fresh;tr3600')),
            self.bss(4, (220, '\x02TRm1;fresh;tr3600')), self.bss(5, (221, '\x02TRm')), self.bss(6, (221, '\x02TR')),
            *(self.bss(7, (221, f'\x02TRm1;fresh{bad}tr3600')) for bad in ('\n', '\t', '\0', '\x7f', 'é')),
            self.bss(8, (221, '\x00Pr1'), (221, '\x02TRm1;fresh;tr3000'), (221, 'x')), self.bss(10, (221, '\x02TRm' + invite), signal=-7100))
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(result.stdout, f'{self.BSSID[8]}\t-48\t1;fresh;tr3000\n{self.BSSID[10]}\t-71\t{invite}\n')

    def test_nobody_around_is_not_an_error(self):
        result = self.scan()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))

    def test_a_busy_radio_is_asked_again(self):
        result = self.scan(triggers=['Object busy'] * 3 + [None])
        self.assertEqual((result.returncode, result.stderr), (0, 'sleep 2000\n' * 3))
        result = self.scan(triggers=['Object busy'] * 4)
        self.assertEqual((result.returncode, result.stderr.count('sleep 2000\n')), (1, 3))

    def test_a_scan_that_did_not_work_fails(self):
        other = {'cmd': 34, 'msg': {'dev': 'phy0.0-ap0'}}
        for case in ({'triggers': ['Not supported']}, {'events': []}, {'events': [other]}, {'dev': 'gone'},
                     {'events': [{**self.DONE, 'cmd': 35}]}, {'problem': 'Interrupted reply'}):
            with self.subTest(case=case):
                result = self.scan(self.bss(8, (221, '\x02TRm1;fresh;tr3000')), **case)
                self.assertEqual((result.returncode, result.stdout), (1, ''))
                self.assertRegex(result.stderr, '^tr3600-mesh-scan: .+\n$')
        self.assertEqual(self.scan(events=[other, self.DONE]).returncode, 0)


if __name__ == '__main__':
    unittest.main()
