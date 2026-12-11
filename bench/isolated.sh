#!/bin/bash
set -euo pipefail
base="$PWD"
mkdir -p image rootfs delta overlay-work artifacts
mount -o ro,noload,loop,nosuid,nodev system.ext4 image
mount -t overlay overlay -o "lowerdir=$base/image,upperdir=$base/delta,workdir=$base/overlay-work,nosuid,nodev" rootfs
r=$base/rootfs
test "$(cat "$r/VERSION")" = 19.7
test -f "$r/AGNOS"
mkdir -p "$r"/{data/scons_cache,tmp}
mkdir -p "$r"/{dev/shm,proc,sys/firmware/devicetree/base,home/comma,data/openpilot,data/check,data/results,var/tmp,run}
printf 'comma mici\0' > "$r/sys/firmware/devicetree/base/model"
mount -t proc proc -o ro,nosuid,nodev,noexec "$r/proc"
mount -t tmpfs -o mode=1777,nosuid,nodev tmpfs "$r/dev/shm"
for d in null zero urandom random; do
  touch "$r/dev/$d"
  mount --bind "/dev/$d" "$r/dev/$d"
done
ln -sfn /proc/self/fd "$r/dev/fd"
chmod 1777 "$r/tmp" "$r/var/tmp"
mkdir -p "$r/bench"
cp -R bench/. "$r/bench/"
chroot "$r" /usr/bin/env -i HOME=/root LANG=C.UTF-8 PATH=/usr/sbin:/usr/bin:/sbin:/bin /bin/bash -ec '
  cd /bench
  cat /VERSION
  /usr/bin/python3 --version
  git --version
  git lfs version
  sha256sum device.py test_device.py recovery/*.py
  /usr/bin/python3 -I -B recovery/test_recovery.py
  /usr/bin/python3 -I -B test_device.py
'
