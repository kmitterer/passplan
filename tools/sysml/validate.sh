#!/bin/sh
# Validate every *.sysml file under a directory with the OMG Pilot Implementation.
# The Pilot has no batch CLI, so we drive its interactive shell over stdin:
# all files are concatenated (sorted by path) into one input block, so
# cross-file references resolve in any order. Exit 1 if the Pilot
# reports errors, 2 if there are no .sysml files, 3 if the Pilot crashes.
set -eu

MODEL_DIR="${1:-/model}"
JAR=/opt/sysml/sysml.jar
LIB=/opt/sysml/sysml.library
JAVA_OPTS="${JAVA_OPTS:--Xmx1g}"

files="$(find "$MODEL_DIR" -type f -name '*.sysml' | LC_ALL=C sort)"
if [ -z "$files" ]; then
  echo "sysml-validate: no .sysml files under $MODEL_DIR" >&2
  exit 2
fi

input="$(mktemp)"; output="$(mktemp)"; offsets="$(mktemp)"
trap 'rm -f "$input" "$output" "$offsets"' EXIT

# Build the input block and record where each file starts (line numbers are
# relative to the block, which starts on line 1 after the opening '%').
line=1
{
  echo '%'
  for f in $files; do
    n="$(wc -l < "$f")"
    printf '%s %s\n' "$line" "${f#"$MODEL_DIR"/}" >> "$offsets"
    cat "$f"; echo
    line=$((line + n + 1))
  done
  echo '%'
  echo '%exit'
} > "$input"

echo "sysml-validate: $(echo "$files" | wc -l) file(s) under $MODEL_DIR"
# shellcheck disable=SC2086
java $JAVA_OPTS -cp "$JAR" org.omg.sysml.interactive.SysMLInteractive "$LIB" \
  < "$input" > "$output" 2>&1 || true

if [ "${SYSML_VALIDATE_VERBOSE:-0}" = "1" ]; then cat "$output"; fi

# The Pilot reports problems as (observed with 0.64.0):
#   [N> ]ERROR:<message> (1.sysml line : L column : C)
# where L is the line within the input block. Rewrite each one as
#   <file>:<line>:<col>: ERROR: <message>
# WARNING lines are assumed to use the same shape.
ISSUE_RE='^([0-9]+> )?(ERROR|WARNING):'

report() {
  grep -E "$ISSUE_RE" "$output" | awk -v offsets="$offsets" '
    BEGIN {
      while ((getline l < offsets) > 0) {
        n++; sp = index(l, " "); start[n] = substr(l, 1, sp - 1) + 0; name[n] = substr(l, sp + 1)
      }
    }
    {
      sub(/^[0-9]+> /, "")
      sev = substr($0, 1, index($0, ":") - 1); msg = substr($0, index($0, ":") + 1)
      loc = ""
      if (match(msg, / \([^()]*line : [0-9]+ column : [0-9]+\)$/)) {
        pos = substr(msg, RSTART, RLENGTH); msg = substr(msg, 1, RSTART - 1)
        match(pos, /line : [0-9]+/);   ln  = substr(pos, RSTART + 7, RLENGTH - 7) + 0
        match(pos, /column : [0-9]+/); col = substr(pos, RSTART + 9, RLENGTH - 9) + 0
        for (i = n; i >= 1; i--) if (ln >= start[i]) { loc = name[i] ":" (ln - start[i] + 1) ":" col ": "; break }
      }
      print loc sev ": " msg
    }'
}

if grep -Eq 'Exception|^\s+at [a-z]' "$output" && ! grep -Eq "$ISSUE_RE" "$output"; then
  echo "sysml-validate: the Pilot crashed; output follows" >&2
  cat "$output" >&2
  exit 3
fi

if grep -Eq '^([0-9]+> )?ERROR:' "$output"; then
  report
  echo "sysml-validate: FAILED"
  exit 1
fi

report
echo "sysml-validate: OK"
