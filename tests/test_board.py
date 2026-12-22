"""Run the real USB, fan and WED scripts against fake UCI and sysfs."""
import fcntl
import json
import os
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
import parallel
FAN = ROOT / 'package/luci-app-tr3600-fan/files'
WIFI_TEMP = ROOT / 'package/luci-app-tr3600-home/files/usr/libexec/tr3600-wifi-temp'
PATCH = (ROOT / 'patches/0001-mediatek-filogic-add-support-for-Cudy-TR3600-v1.patch').read_text()

STORE = r'''#!/usr/bin/env python3
import json, os, sys
path = os.environ['STORE']
data = json.load(open(path))
args = [a for a in sys.argv[1:] if a != '-q']
key = args[1] if len(args) > 1 else ''
if args[0] == 'get':
    if key not in data:
        sys.exit(1)
    print(data[key])
elif args[0] == 'set':
    name, value = key.split('=', 1)
    data[name] = value
    json.dump(data, open(path, 'w'))
elif args[0] == 'show':
    for name, value in data.items():
        print(name + '=' + (value if name.count('.') == 1 else "'" + value + "'"))
'''


THEME_UCI = '''#!/usr/bin/env python3
# Changes wait in store.new until they are committed.
import json, os, sys
path, args = os.environ['STORE'], [arg for arg in sys.argv[1:] if arg != '-q']
new = path + '.new'
pending = json.load(open(new)) if os.path.exists(new) else {}
data = {**json.load(open(path)), **pending}
name, _, value = args[1].partition('=')
if args[0] == 'get':
    if data.get(name) is None:
        sys.exit(1)
    print(data[name])
elif args[0] in ('set', 'delete'):
    pending[name] = value if args[0] == 'set' else None
elif args[0] == 'commit':
    data = {key: value for key, value in data.items() if value is not None or not key.startswith(name + '.')}
    json.dump({key: value for key, value in data.items() if value is not None}, open(path, 'w'))
    pending = {key: value for key, value in pending.items() if not key.startswith(name + '.')}
if args[0] != 'get':
    json.dump(pending, open(new, 'w'))
    if not pending:
        os.remove(new)
'''


