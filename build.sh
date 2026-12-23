#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
[ "$(id -u)" -eq 0 ] || { echo "Execute como root: sudo ./build.sh"; exit 1; }
apt-get update
apt-get install -y live-build debootstrap debian-archive-keyring squashfs-tools xorriso mtools dosfstools \
  grub-pc-bin grub-efi-amd64-bin isolinux syslinux-common syslinux-utils
lb clean || true
lb config
lb build 2>&1 | tee build.log
echo "ISO gerada:"; ls -lh ./*.iso
