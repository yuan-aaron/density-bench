#!/bin/bash
set -euo pipefail
export PATH="$REPLAY_PATH" HOME=/root
cd /testbed
k=$1
test "$(id -u)" = 53049 && test "$(id -g)" = 50700
project=$(cat /runner/workdir)
test "$(readlink -f /testbed)" = "$project"
if [[ $project == /mssql-jdbc ]];then
    target=target/classes
else
    target=main/webapp/WEB-INF/classes
fi
home=/root/.m2
case "$project" in
    /datree|/konstraint|/urql|/vuex-smart-module|/happy-dom|/httpexpect|/kong|/sucrase|/ts-to-zod) home=/root ;;
esac
for d in "$project" /tmp "$home"; do
    test "$(stat -f -c %T "$d")" = tmpfs
    test -w "$d"
    printf 'mount_%s=tmpfs\n' "$d"
done
printf 'identity=%s\n' "$(id)"
printf 'allowed=%s\n' "$(awk '/Cpus_allowed_list/{print $2}' /proc/self/status)"
printf 'allowed_mems=%s\n' "$(awk '/Mems_allowed_list/{print $2}' /proc/self/status)"
printf 'mem=%s\n' "$(awk '/MemTotal/{print $2}' /proc/meminfo)"
printf 'head=%s\n' "$(git rev-parse HEAD)"
printf 'kernel=%s\n' "$(uname -r)"
printf 'clock_sha256=%s\n' "$(sha256sum /runner/meter | cut -d' ' -f1)"
if [[ -f /runner/guest-only && -r /sys/fs/cgroup/memory.max ]];then
 printf 'guest_cgroup=v2\n'
 printf 'mem_limit=%s\n' "$(cat /sys/fs/cgroup/memory.max)"
 printf 'cpu_max=%s\n' "$(cat /sys/fs/cgroup/cpu.max)"
 printf 'oom_kill=%s\n' "$(awk '$1=="oom_kill"{print $2}' /sys/fs/cgroup/memory.events)"
elif [[ -f /runner/guest-only ]];then
 printf 'guest_cgroup=v1\n'
 # The guest mounts the v1 controllers at the instance's own subtree.
 ctl=/sys/fs/cgroup/cpu
 memctl=/sys/fs/cgroup/memory
 grep -qx "$$" "$ctl/cgroup.procs"
 grep -qx "$$" "$memctl/cgroup.procs"
 printf 'mem_limit=%s\n' "$(cat "$memctl/memory.limit_in_bytes")"
 printf 'cpu_max=%s %s\n' "$(cat "$ctl/cpu.cfs_quota_us")" "$(cat "$ctl/cpu.cfs_period_us")"
 printf 'oom_kill=%s\n' "$(awk '$1=="oom_kill"{print $2}' "$memctl/memory.oom_control")"
 test "$(cat "$memctl/memory.failcnt")" = 0
else
 cpu_group=$(awk -F: '$2 ~ /(^|,)cpu(,|$)/{print $3}' /proc/self/cgroup)
 test -n "$cpu_group"
 ctl=/sys/fs/cgroup/cpu,cpuacct"$cpu_group"
 printf 'cpu_max=%s %s\n' "$(cat "$ctl/cpu.cfs_quota_us")" "$(cat "$ctl/cpu.cfs_period_us")"
 cg=$(awk -F: '$2=="memory"{print $3}' /proc/self/cgroup)
 printf 'mem_limit=%s\n' "$(cat /sys/fs/cgroup/memory"$cg"/memory.limit_in_bytes)"
