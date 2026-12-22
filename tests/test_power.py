"""Background programs only run while something needs them."""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = (ROOT / 'patches/nas_packages/quickstart-on-demand.patch').read_text()


def added_file(patch, name):
    body = patch.split(f'+++ b/{name}\n', 1)[1].split('\ndiff --git', 1)[0]
    return ''.join(line[1:] + '\n' for line in body.splitlines() if line.startswith(('+', ' ')))


class QuickstartIdle(unittest.TestCase):
    SCRIPT = added_file(PATCH, 'network/services/quickstart/files/idle-exit.sh')

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name in ('bin', 'run', 'etc', 'proc/net', 'proc/7'):
            (self.root / name).mkdir(parents=True)
        self.tool('uci', 'grep -s "^$3=" "$ROOT/config" | sed "s/^[^=]*=//" | grep .')
        self.tool('init', 'echo "$1" >> "$ROOT/stopped"; kill $PPID')
        # The address and the mask, as jsonfilter prints them.
        self.tool('ubus', '[ "$*" != "-S call network.interface.wan status" ] || cat "$ROOT/wan" 2>/dev/null')
        self.tool('jsonfilter', 'cat')
        (self.root / 'proc/net/unix').write_text(f'0: 2 0 10000 0001 01 20 {self.root}/run/http.sock\n')
        (self.root / 'group').write_text('7\n')
        (self.root / 'proc/7/comm').write_text('quickstart\n')
        self.config('network.lan.proto=static')
        script = self.SCRIPT
        for real, fake in (('/var/run/quickstart', 'run'), ('/etc/quickstart', 'etc'), ('/proc/', 'proc/'),
                           ('/etc/init.d/quickstart', 'bin/init')):
            self.assertIn(real, script)
            script = script.replace(real, f'{self.root}/{fake}')
        script = re.sub('(?m)^CGROUP=.*', f'CGROUP={self.root}/group', script)
        self.script = script

    def tool(self, name, body):
        (self.root / 'bin' / name).write_text('#!/bin/sh\n' + body + '\n')
        (self.root / 'bin' / name).chmod(0o755)

    def config(self, *lines):
        (self.root / 'config').write_text('\n'.join(lines) + '\n')

    def run_script(self, *args):
        env = {**os.environ, 'PATH': f'{self.root}/bin:' + os.environ['PATH'], 'ROOT': str(self.root)}
        return subprocess.run(['sh', '-c', self.script, 'idle-exit.sh', *args], env=env, timeout=30).returncode

    def needed(self):
        return self.run_script('needed') == 0

    def conflict(self, lan, wan):
        address, _, mask = lan.partition(' ')
        self.config('network.lan.proto=static', f'network.lan.ipaddr={address}', *([f'network.lan.netmask={mask}'] if mask else []))
        (self.root / 'wan').write_text(wan.replace('/', '\n') + '\n' if wan else '')
        return self.needed()

    def periods(self, *steps):
        """Run one idle period per step, then end the loop unless it stopped quickstart before."""
        for number, step in enumerate(steps, 1):
            (self.root / f'step{number}').write_text(step)
        self.tool('sleep', 'n=$(($(cat "$ROOT/n" 2>/dev/null || echo 0) + 1)); echo $n > "$ROOT/n"\n'
                           '[ -e "$ROOT/step$n" ] || { kill $PPID; exit; }; . "$ROOT/step$n"')
        self.run_script()
        stopped = (self.root / 'stopped').exists()
        return int((self.root / 'n').read_text()) if stopped else None

    def test_plain_router_does_not_need_it(self):
        for name in ('network-audit.json', 'home-layout.json', 'home-layout.json.bak', 'device-profiles.json', 'device-groups.json.lock'):
            (self.root / 'etc' / name).write_text('{"webhook":{"enabled":false,"events":[]}}')
        self.assertFalse(self.needed())

    def test_lan_behind_another_router_needs_it(self):
        for lines in (['network.lan.proto=dhcp'], ['network.lan.proto=static', 'network.lan.gateway=192.168.1.1'],
                      ['network.lan.proto=static', 'network.planb=interface']):
            self.config(*lines)
            self.assertTrue(self.needed(), lines)
        self.config('network.lan.proto=dhcp', 'quickstart.main.disable_dhns=1')
        self.assertFalse(self.needed())

    def test_device_rules_need_it(self):
        (self.root / 'etc/networks/guest').mkdir(parents=True)
        for name, text in (('device-groups.json', '{}'), ('networks/guest/traffic-insights.json', '{}'),
                           ('network-audit.json', '{"webhook":{"enabled":true}}')):
            (self.root / 'etc' / name).write_text(text)
            self.assertTrue(self.needed(), name)
            (self.root / 'etc' / name).unlink()
        self.assertFalse(self.needed())

    def test_wan_on_the_lan_addresses_needs_it(self):
        for lan, wan in (('192.168.10.1/24', '192.168.10.118/24'), ('192.168.10.1 255.255.255.0', '192.168.10.118/24'),
                         ('192.168.10.1/24 10.1.1.1/24', '192.168.10.118/24'), ('10.0.5.1/24', '10.0.9.106/16'),
                         ('10.0.5.1/16', '10.0.9.106/24'), ('192.168.10.1 255.255.254.0', '192.168.11.9/24')):
            self.assertTrue(self.conflict(lan, wan), (lan, wan))

    def test_wan_on_other_addresses_does_not_need_it(self):
        for lan, wan in (('192.168.10.1/24', '192.168.11.118/24'), ('192.168.10.1/24', '192.168.1.10/24'),
                         ('192.168.10.1/25', '192.168.10.200/25'), ('192.168.100.1 255.255.255.0', '192.168.10.118/24'),
                         ('192.168.10.1/24', ''), ('192.168.10.1', '192.168.10.118/24'), ('', '192.168.10.118/24')):
            self.assertFalse(self.conflict(lan, wan), (lan, wan))

    def test_conflict_is_ignored_when_the_helper_is_off(self):
        self.assertTrue(self.conflict('192.168.10.1/24', '192.168.10.118/24'))
        self.config('network.lan.proto=static', 'network.lan.ipaddr=192.168.10.1/24', 'quickstart.main.disable_dhns=1')
        self.assertFalse(self.needed())

    def test_conflict_that_stays_does_not_keep_it_running(self):
        self.assertTrue(self.conflict('192.168.10.1/24', '192.168.10.118/24'))
        self.assertEqual(self.periods(':', ':'), 1)

    def test_stops_after_a_period_without_requests(self):
        used = 'touch "$ROOT/run/used"'
        self.assertEqual(self.periods(used, used, ':', ':'), 3)

    def test_unfinished_work_is_not_interrupted(self):
        mkfs = 'echo mkfs.ext4 > "$ROOT/proc/7/comm"'
        request = 'echo quickstart > "$ROOT/proc/7/comm"; echo "0: 3 0 0 0001 03 21 $ROOT/run/http.sock" > "$ROOT/proc/net/unix"'
        self.assertEqual(self.periods(mkfs, request, ': > "$ROOT/proc/net/unix"', ':'), 3)

    def test_unknown_activity_counts_as_work(self):
        (self.root / 'group').unlink()
        self.assertIsNone(self.periods(':', ':'))


