"""Run the mesh scripts on a fake router: its commands and paths are below a temporary folder.

The scan program needs the ucode interpreter; set UCODE to a command if it is not in PATH.
"""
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
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'tests')]
import parallel
from select_features import FEATURES, render, selected

UCODE = shlex.split(os.environ.get('UCODE', 'ucode'))
SEED = (ROOT / 'config.seed').read_text(encoding='utf-8')

# The places the scripts use on a router. Longer names that start with one of them count too.
PLACES = re.compile(r'(?<![\w.])/(?:usr/lib(?:exec)?/tr3600-mesh|etc/config/(?:tr3600_mesh|wireless)|etc/(?:tr3600-mesh|shadow|dropbear|init\.d)|var/run/tr3600-mesh'
                    r'|sys/class/net|proc/uptime|usr/share/libubox|sysupgrade\.tgz|tmp/(?:sysinfo|dhcp\.leases|sysupgrade\.tar|luci-indexcache))')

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
	die "unexpected folder $folder\n" if $folder ne "$root/usr/lib/tr3600-mesh" or $ARGV[0] !~ /^(?:get|show)$/;
	$ARGV[1] =~ s/^saved(?=\.|$)/tr3600_mesh/ or die "unexpected $ARGV[1]\n";
	$store{now} = $store{saved};
}
my $data = $store{now};
my $values = $data->[1];

sub fail { die "$_[0]\n" }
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