class Theme(unittest.TestCase):
    THEME = ROOT / 'package/luci-theme-fuckme'
    FUCKME, ARGON, BOOTSTRAP = '/luci-static/fuckme', '/luci-static/argon', '/luci-static/bootstrap'

    def firmware(self, root, *themes):
        """Flash a firmware with these themes, keeping the store and the files."""
        shutil.rmtree(root / 'pages', ignore_errors=True)
        for theme in themes:
            (root / 'pages' / theme).mkdir(parents=True)
            (root / 'pages' / theme / 'header.ut').touch()
        for folder in ('www/luci-static/fuckme', 'config'):
            (root / folder).mkdir(parents=True, exist_ok=True)
        (root / 'uci').write_text(THEME_UCI)
        (root / 'uci').chmod(0o755)

    def start(self, root, changes=(), fails=False, **env):
        store = root / 'store'
        data = {**(json.loads(store.read_text()) if store.exists() else {}), **dict(changes)}
        store.write_text(json.dumps(data))
        script = (self.THEME / 'root/etc/uci-defaults/30_luci-theme-fuckme').read_text()
        for place, target in (('/usr/share/ucode/luci/template/themes', 'pages'), ('/www/', 'www/'), ('/etc/config/', 'config/')):
            self.assertIn(place, script)
            script = script.replace(place, f'{root}/{target}')
        result = subprocess.run(['sh', '-c', script], env={
            **os.environ, 'PATH': f"{root}:{os.environ['PATH']}", 'STORE': str(store), **env})
        self.assertEqual(result.returncode, int(fails))
        self.assertFalse((root / 'store.new').exists(), 'changes were not committed')
        return json.loads(store.read_text())

    def test_the_theme_is_chosen_once(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.firmware(root, 'bootstrap', 'fuckme')
            base = {'luci.main.mediaurlbase': self.BOOTSTRAP}
            self.assertEqual(self.start(root, base, PKG_UPGRADE='1'), base)
            self.assertEqual(self.start(root), {'luci.main.mediaurlbase': self.FUCKME, 'luci.themes.fuckme': self.FUCKME})
            self.assertEqual(self.start(root, base)['luci.main.mediaurlbase'], self.BOOTSTRAP)

    def test_a_theme_that_is_gone_is_replaced(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.firmware(root, 'bootstrap', 'fuckme', 'argon')
            self.start(root)
            chosen = {'luci.main.mediaurlbase': self.ARGON, 'luci.themes.Argon': self.ARGON}
            (root / 'config/argon').write_text('argon')
            (root / 'config/fuckme').write_text('mine')
            picture = root / 'www/luci-static/argon/background/picture.jpg'
            picture.parent.mkdir(parents=True)
            picture.touch()
            self.assertEqual(self.start(root, chosen)['luci.main.mediaurlbase'], self.ARGON)
            self.firmware(root, 'bootstrap', 'fuckme')
            self.assertEqual(self.start(root), {'luci.main.mediaurlbase': self.FUCKME, 'luci.themes.fuckme': self.FUCKME})
            self.assertEqual((root / 'config/fuckme').read_text(), 'mine')
            self.assertTrue(picture.exists(), 'a picture was deleted without a copy')

    def test_a_start_that_was_cut_short_loses_nothing(self):
        for tool in ('cp', 'mv'):
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                self.firmware(root, 'bootstrap', 'fuckme')
                name = 'background/picture.jpg'
                (root / 'www/luci-static/argon' / name).parent.mkdir(parents=True)
                (root / 'www/luci-static/argon' / name).touch()
                (root / 'config/argon').write_text('chosen')
                (root / tool).write_text('#!/bin/sh\nexit 1\n')
                (root / tool).chmod(0o755)
                self.start(root, {'luci.main.mediaurlbase': self.ARGON, 'argon.@global[0].primary': '#5e72e4'}, fails=True)
                self.assertTrue((root / 'www/luci-static/argon' / name).exists())
                (root / tool).unlink()
                data = self.start(root)
                self.assertEqual([data['luci.main.mediaurlbase'], data['argon.@global[0].primary']], [self.FUCKME, '#2c2f34'])
                self.assertEqual((root / 'config/fuckme').read_text(), 'chosen')
                self.assertTrue((root / 'www/luci-static/fuckme' / name).exists())
                self.assertFalse((root / 'www/luci-static/argon').exists())

    def test_settings_of_the_old_look_move_over(self):
        own = {'argon.@global[0].primary': '#5e72e4', 'argon.@global[0].login_style': 'classic'}
        for installed, marked, theme in ((False, True, self.ARGON), (False, False, self.ARGON), (False, True, self.BOOTSTRAP), (True, True, self.ARGON)):
            with self.subTest(argon_installed=installed, marked=marked, theme=theme), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                self.firmware(root, 'bootstrap', 'fuckme', *(['argon'] if installed else []))
                old, new = root / 'www/luci-static/argon', root / 'www/luci-static/fuckme'
                for name in ('background/my picture.jpg', 'branding/current.json'):
                    (old / name).parent.mkdir(parents=True)
                    (old / name).write_text(name)
                (root / 'config/argon').write_text('chosen')
                (root / 'config/fuckme').write_text('new')
                data = self.start(root, {'luci.themes.Argon': self.ARGON, 'luci.main.mediaurlbase': theme, **own,
                                         **({'system.@imm_init[0].tr3600_look': '1'} if marked else {})})
                self.assertEqual(data['luci.main.mediaurlbase'], theme if theme == self.BOOTSTRAP else self.FUCKME)
                self.assertEqual('luci.themes.Argon' in data, installed)
                self.assertEqual((root / 'config/fuckme').read_text(), 'new' if installed else 'chosen')
                self.assertEqual([(new / name).exists() for name in ('background/my picture.jpg', 'branding/current.json')], [not installed] * 2)
                self.assertEqual(old.exists(), installed)
                self.assertEqual([data[name] for name in own], ['#5e72e4', 'classic'] if marked else ['#2c2f34', 'centered'])

    def files(self, *folders):
        for folder in folders:
            for path in folder.rglob('*'):
                if path.is_file() and path.suffix not in ('.png', '.webp', '.ico', '.woff2') and path.name not in ('NOTICE', '.DS_Store'):
                    yield path, path.read_text(encoding='utf-8')

    def test_nothing_depends_on_argon(self):
        credit = re.compile(r'https?://\S*argon|is a clean HTML5 theme|Argon Template|^[\s*]*(?:luci-theme-argon|A(?:rg|gr)on Theme)$|Changed from Argon', re.I)
        for path, text in self.files(*(self.THEME / name for name in ('htdocs', 'root', 'ucode', 'po')), ROOT / 'package/luci-app-tr3600-home/files'):
            self.assertNotIn('argon', path.name.lower())
            if path.name == '30_luci-theme-fuckme':
                continue
            for line in text.splitlines():
                self.assertFalse('argon' in line.lower() and not credit.search(line), f'{path.name}: {line.strip()[:80]}')

    def test_every_name_the_theme_uses_exists(self):
        pages, static, root = self.THEME / 'ucode/template/themes/fuckme', self.THEME / 'htdocs/luci-static', self.THEME / 'root'
        scripts = dict(self.files(static))
        wanted = set(re.findall(r"L\.require\('([\w.-]+)'\)", (pages / 'page_scripts.ut').read_text()))
        wanted |= {name for text in scripts.values() for name in re.findall(r"'require ([\w.-]*fuckme[\w.-]*)", text)}
        self.assertGreater(len(wanted), 5)
        for name in wanted:
            self.assertTrue((static / f"resources/{name.replace('.', '/')}.js").exists(), name)
        sheets = re.findall(r"'(\w+)'", ' '.join(re.findall(r'const stylesheets = .*', (pages / 'head.ut').read_text())))
        self.assertEqual(set(sheets), {'base', 'admin', 'fuckme'})
        for name in sheets:
            self.assertTrue((static / f'fuckme/css/{name}.css').exists(), name)
        menu = json.loads((root / 'usr/share/luci/menu.d/luci-app-fuckme-config.json').read_text())
        rights = {name: value for path in (root / 'usr/share/rpcd/acl.d').iterdir() for name, value in json.loads(path.read_text()).items()}
        for entry in menu.values():
            self.assertTrue((static / f"resources/view/{entry['action']['path']}.js").exists())
            self.assertLessEqual(set(entry['depends']['acl']), set(rights))
            self.assertLessEqual(set(entry['depends']['uci']), {path.name for path in (root / 'etc/config').iterdir()})
        allowed = {name for right in rights.values() for part in ('read', 'write') for name in right.get(part, {}).get('ubus', {})}
        called = {name for text in scripts.values() for name in re.findall(r"object: '(luci\.[\w-]+)'", text)}
        served = {path.name for path in (root / 'usr/libexec/rpcd').iterdir() if path.name != '.DS_Store'}
        self.assertEqual(called, allowed)
        templates = dict(self.files(pages))
        called |= {name for text in templates.values() for name in re.findall(r"ubus\.call\('(luci\.[\w-]+)'", text)}
        self.assertEqual(called, served)
        for name in served:
            self.assertTrue(os.access(root / 'usr/libexec/rpcd' / name, os.X_OK), f'{name} cannot be run')
        self.assertEqual({name for text in templates.values() for name in re.findall(r"get_first\('([\w-]+)'", text)}, {'fuckme'})
        everything = [text for path, text in self.files(self.THEME) if path.name != '30_luci-theme-fuckme']
        folders = {name for text in everything for name in re.findall(r'/www/luci-static/([\w-]+(?:/[\w-]+)?)', text)}
        self.assertEqual(folders, {'fuckme/background', 'fuckme/branding', 'fuckme/icon'})


class UsbAutoFollow(unittest.TestCase):
    def follow(self, device, names, **options):
        return self.run_helper(['auto', device], names, options)[0]['network.usbwan.device']

    def enable(self, names, managed=True, **options):
        """What the button on the USB page asks for."""
        replaced = ('case "$1" in\n    auto)', 'reply() { echo refused; }; apply() { echo "$@"; }\ncase "$1" in\n    auto)')
        return self.run_helper(['call', 'enable'], names, options, managed, replaced)[1].split()

    def run_helper(self, args, names, options, managed=True, replaced=('', '')):
        script = (ROOT / 'package/luci-app-tr3600-usb/files/usr/libexec/rpcd/tr3600.usb').read_text()
        data = {'network.lan': 'interface', 'network.usbwan': 'interface', 'network.usbwan.usb_manager': '1',
                'network.usbwan.usb_auto': '1', 'network.usbwan.device': 'eth2'}
        if not managed:
            data = {'network.lan': 'interface'}
        data.update({'network.' + name.replace('__', '.'): value for name, value in options.items()})
        self.assertIn(replaced[0], script)
        script = script.replace(*replaced) if replaced[0] else script
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            for name in names:
                target = root / ('platform/usb1/1-1/' + name if name not in ('eth0', 'eth1') else 'platform/' + name)
                target.mkdir(parents=True)
                (root / 'net' / name).mkdir(parents=True)
                (root / 'net' / name / 'device').symlink_to(target)
            (root / 'lock').mkdir()
            (root / 'bin').mkdir()
            for tool, text in {'uci': STORE, 'ubus': '#!/bin/sh\n', 'logger': '#!/bin/sh\n', 'flock': '#!/bin/sh\n'}.items():
                (root / 'bin' / tool).write_text(text)
                (root / 'bin' / tool).chmod(0o755)
            (root / 'store').write_text(json.dumps(data))
            script = (script.replace('export PATH=/usr/sbin:/usr/bin:/sbin:/bin', ':')
                      .replace('. /usr/share/libubox/jshn.sh', ':')
                      .replace('/sys/class/net', str(root / 'net')).replace('/var/lock', str(root / 'lock'))
                      .replace('/var/run', str(root / 'lock')))
            done = subprocess.run(['sh', '-c', script, 'tr3600.usb', *args], check=True, capture_output=True, text=True, env={
                **os.environ, 'PATH': str(root / 'bin') + ':' + os.environ['PATH'], 'STORE': str(root / 'store')})
            return json.loads((root / 'store').read_text()), done.stdout

    def test_follows_the_name_the_modem_really_gets(self):
        self.assertEqual(self.follow('usb0', ['eth0', 'eth1', 'usb0']), 'usb0')
        self.assertEqual(self.follow('eth2', ['eth0', 'eth1', 'eth2'], usbwan__device='usb0'), 'eth2')

    def test_never_takes_onboard_ports_or_replaces_a_live_device(self):
        self.assertEqual(self.follow('eth1', ['eth0', 'eth1']), 'eth2')
        self.assertEqual(self.follow('usb0', ['eth2', 'usb0']), 'eth2')

    def test_never_takes_a_bridge_member(self):
        for ports in ("usb0", "eth1' 'usb0", "usb0' 'eth1"):
            self.assertEqual(self.follow('usb0', ['usb0'], br__ports=ports), 'eth2')

    def test_respects_manual_choice_and_other_interfaces(self):
        self.assertEqual(self.follow('usb0', ['usb0'], usbwan__usb_auto='0'), 'eth2')
        self.assertEqual(self.follow('usb0', ['usb0'], modem='interface', modem__device='usb0'), 'eth2')

    def test_the_page_needs_no_choice_of_a_card(self):
        self.assertEqual(self.enable(['eth0', 'eth2', 'usb0']), ['reconnect', 'eth2'])
        self.assertEqual(self.enable(['eth0', 'eth2', 'usb0'], usbwan__device='usb0'), ['reconnect', 'usb0'])
        self.assertEqual(self.enable(['eth0', 'usb0']), ['reconnect', 'usb0'])
        self.assertEqual(self.enable(['eth0', 'eth1', 'usb0'], managed=False), ['configure', 'usb0', '200', '1'])
        self.assertEqual(self.enable(['eth2', 'usb0'], managed=False, br__ports='eth2'), ['configure', 'usb0', '200', '1'])
        self.assertEqual(self.enable(['eth0', 'eth1']), ['refused'])
        self.assertEqual(self.enable(['usb0'], br__ports='usb0'), ['refused'])

    def test_the_page_calls_what_the_helper_offers_and_the_rights_allow(self):
        root = ROOT / 'package/luci-app-tr3600-usb/files'
        page = (root / 'www/luci-static/resources/view/system/tr3600-usb.js').read_text()
        rights = json.loads((root / 'usr/share/rpcd/acl.d/luci-app-tr3600-usb.json').read_text())['luci-app-tr3600-usb']
        called = set(re.findall(r"object: 'tr3600\.usb', method: '(\w+)'", page))
        self.assertEqual(called, {*rights['read']['ubus']['tr3600.usb'], *rights['write']['ubus']['tr3600.usb']})
        offered = json.loads(re.search(r"list\) echo '(.*)';;", (root / 'usr/libexec/rpcd/tr3600.usb').read_text())[1])
        self.assertLessEqual(called, set(offered))


class FailoverService(unittest.TestCase):
    """The daemon exists only while there are two lines to choose from."""
    FILES = ROOT / 'package/luci-app-tr3600-usb/files'

    def sh(self, script, *args):
        return subprocess.run(['sh', '-c', script, 'sh', *args], capture_output=True, text=True, check=True).stdout.split('\n')[:-1]

    def test_no_instance_without_two_lines_or_if_turned_off(self):
        init = (self.FILES / 'etc/init.d/tr3600-failover').read_text().replace('/usr/libexec/tr3600-failover lines', 'lines')
        script = 'procd_open_instance() { echo open; }; procd_set_param() { :; }; procd_close_instance() { :; }\n' \
                 'uci() { echo $ENABLED; }; lines() { return $LINES_CODE; }\n' + init + '\nstart_service'
        for enabled, code, expected in (('1', '0', ['open']), ('1', '1', []), ('0', '0', [])):
            self.assertEqual(self.sh(f'ENABLED={enabled} LINES_CODE={code}\n' + script), expected)

    def test_events(self):
        hotplug = (self.FILES / 'etc/hotplug.d/iface/30-tr3600-failover').read_text().replace('/etc/init.d/tr3600-failover', 'service')
        script = 'service() { case $1 in enabled) return $OFF;; running) return $IDLE;; *) echo $1;; esac; }; ubus() { echo signal; }\n' \
                 'hook() {\n' + hotplug + '}\nhook'
        for interface, off, idle, expected in (('wan', 0, 0, ['start', 'signal']), ('usbwan', 0, 1, ['start']), ('usbwan', 1, 0, ['start', 'signal']), ('usbwan', 1, 1, []), ('lan', 0, 0, [])):
            self.assertEqual(self.sh(f'INTERFACE={interface} OFF={off} IDLE={idle}\n' + script), expected)

    def test_disks_and_wifi_sticks_are_no_line(self):
        backend = (self.FILES / 'usr/libexec/rpcd/tr3600.usb').read_text()
        check = re.search(r'^is_usb_net\(\) \{.*?^\}', backend, re.S | re.M)[0]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            for name in ('usb0', 'wlan1'):
                (root / 'usb1/1-1' / name).mkdir(parents=True)
                (root / 'net' / name).mkdir(parents=True)
                (root / 'net' / name / 'device').symlink_to(root / 'usb1/1-1' / name)
            (root / 'net/wlan1/phy80211').mkdir()
            script = check.replace('/sys/class/net', str(root / 'net')) + '\nfor n in usb0 wlan1 sda; do is_usb_net $n && echo $n; done; :'
            self.assertEqual(self.sh(script), ['usb0'])


class FanStart(unittest.TestCase):
    def test_after_the_drivers_and_the_log_but_before_the_network(self):
        start = int(re.search(r'^START=(\d+)$', (FAN / 'etc/init.d/tr3600-fan').read_text(), re.M)[1])
        self.assertTrue(12 < start < 20)


PROGRAMS = parallel.Programs('FAN')
load_tests = parallel.load_tests


class FanCurve(unittest.TestCase):
    """The daemon runs for real; its sleep waits for the test, which plays the fan and the kernel."""
    TRIPS = [125, 120, 117, 115, 85, 40, 65, 72, 80, 88]
    FAN_TRIPS = {5, 6, 7, 8, 9}
    # Like the real one: a full disk empties the file, and a full /tmp drops changes, both without a word.
    UCI = r"""#!/bin/sh
cd "$ROOT"
file=config; [ -f changes ] && file=changes
drop() { grep -v "^$1" "$file" > edited; mv edited changes; file=changes; }
case "$*" in
    '-q get '*) sed -n "s/^$3=//p" "$file" | grep . ;;
    '-q show '*) grep "^$3[.=]" "$file" | sed "/^[^.]*\.[^.]*\./{s/=/='/;s/$/'/;}" ;;
    '-q set '*) [ -f fail-tmp ] || { drop "${3%%=*}="; echo "$3" >> changes; } ;;
    '-q delete '*) [ -f fail-tmp ] || drop "$3" ;;
    '-q commit tr3600_fan')
        [ ! -f fail-commit ] || exit 1
        [ ! -f fail-disk ] || { : > changes; touch fail-cp; }
        [ ! -f changes ] || mv changes config ;;
    '-q revert tr3600_fan') rm -f changes ;;
    *) echo "unexpected uci $*" >&2; exit 1 ;;
esac
"""
    # A copy without space left truncates its target first.
    CP = r"""#!/bin/sh
for target in "$@"; do :; done
[ ! -f "$ROOT/fail-cp" ] || { : > "$target"; exit 1; }
exec /bin/cp "$@"
"""
    MV = r"""#!/bin/sh
[ ! -f "$ROOT/fail-mv" ] || exit 1
exec /bin/mv "$@"
"""
    # macOS has no flock; BusyBox has it without a timeout option.
    FLOCK = f"""#!{sys.executable}
import fcntl, sys
assert sys.argv[1:] == ['-n', '9'], sys.argv
try:
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(1)
"""
    JSHN = r"""
json_init() { :; }
json_add_boolean() { echo "$1=$2"; }
json_add_string() { echo "$1=$2"; }
json_add_int() { echo "$1=$2"; }
json_add_object() { :; }
json_close_object() { :; }
json_add_array() { :; }
json_close_array() { :; }
json_dump() { :; }
json_load() { VALUE=$1; }
json_get_var() { eval "$1=\$VALUE"; }
"""

    SHIPPED = ['tr3600_fan.main=fan'] + [
        f'tr3600_fan.main.{name}={value}' for name, value in
        re.findall(r"^\toption (\w+) '(.*)'$", (FAN / 'etc/config/tr3600_fan').read_text(), re.M)]
    # For example FAN_SHELL='busybox ash'.
    SHELL = shlex.split(os.environ.get('FAN_SHELL', 'sh'))

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        zone = self.zone = self.root / 'thermal/thermal_zone1'
        self.fan = self.root / 'hwmon/hwmon2'
        self.run_dir = self.root / 'run'
        self.put('thermal/thermal_zone0/type', 'other-zone')
        self.put('hwmon/hwmon0/name', 'cpu_thermal')
        self.put(self.fan / 'name', 'pwmfan')
        self.put(self.fan / 'pwm1', '112')
        self.put(zone / 'type', 'cpu-thermal')
        self.put(zone / 'temp', '50000')
        for trip, temp in enumerate(self.TRIPS):
            self.put(zone / f'trip_point_{trip}_temp', str(temp * 1000))
        # Deliberately unordered, with the CPU device in the middle and one unbound.
        for index, (kind, trip) in enumerate([('pwm-fan', 9), ('pwm-fan', 5), ('cpufreq-cpu0', 2), ('pwm-fan', 6),
                                              ('pwm-fan', 8), ('pwm-fan', 7), ('pwm-fan', -1)]):
            self.put(zone / f'cdev{index}/type', kind)
            self.put(zone / f'cdev{index}_trip_point', str(trip))
        self.put('config', '\n'.join(self.SHIPPED))
        tools = {} if shutil.which('flock') else {'bin/flock': self.FLOCK}
        for name, text in {**tools, 'bin/cp': self.CP, 'bin/mv': self.MV, 'bin/uci': self.UCI, 'bin/logger': '#!/bin/sh\n', 'jshn.sh': self.JSHN, 'init': '#!/bin/sh\n',
                           'bin/sleep': '#!/bin/sh\necho "$1" > "$ROOT/asleep"\nread -r _ < "$ROOT/awake"\n'}.items():
            if name.startswith('bin/'):
                program = PROGRAMS.put(name[4:], text)
                (self.root / 'bin').mkdir(exist_ok=True)
                (self.root / name).symlink_to(program)
                continue
            self.put(name, text)
            (self.root / name).chmod(0o755)
        self.put('uptime', '1000.50 1')
        self.put('bin/ucode', f'#!{sys.executable}\nimport time; time.sleep(.5)')
        (self.root / 'bin/ucode').chmod(0o755)
        for name, source in {'lib': 'usr/lib/tr3600-fan.sh', 'daemon': 'usr/libexec/tr3600-fan', 'wifi': None,
                             'plugin': 'usr/libexec/rpcd/tr3600.fan'}.items():
            text = (WIFI_TEMP if name == 'wifi' else FAN / source).read_text()
            for old, new in {'/sys/class': '', '/usr/lib/tr3600-fan.sh': '/lib', '/var/run/tr3600-fan': '/run',
                             '/usr/libexec/tr3600-wifi-temp': '/wifi', '/var/run/tr3600-wifi-temp': '/wifi-values',
                             '/var/lock/tr3600-wifi-temp.lock': '/wifi-lock', '/proc/uptime': '/uptime',
                             '/usr/share/libubox/jshn.sh': '/jshn.sh', '/etc/init.d/tr3600-fan': '/init',
                             '/etc/config/tr3600_fan': '/config', '/etc/tr3600_fan.backup': '/backup',
                             '/var/lock/tr3600-fan.lock': '/lock'}.items():
                text = text.replace(old, str(self.root) + new)
            self.put(name, text.replace('export PATH=', ': ').replace('read -r -t "$1" -u 3 _', 'false'))
            (self.root / name).chmod(0o755)
        self.env = {**os.environ, 'ROOT': str(self.root), 'PATH': f'{self.root}/bin:' + os.environ['PATH']}
        # Opened for both directions, so that neither side ever waits to open them.
        self.pipes = []
        for name in ('asleep', 'awake'):
            os.mkfifo(self.root / name)
            self.pipes.append(os.open(self.root / name, os.O_RDWR))
        self.daemons = []

    def tearDown(self):
        for daemon in self.daemons:
            daemon.kill()
            os.write(self.pipes[1], b'\n')
            daemon.wait()
        for pipe in self.pipes:
            os.close(pipe)
        self.temporary.cleanup()

    def put(self, path, value):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value + '\n')

    def config(self, **options):
        values = {f'tr3600_fan.{name.replace("__", ".")}': value for name, value in options.items()}
        self.put('config', '\n'.join(f'{key}={value}' for key, value in {**self.stored(), **values}.items()))

    def stored(self):
        return dict(line.split('=', 1) for line in (self.root / 'config').read_text().splitlines() if line)

    def saved(self, name):
        return self.stored().get(f'tr3600_fan.calibration.{name}')

    def pwm(self):
        return int((self.fan / 'pwm1').read_text())

    def temps(self):
        return [int((self.zone / f'trip_point_{i}_temp').read_text()) // 1000 for i in range(10)]

    def state(self):
        return (self.run_dir / 'state').read_text().strip()

    def start(self, temp=None):
        if temp is not None:
            self.put(self.zone / 'temp', str(temp))
        self.daemon = subprocess.Popen([*self.SHELL, str(self.root / 'daemon')], env=self.env)
        self.daemons.append(self.daemon)
        self.settle()

    def settle(self):
        """Wait until the daemon sleeps."""
        self.assertTrue(select.select(self.pipes[:1], [], [], 20)[0], 'daemon does not sleep')
        os.read(self.pipes[0], 100)

    def tick(self, temp=None):
        if temp is not None:
            self.put(self.zone / 'temp', str(temp))
        os.write(self.pipes[1], b'\n')
        self.settle()
        return self.pwm()

    def stop(self, how):
        self.daemon.send_signal(how)
        os.write(self.pipes[1], b'\n')
        self.daemon.wait(20)

    def call(self, method, value=''):
        result = subprocess.run([*self.SHELL, str(self.root / 'plugin'), 'call', method], input=value + '\n',
                                capture_output=True, text=True, env=self.env)
        self.assertEqual(result.stderr, '')
        return 'ok=1' in result.stdout

    def drain(self, *processes):
        """Let every sleep return until the processes are gone."""
        for _ in range(400):
            if all(process.poll() is not None for process in processes):
                while ready := select.select(self.pipes, [], [], 0)[0]:
                    os.read(ready[0], 100)
                return
            os.write(self.pipes[1], b'\n')
            if select.select(self.pipes[:1], [], [], .05)[0]:
                os.read(self.pipes[0], 100)
        self.fail('processes do not end')

    def release(self):
        process = subprocess.Popen([*self.SHELL, str(self.root / 'daemon'), 'release'], env=self.env)
        self.daemons.append(process)
        return process

    def play(self, rpm, limit=400, until=lambda: False):
        """Tick while a test runs; rpm(pwm, was_turning) is the fan. Returns the outputs seen."""
        outputs, turning = [], True
        while limit and not until():
            speed = rpm(self.pwm(), turning)
            turning = bool(speed)
            if speed is not None:
                self.put(self.fan / 'fan1_input', str(speed))
            outputs.append(self.pwm())
            self.tick()
            if not self.state().startswith('running'):
                break
            limit -= 1
        self.assertTrue(limit, 'test does not end')
        return outputs

    @staticmethod
    def real_fan(pwm, turning):
        """Turns down to 48, starts from 80."""
        return pwm * 20 if pwm >= (48 if turning else 80) else 0

    def test_output_follows_the_curve_without_steps(self):
        self.start(40000)
        expected = {40000: 64, 52500: 88, 65000: 112, 68500: 136, 72000: 161, 76000: 185, 80000: 209, 84000: 232,
                    88000: 255, 90000: 255}
        self.assertEqual({temp: self.heat(temp) for temp in expected}, expected)
        self.stop(signal.SIGTERM)
        self.start(65000)
        rising = [self.tick(temp) for temp in range(65100, 72000, 100)]
        self.assertEqual(sorted(set(rising)), list(range(112, rising[-1] + 1)))
        self.assertGreater(rising[-1], 155)

    def heat(self, temp):
        """The second high reading counts."""
        self.tick(temp)
        return self.tick()

    def test_rises_with_the_second_reading_and_falls_slowly(self):
        self.start(65000)
        self.assertEqual([self.tick(72000), self.tick()], [112, 161])
        self.assertEqual([self.tick(temp) for temp in (71000, 71200, 71900, 71000)], [161] * 4)
        falling = [self.tick(60000) for _ in range(40)]
        self.assertEqual(falling, sorted(falling, reverse=True))
        self.assertLessEqual(max(a - b for a, b in zip([161] + falling, falling)), 4)
        self.assertEqual(falling[-1], 104)  # the curve at 61 C
        self.assertEqual(self.heat(72000), 161)

    def test_noise_of_the_real_sensor_does_not_reach_the_fan(self):
        # One reading a second of an idle router.
        noise = [49435, 48461, 48473, 48523, 48536, 48448, 48423, 48473, 48336, 48473, 48423, 48386, 47924, 48673, 48399, 48374,
                 48386, 48448, 48473, 48374, 48536, 48648, 50884, 49011, 48698, 48473, 48573, 48498, 48336, 48611, 48536, 48498,
                 48598, 48648, 48573, 48274, 48336, 48673, 48573, 48673, 48561, 48486, 48161, 48461, 48586, 48473, 48723, 48561]
        self.start(48500)
        outputs = [self.tick(temp) for temp in noise * 3]
        self.assertLessEqual(sum(a != b for a, b in zip(outputs, outputs[1:])), 2)
        self.assertTrue(set(outputs) <= {80, 81, 82}, set(outputs))  # 80 is the curve at 48.5 C

    def test_fan_stops_late(self):
        self.start(41000)
        self.assertEqual([self.tick(36000) for _ in range(40)][-1], 64)
        self.assertEqual([self.tick(34500) for _ in range(40)][-1], 0)
        self.assertEqual(self.heat(37500), 0)

    def test_old_averages_are_not_used_again(self):
        self.start(50000)
        self.assertEqual([self.tick('x'), self.tick(80000)], [255, 209])
        self.assertTrue(self.call('output', '60'))
        for _ in range(100):
            if self.tick(50000) == 60:
                break
        self.tick(79000)
        self.stop(signal.SIGTERM)
        self.assertEqual(self.pwm(), 203)

    def test_heat_between_low_readings_counts(self):
        self.start(60000)
        self.assertGreater(max(self.tick(temp) for temp in (70000, 60000, 70000)), 145)

    def test_low_outputs_and_starts_are_lifted(self):
        self.config(main__curve='40:0 50:10 60:60', calibration__min_pwm='50', calibration__start_pwm='90')
        self.start(39000)
        self.assertEqual(self.pwm(), 0)
        self.assertEqual([self.heat(45000), self.tick(), self.tick()], [90, 50, 50])
        self.assertEqual(self.heat(60000), 153)

    def test_stalled_fan_is_started_again(self):
        self.config(calibration__min_pwm='50', calibration__start_pwm='90', calibration__speeds='50:900 255:5000')
        self.put(self.fan / 'fan1_input', '900')
        self.start(41000)
        self.assertEqual(self.pwm(), 66)
        self.put(self.fan / 'fan1_input', '0')
        self.assertEqual([self.tick(), self.tick()], [90, 90])
        self.put(self.fan / 'fan1_input', '1400')
        self.assertEqual(self.tick(), 66)

    def test_bad_input_means_full_speed(self):
        for curve in ('40:25 40:50', '40:50 60:25', '40:25', '20:25 60:50', '40:25 60:101', '40:25 101:50', '40:25 60:x',
                      '40:08 60:50', '40:25;60:50', ' '.join(f'{t}:50' for t in range(40, 49)), '* *'):
            with self.subTest(curve):
                self.config(main__curve=curve)
                self.start(40000)
                self.assertEqual(self.pwm(), 255)
                self.stop(signal.SIGTERM)
        self.config(main__curve='30:0 100:0')
        self.start(60000)
        self.assertEqual(self.pwm(), 0)
        for temp in ('', '-1', 'x', '90000'):
            self.assertEqual(self.tick(temp), 255)
            self.assertEqual([self.tick(50000) for _ in range(50)][-1], 0)

    def test_modes_of_the_previous_version(self):
        for mode, expected in {'auto': 112, 'boost': 179, 'full': 255}.items():
            self.put('config', f'tr3600_fan.main=fan\ntr3600_fan.main.mode={mode}')
            self.start(65000)
            self.assertEqual(self.pwm(), expected)
            self.stop(signal.SIGTERM)

    def test_only_fan_trips_are_parked_and_come_back(self):
        parked = [95 if i in self.FAN_TRIPS else temp for i, temp in enumerate(self.TRIPS)]
        self.start()
        self.assertEqual(self.temps(), parked)
        self.stop(signal.SIGKILL)
        self.assertEqual(self.temps(), parked)
        self.start()
        self.stop(signal.SIGTERM)
        self.assertEqual(self.temps(), self.TRIPS)
        self.assertFalse((self.run_dir / 'trips').exists())

    def test_lost_run_files_come_back(self):
        self.start(50000)
        shutil.rmtree(self.run_dir)
        self.assertFalse(self.call('save', '40:25 60:80'))
        self.tick()
        self.assertEqual((self.run_dir / 'pid').read_text().strip(), str(self.daemon.pid))
        self.assertTrue(self.call('save', '40:25 60:80'))
        self.stop(signal.SIGTERM)
        self.assertEqual(self.temps(), self.TRIPS)

    def test_release_leaves_the_next_daemon_alone(self):
        self.put(self.fan / 'pwm1', '83')
        old = subprocess.Popen(['/bin/sleep', '60'])
        self.daemons.append(old)
        self.put('run/pid', str(old.pid))
        release = self.release()
        self.settle()
        self.put('run/pid', str(os.getpid()))
        old.kill()
        old.wait()
        self.drain(release)
        self.assertEqual((self.run_dir / 'pid').read_text().strip(), str(os.getpid()))
        self.assertEqual(self.pwm(), 83)

    def status(self):
        result = subprocess.run([*self.SHELL, str(self.root / 'plugin'), 'call', 'status'], capture_output=True, text=True,
                                env=self.env, timeout=5)
        self.assertEqual(result.stderr, '')
        sensors, name = {}, None
        for key, _, value in (line.partition('=') for line in result.stdout.splitlines()):
            if key == 'name':
                name = value
                sensors[name] = None
            elif key == 'temp' and name:
                sensors[name] = int(value)
        return sensors

    def test_silent_wifi_firmware_holds_nobody_up(self):
        self.put('hwmon/hwmon0/temp1_input', '58000')
        for index, value in ((4, '61000'), (5, '63000')):
            self.put(f'hwmon/hwmon{index}/name', f'mt7996_phy0.{index - 4}')
            self.put(f'hwmon/hwmon{index}/temp1_input', value)
        answer = {'cpu_thermal': 58000, 'mt7996_phy0.0': 61000, 'mt7996_phy0.1': 63000}
        self.assertEqual(self.status(), answer)
        # Reading a pipe nobody writes to blocks, like a firmware that does not answer.
        silent = self.root / 'hwmon/hwmon4/temp1_input'
        silent.unlink()
        os.mkfifo(silent)
        self.put('uptime', '1010.50 1')
        self.assertEqual([self.status(), self.status()], [answer] * 2)
        self.put('uptime', '1020.50 1')
        self.assertEqual(self.status(), {**answer, 'mt7996_phy0.0': None, 'mt7996_phy0.1': None})
        with open(silent, 'w') as pipe:
            pipe.write('62000\n')
        for _ in range(50):
            if self.status()['mt7996_phy0.0'] == 62000:
                break
        else:
            self.fail('the new reading does not arrive')

    def test_wifi_temperatures_of_both_routers_are_read(self):
        for index, name in enumerate(('mt7996_phy0.1', 'mt7915_phy0', 'mt7915_phy1', 'nvme')):
            self.put(f'hwmon/hwmon{index + 4}/name', name)
            self.put(f'hwmon/hwmon{index + 4}/temp1_input', f'6{index}000')
        subprocess.run([*self.SHELL, str(self.root / 'wifi'), 'read'], env=self.env, check=True)
        self.assertEqual((self.root / 'wifi-values').read_text(), '1000\nmt7996_phy0.1 60000\nmt7915_phy0 61000\nmt7915_phy1 62000\n')

    def test_outside_changes_are_undone_and_nothing_else_is_written(self):
        self.start(65000)
        written = (self.fan / 'pwm1').stat().st_mtime_ns
        for _ in range(3):
            self.tick()
        self.assertEqual((self.fan / 'pwm1').stat().st_mtime_ns, written)
        self.put(self.fan / 'pwm1', '200')
        self.put(self.zone / 'trip_point_6_temp', '65000')
        self.assertEqual(self.tick(), 112)
        self.assertEqual(self.temps()[6], 95)
        self.put(self.fan / 'pwm1', '0')  # the governor letting go of its trips
        self.assertEqual([self.tick(), self.tick()], [255, 112])

    def test_full_speed_does_not_flutter(self):
        self.config(main__curve='40:25 100:50')
        self.start(89000)
        self.assertLess(self.pwm(), 255)
        self.assertEqual([self.tick(temp) for temp in (90000, 89900, 90100, 88000, 87000)], [255] * 5)
        self.assertLess([self.tick(86000) for _ in range(20)][-1], 255)
        self.assertEqual(self.tick(90000), 255)

    def test_service_definition(self):
        calls = subprocess.run([*self.SHELL, '-c', r"""
            for name in open_instance set_param close_instance add_reload_trigger send_signal; do
                eval "procd_$name() { echo $name \"\$@\"; }"
            done
            release() { echo release; }
            eval "$1"; start_service; echo --; reload_service; echo --; service_triggers; echo --; service_stopped""",
            'init', (FAN / 'etc/init.d/tr3600-fan').read_text().replace('/usr/libexec/tr3600-fan release', 'release')],
            capture_output=True, text=True, check=True).stdout
        start, reload, triggers, stopped = (part.strip().splitlines() for part in calls.split('--'))
        self.assertEqual(start, ['open_instance', 'set_param command /usr/libexec/tr3600-fan',
                                 'set_param respawn 3600 2 0', 'close_instance'])  # 0: never give up
        self.assertEqual(reload, ['send_signal tr3600-fan * HUP'])
        self.assertEqual(triggers, ['add_reload_trigger tr3600_fan'])
        self.assertEqual(stopped, ['release'])

    def test_old_requests_do_not_survive_a_restart(self):
        for request, state in (('calibrate', 'running 0'), ('output 0', 'manual')):
            self.put('run/request', request)
            self.put('run/state', state)
            self.start(50000)
            self.assertEqual([self.pwm(), self.tick()], [83, 83])
            self.assertEqual(self.state(), 'interrupted')
            self.stop(signal.SIGTERM)

    def test_test_ended_before_it_began(self):
        self.start(50000)
        for begin, end in ((('calibrate',), ('cancel',)), (('output', '60'), ('cancel',)), (('output', '60'), ('record', '60'))):
            with self.subTest(begin=begin, end=end):
                self.assertTrue(self.call(*begin))
                self.assertTrue(self.call(*end))
                self.assertEqual(self.tick(), 83)
                self.assertEqual(self.state(), 'idle')
        self.assertEqual(self.saved('min_pwm'), '60')
        self.assertTrue(self.call('calibrate'))

    def test_failed_saves_are_reported_and_undone(self):
        self.put(self.fan / 'fan1_input', '1000')
        self.config(main__curve='40:25 60:50', calibration='calibration', calibration__min_pwm='70')
        before = (self.root / 'config').read_text()
        for problem in ('commit', 'disk', 'tmp', 'cp'):
            with self.subTest(problem):
                def check(result, state=None):
                    self.assertFalse(result)
                    self.assertEqual((self.root / 'config').read_text(), before)
                    self.assertFalse((self.root / 'changes').exists())
                    self.assertFalse((self.root / 'backup').exists())
                    if state:
                        self.assertEqual(self.state(), state)

                self.start(50000)
                self.put(f'fail-{problem}', '')
                check(self.call('save', '40:25 60:80'))
                self.clear('cp') if problem == 'disk' else None
                self.assertTrue(self.call('output', '60'))
                self.tick()
                check(self.call('record', '60'), 'manual')
                self.clear('cp') if problem == 'disk' else None
                self.assertTrue(self.call('cancel'))
                self.tick()
                self.assertTrue(self.call('calibrate'))
                self.play(self.real_fan)
                check(False, 'failed')
                self.assertEqual(self.pwm(), 96)
                self.stop(signal.SIGTERM)
                self.clear(problem, 'cp')

    def clear(self, *problems):
        for problem in problems:
            (self.root / f'fail-{problem}').unlink(missing_ok=True)

    def test_saving_one_section_keeps_the_other(self):
        self.config(main__curve='40:25 60:50', calibration='calibration', calibration__min_pwm='70',
                    calibration__speeds='70:900 255:5000')
        self.start(50000)
        self.assertTrue(self.call('save', '40:25 60:80'))
        self.assertEqual((self.saved('min_pwm'), self.saved('speeds')), ('70', '70:900 255:5000'))
        self.call('output', '60')
        self.tick()
        self.assertTrue(self.call('record', '60'))
        self.assertEqual((self.saved('min_pwm'), self.saved('speeds')), ('60', None))
        self.assertEqual(self.stored()['tr3600_fan.main.curve'], '40:25 60:80')
        self.assertFalse((self.root / 'backup').exists())

    def test_interrupted_save_is_repaired_at_the_start(self):
        for config, expected in (('', '40:25 60:80'), ('tr3600_fan.main=fan\ntr3600_fan.main.curve=40:25 60:50', '40:25 60:50')):
            (self.root / 'config').write_text(config)
            self.put('backup', 'tr3600_fan.main=fan\ntr3600_fan.main.curve=40:25 60:80')
            self.start(60000)
            self.assertEqual(self.stored()['tr3600_fan.main.curve'], expected)
            self.assertFalse((self.root / 'backup').exists())
            self.stop(signal.SIGTERM)

    def test_waiting_for_the_lock_ends(self):
        self.put(self.fan / 'fan1_input', '1000')
        before = (self.root / 'config').read_text()
        with open(self.root / 'lock', 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            plugin = subprocess.Popen([*self.SHELL, str(self.root / 'plugin'), 'call', 'save'], env=self.env, text=True,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            self.daemons.append(plugin)
            plugin.stdin.write('40:25 60:80\n')
            plugin.stdin.close()
            self.drain(plugin)
            self.assertIn('ok=0', plugin.stdout.read())
            plugin.stdout.close()
            fcntl.flock(lock, fcntl.LOCK_UN)
            self.start(50000)
            self.assertTrue(self.call('calibrate'))
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.play(self.real_fan)
            self.assertEqual(self.state(), 'failed')
            self.assertEqual(self.pwm(), 83)
        self.assertEqual((self.root / 'config').read_text(), before)
        self.assertTrue(self.call('save', '40:25 60:80'))

    def test_undelivered_requests_are_reported(self):
        self.start(50000)
        self.put('fail-mv', '')
        for request in (('calibrate',), ('output', '60'), ('cancel',)):
            self.assertFalse(self.call(*request))
            self.assertEqual(self.state(), 'idle')
        self.clear('mv')
        self.assertEqual([path.name for path in self.run_dir.glob('request*')], [])
        self.assertTrue(self.call('calibrate'))

    def test_manual_output_never_slows_a_hot_router(self):
        self.start(50000)
        for temp in ('82000', 'x'):
            with self.subTest(temp):
                expected = self.heat(temp)
                self.assertGreater(expected, 200)
                for _ in range(3):
                    self.assertTrue(self.call('output', '0'))
                    self.assertEqual(self.tick(), expected)
                    self.assertEqual(self.state(), 'hot')
                self.put('run/request', 'output 200')
                self.assertEqual([self.tick(50000) for _ in range(40)][-1], 200)
                self.assertTrue(self.call('output', '0'))  # and not in the middle of a test either
                self.assertGreater(self.tick(temp), 199)
                self.assertEqual(self.state(), 'hot')

    def test_trips_stay_where_they_are_unless_remembered(self):
        (self.run_dir / 'trips').mkdir(parents=True)
        self.start(65000)
        self.assertEqual((self.temps(), self.pwm()), (self.TRIPS, 112))

    def test_stop_cleans_up_after_a_killed_daemon(self):
        self.start(50000)
        self.call('output', '0')
        self.assertEqual(self.tick(), 0)
        self.stop(signal.SIGKILL)
        self.drain(self.release())
        self.assertEqual((self.pwm(), self.temps()), (255, self.TRIPS))
        self.assertFalse((self.run_dir / 'trips').exists())
        # A daemon that is still leaving cleans up itself.
        self.start(50000)
        release = self.release()
        self.settle()
        self.assertEqual(self.temps()[6], 95)
        # Its ten seconds pass in no time here, so hold it until the daemon is gone.
        release.send_signal(signal.SIGSTOP)
        self.daemon.send_signal(signal.SIGTERM)
        self.drain(self.daemon)
        release.send_signal(signal.SIGCONT)
        self.drain(release)
        self.assertEqual((release.returncode, self.pwm(), self.temps()), (0, 83, self.TRIPS))

    def test_an_emptied_configuration_means_full_speed(self):
        self.start(50000)
        self.assertEqual(self.pwm(), 83)
        for content in ('', 'tr3600_fan.main=fan'):
            self.put('config', content)
            self.daemon.send_signal(signal.SIGHUP)
            self.assertEqual(self.tick(), 255)
        self.assertTrue(self.call('save', '40:25 60:50'))

    def test_saved_curve_is_used_without_a_restart(self):
        self.start(65000)
        self.assertFalse(self.call('save', "40:25 60:50'"))
        self.assertTrue(self.call('save', '40:25 60:50 80:75'))
        self.daemon.send_signal(signal.SIGHUP)
        self.assertEqual(self.tick(), 143)

    def test_calibration_finds_the_range(self):
        self.put(self.fan / 'fan1_input', '1000')
        self.start(50000)
        self.assertTrue(self.call('calibrate'))
        self.assertFalse(self.call('calibrate'))
        self.assertFalse(self.call('output', '100'))
        outputs = self.play(self.real_fan)
        self.assertEqual(self.state(), 'done')
        self.assertEqual(outputs[-1], 80)
        self.assertIn(0, outputs)
        self.assertEqual((self.saved('min_pwm'), self.saved('start_pwm')), ('48', '96'))
        speeds = [tuple(map(int, pair.split(':'))) for pair in self.saved('speeds').split()]
        self.assertEqual((speeds[0], speeds[-1]), ((48, 960), (255, 5100)))
        self.assertEqual(speeds, sorted(speeds))
        self.assertEqual(self.pwm(), 83)  # back on the curve

    def test_calibration_without_a_tachometer(self):
        for rpm in (lambda pwm, _: None, lambda pwm, _: 0, lambda pwm, _: 600000, lambda pwm, _: 9000 - pwm * 30):
            with self.subTest(rpm):
                self.start(50000)
                self.assertTrue(self.call('calibrate'))
                self.play(rpm)
                self.assertEqual(self.state(), 'nofeedback')
                self.assertIsNone(self.saved('min_pwm'))
                self.assertEqual(self.pwm(), 83)
                self.stop(signal.SIGTERM)

    def test_calibration_gives_way(self):
        def cancel():
            self.assertTrue(self.call('cancel'))
            self.tick()

        for end, state, output in ((cancel, 'idle', 83), (lambda: self.tick(80000), 'hot', 209), (lambda: self.tick('x'), 'hot', 255)):
            with self.subTest(state):
                self.put(self.fan / 'fan1_input', '1000')
                self.start(50000)
                self.call('calibrate')
                self.play(self.real_fan, until=lambda: self.pwm() == 64)
                end()
                self.assertEqual((self.state(), self.pwm()), (state, output))
                self.stop(signal.SIGTERM)
        self.assertIsNone(self.saved('min_pwm'))

    def test_calibration_survives_being_killed(self):
        for how in (signal.SIGKILL, signal.SIGTERM):
            self.start(50000)
            self.put(self.fan / 'fan1_input', '1000')
            self.call('calibrate')
            self.play(self.real_fan, until=lambda: self.pwm() == 0)
            self.stop(how)
            if how == signal.SIGTERM:
                self.assertEqual(self.pwm(), 255)  # started again before the kernel takes over
                self.assertEqual(self.temps(), self.TRIPS)
            self.start()
            self.assertEqual(self.state(), 'interrupted')
            self.tick()
            self.assertEqual(self.pwm(), 83)
            self.stop(signal.SIGTERM)

    def test_manual_minimum(self):
        self.start(50000)
        self.assertFalse(self.call('record', '60'))
        self.assertFalse(self.call('output', '256'))
        self.assertTrue(self.call('output', '60'))
        self.assertEqual(self.tick(), 60)
        self.put(self.fan / 'pwm1', '0')
        self.assertEqual(self.tick(), 60)
        self.assertTrue(self.call('output', '90'))
        self.assertEqual(self.tick(), 90)
        self.assertTrue(self.call('record', '90'))
        self.daemon.send_signal(signal.SIGHUP)
        self.assertEqual(self.tick(), 90)
        self.assertEqual((self.saved('min_pwm'), self.state()), ('90', 'idle'))
        self.call('output', '0')
        self.tick()
        outputs = [self.tick() for _ in range(121)]  # nobody is looking any more
        self.assertEqual((outputs[0], outputs[-1], self.state()), (0, 90, 'idle'))

    def test_every_device_tree_step_raises_the_output(self):
        levels = [int(v) for v in re.search(r'cooling-levels = <([^>]+)>', PATCH).group(1).split()]
        states = [1] + [int(v) for v in re.findall(r'^\+\t\t\tcooling-device = <&fan (\d) \1>;', PATCH, re.M)]
        self.assertEqual(states, [1, 2, 3, 4, 5])
        outputs = [levels[state] for state in states]
        self.assertEqual(outputs, sorted(set(outputs)))
        self.assertEqual(outputs[-1], 255)
        trips = [int(v) for v in re.findall(r'^\+\t\t\ttemperature = <(\d+)>;', PATCH, re.M)]
        self.assertEqual(trips, [65000, 72000, 80000, 88000])
        # The default curve passes through the same speeds, and a new installation has it.
        curve = re.search(r"^BALANCED='38:0 (.+)'$", (FAN / 'usr/lib/tr3600-fan.sh').read_text(), re.M).group(1)
        self.assertEqual(curve, ' '.join(f'{t // 1000}:{round(o / 2.55)}' for t, o in zip([40000, *trips], outputs)))
        self.assertIn(f'tr3600_fan.main.curve=38:0 {curve}', self.SHIPPED)


class Names(unittest.TestCase):
    def test_each_router_is_called_by_its_own_name(self):
        script = (ROOT / 'files/etc/board.d/99-tr3600-names').read_text()
        for compatible, name in {'cudy,tr3600-v1': 'cudy-tr3600', 'cudy,tr3000-256mb-v1': 'cudy-tr3000'}.items():
            with tempfile.TemporaryDirectory() as folder:
                library = Path(folder, 'functions.sh')
                library.write_text(f'board_name() {{ echo {compatible}; }}\nboard_config_update() {{ :; }}\nboard_config_flush() {{ :; }}\n'
                                   'ucidef_set_hostname() { echo "host $1"; }\nucidef_set_wireless() { echo "wifi $*"; }\n')
                changed = script.replace('/lib/functions/uci-defaults.sh', str(library)).replace('/lib/functions.sh', str(library))
                result = subprocess.run(['sh', '-c', changed], check=True, capture_output=True, text=True)
            self.assertEqual(result.stdout, f'host {name}\nwifi all {name}\n')


class DohDefault(unittest.TestCase):
    def test_is_disabled_once_and_never_again(self):
        script = (ROOT / 'files/etc/uci-defaults/99-tr3600').read_text()
        for done, expected in {'': 'disable\n', '1': ''}.items():
            with tempfile.TemporaryDirectory() as folder:
                service, calls = Path(folder, 'service'), Path(folder, 'calls')
                service.write_text(f'#!/bin/sh\necho "$1" >> "{calls}"\n')
                Path(folder, 'uci').write_text(
                    '#!/bin/sh\n[ "$1" = -q ] && shift\nprintf "%s\\n" "$*" >> "$LOG"\n'
                    'case "$*" in *tr3600_*=*) ;; "get "*tr3600_*) [ -n "$DONE" ] ;; esac\n')
                for tool in (service, Path(folder, 'uci')):
                    tool.chmod(0o755)
                calls.touch()
                subprocess.run(['sh', '-c', script.replace('/etc/init.d/https-dns-proxy', str(service))], check=True, env={
                    **os.environ, 'PATH': folder + ':' + os.environ['PATH'], 'LOG': os.devnull, 'DONE': done})
                self.assertEqual(calls.read_text(), expected)


class Wed(unittest.TestCase):
    SCRIPT = (ROOT / 'package/luci-app-tr3600-wed/files/usr/libexec/tr3600-wed').read_text()

    def run_calls(self, before, *calls, loaded=True, driver='mt7996e', load=None):
        with tempfile.TemporaryDirectory() as folder:
            conf, param = Path(folder, 'modules.conf'), Path(folder, 'module', driver, 'parameters/wed_enable')
            conf.write_text(before)
            preset = Path(folder, 'modules.d', driver)
            if load is not None:
                preset.parent.mkdir()
                preset.write_text(load)
            if loaded:
                param.parent.mkdir(parents=True)
                param.write_text('N\n')
            # GNU and busybox sed take -i alone, the sed of macOS does not.
            script = (self.SCRIPT.replace('/etc/modules.conf', str(conf)).replace('/etc/modules.d', str(preset.parent))
                      .replace('sed -i ', "sed -i '' " if sys.platform == 'darwin' else 'sed -i ')
                      .replace('/sys/module', str(Path(folder, 'module'))))
            script = script[:script.index('case "$*" in')].replace('logger ', ': ')
            result = subprocess.run(['sh', '-c', script + '\n'.join(f'(apply {value}) || exit 1' for value in calls)
                                     + '\nconfigured'], capture_output=True, text=True)
            self.assertEqual([path.name for path in Path(folder).iterdir() if path.name.startswith('modules.conf.')], [])
            return result, conf.read_text() if load is None else (conf.read_text(), preset.read_text())

    def test_switch_keeps_other_options(self):
        original = '# comment\noptions cfg80211 ieee80211_regdom=00\noptions mt7996e foo=1\n'
        result, text = self.run_calls(original, 1, 1)
        self.assertEqual(result.stdout, '1\n')
        self.assertEqual(text, original + 'options mt7996e wed_enable=1\n')
        result, text = self.run_calls(text, 0)
        self.assertEqual((result.stdout, text), ('0\n', original))

    def test_the_driver_of_the_tr3000_is_switched(self):
        original = 'options mt7996e foo=1\n'
        result, text = self.run_calls(original, 1, driver='mt7915e')
        self.assertEqual((result.stdout, text), ('1\n', original + 'options mt7915e wed_enable=1\n'))
        result, text = self.run_calls(text, 0, driver='mt7915e')
        self.assertEqual((result.stdout, text), ('0\n', original))

    def test_the_preset_of_the_base_system_is_changed_in_place(self):
        shipped = 'mt7915e wed_enable=Y\n'
        for calls, value, kept in (((), '1\n', shipped), ((0,), '0\n', 'mt7915e wed_enable=0\n'),
                                   ((0, 1), '1\n', 'mt7915e wed_enable=1\n')):
            result, (conf, load) = self.run_calls('# mine\n', *calls, driver='mt7915e', load=shipped)
            self.assertEqual((result.stdout, conf, load), (value, '# mine\n', kept), result.stderr)
        keep = ROOT / 'package/luci-app-tr3600-wed/files/lib/upgrade/keep.d/luci-app-tr3600-wed'
        self.assertEqual(keep.read_text(), '/etc/modules.d/mt7915e\n')

    def test_mixed_line_is_understood(self):
        result, _ = self.run_calls('options mt7996e foo=1 wed_enable=1\n')
        self.assertEqual(result.stdout, '1\n')

    def test_missing_driver_is_an_error(self):
        result, text = self.run_calls('', 1, loaded=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(text, '')


if __name__ == '__main__':
    unittest.main()
