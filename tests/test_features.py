"""The feature list, config.seed, workflow form and package sources must agree."""
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import unittest
import unittest.mock
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from audit_source import PERSONAL, SECRETS, find
from prepare import fetch, unpack_dashboard
from select_features import (BOARDS, FEATURES, board_options, complete, defaults, from_inputs, leaked,
                             render, render_board, selected, selected_board)

SEED = (ROOT / 'config.seed').read_text(encoding='utf-8')


class Selection(unittest.TestCase):
    def test_committed_seed_is_the_default_selection(self):
        self.assertEqual(render(SEED, defaults()), SEED)

    def test_every_feature_can_be_toggled_alone(self):
        for chosen in [{name} for name in FEATURES] + [set(), set(FEATURES)]:
            self.assertEqual(selected(render(SEED, chosen)), complete(chosen))

    def test_a_feature_brings_what_it_cannot_do_without(self):
        self.assertEqual(selected(render(SEED, {'quickstart'})), {'quickstart', 'istore'})
        for item in FEATURES.values():
            self.assertLessEqual(set(item.get('requires', [])), FEATURES.keys())

    def test_base_does_not_request_optional_packages(self):
        base = render(SEED, set()).splitlines()
        for item in FEATURES.values():
            for package in item['packages']:
                self.assertNotIn(f'CONFIG_PACKAGE_{package}=y', base)

    def test_mistakes_are_reported(self):
        with self.assertRaises(ValueError):
            render(SEED, {'typo'})
        with self.assertRaises(RuntimeError):
            selected(render(SEED, {'openclash'}).replace('CONFIG_PACKAGE_tr3600-mihomo=y', ''))
        with self.assertRaises(RuntimeError):
            from_inputs('{"openclash": true}')
        self.assertEqual(leaked(set(), 'CONFIG_PACKAGE_zerotier=y'), ['zerotier'])


class Router(unittest.TestCase):
    def test_committed_seed_is_for_the_tr3600(self):
        self.assertEqual(render_board(SEED, 'tr3600'), SEED)

    def test_the_router_and_the_features_are_independent(self):
        for board in BOARDS:
            for chosen in (set(), defaults(), set(FEATURES)):
                for seed in (render(render_board(SEED, board), chosen), render_board(render(SEED, chosen), board)):
                    self.assertEqual((selected_board(seed), selected(seed)), (board, chosen))

    def test_only_one_router_and_only_its_own_packages_are_enabled(self):
        for board in BOARDS:
            enabled = [line for line in render_board(SEED, board).splitlines() if '_DEVICE_' in line and line.endswith('=y')]
            self.assertEqual(enabled, [f"CONFIG_{board_options(board)[0]}=y"])
        self.assertNotIn('CONFIG_PACKAGE_luci-app-tr3600-fan=y', render_board(SEED, 'tr3000'))

    def test_the_fan_is_the_only_thing_the_tr3000_does_without(self):
        enabled = lambda board: {line for line in render_board(SEED, board).splitlines() if line.endswith('=y') and '_DEVICE_' not in line}
        self.assertEqual(enabled('tr3600') - enabled('tr3000'), {'CONFIG_PACKAGE_luci-app-tr3600-fan=y'})
        self.assertLessEqual(enabled('tr3000'), enabled('tr3600'))

    def test_mistakes_are_reported(self):
        with self.assertRaises(ValueError):
            render_board(SEED, 'tr3000-128mb')
        both = SEED.replace('# CONFIG_TARGET_mediatek_filogic_DEVICE_cudy_tr3000-256mb-v1 is not set', 'CONFIG_TARGET_mediatek_filogic_DEVICE_cudy_tr3000-256mb-v1=y')
        for seed in (both, SEED.replace('CONFIG_PACKAGE_luci-app-tr3600-fan=y\n', ''), SEED.replace('tr3600-v1=y', 'tr3600-v1=n')):
            with self.assertRaises(RuntimeError):
                selected_board(seed)

    def test_the_wed_port_is_for_the_tr3600_only(self):
        from prepare import needs_wed_patches
        self.assertEqual([needs_wed_patches(board, chosen) for board in ('tr3600', 'tr3000') for chosen in ({'acceleration'}, set())],
                         [True, False, False, False])