sub run {
my ($command, $argument) = @_;
# A test may want the script to be killed right before one of its changes.
if (-e "$root/kill-at" and $command !~ /^(?:get|show|changes)$/) {
	load('kill-at');
	my $left = $text - 1;
	open(my $output, '>', "$root/kill-at") or die;
	print $output $left;
	close $output;
	if (!$left) { load('main'); kill 'KILL', $text + 0; exit 1 }
}
# Or it wants to know what each change would have found.
if (-d "$root/moments" and $command !~ /^(?:get|show|changes)$/) {
	my @moments = glob("$root/moments/*");
	open(my $output, '>', sprintf('%s/moments/%03d', $root, scalar @moments)) or die;
	load('uci.json');
	print $output $text;
	close $output;
}
my ($name, $equals, $value) = ($argument // '') =~ /^([^=]*)(=?)(.*)\z/s;
my $key = resolve($name);
if ($command eq 'get') {
	fail('Entry not found') unless exists $values->{$key};
	my $found = $values->{$key};
	print ref $found ? join(' ', map { /^\S+\z/ ? $_ : quoted($_) } @$found) : $found, "\n";
} elsif ($command eq 'show') {
	my @found = below($data, $key) or fail('Entry not found');
	for (@found) {
		my $entry = $values->{$_};
		my $label = shown($_);
		$label =~ s/^[^.]*/saved/ if defined $folder;
		print $label, '=', (tr/.// == 1 ? $entry : join ' ', map { quoted($_) } ref $entry ? @$entry : $entry), "\n";
	}
} elsif ($command eq 'changes') {
	my ($old, $new) = map { $store{$_}[1] } qw(saved now);
	my %all = map { $_ => 1 } grep { index($_, "$name.") == 0 } keys %$old, keys %$new;
	for (sort keys %all) {
		if (!exists $new->{$_}) { print "-$_\n" }
		elsif (!exists $old->{$_} or json($old->{$_}) ne json($new->{$_})) { print "$_=", json($new->{$_}), "\n" }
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
	my $mine = sub { $name eq '' or $_ eq $name or index($_, "$name.") == 0 };
	drop($store{$to}, grep { $mine->() } @{$store{$to}[0]});
	put($store{$to}, $_, $store{$from}[1]{$_}) for grep { $mine->() } @{$store{$from}[0]};
} else {
	die "the fake uci has no $command\n";
}
unless ($command =~ /^(?:get|show|changes)$/) {
	open(my $output, '>', "$root/uci.json.new") or die;
	print $output '{', join(', ', map { my $data = $store{$_}; json($_) . ': {' . join(', ', map { json($_) . ': ' . json($data->[1]{$_}) } @{$data->[0]}) . '}' } sort keys %store), '}';
	close $output;
	rename "$root/uci.json.new", "$root/uci.json";
}
}

# Each command of a batch is noted as a call of "batch", and is saved before the next one, and one that fails does not stop the others.
if ($ARGV[0] eq 'batch') {
	my $input = do { local $/; <STDIN> };
	while ($input =~ /\G(?:\s*\n)*(\w+)[ ]((?:[^\s'"\\]|\\.|'[^']*')+)[ ]*(?:\n|\z)/gcs) {
		my ($command, $argument) = ($1, $2);
		$argument =~ s/\\(.)|'([^']*)'/$1 \/\/ $2/ges;
		open(my $calls, '>>', "$root/calls") or die;
		print $calls join("\037", 'batch', $command, $argument, "\036", '');
		close $calls;
		eval { run($command, $argument); 1 } or print STDERR 'uci: ', $@;
	}
	print STDERR "uci: Parse error\n" if $input =~ /\G\s*\S/;
} else {
	eval { run(@ARGV); 1 } or do { print STDERR 'uci: ', $@ if $@ !~ /^\w[^\n]*\n\z/ or !$flags{'-q'}; exit 1 };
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
die "the fake flock does not know these arguments\n" if "@ARGV" !~ /^-n ([89])\z/;
open(my $file, '>&=', $1) or die;
exit !flock($file, LOCK_EX | LOCK_NB);
'''
# Only for a host without hexdump. The scripts use one format.
FAKE_HEXDUMP = FAKE_PYTHON + r'''
if sys.argv[1:] != ['-v', '-e', '/1 "%02x"']:
    sys.exit('the fake hexdump does not know these arguments')
print(sys.stdin.buffer.read().hex(), end='')
'''
# The part of jsonfilter the scripts need: names, places, * and comparisons such as [@.section="x"].
FAKE_JSONFILTER = FAKE_PERL + r'''
my ($all, $quiet, @expressions, $limit);
while (@ARGV) {
	my $flag = shift @ARGV;
	if ($flag eq '-e') { push @expressions, shift @ARGV }
	elsif ($flag eq '-s') { $text = shift @ARGV }
	elsif ($flag eq '-i') { my $path = shift @ARGV; open(my $input, '<', $path) or exit 127; local $/; $text = <$input> }
	elsif ($flag eq '-l') { $limit = shift @ARGV }
	elsif ($flag eq '-a') { $all = 1 }
	elsif ($flag eq '-q') { $quiet = 1 }
	else { die "the fake jsonfilter has no $flag\n" }
}
$text = do { local $/; <STDIN> } // '' if !defined $text;

# A value is [kind, content]: o has [names, {values}], a a list, s and n text. null is undef.
sub value {
	if (token('\{')) {
		my (@names, %values);
		until (token('\}')) { my $name = string(); token(':') or die "no colon\n"; push @names, $name; $values{$name} = value(); token(',') }
		return ['o', [\@names, \%values]];
	}
	if (token('\[')) {
		my @items;
		until (token('\]')) { push @items, value(); token(',') }
		return ['a', \@items];
	}
	return ['n', $1] if $text =~ /\G\s*(-?\d[\d.eE+-]*|true|false)\s*/gc;
	return undef if token('null');
	return ['s', string()];
}
sub inside { my $value = shift or return (); my ($kind, $content) = @$value; return $kind eq 'a' ? @$content : $kind eq 'o' ? map({ $content->[1]{$_} } @{$content->[0]}) : () }
sub follow {
	my ($path, @values) = @_;
	while ($path ne '') {
		if ($path =~ s/^\.(\w+)// or $path =~ s/^\[\s*"([^"]*)"\s*\]// or $path =~ s/^\[\s*'([^']*)'\s*\]//) {
			my $name = $1;
			@values = map { $_->[1][1]{$name} } grep { $_ and $_->[0] eq 'o' and exists $_->[1][1]{$name} } @values;
		} elsif ($path =~ s/^\.\*// or $path =~ s/^\[\s*\*\s*\]//) {
			@values = map { inside($_) } @values;
		} elsif ($path =~ s/^\[\s*(-?\d+)\s*\]//) {
			my $place = $1;
			@values = map { $_->[1][$place] } grep { $_ and $_->[0] eq 'a' } @values;
		} elsif ($path =~ s/^\[\s*@((?:\.\w+)+)\s*(!?=)\s*(?:"([^"]*)"|'([^']*)'|(-?\d+|true|false))\s*\]//) {
			my ($inner, $equal, $wanted) = ($1, $2 eq '=', $3 // $4 // $5);
			@values = grep { my ($found) = follow($inner, $_); $found and ($found->[1] eq $wanted) == $equal } map { inside($_) } @values;
		} else {
			die "the fake jsonfilter does not know $path\n";
		}
		@values = grep { defined } @values;
	}
	return @values;
}
sub quoted { return '"' . $_[0] =~ s{(["\\/\x00-\x1f])}{ ord $1 < 32 ? sprintf('\u%04x', ord $1) : "\\$1" }ger . '"' }
sub nested {
	my $value = shift or return 'null';
	my ($kind, $content) = @$value;
	return $content if $kind eq 'n';
	return quoted($content) if $kind eq 's';
	my @parts = $kind eq 'a' ? map({ nested($_) } @$content) : map({ quoted($_) . ': ' . nested($content->[1]{$_}) } @{$content->[0]});
	my ($open, $close) = $kind eq 'a' ? ('[', ']') : ('{', '}');
	return @parts ? "$open " . join(', ', @parts) . " $close" : "$open $close";
}
my $data;
my $good = eval {
	my @roots;
	$text =~ /\G\s*/gc;
	die "no JSON\n" if (pos($text) // 0) >= length $text;
	do { push @roots, value(); $text =~ /\G\s*/gc } while $all and (pos($text) // 0) < length $text;
	$data = $all ? ['a', \@roots] : $roots[0];
	1;
};
if (!$good) { print STDERR "Failed to parse JSON data\n" unless $quiet; exit 126 }
my $missing = 0;
for my $expression (@expressions) {
	my ($path) = $expression =~ /^[\$\@](.*)\z/s or die "the fake jsonfilter does not know $expression\n";
	my @values = grep { defined } follow($path, $data);
	splice @values, $limit if defined $limit and @values > $limit;
	$missing = 1 unless @values;
	print $_->[0] eq 's' ? $_->[1] : nested($_), "\n" for @values;
}
exit $missing;
'''
# What the scripts need of jshn.sh, as lines that the fake jshn makes one object of.
JSHN = r"""
json_line() { JSHN_LINES="$JSHN_LINES$1$(printf '\037')$2$(printf '\037')$3$(printf '\036')"; }
json_init() { JSHN_LINES=; }
json_add_string() { json_line string "$1" "$2"; }
json_add_int() { json_line int "$1" "$2"; }
json_add_boolean() { json_line boolean "$1" "$2"; }
json_add_object() { json_line object "$1"; }
json_add_array() { json_line array "$1"; }
json_close_object() { json_line close; }
json_close_array() { json_line close; }
json_dump() { printf '%s' "$JSHN_LINES" | jshn; }
"""
FAKE_JSHN = FAKE_PERL + r'''
sub quoted { return '"' . $_[0] =~ s{(["\\\x00-\x1f])}{ sprintf '\u%04x', ord $1 }ger . '"' }
my ($output, @ends) = ('{', '}');
my $first = 1;
$/ = "\036";
while (<STDIN>) {
	chomp;
	my ($kind, $name, $value) = split /\037/, $_, 3;
	if ($kind eq 'close') { $output .= pop @ends; $first = 0; next }
	$output .= ', ' unless $first;
	$output .= quoted($name) . ': ' if $ends[-1] eq '}';
	$first = $kind eq 'object' || $kind eq 'array';
	if ($kind eq 'object') { $output .= '{'; push @ends, '}' }
	elsif ($kind eq 'array') { $output .= '['; push @ends, ']' }
	else { $output .= $kind eq 'string' ? quoted($value) : $kind eq 'boolean' ? ($value ? 'true' : 'false') : $value }
}
print $output, reverse(@ends), "\n";
'''


PROGRAMS = parallel.Programs('MESH')
load_tests = parallel.load_tests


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
        for name, program in (('uci', FAKE_UCI), ('ubus', FAKE_UBUS), ('jsonfilter', FAKE_JSONFILTER), ('jshn', FAKE_JSHN)):
            self.write(f'bin/{name}', program, 0o755)
        self.write('usr/share/libubox/jshn.sh', JSHN)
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
        """A file with this program, the same one for all tests."""
        return PROGRAMS.put(hashlib.sha256(text.encode()).hexdigest(), text)

    def tool(self, name, body=''):
        """Replace a command with these lines of shell; its calls are noted."""
        self.write(f'bin/{name}', FAKE_SHELL + body + '\n', 0o755)

    def restart(self):
        """What a restart or a power cut leaves: neither staged settings nor anything in /var/run."""
        shutil.rmtree(self.root / 'var/run')
        (self.root / 'var/run').mkdir()
        saved = self.settings()
        self.write('uci.json', json.dumps({'saved': saved, 'now': saved}))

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

    def test_others_cannot_read_the_settings(self):
        # They hold the key of the backhaul. uci keeps the mode, and so do settings that were kept, right or wrong.
        self.assertIn('\tchmod 0600 $(1)/etc/config/tr3600_mesh\n', (FILES.parent / 'Makefile').read_text(encoding='utf-8'))
        self.write('etc/config/tr3600_mesh', '')
        self.execute('-c', f'cd "{self.root}/etc/uci-defaults" && ( . ./95-tr3600-mesh )')
        self.assertEqual((self.root / 'etc/config/tr3600_mesh').stat().st_mode & 0o777, 0o600)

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
                # Only this makes procd start the daemon again, but one that joins must not be disturbed.
                files = [f'file {self.root}/etc/config/wireless {self.root}/etc/config/tr3600_mesh',
                         f'file {self.root}/etc/config/wireless'] if more else []
                self.assertEqual([line for line in lines if line.startswith('file')], files)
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

# The variables of satellite_loop.
SATELLITE_START = re.search(r'local (round=0 .*)', (FILES / 'usr/lib/tr3600-mesh/satellite.sh').read_text(encoding='utf-8'))[1]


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
        'quickstart.main': 'quickstart',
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
            'wireless.radio0.country': 'CN', 'wireless.radio1.country': 'CN', 'wireless.radio0.background_radar': None, 'wireless.radio1.background_radar': None,
            'quickstart.main.disable_dhns': '1',
            'tr3600_mesh.node.state': 'joining', 'tr3600_mesh.node.joining_since': '1700000000', 'tr3600_mesh.node.bssid': self.OWN}
        self.assertEqual({key: after.get(key) for key in expected}, expected)
        self.assertEqual({key: value for key, value in after.items() if key.startswith('wireless.mesh_bh_sta')}, {
            'wireless.mesh_bh_sta': 'wifi-iface', 'wireless.mesh_bh_sta.device': 'radio1', 'wireless.mesh_bh_sta.mode': 'sta',
            'wireless.mesh_bh_sta.network': 'lan', 'wireless.mesh_bh_sta.multi_ap': '1', 'wireless.mesh_bh_sta.encryption': 'wps'})
        self.assertEqual([key for key in after if key.startswith('network.wan')], [])
        for name in self.SERVICES:
            self.assertEqual(self.calls(name), [] if name == 'zerotier' else [[name, 'disable'], [name, 'stop']])
        self.assertEqual(self.calls('dnsmasq') + self.calls('ustpd'), [])

    def test_a_service_that_hangs_does_not_stop_joining(self):
        self.write('etc/init.d/openclash', FAKE_SHELL + '[ "$1" = disable ] || exec /bin/sleep 50\n', 0o755)
        self.write('etc/init.d/ddns', FAKE_SHELL, 0o755)
        self.tool('timeout', '[ "$*" != "20 $MESH_ROOT/etc/init.d/openclash stop" ] || exit 143\nshift\nexec "$@"')
        self.convert()
        self.assertEqual((self.state(), self.calls('ddns')), ('joining', [['ddns', 'disable'], ['ddns', 'stop']]))

    def test_an_image_without_the_wizard(self):
        self.replace({key: value for key, value in self.ROUTER.items() if not key.startswith('quickstart')})
        self.convert()
        self.assertEqual((self.state(), self.settings('quickstart')), ('joining', {}))

    def test_services_of_a_new_image_stay_off_on_a_satellite(self):
        for name in self.SERVICES:
            self.write(f'etc/init.d/{name}', FAKE_SHELL, 0o755)
        for state, off in (('satellite', True), ('joining', True), ('standalone', False), ('fresh', False)):
            with self.subTest(state=state):
                self.write('calls', '')
                self.replace({**self.ROUTER, 'tr3600_mesh.node.state': state})
                result = self.execute(self.root / 'etc/uci-defaults/95-tr3600-mesh')
                self.assertEqual((result.returncode, result.stderr), (0, ''))
                # They do not run yet, so there is nothing to stop.
                self.assertEqual([call for call in self.calls() if call[0] in self.SERVICES], [[name, 'disable'] for name in self.SERVICES] if off else [])
                self.assertEqual(self.settings('quickstart'), {'quickstart.main': 'quickstart', **({'quickstart.main.disable_dhns': '1'} if off else {})})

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
        steps = len([call for call in self.calls('uci') + self.calls('batch') if {'set', 'add_list', 'delete', 'commit'} & set(call)])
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
        self.restart()
        self.write('epoch', '1700000100\n')
        self.write('proc/uptime', '30.25 9.00\n')
        self.hook('echo 1900000000 > "$MESH_ROOT/epoch"\n[ $now -lt 200 ] || { uci set tr3600_mesh.node.state=satellite; uci commit tr3600_mesh; }')
        self.assertEqual((self.functions('fresh_continue').returncode, self.resets()), (0, []))

    def test_join_survives_a_restart(self):
        self.joining()
        for passed, expired in ((100, False), (400, True), (300, True), (299, False), (-5000, False), (10 ** 8, True)):
            with self.subTest(passed=passed):
                self.restart()
                self.write('calls', '')
                self.write('epoch', f'{1700000000 + passed}\n')
                self.write('proc/uptime', '40.25 9.00\n')
                result = self.functions('fresh_expired')
                self.assertEqual((result.returncode == 0, result.stderr), (expired, ''))
                # A clock that was behind gives a whole new period, but not an endless one.
                self.assertEqual((self.root / 'var/run/tr3600-mesh/deadline').read_text(), f'{max(0, 340 - max(0, passed))}\n')
        for passed, rounds, resets in ((100, ['listen', 'start'], []), (400, [], [['firstboot', '-y'], ['reboot']])):
            self.restart()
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
        self.restart()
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
        # Anybody may see what programs are started with.
        started = '\n'.join(' '.join(call) for call in self.calls() if call[0] != 'batch')
        for secret in ('password', '$5$salt', 'b' * 63):
            self.assertNotIn(secret, started)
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

    def test_proof_of_the_credentials(self):
        nonce = '0123456789abcdef' * 2
        self.joining()
        self.assertEqual((self.run_mesh('proof', nonce).returncode, self.run_mesh('proof', nonce).stdout), (1, ''))
        for n, ssid in enumerate(self.ODD):
            key = self.ODD[n - 1] * 2
            self.joining()
            # The main router reads them from its own settings.
            self.configure({'wireless.mesh_bh_sta.ssid': ssid, 'wireless.mesh_bh_sta.key': key, 'tr3600_mesh.main.backhaul_ssid': ssid, 'tr3600_mesh.main.backhaul_key': key})
            expected = hashlib.sha256(f'tr3600-mesh-proof\n{nonce}\n{ssid}\n{key}\n'.encode()).hexdigest() + '\n'
            result = self.run_mesh('proof', nonce)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, ''))
            self.assertEqual(self.functions('mesh_proof "$1" "$(mesh_saved main.backhaul_ssid)" "$(mesh_saved main.backhaul_key)"', nonce).stdout, expected)
        for bad in ('', nonce[1:], nonce + '0', nonce.upper(), nonce[1:] + '\n', nonce[1:] + ';', '$(reboot)'):
            result = self.run_mesh('proof', bad)
            self.assertEqual((result.returncode, result.stdout), (1, ''))
        for state in ('fresh', 'standalone', 'satellite'):
            self.configure({'tr3600_mesh.node.state': state})
            self.assertEqual((self.run_mesh('proof', nonce).returncode, self.run_mesh('proof', nonce).stdout), (1, ''))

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
        self.assertEqual([call for call in self.calls('uci') if {'set', 'batch', 'commit'} & set(call)], [])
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

    def test_an_interrupted_change_does_not_claim_the_old_settings(self):
        self.joining()
        old, new = self.payload(), self.payload(fh_5g_ssid='New')
        self.assertEqual(self.apply(old).returncode, 0)
        before = self.settings()
        (self.root / 'moments').mkdir()
        self.assertEqual(self.run_mesh('apply', stdin=new).returncode, 0)
        (self.root / 'moments').rename(self.root / 'before')
        moments = sorted((self.root / 'before').iterdir())
        changed = []
        for place, moment in enumerate(moments):
            saved = json.loads(moment.read_text(encoding='utf-8'))['saved']
            if {**saved, 'tr3600_mesh.link.applied': ''} != {**before, 'tr3600_mesh.link.applied': ''}:
                changed.append(place)
                self.assertNotEqual(saved.get('tr3600_mesh.link.applied'), before['tr3600_mesh.link.applied'])
        # Then the main router goes back to the old ones: after a kill between two commits.
        self.replace(before)
        self.write('kill-at', str(next(place for place in changed if 'New' in moments[place].read_text(encoding='utf-8').partition('"saved"')[2]) + 1))
        code = f'echo $$ > "$MESH_ROOT/main"\n. "{self.root}/usr/libexec/tr3600-mesh"'
        self.assertEqual(self.execute('-c', code, 'sh', 'apply', stdin=new).returncode, -9)
        (self.root / 'kill-at').unlink()
        self.assertEqual((self.option('wireless.default_radio1.ssid'), self.option('tr3600_mesh.link.applied')), ('New', None))
        self.restart()
        self.assertEqual(self.report()['applied'], '')
        self.assertEqual(self.apply(old).returncode, 0)
        self.assertEqual(self.settings(), before)

    # Finding the main router again

    def watch(self, minutes, connected='true', code=''):
        """The daemon for some minutes, in which the main router does not answer a ping. What it did, with the minute."""
        self.answer({'network.interface.lan status': {'data': {'dhcpserver': '192.0.2.1'}}, 'network.interface renew': None})
        self.tool('iw', 'case "$*" in *link) cat "$MESH_ROOT/link" ;; esac')
        self.tool('ping', '[ -e "$MESH_ROOT/there" ]')
        self.tool('ifup')
        self.write('calls', '')
        # A minute of the daemon without its pauses.
        result = self.functions(f"""silent=0 minute=0 up=5000
            fresh_uptime() {{ echo $((up + minute * 60)); }}
            while [ "$minute" -lt {minutes} ]; do
                minute=$((minute + 1))
                printf '%s\\037' minute "$minute" "$(printf '\\036')" >> "$MESH_ROOT/calls"
                if {connected}; then echo 'Connected to x'; else echo 'Not connected.'; fi > "$MESH_ROOT/link"
                {code}
                satellite_reload
                satellite_address
            done""")
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        done, minute = [], 0
        for call in self.calls():
            if call[0] == 'minute':
                minute = int(call[1])
            elif 'renew' in call:
                done.append((minute, 'renew'))
            elif 'reg' in call or call[0] in ('wifi', 'ifup', 'reload_config', 'batch') or call[0] == 'uci' and {'set', 'delete', 'commit'} & set(call):
                done.append((minute, ' '.join(call)))
        return done

    def satellite(self):
        self.joining()
        self.assertEqual(self.apply(self.payload()).returncode, 0)
        return self.settings()

    def test_a_long_outage_disturbs_nobody(self):
        saved = self.satellite()
        # The main router is back at the end, and answers a little later than its Wi-Fi.
        self.assertEqual(self.watch(190, connected='[ "$minute" -gt 180 ]', code='[ "$minute" -lt 183 ] || : > "$MESH_ROOT/there"'), [])
        self.assertEqual(self.settings(), saved)

    def test_a_main_router_with_another_address_is_found(self):
        self.satellite()
        self.assertEqual(self.watch(7), [(3, 'renew'), (6, 'renew')])
        self.assertEqual(self.calls('ping')[0], ['ping', '-c', '1', '-W', '2', '192.0.2.1'])

    def test_a_main_router_that_blocks_ping_is_there(self):
        saved = self.satellite()
        os.environ['SSH_CLIENT'] = '192.0.2.1 1 22'
        self.addCleanup(os.environ.pop, 'SSH_CLIENT', None)
        for command, minutes in (('satellite_report', 65), ('satellite_apply', 7)):
            with self.subTest(command=command):
                # Every second minute, as one may get lost.
                self.assertEqual(self.watch(minutes, code=f'[ $((minute % 2)) -eq 0 ] || {command} </dev/null >/dev/null 2>&1'), [])
                self.assertEqual((self.calls('ping'), self.settings()), ([], saved))
        # Somebody who runs it here is not the main router.
        os.environ.pop('SSH_CLIENT')
        (self.root / 'var/run/tr3600-mesh/contact').unlink()
        self.assertEqual(self.watch(3, code='satellite_report >/dev/null'), [(3, 'renew')])

    def test_luci_sees_that_this_is_a_satellite_now(self):
        # A page for the login may have been asked for before, and LuCI has kept its menu since.
        self.write('tmp/luci-indexcache.0000abcd.json', '{}')
        self.satellite()
        self.assertFalse((self.root / 'tmp/luci-indexcache.0000abcd.json').exists())

    def test_the_daemon_looks_once_a_minute(self):
        self.satellite()
        self.answer({'network.interface.lan status': {'data': {'dhcpserver': '192.0.2.1'}}})
        self.tool('iw', 'echo "Connected to x"')
        self.tool('ping')
        self.write('proc/uptime', '1000.25 9.00\n')
        # Each pause of 5 seconds counts as 100 here.
        self.hook('[ $now -lt 3450 ] || { uci set tr3600_mesh.node.state=x; uci commit tr3600_mesh; }')
        self.assertEqual(self.run_mesh('daemon').returncode, 0)
        self.assertEqual(self.calls('ping'), [['ping', '-c', '1', '-W', '2', '192.0.2.1']] * 2)

    # A 5 GHz Wi-Fi of its own while the main router is only reached over a cable

    def cabled(self, world, minutes, step=5, start='', setup=True):
        """The daemon of a satellite on eth0 for some minutes. The world sets, by the seconds in $t: main (answers),
        near (the client connects), eth0 and eth1 (link). When the client went out and came back, as (seconds, what)."""
        if setup:
            self.satellite()
        # netifd takes over what is staged too.
        for name, sta in (('out', None), ('in', 'phy1-sta0')):
            self.radio(sta=sta)
            shutil.copy(self.root / 'ubus.json', self.root / f'{name}.json')
        follow = """staged=$(uci -q get wireless.mesh_bh_sta.disabled)
            if [ "$staged" = 1 ]; then runs=out; else runs=in; fi
            cp "$MESH_ROOT/$runs.json" "$MESH_ROOT/ubus.json"; echo "$runs" > "$MESH_ROOT/client\""""
        self.tool('wifi', follow)
        self.tool('reload_config', follow)
        for port in ('eth0', 'eth1', 'phy0-ap0'):
            (self.root / f'sys/class/net/{port}/brport').mkdir(parents=True, exist_ok=True)
        # A Wi-Fi that goes off is no cable.
        (self.root / 'sys/class/net/phy0-ap0/phy80211').mkdir(exist_ok=True)
        self.write('sys/class/net/phy0-ap0/carrier', '1\n')
        self.write('calls', '')
        result = self.functions(f"""{SATELLITE_START}
            t=0 main=1 near= eth0=1 eth1=0
            fresh_uptime() {{ echo $((5000 + t)); }}
            ping() {{ [ -n "$main" ]; }}
            iw() {{ if [ -n "$near" ]; then echo 'Connected to x'; else echo 'Not connected.'; fi; }}
            # The same without starting a program for each of these.
            mesh_ifname() {{ read -r runs < "$MESH_ROOT/client"; [ "$runs" = in ] && echo phy1-sta0; }}
            ubus() {{ case "$*" in *interface.lan*) ;; *) command ubus "$@" ;; esac; }}
            jsonfilter() {{ case "$*" in *dhcpserver) echo 192.0.2.1 ;; *) command jsonfilter "$@" ;; esac; }}
            {start}
            {follow}
            while [ "$t" -lt {int(minutes * 60)} ]; do
                {world}
                echo "$eth0" > "$MESH_ROOT/sys/class/net/eth0/carrier"
                echo "$eth1" > "$MESH_ROOT/sys/class/net/eth1/carrier"
                printf '%s\\037' at "$t" "$(printf '\\036')" >> "$MESH_ROOT/calls"
                satellite_reload
                satellite_backhaul
                t=$((t + {step}))
            done""")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        changes, now, out = [], 0, None
        for call in self.calls():
            if call[0] == 'at':
                now = int(call[1])
            elif call[0] == 'uci' and {'set', 'revert', 'delete'} & set(call):
                if 'mesh_bh_sta.disabled' in call[-1]:
                    out = 'out' if call[-1].endswith('=1') else 'back'
            elif call[0] == 'wifi':
                # Never "wifi up": netifd then leaves the radio of 2.4 GHz alone, as nothing changed there.
                self.assertEqual(call, ['wifi', 'reload'])
                changes.append((now, out))
        return changes

    def out(self):
        """Whether netifd runs without the client."""
        return 'mesh_bh_sta' not in json.loads((self.root / 'ubus.json').read_text(encoding='utf-8'))['network.wireless status']

    def test_cabled_out_of_reach_gets_its_own_5g(self):
        self.assertEqual(self.cabled(':', 20, step=15), [(120, 'out')])
        self.assertTrue(self.out())
        # Nothing is saved, and the main router sees a satellite on a cable.
        self.assertNotIn('wireless.mesh_bh_sta.disabled', self.settings())
        self.assertEqual(self.report()['backhaul'], 'wired')

    def test_a_break_starts_the_two_minutes_again(self):
        self.assertEqual(self.cabled('main=1; [ $t != 100 ] || main=', 4), [(225, 'out')])
        self.assertEqual(self.cabled('near=; [ $t != 100 ] || near=1', 4), [(225, 'out')])

    def test_a_connected_client_is_never_touched(self):
        self.assertEqual(self.cabled('near=1; [ $t -lt 300 ] || eth0=0; [ $t -lt 600 ] || eth0=1; [ $t -lt 900 ] || main=', 20, step=15), [])

    def test_the_client_stays_while_the_main_router_is_not_reached(self):
        self.assertEqual(self.cabled('main=', 30, step=15), [])
        # It asked just before the wireless connection was lost.
        self.assertEqual(self.cabled('main=', 10, start='fresh_note contact 4990'), [])

    def test_a_main_router_on_the_cable_that_blocks_ping(self):
        self.assertEqual(self.cabled('main=; [ $((t % 60)) != 0 ] || fresh_note contact $((5000 + t))', 12), [(120, 'out')])

    def test_a_pulled_cable_brings_the_client_back(self):
        # With and without a computer on the other port, and with the wireless connection that follows or not.
        # The main router has asked just before.
        asks = '[ $t -ge 300 ] || [ $((t % 60)) != 55 ] || fresh_note contact $((5000 + t))'
        for more in (asks, 'eth1=1', '[ $t -lt 310 ] || near=1'):
            with self.subTest(more=more):
                changes = self.cabled(f'{more}; [ $t -lt 300 ] || {{ eth0=0; main=; }}', 12)
                self.assertEqual(changes, [(120, 'out'), (305, 'back')])
                self.assertFalse(self.out())

    def test_other_cables_do_not_matter(self):
        self.assertEqual(self.cabled('eth1=$((t / 60 % 2))', 10), [(120, 'out')])

    def test_a_restart_of_the_main_router_with_moments_without_link_changes_nothing(self):
        # Three minutes, in which its port loses the link twice for a moment. A single ping may get lost too.
        world = 'main=1 eth0=1; [ $t -lt 300 ] || [ $t -ge 480 ] || { main=; echo 0 > "$MESH_ROOT/sys/class/net/phy0-ap0/carrier"; }; case $t in 300|400) eth0=0 ;; 600) main= ;; esac'
        self.assertEqual(self.cabled(world, 16), [(120, 'out')])

    def test_a_restart_of_the_main_router_with_a_long_loss_of_link(self):
        # On a direct cable this looks like a pulled one: the client is back once, and out again when the
        # main router has been there for a while, longer after the second time.
        world = 'main=1 eth0=1; for at in 300 1500; do [ $t -lt $at ] || [ $t -ge $((at + 180)) ] || main=; [ $t -lt $at ] || [ $t -ge $((at + 60)) ] || eth0=0; done'
        self.assertEqual(self.cabled(world, 60, step=10), [(120, 'out'), (310, 'back'), (720, 'out'), (1510, 'back'), (2160, 'out')])

    def test_a_main_router_that_stays_silent(self):
        # The cable may be pulled at the far side of a switch. Once is enough, however long it takes.
        self.assertEqual(self.cabled('[ $t -lt 300 ] || main=', 60, step=15), [(120, 'out'), (900, 'back')])

    def test_a_flapping_cable_is_bounded(self):
        # Pulled for a minute as soon as the radio runs without the client.
        world = 'if [ -n "$pull" ] && [ $t -lt $pull ]; then main= eth0=0; else main=1 eth0=1 pull=; read -r runs < "$MESH_ROOT/client"; [ "$runs" = in ] || pull=$((t + 90)); fi'
        changes = self.cabled(world, 90, step=30, start='pull=')
        self.assertEqual([what for _, what in changes], ['out', 'back'] * 5)
        gaps = [after - before for (before, what), (after, _) in zip(changes, changes[1:]) if what == 'back']
        self.assertEqual(gaps, sorted(gaps))
        self.assertGreater(gaps[-1], 1800)

    def test_a_long_time_on_the_cable_forgets_the_flapping(self):
        world = 'main=1 eth0=1; case $t in 30[0-9]|31[0-9]|540[0-9]|541[0-9]) main= eth0=0 ;; esac'
        self.assertEqual(self.cabled(world, 100, step=10), [(120, 'out'), (310, 'back'), (560, 'out'), (5410, 'back'), (5540, 'out')])

    def test_apply_while_the_client_is_out(self):
        self.assertEqual(self.cabled(':', 5), [(120, 'out')])
        self.write('calls', '')
        self.assertEqual(self.apply(self.payload(backhaul_key='c' * 63, fh_5g_ssid='New')).returncode, 0)
        # Its own Wi-Fi goes on with the new settings, and what is saved has the client.
        self.assertTrue(self.out())
        saved = self.settings()
        self.assertEqual((saved['wireless.mesh_bh_sta.key'], saved['wireless.default_radio1.ssid']), ('c' * 63, 'New'))
        self.assertNotIn('wireless.mesh_bh_sta.disabled', saved)
        # One that is refused changes nothing.
        self.assertNotEqual(self.run_mesh('apply', stdin='x\n').returncode, 0)
        self.assertTrue(self.out())
        # And without the cable, the client is back with the new key.
        self.assertEqual(self.cabled('main= eth0=0', 5, setup=False, start='ports=eth0'), [(5, 'back')])
        self.assertEqual(self.settings(), saved)

    def test_nothing_changes_during_an_apply(self):
        self.satellite()
        with open(self.root / 'var/run/tr3600-mesh/lock', 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.cabled(':', 5, setup=False), [])
        self.assertEqual(self.cabled(':', 5, setup=False), [(120, 'out')])

    def test_the_client_is_back_after_a_restart(self):
        self.cabled(':', 5)
        self.restart()
        self.assertEqual(self.cabled(':', 5, setup=False), [(120, 'out')])

    def test_a_saved_option_is_cleaned_up_at_the_start(self):
        # "uci commit wireless" by hand, or a new USB Wi-Fi adapter, saves what was only staged.
        self.cabled(':', 5)
        saved = self.settings()
        for others, start in (({}, ''), ({}, ': > "$MESH_ROOT/commit-fails"')):
            with self.subTest(start=start):
                (self.root / 'commit-fails').unlink(missing_ok=True)
                self.replace({**saved, 'wireless.mesh_bh_sta.disabled': '1'})
                self.restart()
                self.assertEqual(self.cabled('main= eth0=0', 15, step=15, setup=False, start=start), [(0, 'back')])
                self.assertFalse(self.out())
                if not start:
                    self.assertEqual(self.settings(), saved)
        (self.root / 'commit-fails').unlink()
        # With the cable, the two minutes start again.
        self.replace({**saved, 'wireless.mesh_bh_sta.disabled': '1'})
        self.restart()
        self.assertEqual(self.cabled(':', 5, setup=False), [(0, 'back'), (120, 'out')])
        self.assertEqual(self.settings(), saved)
        # Only at the first start: a later daemon leaves alone what this one did.
        self.assertEqual(self.cabled(':', 5, setup=False), [])

    def test_a_saved_option_is_cleaned_up_with_the_return(self):
        self.cabled(':', 5)
        saved = self.settings()
        self.assertEqual(self.run_common('uci commit wireless').returncode, 0)
        self.assertEqual(self.option('wireless.mesh_bh_sta.disabled'), '1')
        self.assertEqual(self.cabled('main= eth0=0', 5, setup=False, start='ports=eth0'), [(5, 'back')])
        self.assertEqual(self.settings(), saved)

    def test_the_cleaning_saves_no_changes_of_others(self):
        self.satellite()
        self.configure({'wireless.mesh_bh_sta.disabled': '1'})
        saved = self.settings()
        self.assertEqual(self.cabled('main= eth0=0', 5, setup=False, start='uci set wireless.radio0.channel=11'), [(0, 'back')])
        self.assertFalse(self.out())
        self.assertEqual(self.settings(), saved)
        # The next return has nothing in its way.
        self.assertEqual(self.functions('uci commit wireless').returncode, 0)
        self.assertNotIn('wireless.mesh_bh_sta.disabled', self.settings())

    def test_a_new_daemon_goes_on_without_the_client(self):
        self.cabled(':', 5)
        self.assertEqual(self.cabled('[ $t -lt 60 ] || { main= eth0=0; }', 5, setup=False), [(65, 'back')])

    def test_a_radio_that_is_off_or_starting_is_left_alone(self):
        self.cabled(':', 5)
        status = json.loads(json.loads((self.root / 'out.json').read_text(encoding='utf-8'))['network.wireless status'])
        for change in ({'up': False}, {'pending': True}):
            with self.subTest(change=change):
                status['radio1'] = {'up': True, 'pending': False, 'interfaces': [], **change}
                self.answer({'network.wireless status': status})
                self.write('calls', '')
                result = self.functions(f'{SATELLITE_START}\nports=eth0\nping() {{ false; }}\necho 0 > "$MESH_ROOT/sys/class/net/eth0/carrier"\n'
                                        'for round in 1 2 3; do satellite_backhaul; done')
                self.assertEqual((result.returncode, result.stderr, self.calls('wifi')), (0, '', []))

    def test_the_daemon_takes_care_of_the_5g(self):
        self.satellite()
        self.answer({'network.interface.lan status': {'data': {'dhcpserver': '192.0.2.1'}}})
        self.tool('iw', 'echo "Not connected."')
        self.tool('ping')
        self.tool('wifi', 'kill $PPID')
        self.write('calls', '')
        self.run_mesh('daemon')
        self.assertEqual(self.calls('wifi'), [['wifi', 'reload']])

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
        self.write('sys/class/net/lo/address', '00:00:00:00:00:00\n')
        addresses = {path.read_text().strip() for path in (self.root / 'sys/class/net').glob('*/address')} - {'00:00:00:00:00:00'}
        self.assertGreater(len(addresses), 1)
        self.assertEqual(self.report(), {'id': self.OWN.replace(':', ''), 'model': 'tr3000', 'hostname': 'a"b\\c', 'applied': 'f' * 32, 'backhaul': 'wireless',
                                         'signal': -48, 'rx_rate': 1200.9, 'tx_rate': None, 'clients': 3, 'macs': ','.join(sorted(addresses)), 'wired': ''})

    def test_report_says_wired_when_backhaul_port_is_blocked(self):
        for state, expected in (('4', 'wired'), ('3', 'wireless')):
            self.write('sys/class/net/phy1-sta0/brport/state', state + '\n')
            self.assertEqual(self.report()['backhaul'], expected)
        self.tool('iw', 'echo "Not connected."')
        self.radio(sta=None)
        report = self.report()
        self.assertEqual((report['backhaul'], report['signal'], report['rx_rate'], report['clients']), ('wired', None, None, 0))

    def test_devices_on_the_ports_are_reported(self):
        main, device, phone, own = (':'.join(['02', '00', '00', '00', '01', n]) for n in ('01', '02', '03', '04'))
        for number, port in enumerate(('eth0', 'eth1', 'phy1-ap0', 'phy1-sta0'), 1):
            self.write(f'sys/class/net/br-lan/brif/{port}/state', '3')
            self.write(f'sys/class/net/{port}/brport/port_no', hex(number) + '\n')
        for port in ('phy1-ap0', 'phy1-sta0'):
            (self.root / f'sys/class/net/{port}/phy80211').mkdir(parents=True, exist_ok=True)
        self.tool('ip', f'case "$*" in *route*) echo "default via 192.168.1.1 proto static" ;; *neigh*) echo "192.168.1.1 lladdr {main} DELAY" ;; esac')
        for up, wanted in ((4, device), (2, device), (1, '')):
            # The port to the main router has everything that is there as well.
            self.tool('brctl', f"printf 'port no\\tmac addr\\tis local?\\tageing timer\\n  {up}\\t{main}\\tno\\t0.1\\n  1\\t{device}\\tno\\t0.1\\n  3\\t{phone}\\tno\\t0.1\\n  1\\t{own}\\tyes\\t0.1\\n'")
            with self.subTest(up=up):
                self.assertEqual(self.report()['wired'], wanted)
        self.tool('ip')
        self.assertEqual(self.report()['wired'], '')

    def test_clock_follows_the_main_router_but_never_back(self):
        self.tool('date', 'case "$1" in +%s) echo 1765794000 ;; esac')
        for told, wanted in (('1766414400', ['date', '-s', '@1766414400']), ('1765794006', ['date', '-s', '@1765794006']), ('1765794005', None),
                             ('1765000000', None), ('99999999999', None), ('1;reboot', None), ('', None)):
            with self.subTest(told=told):
                self.write('calls', '')
                result = self.run_mesh('report', *([told] if told else []))
                self.assertEqual((result.returncode, result.stderr), (0, ''))
                self.assertEqual(self.calls('date', '-s'), [wanted] if wanted else [])

    def test_leave_resets(self):
        for state, expected in (('satellite', [['firstboot', '-y'], ['reboot']]), ('joining', [['firstboot', '-y'], ['reboot']]), ('standalone', []), ('fresh', [])):
            self.write('calls', '')
            self.replace({**self.ROUTER, 'tr3600_mesh.node.state': state})
            result = self.run_mesh('leave')
            self.assertEqual((result.returncode == 0, result.stdout, self.resets()), (bool(expected), 'ok\n' if expected else '', expected))

    def test_a_failed_reset_is_no_success(self):
        # The main router would forget a satellite that still is one.
        self.tool('firstboot', 'exit 255')
        for state in ('satellite', 'joining'):
            self.write('calls', '')
            self.replace({**self.ROUTER, 'tr3600_mesh.node.state': state})
            result = self.run_mesh('leave')
            self.assertEqual((result.returncode, self.resets()), (1, [['firstboot', '-y']]))
            self.assertIn('reset failed', result.stderr)
        # When the time is over, each daemon that procd starts tries it again.
        self.joining()
        self.note('deadline', '1000')
        self.write('calls', '')
        for _ in range(2):
            self.assertEqual(self.run_mesh('daemon').returncode, 0)
        self.assertEqual((self.resets(), self.state()), ([['firstboot', '-y']] * 2, 'joining'))

    def test_apply_after_a_restart(self):
        self.joining()
        self.restart()
        self.assertEqual(self.run_mesh('apply', stdin=self.payload()).returncode, 0)
        self.assertEqual((self.root / 'var/run/tr3600-mesh').stat().st_mode & 0o777, 0o700)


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


class MainRouter(MeshShell):
    """A main router, and the satellite that it talks to."""
    NEW, LEASED = (':'.join(['02', '00', '00', '00', '0a', end]) for end in ('bc', 'bd'))
    ID, NAME, IP = '020000000abc', 'cudy-tr3000-0abc', '192.168.1.2'
    MESSAGE = '主路由需工作在路由模式并分配地址才能组网\n'
    KEY = 'ssh-ed25519 AAAAC3+/='
    ROUTER = {
        'tr3600_mesh.node': 'node', 'tr3600_mesh.main': 'main', 'tr3600_mesh.node.state': 'standalone',
        'wireless.radio0': 'wifi-device', 'wireless.radio0.band': '2g',
        'wireless.radio1': 'wifi-device', 'wireless.radio1.band': '5g', 'wireless.radio1.country': 'CN',
        'wireless.default_radio0': 'wifi-iface', 'wireless.default_radio0.device': 'radio0', 'wireless.default_radio0.mode': 'ap',
        'wireless.default_radio0.ssid': 'Home', 'wireless.default_radio0.encryption': 'psk2', 'wireless.default_radio0.key': 'password',
        'wireless.default_radio0.ieee80211k': '0',
        'wireless.default_radio1': 'wifi-iface', 'wireless.default_radio1.device': 'radio1', 'wireless.default_radio1.mode': 'ap',
        'wireless.default_radio1.ssid': 'Home 5G', 'wireless.default_radio1.encryption': 'sae', 'wireless.default_radio1.key': 'password5',
        'network.cfg010f15': 'device', 'network.cfg010f15.name': 'br-lan', 'network.cfg010f15.type': 'bridge', 'network.cfg010f15.priority': '32768',
        'network.lan': 'interface', 'network.lan.device': 'br-lan', 'network.lan.proto': 'static',
        'dhcp.lan': 'dhcp', 'dhcp.lan.interface': 'lan', 'dhcp.lan.dhcpv4': 'server', 'system.cfg01e48a': 'system', 'system.cfg01e48a.hostname': 'Main',
    }
    FORMED = {'tr3600_mesh.main.backhaul_ssid': 'TR-MESH-0a1b2c', 'tr3600_mesh.main.backhaul_key': 'b' * 63}
    SATELLITE = {f'tr3600_mesh.{ID}': 'satellite', f'tr3600_mesh.{ID}.name': NAME, f'tr3600_mesh.{ID}.mac': LEASED,
                 f'tr3600_mesh.{ID}.hostkey': 'ssh-ed25519 AAAAhost'}
    # Whenever a script sleeps: note what the interface for pairing is made of, and give its guest an address.
    JOIN = r"""
        [ -e "$MESH_ROOT/nobody" ] || perl -0777 -ne '
            my ($now) = /"now": (\{.*?\})/s;
            exit if $now !~ /mesh_pair.vendor_elements": "([0-9a-f]+)"/;
            my (undef, undef, undef, $token) = split /;/, pack("H*", substr $1, 12);
            open(my $pair, ">", "$ENV{MESH_ROOT}/pair") or die; print $pair $now;
            open(my $lease, ">>", "$ENV{MESH_ROOT}/tmp/dhcp.leases") or die; print $lease "1 LEASED IP meshjoin-$token *\n";
        ' "$MESH_ROOT/uci.json"
    """.replace('LEASED', LEASED).replace('IP', IP)
# dbclient with a satellite behind it. Like the real one it notes a new host key only with -y, and refuses a wrong one.
    # At the address in the file "liar" there is somebody else, who takes everything.
    SATELLITE_ANSWERS = r"""
        for word in "$@"; do case "$word" in root@*) host=${word#root@} ;; esac; done
        read -r key < "$MESH_ROOT/hostkey"
        line="$host ssh-ed25519 $key"
        known="$HOME/.ssh/known_hosts"
        case " $* " in *' -y '*) [ -e "$known" ] || { mkdir -p "$HOME/.ssh"; echo "$line" > "$known"; } ;; esac
        found=
        while read -r other; do [ "$other" != "$line" ] || found=1; done < "$known"
        [ -n "$found" ] || exit 1
        if [ -e "$MESH_ROOT/liar" ] && [ "$host" = "$(cat "$MESH_ROOT/liar")" ]; then
            case "$*" in *' proof '*) cat "$MESH_ROOT/lie"; exit ;; esac
            cat > "$MESH_ROOT/leaked"
            exit
        fi
        case "$*" in
            *' proof '*) NONCE=${word##* } perl -MDigest::SHA=sha256_hex -0777 -ne '
                my $store = $_;
                my ($ssid, $key) = map { $store =~ /"tr3600_mesh.main.backhaul_$_": "([^"]*)"/ } qw(ssid key);
                print sha256_hex("tr3600-mesh-proof\n$ENV{NONCE}\n$ssid\n$key\n"), "\n"' "$MESH_ROOT/uci.json" ;;
            *' leave') [ -e "$MESH_ROOT/deaf" ] || echo ok ;;
            *' apply') cat > "$MESH_ROOT/sent"; [ ! -e "$MESH_ROOT/busy" ] || { rm "$MESH_ROOT/busy"; exit 1; }
                [ ! -e "$MESH_ROOT/interrupt" ] || kill -"$(cat "$MESH_ROOT/interrupt")" "$(cat "$MESH_ROOT/main")"
                [ -e "$MESH_ROOT/refuses" ] || echo "ok $(md5sum < "$MESH_ROOT/sent" | cut -c 1-32)" ;;
        esac
    """

    def setUp(self):
        super().setUp()
        self.write('proc/uptime', '1000.25 9.00\n')
        self.write('etc/shadow', 'root:$5$salt$hash:1:0:99999:7:::\n')
        self.write('tmp/dhcp.leases', '')
        self.write('hostkey', 'AAAAhost\n')
        self.write('etc/init.d/usteer', FAKE_SHELL + '[ "$1" != enabled ] || [ -e "$MESH_ROOT/usteer-enabled" ]\n', 0o755)
        self.write('etc/tr3600-mesh/id_ed25519', 'key')
        self.tool('sleep', SLEEP)
        self.write('hook', self.JOIN)
        self.tool('timeout', '! ( : >&9 ) 2>/dev/null && ! ( : >&8 ) 2>/dev/null || : > "$MESH_ROOT/lock-kept"\nshift\nexec "$@"')
        self.tool('dbclient', self.SATELLITE_ANSWERS)
        self.tool('dropbearkey', f'case "$1" in -y) echo "Public key portion is:"; echo "{self.KEY} root@x"; echo "Fingerprint: x" ;; *) echo new > "$4"; : > "$4.pub" ;; esac')
        self.write('var/run/tr3600-mesh/found', f'{self.NEW} -50 tr3000\n')
        self.configure(self.ROUTER)
        self.answer({'service event': None, 'service set': None, 'hostapd.phy1-ap2 get_status': {'status': 'ENABLED'}, 'hostapd.phy1-ap2 wps_start': None,
                     'network.wireless status': {'radio1': {'up': True, 'pending': False, 'interfaces': [
                         {'section': 'default_radio1', 'ifname': 'phy1-ap0'}, {'section': 'mesh_pair', 'ifname': 'phy1-ap2'}]}}})

    def replace(self, settings, staged={}):
        self.write('uci.json', json.dumps({'saved': settings, 'now': {**settings, **staged}}))

    def store(self):
        return json.loads((self.root / 'uci.json').read_text(encoding='utf-8'))

    def main(self, code, *args, stdin=''):
        libraries = ''.join(f'. "{self.root}/usr/lib/tr3600-mesh/{name}.sh"\n' for name in ('fresh', 'satellite', 'main', 'dfs'))
        return self.run_common(libraries + code, *args, stdin=stdin)

    def progress(self):
        return json.loads((self.root / 'var/run/tr3600-mesh/pair.json').read_text(encoding='utf-8'))

    def usteer(self):
        return [call[1] for call in self.calls('usteer') if call[1] not in ('enabled', 'running')]

    def start(self):
        """Run the init script: the instances it wants."""
        return self.execute('-c', 'procd_open_instance() { echo "$1"; }; procd_set_param() { :; }; procd_close_instance() { :; }\n'
                                  f'. "{self.root}/etc/init.d/tr3600-mesh"\nstart_service')


class Main(MainRouter):
    """The main router: it finds a fresh router, adds it and sends it its settings."""

    def nothing_left(self):
        self.assertEqual([key for data in self.store().values() for key in data if 'mesh_pair' in key], [])

    def pair(self, stage='done'):
        """Run the background part. Gives the settings of the interface for pairing."""
        result = self.run_mesh('pair', self.NEW)
        self.assertEqual((result.returncode == 0, self.progress()['stage']), (stage == 'done', stage), result.stderr)
        self.nothing_left()
        self.assertFalse((self.root / 'lock-kept').exists())
        self.assertEqual(self.calls('wifi')[-1], ['wifi', 'reload'])
        path = self.root / 'pair'
        found = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        return {key.split('.')[2]: value for key, value in found.items() if key.startswith('wireless.mesh_pair.')}

    def refused(self, message, bssid=MainRouter.NEW):
        """Adding fails with this message and changes nothing."""
        before = self.store()
        result = self.run_mesh('add', bssid)
        self.assertEqual((result.returncode, result.stdout), (1, ''))
        self.assertRegex(result.stderr, message)
        self.assertEqual((self.store(), self.calls('wifi'), self.calls('ubus', 'call', 'service', 'set')), (before, [], []))

    # Whether a router may be added

    def test_bypass_main_cannot_add(self):
        # Without dhcpv4, dnsmasq of this image gives out no addresses.
        for change in ({'network.lan.proto': 'dhcp'}, {'dhcp.lan.ignore': '1'}, {'dhcp.lan.dhcpv4': 'disabled'}, {'dhcp.lan.dhcpv4': None}, {'dhcp.lan.interface': 'guest'}):
            with self.subTest(change=change):
                self.replace({key: value for key, value in {**self.ROUTER, **change}.items() if value is not None})
                self.refused(f'^{self.MESSAGE}$')
        self.replace(self.ROUTER)
        self.assertEqual(self.main('main_eligible').returncode, 0)
        # The section may have another name, as only its interface counts.
        self.replace({key.replace('dhcp.lan', 'dhcp.cfg02'): value for key, value in self.ROUTER.items()})
        self.assertEqual(self.main('main_eligible').returncode, 0)

    def test_settings_that_cannot_be_sent_are_refused_first(self):
        band = 'wireless.default_radio1'
        for change, message in (({f'{band}.encryption': 'wpa3-mixed'}, '5G.*加密'), ({f'{band}.disabled': '1'}, '5G.*关闭'), ({'wireless.radio0.disabled': '1'}, '2.4G.*关闭'),
                                ({f'{band}.mode': 'sta'}, '没有找到 5G'), ({f'{band}.key': 'secret-1\n'}, '5G.*换行'), ({f'{band}.ssid': 'a\nb'}, '5G.*换行'),
                                ({f'{band}.key': ''}, '5G.*无效'), ({'system.cfg01e48a.hostname': 'a\nb'}, '主机名'), ({'wireless.radio1.country': 'C1'}, '国家'),
                                ({'tr3600_mesh.node.state': 'satellite'}, '不能添加')):
            with self.subTest(change=change):
                self.replace({key: value for key, value in {**self.ROUTER, **change}.items() if value})
                self.refused(message)
        self.replace(self.ROUTER)
        for bssid in ('', 'x', self.NEW.upper(), self.NEW + '\n', self.NEW + ':00', self.NEW.replace(':', '-')):
            self.refused('地址无效', bssid)
        self.write('etc/shadow', 'root:::0:99999:7:::\n')
        self.refused('管理密码')

    def test_unsaved_changes_of_others_are_not_saved(self):
        self.replace(self.ROUTER, {'wireless.default_radio0.ssid': 'half'})
        self.refused('未保存')
        # What an earlier pairing has left is no reason to save them either; both can wait.
        left = {'wireless.mesh_bh': 'wifi-iface', 'network.cfg010f15.stp': '1'}
        self.replace({**self.ROUTER, **self.FORMED, **left}, {'wireless.default_radio0.ssid': 'half', 'wireless.mesh_pair': 'wifi-iface'})
        result = self.run_mesh('add', self.NEW)
        self.assertEqual(result.returncode, 1)
        self.assertIn('未保存', result.stderr)
        self.main('main_recover')
        self.assertEqual(self.store(), {'saved': {**self.ROUTER, **self.FORMED, **left}, 'now': {**self.ROUTER, **self.FORMED, **left, 'wireless.default_radio0.ssid': 'half'}})
        # But what a killed main_form has staged is from here.
        self.write('var/run/tr3600-mesh/forming', '')
        self.main('main_recover')
        self.assertEqual({key: value for key, value in self.settings().items() if key not in self.ROUTER}, {})

    def test_add_starts_one_pairing_with_procd(self):
        result = self.run_mesh('add', self.NEW)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        # Not in the cgroup of the caller, nor in that of our daemon.
        call = self.calls('ubus', 'call', 'service', 'set')[0]
        self.assertEqual(json.loads(call[4]), {'name': 'tr3600-mesh-pair', 'instances': {'pair': {
            'command': [f'{self.root}/usr/libexec/tr3600-mesh', 'pair', self.NEW], 'stderr': True}}})
        self.assertEqual(self.progress()['stage'], 'pairing')
        # Now it runs, or has just begun to.
        self.write('calls', '')
        self.answer({'service list': {'tr3600-mesh-pair': {'instances': {'pair': {'running': True}}}}})
        self.refused('另一台')
        self.assertEqual(json.loads(self.run_mesh('progress').stdout)['stage'], 'pairing')
        self.answer({'service list': {}})
        with (self.root / 'var/run/tr3600-mesh/pair.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.refused('另一台')
            # main_add may be about to start it.
            self.assertEqual(json.loads(self.run_mesh('progress').stdout)['stage'], 'pairing')
        # It was killed. The first to notice cleans up.
        self.replace(self.ROUTER, {'wireless.mesh_pair': 'wifi-iface'})
        self.assertEqual(json.loads(self.run_mesh('progress').stdout)['stage'], 'failed')
        self.nothing_left()
        self.assertEqual(self.calls('wifi'), [['wifi', 'reload']])

    # Searching

    def test_scan_lists_only_fresh_routers(self):
        text = (ROOT / 'tests/fixtures/mesh/iw-scan-tr3600.txt').read_text(encoding='utf-8')
        text = re.sub('@MAC(.)@', lambda found: ':'.join(['02', '00', '00', '00', '00', '0' + found[1]]), text)
        lines = []
        for block in re.split(r'(?m)^BSS ', text)[1:]:
            mark = re.search(r'OUI 02:54:52, data: 6d((?: [0-9a-f]{2})+)', block)
            if mark:
                lines.append((block[:17], int(float(re.search(r'signal: (\S+)', block)[1])), bytes.fromhex(mark[1]).decode()))
        self.assertEqual(len(lines), 1)
        bad = [(self.NEW, -40, f'1;invite;{self.NEW};0a1b2c3d;CN'), (self.NEW, -40, '1;fresh;tr3600"'), (self.NEW, -40, '1;fresh;x'),
               ('$(x)', -40, '1;fresh;tr3600'), (self.NEW, '1,2', '1;fresh;tr3600'), (self.NEW, -40, '2;fresh;tr3600')]
        self.write('scan', ''.join('\t'.join(map(str, line)) + '\n' for line in bad + lines * 2))
        self.write('usr/libexec/tr3600-mesh-scan', FAKE_SHELL + 'cat "$MESH_ROOT/scan"\n', 0o755)
        result = self.run_mesh('scan')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(json.loads(result.stdout), [{'bssid': lines[0][0], 'model': lines[0][2].split(';')[2], 'signal': lines[0][1]}])
        self.assertEqual(self.calls('tr3600-mesh-scan'), [['tr3600-mesh-scan', 'phy1-ap0']])
        self.write('scan', '')
        self.assertEqual(json.loads(self.run_mesh('scan').stdout), [])
        self.write('usr/libexec/tr3600-mesh-scan', '#!/bin/sh\nexit 1\n', 0o755)
        result = self.run_mesh('scan')
        self.assertEqual((result.returncode, result.stdout), (1, ''))
        self.assertIn('搜索失败', result.stderr)

    # Adding

    def test_background_radar_is_left_to_the_user(self):
        for value in ('0', '1'):
            with self.subTest(value=value):
                self.replace({**self.ROUTER, 'wireless.radio1.background_radar': value})
                self.assertEqual(self.main('main_form').returncode, 0)
                self.assertEqual(self.settings()['wireless.radio1.background_radar'], value)
                self.assertEqual(self.main('main_teardown').returncode, 0)
                self.assertEqual(self.settings()['wireless.radio1.background_radar'], value)

    def test_first_add_forms_the_mesh(self):
        (self.root / 'etc/tr3600-mesh/id_ed25519').unlink()
        self.pair()
        after = self.settings()
        backhaul = {key.split('.')[2]: value for key, value in after.items() if key.startswith('wireless.mesh_bh.')}
        ssid, key = backhaul.pop('ssid'), backhaul.pop('key')
        self.assertRegex(ssid, '^TR-MESH-[0-9a-f]{6}$')
        self.assertRegex(key, '^[0-9a-f]{63}$')
        self.assertEqual(backhaul, {'device': 'radio1', 'mode': 'ap', 'network': 'lan', 'hidden': '1', 'encryption': 'psk2', 'multi_ap': '1', 'wds': '1'})
        self.assertEqual((after['tr3600_mesh.main.backhaul_ssid'], after['tr3600_mesh.main.backhaul_key']), (ssid, key))
        self.assertEqual([after[f'network.cfg010f15.{name}'] for name in ('stp', 'priority')], ['1', '4096'])
        self.assertNotIn('wireless.radio1.background_radar', after)
        self.assertEqual([after[f'wireless.default_radio{n}.{name}'] for n in (0, 1) for name in ('ieee80211k', 'bss_transition')], ['1'] * 4)
        self.assertEqual(self.usteer(), ['enable', 'start'])
        self.assertEqual(sorted(path.name for path in (self.root / 'etc/tr3600-mesh').iterdir()), ['id_ed25519'])
        satellite = {name: after[f'tr3600_mesh.{self.ID}.{name}'] for name in ('bssid', 'model', 'name', 'mac', 'hostkey')}
        self.assertEqual(satellite, {'bssid': self.NEW, 'model': 'tr3000', 'name': self.NAME, 'mac': self.LEASED, 'hostkey': 'ssh-ed25519 AAAAhost'})
        # Anybody may see what programs are started with.
        started = '\n'.join(' '.join(call) for call in self.calls() if call[0] != 'batch')
        for secret in (key, 'password', '$5$salt$hash'):
            self.assertNotIn(secret, started)
        self.assertRegex(after[f'tr3600_mesh.{self.ID}.added'], '^[0-9]+$')
        self.assertTrue((self.root / f'var/run/tr3600-mesh/{self.ID}.added').exists())
        # The init script starts the daemon for it.
        self.assertEqual(json.loads(self.calls('ubus', 'call', 'service', 'event')[0][4])['data'], {'package': 'tr3600_mesh'})
        # The second one changes nothing but its own section.
        self.write('calls', '')
        self.write('tmp/dhcp.leases', '')
        self.pair()
        now = self.settings()
        now[f'tr3600_mesh.{self.ID}.added'] = after[f'tr3600_mesh.{self.ID}.added']
        self.assertEqual((now, self.usteer()), (after, []))
        self.assertEqual([call[-1] for call in self.calls('uci') if 'commit' in call], ['tr3600_mesh'])
        self.assertEqual(self.calls('wifi'), [['wifi', 'reload']] * 2)

    def test_pairing_bss_ignores_fronthaul_encryption(self):
        for encryption, country in (('sae', 'CN'), ('none', ''), ('psk-mixed', 'DE')):
            with self.subTest(encryption=encryption):
                self.replace({**self.ROUTER, 'wireless.default_radio1.encryption': encryption, 'wireless.radio1.country': country or '00'})
                self.write('tmp/dhcp.leases', '')
                pair = self.pair()
                saved = self.settings()
                self.assertEqual({name: pair[name] for name in ('device', 'mode', 'encryption', 'wps_pushbutton', 'multi_ap', 'multi_ap_backhaul_ssid', 'multi_ap_backhaul_key')},
                                 {'device': 'radio1', 'mode': 'ap', 'encryption': 'psk2', 'wps_pushbutton': '1', 'multi_ap': '2',
                                  'multi_ap_backhaul_ssid': saved['wireless.mesh_bh.ssid'], 'multi_ap_backhaul_key': saved['wireless.mesh_bh.key']})
                token = re.search('meshjoin-([0-9a-f]{8}) ', (self.root / 'tmp/dhcp.leases').read_text())[1]
                payload = f"1;invite;{self.NEW};{token};{country or '00'}"
                self.assertEqual(pair['vendor_elements'], self.run_common('mesh_ie_hex "$1"', payload).stdout.strip())
                self.assertEqual([saved[f'wireless.default_radio1.{name}'] for name in ('ssid', 'encryption', 'key')], ['Home 5G', encryption, 'password5'])

    def test_pairing_bss_removed_on_failure(self):
        self.write('nobody', '')
        os.environ['MESH_PAIR_TIMEOUT'] = '30'
        self.addCleanup(os.environ.pop, 'MESH_PAIR_TIMEOUT')
        self.pair('failed')
        self.assertIn('没有响应', self.progress()['message'])
        self.assertIn('约 7 分钟后再搜索', self.progress()['message'])
        self.assertLess(float((self.root / 'proc/uptime').read_text().split()[0]), 1100)
        # As it was before, options that were not set too.
        self.assertEqual(self.settings(), self.ROUTER)
        self.assertEqual(self.usteer(), ['enable', 'start', 'disable', 'stop'])
        (self.root / 'nobody').unlink()
        self.write('refuses', '')
        self.write('usteer-enabled', '')
        self.write('calls', '')
        self.pair('failed')
        self.assertIn('没有发送成功', self.progress()['message'])
        self.assertEqual(self.settings(), self.ROUTER)
        # A bounded number of times, and then it need not wait for its time limit.
        self.assertEqual([call[-1].split()[1] for call in self.calls('dbclient')], ['proof'] + ['apply'] * 5 + ['leave'])
        # The owner had it on before.
        self.assertEqual(self.usteer(), ['enable', 'start'])
        self.assertNotIn('password', self.progress()['message'])
        # It may have taken them, so it stays in the list unless it has left for certain.
        self.write('deaf', '')
        self.pair('failed')
        self.assertIn('列表', self.progress()['message'])
        self.assertEqual(self.settings()[f'tr3600_mesh.{self.ID}.mac'], self.LEASED)
        self.assertIn('wireless.mesh_bh', self.settings())
        self.replace(self.ROUTER)
        self.write('nobody', '')
        # The mesh of others stays.
        self.configure({**self.FORMED, **self.SATELLITE, 'wireless.mesh_bh': 'wifi-iface'})
        before = self.settings()
        self.pair('failed')
        self.assertEqual(self.settings(), before)

    def test_a_busy_satellite_is_asked_again(self):
        self.write('busy', '')
        self.pair()
        self.assertEqual(len(self.calls('dbclient')), 3)

    def test_an_interruption_while_sending_leaves_a_satellite(self):
        # TERM, and KILL for a power cut. The satellite took the settings and has no time limit any more.
        code = f'echo $$ > "$MESH_ROOT/main"\n. "{self.root}/usr/libexec/tr3600-mesh"'
        start = f'procd_open_instance() {{ echo "$1"; }}; procd_set_param() {{ :; }}; procd_close_instance() {{ :; }}\n. "{self.root}/etc/init.d/tr3600-mesh"\nstart_service'
        for name in ('TERM', 'KILL'):
            with self.subTest(signal=name):
                self.replace(self.ROUTER)
                self.write('tmp/dhcp.leases', '')
                self.write('var/run/tr3600-mesh/found', f'{self.NEW} -50 tr3000\n')
                self.write('interrupt', name)
                result = self.execute('-c', code, 'sh', 'pair', self.NEW)
                self.assertEqual(result.returncode, {'TERM': 143, 'KILL': -9}[name])
                (self.root / 'interrupt').unlink()
                # The page tells the same, whoever has to notice.
                shown = json.loads(self.run_mesh('progress').stdout)
                self.assertEqual(shown['stage'], 'failed')
                self.assertIn('已留在列表中，稍后会自动同步', shown['message'])
                # Whoever notices the end lets the init script start the daemon.
                self.assertEqual(len(self.calls('ubus', 'call', 'service', 'event')), {'TERM': 1, 'KILL': 2}[name])
                self.nothing_left()
                self.restart()
                self.assertEqual(self.execute('-c', start).stdout, 'daemon\nradar\n')
                after = self.settings()
                self.assertEqual((after['wireless.mesh_bh.mode'], after[f'tr3600_mesh.{self.ID}'], after[f'tr3600_mesh.{self.ID}.name']), ('ap', 'satellite', self.NAME))
                # The settings can be sent again later, and are the same.
                sent = (self.root / 'sent').read_text(encoding='utf-8')
                result = self.main('main_payload "$1" | main_ssh "$1" "tr3600-mesh apply"', self.ID)
                self.assertEqual(result.stdout, f'ok {hashlib.md5(sent.encode()).hexdigest()}\n')
                self.assertNotIn('leave', str(self.calls('dbclient')))

    def test_a_killed_pairing_tells_whether_the_router_is_in_the_list(self):
        code = f'echo $$ > "$MESH_ROOT/main"\n. "{self.root}/usr/libexec/tr3600-mesh"'
        kill = 'kill -KILL "$(cat "$MESH_ROOT/main")"'
        old = {**self.FORMED, **self.SATELLITE, 'wireless.mesh_bh': 'wifi-iface', f'tr3600_mesh.{self.ID}.added': '1600000000'}
        saved = f'''perl -0777 -ne 'exit !/"saved": \\{{[^}}]*"tr3600_mesh.{self.ID}.hostkey"/' "$MESH_ROOT/uci.json" && '''
        # While it waits for the router, which may have been a satellite before; and right after the commit.
        for before, tool, body, listed in (({}, 'sleep', kill, False), (old, 'sleep', kill, False), ({}, 'sync', saved + kill, True)):
            with self.subTest(tool=tool, again=bool(before)):
                self.replace({**self.ROUTER, **before})
                self.write('tmp/dhcp.leases', '')
                self.assertEqual(self.run_mesh('add', self.NEW).returncode, 0)
                self.tool(tool, body)
                self.assertEqual(self.execute('-c', code, 'sh', 'pair', self.NEW).returncode, -9)
                self.tool('sleep', SLEEP)
                self.tool('sync')
                shown = json.loads(self.run_mesh('progress').stdout)
                self.assertEqual((shown['stage'], '已留在列表中' in shown['message'], '请重试' in shown['message']), ('failed', listed, not listed))
                self.nothing_left()

    def test_only_the_router_that_did_wps_gets_the_settings(self):
        liar = '192.168.1.66'
        self.write('liar', liar)
        # The name goes to the last one that asks for it.
        self.write('hook', f'[ -s "$MESH_ROOT/tmp/dhcp.leases" ] || again=1\n{self.JOIN}\n[ -z "$again" ] || sed "s/ {self.LEASED} [^ ]*/ {self.NEW} {liar}/" "$MESH_ROOT/tmp/dhcp.leases" > "$MESH_ROOT/new" && '
                           '[ -z "$again" ] || mv "$MESH_ROOT/new" "$MESH_ROOT/tmp/dhcp.leases"')
        for lie in ('', 'f' * 64 + '\n'):
            with self.subTest(lie=lie):
                self.write('lie', lie)
                self.write('tmp/dhcp.leases', '')
                self.write('calls', '')
                self.pair()
                hosts = [call[-2] for call in self.calls('dbclient')]
                self.assertEqual((hosts[0], hosts[-1], len(hosts)), (f'root@{liar}', f'root@{self.IP}', 3))
                self.assertFalse((self.root / 'leaked').exists())
                self.assertEqual(self.settings()[f'tr3600_mesh.{self.ID}.mac'], self.LEASED)
        # Alone it gets nothing for the whole time, and a new question each time.
        self.replace(self.ROUTER)
        self.write('liar', self.IP)
        self.write('hook', self.JOIN)
        self.write('calls', '')
        self.pair('failed')
        asked = [call[-1] for call in self.calls('dbclient')]
        self.assertGreater(len(asked), 1)
        self.assertEqual(len(set(asked)), len(asked))
        for question in asked:
            self.assertRegex(question, ' proof [0-9a-f]{32}$')
        self.assertFalse((self.root / 'leaked').exists())
        self.assertEqual(self.settings(), self.ROUTER)

    def test_wps_waits_for_the_reload(self):
        # Until then the interface may be that of an earlier pairing.
        self.answer({'network.wireless status': {'radio1': {'up': True, 'pending': True, 'interfaces': [{'section': 'mesh_pair', 'ifname': 'phy1-ap2'}]}}})
        self.pair('failed')
        self.assertEqual([call for call in self.calls('ubus') if 'wps_start' in call], [])

    def test_a_pairing_that_is_stopped_cleans_up(self):
        self.write('hook', 'kill -TERM $PPID')
        for status in ('DFS', 'ENABLED'):
            with self.subTest(status=status):
                self.answer({'hostapd.phy1-ap2 get_status': {'status': status}})
                self.pair('failed')
                self.assertIn('中断', self.progress()['message'])
                self.assertEqual(self.settings(), self.ROUTER)

    def test_leftovers_of_a_power_cut_go_at_the_next_start(self):
        # Somebody saved the staged settings, and there is no satellite yet.
        old = {'tr3600_mesh.main.saved_priority': '32768', 'tr3600_mesh.main.saved_2g': 'default_radio0', 'tr3600_mesh.main.saved_2g_ieee80211k': '0'}
        changed = {'wireless.mesh_bh': 'wifi-iface', 'wireless.mesh_bh.mode': 'ap', 'network.cfg010f15.stp': '1',
                   'network.cfg010f15.priority': '4096', 'wireless.default_radio0.ieee80211k': '1', 'wireless.default_radio1.bss_transition': '1'}
        pair = {'wireless.mesh_pair': 'wifi-iface', 'wireless.mesh_pair.mode': 'ap'}
        self.replace({**self.ROUTER, **self.FORMED, **old, **changed, **pair})
        self.restart()
        start = f'procd_open_instance() {{ echo "$1"; }}; procd_set_param() {{ :; }}; procd_close_instance() {{ :; }}\n. "{self.root}/etc/init.d/tr3600-mesh"\nstart_service'
        # Not while a router is being added.
        self.answer({'service list': {'tr3600-mesh-pair': {'instances': {'pair': {'running': True}}}}})
        self.execute('-c', start)
        self.assertEqual(self.calls('wifi'), [])
        self.answer({'service list': {}})
        result = self.execute('-c', start)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        self.assertEqual((self.settings(), self.calls('wifi')), (self.ROUTER, [['wifi', 'reload']]))
        # A mesh stays, and a router without one is left alone.
        self.replace({**self.ROUTER, **self.FORMED, **changed, **pair, **self.SATELLITE})
        self.assertEqual(self.execute('-c', start).stdout, 'daemon\nradar\n')
        self.assertEqual(self.settings(), {**self.ROUTER, **self.FORMED, **changed, **self.SATELLITE})
        self.replace(self.ROUTER)
        self.write('calls', '')
        self.execute('-c', start)
        self.assertEqual([call for call in self.calls() if call[0] != 'uci' or 'set' in call or 'commit' in call], [])

    def test_only_saved_satellites_count(self):
        self.replace(self.ROUTER, self.SATELLITE)
        self.assertEqual(self.run_common('mesh_has_satellites').returncode, 1)
        self.assertEqual(self.run_mesh('daemon').returncode, 0)
        self.configure(self.SATELLITE)
        self.assertEqual(self.run_common('mesh_satellites').stdout, self.ID + '\n')

    # The settings for a satellite

    def payload(self):
        result = self.main('main_payload "$1"', self.ID)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return result.stdout

    def test_payload_for_every_encryption(self):
        for encryption in ('none', 'psk2', 'sae', 'sae-mixed'):
            with self.subTest(encryption=encryption):
                self.replace({**self.ROUTER, **self.FORMED, **self.SATELLITE, **{f'wireless.default_radio{n}.encryption': encryption for n in (0, 1)},
                              'wireless.default_radio1.hidden': 'on'})
                key = {'none': ('', '')}.get(encryption, ('password', 'password5'))
                self.assertEqual(self.payload(), ''.join(line + '\n' for line in (
                    'version=1', 'main_id=0a1b2c', 'main_name=Main', f'main_pubkey={self.KEY}', f'hostname={self.NAME}', 'root_hash=$5$salt$hash', 'country=CN',
                    'backhaul_ssid=TR-MESH-0a1b2c', 'backhaul_key=' + 'b' * 63,
                    'fh_2g_ssid=Home', f'fh_2g_encryption={encryption}', f'fh_2g_key={key[0]}', 'fh_2g_hidden=0',
                    'fh_5g_ssid=Home 5G', f'fh_5g_encryption={encryption}', f'fh_5g_key={key[1]}', 'fh_5g_hidden=1')))

    def test_payload_round_trip_keeps_odd_values(self):
        odd = ('a b', '"q\'', 'k=v;w', 'back\\slash', '中文网络')
        for turn in range(0, len(odd), 2):
            values = [odd[(turn + n) % len(odd)] for n in range(5)]
            names = ('system.cfg01e48a.hostname', *(f'wireless.default_radio{n}.{name}' for n in (0, 1) for name in ('ssid', 'key')))
            with self.subTest(values=values):
                self.replace({**self.ROUTER, **self.FORMED, **self.SATELLITE, **dict(zip(names, values))})
                payload = self.payload()
                self.replace({**Satellite.ROUTER, 'tr3600_mesh.node.state': 'joining', 'wireless.mesh_bh_sta': 'wifi-iface'})
                result = self.run_mesh('apply', stdin=payload)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, f'ok {hashlib.md5(payload.encode()).hexdigest()}\n', ''))
                after = self.settings()
                self.assertEqual([after[name] for name in ('tr3600_mesh.link.main_name', *names[1:])], values)

    # Talking to it

    def test_stale_host_key_is_forgotten(self):
        # A satellite that was reset has a new key, here at its old address and with its old section.
        self.configure({**self.FORMED, **self.SATELLITE, 'wireless.mesh_bh': 'wifi-iface', f'tr3600_mesh.{self.ID}.hostkey': 'ssh-ed25519 AAAAold'})
        self.pair()
        self.assertEqual(self.settings()[f'tr3600_mesh.{self.ID}.hostkey'], 'ssh-ed25519 AAAAhost')
        # New keys are only taken for the proof.
        client = ['-o', 'BatchMode=yes', '-i', f'{self.root}/etc/tr3600-mesh/id_ed25519', f'root@{self.IP}']
        proof, apply = self.calls('dbclient')
        self.assertEqual((proof[:-1], apply), (['dbclient', '-y', *client], ['dbclient', *client, f'{self.root}/usr/libexec/tr3600-mesh apply']))
        self.assertEqual([call[1] for call in self.calls('timeout')], ['10', '30'])
        # The same router may get another address later.
        self.write('tmp/dhcp.leases', f'1 {self.LEASED} 192.168.1.20 * *\n')
        self.assertEqual(self.main('main_ssh "$1" report', self.ID).returncode, 0)
        # Another key is a reason to stop.
        self.write('hostkey', 'AAAAother\n')
        (self.root / 'sent').unlink()
        self.assertNotEqual(self.main('main_ssh "$1" "x apply"', self.ID, stdin='secret').returncode, 0)
        self.assertFalse((self.root / 'sent').exists())
        self.assertEqual([call for call in self.calls('dbclient')[2:] if '-y' in call], [])
        self.assertEqual(list((self.root / 'var/run/tr3600-mesh').glob('ssh*')), [])

    def test_a_satellite_is_reached_after_a_restart(self):
        self.configure({**self.FORMED, **self.SATELLITE, f'tr3600_mesh.{self.ID}.hostkey': 'ssh-ed25519 AAAAhost'})
        for code in ('main_ssh "$1" report', 'main_prove "$2"'):
            with self.subTest(code=code):
                self.restart()
                self.write('tmp/dhcp.leases', f'1 {self.LEASED} {self.IP} * *\n')
                result = self.main(code, self.ID, self.IP)
                self.assertEqual((result.returncode, result.stderr), (0, ''))
                self.assertEqual((self.root / 'var/run/tr3600-mesh').stat().st_mode & 0o777, 0o700)

    def test_address_from_the_leases(self):
        self.configure(self.SATELLITE)
        other = self.NEW
        for leases, expected in ((f'1 {other} 192.0.2.1 {self.NAME} *\n1 {self.LEASED} 192.0.2.2 * *\n', '192.0.2.2\n'), (f'1 {other} 192.0.2.1 {self.NAME} *\n', '192.0.2.1\n'),
                                 (f'1 {self.LEASED} 192.0.2.256 x *\n1 {self.LEASED} -oProxy x *\nduid 0001\n1 7 2001:db8::1 {self.NAME} 0001\n', ''), ('', '')):
            with self.subTest(leases=leases):
                self.write('tmp/dhcp.leases', leases)
                result = self.main('main_address "$1"', self.ID)
                self.assertEqual((result.stdout, result.returncode == 0), (expected, bool(expected)))

    def test_satellite_name(self):
        self.pair()
        self.assertEqual(self.settings()[f'tr3600_mesh.{self.ID}.name'], self.NAME)
        self.assertIn(f'\nhostname={self.NAME}\n', (self.root / 'sent').read_text(encoding='utf-8'))


class Manage(MainRouter):
    """Satellites that are in the list: what they report, new settings for them, and their end."""
    SECOND, SECOND_IP = '020000000abd', '192.168.1.3'
    FORMED = {**MainRouter.FORMED, 'wireless.mesh_bh': 'wifi-iface', 'wireless.mesh_bh.device': 'radio1'}
    OTHER = {f'tr3600_mesh.{SECOND}': 'satellite', f'tr3600_mesh.{SECOND}.name': 'cudy-tr3600-0abd', f'tr3600_mesh.{SECOND}.model': 'tr3600',
             f'tr3600_mesh.{SECOND}.hostkey': 'ssh-ed25519 AAAAhost'}
    REPORT = {'id': MainRouter.ID, 'model': 'tr3000', 'hostname': MainRouter.NAME, 'applied': '@', 'backhaul': 'wireless', 'signal': -48, 'rx_rate': 1200.9, 'tx_rate': None, 'clients': 3, 'macs': ','.join(':'.join(['02', '00', '00', '00', '00', n]) for n in ('0a', '0b')), 'wired': ''}
    DEFAULT_DFS = {'downgraded': False, 'home': '', 'auto': False}
    # Each address has a folder with what is there: its report, in which @ stands for the hash of its settings.
    ANSWERS = r"""
        for word in "$@"; do case "$word" in root@*) place="$MESH_ROOT/at/${word#root@}" ;; esac; done
        [ ! -e "$place/hook" ] || . "$place/hook"
        [ -e "$place/report" ] || { echo 'dbclient: no route' >&2; exit 1; }
        case "$*" in
            *' report '[0-9]*) sed "s/@/$(cat "$place/applied")/" "$place/report" ;;
            *' apply') cat > "$place/sent"
                [ ! -e "$place/busy" ] || { echo 'tr3600-mesh: other settings are being applied' >&2; exit 1; }
                hash=$(md5sum < "$place/sent" | cut -c 1-32)
                [ -e "$place/pending" ] || echo "$hash" > "$place/applied"
                echo "ok $hash" ;;
            *' leave') [ ! -e "$place/fails" ] || exit 1; echo ok ;;
        esac
    """

    def setUp(self):
        super().setUp()
        self.write('hook', '')
        self.tool('dbclient', self.ANSWERS)
        self.replace({**self.ROUTER, **self.FORMED, **self.SATELLITE})
        self.write('tmp/dhcp.leases', f'1 {self.LEASED} {self.IP} * *\n1 {self.NEW} {self.SECOND_IP} cudy-tr3600-0abd *\n')
        self.satellite()

    def satellite(self, ip=MainRouter.IP, applied='', **changes):
        self.write(f'at/{ip}/report', json.dumps({**self.REPORT, **changes}) + '\n')
        self.write(f'at/{ip}/applied', applied)

    def round(self):
        """One round of the daemon; what each satellite was asked for."""
        self.write('calls', '')
        os.environ['MESH_LOOP_ONCE'] = '1'
        self.addCleanup(os.environ.pop, 'MESH_LOOP_ONCE', None)
        result = self.run_mesh('daemon')
        self.assertEqual((result.returncode, result.stdout), (0, ''))
        self.assertFalse((self.root / 'lock-kept').exists())
        self.log = result.stderr
        return self.asked()

    def asked(self, ip=MainRouter.IP):
        words = [call[-1].split() for call in self.calls('dbclient') if f'root@{ip}' in call]
        # With each question for a report it is told the time.
        self.assertTrue(all(abs(int(word[2]) - time.time()) < 60 for word in words if word[1:2] == ['report']), words)
        return [word[1] if word[1:2] == ['report'] else word[-1] for word in words]

    def in_step(self):
        self.assertEqual(self.round(), ['report', 'apply'])
        self.assertEqual(self.round(), ['report'])

    def status(self):
        result = self.run_mesh('status')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return json.loads(result.stdout)

    def shown(self, place=0):
        return self.status()['satellites'][place]

    def after(self, seconds):
        self.write('proc/uptime', f'{int((self.root / "proc/uptime").read_text().split(".")[0]) + seconds}.25 9.00\n')

    # Keeping them in step

    def test_changed_password_is_pushed(self):
        self.in_step()
        self.write('etc/shadow', 'root:$5$salt$new:1:0:99999:7:::\n')
        self.assertEqual(self.round(), ['report', 'apply'])
        self.assertIn('\nroot_hash=$5$salt$new\n', (self.root / f'at/{self.IP}/sent').read_text())
        self.assertEqual((self.round(), self.log), (['report'], ''))

    def test_offline_satellite_catches_up(self):
        self.in_step()
        report = self.root / f'at/{self.IP}/report'
        report.rename(report.with_name('gone'))
        self.configure({'wireless.default_radio0.ssid': 'New'})
        self.assertEqual(self.round(), ['report'])
        self.assertIn('没有响应', self.log)
        shown = self.shown()
        self.assertEqual((shown['online'], shown['model'], shown['clients']), (False, 'tr3000', 3))
        # The log gets that once.
        self.assertEqual((self.round(), self.log), (['report'], ''))
        report.with_name('gone').rename(report)
        self.assertEqual(self.round(), ['report', 'apply'])
        self.assertTrue(self.shown()['online'])

    def test_wireless_change_triggers_sync(self):
        # That the init script starts it again is up to test_service_instances. It does not wait then.
        self.write('hook', 'kill -TERM $PPID')
        self.assertNotEqual(self.run_mesh('daemon').returncode, 0)
        self.assertEqual([call[0] for call in self.calls() if call[0] in ('dbclient', 'sleep')], ['dbclient', 'dbclient', 'sleep'])
        self.assertEqual(self.calls('sleep'), [['sleep', '60']])
        # While Wi-Fi starts again, it comes back earlier, but not for ever.
        (self.root / f'at/{self.IP}/report').unlink()
        self.write('calls', '')
        self.write('hook', '[ $1 != 60 ] || kill -TERM $PPID')
        self.assertNotEqual(self.run_mesh('daemon').returncode, 0)
        self.assertEqual([call[1] for call in self.calls('sleep')], ['15'] * 4 + ['60'])

    def test_a_satellite_that_is_not_ready_is_not_asked_at_once(self):
        self.write(f'at/{self.IP}/pending', '')
        self.assertEqual(self.round(), ['report', 'apply'])
        self.after(60)
        self.assertEqual(self.round(), ['report'])
        # Other settings do not wait for that.
        self.configure({'wireless.default_radio0.ssid': 'New'})
        self.assertEqual(self.round(), ['report', 'apply'])
        # And it does not wait for ever.
        self.after(120)
        self.assertEqual(self.round(), ['report', 'apply'])

    def test_a_busy_satellite_is_asked_in_the_next_round(self):
        self.write(f'at/{self.IP}/busy', '')
        self.assertEqual(self.round(), ['report', 'apply'])
        self.assertIn('other settings are being applied', self.log)
        (self.root / f'at/{self.IP}/busy').unlink()
        self.assertEqual(self.round(), ['report', 'apply'])
        self.assertEqual(self.round(), ['report'])

    def test_one_that_hangs_does_not_block_the_others(self):
        self.configure(self.OTHER)
        self.satellite(self.SECOND_IP)
        # The first one only goes on when the second one is done, or after ten seconds.
        self.write(f'at/{self.IP}/hook', f'n=0; until [ -e "$MESH_ROOT/at/{self.SECOND_IP}/sent" ] || [ $n = 100 ]; do n=$((n + 1)); /bin/sleep 0.1; done; [ $n -lt 100 ] || : > "$MESH_ROOT/blocked"; exit 1')
        self.round()
        self.assertFalse((self.root / 'blocked').exists())
        self.assertEqual(self.asked(self.SECOND_IP), ['report', 'apply'])
        self.assertEqual([item['online'] for item in self.status()['satellites']], [False, True])
        self.assertEqual({call[1] for call in self.calls('timeout')}, {'15', '30'})

    def test_unsaved_wireless_changes_are_not_sent(self):
        self.in_step()
        saved = self.settings()
        self.replace(saved, {'wireless.default_radio0.ssid': 'half'})
        self.assertEqual(self.round(), ['report'])
        self.assertIn('未保存', self.log)
        status = self.status()
        self.assertEqual((status['eligible'], '未保存' in status['message']), (False, True))
        # The host name is sent, too.
        self.replace(saved, {'system.cfg01e48a.hostname': 'half'})
        self.assertEqual(self.round(), ['report'])
        self.assertIn('未保存', self.status()['message'])
        # Those of a pairing are no reason to wait.
        self.replace({**saved, 'wireless.default_radio0.ssid': 'New'}, {'wireless.mesh_pair': 'wifi-iface', 'wireless.mesh_pair.mode': 'ap'})
        self.assertEqual(self.round(), ['report', 'apply'])

    def test_settings_that_change_while_they_are_read_are_not_sent(self):
        # The first and the second reading differ.
        code = 'main_payload() { echo x >> "$MESH_ROOT/read"; cat "$MESH_ROOT/read"; }; main_visit "$1"'
        result = self.main(code, self.ID)
        self.assertEqual((result.returncode, self.asked()), (1, ['report']))
        self.assertIn('正在变化', result.stderr)

    def test_a_disabled_2g_wifi_does_not_stop_the_sync(self):
        self.in_step()
        self.configure({'wireless.default_radio0.disabled': '1', 'wireless.default_radio1.key': 'another one'})
        self.assertEqual(self.round(), ['report', 'apply'])
        sent = (self.root / f'at/{self.IP}/sent').read_text(encoding='utf-8')
        self.assertIn('\nfh_2g_ssid=Home\nfh_2g_encryption=psk2\nfh_2g_key=password\n', sent)
        self.assertIn('\nfh_5g_key=another one\n', sent)
        # But adding one needs both.
        self.assertRegex(self.status()['message'], '2.4G.*关闭')
        self.configure({'wireless.default_radio0.disabled': '0', 'wireless.default_radio1.disabled': '1'})
        self.assertEqual(self.round(), ['report'])
        self.assertRegex(self.log, '5G.*关闭')

    def test_leftovers_of_a_stopped_daemon_go(self):
        for name, age in (('ssh.old', 600), ('ssh.new', 0)):
            self.write(f'var/run/tr3600-mesh/{name}/.ssh/known_hosts', 'x')
            os.utime(self.root / f'var/run/tr3600-mesh/{name}', (time.time() - age,) * 2)
        self.round()
        self.assertEqual([path.name for path in (self.root / 'var/run/tr3600-mesh').glob('ssh.*')], ['ssh.new'])

    def test_sync_by_hand(self):
        self.configure(self.OTHER)
        self.satellite(self.SECOND_IP)
        self.assertEqual(self.run_mesh('sync', self.SECOND).returncode, 0)
        self.assertEqual((self.asked(), self.asked(self.SECOND_IP)), ([], ['report', 'apply']))
        self.assertEqual(self.run_mesh('sync').returncode, 0)
        self.assertEqual((self.asked(), self.asked(self.SECOND_IP)), (['report', 'apply'], ['report', 'apply', 'report']))
        (self.root / f'at/{self.IP}/report').unlink()
        self.assertEqual(self.run_mesh('sync').returncode, 1)
        for name in ('020000000abf', 'node.state', 'x', '../x'):
            result = self.run_mesh('sync', name)
            self.assertEqual((result.returncode, result.stderr), (1, '没有这台子路由\n'))

    def test_the_daemon_restores_what_satellites_need(self):
        self.assertEqual(self.round(), ['report', 'apply'])
        self.assertEqual(self.usteer(), ['enable'])
        self.write('etc/init.d/usteer', FAKE_SHELL + '[ "$1" != running ] && [ "$1" != enabled ]\n', 0o755)
        self.round()
        self.assertEqual(self.usteer(), ['enable', 'start'])
        # A backup of Wi-Fi from before the mesh: they still have the old credentials.
        self.replace({key: value for key, value in self.settings().items() if not key.startswith('wireless.mesh_bh')})
        self.round()
        self.assertEqual((self.settings()['wireless.mesh_bh.ssid'], self.settings()['wireless.mesh_bh.key']), ('TR-MESH-0a1b2c', 'b' * 63))
        self.assertEqual(self.calls('wifi'), [['wifi', 'reload']])
        self.round()
        self.assertEqual(self.calls('wifi'), [])

    def test_a_satellite_is_reached_without_a_lease(self):
        self.in_step()
        self.restart()
        self.write('tmp/dhcp.leases', '')
        self.assertEqual(self.round(), ['report'])
        self.assertEqual((self.shown()['online'], self.shown()['ip']), (True, self.IP))

    # What they report

    def test_status_shows_the_last_reports(self):
        self.assertEqual(self.shown(), {'id': self.ID, 'name': self.NAME, 'ip': self.IP, 'online': False, 'age': None, 'model': '', 'hostname': '', 'applied': '',
                                        'backhaul': None, 'signal': None, 'rx_rate': None, 'tx_rate': None, 'clients': None})
        self.in_step()
        self.write('calls', '')
        self.after(30)
        status = self.status()
        self.assertEqual({key: value for key, value in status.items() if key != 'satellites'}, {'role': 'main', 'eligible': True, 'message': '', 'dfs': self.DEFAULT_DFS})
        applied = hashlib.md5((self.root / f'at/{self.IP}/sent').read_bytes()).hexdigest()
        self.assertEqual(status['satellites'], [{**self.REPORT, 'applied': applied, 'name': self.NAME, 'ip': self.IP, 'online': True, 'age': 30}])
        self.assertEqual(self.calls('dbclient'), [])
        # Without a daemon nobody knows.
        self.after(200)
        self.assertEqual((self.shown()['online'], self.shown()['age']), (False, 230))

    def test_status_tells_what_to_do_about_a_missing_satellite(self):
        self.write('proc/uptime', '100.25 9.00\n')
        self.in_step()
        self.configure(self.OTHER)
        self.after(890)
        # One has answered a while ago, the other never since the start.
        self.assertNotIn(self.NAME, self.status()['message'])
        self.assertRegex(self.status()['message'], '^cudy-tr3600-0abd 长时间离线.*网线')
        self.after(100)
        self.assertRegex(self.status()['message'], f'^{self.NAME}、cudy-tr3600-0abd 长时间离线')
        self.assertTrue(self.status()['eligible'])

    def test_a_new_satellite_is_not_missing_yet(self):
        # The router has been up for long, and its clock may jump by years.
        self.write('proc/uptime', '90000.25 9.00\n')
        self.assertIn('长时间离线', self.status()['message'])
        self.assertEqual(self.main('main_note_added "$1"', self.ID).returncode, 0)
        for seconds, missing in ((0, False), (890, False), (20, True)):
            self.after(seconds)
            self.assertEqual('长时间离线' in self.status()['message'], missing)
        self.main('main_forget_notes "$1"', self.ID)
        self.assertEqual(list((self.root / 'var/run/tr3600-mesh').glob(f'{self.ID}.*')), [])

    def test_reports_are_not_trusted(self):
        self.satellite(macs=self.REPORT['macs'] + ',"', hostname='a","online":true,"x":"', signal='-48"', rx_rate='1e9', tx_rate='007', clients={'a': 1}, model='<b>')
        self.round()
        shown = self.shown()
        self.assertEqual({key: shown[key] for key in ('hostname', 'signal', 'rx_rate', 'tx_rate', 'clients', 'model', 'macs')},
                         {'hostname': '', 'signal': None, 'rx_rate': None, 'tx_rate': None, 'clients': None, 'model': '', 'macs': ''})
        self.assertEqual((shown['online'], len(shown)), (True, 15))
        self.assertEqual(self.main('main_report', stdin=json.dumps({**self.REPORT, 'applied': ''})).returncode, 0)
        for text in ('', 'x', '{}', '[]', json.dumps({**self.REPORT, 'backhaul': 'x'}), json.dumps({**self.REPORT, 'applied': 'F' * 32}), json.dumps(self.REPORT) + ' ' * 3000):
            with self.subTest(text=text[:60]):
                result = self.main('main_report', stdin=text)
                self.assertEqual((result.returncode, result.stdout), (1, ''))
        (self.root / f'at/{self.IP}/report').write_text('{}')
        self.assertEqual(self.round(), ['report'])
        self.assertFalse(self.shown()['online'])

    def test_status_marks_eligibility(self):
        self.replace({**self.ROUTER, 'network.lan.proto': 'dhcp'})
        self.assertEqual(self.status(), {'role': 'standalone', 'eligible': False, 'message': self.MESSAGE.strip(), 'dfs': self.DEFAULT_DFS, 'satellites': []})
        self.replace(self.ROUTER)
        self.assertEqual((self.status()['eligible'], self.status()['message']), (True, ''))
        self.replace({**self.ROUTER, 'tr3600_mesh.node.state': 'satellite', 'tr3600_mesh.link': 'link', 'tr3600_mesh.link.main_name': '客厅 "a\\b"',
                      'tr3600_mesh.link.main_ip': '192.0.2.1'})
        status = self.status()
        self.assertEqual((status['role'], status['eligible'], status['main_name'], status['main_ip'], status['backhaul'], status['satellites']),
                         ('satellite', False, '客厅 "a\\b"', '192.0.2.1', 'wired', []))

    def test_dfs_is_asked_if_it_is_there(self):
        self.write('usr/lib/tr3600-mesh/dfs.sh', "dfs_check() { iw dfs-check; }\ndfs_status() { echo '{\"downgraded\":true}'; }\n")
        self.round()
        self.assertEqual(self.calls('iw'), [['iw', 'dfs-check']])
        self.assertEqual(self.status()['dfs'], {'downgraded': True})

    # Managing them

    def formed(self):
        """The settings that really adding one makes, with this satellite in the list."""
        self.replace(self.ROUTER)
        self.assertEqual(self.main('main_form').returncode, 0)
        self.configure(self.SATELLITE)
        self.write('calls', '')

    def dismiss(self, command, name=MainRouter.ID, status=0):
        result = self.run_mesh(command, name)
        self.assertEqual((result.returncode, result.stdout), (status, ''), result.stderr)
        return result.stderr

    def test_remove_resets_and_last_one_tears_down(self):
        self.formed()
        self.configure(self.OTHER)
        self.satellite(self.SECOND_IP)
        self.round()
        formed = {key: value for key, value in self.settings().items() if self.ID not in key}
        self.assertEqual(self.dismiss('remove'), '')
        self.assertEqual((self.asked(), self.settings(), self.calls('wifi')), (['report', 'apply', 'leave'], formed, []))
        self.assertEqual([path.name for path in (self.root / 'etc/tr3600-mesh').iterdir() if self.ID in path.name], [])
        self.assertEqual(len(self.calls('ubus', 'call', 'service', 'event')), 1)
        self.write('calls', '')
        self.assertEqual(self.dismiss('remove', self.SECOND), '')
        self.assertEqual((self.asked(self.SECOND_IP), self.settings()), (['leave'], self.ROUTER))
        self.assertEqual((self.usteer(), self.calls('wifi')), (['disable', 'stop'], [['wifi', 'reload']]))
        # The init script stops the daemon.
        self.assertEqual(len(self.calls('ubus', 'call', 'service', 'event')), 1)
        self.assertEqual(self.start().stdout, '')

    def test_remove_needs_the_satellite(self):
        self.formed()
        before = self.settings()
        self.write(f'at/{self.IP}/fails', '')
        self.assertIn('忘记', self.dismiss('remove', status=1))
        (self.root / f'at/{self.IP}/report').unlink()
        self.assertIn('忘记', self.dismiss('remove', status=1))
        self.assertEqual((self.settings(), self.calls('wifi')), (before, []))
        # Nor while the daemon is talking to it.
        self.write('calls', '')
        self.write(f'var/run/tr3600-mesh/{self.ID}.lock', '')
        with (self.root / f'var/run/tr3600-mesh/{self.ID}.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn('忘记', self.dismiss('remove', status=1))
            self.assertEqual((self.asked(), self.settings()), ([], before))
            self.assertEqual(self.dismiss('forget'), '')
        self.assertEqual(self.settings(), self.ROUTER)

    def test_forget_does_not_contact_the_satellite(self):
        self.formed()
        self.configure(self.OTHER)
        self.assertEqual(self.dismiss('forget'), '')
        self.assertEqual(self.run_common('mesh_satellites').stdout, self.SECOND + '\n')
        self.assertIn('wireless.mesh_bh', self.settings())
        self.assertEqual(self.dismiss('forget', self.SECOND), '')
        self.assertEqual((self.calls('dbclient'), self.settings()), ([], self.ROUTER))
        self.assertEqual(self.dismiss('forget', status=1), '没有这台子路由\n')

    def test_the_mesh_stays_while_others_have_unsaved_changes(self):
        self.formed()
        saved = self.settings()
        for command in ('remove', 'forget'):
            self.replace(saved, {'network.lan.ipaddr': '192.0.2.7'})
            before = self.store()
            self.assertIn('未保存', self.dismiss(command, status=1))
            self.assertEqual((self.store(), self.calls('dbclient'), self.calls('wifi')), (before, [], []))
        # They may also come while the satellite resets itself. The rest is done later.
        self.replace(saved)
        self.write(f'at/{self.IP}/hook', 'uci set network.lan.ipaddr=192.0.2.7')
        message = self.dismiss('remove', status=1)
        self.assertIn('未保存', message)
        self.assertIn('子路由已移除', message)
        self.assertEqual(self.run_common('mesh_satellites').stdout, '')
        self.assertIn('wireless.mesh_bh', self.settings())
        self.restart()
        self.start()
        self.assertEqual(self.settings(), self.ROUTER)

    def test_nothing_is_removed_during_a_pairing(self):
        self.formed()
        before = self.settings()
        self.write('var/run/tr3600-mesh/pair.lock', '')
        for command in ('remove', 'forget'):
            with (self.root / 'var/run/tr3600-mesh/pair.lock').open('w') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertIn('请等它完成', self.dismiss(command, status=1))
        self.answer({'service list': {'tr3600-mesh-pair': {'instances': {'pair': {'running': True}}}}})
        self.assertIn('请等它完成', self.dismiss('forget', status=1))
        self.assertEqual((self.settings(), self.calls('dbclient')), (before, []))

    def test_a_section_that_cannot_be_deleted_stays_whole(self):
        self.formed()
        before = self.store()
        self.write('commit-fails', 'tr3600_mesh')
        self.assertIn('仍在列表中', self.dismiss('forget', status=1))
        self.assertEqual((self.store(), self.calls('wifi')), (before, []))

    def test_reboot(self):
        self.assertEqual(self.run_mesh('reboot', self.ID).returncode, 0)
        self.assertIn('reboot', self.calls('dbclient')[0][-1])
        (self.root / f'at/{self.IP}/report').unlink()
        result = self.run_mesh('reboot', self.ID)
        self.assertEqual((result.returncode, result.stderr), (1, '子路由没有响应，无法重启\n'))
        self.assertEqual(self.run_mesh('reboot', 'x').returncode, 1)


class Dfs(MainRouter):
    """Radar on the 5 GHz channel of the main router."""
    BACKHAUL = 'phy1-ap3'
    SETTINGS = {**MainRouter.ROUTER, **MainRouter.FORMED, **MainRouter.SATELLITE, 'wireless.mesh_bh': 'wifi-iface', 'wireless.mesh_bh.device': 'radio1',
                'wireless.radio1.country': 'DE', 'wireless.radio1.channel': '100', 'wireless.radio1.htmode': 'HE160'}
    TO_36 = {'freq': 5180, 'bcn_count': 10, 'center_freq1': 5210, 'bandwidth': 80, 'sec_channel_offset': 1, 'force': True}
    TO_149 = {**TO_36, 'freq': 5745, 'center_freq1': 5775}
    HOME = {'freq': 5500, 'bcn_count': 10, 'center_freq1': 5570, 'bandwidth': 160, 'sec_channel_offset': 1}
    EVENT = '{ "radar-detected": {"frequency":5500,"width":5,"center1":5570,"center2":0} }\n'
    # A switch puts the answers in the file "next" into effect. A subscription prints the file "events" once and stays, or ends at once if there is "ends".
    UBUS = r"""#!/bin/sh
case " $* " in
    *" subscribe "*)
        printf '%s\037' ubus "$@" "$(printf '\036')" >> "$MESH_ROOT/calls"
        echo $$ >> "$MESH_ROOT/listeners"
        [ ! -e "$MESH_ROOT/events" ] || { cat "$MESH_ROOT/events"; rm "$MESH_ROOT/events"; }
        [ ! -e "$MESH_ROOT/ends" ] || exit 0
        exec /bin/sleep 50 ;;
    *" switch_chan "*) "$MESH_ROOT/bin/python/ubus" "$@"; status=$?; [ ! -e "$MESH_ROOT/next" ] || mv "$MESH_ROOT/next" "$MESH_ROOT/ubus.json"; exit $status ;;
esac
exec "$MESH_ROOT/bin/python/ubus" "$@"
"""

    def setUp(self):
        super().setUp()
        self.write('hook', '')
        (self.root / 'bin/python').mkdir()
        (self.root / 'bin/ubus').rename(self.root / 'bin/python/ubus')
        self.write('bin/ubus', self.UBUS, 0o755)
        self.tool('iw', 'cat "$MESH_ROOT/channels"')
        self.write(f'sys/class/net/{self.BACKHAUL}/phy80211/name', 'phy0\n')
        self.replace(self.SETTINGS)
        self.channels()
        self.interface(self.BACKHAUL)
        self.answer({f'hostapd.{self.BACKHAUL} switch_chan': None})
        self.radio('DFS')
        self.addCleanup(self.stop_listeners)

    listeners, stop_listeners = Satellite.listeners, Satellite.stop_listeners

    def interface(self, name, channel='100', pending=False):
        self.answer({'network.wireless status': {'radio1': {'up': True, 'pending': pending, 'config': {'channel': channel, 'htmode': 'HE160'}, 'interfaces': [
            {'section': 'default_radio1', 'ifname': 'phy1-ap0'}, {'section': 'mesh_bh', 'ifname': name}]}}})

    def radio(self, status, freq=5500, op_class=129):
        state = json.loads((ROOT / 'tests/fixtures/mesh/hostapd-status-dfs.json').read_text(encoding='utf-8'))
        self.answer({f'hostapd.{self.BACKHAUL} get_status': {**state, 'status': status, 'freq': freq, 'op_class': op_class}})

    def next(self, *radio):
        """What the radio does after a switch."""
        before = (self.root / 'ubus.json').read_text(encoding='utf-8')
        self.radio(*radio)
        (self.root / 'ubus.json').rename(self.root / 'next')
        self.write('ubus.json', before)

    def channels(self, **states):
        """The German channels of the fixture, some with another state: c116='available', c36='disabled' or c149='No IR'."""
        text = (ROOT / 'tests/fixtures/mesh/iw-phy-channels-tr3600.txt').read_text(encoding='utf-8')
        for name, state in states.items():
            def changed(match):
                if state == 'disabled':
                    return match[1].rstrip() + ' (disabled)\n'
                if state == 'No IR':
                    return match[1] + '\t  No IR\n' + match[2]
                return match[1] + re.sub('DFS state: [a-z]+', f'DFS state: {state}', match[2])
            text, count = re.subn(rf'(\t\* \d+ MHz \[{name[1:]}\][^\n]*\n)((?:\t  [^\n]*\n)*)', changed, text)
            self.assertEqual(count, 1)
        self.write('channels', text)

    def dfs(self, code, *args):
        return self.main(code, *args)

    def switches(self):
        calls = [call for call in self.calls('ubus') if 'switch_chan' in call]
        self.assertEqual({call[-3] for call in calls} - {f'hostapd.{self.BACKHAUL}'}, set())
        return [json.loads(call[-1]) for call in calls]

    def home(self):
        return self.settings().get('tr3600_mesh.main.dfs_home')

    def radar(self):
        """Handle one radar; the switches it made and what is noted."""
        self.write('calls', '')
        result = self.dfs('dfs_on_radar')
        self.log = result.stderr
        return self.switches(), self.home()

    # After a radar

    def test_radar_with_cac_falls_back_to_80(self):
        for changes, expected, freq in (({}, self.TO_36, 5180), ({'c36': 'disabled'}, self.TO_149, 5745), ({'c48': 'disabled'}, self.TO_149, 5745)):
            with self.subTest(changes=changes):
                self.replace(self.SETTINGS)
                self.radio('DFS')
                self.channels(**changes)
                self.next('ENABLED', freq, 128)
                self.assertEqual((self.radar(), self.log), (([expected], '100 HE160'), ''))
                self.assertEqual(self.settings('wireless'), {key: value for key, value in self.SETTINGS.items() if key.startswith('wireless.')})
                self.assertEqual([call for call in self.calls() if call[0] == 'wifi' or call[0] == 'ubus' and 'event' in call], [])

    def test_radar_with_background_cac_does_nothing(self):
        self.radio('ENABLED', 5180, 129)
        self.assertEqual((self.radar(), self.log), (([], None), ''))
        self.assertEqual(self.calls('sleep'), [['sleep', '1']] * 3)

    def test_the_silence_may_begin_later(self):
        for before in ('ENABLED', 'DISABLED', 'COUNTRY_UPDATE'):
            with self.subTest(before=before):
                self.replace(self.SETTINGS)
                self.radio('ENABLED', 5180, 128)
                (self.root / 'ubus.json').rename(self.root / 'next')
                self.write('ubus.json', '{}')
                self.interface(self.BACKHAUL)
                self.answer({f'hostapd.{self.BACKHAUL} switch_chan': None})
                self.radio('DFS')
                (self.root / 'ubus.json').rename(self.root / 'silent')
                self.write('ubus.json', (self.root / 'silent').read_text())
                self.radio(before)
                self.write('hook', '[ ! -e "$MESH_ROOT/silent" ] || mv "$MESH_ROOT/silent" "$MESH_ROOT/ubus.json"')
                self.assertEqual(self.radar(), ([self.TO_36], '100 HE160'))

    def test_nothing_is_done_without_a_free_channel_or_a_mesh(self):
        self.channels(c40='disabled', c149='No IR')
        self.assertEqual(self.radar(), ([], None))
        self.assertIn('no channel without radar detection', self.log)
        self.channels()
        self.replace({key: value for key, value in self.SETTINGS.items() if self.ID not in key})
        self.assertEqual((self.radar(), self.log), (([], None), ''))

    UPLINK = {'wireless.uplink': 'wifi-iface', 'wireless.uplink.device': 'radio1', 'wireless.uplink.mode': 'sta'}

    def test_a_radio_that_follows_its_client_is_left_alone(self):
        for name, changes, follows in (('sta', {}, True), ('mesh', {'wireless.uplink.mode': 'mesh'}, True), ('adhoc', {'wireless.uplink.mode': 'adhoc'}, True),
                                       ('both radios', {'wireless.uplink.device': ['radio0', 'radio1']}, True), ('enabled', {'wireless.uplink.disabled': '0'}, True),
                                       ('disabled', {'wireless.uplink.disabled': '1'}, False), ('2.4 GHz', {'wireless.uplink.device': 'radio0'}, False)):
            with self.subTest(name=name):
                self.replace({**self.SETTINGS, **self.UPLINK, **changes})
                self.radio('DFS')
                self.next('ENABLED', 5180, 128)
                self.assertEqual((self.radar(), self.log), (([], None) if follows else ([self.TO_36], '100 HE160'), ''))
                (self.root / 'next').unlink(missing_ok=True)

    def test_a_radio_that_follows_its_client_is_not_lowered(self):
        self.available()
        self.lowered(**self.UPLINK)
        self.assertFalse(self.dfs_status()['downgraded'])
        self.assertEqual(self.dfs('dfs_leftover').stdout, '')
        self.assertEqual(self.dfs('dfs_check').returncode, 0)
        self.assertEqual((self.switches(), self.home()), ([], None))

    def test_other_settings_during_a_radar_win(self):
        self.radio('DISABLED')
        silent = (self.root / 'ubus.json').read_text().replace('DISABLED', 'DFS')
        self.write('silent', silent)
        changed = {**self.SETTINGS, 'wireless.radio1.channel': '52'}
        self.write('changed', json.dumps({'saved': changed, 'now': changed}))
        self.write('hook', 'cp "$MESH_ROOT/silent" "$MESH_ROOT/ubus.json"; cp "$MESH_ROOT/changed" "$MESH_ROOT/uci.json"')
        self.assertEqual(self.radar(), ([], None))

    def test_the_fallback_is_not_wider_than_the_settings(self):
        for htmode, center, width, offset in (('HE40', 5190, 40, 1), ('HT40-', 5190, 40, 1), ('VHT20', 5180, 20, 0), ('EHT80', 5210, 80, 1)):
            with self.subTest(htmode=htmode):
                self.replace({**self.SETTINGS, 'wireless.radio1.htmode': htmode})
                self.radio('DFS')
                self.next('ENABLED', 5180, 116)
                self.assertEqual(self.radar(), ([{**self.TO_36, 'center_freq1': center, 'bandwidth': width, 'sec_channel_offset': offset}], f'100 {htmode}'))

    def test_automatic_channel(self):
        # With 80 MHz the fallback is as good as any other choice, so there is nothing to go back to.
        for htmode, home in (('HE160', 'auto HE160'), ('HE80', None)):
            with self.subTest(htmode=htmode):
                self.replace({**self.SETTINGS, 'wireless.radio1.channel': 'auto', 'wireless.radio1.htmode': htmode})
                self.radio('DFS')
                self.next('ENABLED', 5180, 128)
                self.assertEqual(self.radar(), ([self.TO_36], home))

    def test_a_switch_that_failed_is_not_noted(self):
        self.next('DISABLED')
        self.assertEqual(self.radar(), ([self.TO_36], None))
        self.assertIn('did not', self.log)
        self.answer({f'hostapd.{self.BACKHAUL} switch_chan': 7})
        self.radio('DFS')
        self.assertEqual(self.radar(), ([self.TO_36], None))

    def test_changes_of_others_are_not_saved(self):
        self.replace(self.SETTINGS, {'tr3600_mesh.020000000abd': 'satellite'})
        self.next('ENABLED', 5180, 128)
        self.assertEqual(self.radar(), ([self.TO_36], None))
        self.assertIn('could not be saved yet', self.log)
        self.assertNotIn('tr3600_mesh.020000000abd', self.settings())
        self.assertIn('tr3600_mesh.020000000abd', self.store()['now'])
        self.dfs('dfs_check')
        self.assertIsNone(self.home())
        self.noted_later()

    def noted_later(self):
        """The page knows of a fallback that is not saved, and the daemon saves it."""
        self.assertEqual(self.dfs_status(), {'downgraded': True, 'home': '100 HE160', 'auto': False})
        self.replace({**self.SETTINGS, 'tr3600_mesh.main.dfs_home': '52 HE160'})
        self.dfs('dfs_check')
        self.assertEqual((self.home(), self.lowered_file().exists()), ('100 HE160', False))

    def lowered_file(self):
        return self.root / 'var/run/tr3600-mesh/lowered'

    def test_the_note_waits_for_the_lock(self):
        self.next('ENABLED', 5180, 128)
        self.write('var/run/tr3600-mesh/pair.lock', '')
        with (self.root / 'var/run/tr3600-mesh/pair.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.radar(), ([self.TO_36], None))
        self.assertIn('could not be saved yet', self.log)
        self.noted_later()

    def test_restore160_without_a_saved_note(self):
        self.replace(self.SETTINGS)
        self.radio('ENABLED', 5180, 128)
        self.write('var/run/tr3600-mesh/lowered', '100 HE160\n')
        self.assertEqual(self.run_mesh('restore160').returncode, 0)
        self.assertEqual((self.calls('wifi'), self.lowered_file().exists()), ([['wifi', 'up', 'radio1']], False))

    # Going back

    def lowered(self, home='100 HE160', **settings):
        self.replace({**self.SETTINGS, 'tr3600_mesh.main.dfs_home': home, **settings})
        self.radio('ENABLED', 5180, 128)
        self.write('calls', '')

    def available(self):
        self.channels(c116='available', c120='available', c124='available', c128='available')

    def dfs_status(self):
        result = self.dfs('dfs_status')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return json.loads(result.stdout)

    def test_restorable(self):
        def restorable(channel, htmode):
            return self.dfs('dfs_restorable "$@"', channel, htmode).returncode == 0
        # 100 to 112 are available, 116 to 128 usable, 132 to 140 unavailable, 144 is disabled.
        for channel, htmode, expected in ((100, 'HE160', False), (112, 'EHT80', True), (116, 'HE80', False), (116, 'HT20', False), (108, 'HT40+', True),
                                          (36, 'HE160', True), (149, 'VHT80', True), (149, 'HE160', False), (132, 'HE40', False), (140, 'HE40', False),
                                          ('auto', 'HE80', False), (38, 'HE80', False), (100, 'EHT320', False), (100, '', True)):
            with self.subTest(channel=channel, htmode=htmode):
                self.assertEqual(restorable(channel, htmode), expected)
        self.channels(c116='available', c120='available', c124='available')
        self.assertFalse(restorable(100, 'HE160'))
        self.available()
        self.assertTrue(restorable(100, 'HE160'))
        self.write('channels', '')
        self.assertFalse(restorable(36, 'HE80'))

    def test_check_restores_automatically_only_when_available(self):
        self.lowered()
        self.assertEqual(self.dfs('dfs_check').returncode, 0)
        self.assertEqual((self.switches(), self.home()), ([], '100 HE160'))
        self.assertEqual(self.dfs_status(), {'downgraded': True, 'home': '100 HE160', 'auto': False})
        self.available()
        self.assertEqual(self.dfs_status(), {'downgraded': True, 'home': '100 HE160', 'auto': True})
        # It would refuse this; without "force" the network then stays as it is.
        self.dfs('dfs_check')
        self.assertEqual((self.switches(), self.home()), ([self.HOME], '100 HE160'))
        self.next('ENABLED', 5500, 129)
        self.write('calls', '')
        self.dfs('dfs_check')
        self.assertEqual((self.switches(), self.home()), ([self.HOME], None))
        self.assertEqual(self.dfs_status(), {'downgraded': False, 'home': '', 'auto': False})
        self.assertEqual(self.calls('wifi'), [])

    def test_a_home_on_the_same_channel(self):
        self.lowered('36 HE160', **{'wireless.radio1.channel': '36'})
        self.next('ENABLED', 5180, 129)
        self.dfs('dfs_check')
        self.assertEqual((self.switches(), self.home()), ([{**self.HOME, 'freq': 5180, 'center_freq1': 5250}], None))

    def test_an_unknown_state_after_the_return_is_no_success(self):
        self.lowered()
        self.available()
        self.next('DISABLED')
        self.dfs('dfs_check')
        self.assertEqual((self.switches(), self.home()), ([self.HOME], '100 HE160'))

    def test_the_end_of_the_mesh_restarts_a_lowered_radio(self):
        gone = {key: value for key, value in self.SETTINGS.items() if self.ID not in key}
        blocked = dict.fromkeys(('c52', 'c100'), 'unavailable')
        for name, saved, file, radio, channels, up in (('saved', True, False, (5180, 128), {}, True), ('not saved', False, True, (5180, 128), {}, True),
                                                       ('never', False, False, (5180, 128), {}, False), ('back', True, False, (5500, 129), {}, False),
                                                       ('no channel', True, False, (5180, 128), blocked, False)):
            with self.subTest(name=name):
                self.write('calls', '')
                self.replace({**gone, **({'tr3600_mesh.main.dfs_home': '100 HE160'} if saved else {})})
                self.lowered_file().unlink(missing_ok=True)
                if file:
                    self.write('var/run/tr3600-mesh/lowered', '100 HE160\n')
                self.radio('ENABLED', *radio)
                self.channels(**channels)
                result = self.main('main_tidy')
                self.assertEqual((result.returncode, '30 分钟' in result.stderr), (0, name == 'no channel'))
                self.assertEqual(self.calls('wifi'), [['wifi', 'reload']] + ([['wifi', 'up', 'radio1']] if up else []))
                self.assertEqual((self.home(), self.lowered_file().exists()), (None, False))

    def test_the_end_of_the_mesh_respects_the_channel_list(self):
        # Without a list, hostapd could go to 36 while 100 is unavailable.
        self.channels(c100='unavailable')
        for option, value, up in (('channels', None, True), ('channels', ['100-128'], False), ('channels', ['36-64', '100'], True), ('chanlist', '100,36', True),
                                  ('channel_list', '100 104', False), ('channels', ['52-64', 'x'], False)):
            with self.subTest(option=option, value=value):
                self.lowered(**({f'wireless.radio1.{option}': value} if value else {}))
                result = self.dfs('dfs_leftover')
                self.assertEqual((result.stdout, '30 分钟' in result.stderr), ('radio1\n' if up else '', not up))

    def test_an_obsolete_home_is_forgotten(self):
        self.available()
        for name, settings, radio in (('channel', {'wireless.radio1.channel': '149'}, None), ('width', {'wireless.radio1.htmode': 'HE80'}, None),
                                      ('restarted', {}, ('ENABLED', 5500, 129)), ('restarting', {}, ('DFS',)), ('wide', {}, ('ENABLED', 5180, 129))):
            with self.subTest(name=name):
                self.lowered(**settings)
                if radio:
                    self.radio(*radio)
                self.assertFalse(self.dfs_status()['downgraded'])
                self.assertEqual(self.dfs('dfs_check').returncode, 0)
                self.assertEqual((self.switches(), self.home()), ([], None))

    def test_check_waits_when_it_cannot_know(self):
        self.available()
        self.lowered()
        self.radio('COUNTRY_UPDATE')
        self.dfs('dfs_check')
        self.assertFalse(self.dfs_status()['downgraded'])
        # Somebody is about to change it.
        self.lowered()
        self.replace(self.store()['saved'], {'wireless.radio1.channel': '149'})
        self.dfs('dfs_check')
        # A pairing needs the channel to stay.
        self.lowered()
        self.answer({'service list': {'tr3600-mesh-pair': {'instances': {'pair': {'running': True}}}}})
        self.dfs('dfs_check')
        self.assertEqual((self.switches(), self.home()), ([], '100 HE160'))

    def test_no_radar_costs_nothing(self):
        self.assertEqual(self.dfs('dfs_check').returncode, 0)
        self.assertEqual({call[0] for call in self.calls()}, {'uci'})

    def test_the_command_line_has_it(self):
        self.lowered()
        self.assertEqual(self.status()['dfs'], {'downgraded': True, 'home': '100 HE160', 'auto': False})

    def status(self):
        return json.loads(self.run_mesh('status').stdout)

    def test_restore160_reloads_wifi(self):
        # "wifi reload" would do nothing, as no setting has changed.
        for home, channel in (('100 HE160', '100'), ('auto HE160', 'auto')):
            with self.subTest(home=home):
                self.lowered(home, **{'wireless.radio1.channel': channel})
                result = self.run_mesh('restore160')
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
                self.assertEqual((self.calls('wifi'), self.home(), self.switches()), ([['wifi', 'up', 'radio1']], None, []))

    def test_restore160_is_refused_if_it_would_do_harm(self):
        def refused(message, home='100 HE160'):
            result = self.run_mesh('restore160')
            self.assertEqual((result.returncode, self.calls('wifi'), self.home()), (1, [], home))
            self.assertRegex(result.stderr, message)
        # hostapd would wait on no channel at all, or take another one.
        self.lowered()
        self.channels(c104='unavailable')
        refused('30 分钟')
        self.channels()
        self.radio('DISABLED')
        refused('正在重新启动')
        self.lowered()
        self.replace(self.store()['saved'], {'wireless.radio1.channel': '149'})
        refused('未保存')
        self.lowered()
        self.answer({'service list': {'tr3600-mesh-pair': {'instances': {'pair': {'running': True}}}}})
        refused('正在添加')
        self.answer({'service list': None})
        self.radio('ENABLED', 5500, 129)
        refused('无需恢复', None)
        refused('无需恢复', None)

    # The service

    def watch(self):
        os.environ['MESH_LOOP_ONCE'] = '1'
        self.addCleanup(os.environ.pop, 'MESH_LOOP_ONCE', None)
        result = self.run_mesh('radar')
        self.assertEqual((result.returncode, result.stdout), (0, ''))
        self.assertEqual(self.listeners(), [])
        return [call[-1] for call in self.calls('ubus') if 'subscribe' in call]

    def test_watch_handles_a_radar(self):
        self.next('ENABLED', 5180, 128)
        self.write('events', '{ "probe": {"address":"x"} }\n' + self.EVENT * 3)
        started = time.time()
        self.assertEqual(self.watch(), [f'hostapd.{self.BACKHAUL}'])
        # It ended the subscription, which would have stayed for 50 seconds.
        self.assertLess(time.time() - started, 40)
        self.assertEqual((self.switches(), self.home()), ([self.TO_36], '100 HE160'))

    def test_watch_ignores_other_events(self):
        self.write('events', '{ "probe": {"ssid":"radar-detected"} }\n{ "x": {"radar-detected":{"frequency":1}} }\n')
        self.write('ends', '')
        self.watch()
        self.assertEqual((self.switches(), self.home()), ([], None))

    def test_watch_subscribes_again_without_a_busy_loop(self):
        self.write('ends', '')
        # The interface gets another name, and after some rounds the satellite goes.
        self.write('sys/class/net/phy1-ap4/phy80211/name', 'phy0\n')
        before = (self.root / 'ubus.json').read_text()
        self.interface('phy1-ap4')
        (self.root / 'ubus.json').rename(self.root / 'renamed')
        self.write('ubus.json', before)
        gone = {key: value for key, value in self.SETTINGS.items() if self.ID not in key}
        self.write('gone', json.dumps({'saved': gone, 'now': gone}))
        self.write('hook', 'echo >> "$MESH_ROOT/rounds"\ncase $(($(wc -l < "$MESH_ROOT/rounds"))) in 2) cp "$MESH_ROOT/renamed" "$MESH_ROOT/ubus.json" ;; 3) cp "$MESH_ROOT/gone" "$MESH_ROOT/uci.json" ;; esac')
        self.assertEqual(self.run_mesh('radar').returncode, 0)
        self.assertEqual([call[-1] for call in self.calls('ubus') if 'subscribe' in call], [f'hostapd.{self.BACKHAUL}'] * 2 + ['hostapd.phy1-ap4'])
        self.assertEqual(self.calls('sleep'), [['sleep', '5']] * 3)

    def test_watch_has_nothing_to_do_without_radar_channels(self):
        self.write('channels', (ROOT / 'tests/fixtures/mesh/iw-phy-channels-tr3000.txt').read_text(encoding='utf-8'))
        self.write('ends', '')
        self.write('hook', 'kill -TERM $PPID')
        self.assertNotEqual(self.run_mesh('radar').returncode, 0)
        self.assertEqual([call for call in self.calls('ubus') if 'subscribe' in call], [])
        self.assertEqual(self.calls('sleep'), [['sleep', '60']])

    def test_watch_only_listens_where_a_radar_matters(self):
        self.write('ends', '')
        listed = (self.root / 'channels').read_text(encoding='utf-8')
        for channel, htmode, channels, expected, pause in (('36', 'HE80', listed, 0, '60'), ('36', 'HE160', listed, 1, '5'), ('100', 'HE80', listed, 1, '5'),
                                                           ('auto', 'HE80', listed, 1, '5'), ('36', 'HE80', '', 0, '5')):
            with self.subTest(channel=channel, htmode=htmode, listed=bool(channels)):
                self.write('calls', '')
                self.write('channels', channels)
                self.radio('ENABLED', 5500)
                self.replace({**self.SETTINGS, 'wireless.radio1.channel': channel, 'wireless.radio1.htmode': htmode})
                self.write('hook', 'kill -TERM $PPID')
                self.run_mesh('radar')
                self.assertEqual(len([call for call in self.calls('ubus') if 'subscribe' in call]), expected)
                self.assertEqual(self.calls('sleep'), [['sleep', pause]])

    def test_watch_makes_up_for_a_missed_radar(self):
        self.write('ends', '')
        self.radio('DFS', 5260)
        self.next('ENABLED', 5180, 128)
        self.watch()
        self.assertEqual((self.switches(), self.home()), ([self.TO_36], '100 HE160'))

    def test_watch_takes_no_other_silence_for_a_radar(self):
        self.write('ends', '')
        for name, freq, channel, applied, pending in (('usual check', 5500, '100', '100', False), ('same block', 5580, '100', '100', False),
                                                      ('automatic', 5260, 'auto', 'auto', False), ('not applied', 5260, '100', '52', False),
                                                      ('restarting', 5260, '100', '100', True)):
            with self.subTest(name=name):
                self.replace({**self.SETTINGS, 'wireless.radio1.channel': channel})
                self.interface(self.BACKHAUL, applied, pending)
                self.radio('DFS', freq)
                self.watch()
                self.assertEqual((self.switches(), self.home()), ([], None))
        with self.subTest(name='uplink'):
            self.replace({**self.SETTINGS, **self.UPLINK})
            self.interface(self.BACKHAUL)
            self.radio('DFS', 5260)
            self.write('events', self.EVENT)
            self.watch()
            self.assertEqual((self.switches(), self.home()), ([], None))

    def test_watch_survives_an_unknown_width(self):
        self.write('ends', '')
        self.replace({**self.SETTINGS, 'wireless.radio1.htmode': 'EHT320'})
        self.radio('DFS', 5260)
        os.environ['MESH_LOOP_ONCE'] = '1'
        self.addCleanup(os.environ.pop, 'MESH_LOOP_ONCE', None)
        result = self.run_mesh('radar')
        self.assertEqual((result.returncode, result.stderr, self.switches()), (0, '', []))

    def test_watch_that_is_stopped_leaves_nothing(self):
        env = {**os.environ, 'PATH': f"{self.root}/bin:{os.environ['PATH']}", 'MESH_ROOT': str(self.root)}
        with subprocess.Popen(['sh', str(self.root / 'usr/libexec/tr3600-mesh'), 'radar'], env=env) as watch:
            deadline = time.time() + 20
            while not self.listeners() and time.time() < deadline:
                time.sleep(0.05)
            time.sleep(0.2)
            watch.send_signal(signal.SIGTERM)
            self.assertNotEqual(watch.wait(10), 0)
        self.assertEqual((self.listeners(), (self.root / 'var/run/tr3600-mesh/radar').exists()), ([], False))


class Page(MainRouter):
    """What the page asks for, and what it shows."""
    READ, WRITE = {'status', 'progress'}, {'scan', 'add', 'reboot', 'remove', 'forget', 'restore160', 'leave'}
    VIEW = FILES / 'www/luci-static/resources/view/network/tr3600-mesh.js'
    IDLE = {'tr3600-mesh-job': {'instances': {'job': {'running': False}}}}
    BUSY = {'tr3600-mesh-job': {'instances': {'job': {'running': True}}}}

    def setUp(self):
        super().setUp()
        self.answer({'service list': self.IDLE, 'service set': None})
        self.tool('timeout', 'shift 3\nexec "$@"')

    def rpc(self, method, stdin='{}'):
        result = self.execute(self.root / 'usr/libexec/rpcd/tr3600.mesh', 'call', method, stdin=stdin if isinstance(stdin, str) else json.dumps(stdin))
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return json.loads(result.stdout)

    def command(self, code):
        """Replace the command line of the mesh."""
        self.write('usr/libexec/tr3600-mesh', FAKE_SHELL + code + '\n', 0o755)

    def jobs(self):
        return [json.loads(call[4])['instances']['job']['command'] for call in self.calls('ubus', 'call', 'service', 'set')]

    def run_job(self):
        """What procd does with the job that was started last."""
        program, *arguments = self.jobs()[-1]
        self.assertEqual(program, '/usr/libexec/rpcd/tr3600.mesh')
        return self.execute(self.root / program[1:], *arguments)

    def test_rpc_methods_match_acl_and_view(self):
        listed = json.loads(self.execute(self.root / 'usr/libexec/rpcd/tr3600.mesh', 'list').stdout)
        acl = json.loads((FILES / 'usr/share/rpcd/acl.d/luci-app-tr3600-mesh.json').read_text())['luci-app-tr3600-mesh']
        declared = re.findall(r"rpc\.declare\(\{ object: 'tr3600\.mesh', method: '(\w+)'(?:, params: \['(\w+)'\])?", self.VIEW.read_text(encoding='utf-8'))
        self.assertEqual((set(acl['read']['ubus']['tr3600.mesh']), set(acl['write']['ubus']['tr3600.mesh'])), (self.READ, self.WRITE))
        self.assertEqual(set(listed), self.READ | self.WRITE)
        self.assertEqual({name: list(arguments) for name, arguments in listed.items()}, {name: [argument] if argument else [] for name, argument in declared})

    def test_bad_arguments_are_refused(self):
        self.command('')
        for value in ('', self.NEW.upper(), self.NEW[:-1], self.NEW + ':01', self.NEW.replace(':', '-'), f'{self.NEW}; reboot', f'{self.NEW}\n{self.NEW}', 5, None, [self.NEW]):
            self.assertIs(self.rpc('add', {'bssid': value})['ok'], False, value)
        for method in ('reboot', 'remove', 'forget'):
            for value in ('', self.ID.upper(), self.ID[:-1], self.ID + '0', '-' + self.ID[1:], '../' + self.ID[3:], None):
                self.assertIs(self.rpc(method, {'id': value})['ok'], False, value)
            self.assertIs(self.rpc(method, '')['ok'], False)
        self.assertIs(self.rpc('daemon')['ok'], False)
        self.assertEqual((self.calls('tr3600-mesh'), self.jobs()), ([], []))

    def test_the_answers_of_the_command_line_are_passed_on(self):
        self.configure(self.SATELLITE)
        self.assertEqual(self.rpc('status'), json.loads(self.run_mesh('status').stdout))
        self.assertEqual(self.rpc('progress'), {'ok': True, 'recent': False, 'pair': {}, 'job': {}})
        self.write('var/run/tr3600-mesh/pair.json', '{"stage": "done", "message": "x"}')
        self.assertEqual(self.rpc('progress'), {'ok': True, 'recent': True, 'pair': {'stage': 'done', 'message': 'x'}, 'job': {}})
        os.utime(self.root / 'var/run/tr3600-mesh/pair.json', (1, 1))
        self.assertIs(self.rpc('progress')['recent'], False)
        self.command('exit 1')
        for method in ('status', 'progress'):
            self.assertIs(self.rpc(method)['ok'], False)

    def test_everything_slow_is_a_job(self):
        self.command('echo "{}"')
        for method, argument in (('scan', {}), ('restore160', {}), ('leave', {}), ('add', {'bssid': self.NEW}), ('remove', {'id': self.ID}), ('forget', {'id': self.ID}), ('reboot', {'id': self.ID})):
            with self.subTest(method=method):
                self.write('calls', '')
                self.answer({'service list': self.IDLE})
                reply = self.rpc(method, argument)
                # At most a look whether a router is being added.
                self.assertIn(self.calls('tr3600-mesh'), ([], [['tr3600-mesh', 'progress']]))
                self.answer({'service list': self.BUSY})
                job = self.rpc('progress')['job']
                target = next(iter(argument.values()), '')
                self.assertEqual((job['method'], job['target'], job['state']), (method, target, 'running'))
                self.assertEqual(reply, {'ok': True, 'message': '', 'job': job['id']})
                self.assertEqual(self.jobs(), [['/usr/libexec/rpcd/tr3600.mesh', 'run', job['id'], method, target]])
                # One at a time.
                self.assertIs(self.rpc('scan')['ok'], False)
                self.assertEqual(len(self.jobs()), 1)
                self.write('calls', '')
                self.execute(self.root / 'usr/libexec/rpcd/tr3600.mesh', 'run', job['id'], method, target)
                self.assertEqual(self.calls('tr3600-mesh'), [['tr3600-mesh', method] + ([target] if target else [])])

    def test_a_job_that_cannot_start_says_so(self):
        self.answer({'service set': 1})
        self.assertIs(self.rpc('scan')['ok'], False)
        self.command('echo "{}"')
        self.assertEqual(self.rpc('progress')['job']['state'], 'failed')

    def test_the_outcome_of_a_job(self):
        routers = '[ { "bssid": "x", "signal": -50 } ]'
        hint = '5G 因雷达暂时降为 80 MHz，请在 30 分钟后重启路由器以恢复'
        for method, code, state, message in (
                ('scan', f"echo '{routers}'", 'done', ''), ('scan', 'echo 搜索失败 >&2; exit 1', 'failed', '搜索失败'),
                # Even what succeeds may have something to say; what is for the log stays there.
                ('remove', f'echo "udhcpc: sending" >&2; echo "{hint}" >&2', 'done', hint),
                ('remove', 'echo "a\\"b" >&2; echo "名称 \\"b\\"" >&2; echo 二 >&2; exit 1', 'failed', '名称 "b"\n二'),
                ('remove', 'echo "Segmentation fault" >&2; exit 1', 'failed', '操作没有成功，原因见系统日志')):
            with self.subTest(code=code):
                self.command(f'[ "$1" != progress ] || {{ echo "{{}}"; exit 0; }}\n{code}')
                self.rpc(method, {'id': self.ID})
                log = self.run_job()
                self.assertEqual((log.returncode, log.stdout, bool(log.stderr)), (0, '', '>&2' in code))
                job = self.rpc('progress')['job']
                self.assertEqual((job['state'], job['message'], job.get('routers')), (state, message, json.loads(routers) if (method, state) == ('scan', 'done') else None))

    def test_a_job_that_was_killed_ends(self):
        self.command('echo "{}"')
        self.rpc('scan')
        self.assertEqual((self.rpc('progress')['job']['state'], self.rpc('progress')['job']['method']), ('failed', 'scan'))

    def test_the_end_of_an_add_never_comes_with_an_older_pairing(self):
        # The job ends, and notes the new pairing before that, while the page asks.
        run = self.root / 'var/run/tr3600-mesh'
        old, new = ('{"stage": "%s", "message": "%s"}' % pair for pair in (('failed', 'old'), ('pairing', 'new')))
        self.command(f'''[ "$1" = progress ] || exit 0
pair=$(cat "{run}/pair.json")
[ ! -e "{self.root}/ends" ] || {{ echo '{new}' > "{run}/pair.json"; sed 's/running/done/' "{run}/job.json" > "{run}/job.new"; mv "{run}/job.new" "{run}/job.json"; rm "{self.root}/ends"; }}
echo "$pair"''')
        self.write('var/run/tr3600-mesh/pair.json', old)
        self.rpc('add', {'bssid': self.NEW})
        self.answer({'service list': self.BUSY})
        self.write('ends', '')
        seen = [(answer['job']['state'], answer['pair']['message']) for answer in (self.rpc('progress'), self.rpc('progress'))]
        self.assertEqual(seen, [('running', 'old'), ('done', 'new')])

    def test_an_add_that_ends_well_has_noted_its_pairing(self):
        old = '{"stage": "failed", "message": "old"}'
        note = lambda: json.loads((self.root / 'var/run/tr3600-mesh/pair.json').read_text(encoding='utf-8'))
        self.write('etc/shadow', 'root:$5$salt$hash:1:0:99999:7:::\n')
        for settings, answers, status, message in (
                ({**self.ROUTER, 'network.lan.proto': 'dhcp'}, {}, 1, 'old'), (self.ROUTER, {'service list': {'tr3600-mesh-pair': {'instances': {'pair': {'running': True}}}}}, 1, 'old'),
                (self.ROUTER, {'service list': self.IDLE, 'service set': 1}, 1, '无法开始添加，请重试'), (self.ROUTER, {'service set': None}, 0, '正在准备回程 Wi-Fi，5G 设备会短暂断开')):
            with self.subTest(message=message, status=status):
                self.replace(settings)
                self.answer(answers)
                self.write('var/run/tr3600-mesh/pair.json', old)
                self.assertEqual((self.run_mesh('add', self.NEW).returncode, note()['message']), (status, message))

    def test_nothing_disturbs_a_pairing(self):
        for stage, free in (('pairing', False), ('provisioning', False), ('done', True)):
            self.command(f'''echo '{{"stage": "{stage}", "message": "x"}}' ''')
            for method in ('scan', 'reboot'):
                reply = self.rpc(method, {'id': self.ID})
                self.assertEqual((reply['ok'], '正在添加' in reply['message']), (free, not free))
            self.assertEqual(self.rpc('progress')['pair']['stage'], stage)
            self.assertEqual(self.rpc('status')['stage'], stage)
        self.assertEqual(len(self.jobs()), 2)

    def test_a_job_has_a_time_limit(self):
        self.command('[ "$1" != progress ] || echo "{}"')
        self.write('proc/uptime', '100.25 9.00\n')
        self.rpc('remove', {'id': self.ID})
        self.tool('timeout', 'echo "$(($3 + 100)).25 9.00" > "$MESH_ROOT/proc/uptime"\nexit 143')
        self.run_job()
        self.assertEqual(self.calls('timeout')[0][1:4], ['-k', '10', '300'])
        self.assertIn('如仍有异常，请重启路由器', json.loads((self.root / 'var/run/tr3600-mesh/job.json').read_text(encoding='utf-8'))['message'])
        job = self.rpc('progress')['job']
        self.assertEqual(job['state'], 'failed')
        self.assertIn('超过 5 分钟', job['message'])
        self.assertIs(self.rpc('forget', {'id': self.ID})['ok'], True)

    def test_menu(self):
        menu = json.loads((FILES / 'usr/share/luci/menu.d/luci-app-tr3600-mesh.json').read_text(encoding='utf-8'))
        home = json.loads((ROOT / 'package/luci-app-tr3600-home/files/usr/share/luci/menu.d/luci-app-tr3600-home.json').read_text(encoding='utf-8'))
        self.assertEqual({path: entry['title'] for path, entry in menu.items()}, {'admin/network/tr3600_mesh': 'Mesh 组网', 'admin/tr3600_mesh': 'Mesh 组网'})
        self.assertNotIn('uci', menu['admin/network/tr3600_mesh']['depends'])
        # The first page after the login is the one with the lowest order.
        first = menu['admin/tr3600_mesh']
        self.assertLess(first['order'], home['admin/home']['order'])
        self.assertEqual(first['depends']['uci'], {'tr3600_mesh': {'node': {'state': 'satellite'}}})

    def node(self, code):
        """Run code with the pure part of the page. The elements are lists, and like in LuCI a plain string would be HTML."""
        page = self.VIEW.read_text(encoding='utf-8')
        source = page[page.index('/* ---- pure part'):page.index('/* ---- the page itself')]
        stubs = """const E = (tag, attrs, children) => { if (!Array.isArray(children)) throw new Error('HTML from a string'); return { tag, attrs, children }; };
            const text = node => Array.isArray(node) ? node.map(text).join('') : typeof node === 'object' ? text(node.children) : String(node);
            const all = (node, tag) => Array.isArray(node) ? node.flatMap(child => all(child, tag)) : typeof node === 'object' ? [...(node.tag === tag ? [node] : []), ...all(node.children, tag)] : [];
            const buttons = nodes => all(nodes, 'button').filter(node => node.attrs.disabled == null).map(text);"""
        done = subprocess.run(['node', '-e', f'{stubs}{source}; (async () => {{ {code} }})().then(result => console.log(JSON.stringify(result)))'], capture_output=True, encoding='utf-8')
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def shows(self, status, view=None):
        """The text, the buttons that work and the links of the page."""
        return self.node(f"const parts = renderState({json.dumps(status)}, {json.dumps(view or {})}); return [text(parts), buttons(parts), all(parts, 'a').map(node => node.attrs.href)];")

    DFS = {'downgraded': False, 'home': '', 'auto': False}
    ONLINE = {'id': MainRouter.ID, 'name': '客厅 <b>', 'ip': MainRouter.IP, 'online': True, 'age': 5, 'model': 'tr3000', 'hostname': '', 'applied': '', 'backhaul': 'wireless',
              'signal': -52, 'rx_rate': 1200.9, 'tx_rate': 960, 'clients': 3}
    OFFLINE = {**ONLINE, 'id': 'f' * 12, 'name': '卧室', 'online': False, 'ip': '192.0.2.1/x', 'model': ''}
    LEADER = {'role': 'main', 'eligible': True, 'message': '', 'dfs': DFS, 'satellites': [ONLINE, OFFLINE]}
    SEARCH = '搜索附近的路由器'

    @unittest.skipUnless(shutil.which('node'), 'node not found')
    def test_view_parses(self):
        done = subprocess.run(['node', '--check', str(self.VIEW)], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stderr), (0, ''))

    @unittest.skipUnless(shutil.which('node'), 'node not found')
    def test_view_states(self):
        shown, buttons, links = self.shows(self.LEADER)
        for expected in ('子路由', '客厅 <b>', '在线', '无线（5G）', '-52 dBm', '1201 Mbps', '3 台', '卧室', '离线'):
            self.assertIn(expected, shown)
        self.assertEqual((buttons, links), (['重启', '移除', '忘记', self.SEARCH], [f'http://{self.IP}/']))
        # Nothing else can be started meanwhile.
        self.assertEqual(self.shows(self.LEADER, {'job': {'method': 'scan'}})[1], [])

        shown, buttons, links = self.shows({'role': 'satellite', 'eligible': False, 'message': '', 'dfs': self.DFS, 'main_name': '客厅', 'main_ip': '192.0.2.1',
                                            'backhaul': 'wired', 'signal': None, 'rx_rate': None, 'tx_rate': None, 'clients': 2, 'satellites': []})
        self.assertIn('由 客厅 管理', shown)
        self.assertIn('有线', shown)
        self.assertEqual((buttons, links), (['退出组网（恢复出厂）'], ['http://192.0.2.1/']))
        self.assertEqual(self.shows({'role': 'satellite', 'main_ip': 'javascript:alert(1)'})[2], [])

        message = self.MESSAGE.strip()
        shown, buttons, _ = self.shows({'role': 'standalone', 'eligible': False, 'message': message, 'dfs': self.DFS, 'satellites': []})
        self.assertIn(message, shown)
        self.assertNotIn('点下面', shown)
        self.assertEqual(buttons, [])
        # With the right to read only.
        for status in (self.LEADER, {**self.LEADER, 'satellites': []}, {'role': 'satellite', 'satellites': []}, {**self.LEADER, 'dfs': {'downgraded': True, 'home': '52 EHT160', 'auto': False}}):
            shown, buttons, _ = self.shows(status, {'readonly': True, 'routers': [{'bssid': self.NEW, 'model': 'tr3000', 'signal': -50}]})
            self.assertEqual(buttons, [])
            self.assertIn('只能查看', shown)
            self.assertNotIn('点下面的“搜索', shown)
        # Neither depends on the other: the list stays, and a message may be there while all is fine.
        shown, buttons, _ = self.shows({**self.LEADER, 'eligible': False, 'message': message})
        self.assertIn(message, shown)
        self.assertEqual(buttons, ['重启', '移除', '忘记'])
        shown, buttons, _ = self.shows({**self.LEADER, 'message': '长时间离线'})
        self.assertIn('长时间离线', shown)
        self.assertIn(self.SEARCH, buttons)
        for status in (None, {'ok': False, 'message': ''}):
            self.assertEqual(self.shows(status)[1], [])

    @unittest.skipUnless(shutil.which('node'), 'node not found')
    def test_view_after_a_radar(self):
        for dfs, texts, button in (({'home': '52 EHT160', 'auto': False}, ['因雷达暂时降为 80 MHz', '30 分钟', '也可能会自动恢复'], '恢复 160 MHz'),
                                   ({'home': '52 EHT160', 'auto': True}, ['因雷达暂时降为 80 MHz', '自动切回'], None),
                                   # It was not wider than that before.
                                   ({'home': '100 HE80', 'auto': False}, ['因雷达暂时换了信道'], '恢复原来的信道 100')):
            shown, buttons, _ = self.shows({**self.LEADER, 'dfs': {'downgraded': True, **dfs}})
            for text in texts:
                self.assertIn(text, shown)
            self.assertEqual([name for name in buttons if '恢复' in name], [button] if button else [])

    @unittest.skipUnless(shutil.which('node'), 'node not found')
    def test_view_of_a_search(self):
        found = [{'bssid': self.NEW, 'model': 'tr3000', 'signal': -80}]
        shown, buttons, _ = self.shows(self.LEADER, {'routers': found})
        for expected in ('Cudy TR3000', '0A:BC', '-80 dBm（弱'):
            self.assertIn(expected, shown)
        self.assertEqual(buttons[-1], '添加')
        self.assertNotIn('添加', self.shows({**self.LEADER, 'eligible': False}, {'routers': found})[1])
        for expected in ('没有找到', '恢复出厂', '没有登录过', '通电', '附近'):
            self.assertIn(expected, self.shows(self.LEADER, {'routers': []})[0])

    @unittest.skipUnless(shutil.which('node'), 'node not found')
    def test_only_addresses_become_links(self):
        self.assertEqual(self.node("return ['192.0.2.1', '255.0.10.99', '256.0.2.1', '192.0.2', '192.0.2.1.', '192.0.2.1.5', '192.0.2.1@x', '192.0.2.01', '', null].map(isIPv4)"),
                         [True, True] + [False] * 8)

    def views(self, *answers, first=None):
        """What the page says after each answer of "progress"."""
        return self.node(f"""let view = {f'firstView({json.dumps(first)})' if first else 'begin({ seen: "old" }, "add")'};
            return {json.dumps(answers)}.map(answer => {{ view = answer ? advance(view, answer) : {{ ...view, lost: true }};
                return [text(renderProgress(view)), isBusy(view), !!view.refresh, view.routers || null]; }});""")

    @unittest.skipUnless(shutil.which('node'), 'node not found')
    def test_view_of_a_pairing(self):
        job = {'id': 'new', 'method': 'add', 'state': 'done', 'message': ''}
        going = {'stage': 'pairing', 'message': '正在等待'}
        waiting, lost, sending, done, later = self.views({'pair': going, 'job': job}, None, {'pair': {'stage': 'provisioning', 'message': '正在发送'}, 'job': job},
                                                         *[{'pair': {'stage': 'done', 'message': '已添加 x'}, 'job': job}] * 2)
        self.assertIn('正在等待', waiting[0])
        self.assertIn('WPS', waiting[0])
        # A lost connection is normal then.
        self.assertIn('正在等待', lost[0])
        self.assertIn('正在自动重连', lost[0])
        self.assertIn('正在发送', sending[0])
        self.assertNotIn('重连', sending[0])
        self.assertIn('已添加 x', done[0])
        self.assertEqual([view[1:3] for view in (waiting, lost, sending, done, later)], [[True, True], [True, True], [True, False], [False, True], [False, False]])

        # It may fail before anybody has asked how it goes.
        failed = {'stage': 'failed', 'message': '没有响应'}
        self.assertIn('没有响应', self.views({'pair': failed, 'job': job})[0][0])
        # On a page that was opened again: what goes on and what has just failed, but nothing old.
        for recent, pair, expected in ((True, going, '正在等待'), (True, failed, '没有响应'), (False, failed, ''), (True, {'stage': 'done', 'message': 'x'}, '')):
            answer = {'recent': recent, 'pair': pair, 'job': job}
            shown = self.views(answer, first=answer)[0][0]
            self.assertIn(expected, shown)
            self.assertEqual(bool(expected), bool(shown))

    @unittest.skipUnless(shutil.which('node'), 'node not found')
    def test_view_of_a_job(self):
        idle = {'pair': {}, 'job': {'id': 'old', 'method': 'scan', 'state': 'done', 'message': '', 'routers': []}}
        job = lambda method, state, message='', **more: {'pair': {}, 'job': {'id': 'new', 'method': method, 'state': state, 'message': message, **more}}
        # Somebody may have started it on another page.
        nothing, running, done, later = self.views(idle, job('remove', 'running'), job('remove', 'done', '在 30 分钟后重启'), job('remove', 'done', '在 30 分钟后重启'), first=idle)
        self.assertEqual(nothing, ['', False, False, None])
        self.assertEqual(running[1], True)
        self.assertRegex(done[0], '已移除.*\n在 30 分钟后重启')
        self.assertEqual((done[1:3], later[0], later[2]), ([False, True], done[0], False))
        self.assertIn('移除失败：没有响应', self.views(job('remove', 'failed', '没有响应'), first=idle)[0][0])
        self.assertRegex(self.views(job('scan', 'failed', '搜索失败，请稍后重试'), first=idle)[0][0], '^搜索失败，请稍后重试$')
        self.assertEqual(self.views(job('scan', 'done', routers=[1]), first=idle)[0][3], [1])
        # The answer to the call was lost: the next one tells whether it got there.
        for answer, expected in ((idle, '没有收到请求'), (job('scan', 'running'), '正在搜索')):
            shown = self.node(f"return text(renderProgress(advance({{ ...begin({{ seen: 'old' }}, 'scan'), unsure: true, lost: true }}, {json.dumps(answer)})))")
            self.assertIn(expected, shown)

    def control(self, code, progress=None, status=None, readonly=False):
        """Run code with the page itself. "router" has what each call answers, null for no answer; "wait" lets time pass."""
        return self.node(f"""let time = 0, shown = '', active = [];
            const router = {{ progress: {json.dumps(progress or self.QUIET)}, status: {json.dumps(status or self.LEADER)} }}, asked = [];
            const answer = name => async argument => {{ asked.push(argument ? name + ' ' + argument : name); const reply = router[name]; if (reply == null) throw new Error('no answer'); return typeof reply === 'function' ? reply() : reply; }};
            const calls = Object.fromEntries(['status', 'progress', 'scan', 'add', 'reboot', 'remove', 'forget', 'restore160', 'leave'].map(name => [name, answer(name)]));
            const open = () => {{ const page = control(calls, () => time, {json.dumps(readonly)}, (status, view) => {{
                const parts = renderState(status, view), top = renderProgress(view); shown = text(top) + '|' + text(parts); active = buttons(parts); }});
                page.open(router.status, router.progress); return page; }};
            const wait = async seconds => {{ for (let end = time + seconds * 1000; time < end;) {{ time += 2000; await page.tick(); }} }};
            const job = (method, state, more) => ({{ ok: true, recent: true, pair: {{}}, job: {{ id: 'new', method, state, message: '', ...more }} }});
            let page = open(); {code}""")

    QUIET = {'ok': True, 'recent': False, 'pair': {}, 'job': {'id': 'old', 'method': 'remove', 'state': 'done', 'message': ''}}
    PAIRING = {'ok': True, 'recent': True, 'pair': {'stage': 'pairing', 'message': '正在等待'}, 'job': {'id': 'new', 'method': 'add', 'state': 'done', 'message': ''}}

    @unittest.skipUnless(shutil.which('node'), 'node not found')
    def test_page_through_a_pairing(self):
        item = json.dumps({'bssid': self.NEW})
        steps = self.control(f"""const seen = [], note = () => seen.push([shown.split('|')[0], active.length]);
            router.add = {{ ok: true, job: 'new' }}; router.progress = {json.dumps(self.PAIRING)};
            await page.start('add', {item}); note();
            router.progress = router.status = null; await wait(30); note();
            router.progress = {json.dumps(self.PAIRING)}; router.status = {json.dumps(self.LEADER)}; await wait(2); note();
            page = open(); note();
            router.progress = {{ ...router.progress, pair: {{ stage: 'done', message: '已添加 x' }} }}; asked.length = 0; await wait(2); note();
            return [seen, asked];""")
        going, lost, back, again, done = steps[0]
        for shown, count in (going, lost, back, again):
            self.assertIn('正在等待', shown)
            self.assertEqual(count, 0)
        self.assertEqual(['自动重连' in shown for shown, _ in steps[0]], [False, True, False, False, False])
        self.assertIn('已添加 x', done[0])
        self.assertGreater(done[1], 0)
        # The list has the new one at once.
        self.assertEqual(steps[1], ['progress', 'status'])

    @unittest.skipUnless(shutil.which('node'), 'node not found')
    def test_page_with_a_job_that_ends_between_two_looks(self):
        shown = self.control("""const seen = []; router.scan = { ok: true, job: 'new' };
            router.progress = job('scan', 'done', { routers: [{ bssid: 'x', model: 'tr3000', signal: -50 }] });
            await page.start('scan'); seen.push([shown, active.length]);
            // The page is left while a job runs; the next one shows it and its end.
            router.remove = { ok: true, job: 'other' }; router.progress = job('remove', 'running', { id: 'other' }); await page.start('remove', { id: 'x' });
            page = open(); seen.push([shown, active.length]);
            router.progress = job('remove', 'done', { id: 'other' }); await wait(2); seen.push([shown, active.length]);
            await wait(20); seen.push([shown, active.length]); return seen;""")
        self.assertIn('Cudy TR3000', shown[0][0])
        self.assertIn('正在移除', shown[1][0])
        self.assertIn('已移除', shown[2][0])
        self.assertEqual((shown[1][1], shown[3]), (0, shown[2]))

    @unittest.skipUnless(shutil.which('node'), 'node not found')
    def test_page_when_the_answer_to_a_call_is_lost(self):
        old = json.dumps(self.QUIET)
        for known, expected in ((True, '路由器没有收到请求'), (False, '没有收到路由器的回应')):
            shown = self.control(f"""const seen = []; if (!{json.dumps(known)}) {{ router.progress = null; page = open(); }}
                router.progress = null; await page.start('scan'); await wait(10); seen.push(shown);
                router.progress = {old}; await wait(2); seen.push(shown); return seen;""")
            self.assertIn('正在搜索', shown[0])
            self.assertIn(expected, shown[1])
            self.assertNotIn('已移除', shown[1])
        # It did arrive, though the page had never seen what was there before.
        self.assertIn('正在搜索', self.control("""router.progress = null; page = open(); await page.start('scan'); router.progress = job('scan', 'running'); await wait(2); return shown;"""))
        self.assertIn('已移除', self.control("""router.progress = null; page = open(); router.remove = { ok: true, job: 'new' }; router.progress = job('remove', 'done'); await page.start('remove', { id: 'x' }); return shown;"""))

    @unittest.skipUnless(shutil.which('node'), 'node not found')
    def test_page_that_takes_the_satellite_out(self):
        satellite = {'role': 'satellite', 'eligible': False, 'message': '', 'main_name': 'x', 'backhaul': 'wired', 'clients': 5, 'satellites': []}
        run = lambda code: self.control(f"""const seen = [], note = () => seen.push(shown); router.leave = {{ ok: true, job: 'new' }}; router.progress = job('leave', 'running');
            await page.start('leave'); note(); {code} note(); return [...seen, asked.length];""", status=satellite)
        # One lost answer is no proof, and a failure after it is shown.
        start, lost, failed, _ = run("router.progress = router.status = null; await wait(2); note(); router.progress = job('leave', 'failed', { message: '没有成功' }); router.status = " + json.dumps(satellite) + "; await wait(2);")
        for shown in (start, lost):
            self.assertIn('正在恢复出厂设置', shown)
            self.assertNotIn('5 台', shown)
        self.assertIn('退出失败：没有成功', failed)
        self.assertIn('退出组网', failed)
        # It started again as it was, or did not start again at all, or never ends.
        self.assertIn('仍是子路由', run(f"router.progress = router.status = null; await wait(60); router.progress = {{ ok: true, pair: {{}}, job: {{}} }}; router.status = {json.dumps(satellite)}; await wait(2);")[1])
        early, late, _ = run("router.progress = job('leave', 'done'); await wait(30); note(); await wait(40);")[1:]
        self.assertIn('正在恢复出厂设置', early)
        self.assertIn('仍是子路由', late)
        self.assertIn('没有完成', run("await wait(370);")[1])
        # Silence to the end: done, and nobody is asked any more.
        waiting, over, before, _, after = run("router.progress = router.status = null; await wait(300); note(); await wait(70); note(); seen.push(asked.length); await wait(60);")[1:]
        self.assertIn('正在恢复出厂设置', waiting)
        self.assertIn('应该已经完成', over)
        self.assertNotIn('5 台', over)
        self.assertEqual(before, after)

    @unittest.skipUnless(shutil.which('node'), 'node not found')
    def test_page_that_never_hears_of_the_reset_again(self):
        satellite = {'role': 'satellite', 'eligible': False, 'message': '', 'main_name': 'x', 'backhaul': 'wired', 'clients': 5, 'satellites': []}
        waiting, over, asked, later = self.control("""router.leave = router.progress = router.status = null; await page.start('leave');
            const seen = []; await wait(300); seen.push(shown); await wait(70); seen.push(shown, asked.length); await wait(60); return [...seen, asked.length];""", status=satellite)
        self.assertIn('正在恢复出厂设置', waiting)
        self.assertIn('应该已经完成', over)
        self.assertNotIn('自动重连', over)
        self.assertEqual(asked, later)
        # It may still have begun, or never have got the request.
        for reply, expected in (("job('leave', 'running')", '正在恢复出厂设置'), (json.dumps(self.QUIET), '没有收到请求'), ("{ ok: false, message: 'x' }", '没有完成')):
            shown = self.control(f"""router.leave = router.progress = null; await page.start('leave'); await wait(300); router.progress = {reply}; await wait(70); return shown;""", status=satellite)
            self.assertIn(expected, shown)
            self.assertNotIn('应该已经完成', shown)
        # Other actions end in the usual way, however long it takes.
        self.assertIn('自动重连', self.control("router.scan = router.progress = null; await page.start('scan'); await wait(500); return shown;"))

    @unittest.skipUnless(shutil.which('node'), 'node not found')
    def test_page_only_starts_what_it_may(self):
        self.assertEqual(self.control("await page.start('scan'); return asked;", readonly=True), [])
        refused = self.control("router.scan = { ok: false, message: '请等它完成' }; await page.start('scan'); return [shown, active.length, asked];")
        self.assertIn('请等它完成', refused[0])
        self.assertGreater(refused[1], 0)
        # Two clicks, and an answer from before the click.
        self.assertEqual(self.control("""let release; router.progress = () => new Promise(done => { release = done; });
            const looking = page.tick(), rest = [1, 2, 3, 4].map(() => page.tick());
            router.scan = { ok: true, job: 'new' }; const first = page.start('scan'), second = page.start('scan');
            const old = release; router.progress = job('scan', 'running'); await first; await second;
            old(job('scan', 'done', { id: 'older', routers: [] })); await Promise.all([looking, ...rest]);
            return [asked.filter(name => name === 'scan').length, shown.startsWith('正在搜索')];"""), [1, True])

    @unittest.skipUnless(shutil.which('node'), 'node not found')
    def test_view_asks_before_it_does_harm(self):
        item = {**self.ONLINE, 'bssid': self.NEW}
        asked = self.node(f"return Object.fromEntries(['scan', 'add', 'reboot', 'remove', 'forget', 'restore160', 'leave'].map(name => [name, question(name, {json.dumps(item)}, {{ satellites: [1] }})]))")
        self.assertIsNone(asked.pop('scan'))
        for method, words in {'add': ('2–5 分钟', 'WPS', '断开几秒'), 'reboot': ('断网',), 'remove': ('恢复出厂', '最后一台'), 'forget': ('仍然连着', '移除', '最后一台'),
                              'restore160': ('60 秒', '30 分钟', '不能保证'), 'leave': ('恢复出厂', '清除')}.items():
            for word in words:
                self.assertIn(word, ''.join(filter(None, asked[method][3])), method)
        # A router with its default address must not come up in the LAN of the main router.
        for method, lines in asked.items():
            self.assertEqual('网线' in ''.join(filter(None, lines[3])), method in ('add', 'remove', 'forget', 'leave'), method)
        wired = self.node(f"return ['wired', 'wireless', undefined].map(backhaul => [question('remove', {{ ...{json.dumps(item)}, backhaul }}, {{}}), question('leave', undefined, {{ backhaul }})].map(asked => asked[3].filter(Boolean)))")
        for backhaul, texts in zip(('wired', 'wireless', None), wired):
            for lines in texts:
                self.assertEqual('先拔掉' in lines[0], backhaul == 'wired')
                self.assertEqual(sum('先拔掉' in line for line in lines), 1)


@unittest.skipUnless(shutil.which(UCODE[0]), 'ucode interpreter not found')
class Scan(MeshShell):
    BSSID = [':'.join(['02', '00', '00', '00', '00', f'{n:02x}']) for n in range(16)]
    DONE = {'cmd': 34, 'msg': {'dev': 'phy0.1-ap0'}}

    def bss(self, number, *elements, signal=-4850, frequency=5180):
        return {'bss': {'bssid': self.BSSID[number], 'signal_mbm': signal, 'frequency': frequency, 'information_elements': [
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

    def test_a_router_is_listed_by_its_5_ghz_address_only(self):
        mark = (221, '\x02TRm1;fresh;tr3000')
        result = self.scan(self.bss(1, mark, frequency=2412), self.bss(2, mark, frequency=5200), self.bss(3, mark, frequency=None))
        self.assertEqual((result.returncode, result.stdout), (0, f'{self.BSSID[2]}\t-48\t1;fresh;tr3000\n'))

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
