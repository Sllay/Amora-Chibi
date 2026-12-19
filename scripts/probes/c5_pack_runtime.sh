#!/usr/bin/env bash
# Build the existing C5 test payload offline from committed Git objects only.
set -euo pipefail
umask 077
if [[ $# != 2 ]]; then
  echo "usage: $0 <probe-commit> <new-output.tar.gz>" >&2
  exit 2
fi
root=$(git rev-parse --show-toplevel)
probe=$(git -C "$root" rev-parse --verify "$1^{commit}")
output=$2
[[ "$output" = /* ]] || output="$PWD/$output"
[[ ! -e "$output" ]] || { echo 'output already exists' >&2; exit 2; }
base=540c8b86e8daf01faae0259b373736c3611da2b3
candidate=313ea9d1b9e0f58685a0037190285f4dd18752d6
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
mkdir -p "$stage"/{base,candidate,probes,fixtures}
git -C "$root" archive "$base" core config | tar -x -C "$stage/base"
git -C "$root" archive "$candidate" core config | tar -x -C "$stage/candidate"
for file in c5_dm_live.py c5_dm_offline.py; do
  git -C "$root" show "$probe:scripts/probes/$file" > "$stage/probes/$file"
done
git -C "$root" show "$probe:tests/fixtures/c5_blind/corpus.json" > "$stage/fixtures/corpus.json"
printf 'base=%s\ncandidate=%s\nprobe=%s\n' "$base" "$candidate" "$probe" > "$stage/revisions.txt"
# Fixed archive metadata makes independent builds byte-identical.
(
  set -o noclobber
  LC_ALL=C tar --format=gnu --sort=name --mtime=@0 --owner=0 --group=0 \
    --numeric-owner --mode='u+rwX,go+rX,go-w' -C "$stage" -cf - \
    base candidate probes fixtures revisions.txt | gzip -n > "$output"
)
