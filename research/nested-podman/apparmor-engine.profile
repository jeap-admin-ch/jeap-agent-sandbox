# SPDX-License-Identifier: Apache-2.0
# Based on Moby v28.1.1 profiles/apparmor/template.go (Apache-2.0):
# https://github.com/moby/moby/blob/v28.1.1/profiles/apparmor/template.go
# Engine experiment ONLY. Not approved for regular sandbox sessions.
#include <tunables/global>
profile jeap-nested-engine-probe flags=(attach_disconnected,mediate_deleted) {
  #include <abstractions/base>
  network,
  capability,
  file,
  signal (receive) peer=unconfined,
  signal (receive) peer=runc,
  signal (receive) peer=crun,
  signal (send,receive) peer=jeap-nested-engine-probe,
  ptrace (trace,read,tracedby,readby) peer=jeap-nested-engine-probe,
  deny @{PROC}/* w,
  deny @{PROC}/{[^1-9],[^1-9][^0-9],[^1-9s][^0-9y][^0-9s],[^1-9][^0-9][^0-9][^0-9/]*}/** w,
  deny @{PROC}/sys/[^k]** w,
  deny @{PROC}/sys/kernel/{?,??,[^s][^h][^m]**} w,
  deny @{PROC}/sysrq-trigger rwklx,
  deny @{PROC}/kcore rwklx,
  deny /sys/[^f]*/** wklx,
  deny /sys/f[^s]*/** wklx,
  deny /sys/fs/[^c]*/** wklx,
  deny /sys/fs/c[^g]*/** wklx,
  deny /sys/fs/cg[^r]*/** wklx,
  deny /sys/firmware/** rwklx,
  deny /sys/devices/virtual/powercap/** rwklx,
  deny /sys/kernel/security/** rwklx,
  # Mounts are confined to the disposable engine's storage tree.
  mount -> /tmp/jeap-nested-engine/**,
  umount /tmp/jeap-nested-engine/**,
  mount options=(rw, private) -> /,
  mount options=(rw, rprivate) -> /,
  mount options=(rw, slave) -> /,
  mount options=(rw, rslave) -> /,
  # Propagation changes affect only the engine's own mount namespace.
  mount options=(rw, private) -> /**,
  mount options=(rw, rprivate) -> /**,
  mount options=(rw, slave) -> /**,
  mount options=(rw, rslave) -> /**,
  # Image extraction pivots into its layer, then detaches the former root.
  mount options=(rw, rprivate) -> /.pivot_root[0-9]*/,
  umount /.pivot_root[0-9]*/,
  # crun detaches its old root after pivot_root(".", ".").
  umount /,
  # crun re-executes a bind-mounted copy of its own executable.
  mount options=(rw, bind) /usr/bin/crun -> /tmp/crun.*,
  mount options=(ro, remount, bind) -> /tmp/crun.*,
  umount /tmp/crun.*,
  pivot_root oldroot=/tmp/jeap-nested-engine/** -> /tmp/jeap-nested-engine/**,
  # slirp4netns builds its own restricted root in a separate mount namespace.
  # Exact paths/options follow slirp4netns sandbox.c; do not disable its sandbox.
  mount fstype=tmpfs options=(rw,nosuid,nodev,noexec) -> /tmp/,
  mount options=(rw,rbind,nosuid,nodev,noexec,rslave) /etc/ -> /tmp/etc/,
  mount options=(rw,rbind,nosuid,nodev,noexec,rslave) /run/ -> /tmp/run/,
  mount options=(ro,remount,bind,nosuid,nodev,noexec) -> /tmp/etc/,
  mount options=(ro,remount,bind,nosuid,nodev,noexec) -> /tmp/run/,
  pivot_root oldroot=/tmp/old/ -> /tmp/,
  umount /old/,
  mount fstype=tmpfs options=(ro,remount) -> /,
  # All other mounts remain denied by default.
  mount fstype=tmpfs options=(rw,nosuid,nodev) -> /tmp/jeap-nested-probe/,
  umount /tmp/jeap-nested-probe/,
}
