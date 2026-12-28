#!/bin/bash
set -eu
exec </runner/request
printf '__REPLAY_READY__\n'
while IFS= read -r i; do
    if [[ $i == quit ]]; then exit 0; fi
    r=0
    /runner/entry "$i" </dev/null 2>&1 || r=$?
    printf '\n__REPLAY_FINISHED__%d\n' "$r"
done
