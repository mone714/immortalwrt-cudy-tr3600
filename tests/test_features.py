"""The feature list, config.seed, workflow form and package sources must agree."""
import json
import re
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from audit_source import PERSONAL, SECRETS, find
from select_features import FEATURES, complete, defaults, from_inputs, leaked, render, selected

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


class Workflow(unittest.TestCase):
    def test_form_matches_the_feature_list(self):
        text = (ROOT / '.github/workflows/build.yml').read_text(encoding='utf-8')
        form = re.findall(r'^      (\w+):\n        description: (.+)\n        type: boolean\n        default: (\w+)$', text, re.M)
        expected = [(name, item['title'], str(item['default']).lower()) for name, item in FEATURES.items()]
        self.assertEqual([row for row in form if row[0] != 'release'], expected)
        self.assertLessEqual(len(form), 25, 'GitHub accepts no more inputs')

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

    def test_default_address_is_documented(self):
        self.assertIn('CONFIG_TARGET_PREINIT_IP="192.168.10.1"', SEED)
        self.assertIn('CONFIG_TARGET_DEFAULT_LAN_IP_FROM_PREINIT=y', SEED)
        self.assertIn('`192.168.10.1`', (ROOT / 'README.md').read_text(encoding='utf-8'))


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
