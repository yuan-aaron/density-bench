#!/bin/bash
# Run exactly one trusted replay on a private overlay. The host owns base, work,
# and work/runner. The prepared seed grants group 50700 access to writable data.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 022
die() { echo "isolate: $*" >&2; exit 1; }
[[ $EUID == 0 ]] || die 'host root required'
gid=50700
mem=/sys/fs/cgroup/memory
cpu=/sys/fs/cgroup/cpu
pids=/sys/fs/cgroup/pids
limit=${PIDS_LIMIT:-1024}

# These mounts exist only in the new namespace. A read-only bind does not
# change access flags on the original host mount.
readonly_bind() {
    mount -o bind,ro,nosuid,nodev "$1" "$2"
}
inside() {
    local base=$1 work=$2 uid=$3 stage=$4 project=$5
    shift 5
    [[ ! /proc/self/ns/mnt -ef /proc/1/ns/mnt ]] || die 'mount namespace is shared'
    [[ ! /proc/self/ns/net -ef /proc/1/ns/net ]] || die 'network namespace is shared'
    # A few fixtures listen on localhost. No physical interface or route is added.
    ip link set dev lo up
    local root=$stage/root d dev
    # Separate tmpfs superblocks avoid sharing the backing filesystem rename lock.
    if [[ -f $work/runner/tmpfs_upper ]]; then
        mount -t tmpfs -o size=4g,mode=0700,nosuid,nodev tmpfs "$stage"
    fi
    mkdir "$stage"/{root,upper,work}
    mount -t overlay overlay -o "nosuid,nodev,lowerdir=$base,upperdir=$stage/upper,workdir=$stage/work" "$root"
    # Do not follow links out of a guest filesystem while still privileged.
    for d in proc sys dev tmp root runner out usr usr/bin etc; do
        [[ ! -L $root/$d ]] || die "unsafe mount path /$d"
        if [[ ! -d $root/$d ]]; then mkdir "$root/$d"; fi
    done
    # Docker export does not populate the runtime-generated hosts file.
    [[ ! -L $root/etc/hosts ]] || die 'unsafe hosts file'
    if [[ ! -s $root/etc/hosts ]]; then
        getent ahostsv4 localhost | awk 'NR==1 {print $1, "localhost"}' > "$root/etc/hosts"
        getent hosts localhost | awk 'NR==1 && $1 ~ /:/ {print $1, "localhost ip6-localhost"}' >> "$root/etc/hosts"
        test -s "$root/etc/hosts"
    fi
    # Java uses getpwuid() for user.home, even when HOME is set. Only change
    # the private upper layer. The image and host account databases stay intact.
    [[ ! -L $root/etc/passwd && -f $root/etc/passwd ]] || die 'unsafe image passwd'
    if ! grep -qE "^[^:]*:[^:]*:$uid:" "$root/etc/passwd"; then
        printf 'native55_%s:x:%s:%s::/root:/bin/bash\n' "$uid" "$uid" "$gid" >> "$root/etc/passwd"
    fi
    grep -qE "^[^:]*:[^:]*:$uid:[^:]*:[^:]*:/root:" "$root/etc/passwd" || die 'image UID already has a different home'
    if [[ -f $root/etc/group && ! -L $root/etc/group ]] && ! grep -qE "^[^:]*:[^:]*:$gid:" "$root/etc/group"; then
        printf 'native55:x:%s:\n' "$gid" >> "$root/etc/group"
    fi
    [[ -d $root$project && ! -L $root$project ]] || die 'bad project directory'
    if [[ -L $root/testbed ]]; then
        [[ $(readlink "$root/testbed") == "$project" ]] || die 'conflicting /testbed link'
    else
        ln -sT "$project" "$root/testbed"
    fi
    chmod 1777 "$root/tmp"
    chown "$uid:$gid" "$root" "$root/root"
    chmod u+rwx "$root" "$root/root"
    mount -t proc -o nosuid,noexec,nodev,ro proc "$root/proc"
    mount -t sysfs -o nosuid,noexec,nodev,ro sysfs "$root/sys"
    # The runtime uses the kernel's v1 counters to determine available memory.
    mount -t tmpfs -o size=1m,nosuid,nodev,noexec tmpfs "$root/sys/fs/cgroup"
    for d in memory cpuset cpu,cpuacct pids; do
        [[ -d /sys/fs/cgroup/$d ]] || continue
        mkdir "$root/sys/fs/cgroup/$d"
        readonly_bind "/sys/fs/cgroup/$d" "$root/sys/fs/cgroup/$d"
    done
    mount -o remount,ro,nosuid,nodev,noexec "$root/sys/fs/cgroup"
    mount -t tmpfs -o size=1m,nosuid,noexec tmpfs "$root/dev"
    for dev in null zero full random urandom tty; do
        : > "$root/dev/$dev"
        mount --bind "/dev/$dev" "$root/dev/$dev"
    done
    ln -s /proc/self/fd "$root/dev/fd"
    ln -s /proc/self/fd/0 "$root/dev/stdin"
    ln -s /proc/self/fd/1 "$root/dev/stdout"
    ln -s /proc/self/fd/2 "$root/dev/stderr"
    mkdir "$root/dev/shm"
    mount -t tmpfs -o mode=1777,size=64m,nosuid,nodev tmpfs "$root/dev/shm"
    readonly_bind "$work/runner" "$root/runner"
    mount -o bind,nosuid,nodev,noexec "$work/out" "$root/out"

    # Populate a true tmpfs bind at each measured write path, as in the guest.
    /bin/bash "$work/runner/prepare_space.sh" "$root" native
    # Never execute a program from the guest tree with host privileges. Use
    # numeric IDs and avoid invoking guest NSS during chroot.
    exec setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all \
        /usr/bin/python3 -I -S -B - "$root" "$uid" "$gid" "$@" <<'DROP'
import os, sys
root, uid, gid, *cmd = sys.argv[1:]
uid, gid = int(uid), int(gid)
os.dup2(os.open('/dev/null', os.O_RDONLY), 0)
os.closerange(3, 1 << 20)
os.chroot(root)
os.chdir('/')
os.setgroups([])
os.setresgid(gid, gid, gid)
os.setresuid(uid, uid, uid)
os.chdir('/testbed')
os.execve(cmd[0], cmd, dict(HOME='/root', TMPDIR='/tmp', LANG='C.UTF-8',
          PATH='/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'))
DROP
}

