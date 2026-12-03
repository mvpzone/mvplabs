#!/bin/sh
# Model-check Q11: the main config must PASS (rc 0); each reach config must be VIOLATED (rc 12).
cd "$(dirname "$0")"
JAR="${TLA2TOOLS:-$HOME/.local/share/tla/tla2tools.jar}"
tlc() { java -XX:+UseParallelGC -cp "$JAR" tlc2.TLC -deadlock -nowarning -cleanup -metadir "${TMPDIR:-/tmp}/tlc-q11-$$" -config "$1" Q11Witness.tla > "${TMPDIR:-/tmp}/tlc-$1.out" 2>&1; echo $?; }
fail=0
for m in Q11Witness.cfg Q11Witness_strict.cfg; do rc=$(tlc $m); [ "$rc" = 0 ] && echo "PASS  $m" || { echo "FAIL  $m (rc $rc)"; fail=1; }; done
for c in Q11Witness_reach_*.cfg; do
  rc=$(tlc "$c"); [ "$rc" = 12 ] && echo "PASS  $c (reachable)" || { echo "FAIL  $c (rc $rc, expected 12)"; fail=1; }
done
exit $fail
