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
mount --bind source "$r/data/openpilot"
mount --bind artifacts "$r/data/results"
cp inside.sh "$r/data/check/"
if test -d installer; then cp -R installer "$r/data/check/"; fi
chown -R 1000:1000 "$r/home/comma" "$r/data"
unshare -n bash -c 'ip link set lo up; exec "$@"' _ chroot --userspec=1000:1000 "$r" /usr/bin/env -i HOME=/home/comma USER=comma LOGNAME=comma LANG=C.UTF-8 CI=1 PATH=/usr/local/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin VIRTUAL_ENV=/usr/local/venv /bin/bash /data/check/inside.sh "$1"
