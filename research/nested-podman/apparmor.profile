# SPDX-License-Identifier: Apache-2.0
# Based on Moby v28.1.1 profiles/apparmor/template.go (Apache-2.0):
# https://github.com/moby/moby/blob/v28.1.1/profiles/apparmor/template.go
# Prerequisite probe ONLY. Not sufficient or approved for running Podman.
#include <tunables/global>
profile jeap-nested-probe flags=(attach_disconnected,mediate_deleted) {
  #include <abstractions/base>
  network,
  capability,
  file,
  signal (receive) peer=unconfined,
  signal (receive) peer=runc,
  signal (receive) peer=crun,
  signal (send,receive) peer=jeap-nested-probe,
  ptrace (trace,read,tracedby,readby) peer=jeap-nested-probe,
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
  # All other mounts remain denied by default.
  mount fstype=tmpfs options=(rw,nosuid,nodev) -> /tmp/jeap-nested-probe/,
  umount /tmp/jeap-nested-probe/,
}
