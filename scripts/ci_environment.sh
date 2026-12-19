#!/bin/bash
# Free disk space on a disposable GitHub runner and install build dependencies.
set -euo pipefail
[ "${GITHUB_ACTIONS:-}" = true ] || { echo 'Only for GitHub Actions runners' >&2; exit 1; }
sudo rm -rf /usr/local/lib/android /usr/share/dotnet /opt/ghc /usr/local/.ghcup /usr/share/swift \
  /opt/hostedtoolcache/CodeQL /usr/local/share/powershell /usr/local/share/boost
sudo docker image prune --all --force > /dev/null
sudo apt-get update -qq
sudo apt-get install -y -qq build-essential clang llvm flex bison gawk gettext git \
  libelf-dev libncurses-dev libssl-dev python3 python3-setuptools rsync swig \
  unzip zlib1g-dev file wget curl xz-utils zstd
df -h .
available=$(df --output=avail -B1G . | tail -n 1 | tr -d ' ')
[ "$available" -ge 45 ] || { echo "Only ${available} GiB free; the build needs about 45" >&2; exit 1; }
