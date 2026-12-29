"""Generate the same command scripts for native, runc and CubeSandbox."""
from pathlib import Path
import re
import shlex
import shutil

HERE = Path(__file__).resolve().parent


def prepare(out, trace, env, meter=HERE / "meter"):
    directory = out / "payload"
    directory.mkdir(mode=0o755)
    for source in (meter, HERE / "prepare_space.sh", HERE / "audit.sh", HERE / "native_loop.sh"):
        target = directory / source.name
        shutil.copyfile(source, target)
        target.chmod(0o755)
    if trace["language"] == "ts":
        shutil.copyfile(HERE / "quota.cjs", directory / "quota.cjs")
    if any(re.search(r"(?<![\w.-])python3(?![\w.-])", step["action"]) for step in trace["steps"]):
        (directory / "needs-python3").touch()
    (directory / "workdir").write_text(trace["workdir"] + "\n")
    (directory / "tmpfs_upper").touch()
    prefix = 'export PATH="$REPLAY_PATH" HOME=/root\n'
    suffix = r"""
rc=$? stages="${PIPESTATUS[*]}"; printf "\n__REPLAY_PIPE__%s\n" "$stages" >&2; exit "$rc"
"""
    commands = {"probe": "printf 'clock-check' | grep absent"}
    commands.update({str(i): step["action"] for i, step in enumerate(trace["steps"], 1)})
    for name, action in commands.items():
        (directory / name).write_text(prefix + action + suffix)
    variables = shlex.join([k + "=" + v for k, v in sorted(env.items())])
    (directory / "entry").write_text(f"""#!/bin/sh
set -eu
cd /testbed
umask 022
case "$1" in
before|after) set -- /bin/bash -l /runner/audit.sh "$1";;
{'|'.join(commands)}) set -- /usr/bin/timeout -k 5 300 /runner/meter /runner/"$1";;
*) exit 125;;
esac
exec /usr/bin/env -i {variables} "$@"
""")
    for path in directory.iterdir():
        if path.name == "entry":
            path.chmod(0o755)
        elif not path.stat().st_mode & 0o111:
            path.chmod(0o644)
    return directory
