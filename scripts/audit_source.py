#!/usr/bin/env python3
"""Refuse to build from, or publish, sources that contain private state."""
import re
import subprocess
from pathlib import Path

SECRETS = {
    'private key': re.compile(rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'),
    'account token': re.compile(rb'gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|tskey-(?:auth|api)-[A-Za-z0-9_-]{20,}'),
    'proxy subscription': re.compile(rb'(?:vmess|vless|trojan|ss)://[A-Za-z0-9+/=_-]{24,}'),
    'SSH key': re.compile(rb'(?:ssh-ed25519|ssh-rsa) AAAA[A-Za-z0-9+/=]{24,}'),
}
# Authors credited in the theme's sources, and addresses that belong to nobody.
PUBLIC_MAIL = (
    'david@nut-bolt.nl', 'jerrykuku@gmail.com', 'jerrykuku@qq.com', 'jo@mein.io', 'jow@openwrt.org',
    'lutty@wcan.in', 'palatis@gmail.com', 'steven@midlink.org', 'git@github.com', 'user@example.com',
)
PERSONAL = {
    'personal path': re.compile(rb'(?i)(?:[A-Z]:\\Users\\|/U[s]ers/|/ho[m]e/(?!runner/))[^/\\\s]+[/\\]'),
    'device MAC address': re.compile(rb'(?i)(?<![0-9a-f:])(?!00:00:00:00:00:00)(?:[0-9a-f]{2}:){5}[0-9a-f]{2}(?![0-9a-f:])'),
    'mail address': re.compile(
        rb'(?i)(?<![a-z0-9._%+-])(?!(?:' + '|'.join(map(re.escape, PUBLIC_MAIL)).encode() + rb')(?![a-z0-9-]|\.[a-z0-9]))'
        rb'[a-z0-9._%+-]+@(?:[a-z0-9-]+\.)+(?!(?:png|jpe?g|webp|svg|gif)\b)[a-z]{2,}'),
    'subscription link': re.compile(
        rb'(?i)https?://[^\s"\'<>]+(?:[?&;](?:token|key|uuid|password|secret)=[a-z0-9%_-]{12,}'
        rb'|/(?:subscribe|sub|link|s)/[a-z0-9_-]{16,})'),
}
FORBIDDEN_NAMES = {'authorized_keys', 'shadow', 'passwd', 'identity.secret', 'tailscaled.state', 'AdGuardHome.yaml'}


def find(data, *groups):
    return [label for group in groups for label, pattern in group.items() if pattern.search(data)]


def audit(root):
    listed = subprocess.run(['git', 'ls-files', '-co', '--exclude-standard', '-z'], cwd=root,
                            check=True, capture_output=True, text=True).stdout
    names = [name for name in listed.split('\0') if name and (root / name).exists()]
    for name in names:
        path = root / name
        if path.is_symlink() or path.name in FORBIDDEN_NAMES:
            raise SystemExit(f'Private state or symlink in the sources: {name}')
        found = find(path.read_bytes(), SECRETS, PERSONAL)
        if found:
            raise SystemExit(f'{", ".join(found)} in {name}; matching text withheld')
    return len(names)


if __name__ == '__main__':
    print(audit(Path(__file__).resolve().parents[1]), 'source files contain no private state')