fi
if [[ $k == before ]];then
    printf 'workspace_sha256='
    find . -path ./.git -prune -o -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1
    printf 'git_status_sha256='
    git status --porcelain | sha256sum | cut -d' ' -f1
    if [[ $home == /root ]]; then
        if command -v python3 >/dev/null || [[ -e /runner/needs-python3 ]]; then
            python_version=$(python3 --version 2>&1)
            printf 'python=%s\n' "$python_version"
        else
            echo python=absent
        fi
        if [[ $project == /datree || $project == /konstraint || $project == /httpexpect || $project == /kong ]]; then
            test "$GOPROXY" = off && test "$GOTOOLCHAIN" = local || exit 18
            test "$GOFLAGS" = -p=2
            printf 'parallelism=%s\n' "$GOMAXPROCS"
            printf 'runtime='; go version
            deps=("$(go env GOMODCACHE)")
            tools=(go)
        else
            node_version=$(node -v)
            npm_version=$(npm -v)
            test -n "$node_version" && test -n "$npm_version" || exit 18
            test "$(npm config get offline)" = true
            printf 'parallelism='
            node -e 'const os=require("os"); if(os.cpus().length!==2) process.exit(1); console.log(os.availableParallelism())'
            package=.
            build_script=build
            test_script=test
            deps=()
            if [[ -d node_modules ]]; then deps+=(node_modules); fi
            if [[ $project == /vuex-smart-module ]]; then
                test_script=test:unit
                test -x node_modules/.bin/jest
            elif [[ $project == /happy-dom ]]; then
                package=packages/happy-dom
                build_script=compile
                if [[ -d $package/node_modules ]]; then deps+=("$package/node_modules"); fi
            fi
            [[ -x node_modules/.bin/tsc || -x $package/node_modules/.bin/tsc ]]
            tools=(node npm npx)
            if [[ $project == /sucrase ]]; then
                yarn_version=$(yarn --version)
                test -n "$yarn_version"
                test -x node_modules/.bin/mocha
                printf 'runtime=%s npm=%s yarn=%s\n' "$node_version" "$npm_version" "$yarn_version"
                deps+=(/opt/yarn-mirror /root/.cache/yarn/v6)
                tools+=(yarn)
                grep -q -- --offline "$(command -v yarn)"
            else
                if [[ $project == /ts-to-zod ]]; then
                    test -x node_modules/.bin/ts-node
                else
                    node -e 'const s=require(process.argv[1]).scripts; if (!s[process.argv[3]] || !s[process.argv[2]]) process.exit(1)' "./$package/package.json" "$build_script" "$test_script"
                fi
                printf 'runtime=%s npm=%s\n' "$node_version" "$npm_version"
            fi
        fi
        printf 'tools_sha256='
        for tool in "${tools[@]}"; do sha256sum "$(command -v "$tool")"; done | sha256sum | cut -d' ' -f1
        for dep in "${deps[@]}"; do test -d "$dep"; done
        printf 'deps_sha256='
        find "${deps[@]}" -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1
        exit 0
    fi
    printf 'jar_count=%s\n' "$(find /root/.m2/repository -name '*.jar' -type f | wc -l)"
    printf 'jar_sha256='
    find /root/.m2/repository -name '*.jar' -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1
    printf 'm2_sha256='
    find /root/.m2/repository -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1
    printf 'settings_sha256='; sha256sum /root/.m2/settings.xml | cut -d' ' -f1
    grep -q '<offline>true</offline>' /root/.m2/settings.xml
    # Maven can select a different JDK through mavenrc. Query the launcher itself.
    mvn_info=$(mvn -v 2>&1 | sed -E 's/\x1b\[[0-9;]*m//g')
    mjdk=$(sed -nE 's/^Java version: .*, runtime: (.*)$/\1/p; s/^Java home: (.*)$/\1/p' <<< "$mvn_info" | head -n1)
    test -x "$mjdk/bin/java" || { echo "Cannot resolve Maven Java runtime" >&2; exit 18; }
    awk '/^Apache Maven / {print "maven_version=" $3} /^Java version:/ {sub(/,$/,"",$3); print "maven_runtime=" $3}' <<< "$mvn_info"
    printf 'maven_java_home=%s\n' "$mjdk"
    python_bin=$(python3 -c 'import sys; print(sys.executable)')
    extra=()
    if [[ -f /etc/mavenrc ]]; then extra+=(/etc/mavenrc); fi
    printf 'core_sha256='
    sha256sum /bin/bash /etc/profile /etc/profile.d/*.sh /root/.bashrc /root/.profile \
        "$(command -v mvn)" "$JAVA_HOME"/{release,bin/java} "$mjdk"/{release,bin/java} \
        "$(command -v python3)" "$python_bin" "${extra[@]}" | sha256sum | cut -d' ' -f1
    printf 'java_release='; grep -E '^JAVA_(RUNTIME_)?VERSION=' "$JAVA_HOME/release" | sort | head -n1
    printf 'maven_jdk_release='; grep -E '^JAVA_(RUNTIME_)?VERSION=' "$mjdk/release" | sort | head -n1
    for variant in default maven;do
        if [[ $variant == default ]]; then bin=$JAVA_HOME/bin/java; else bin=$mjdk/bin/java;fi
        "$bin" -XX:+PrintFlagsFinal -version 2>&1 | awk -v mode="$variant" '$2 ~ /^(ActiveProcessorCount|InitialHeapSize|MaxHeapSize|ParallelGCThreads|ConcGCThreads|CICompilerCount|UseG1GC|UseLargePages|UseTransparentHugePages|UseContainerSupport)$/ {print mode "_" $2 "=" $4}'
    done
    printf 'python='; python3 --version
    printf 'shell=%s\n' "$BASH_VERSION"
    printf 'env_sha256='
    env | grep -v -E '^(_|PWD|OLDPWD|SHLVL|HOSTNAME)=' | LC_ALL=C sort | sha256sum | cut -d' ' -f1
    printf 'java_toolchain=%s|%s|%s|%s|%s\n' "$JAVA_HOME" "${MAVEN_HOME:-}" "$LANG" "$TZ" "$PATH"
    if [[ $project == /OpenRefine ]];then
        printf 'first_runtime_jars=%s\n' "$(find main/webapp/WEB-INF/lib -name '*.jar' -type f 2>/dev/null | wc -l || true)"
    fi
    printf 'first_artifacts=%s\n' "$(find "$target" -type f 2>/dev/null | wc -l || true)"
else
    printf 'patch_sha256='
    git diff --no-ext-diff --no-color --no-renames --full-index --binary HEAD -- | sha256sum | cut -d' ' -f1
    printf 'artifact_sha256='; sha256sum patch.txt | cut -d' ' -f1
    if [[ $home == /root ]]; then
        printf 'patch_base64='
        git diff --no-ext-diff --no-color --no-renames --full-index --binary HEAD -- | base64 -w0
        printf '\nartifact_base64='; base64 -w0 patch.txt; printf '\n'
        exit 0
    fi
    printf 'classes=%s\n' "$(find "$target" -type f -name '*.class' | wc -l)"
    if [[ $project == /OpenRefine ]]; then
        printf 'runtime_jars=%s\n' "$(find main/webapp/WEB-INF/lib -name '*.jar' -type f | wc -l)"
        printf 'libfs=%s\n' "$(stat -f -c %T main/webapp/WEB-INF/lib)"
    fi
    printf 'targetfs=%s\n' "$(stat -f -c %T "$target")"
fi
