#!/usr/bin/env python3
"""Check out the pinned ImmortalWrt base, port TR3600 onto it and configure it for one router.

Only prepares sources and .config under immortalwrt/; it compiles no firmware.
"""
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

from audit_source import audit
from ports_page import patch as patch_ports_page
from select_features import BOARDS, FEATURES, leaked, selected, selected_board

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'immortalwrt'
LOCK = json.loads((ROOT / 'sources.json').read_text())
# The base's own patch directories; applied after everything already in there. The
# base supports WED on the TR3000 by itself, so these are for the TR3600 only.
WED_PATCHES = {
    'kernel.patch': 'target/linux/mediatek/patches-6.18/999-tr3600-wed.patch',
    'mt76.patch': 'package/kernel/mt76/patches/999-tr3600-wed.patch',
}


def needs_wed_patches(board, chosen):
    return 'acceleration' in chosen and BOARDS[board]['wed_patches']


# The theme adds this file to the address of every page script. LuCI's own version and
# the dates in the image are the same for all builds of one base, so browsers would
# go on using the scripts of the firmware before.
PAGE_VERSION = 'www/luci-static/fuckme/js-version'


def page_version():
    digest = hashlib.sha256()
    for name in ('package', 'patches', 'files', 'scripts/ports_page.py', 'sources.json'):
        path = ROOT / name
        for file in sorted(path.rglob('*')) if path.is_dir() else [path]:
            if file.is_file() and file.name != '.DS_Store' and '__pycache__' not in file.parts:
                digest.update(f'{file.relative_to(ROOT).as_posix()}\0'.encode() + hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()[:16]


def copy_files():
    shutil.copytree(ROOT / 'files', SRC / 'files')
    target = SRC / 'files' / PAGE_VERSION
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(page_version() + '\n')


def run(*args, cwd=SRC):
    subprocess.run([str(arg) for arg in args], cwd=cwd, check=True)


def checkout_base():
    if SRC.exists():
        raise SystemExit(f'{SRC} already exists; remove it to prepare again')
    base = LOCK['immortalwrt']
    SRC.mkdir()
    run('git', 'init', '-q')
    run('git', 'fetch', '-q', '--depth', '1', base['url'], base['commit'])
    run('git', '-c', 'advice.detachedHead=false', 'checkout', '-q', 'FETCH_HEAD')
    # A shallow checkout cannot count commits, so state the revision.
    (SRC / 'version').write_text(base['revision'] + '\n')
    for patch in sorted((ROOT / 'patches').glob('*.patch')):
        run('git', 'apply', patch)


def install_feeds():
    feeds = {**LOCK['feeds'], **LOCK['extra_feeds']}
    lines = [f"src-git {name} {spec['url']}^{spec['commit']}" for name, spec in feeds.items()]
    lines.append(f"src-link tr3600 {ROOT / 'package'}")
    (SRC / 'feeds.conf').write_text('\n'.join(lines) + '\n')
    run('./scripts/feeds', 'update', '-a')
    for name in ('packages', 'luci', 'nas_packages', 'nas_luci'):
        for patch in sorted((ROOT / 'patches' / name).glob('*.patch')):
            run('git', 'apply', patch, cwd=SRC / 'feeds' / name)
    patch_ports_page(SRC / 'feeds/nas_luci')
    for name in LOCK['feeds']:
        run('./scripts/feeds', 'install', '-a', '-p', name)
    for name, spec in LOCK['extra_feeds'].items():
        run('./scripts/feeds', 'install', '-p', name, *spec['install'])
    run('./scripts/feeds', 'install', '-a', '-p', 'tr3600')


def configure(seed, chosen):
    (SRC / '.config').write_text(seed)
    run('make', 'defconfig')
    configuration = (SRC / '.config').read_text()
    lines = set(configuration.splitlines())
    dropped = [line for line in seed.splitlines() if line.startswith('CONFIG_') and line not in lines]
    if dropped:
        raise SystemExit(f'Dropped by defconfig: {dropped}')
    unserved = [name for name in [*LOCK['extra_feeds'], 'tr3600'] if f'CONFIG_FEED_{name}=y' in lines]
    if unserved:
        raise SystemExit(f'Feeds without a package server would break apk upgrade: {unserved}')
    unwanted = leaked(chosen, configuration)
    if unwanted:
        raise SystemExit(f'Deselected features pulled back in by dependencies: {unwanted}')


if __name__ == '__main__':
    audit(ROOT)
    seed = (ROOT / 'config.seed').read_text(encoding='utf-8')
    chosen, board = selected(seed), selected_board(seed)
    print('Router:', BOARDS[board]['title'])
    print('Optional features:', ', '.join(name for name in FEATURES if name in chosen) or 'none', flush=True)
    checkout_base()
    if needs_wed_patches(board, chosen):
        for name, target in WED_PATCHES.items():
            shutil.copyfile(ROOT / 'patches/wed' / name, SRC / target)
    install_feeds()
    copy_files()
    configure(seed, chosen)
    print('Sources and configuration are ready in', SRC.name)