class Workflow(unittest.TestCase):
    FOLDER = ROOT / '.github/workflows'
    FORMS = {'tr3600': 'build.yml', 'tr3000': 'build-tr3000.yml'}

    def test_every_router_has_a_workflow_of_its_own(self):
        self.assertEqual(self.FORMS.keys(), BOARDS.keys())
        self.assertEqual({path.name for path in self.FOLDER.iterdir()}, set(self.FORMS.values()))
        for board, name in self.FORMS.items():
            text = (self.FOLDER / name).read_text(encoding='utf-8')
            self.assertTrue(text.startswith(f'name: build cudy-{board}\n'))
            self.assertIn(f"|| '{board}' }}}}" if name == 'build.yml' else f'      board: {board}\n', text)

    def test_forms_match_the_feature_list(self):
        expected = [(name, item['title'], str(item['default']).lower()) for name, item in FEATURES.items()]
        for name in self.FORMS.values():
            text = (self.FOLDER / name).read_text(encoding='utf-8')
            form = re.findall(r'^      (\w+):\n        description: (.+)\n        type: boolean\n        default: (\w+)$', text, re.M)
            self.assertEqual([row for row in form if row[0] != 'release'], expected, name)
            self.assertIn('release', [row[0] for row in form], name)
            self.assertLessEqual(len(form), 25, 'GitHub accepts no more inputs')

    def test_release_is_tagged_where_the_token_may_tag(self):
        text = (self.FOLDER / 'build.yml').read_text(encoding='utf-8')
        script = textwrap.dedent(text[text.index('        run: |\n          (cd dist') + len('        run: |\n'):])
        # The shell of macOS knows neither ${x^^} nor sha256sum.
        script = script.replace('${BOARD^^}', '$BOARD')
        stub = """#!/bin/sh
[ "$1" = api ] || { printf '%s\\n' "$@" > created; exit 0; }
[ -z "$BROKEN" ] || exit 1
case "$2" in *ref=abc) echo "build.yml $BUILT" ;; *ref=main) echo 'build.yml 2' ;; esac
"""
        for built, broken, target in (('2', '', 'abc'), ('1', '', 'main'), ('2', '1', None)):
            with self.subTest(built=built, broken=broken), tempfile.TemporaryDirectory() as folder:
                Path(folder, 'dist').mkdir()
                Path(folder, 'dist/features.txt').write_text('- [x] OpenClash\n', encoding='utf-8')
                for name, body in (('gh', stub), ('sha256sum', '#!/bin/sh\n')):
                    Path(folder, name).write_text(body)
                    Path(folder, name).chmod(0o755)
                result = subprocess.run(['bash', '-e', '-c', script], cwd=folder, capture_output=True, text=True, env={
                    **os.environ, 'PATH': folder + ':' + os.environ['PATH'], 'BUILT': built, 'BROKEN': broken,
                    'BOARD': 'tr3000', 'TAG': 't', 'MAIN': 'main', 'GH_REPO': 'o/r', 'GITHUB_SHA': 'abc', 'GITHUB_RUN_NUMBER': '7'})
                self.assertEqual(result.returncode, 0 if target else 1, result.stderr)
                if not target:
                    self.assertFalse(Path(folder, 'created').exists())
                    continue
                made = Path(folder, 'created').read_text(encoding='utf-8').splitlines()
                self.assertEqual(made[made.index('--target') + 1], target)
                notes = Path(folder, 'notes.md').read_text(encoding='utf-8')
                self.assertIn('源码提交：abc', notes)
                self.assertEqual('较新的提交' in notes, target == 'main')

    def test_inputs_accept_booleans_and_strings(self):
        values = {name: 'false' for name in FEATURES}
        values.update(samba=True, wireguard='true', release=True)
        self.assertEqual(from_inputs(json.dumps(values)), {'samba', 'wireguard'})


class OpenClash(unittest.TestCase):
    def test_only_the_save_error_is_changed(self):
        changed = [line for patch in (ROOT / 'patches/luci').glob('*.patch')
                   for line in patch.read_text(encoding='utf-8').splitlines() if line.startswith('+++ ')]
        self.assertEqual(changed, ['+++ b/applications/luci-app-openclash/luasrc/view/openclash/config_merge_editor.htm'])

    def test_the_theme_leaves_openclash_alone(self):
        theme = ROOT / 'package/luci-theme-fuckme'
        for path in (*theme.rglob('*.css'), *theme.rglob('*.ut'), *theme.rglob('*.js')):
            text = path.read_text(encoding='utf-8').lower()
            for word in ('openclash', '--oc-', 'oc-theme', 'data-plugin-colors', '.dashboard-btn'):
                self.assertNotIn(word, text, path.name)


class Sources(unittest.TestCase):
    def test_everything_is_pinned_to_a_full_commit(self):
        lock = json.loads((ROOT / 'sources.json').read_text())
        for spec in [lock['immortalwrt'], *lock['feeds'].values(), *lock['extra_feeds'].values()]:
            self.assertRegex(spec['commit'], r'^[0-9a-f]{40}$')
        self.assertTrue(lock['immortalwrt']['commit'].startswith(lock['immortalwrt']['revision'].split('-')[1]))

    def test_dashboards_are_pinned_releases(self):
        lock = json.loads((ROOT / 'sources.json').read_text())
        self.assertEqual(set(lock['dashboards']), {'zashboard', 'metacubexd'})
        for name, spec in lock['dashboards'].items():
            self.assertRegex(spec['sha256'], r'^[0-9a-f]{64}$')
            self.assertTrue(spec['url'].startswith('https://github.com/'), name)
            self.assertIn(f"/releases/download/{spec['version']}/", spec['url'])

    def test_default_address_is_documented(self):
        self.assertIn('CONFIG_TARGET_PREINIT_IP="192.168.10.1"', SEED)
        self.assertIn('CONFIG_TARGET_DEFAULT_LAN_IP_FROM_PREINIT=y', SEED)
        self.assertIn('`192.168.10.1`', (ROOT / 'README.md').read_text(encoding='utf-8'))