class WanEvents(unittest.TestCase):
    """WAN events reach quickstart, and start it only if it has something to do."""
    SCRIPT = added_file(PATCH, 'network/services/quickstart/files/startdhns.hotplug')

    def calls(self, action, interface='wan', running=False, needed=False):
        with tempfile.TemporaryDirectory() as root:
            script = self.SCRIPT
            for real, fake in (('/var/run/quickstart/local.sock', f'{root}/sock'), ('[ -S ', '[ -e '),
                               ('[ ! -S ', '[ ! -e '), ('/usr/libexec/quickstart/idle-exit.sh', 'check'),
                               ('/etc/init.d/quickstart', 'service'), ('/usr/sbin/quickstart', 'echo')):
                self.assertIn(real, script)
                script = script.replace(real, fake)
            if running:
                Path(root, 'sock').touch()
            # The socket appears a moment after the start.
            script = (f'check() {{ {"true" if needed else "false"}; }}; service() {{ echo "$1"; }}\n'
                      f'sleep() {{ touch "{root}/sock"; }}\n') + script
            result = subprocess.run(['sh', '-c', script], env={**os.environ, 'ACTION': action, 'INTERFACE': interface},
                                    check=True, capture_output=True, text=True, timeout=30)
            return result.stdout.splitlines()

    def test_nothing_to_do_starts_nothing(self):
        for action in ('ifup', 'ifupdate', 'ifdown'):
            self.assertEqual(self.calls(action), [], action)
        self.assertEqual(self.calls('ifup', 'lan', needed=True), [])
        self.assertEqual(self.calls('ifdown', needed=True), [])

    def test_conflict_starts_it_before_the_event(self):
        for action in ('ifup', 'ifupdate'):
            self.assertEqual(self.calls(action, needed=True), ['start', 'ifaceEvent up wan'], action)

    def test_running_service_gets_every_event(self):
        self.assertEqual(self.calls('ifup', running=True), ['ifaceEvent up wan'])
        self.assertEqual(self.calls('ifdown', running=True), ['ifaceEvent down wan'])


class Devices(unittest.TestCase):
    """The init scripts only start their daemon while a matching device is there."""

    def starts(self, patch, folder, files):
        text = (ROOT / 'patches/packages' / patch).read_text()
        guard = re.search(r'(?m)^\+\t(.*\|\| return 0)$', text).group(1)
        with tempfile.TemporaryDirectory() as root:
            for name, content in files.items():
                path = Path(root, name)
                path.parent.mkdir(parents=True)
                path.write_text(content)
            self.assertIn(folder, guard)
            script = 'f() { ' + guard.replace(folder, root) + '\necho start; }; f'
            return subprocess.run(['sh', '-c', script], check=True, capture_output=True, text=True).stdout == 'start\n'

    def test_usbmuxd_needs_an_iphone_or_ipad(self):
        def starts(**products):
            return self.starts('usbmuxd-on-demand.patch', '/sys/bus/usb/devices',
                               {name + '/uevent': f'DEVTYPE=usb_device\nPRODUCT={text}\n' for name, text in products.items()})
        self.assertFalse(starts())
        self.assertFalse(starts(keyboard='5ac/24f/100', modem='19d2/1557/100'))
        self.assertTrue(starts(modem='19d2/1557/100', iphone='5ac/12a8/1602'))

    def test_smartd_needs_a_disk(self):
        def starts(*names):
            return self.starts('smartd-on-demand.patch', '/sys/block', {name + '/size': '1' for name in names})
        self.assertFalse(starts())
        self.assertFalse(starts('mtdblock0', 'ubiblock0_0', 'zram0'))
        self.assertTrue(starts('zram0', 'sda'))


class Patches(unittest.TestCase):
    def test_every_feed_patch_is_applied(self):
        prepare = (ROOT / 'scripts/prepare.py').read_text()
        for folder in (path for path in (ROOT / 'patches').iterdir() if path.is_dir() and path.name != 'wed'):
            self.assertIn(f"'{folder.name}'", prepare)


if __name__ == '__main__':
    unittest.main()
