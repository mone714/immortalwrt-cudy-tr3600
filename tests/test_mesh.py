"""Run the mesh scripts on a fake router: its commands and paths are below a temporary folder.

The scan program needs the ucode interpreter; set UCODE to a command if it is not in PATH.
"""
import atexit
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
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
                    r'|sys/class/net|proc/uptime|sysupgrade\.tgz|tmp/(?:sysinfo|dhcp\.leases|sysupgrade\.tar))')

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
# Perl for those that are called for everything: Python takes several times as long to start.
FAKE_PERL = r'''#!PERL
use strict;
my ($root, $text) = $ENV{MESH_ROOT};
open(my $calls, '>>', "$root/calls") or die;
print $calls join("\037", $0 =~ s{.*/}{}r, @ARGV, "\036", '');
close $calls;
sub load { open(my $input, '<', "$root/$_[0]") or die; local $/; $text = <$input> }
sub token { $text =~ /\G\s*$_[0]\s*/gc }
sub string {
	$text =~ /\G\s*"([^"\\]*(?:\\.[^"\\]*)*)"\s*/gcs or die 'no string in the JSON at ' . pos $text;
	my ($value, %plain) = ($1, n => "\n", t => "\t", r => "\r", b => "\b", f => "\f");
	$value =~ s{\\(?:u(....)|(.))}{ my $char = defined $1 ? chr hex $1 : $plain{$2} // $2; utf8::encode($char); $char }ges;
	return $value;
}
'''.replace('PERL', shutil.which('perl') or '/usr/bin/perl')
# Holds {"config.section": type, "config.section.option": text or list}, once as committed and once with later changes.
FAKE_UCI = FAKE_PERL + r'''
my (%flags, %store);
my $folder;
while (@ARGV and $ARGV[0] =~ /^-/) { my $flag = shift @ARGV; $flag eq '-c' ? $folder = shift @ARGV : $flags{$flag}++ }

# The JSON that Python writes. Each store is a list of the names in their order and a hash of the values.
sub value {
	token('\[') or return string();
	my @items;
	until (token('\]')) { push @items, string(); token(',') }
	return \@items;
}
sub put { my ($data, $key, $value) = @_; push @{$data->[0]}, $key unless exists $data->[1]{$key}; $data->[1]{$key} = $value }
sub drop { my ($data, %gone) = ($_[0], map { $_ => 1 } @_[1 .. $#_]); delete @{$data->[1]}{keys %gone}; $data->[0] = [grep { !$gone{$_} } @{$data->[0]}] }
sub json {
	my $value = shift;
	return '[' . join(', ', map { json($_) } @$value) . ']' if ref $value;
	return '"' . $value =~ s{(["\\\x00-\x1f])}{ sprintf '\u%04x', ord $1 }ger . '"';
}
load('uci.json');
token('\{');
until (token('\}')) {
	my $which = string();
	$store{$which} = [[], {}];
	token(':'); token('\{');
	until (token('\}')) { my $key = string(); token(':'); put($store{$which}, $key, value()); token(',') }
	token(',');
}
# The link to the file of tr3600_mesh, under a name that has no staged changes.
if (defined $folder) {
	die "unexpected folder $folder\n" if $folder ne "$root/usr/lib/tr3600-mesh" or $ARGV[0] ne 'get';
	$ARGV[1] =~ s/^saved\./tr3600_mesh./ or die "unexpected $ARGV[1]\n";
	$store{now} = $store{saved};
}
my $data = $store{now};
my $values = $data->[1];

sub fail { print STDERR "uci: $_[0]\n" unless $flags{'-q'}; exit 1 }
sub sections { my $config = shift; return grep { /^\Q$config\E\.[^.]*\z/ } @{$data->[0]} }
sub below { my ($data, $key) = @_; return grep { $_ eq $key or index($_, "$key.") == 0 } @{$data->[0]} }
sub quoted { return "'" . $_[0] =~ s/'/'\\''/gr . "'" }
sub resolve {
	my ($config, $kind, $place, $rest) = $_[0] =~ /^([^.]*)\.\@(\w[\w-]*)\[(-?\d+)\](.*)\z/s or return $_[0];
	my @found = grep { $values->{$_} eq $kind } sections($config);
	fail('Entry not found') if $place >= @found or $place < -@found;
	return $found[$place] . $rest;
}
sub shown {
	my ($config, $name, @option) = split /\./, $_[0], 3;
	return $_[0] if $flags{'-X'} or $name !~ /^cfg/;
	my $kind = $values->{"$config.$name"};
	my @same = grep { $values->{$_} eq $kind } sections($config);
	my ($place) = grep { $same[$_] eq "$config.$name" } 0 .. $#same;
	return join '.', $config, "\@$kind\[$place]", @option;
}

my $command = shift @ARGV;
# A test may want the script to be killed right before one of its changes.
if (-e "$root/kill-at" and $command !~ /^(?:get|show)$/) {
	load('kill-at');
	my $left = $text - 1;
	open(my $output, '>', "$root/kill-at") or die;
	print $output $left;
	close $output;
	if (!$left) { load('main'); kill 'KILL', $text + 0; exit 1 }
}
# Or it wants to know what each change would have found.
if (-d "$root/moments" and $command !~ /^(?:get|show)$/) {
	my @moments = glob("$root/moments/*");
	open(my $output, '>', sprintf('%s/moments/%03d', $root, scalar @moments)) or die;
	load('uci.json');
	print $output $text;
	close $output;
}
my ($name, $equals, $value) = ($ARGV[0] // '') =~ /^([^=]*)(=?)(.*)\z/s;
my $key = resolve($name);
if ($command eq 'get') {
	fail('Entry not found') unless exists $values->{$key};
	my $found = $values->{$key};
	print ref $found ? join(' ', map { /^\S+\z/ ? $_ : quoted($_) } @$found) : $found, "\n";
} elsif ($command eq 'show') {
	my @found = below($data, $key) or fail('Entry not found');
	for (@found) {
		my $entry = $values->{$_};
		print shown($_), '=', (tr/.// == 1 ? $entry : join ' ', map { quoted($_) } ref $entry ? @$entry : $entry), "\n";
	}
} elsif ($command eq 'set' or $command eq 'add_list') {
	fail('Invalid argument') if !$equals or $key =~ /^([^.]*\.[^.]*)\./ and !exists $values->{$1};
	if ($command eq 'add_list') {
		my $old = $values->{$key} // [];
		put($data, $key, [ref $old ? @$old : $old, $value]);
	} elsif (length $value) {
		put($data, $key, $value);
	} else {
		drop($data, $key);
	}
} elsif ($command eq 'delete') {
	fail('Entry not found') unless exists $values->{$key};
	drop($data, below($data, $key));
} elsif ($command eq 'commit' or $command eq 'revert') {
	if ($command eq 'commit' and -e "$root/commit-fails") {
		load('commit-fails');
		fail('I/O error') if $text eq '' or $text eq $name;
	}
	my ($from, $to) = $command eq 'commit' ? ('now', 'saved') : ('saved', 'now');
	my $mine = sub { $name eq '' or index($_, "$name.") == 0 };
	drop($store{$to}, grep { $mine->() } @{$store{$to}[0]});
	put($store{$to}, $_, $store{$from}[1]{$_}) for grep { $mine->() } @{$store{$from}[0]};
} else {
	die "the fake uci has no $command\n";
}
unless ($command eq 'get' or $command eq 'show') {
	open(my $output, '>', "$root/uci.json.new") or die;
	print $output '{', join(', ', map { my $data = $store{$_}; json($_) . ': {' . join(', ', map { json($_) . ': ' . json($data->[1]{$_}) } @{$data->[0]}) . '}' } sort keys %store), '}';
	close $output;
	rename "$root/uci.json.new", "$root/uci.json";
}
'''
# Answers are kept by "<object> <method>", or by "list <object>" and the like for other commands: text, an exit status or null.
FAKE_UBUS = FAKE_PERL + r'''
while (@ARGV and $ARGV[0] =~ /^-/) { shift @ARGV if $ARGV[0] =~ /^-[ts]$/; shift @ARGV }
my $key = join ' ', (@ARGV and $ARGV[0] eq 'call') ? @ARGV[1, 2] : @ARGV;
load('ubus.json');
token('\{');
until (token('\}')) {
	my $name = string();
	token(':');
	my $answer = $text =~ /\G(null|-?\d+)/gc ? $1 : string();
	token(',');
	next if $name ne $key;
	exit $1 if $answer =~ /^(\d+)\z/;
	print "$answer\n" if $answer ne 'null';
	exit 0;
}
print STDERR "Command failed: Not found\n";
exit 4;
'''
# Only for a host without flock, which macOS is.
FAKE_FLOCK = FAKE_PERL + r'''
use Fcntl ':flock';
die "the fake flock does not know these arguments\n" if "@ARGV" ne '-n 9';
open(my $file, '>&=', 9) or die;
exit !flock($file, LOCK_EX | LOCK_NB);
'''
# Only for a host without hexdump. The scripts use one format.
FAKE_HEXDUMP = FAKE_PYTHON + r'''
if sys.argv[1:] != ['-v', '-e', '/1 "%02x"']:
    sys.exit('the fake hexdump does not know these arguments')
print(sys.stdin.buffer.read().hex(), end='')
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


PROGRAMS = tempfile.TemporaryDirectory()
atexit.register(PROGRAMS.cleanup)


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
        if not shutil.which('hexdump'):
            self.write('bin/hexdump', FAKE_HEXDUMP, 0o755)
        if not shutil.which('flock'):
            self.write('bin/flock', FAKE_FLOCK, 0o755)
        for name in ('iw', 'dbclient', 'logger', 'wifi', 'reboot', 'firstboot', 'reload_config', 'sync', 'sleep'):
            self.tool(name)

    def write(self, path, text, mode=0o644):
        """Put a file on the router."""
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            path.unlink()
        if mode == 0o755 and str(self.root) not in text:
            path.unlink(missing_ok=True)
            path.symlink_to(self.program(text))
            return
        path.write_text(text, encoding='utf-8')
        path.chmod(mode)

    @staticmethod
    def program(text):
        """A file with this program, the same one for all tests: macOS takes long to start one for the first time."""
        path = Path(PROGRAMS.name) / hashlib.sha256(text.encode()).hexdigest()
        if not path.exists():
            path.write_text(text, encoding='utf-8')
            path.chmod(0o755)
        return path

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
        """Add answers of ubus: {'network.wireless status': {...}}. Text is printed as it is, None prints nothing, a number is the exit status."""
        old = json.loads((self.root / 'ubus.json').read_text(encoding='utf-8'))
        # An exit status stays a number, and what looks like one is no answer of ubus.
        texts = {key: value if value is None or isinstance(value, (int, str)) else json.dumps(value) for key, value in answers.items()}
        self.write('ubus.json', json.dumps({**old, **texts}))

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

    def test_daemon_without_its_library_or_a_known_state_fails(self):
        for state in (None, 'nonsense'):
            with self.subTest(state=state):
                self.configure({'tr3600_mesh.node': 'node', **({'tr3600_mesh.node.state': state} if state else {})})
                result = self.run_mesh('daemon')
                self.assertEqual((result.returncode, result.stdout), (1, ''))
                self.assertRegex(result.stderr, f"^tr3600-mesh: .*'{state or ''}'\n$")
        (self.root / 'usr/lib/tr3600-mesh/common.sh').unlink()
        result = self.run_mesh('daemon')
        self.assertEqual((result.returncode, result.stdout), (1, ''))
        self.assertRegex(result.stderr, r'^tr3600-mesh: .*common\.sh.*\n$')

    def test_saved_settings_have_their_link(self):
        # Without it no state is known.
        self.assertIn('\t$(LN) /etc/config/tr3600_mesh $(1)/usr/lib/tr3600-mesh/saved\n', (FILES.parent / 'Makefile').read_text(encoding='utf-8'))
        self.assertIn('uci -q -c /usr/lib/tr3600-mesh get "saved.', (FILES / 'usr/lib/tr3600-mesh/common.sh').read_text(encoding='utf-8'))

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


class FreshState(MeshShell):
    """Whether a router may be found and added. One that somebody uses never may."""
    SESSIONS = (ROOT / 'tests/fixtures/mesh/session-list-luci.json').read_text(encoding='utf-8')
    NODE = {'tr3600_mesh.node': 'node', 'tr3600_mesh.main': 'main'}
    FRESH = {**NODE, 'tr3600_mesh.node.state': 'fresh'}
    NOTES = {'system.cfg04': 'imm_init', 'system.cfg04.anon_mount': '1'}
    WIRELESS = {
        'wireless.radio0': 'wifi-device', 'wireless.radio0.band': '2g', 'wireless.radio0.channel': '1',
        'wireless.default_radio0': 'wifi-iface', 'wireless.default_radio0.device': 'radio0', 'wireless.default_radio0.mode': 'ap',
        'wireless.default_radio0.ssid': "It's a \\ 路由=1; x", 'wireless.default_radio0.encryption': 'none',
        'wireless.radio1': 'wifi-device', 'wireless.radio1.band': '5g', 'wireless.radio1.channel': '36',
        'wireless.default_radio1': 'wifi-iface', 'wireless.default_radio1.device': 'radio1', 'wireless.default_radio1.mode': 'ap',
    }
    MARK = 'dd120254526d313b66726573683b747233303030'

    def setUp(self):
        super().setUp()
        self.write('tmp/sysinfo/board_name', 'cudy,tr3000-v1\n')
        self.configure({**self.FRESH, **self.WIRELESS})
        self.radios('phy0-ap0', 'phy1-ap0')
        self.answer({'service event': None})
        self.sessions(self.SESSIONS.partition('\n}\n')[0] + '\n}\n')

    def radios(self, *names, pending=False):
        """Start the main Wi-Fi of 2.4 and 5 GHz on these interfaces; None is not up."""
        self.answer({'network.wireless status': {f'radio{band}': {'up': bool(name), 'pending': pending, 'interfaces': [
            {'section': f'default_radio{band}', **({'ifname': name} if name else {})}]} for band, name in enumerate(names)}})
        self.answer({f'hostapd.{name} {method}': None for name in names if name for method in ('set_vendor_elements', 'update_beacon')})

    def sessions(self, text):
        self.answer({'session list': text})

    def fresh(self, code):
        return self.run_common(f'. "{self.root}/usr/lib/tr3600-mesh/fresh.sh"\n{code}')

    def ends(self):
        result = self.fresh('fresh_should_end')
        self.assertEqual((result.stdout, result.stderr), ('', ''))
        return result.returncode == 0

    def state(self):
        return self.settings('tr3600_mesh').get('tr3600_mesh.node.state')

    def marks(self):
        """What hostapd was asked: interface, method and the elements."""
        calls = [call[call.index('call') + 1:] for call in self.calls('ubus') if 'call' in call]
        return [(call[0].removeprefix('hostapd.'), call[1], json.loads(call[2])['vendor_elements'] if len(call) > 2 else None)
                for call in calls if call[0].startswith('hostapd.')]

    def events(self):
        return [json.loads(call[4]) for call in self.calls('ubus', 'call', 'service', 'event')]

    def first_boot(self, settings, shadow='root:::0:99999:7:::\n'):
        """Run the first start with these settings, and give the state after it."""
        self.write('uci.json', json.dumps({'saved': settings, 'now': settings}))
        self.write('etc/shadow', shadow)
        # Like /etc/init.d/boot does.
        result = self.execute('-c', f'cd "{self.root}/etc/uci-defaults" && ( . ./95-tr3600-mesh )')
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        return self.state()

    def test_config_less_first_boot_is_fresh(self):
        self.assertEqual(self.first_boot(self.NODE), 'fresh')
        self.assertEqual(self.first_boot({**self.NODE, **self.NOTES}), 'fresh')
        self.assertEqual(self.first_boot({}), 'fresh')
        # Later the notes of this first start would look like an earlier one.
        own = [path.name for path in (FILES / 'etc/uci-defaults').iterdir() if path.name.endswith('-mesh')]
        base = [path.name for path in (ROOT / 'files/etc/uci-defaults').glob('*-tr3600*')]
        self.assertEqual(len(own), 1)
        self.assertIn('99-tr3600', base)
        self.assertLess(own[0], min(base))

    def test_kept_settings_upgrade_is_not_fresh(self):
        for note in ('tr3600_doh', 'lang'):
            self.assertEqual(self.first_boot({**self.NODE, **self.NOTES, f'system.cfg04.{note}': '1'}), 'standalone', note)
        for shadow in ('root:$5$salt$hash:1:0:99999:7:::\n', 'root:!:0:0:99999:7:::\n', 'daemon:*:0:0:99999:7:::\n', ''):
            self.assertEqual(self.first_boot(self.NODE, shadow), 'standalone', shadow)

    def test_settings_kept_from_any_other_firmware_are_not_fresh(self):
        for archive in ('sysupgrade.tgz', 'tmp/sysupgrade.tar'):
            self.write(archive, '')
            self.assertEqual(self.first_boot(self.NODE), 'standalone', archive)
            (self.root / archive).unlink()

    def test_a_known_state_stays(self):
        satellite = {'tr3600_mesh.020000000001': 'satellite', 'tr3600_mesh.020000000001.name': 'x'}
        for archive in (False, True):
            if archive:
                self.write('sysupgrade.tgz', '')
            for state, more in (('standalone', {}), ('standalone', satellite), ('joining', {}), ('satellite', {})):
                for shadow in ('root:::0:99999:7:::\n', 'root:x:1:0:99999:7:::\n'):
                    settings = {**self.NODE, **more, 'tr3600_mesh.node.state': state}
                    self.assertEqual(self.first_boot(settings, shadow), state)
                    self.assertEqual(self.settings(), settings)

    def test_fresh_does_not_survive_an_upgrade_with_kept_settings(self):
        # Somebody was logged in to start it, if only over SSH.
        self.assertEqual(self.first_boot(self.FRESH), 'fresh')
        for archive in ('sysupgrade.tgz', 'tmp/sysupgrade.tar'):
            self.write(archive, '')
            self.assertEqual(self.first_boot(self.FRESH), 'standalone', archive)
            (self.root / archive).unlink()

    def test_an_ssh_key_prevents_and_ends_fresh(self):
        for keys, used in (('', False), ('\n  \n# ssh-ed25519 AAAA old\n \t# x\n', False), ('# mine\nssh-ed25519 AAAA me\n', True),
                           ('  ssh-rsa AAAA', True)):
            with self.subTest(keys=keys):
                self.write('etc/dropbear/authorized_keys', keys)
                self.assertEqual(self.first_boot(self.NODE), 'standalone' if used else 'fresh')
                self.assertEqual(self.ends(), used)

    def test_usteer_runs_only_in_a_mesh(self):
        self.write('etc/init.d/usteer', FAKE_SHELL, 0o755)
        satellite = {'tr3600_mesh.020000000001': 'satellite', 'tr3600_mesh.020000000001.name': '客厅'}
        for state, more, expected in ((None, {}, 1), ('fresh', {}, 1), ('standalone', {}, 1), ('joining', {}, 1),
                                      ('standalone', satellite, 0), ('satellite', {}, 0)):
            with self.subTest(state=state, more=more):
                self.write('calls', '')
                self.first_boot({**self.NODE, **more, **({'tr3600_mesh.node.state': state} if state else {})})
                self.assertEqual(self.calls('usteer'), [['usteer', 'disable']] * expected)

    def test_untouched_router_stays_fresh(self):
        self.assertFalse(self.ends())

    def test_password_ends_fresh(self):
        self.write('etc/shadow', 'root:$5$salt$hash:1:0:99999:7:::\n')
        self.assertTrue(self.ends())
        (self.root / 'etc/shadow').unlink()
        self.assertTrue(self.ends())

    def test_web_login_ends_fresh(self):
        self.sessions(self.SESSIONS)
        self.assertTrue(self.ends())

    def test_ssh_or_rpc_session_without_token_does_not_end_fresh(self):
        self.sessions('\n}\n'.join(self.SESSIONS.split('\n}\n')[:2]) + '\n}\n')
        self.assertFalse(self.ends())

    def test_daemon_ends_fresh_as_soon_as_the_router_is_used(self):
        # Setting a password during the third pause.
        self.tool('sleep', 'echo >> "$MESH_ROOT/pauses"\n[ "$(wc -l < "$MESH_ROOT/pauses")" -lt 3 ] || echo "root:x:1::::::" > "$MESH_ROOT/etc/shadow"')
        result = self.run_mesh('daemon')
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        self.assertEqual(self.state(), 'standalone')
        on = [(name, 'set_vendor_elements', self.MARK) for name in ('phy0-ap0', 'phy1-ap0')]
        self.assertEqual(self.marks()[:-4], on * 3)

    def test_daemon_checks_before_it_advertises(self):
        self.sessions(self.SESSIONS)
        self.assertEqual(self.run_mesh('daemon').returncode, 0)
        self.assertEqual(self.state(), 'standalone')
        self.assertNotIn(self.MARK, [mark for _, _, mark in self.marks()])

    def test_ending_that_cannot_be_saved_is_tried_again(self):
        self.write('etc/shadow', 'root:x:1::::::\n')
        self.write('commit-fails', '')
        self.assertNotEqual(self.run_mesh('daemon').returncode, 0)
        # The mark is gone all the same, and the next run must still see a router that is fresh.
        self.assertIn(('phy1-ap0', 'set_vendor_elements', ''), self.marks())
        self.assertEqual(self.run_common('mesh_state').stdout, 'fresh\n')
        (self.root / 'commit-fails').unlink()
        self.assertEqual(self.run_mesh('daemon').returncode, 0)
        self.assertEqual(self.state(), 'standalone')

    def test_advertise_sets_and_clears_both_bands(self):
        for command, expected in (
                ('on', [(name, 'set_vendor_elements', self.MARK) for name in ('phy0-ap0', 'phy1-ap0')]),
                ('off', [call for name in ('phy0-ap0', 'phy1-ap0') for call in ((name, 'set_vendor_elements', ''), (name, 'update_beacon', None))])):
            self.write('calls', '')
            result = self.run_mesh('advertise', command)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
            self.assertEqual(self.marks(), expected)
            self.assertEqual(self.calls('wifi') + self.calls('reload_config'), [])
        self.assertEqual(self.settings('wireless'), self.WIRELESS)

    def test_advertise_skips_a_band_that_is_not_up(self):
        self.radios(None, 'phy1-ap0')
        result = self.run_mesh('advertise', 'on')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(self.marks(), [('phy1-ap0', 'set_vendor_elements', self.MARK)])
        # netifd knows the interface before hostapd answers for it.
        self.radios('phy7-ap0', 'phy1-ap0')
        answers = json.loads((self.root / 'ubus.json').read_text())
        self.write('ubus.json', json.dumps({key: value for key, value in answers.items() if 'phy7' not in key}))
        for command in ('on', 'off'):
            result = self.run_mesh('advertise', command)
            self.assertEqual((result.returncode, result.stderr), (0, ''))

    def test_only_a_fresh_router_advertises(self):
        for state in ('standalone', 'joining', 'satellite'):
            self.configure({'tr3600_mesh.node.state': state})
            self.assertNotEqual(self.run_mesh('advertise', 'on').returncode, 0)
        self.assertNotEqual(self.run_mesh('advertise', 'maybe').returncode, 0)
        self.assertEqual(self.marks(), [])

    def test_ending_fresh_leaves_wireless_as_it_was(self):
        shown = lambda: self.execute('-c', 'uci show wireless').stdout
        before = shown()
        self.assertEqual(self.fresh('fresh_end').returncode, 0)
        self.assertEqual((self.state(), shown(), self.settings('wireless')), ('standalone', before, self.WIRELESS))
        self.assertEqual(self.calls('wifi'), [])
        # The init script hears of the new state only from this. reload_config would reload other services too.
        self.assertEqual(self.events(), [{'type': 'config.change', 'data': {'package': 'tr3600_mesh'}}])
        self.assertEqual(self.calls('reload_config'), [])

    def test_clearing_the_mark_fails_only_if_it_may_still_be_there(self):
        self.assertEqual(self.run_mesh('advertise', 'off').returncode, 0)
        for method in ('set_vendor_elements', 'update_beacon'):
            self.radios('phy0-ap0', 'phy1-ap0')
            self.answer({f'hostapd.phy0-ap0 {method}': 7})
            self.write('calls', '')
            self.assertNotEqual(self.run_mesh('advertise', 'off').returncode, 0, method)
            self.assertIn(('phy1-ap0', 'update_beacon', None), self.marks())
        self.radios(None, None)
        self.assertEqual(self.run_mesh('advertise', 'off').returncode, 0)
        # While netifd sets a radio up again, hostapd may still run the interface as it was.
        self.radios(None, None, pending=True)
        self.assertNotEqual(self.run_mesh('advertise', 'off').returncode, 0)

    def test_clearing_the_mark_is_tried_again(self):
        good = (self.root / 'ubus.json').read_text()
        self.answer({'hostapd.phy1-ap0 set_vendor_elements': 7})
        self.write('good.json', good)
        self.tool('sleep', 'uci -q get tr3600_mesh.node.state >> "$MESH_ROOT/states"\ncp "$MESH_ROOT/good.json" "$MESH_ROOT/ubus.json"')
        result = self.fresh('fresh_end')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(len(self.calls('sleep')), 1)
        self.assertEqual(self.marks()[-2:], [('phy1-ap0', 'set_vendor_elements', ''), ('phy1-ap0', 'update_beacon', None)])
        self.assertEqual((self.root / 'states').read_text(), 'standalone\n')

    def test_a_mark_that_stays_does_not_keep_the_router_fresh(self):
        self.answer({'hostapd.phy1-ap0 set_vendor_elements': 7})
        result = self.fresh('fresh_end')
        self.assertEqual((result.returncode, self.state(), len(self.events())), (0, 'standalone', 1))
        self.assertIn('mark', result.stderr)
        self.assertEqual(len(self.calls('sleep')), 4)

    def test_service_instances(self):
        init = self.root / 'etc/init.d/tr3600-mesh'
        script = 'procd_open_instance() { echo "open $*"; }; procd_set_param() { echo "$*"; }; procd_close_instance() { :; }\n' \
                 'procd_add_reload_trigger() { echo "$*"; }\n' f'. "{init}"\n'
        satellite = {'tr3600_mesh.020000000001': 'satellite'}
        for state, more, expected in (('fresh', {}, ['daemon']), ('standalone', {}, []), ('standalone', satellite, ['daemon', 'radar']),
                                      ('joining', {}, ['daemon']), ('satellite', {}, ['daemon']), (None, {}, [])):
            with self.subTest(state=state, more=more):
                settings = {**self.NODE, **more, **({'tr3600_mesh.node.state': state} if state else {})}
                self.write('uci.json', json.dumps({'saved': settings, 'now': settings}))
                result = self.execute('-c', script + 'start_service')
                self.assertEqual((result.returncode, result.stderr), (0, ''))
                lines = result.stdout.splitlines()
                self.assertEqual([line for line in lines if line.startswith('open')], [f'open {name}' for name in expected])
                self.assertEqual([line for line in lines if line.startswith('command')],
                                 [f'command {self.root}/usr/libexec/tr3600-mesh {name}' for name in expected])
                # A daemon that procd gives up on could not end the state any more.
                self.assertEqual(lines.count('respawn 3600 5 0'), len(expected))
        self.assertEqual(self.execute('-c', script + 'service_triggers').stdout, 'tr3600_mesh wireless\n')
        self.assertIn('START=99\n', init.read_text())


# Time passes only while a script sleeps, twenty times as fast. The hook runs with the uptime in $now.
# In a round of WPS it really waits for the listener: first until it runs, later until it has told its event.
SLEEP = r"""
run=$MESH_ROOT/var/run/tr3600-mesh
if [ -e "$run/credentials" ]; then
	step=listening
	[ ! -e "$MESH_ROOT/slept" ] || step=told
	until [ -e "$MESH_ROOT/$step" ]; do /bin/sleep 0.02; done
	: > "$MESH_ROOT/slept"
elif [ -e "$MESH_ROOT/listening" ]; then
	rm -f "$MESH_ROOT/listening" "$MESH_ROOT/slept" "$MESH_ROOT/told"
fi
read -r now rest < "$MESH_ROOT/proc/uptime"
now=$((${now%%.*} + $1 * 20))
echo "$now.25 9.00" > "$MESH_ROOT/proc/uptime.$$"
mv "$MESH_ROOT/proc/uptime.$$" "$MESH_ROOT/proc/uptime"
[ ! -e "$MESH_ROOT/hook" ] || . "$MESH_ROOT/hook"
"""
# Listens until it is killed, and prints the next of the files event1, event2... once WPS has started.
LISTEN = r"""#!/bin/sh
case " $* " in *" listen "*) ;; *) exec "$MESH_ROOT/bin/python/ubus" "$@" ;; esac
printf '%s\037' ubus "$@" "$(printf '\036')" >> "$MESH_ROOT/calls"
echo $$ >> "$MESH_ROOT/listeners"
: > "$MESH_ROOT/listening"
event="$MESH_ROOT/event$(($(wc -l < "$MESH_ROOT/listeners")))"
until tail -n 1 "$MESH_ROOT/calls" | grep -q wps_start; do /bin/sleep 0.02; done
[ ! -e "$event" ] || cat "$event"
: > "$MESH_ROOT/told"
exec /bin/sleep 50
"""


class Satellite(MeshShell):
    """From an invitation to an access point of the main router, and back."""
    OWN, OTHER = (':'.join(['02', '00', '00', '00', '00', end]) for end in ('0a', '0b'))
    TOKEN = '0a1b2c3d'
    SERVICES = 'openclash tr3600-failover quickstart startdhns ddns adguardhome https-dns-proxy tailscale tailscale-settings zerotier odhcpd'.split()
    ODD = ('a b ', '"q\'', 'k=v;w', 'back\\slash\\n', '中文网络', '$(x) `y` %s')
    KEY = 'ssh-ed25519 AAAA+/= root@main'
    ROUTER = {
        'tr3600_mesh.node': 'node', 'tr3600_mesh.main': 'main', 'tr3600_mesh.node.state': 'fresh',
        'wireless.radio0': 'wifi-device', 'wireless.radio0.band': '2g', 'wireless.radio1': 'wifi-device', 'wireless.radio1.band': '5g',
        'wireless.default_radio0': 'wifi-iface', 'wireless.default_radio0.device': 'radio0', 'wireless.default_radio0.mode': 'ap',
        'wireless.default_radio1': 'wifi-iface', 'wireless.default_radio1.device': 'radio1', 'wireless.default_radio1.mode': 'ap',
        'network.cfg010f15': 'device', 'network.cfg010f15.name': 'br-lan', 'network.cfg010f15.type': 'bridge', 'network.cfg010f15.ports': ['eth1'],
        'network.lan': 'interface', 'network.lan.device': 'br-lan', 'network.lan.proto': 'static', 'network.lan.ipaddr': ['192.0.2.1/24'],
        'network.lan.ip6assign': '60',
        'network.wan': 'interface', 'network.wan.device': 'eth0', 'network.wan.proto': 'dhcp',
        'network.wan6': 'interface', 'network.wan6.device': 'eth0', 'network.wan6.proto': 'dhcpv6',
        'dhcp.lan': 'dhcp', 'dhcp.lan.interface': 'lan', 'dhcp.lan.dhcpv6': 'server', 'dhcp.lan.ra': 'server',
        'system.cfg01e48a': 'system', 'system.cfg01e48a.hostname': 'ImmortalWrt', 'usteer.cfg01': 'usteer', 'usteer.cfg01.network': 'wan',
    }

    def setUp(self):
        super().setUp()
        self.write('tmp/sysinfo/board_name', 'cudy,tr3000-v1\n')
        self.write('proc/uptime', '1000.25 9.00\n')
        self.write('epoch', '1700000000\n')
        self.tool('date', 'cat "$MESH_ROOT/epoch"')
        self.tool('sleep', SLEEP)
        (self.root / 'bin/python').mkdir()
        (self.root / 'bin/ubus').rename(self.root / 'bin/python/ubus')
        self.write('bin/ubus', LISTEN, 0o755)
        self.configure(self.ROUTER)
        self.radio()
        self.answer({'session list': '{"ubus_rpc_session":"0","data":{}}', 'service event': None, 'wpa_supplicant.phy1-sta0 wps_start': None,
                     **{f'hostapd.phy{n}-ap0 {method}': None for n in (0, 1) for method in ('set_vendor_elements', 'update_beacon')}})
        for n, address in ((0, self.OTHER), (1, self.OWN)):
            self.write(f'sys/class/net/phy{n}-ap0/address', address + '\n')
        self.addCleanup(self.stop_listeners)

    def stop_listeners(self):
        for pid in self.listeners():
            os.kill(pid, signal.SIGKILL)

    def listeners(self):
        """Those that still run."""
        path = self.root / 'listeners'
        pids = [int(line) for line in path.read_text().split()] if path.exists() else []
        return [pid for pid in pids if subprocess.run(['ps', '-p', str(pid)], capture_output=True).returncode == 0]

    def radio(self, *, pending=False, sta='phy1-sta0'):
        self.answer({'network.wireless status': {
            'radio0': {'up': True, 'pending': False, 'interfaces': [{'section': 'default_radio0', 'ifname': 'phy0-ap0'}]},
            'radio1': {'up': True, 'pending': pending, 'interfaces': [{'section': 'default_radio1', 'ifname': 'phy1-ap0'},
                                                                      *([{'section': 'mesh_bh_sta', 'ifname': sta}] if sta else [])]}}})

    def off(self):
        """Only the backhaul runs, as while joining."""
        self.answer({'network.wireless status': {
            'radio0': {'up': True, 'pending': False, 'interfaces': []},
            'radio1': {'up': True, 'pending': False, 'interfaces': [{'section': 'mesh_bh_sta', 'ifname': 'phy1-sta0'}]}}})

    def replace(self, settings):
        self.write('uci.json', json.dumps({'saved': settings, 'now': settings}))

    def joining(self, credentials=False, since='1700000000'):
        """As satellite_convert leaves it, some time ago."""
        self.configure({'tr3600_mesh.node.state': 'joining', 'tr3600_mesh.node.joining_since': since, 'tr3600_mesh.node.bssid': self.OWN,
                        'wireless.default_radio0.disabled': '1', 'wireless.default_radio1.disabled': '1', 'wireless.mesh_bh_sta': 'wifi-iface',
                        'wireless.mesh_bh_sta.device': 'radio1', 'wireless.mesh_bh_sta.mode': 'sta', 'wireless.mesh_bh_sta.encryption': 'wps',
                        'wireless.mesh_bh_sta.multi_ap': '1',
                        **({'wireless.mesh_bh_sta.ssid': 'x', 'wireless.mesh_bh_sta.key': 'y' * 63} if credentials else {})})

    def note(self, name, text):
        self.write(f'var/run/tr3600-mesh/{name}', text)

    def hook(self, code):
        """Shell to run whenever a script sleeps."""
        self.write('hook', code + '\n')

    def functions(self, code, *args, stdin='', replaced=''):
        libraries = ''.join(f'. "{self.root}/usr/lib/tr3600-mesh/{name}.sh"\n' for name in ('fresh', 'satellite'))
        return self.run_common(libraries + replaced + '\n' + code, *args, stdin=stdin)

    def option(self, name):
        return self.settings().get(name)

    def state(self):
        return self.option('tr3600_mesh.node.state')

    def resets(self):
        return self.calls('firstboot') + self.calls('reboot')

    def wps(self):
        """The calls that are about WPS: listen or start."""
        return ['listen' if 'listen' in call else 'start' for call in self.calls('ubus') if 'listen' in call or 'wps_start' in call]

    def event(self, number, *credentials):
        """What the listener hears in this round."""
        self.write(f'event{number}', ''.join(json.dumps({'wps_credentials': item}, ensure_ascii=False) + '\n' for item in credentials))

    def credentials(self, **changes):
        return {'encryption': 'psk2', 'ssid': 'TR-MESH-0a1b2c', 'key': 'k' * 63, 'ifname': 'phy1-sta0', **changes}

    def invite(self, *payloads):
        """Let every scan find these."""
        self.write('scan', ''.join(f'{self.OTHER}\t-50\t{payload}\n' for payload in payloads))
        self.write('usr/libexec/tr3600-mesh-scan', FAKE_SHELL + 'cat "$MESH_ROOT/scan"\n[ ! -e "$MESH_ROOT/during-scan" ] || . "$MESH_ROOT/during-scan"\n', 0o755)

    def payload(self, **changes):
        band = {'ssid': 'Home', 'encryption': 'psk2', 'key': 'password', 'hidden': '0'}
        values = {'version': '1', 'main_id': '020000000001', 'main_name': '客厅', 'main_pubkey': self.KEY, 'hostname': 'cudy-tr3000-000a',
                  'root_hash': '$5$salt/.$ha/sh.', 'country': 'CN', 'backhaul_ssid': 'TR-MESH-0a1b2c', 'backhaul_key': 'b' * 63,
                  **{f'fh_{name}_{key}': value for name in ('2g', '5g') for key, value in band.items()}}
        return ''.join(f'{key}={value}\n' for key, value in {**values, **changes}.items() if value is not None)

    def apply(self, payload):
        """Send settings, and do the reload that the daemon does later."""
        result = self.run_mesh('apply', stdin=payload)
        if result.returncode == 0:
            reloaded = self.functions('satellite_reload')
            self.assertEqual((reloaded.returncode, reloaded.stdout, reloaded.stderr), (0, '', ''))
        return result

    def pending(self):
        return sorted(path.name for path in (self.root / 'var/run/tr3600-mesh').glob('reload*'))

    # The invitation

    def loop(self):
        """Run the loop of a fresh router for some rounds; the invitations it accepts."""
        self.hook('[ $now -lt 1300 ] || echo "root:x:1::::::" > "$MESH_ROOT/etc/shadow"')
        result = self.functions('fresh_loop', replaced='fresh_join() { echo "$1 $2"; uci set tr3600_mesh.node.state=joining; uci commit tr3600_mesh; }')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return result.stdout.splitlines()

    def test_only_the_named_fresh_router_joins(self):
        self.invite(f'1;invite;{self.OTHER};{self.TOKEN};CN', '1;fresh;tr3600')
        self.assertEqual(self.loop(), [])
        self.assertEqual(self.state(), 'standalone')
        # Every second round only, as it takes the radio off its channel.
        self.assertEqual(self.calls('tr3600-mesh-scan'), [['tr3600-mesh-scan', 'phy1-ap0']] * 2)
        self.write('etc/shadow', 'root:::0:99999:7:::\n')
        self.replace(self.ROUTER)
        self.invite(f'1;invite;{self.OTHER};{self.TOKEN};CN', f'1;invite;{self.OWN};{self.TOKEN};CN', f'1;invite;{self.OWN};ffffffff;DE')
        self.assertEqual(self.loop(), [f'{self.TOKEN} CN'])
        self.write('etc/shadow', 'root:::0:99999:7:::\n')
        self.write('calls', '')
        for state in ('standalone', 'satellite'):
            self.replace({**self.ROUTER, 'tr3600_mesh.node.state': state})
            self.hook('uci set tr3600_mesh.node.state=x; uci commit tr3600_mesh')
            self.run_mesh('daemon')
            self.assertEqual(self.calls('tr3600-mesh-scan'), [])

    def test_an_invitation_must_be_exact(self):
        bad = [f'1;invite;{self.OWN};{rest}' for rest in ('', self.TOKEN, f'{self.TOKEN};', '0a1b2c3;CN', '0a1b2c3d4;CN', '0A1B2C3D;CN', '0a1b2c3g;CN', ';CN',
               f'{self.TOKEN};cn', f'{self.TOKEN};CHN', f'{self.TOKEN};C1', f'{self.TOKEN};0', f'{self.TOKEN};CN;', f'{self.TOKEN};CN;x', f'{self.TOKEN};$(', '*;CN')]
        bad += [f'2;invite;{self.OWN};{self.TOKEN};CN', f'1;invite;*;{self.TOKEN};CN', f'x1;invite;{self.OWN};{self.TOKEN};CN', f'1;invite;;{self.TOKEN};CN']
        self.invite(*bad)
        self.assertEqual(self.functions('fresh_invitation').stdout, '')
        for country in ('00', 'DE'):
            self.invite(*bad, f'1;invite;{self.OWN};{self.TOKEN};{country}')
            self.assertEqual(self.functions('fresh_invitation').stdout, f'{self.TOKEN} {country}\n')

    def test_a_login_during_the_scan_wins(self):
        self.invite(f'1;invite;{self.OWN};{self.TOKEN};CN')
        self.write('during-scan', 'echo "root:x:1::::::" > "$MESH_ROOT/etc/shadow"\n')
        self.assertEqual(self.loop(), [])
        self.assertEqual(self.state(), 'standalone')

    # Becoming an access point

    def convert(self, country='CN'):
        result = self.functions('satellite_convert "$1" "$2"', self.TOKEN, country)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))

    def test_convert_makes_an_access_point(self):
        for name in self.SERVICES + ['dnsmasq', 'ustpd']:
            self.write(f'etc/init.d/{name}', FAKE_SHELL, 0o755)
        (self.root / 'etc/init.d/zerotier').unlink()
        self.convert()
        after = self.settings()
        expected = {
            'network.lan.proto': 'dhcp', 'network.lan.hostname': 'meshjoin-' + self.TOKEN, 'network.lan.ipaddr': None, 'network.lan.ip6assign': None,
            'network.cfg010f15.ports': ['eth1', 'eth0'], 'network.cfg010f15.stp': '1',
            'dhcp.lan.ignore': '1', 'dhcp.lan.dhcpv6': 'disabled', 'dhcp.lan.ra': 'disabled',
            'wireless.radio0.country': 'CN', 'wireless.radio1.country': 'CN', 'wireless.radio0.background_radar': None, 'wireless.radio1.background_radar': '1',
            'tr3600_mesh.node.state': 'joining', 'tr3600_mesh.node.joining_since': '1700000000', 'tr3600_mesh.node.bssid': self.OWN}
        self.assertEqual({key: after.get(key) for key in expected}, expected)
        self.assertEqual({key: value for key, value in after.items() if key.startswith('wireless.mesh_bh_sta')}, {
            'wireless.mesh_bh_sta': 'wifi-iface', 'wireless.mesh_bh_sta.device': 'radio1', 'wireless.mesh_bh_sta.mode': 'sta',
            'wireless.mesh_bh_sta.network': 'lan', 'wireless.mesh_bh_sta.multi_ap': '1', 'wireless.mesh_bh_sta.encryption': 'wps'})
        self.assertEqual([key for key in after if key.startswith('network.wan')], [])
        for name in self.SERVICES:
            self.assertEqual(self.calls(name), [] if name == 'zerotier' else [[name, 'disable'], [name, 'stop']])
        self.assertEqual(self.calls('dnsmasq') + self.calls('ustpd'), [])

    def test_no_wifi_of_its_own_while_joining(self):
        # It has no password yet, and is a part of the LAN of the main router.
        self.configure({'wireless.guest': 'wifi-iface', 'wireless.guest.device': 'radio0', 'wireless.guest.mode': 'ap',
                        'wireless.plain': 'wifi-iface', 'wireless.plain.device': 'radio1',
                        'wireless.off': 'wifi-iface', 'wireless.off.device': 'radio1', 'wireless.off.mode': 'ap', 'wireless.off.disabled': '1'})
        self.convert()
        disabled = lambda: {key.split('.')[1] for key, value in self.settings('wireless').items() if key.endswith('.disabled') and value == '1'}
        self.assertEqual(disabled(), {'default_radio0', 'default_radio1', 'guest', 'plain', 'off'})
        # netifd does not list them now. Neither a new daemon nor the settings need them.
        self.off()
        self.note('deadline', '9999')
        self.event(1, self.credentials())
        self.hook('[ -z "$(uci -q get wireless.mesh_bh_sta.ssid)" ] || { uci set tr3600_mesh.node.state=satellite; uci commit tr3600_mesh; }')
        result = self.run_mesh('daemon')
        self.assertEqual((result.returncode, result.stderr, self.resets()), (0, '', []))
        self.assertEqual(self.apply(self.payload()).returncode, 0)
        self.assertEqual(disabled(), {'guest', 'plain', 'off'})
        # Until Wi-Fi is up again, the report still says which router this is.
        self.assertEqual(self.report()['id'], self.OWN.replace(':', ''))

    def test_convert_keeps_the_country_if_the_main_router_has_none(self):
        self.convert('00')
        self.assertEqual([key for key in self.settings('wireless') if key.endswith('.country')], [])

    def test_convert_can_be_repeated_after_an_interruption(self):
        self.convert()
        whole = self.settings()
        self.replace(self.ROUTER)
        steps = len([call for call in self.calls('uci') if {'set', 'add_list', 'delete', 'commit'} & set(call)])
        # Kill it right before a change, and start again with what was staged and saved.
        self.assertGreater(steps, 25)
        for last in [2, 3, *range(6, steps + 1, 7)]:
            with self.subTest(last=last):
                self.replace(self.ROUTER)
                self.write('kill-at', str(last))
                killed = self.functions('echo $$ > "$MESH_ROOT/main"\nsatellite_convert "$1" CN', self.TOKEN)
                self.assertEqual(killed.returncode, -9)
                self.convert()
                self.assertEqual(self.settings(), whole)

    def test_a_router_without_the_needed_parts_stays_fresh(self):
        for missing in ('wireless.radio1.band', 'network.cfg010f15.type'):
            settings = {key: value for key, value in self.ROUTER.items() if key != missing}
            self.replace(settings)
            result = self.functions('fresh_join "$1" CN', self.TOKEN)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.settings(), settings)
            self.assertEqual(self.calls('reload_config') + self.resets(), [])
            self.assertFalse((self.root / 'var/run/tr3600-mesh/convert').exists())

    def test_the_whole_way_from_the_invitation(self):
        self.invite(f'1;invite;{self.OWN};{self.TOKEN};CN')
        self.event(1, self.credentials())
        self.hook('[ -z "$(uci -q get wireless.mesh_bh_sta.ssid)" ] || { uci set tr3600_mesh.node.state=satellite; uci commit tr3600_mesh; }')
        result = self.run_mesh('daemon')
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        self.assertEqual(self.option('wireless.mesh_bh_sta.ssid'), 'TR-MESH-0a1b2c')
        steps = [call[0] for call in self.calls() if call[0] in ('reload_config', 'wifi') or 'listen' in call]
        self.assertEqual(steps, ['reload_config', 'ubus', 'wifi'])
        # The mark is gone before anything else happens.
        names = [' '.join(call) for call in self.calls()]
        self.assertLess(max(n for n, call in enumerate(names) if 'update_beacon' in call), min(n for n, call in enumerate(names) if 'state=joining' in call))
        self.assertEqual((self.resets(), self.listeners()), ([], []))
        self.assertEqual(list((self.root / 'var/run/tr3600-mesh').iterdir()), [])

    # The backhaul

    def test_credentials_connect_the_backhaul(self):
        for ssid, key in (self.ODD[1:3], self.ODD[3:5], self.ODD[-1::-5]):
            key += '12345678'
            with self.subTest(ssid=ssid, key=key):
                self.stop_listeners()
                for name in ('listeners', 'listening', 'slept', 'told'):
                    (self.root / name).unlink(missing_ok=True)
                self.write('calls', '')
                self.replace(self.ROUTER)
                self.joining()
                self.note('deadline', '9999')
                self.event(1, self.credentials(ifname='phy0-sta0', ssid='wrong'), self.credentials(ssid=None), self.credentials(key=None),
                           self.credentials(ssid='two\nlines'), self.credentials(encryption='none'), self.credentials(ssid=ssid, key=key), self.credentials(ssid='late'))
                result = self.functions('satellite_pair')
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
                self.assertEqual({name: self.option('wireless.mesh_bh_sta.' + name) for name in ('ssid', 'key', 'encryption', 'wds', 'multi_ap')},
                                 {'ssid': ssid, 'key': key, 'encryption': 'psk2', 'wds': '1', 'multi_ap': '1'})
                self.assertEqual(self.wps(), ['listen', 'start'])
                self.assertEqual([call[-1] for call in self.calls('ubus') if 'wps_start' in call], ['{"multi_ap":true}'])
                self.assertEqual(self.calls('wifi'), [['wifi', 'reload']])
                self.assertEqual(self.listeners(), [])

    def test_wps_without_an_event_starts_again(self):
        self.joining()
        self.note('deadline', '9999')
        self.event(1, self.credentials(ifname='other'), {})
        self.event(2, self.credentials())
        self.hook('[ -z "$(uci -q get wireless.mesh_bh_sta.ssid)" ] || { uci set tr3600_mesh.node.state=satellite; uci commit tr3600_mesh; }')
        self.assertEqual(self.functions('fresh_continue').returncode, 0)
        self.assertEqual(self.wps(), ['listen', 'start'] * 2)
        self.assertEqual((self.option('wireless.mesh_bh_sta.key'), self.listeners(), self.resets()), ('k' * 63, [], []))

    def test_wps_waits_for_the_interface(self):
        self.joining()
        for state in ({'sta': None}, {'pending': True}):
            self.radio(**state)
            self.assertNotEqual(self.functions('satellite_pair').returncode, 0)
            self.assertEqual(self.wps(), [])
        self.radio(sta='phy9-sta0')
        self.assertNotEqual(self.functions('satellite_pair').returncode, 0)
        self.assertEqual((self.wps(), self.listeners()), (['listen', 'start'], []))

    def test_a_daemon_that_is_stopped_leaves_no_listener(self):
        self.joining()
        self.note('deadline', '99999')
        env = {**os.environ, 'PATH': f"{self.root}/bin:{os.environ['PATH']}", 'MESH_ROOT': str(self.root)}
        # Time stands still here, so that the round does not end by itself.
        self.tool('sleep', '/bin/sleep 0.1')
        with subprocess.Popen(['sh', str(self.root / 'usr/libexec/tr3600-mesh'), 'daemon'], env=env) as daemon:
            deadline = time.time() + 20
            while 'start' not in self.wps() and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(len(self.listeners()), 1)
            daemon.send_signal(signal.SIGTERM)
            self.assertNotEqual(daemon.wait(20), 0)
        self.assertEqual((self.listeners(), self.state(), self.resets()), ([], 'joining', []))

    # Time

    def test_join_times_out_to_factory(self):
        for credentials in (False, True):
            with self.subTest(credentials=credentials):
                self.write('calls', '')
                self.write('proc/uptime', '1000.25 9.00\n')
                self.replace(self.ROUTER)
                self.joining(credentials)
                self.note('deadline', '1300')
                result = self.functions('fresh_continue')
                self.assertEqual((result.returncode, result.stdout), (0, ''))
                self.assertIn('resetting', result.stderr)
                self.assertEqual(self.resets(), [['firstboot', '-y'], ['reboot']])
                self.assertEqual(self.listeners(), [])
                self.assertLess(float((self.root / 'proc/uptime').read_text().split()[0]), 1300 + 2 * 20 + 20)

    def test_the_time_limit_can_be_set(self):
        for limit, resets in (('', []), ('MESH_JOIN_TIMEOUT=90', [['firstboot', '-y'], ['reboot']])):
            self.write('calls', '')
            self.replace(self.ROUTER)
            self.write('proc/uptime', '1000.25 9.00\n')
            # The main router answers after 200 seconds.
            self.hook('[ $now -lt 1200 ] || { uci set tr3600_mesh.node.state=satellite; uci commit tr3600_mesh; }')
            self.functions('fresh_join "$1" CN', self.TOKEN, replaced=limit)
            self.assertEqual(self.resets(), resets)

    def test_a_clock_that_jumps_ahead_does_not_end_joining(self):
        self.hook('echo 1900000000 > "$MESH_ROOT/epoch"\n[ $now -lt 1200 ] || { uci set tr3600_mesh.node.state=satellite; uci commit tr3600_mesh; }')
        result = self.functions('fresh_join "$1" CN', self.TOKEN)
        self.assertEqual((result.returncode, self.state(), self.resets()), (0, 'satellite', []))
        # The next daemon of the same start does not ask the clock either.
        self.replace(self.ROUTER)
        self.joining(credentials=True)
        self.write('proc/uptime', '1100.25 9.00\n')
        self.note('deadline', '1300')
        self.assertEqual((self.functions('fresh_continue').returncode, self.resets()), (0, []))
        # After a restart the clock is asked once.
        self.replace(self.ROUTER)
        self.joining(credentials=True)
        self.write('epoch', '1700000100\n')
        self.write('proc/uptime', '30.25 9.00\n')
        self.hook('echo 1900000000 > "$MESH_ROOT/epoch"\n[ $now -lt 200 ] || { uci set tr3600_mesh.node.state=satellite; uci commit tr3600_mesh; }')
        self.assertEqual((self.functions('fresh_continue').returncode, self.resets()), (0, []))

    def test_join_survives_a_restart(self):
        self.joining()
        for passed, expired in ((100, False), (400, True), (300, True), (299, False), (-5000, False), (10 ** 8, True)):
            with self.subTest(passed=passed):
                (self.root / 'var/run/tr3600-mesh/deadline').unlink(missing_ok=True)
                self.write('calls', '')
                self.write('epoch', f'{1700000000 + passed}\n')
                self.write('proc/uptime', '40.25 9.00\n')
                result = self.functions('fresh_expired')
                self.assertEqual((result.returncode == 0, result.stderr), (expired, ''))
                # A clock that was behind gives a whole new period, but not an endless one.
                self.assertEqual((self.root / 'var/run/tr3600-mesh/deadline').read_text(), f'{max(0, 340 - max(0, passed))}\n')
        for passed, rounds, resets in ((100, ['listen', 'start'], []), (400, [], [['firstboot', '-y'], ['reboot']])):
            (self.root / 'var/run/tr3600-mesh/deadline').unlink(missing_ok=True)
            self.write('calls', '')
            self.write('epoch', f'{1700000000 + passed}\n')
            self.write('proc/uptime', '40.25 9.00\n')
            self.hook('[ $now -lt 100 ] || { uci set tr3600_mesh.node.state=satellite; uci commit tr3600_mesh; }')
            self.assertEqual(self.functions('fresh_continue').returncode, 0)
            self.assertEqual((self.wps(), self.resets()), (rounds, resets))
            self.joining()

    def test_a_new_daemon_goes_on_where_the_last_one_was(self):
        done = '{ uci set tr3600_mesh.node.state=satellite; uci commit tr3600_mesh; }'
        # The conversion was cut short, and nothing was reloaded yet.
        self.configure({'tr3600_mesh.node.state': 'joining', 'tr3600_mesh.node.joining_since': '1700000000'})
        self.note('convert', f'{self.TOKEN} CN\n')
        self.note('deadline', '1300')
        self.hook(done)
        self.assertEqual(self.run_mesh('daemon').returncode, 0)
        self.assertEqual((self.option('network.lan.hostname'), len(self.calls('reload_config')), self.resets()), ('meshjoin-' + self.TOKEN, 1, []))
        self.assertFalse((self.root / 'var/run/tr3600-mesh/convert').exists())
        # The credentials were staged but not saved, and Wi-Fi was not told.
        self.replace(self.ROUTER)
        self.joining()
        saved = self.settings()
        self.joining(credentials=True)
        self.write('uci.json', json.dumps({'saved': saved, 'now': self.settings()}))
        self.note('deadline', '9999')
        self.write('calls', '')
        self.hook(f'[ $now -lt 1200 ] || {done}')
        self.assertEqual(self.run_mesh('daemon').returncode, 0)
        self.assertEqual((self.wps(), self.calls('wifi'), self.calls('reload_config'), self.resets()), ([], [['wifi', 'reload']], [], []))
        self.assertEqual(self.option('wireless.mesh_bh_sta.ssid'), 'x')

    def test_power_cut_before_the_router_was_an_access_point(self):
        self.configure({'tr3600_mesh.node.state': 'joining', 'tr3600_mesh.node.joining_since': '1700000000'})
        self.assertEqual(self.run_mesh('daemon').returncode, 0)
        self.assertEqual(self.resets(), [['firstboot', '-y'], ['reboot']])

    # The settings of the main router

    def test_apply_writes_everything(self):
        self.write('etc/shadow', 'root:::0:99999:7:::\ndaemon:*:0:0:99999:7:::\nroot2::1:::::\n')
        self.write('etc/dropbear/authorized_keys', 'ssh-rsa AAAA old\n')
        self.write('etc/init.d/usteer', FAKE_SHELL, 0o755)
        self.joining(credentials=True)
        self.write('bin/env-apply', f'#!/bin/sh\nSSH_CLIENT="192.0.2.7 50000 22" exec sh "{self.root}/usr/libexec/tr3600-mesh" apply\n', 0o755)
        payload = self.payload(fh_2g_ssid='Home 2', fh_2g_encryption='none', fh_2g_key='', fh_2g_hidden='1', fh_5g_encryption='sae-mixed')
        applied = hashlib.md5(payload.encode()).hexdigest()
        result = self.execute(self.root / 'bin/env-apply', stdin=payload)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, f'ok {applied}\n', ''))
        expected = {
            'wireless.default_radio0.ssid': 'Home 2', 'wireless.default_radio0.encryption': 'none', 'wireless.default_radio0.key': None, 'wireless.default_radio0.hidden': '1',
            'wireless.default_radio1.ssid': 'Home', 'wireless.default_radio1.encryption': 'sae-mixed', 'wireless.default_radio1.key': 'password', 'wireless.default_radio1.hidden': '0',
            **{f'wireless.default_radio{n}.{name}': value for n in (0, 1) for name, value in (('ieee80211k', '1'), ('bss_transition', '1'), ('disabled', None))},
            'wireless.radio0.country': 'CN', 'wireless.radio1.country': 'CN',
            'wireless.mesh_bh_sta.ssid': 'TR-MESH-0a1b2c', 'wireless.mesh_bh_sta.key': 'b' * 63, 'wireless.mesh_bh_sta.encryption': 'psk2',
            'system.cfg01e48a.hostname': 'cudy-tr3000-000a', 'network.lan.hostname': 'cudy-tr3000-000a', 'usteer.cfg01.network': 'lan',
            'tr3600_mesh.node.state': 'satellite', 'tr3600_mesh.node.joining_since': None, 'tr3600_mesh.link': 'link', 'tr3600_mesh.link.main_id': '020000000001',
            'tr3600_mesh.link.main_name': '客厅', 'tr3600_mesh.link.main_ip': '192.0.2.7', 'tr3600_mesh.link.applied': applied}
        after = self.settings()
        self.assertEqual({key: after.get(key) for key in expected}, expected)
        self.assertEqual((self.root / 'etc/shadow').read_text(), 'root:$5$salt/.$ha/sh.:::0:99999:7:::\ndaemon:*:0:0:99999:7:::\nroot2::1:::::\n'.replace(':::0', '::0'))
        self.assertEqual((self.root / 'etc/dropbear/authorized_keys').read_text(), self.KEY + '\n')
        for name in ('etc/shadow', 'etc/dropbear/authorized_keys'):
            self.assertEqual((self.root / name).stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(list((self.root / 'etc').glob('shadow*')) + list((self.root / 'etc/dropbear').iterdir())), 2)
        # In use after a restart too, and nothing is reloaded by a process of the session.
        self.assertEqual((self.calls('usteer'), self.calls('reload_config'), self.pending()), ([['usteer', 'enable']], [], ['reload']))
        names = [' '.join(call) for call in self.calls()]
        self.assertLess(names.index('sync'), next(n for n, name in enumerate(names) if ' commit ' in name))
        self.assertEqual([name.split()[-1] for name in names if ' commit ' in name], ['usteer', 'system', 'network', 'wireless', 'tr3600_mesh'])
        self.assertLess(names.index('usteer enable'), names.index('uci -q commit tr3600_mesh'))

    def test_the_daemon_reloads_what_apply_saved(self):
        self.write('etc/init.d/usteer', FAKE_SHELL, 0o755)
        self.joining()
        payload = self.payload()
        applied = hashlib.md5(payload.encode()).hexdigest()
        self.assertEqual(self.run_mesh('apply', stdin=payload).returncode, 0)
        self.assertEqual(self.report()['applied'], '')
        # The first daemon is killed during the reload.
        self.write('calls', '')
        self.tool('reload_config', 'kill -9 $PPID')
        self.assertEqual(self.run_mesh('daemon').returncode, -9)
        self.assertEqual((self.pending(), self.report()['applied']), (['reloading'], ''))
        self.write('calls', '')
        self.tool('reload_config')
        self.hook('[ $1 != 5 ] || [ $now -lt 1400 ] || { uci set tr3600_mesh.node.state=x; uci commit tr3600_mesh; }')
        result = self.run_mesh('daemon')
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        # Once, after a pause for the answer, and usteer last.
        self.assertEqual([call for call in self.calls() if call[0] in ('reload_config', 'usteer', 'sleep')][:4], [['sleep', '2'], ['reload_config'], ['usteer', 'start'], ['sleep', '5']])
        self.assertEqual((len(self.calls('reload_config')), len(self.calls('usteer'))), (1, 1))
        self.assertEqual((self.pending(), self.report()['applied']), ([], applied))

    def test_one_apply_at_a_time(self):
        self.joining()
        before = self.settings()
        path = self.root / 'var/run/tr3600-mesh/lock'
        self.write('var/run/tr3600-mesh/lock', '')
        with path.open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = self.run_mesh('apply', stdin=self.payload())
            self.assertEqual((result.returncode, result.stdout, self.settings()), (1, '', before))
            self.assertIn('other settings', result.stderr)
            self.assertEqual(self.calls('uci'), [])
            # The daemon leaves a note alone while it may not be complete.
            self.note('reload', '')
            self.assertEqual(self.functions('satellite_reload').returncode, 0)
            self.assertEqual((self.calls('reload_config'), self.pending()), ([], ['reload']))
            (self.root / 'var/run/tr3600-mesh/reload').unlink()
        self.assertEqual(self.run_mesh('apply', stdin=self.payload()).returncode, 0)
        self.assertEqual(sorted(path.name for path in path.parent.iterdir()), ['lock', 'reload'])
        with path.open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_the_time_limit_holds_wherever_apply_is_killed(self):
        self.joining()
        self.note('deadline', '1000')
        (self.root / 'moments').mkdir()
        self.assertEqual(self.run_mesh('apply', stdin=self.payload()).returncode, 0)
        moments = sorted((self.root / 'moments').iterdir())
        self.assertGreater(len(moments), 35)
        (self.root / 'moments').rename(self.root / 'before')
        # A kill right before a change leaves what that change would have found.
        self.write('calls', '')
        result = self.functions('for moment in "$MESH_ROOT"/before/*; do cp "$moment" "$MESH_ROOT/uci.json"; echo 1000 > "$MESH_RUN/deadline"; fresh_continue 2>/dev/null; done')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(len(self.calls('firstboot')), len(moments))
        self.assertEqual(len(self.calls('reboot')), len(moments))
        # And really: before the commit of the state, with the whole daemon.
        self.replace(self.ROUTER)
        self.joining()
        self.write('calls', '')
        self.write('kill-at', str(len(moments)))
        code = f'echo $$ > "$MESH_ROOT/main"\n. "{self.root}/usr/libexec/tr3600-mesh"'
        self.assertEqual(self.execute('-c', code, 'sh', 'apply', stdin=self.payload()).returncode, -9)
        (self.root / 'kill-at').unlink()
        self.assertEqual(self.execute('-c', 'uci get tr3600_mesh.node.state').stdout, 'satellite\n')
        self.assertEqual(self.state(), 'joining')
        self.assertEqual(self.run_mesh('daemon').returncode, 0)
        self.assertEqual(self.resets(), [['firstboot', '-y'], ['reboot']])

    def test_apply_keeps_odd_values(self):
        names = ('tr3600_mesh.link.main_name', 'wireless.default_radio0.ssid', 'wireless.default_radio1.ssid', 'wireless.default_radio0.key', 'wireless.default_radio1.key')
        for turn in range(0, len(self.ODD), 2):
            values = [self.ODD[(turn + n) % len(self.ODD)] for n in range(5)]
            with self.subTest(values=values):
                self.joining()
                keys = ('main_name', 'fh_2g_ssid', 'fh_5g_ssid', 'fh_2g_key', 'fh_5g_key')
                result = self.apply(self.payload(**dict(zip(keys, values))))
                self.assertEqual((result.returncode, result.stderr), (0, ''))
                self.assertEqual([self.option(name) for name in names], values)

    def test_apply_that_was_killed_is_not_taken_for_done(self):
        self.joining()
        payload = self.payload()
        # What it leaves if that happens right before the state is saved.
        saved = self.settings()
        self.write('uci.json', json.dumps({'saved': saved, 'now': {**saved, 'tr3600_mesh.node.state': 'satellite', 'tr3600_mesh.link': 'link',
                                                                   'tr3600_mesh.link.applied': hashlib.md5(payload.encode()).hexdigest()}}))
        self.assertEqual(self.apply(payload).returncode, 0)
        self.assertEqual((self.state(), self.option('wireless.default_radio1.ssid'), len(self.calls('reload_config'))), ('satellite', 'Home', 1))

    def test_apply_without_a_country_or_password(self):
        self.joining()
        self.configure({'wireless.radio0.country': 'DE'})
        self.assertEqual(self.apply(self.payload(country='00', root_hash='')).returncode, 0)
        self.assertNotIn('wireless.radio0.country', self.settings())
        self.assertEqual((self.root / 'etc/shadow').read_text(), 'root:::0:99999:7:::\n')

    def refused(self, payload):
        """Send settings that must change nothing."""
        before = self.settings(), (self.root / 'etc/shadow').read_text()
        self.write('calls', '')
        result = self.run_mesh('apply', stdin=payload)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')
        self.assertRegex(result.stderr, '^tr3600-mesh: .+\n$')
        self.assertEqual((self.settings(), (self.root / 'etc/shadow').read_text()), before)
        self.assertEqual([call for call in self.calls('uci') if 'set' in call or 'commit' in call], [])
        self.assertFalse((self.root / 'etc/dropbear/authorized_keys').exists())
        self.assertEqual(self.calls('reload_config') + self.calls('wifi'), [])

    def test_apply_rejects_bad_payloads(self):
        self.joining()
        good = self.payload()
        bad = {'empty': '', 'unknown key': good + 'extra=1\n', 'no value': good + 'x\n', 'cut': good[:-1], 'shorter': good[:good.index('fh_5g_key')],
               'twice': good + 'version=1\n', 'order': ''.join(reversed(good.splitlines(True)))}
        for name, value in (('version', '2'), ('version', None), ('backhaul_ssid', None), ('backhaul_ssid', ''), ('backhaul_ssid', 'x' * 33), ('backhaul_key', 'short'),
                            ('main_id', ''), ('main_pubkey', 'command="x" ssh-ed25519 AAAA'), ('hostname', ''), ('hostname', 'a b'), ('hostname', 'x' * 64),
                            ('root_hash', 'x:0'), ('root_hash', 'a|b'), ('root_hash', 'a&b'), ('country', 'cn'), ('country', ''), ('fh_2g_ssid', ''), ('fh_5g_ssid', '中' * 11),
                            ('fh_2g_encryption', 'wpa2'), ('fh_2g_encryption', ''), ('fh_5g_encryption', 'psk2 x'), ('fh_5g_key', ''), ('fh_5g_hidden', '2')):
            bad[f'{name}={value}'] = self.payload(**{name: value})
        for name, payload in bad.items():
            with self.subTest(name):
                self.refused(payload)

    def test_apply_needs_a_router_that_fits(self):
        for state in ('fresh', 'standalone'):
            self.replace({**self.ROUTER, 'tr3600_mesh.node.state': state})
            self.refused(self.payload())
        for missing in ('wireless.default_radio1', 'wireless.mesh_bh_sta', 'wireless.radio0', 'usteer.cfg01', 'network.lan'):
            with self.subTest(missing=missing):
                self.replace(self.ROUTER)
                self.joining()
                self.replace({key: value for key, value in self.settings().items() if key != missing and not key.startswith(missing + '.')})
                self.refused(self.payload())

    def test_apply_that_cannot_be_saved_does_not_count(self):
        self.joining()
        before = self.settings()
        self.write('commit-fails', '')
        result = self.run_mesh('apply', stdin=self.payload())
        self.assertEqual((result.returncode != 0, result.stdout, self.settings()), (True, '', before))
        self.assertEqual(self.run_common('mesh_state').stdout, 'joining\n')
        # Some are saved before one fails, and the key and the password are replaced already.
        for config in ('system', 'wireless', 'tr3600_mesh'):
            with self.subTest(config=config):
                self.write('commit-fails', config)
                self.write('calls', '')
                result = self.run_mesh('apply', stdin=self.payload())
                self.assertEqual((result.returncode != 0, result.stdout, self.state()), (True, '', 'joining'))
                self.assertEqual(self.option('usteer.cfg01.network'), 'lan')
                store = json.loads((self.root / 'uci.json').read_text(encoding='utf-8'))
                self.assertEqual(store['now'], store['saved'])
                self.note('deadline', '1000')
                self.functions('fresh_continue')
                self.assertEqual(len(self.resets()), 2)
        (self.root / 'commit-fails').unlink()
        self.assertEqual(self.apply(self.payload()).returncode, 0)
        self.assertEqual((self.state(), len(self.calls('reload_config'))), ('satellite', 1))

    def test_apply_twice_reloads_nothing(self):
        self.joining()
        first = self.apply(self.payload())
        self.assertEqual(first.returncode, 0)
        before = self.settings()
        self.write('calls', '')
        second = self.apply(self.payload())
        self.assertEqual((second.returncode, second.stdout), (0, first.stdout))
        self.assertEqual(self.calls('reload_config') + self.calls('wifi') + self.calls('usteer'), [])
        self.assertEqual([call for call in self.calls('uci') if 'commit' in call], [])
        self.assertEqual(self.settings(), before)
        self.assertEqual(self.apply(self.payload(fh_5g_key='another one')).returncode, 0)
        self.assertEqual((len(self.calls('reload_config')), self.option('wireless.default_radio1.key')), (1, 'another one'))

    # Reporting and leaving

    def report(self):
        result = self.run_mesh('report')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return json.loads(result.stdout)

    def test_report(self):
        self.joining(credentials=True)
        self.configure({'tr3600_mesh.node.state': 'satellite', 'tr3600_mesh.link': 'link', 'tr3600_mesh.link.applied': 'f' * 32, 'system.cfg01e48a.hostname': 'a"b\\c'})
        self.tool('iw', f"""case "$2 $3" in
"phy1-sta0 link") printf 'Connected to %s (on phy1-sta0)\\n\\tSSID: signal: -1 dBm\\n\\tfreq: 5180.0\\n\\tsignal: -48 dBm\\n\\trx bitrate: 1200.9 MBit/s 80MHz HE-MCS 11 HE-NSS 2\\n\\ttx bitrate: (unknown)\\n' '{self.OTHER}' ;;
"phy0-ap0 station") printf 'Station %s (on phy0-ap0)\\n\\tsignal:  \\t-50 dBm\\nStation %s (on phy0-ap0)\\n' x y ;;
"phy1-ap0 station") printf 'Station %s (on phy1-ap0)\\n' z ;;
esac""")
        self.write('sys/class/net/phy1-sta0/brport/state', '3\n')
        self.assertEqual(self.report(), {'id': self.OWN.replace(':', ''), 'model': 'tr3000', 'hostname': 'a"b\\c', 'applied': 'f' * 32, 'backhaul': 'wireless',
                                         'signal': -48, 'rx_rate': 1200.9, 'tx_rate': None, 'clients': 3})

    def test_report_says_wired_when_backhaul_port_is_blocked(self):
        for state, expected in (('4', 'wired'), ('3', 'wireless')):
            self.write('sys/class/net/phy1-sta0/brport/state', state + '\n')
            self.assertEqual(self.report()['backhaul'], expected)
        self.tool('iw', 'echo "Not connected."')
        self.radio(sta=None)
        report = self.report()
        self.assertEqual((report['backhaul'], report['signal'], report['rx_rate'], report['clients']), ('wired', None, None, 0))

    def test_leave_resets(self):
        for state, expected in (('satellite', [['firstboot', '-y'], ['reboot']]), ('joining', [['firstboot', '-y'], ['reboot']]), ('standalone', []), ('fresh', [])):
            self.write('calls', '')
            self.replace({**self.ROUTER, 'tr3600_mesh.node.state': state})
            result = self.run_mesh('leave')
            self.assertEqual((result.returncode == 0, self.resets()), (bool(expected), expected))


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