class Dashboards(unittest.TestCase):
    """OpenClash's panels are replaced by whole releases, as its own update button does."""
    INDEX = '<script type="module" src="./assets/app.js"></script><link href="./assets/app.css"><link href="https://cdn.example/x.css">'

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.target = self.root / 'ui/zashboard'
        (self.target / 'assets').mkdir(parents=True)
        (self.target / 'assets/old.js').write_text('old')
        (self.target / 'index.html').write_text('old')

    @staticmethod
    def zipped(files):
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as packed:
            for name, text in files.items():
                packed.writestr(name, text)
        return data.getvalue()

    @staticmethod
    def tarred(files):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode='w:gz') as packed:
            for name, text in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(text.encode())
                packed.addfile(info, io.BytesIO(text.encode()))
        return data.getvalue()

    def release(self, prefix=''):
        return {prefix + 'index.html': self.INDEX, prefix + 'assets/app.js': 'js', prefix + 'assets/app.css': 'css'}

    def test_release_in_a_folder_replaces_the_old_panel(self):
        unpack_dashboard(self.zipped(self.release('dist/')), self.target)
        self.assertEqual(sorted(p.relative_to(self.target).as_posix() for p in self.target.rglob('*') if p.is_file()),
                         ['assets/app.css', 'assets/app.js', 'index.html'])
        self.assertEqual([p.name for p in self.target.parent.iterdir()], ['zashboard'])

    def test_release_at_the_top_of_a_tarball(self):
        unpack_dashboard(self.tarred(self.release('./')), self.target)
        self.assertEqual((self.target / 'index.html').read_text(), self.INDEX)

    def test_incomplete_release_keeps_the_old_panel(self):
        broken = self.release()
        del broken['assets/app.js']
        for archive in (self.zipped(broken), self.zipped({'readme.txt': 'x'})):
            with self.assertRaises(SystemExit):
                unpack_dashboard(archive, self.target)
            self.assertEqual((self.target / 'index.html').read_text(), 'old')
            self.assertEqual([p.name for p in self.target.parent.iterdir()], ['zashboard'])

    def test_download_must_match_its_checksum(self):
        path = self.root / 'release.zip'
        path.write_bytes(b'release')
        self.assertEqual(fetch(path.as_uri(), hashlib.sha256(b'release').hexdigest()), b'release')
        with self.assertRaises(SystemExit):
            fetch(path.as_uri(), '0' * 64)


class Audit(unittest.TestCase):
    # Put together here, or the audit would refuse this file.
    def assertFound(self, label, *texts):
        for text in texts:
            self.assertEqual(find(text.encode(), SECRETS, PERSONAL), [label] if label else [], text)

    def test_mail_addresses_are_refused(self):
        self.assertFound('mail address', 'me' + '@gmail.com', 'Mail: First.Last+x' + '@mail.example-host.co.uk.',
                         'x' + 'jerrykuku@gmail.com', 'jerrykuku@gmail.com' + '.cn')

    def test_credits_and_lookalikes_are_not_mail_addresses(self):
        self.assertFound(None, 'Jerryk <jerrykuku@gmail.com>', 'JOW@openwrt.org.', 'user@example.com', 'icon@2x.png',
                         'uses: actions/checkout@3d3c42e5aac5', 'git@github.com:openwrt/mt76.git')

    def test_subscription_links_are_refused(self):
        host = 'https:' + '//sub.host.net'
        self.assertFound('subscription link', host + '/api/v1/client/subscribe?token' + '=0123456789abcdef',
                         host + ':8443/x?clash=1&amp;token' + '=0123456789abcdef', 'http:' + '//1.2.3.4/link' + '/AbCdEf0123456789?sub=3',
                         host + '/s' + '/0123456789abcdef0123456789abcdef')

    def test_ordinary_links_are_not_subscriptions(self):
        self.assertFound(None, 'https://github.com/immortalwrt/luci.git', 'https://host/sub?token=$TOKEN',
                         'https://host/subscribe', 'https://host/s/page', 'https://host/?key=value')


class PageVersion(unittest.TestCase):
    def test_the_firmware_marks_its_page_scripts(self):
        import prepare
        with tempfile.TemporaryDirectory() as folder, unittest.mock.patch.object(prepare, 'SRC', Path(folder)):
            prepare.copy_files()
            self.assertEqual((Path(folder) / 'files' / prepare.PAGE_VERSION).read_text().strip(), prepare.page_version())
            self.assertTrue((Path(folder) / 'files/etc/uci-defaults/99-tr3600').exists())


if __name__ == '__main__':
    unittest.main()