if [[ ${1:-} == --inside ]]; then
    shift
    inside "$@"
fi
[[ $# -ge 5 && $4 == -- ]] || die 'BASE_ROOT WORK_DIR RUN_UID -- /bin/bash /runner/native_loop.sh'
base=$(realpath -e "$1")
work=$(realpath -e "$2")
uid=$3
shift 4
[[ $base =~ ^/[a-zA-Z0-9_./-]+$ && $work =~ ^/[a-zA-Z0-9_./-]+$ && $work != "$base"/* && $base != "$work"/* && $base != "$work" ]] || die 'require two separate simple paths'
[[ $limit =~ ^[1-9][0-9]{0,3}$ && $limit -le 2048 ]] || die 'PIDS_LIMIT must be 1..2048'
[[ $uid =~ ^[1-9][0-9]{3,8}$ && $uid -ge 10000 ]] || die 'invalid test UID'
[[ -d $base && -d $work/runner && ! -L $work/runner && -f $work/runner/workdir && ! -L $work/runner/workdir ]] || die 'invalid inputs'
[[ $(stat -c %u "$work") == 0 && $(stat -c %u "$work/runner") == 0 ]] || die 'work and runner must be root-owned'
project=$(cat "$work/runner/workdir")
[[ $project =~ ^/[a-zA-Z0-9_][a-zA-Z0-9_+.-]*$ ]] || die 'unexpected workdir'
[[ -f $mem/memory.limit_in_bytes && -f $cpu/cpu.cfs_quota_us && -f $pids/cgroup.procs ]] || die 'require cgroup v1 memory, CPU and pids controllers'
chmod 700 "$work"
chgrp "$gid" "$work/runner"
chmod 750 "$work/runner"
mkdir -m 700 "$work/out"
chown "$uid:$gid" "$work/out"
stage=$(mktemp -d "$work/.overlay.XXXXXXXX")
cg="native55-$BASHPID-${stage##*.}"
created=()
child=''
cleanup() {
    local rc=$?
    trap - EXIT INT TERM HUP
    if [[ -n $child ]]; then
        kill -KILL "$child" 2>/dev/null || :
        wait "$child" 2>/dev/null || :
    fi
    # A failed metric read must still allow the remaining teardown to run.
    for c in "${created[@]}"; do
        case $c in
            "$mem/$cg")
                cat "$c/memory.max_usage_in_bytes" >"$work/memory.peak" || rc=1
                cat "$c/memory.failcnt" >"$work/memory.failcnt" || rc=1 ;;
            "$pids/$cg")
                if [[ -r $c/pids.events ]]; then cat "$c/pids.events" >"$work/pids.events" || rc=1; fi ;;
        esac
        [[ -d $c ]] || continue
        for _ in {1..50}; do
            if rmdir "$c" 2>/dev/null; then break; fi
            sleep .1
        done
        if [[ -d $c ]]; then echo "isolate: busy $c" >&2; rc=1; fi
    done
    find "$stage" -xdev -depth -delete || rc=1
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
for c in "$mem/$cg" "$cpu/$cg" "$pids/$cg"; do
    mkdir "$c"
    created+=("$c")
done
echo 4294967296 > "$mem/$cg/memory.limit_in_bytes"
echo "$limit" > "$pids/$cg/pids.max"
echo 100000 > "$cpu/$cg/cpu.cfs_period_us"
echo 200000 > "$cpu/$cg/cpu.cfs_quota_us"
printf '%s\n' "$cg" >"$work/cpu-name"
(
    echo "$BASHPID" > "$mem/$cg/cgroup.procs"
    echo "$BASHPID" > "$cpu/$cg/cgroup.procs"
    echo "$BASHPID" > "$pids/$cg/cgroup.procs"
    exec unshare --mount --propagation private --pid --ipc --net --uts \
        --fork --kill-child=KILL /bin/bash "$0" --inside "$base" "$work" "$uid" "$stage" "$project" "$@"
) &
child=$!
rc=0
wait "$child" || rc=$?
child=''
exit "$rc"
