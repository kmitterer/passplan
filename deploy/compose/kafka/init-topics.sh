#!/usr/bin/env bash
# kafka-init: create the topics listed in topics.txt (generated from libs/contracts), then
# check that every topic has the listed partitions and configs. Idempotent: run it on every
# `up`. Fails (exit 1) on a mismatch; extra topics only produce a warning.
set -euo pipefail

BOOTSTRAP="${KAFKA_BOOTSTRAP_SERVERS:-kafka:9092}"
TOPICS_FILE="${TOPICS_FILE:-/topics/topics.txt}"
TOOLS=/opt/kafka/bin
log() { echo "kafka-init: $*"; }

log "waiting for ${BOOTSTRAP}"
for attempt in $(seq 1 60); do
  if existing=$("$TOOLS/kafka-topics.sh" --bootstrap-server "$BOOTSTRAP" --list 2>/dev/null); then
    break
  fi
  if [[ $attempt == 60 ]]; then log "Kafka not reachable"; exit 1; fi
  sleep 2
done

declare -A want_partitions want_configs
while read -r name partitions configs; do
  [[ -z "$name" || "$name" == \#* ]] && continue
  want_partitions[$name]=$partitions
  want_configs[$name]=$configs
  if grep -qxF "$name" <<<"$existing"; then
    continue
  fi
  log "creating $name ($partitions partitions, $configs)"
  config_args=()
  IFS=',' read -ra pairs <<<"$configs"
  for pair in "${pairs[@]}"; do config_args+=(--config "$pair"); done
  "$TOOLS/kafka-topics.sh" --bootstrap-server "$BOOTSTRAP" --create --if-not-exists \
    --topic "$name" --partitions "$partitions" --replication-factor 1 "${config_args[@]}"
done <"$TOPICS_FILE"

# Verify: one describe call for every topic.
describe=$("$TOOLS/kafka-topics.sh" --bootstrap-server "$BOOTSTRAP" --describe --exclude-internal)
declare -A have_partitions have_configs
while IFS= read -r line; do
  [[ "$line" == Topic:* ]] || continue
  name=$(sed -n 's/^Topic: \([^[:space:]]*\).*/\1/p' <<<"$line")
  have_partitions[$name]=$(sed -n 's/.*PartitionCount: \([0-9]*\).*/\1/p' <<<"$line")
  have_configs[$name]=$(sed -n 's/.*Configs: *\(.*\)$/\1/p' <<<"$line")
done <<<"$describe"

failures=0
for name in "${!want_partitions[@]}"; do
  if [[ -z "${have_partitions[$name]:-}" ]]; then
    log "MISMATCH $name: missing"; failures=$((failures + 1)); continue
  fi
  if [[ "${have_partitions[$name]}" != "${want_partitions[$name]}" ]]; then
    log "MISMATCH $name: ${have_partitions[$name]} partitions, want ${want_partitions[$name]}"
    failures=$((failures + 1))
  fi
  IFS=',' read -ra pairs <<<"${want_configs[$name]}"
  for pair in "${pairs[@]}"; do
    if [[ ",${have_configs[$name]}," != *",$pair,"* ]]; then
      log "MISMATCH $name: config $pair not set (has: ${have_configs[$name]})"
      failures=$((failures + 1))
    fi
  done
done
for name in "${!have_partitions[@]}"; do
  [[ -n "${want_partitions[$name]:-}" ]] || log "warning: topic $name is not in the contracts list"
done

if ((failures > 0)); then
  log "$failures mismatch(es) with ${TOPICS_FILE}"
  exit 1
fi
log "${#want_partitions[@]} topics match the contracts list"
