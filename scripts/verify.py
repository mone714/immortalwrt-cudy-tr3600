#!/usr/bin/env python3
"""Check a finished image against config.seed, then collect it in dist/.

Image inspection only: it cannot show that the firmware works on a router.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

from audit_source import SECRETS, find
from prepare import LOCK, OPENCLASH_UI, PAGE_VERSION, ROOT, SRC, WED_PATCHES, needs_wed_patches, page_version
from select_features import BOARDS, FEATURES, selected, selected_board

TARGET = SRC / 'bin/targets/mediatek/filogic'
REQUIRED_FILES = [
    'sbin/tempinfo', 'sbin/fw4', 'etc/uci-defaults/30_luci-theme-fuckme', 'etc/uci-defaults/98-tr3600-feeds', 'etc/uci-defaults/99-tr3600', 'etc/board.d/99-tr3600-names',
    'usr/libexec/tr3600-wifi-temp', 'usr/share/rpcd/ucode/tr3600.home', 'usr/share/luci/menu.d/luci-app-tr3600-home.json',
    'www/luci-static/resources/view/tr3600-home.js', 'www/luci-static/fuckme/css/fuckme.css',
]
REQUIRED_MODULES = ['usb-storage', 'uas', 'ntfs3', 'nft_fullcone', 'nft_flow_offload']
PREBUILT = {'openclash': 'etc/openclash/core/clash_meta', 'quickstart': 'usr/sbin/quickstart'}


def require(condition, message):
    if not condition:
        raise SystemExit('FAILED: ' + message)


def only(pattern):
    found = list(TARGET.glob(pattern))
    require(len(found) == 1, f'expected one {pattern}, found {len(found)}')
    return found[0]


def check_archive(image, work, board):
    profile = board['profile']
    with tarfile.open(image) as archive:
        names = archive.getnames()
        for part in ('CONTROL', 'kernel', 'root'):
            require(f'sysupgrade-{profile}/{part}' in names, f'sysupgrade archive lacks {part}')
        with archive.extractfile(f'sysupgrade-{profile}/root') as source, (work / 'root.squashfs').open('wb') as output:
            shutil.copyfileobj(source, output)
    metadata = subprocess.run([SRC / 'staging_dir/host/bin/fwtool', '-i', '-', image],
                              check=True, capture_output=True, text=True).stdout
    require(json.loads(metadata)['supported_devices'][0] == board['compatible'], 'image metadata names another device')
    require(image.stat().st_size <= board['image_limit_kib'] * 1024, 'image exceeds the flash partition')
    # The console device node needs root to unpack and is irrelevant here.
    subprocess.run([SRC / 'staging_dir/host/bin/unsquashfs4', '-q', '-n', '-d', work / 'root',
                    '-excludes', work / 'root.squashfs', 'dev/console'], check=True)
    return work / 'root'


def check_packages(manifest, seed, chosen, board):
    packages = dict(line.split(' - ', 1) for line in manifest.read_text().splitlines() if ' - ' in line)
    wanted = set(re.findall(r'^CONFIG_PACKAGE_(\S+)=y$', seed, re.M)) - {'xz-utils'}  # a menu gate, not a package
    require(not wanted - packages.keys(), f'packages missing: {sorted(wanted - packages.keys())}')
    for name, item in FEATURES.items():
        extra = [package for package in item['packages'] if package in packages and name not in chosen]
        require(not extra, f'deselected feature {name} is installed: {extra}')
    foreign = {package for item in BOARDS.values() for package in item['packages']} - set(board['packages'])
    require(not foreign & packages.keys(), f'packages of another router are installed: {sorted(foreign & packages.keys())}')
    series = re.search(r'^LINUX_VERSION-(\S+) = (\S+)$', (SRC / 'target/linux/generic/kernel-6.18').read_text(), re.M)
    version = series.group(1) + series.group(2)
    require(packages['kernel'].startswith(version + '~'), f"unexpected kernel {packages['kernel']}")
    return packages, version


def check_files(rootfs, seed, chosen, board):
    for name in REQUIRED_FILES + [name for feature in chosen for name in FEATURES[feature]['files']]:
        require((rootfs / name).is_file(), f'missing file {name}')
    for name in (PREBUILT[feature] for feature in PREBUILT if feature in chosen):
        header = (rootfs / name).read_bytes()[:20]
        require(header[:4] == b'\x7fELF' and header[18:20] == b'\xb7\x00', f'{name} is not an AArch64 program')
    if 'quickstart' in chosen:
        for name, piece in (('www/luci-static/quickstart/app.js', 'tr3600Ports.check('), ('usr/lib/lua/luci/controller/istore_backend.lua', 'luci.tr3600_ports')):
            require(piece in (rootfs / name).read_text(encoding='utf-8'), f'{name} lacks the USB WAN change')
    if 'openclash' in chosen:
        page = 'usr/lib/lua/luci/view/openclash/config_merge_editor.htm'
        require('myEditor_def.value = OC_EDITOR_STREAM_MARKER' in (rootfs / page).read_text(encoding='utf-8'), 'OpenClash could not save its config page')
        for name, spec in LOCK['dashboards'].items():
            shipped = rootfs / 'usr/share/openclash/ui' / name / 'index.html'
            require(shipped.is_file() and shipped.read_bytes() == (SRC / OPENCLASH_UI / name / 'index.html').read_bytes(),
                    f'the {name} panel is not release {spec["version"]}')
    if 'luci-app-tr3600-fan' in board['packages']:
        require((rootfs / 'etc/rc.d/S13tr3600-fan').is_symlink(), 'the fan would wait for other services')
    require("country && band_name != '2g'" not in (rootfs / 'lib/wifi/mac80211.uc').read_text(encoding='utf-8'), '5 GHz would not get the default Wi-Fi name')
    require('network reload' in (rootfs / 'etc/hotplug.d/ieee80211/10-wifi-detect').read_text(encoding='utf-8'), 'Wi-Fi would stay off on the first start')
    require('tr3600-wifi-temp' in (rootfs / 'sbin/tempinfo').read_text(encoding='utf-8'), 'tempinfo still waits for the Wi-Fi firmware')
    require('class="sidebar-foot"' in (rootfs / 'usr/share/ucode/luci/template/themes/fuckme/header.ut').read_text(encoding='utf-8'), 'the light and dark switch is not in the sidebar')
    require(not (rootfs / 'www/luci-static/argon').exists(), 'Argon would take the place of the own theme')
    theme = ROOT / 'package/luci-theme-fuckme'
    for folder, place in (('htdocs', 'www'), ('root', ''), ('ucode', 'usr/share/ucode/luci')):
        for source in (path for path in (theme / folder).rglob('*') if path.is_file() and path.name != '.DS_Store'):
            target = rootfs / place / source.relative_to(theme / folder)
            require(target.is_file(), f'{source.name} of the theme is missing')
            require(source.parent.name != 'rpcd' or os.access(target, os.X_OK), f'{source.name} cannot be run')
            # The build shortens scripts and fills in the version.
            if source.suffix != '.js' and b'PKG_VERSION' not in source.read_bytes():
                require(target.read_bytes() == source.read_bytes(), f'{source.name} is not the one of this firmware')
    require((rootfs / PAGE_VERSION).read_text().strip() == page_version(), 'browsers would keep the page scripts of another build')
    modules = {path.stem for path in (rootfs / 'lib/modules').rglob('*.ko')}
    wanted = {*REQUIRED_MODULES, *board['modules'], *(name for feature in chosen for name in FEATURES[feature].get('modules', []))}
    require(not wanted - modules, f'kernel modules missing: {sorted(wanted - modules)}')
    lan = re.search(r'^CONFIG_TARGET_PREINIT_IP="(.+)"$', seed, re.M).group(1)
    require(f'pi_ip="{lan}"' in (rootfs / 'lib/preinit/00_preinit.conf').read_text()
            and f'ipaddr "{lan}"' in (rootfs / 'etc/board.d/99-lan-ip').read_text(), f'default address is not {lan}')
    for package in (ROOT / 'package').iterdir():
        installed = package.name in re.findall(r'^CONFIG_PACKAGE_(\S+)=y$', seed, re.M)
        for source in (path for path in (package / 'files').rglob('*') if path.is_file() and installed):
            target = rootfs / source.relative_to(package / 'files')
            require(target.read_bytes() == source.read_bytes(), f'{target.relative_to(rootfs)} differs from its source')
    return lan


def check_login(rootfs):
    root = next(line for line in (rootfs / 'etc/shadow').read_text().splitlines() if line.startswith('root:'))
    require(root.split(':')[1] == '', 'a new router would ask for a password nobody knows')


def check_private(rootfs):
    for pattern in ('etc/dropbear/*key*', 'etc/dropbear/authorized_keys', 'root/.ssh/*', 'etc/uhttpd.key', 'etc/tailscale/*',
                    'etc/openclash/config/*', 'etc/zerotier/*', 'etc/tr3600-usb/*'):
        require(not [path for path in rootfs.glob(pattern) if path.is_file()], f'private state in the image: {pattern}')
    for line in (rootfs / 'etc/shadow').read_text().splitlines():
        require(line.split(':')[1] in {'', '*', '!', '!!', 'x'}, 'a password is embedded in the image')
    for folder in ('etc/config', 'etc/uci-defaults'):
        for path in (rootfs / folder).iterdir():
            require(not path.is_file() or not find(path.read_bytes(), SECRETS), f'credential in {folder}/{path.name}')


if __name__ == '__main__':
    seed = (ROOT / 'config.seed').read_text(encoding='utf-8')
    chosen, router = selected(seed), selected_board(seed)
    board = BOARDS[router]
    image = only('*-squashfs-sysupgrade.bin')
    require(image.name.endswith(f"-{board['profile']}-squashfs-sysupgrade.bin"), f'{image.name} is for another router')
    manifest = only(f"*{board['profile']}*.manifest")
    require(not list(TARGET.glob('*initramfs*')), 'an image that only runs from memory was built as well')
    work, dist = ROOT / 'audit', ROOT / 'dist'
    for folder in (work, dist):
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
    rootfs = check_archive(image, work, board)
    packages, kernel = check_packages(manifest, seed, chosen, board)
    lan = check_files(rootfs, seed, chosen, board)
    check_login(rootfs)
    check_private(rootfs)
    for name, target in WED_PATCHES.items():
        require((SRC / target).exists() == needs_wed_patches(router, chosen), f'WED {name} does not match the selection')
    for path in [image, manifest, ROOT / 'config.seed']:
        shutil.copyfile(path, dist / path.name)
    (dist / 'verification.json').write_text(json.dumps({
        'router': board['title'], 'base': json.loads((ROOT / 'sources.json').read_text())['immortalwrt'],
        'kernel': kernel, 'default_address': lan, 'optional_features': sorted(chosen), 'packages': len(packages),
        'image_sha256': hashlib.sha256(image.read_bytes()).hexdigest(),
        'scope': 'image contents only; not tested on a router',
    }, indent=2) + '\n')
    sums = [f'{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}' for path in sorted(dist.iterdir())]
    (dist / 'SHA256SUMS').write_text('\n'.join(sums) + '\n')
    print((dist / 'verification.json').read_text())
