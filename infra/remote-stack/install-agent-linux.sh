#!/usr/bin/env bash
set -Eeuo pipefail

install_root="/opt/codeconvert/agent"
config_path="/etc/codeconvert/agent.yaml"
state_root="/var/lib/codeconvert-agent"
log_root="/var/log/codeconvert-agent"
new_unit="codeconvert-agent.service"
new_fragment="/etc/systemd/system/codeconvert-agent.service"
legacy_root="/home/d9lab/codeconvert-agent"
legacy_unit="codeconvert-vm-agent.service"
legacy_fragment="/etc/systemd/system/codeconvert-vm-agent.service"
legacy_module="vm_agent.serve"
legacy_python="/home/d9lab/codeconvert-agent/.venv/bin/python"
expected_python_version="3.12.10"
dedicated_python="/opt/codeconvert/python/cpython-3.12.10-linux-x86_64-gnu/bin/python3.12"
expected_agent_version="1.0.0"
expected_contract_hash="sha256:8090cfcc71697e552c93d4531fdce9dc17b92be41cb306fcbe081a4af3ec4aac"
port="9000"
dry_run="false"
purge_workspaces="true"
confirm_no_active_jobs="false"

bundle_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cleanup_plan=""
validated_plan=""
temporary=""
manifest=""
manifest_hash=""
release_version=""
release_root=""
current_link=""
legacy_present="false"
legacy_was_active="false"
legacy_stopped="false"
legacy_fragment_hash=""
new_install_mutated="false"
new_agent_healthy="false"
had_config="false"
had_new_unit="false"
had_current="false"
previous_target=""
new_unit_was_active="false"
new_unit_was_enabled="false"

fail() {
  printf '%s\n' "$*" >&2
  return 1
}

parse_arguments() {
  while (($#)); do
    case "$1" in
      --dry-run) dry_run="true" ;;
      --install-root) shift; install_root="${1:?missing --install-root value}" ;;
      --config) shift; config_path="${1:?missing --config value}" ;;
      --port) shift; port="${1:?missing --port value}" ;;
      --preserve-legacy-workspaces) purge_workspaces="false" ;;
      --confirm-no-active-jobs) confirm_no_active_jobs="true" ;;
      *) printf 'unknown argument: %s\n' "$1" >&2; return 2 ;;
    esac
    shift
  done
  cleanup_plan="$install_root/cleanup-plan.json"
  current_link="$install_root/current"
}

cleanup_temporary() {
  if [[ -n "${temporary:-}" && -d "$temporary" ]]; then
    rm -rf --one-file-system -- "$temporary"
  fi
}

preflight() {
  [[ "$(id -u)" == "0" ]] || fail "Linux Agent installation requires root"
  [[ "$confirm_no_active_jobs" == "true" ]] || fail \
    "pass --confirm-no-active-jobs after verifying that the Agent has no active run"
  [[ "$purge_workspaces" == "true" ]] || fail \
    "release 1.0.1 requires explicit cleanup of both legacy Agent workspace generations"
  [[ "$install_root" == "/opt/codeconvert/agent" ]] || fail \
    "release 1.0.1 requires install root /opt/codeconvert/agent"
  [[ "$config_path" == "/etc/codeconvert/agent.yaml" ]] || fail \
    "release 1.0.1 requires config path /etc/codeconvert/agent.yaml"
  [[ "$(uname -m)" == "x86_64" ]] || fail "unsupported architecture; expected x86_64"
  [[ "$(cat /proc/1/comm 2>/dev/null)" == "systemd" ]] || fail "PID 1 must be systemd"
  id d9lab >/dev/null 2>&1 || fail "required service user d9lab is missing"
  [[ -x "$dedicated_python" && ! -L "$dedicated_python" ]] || fail \
    "dedicated CPython 3.12.10 runtime is missing or unsafe"
  command -v systemctl >/dev/null 2>&1 || fail "systemctl is missing"
  command -v ss >/dev/null 2>&1 || fail "ss is missing"
  command -v sha256sum >/dev/null 2>&1 || fail "sha256sum is missing"
  "$dedicated_python" - "$expected_python_version" <<'PY' || \
    fail "dedicated Python must be CPython 3.12.10 x86_64"
import platform
import sys

expected = tuple(int(part) for part in sys.argv[1].split("."))
valid = (
    platform.python_implementation() == "CPython"
    and sys.version_info[:3] == expected
    and platform.machine().lower() in {"x86_64", "amd64"}
)
raise SystemExit(0 if valid else 1)
PY
  [[ "$port" =~ ^[0-9]+$ ]] && ((port >= 1 && port <= 65535)) || fail "invalid port"
  local space_probe available_kb
  space_probe="$install_root"
  while [[ ! -e "$space_probe" && "$space_probe" != "/" ]]; do
    space_probe="$(dirname -- "$space_probe")"
  done
  available_kb="$(df -Pk "$space_probe" | awk 'NR==2 {print $4}')"
  [[ "$available_kb" =~ ^[0-9]+$ ]] && ((available_kb >= 2097152)) || \
    fail "at least 2 GiB free space is required"
}

verify_release() {
  manifest="$bundle_root/release-manifest.json"
  [[ -f "$manifest" && ! -L "$manifest" ]] || fail "release-manifest.json is missing or unsafe"
  "$dedicated_python" "$bundle_root/installer/verify_release.py" "$bundle_root" >/dev/null
  readarray -t release_identity < <("$dedicated_python" - "$manifest" "$expected_contract_hash" <<'PY'
import json
import sys

value = json.load(open(sys.argv[1], encoding="utf-8"))
if value.get("contractSetHash") != sys.argv[2]:
    raise SystemExit("release contractSetHash does not match the approved contract set")
for key in ("releaseVersion", "manifestHash"):
    child = value.get(key)
    if not isinstance(child, str) or not child:
        raise SystemExit(f"release manifest is missing {key}")
    print(child)
PY
  )
  ((${#release_identity[@]} == 2)) || fail "release manifest identity is incomplete"
  release_version="${release_identity[0]}"
  manifest_hash="${release_identity[1]}"
  release_root="$install_root/releases/$release_version"
  if [[ -e "$release_root" ]]; then
    local receipt existing_hash existing_version
    receipt="$install_root/install-receipt.json"
    [[ -f "$receipt" && ! -L "$receipt" ]] || fail "existing release has no trusted receipt"
    readarray -t existing_identity < <("$dedicated_python" - "$receipt" <<'PY'
import json
import sys

value = json.load(open(sys.argv[1], encoding="utf-8"))
print(value.get("releaseVersion", ""))
print(value.get("manifestHash", ""))
PY
    )
    existing_version="${existing_identity[0]:-}"
    existing_hash="${existing_identity[1]:-}"
    [[ "$existing_version" == "$release_version" && "$existing_hash" == "$manifest_hash" ]] || \
      fail "same release version has a different manifest"
  fi
}

verify_staged_agent_imports() {
  local staged_release="$1" staged_config="$2"
  (
    cd -- "$staged_release"
    VM_AGENT_CONFIG="$staged_config" \
      "$staged_release/venv/bin/python" -c \
      'import evaluation_core.contract_manifest; import vm_agent.serve'
  )
}

prepare_release() {
  temporary="$(mktemp -d /var/tmp/codeconvert-agent-install.XXXXXXXX)"
  validated_plan="$temporary/validated-cleanup-plan.json"
  trap cleanup_temporary EXIT

  if [[ -f "$config_path" && ! -L "$config_path" ]]; then
    cp -a "$config_path" "$temporary/agent.yaml.previous"
    had_config="true"
  elif [[ -e "$config_path" || -L "$config_path" ]]; then
    fail "existing Agent config is not a regular file"
  fi
  if [[ -f "$new_fragment" && ! -L "$new_fragment" ]]; then
    cp -a "$new_fragment" "$temporary/codeconvert-agent.service.previous"
    had_new_unit="true"
  elif [[ -e "$new_fragment" || -L "$new_fragment" ]]; then
    fail "existing new Agent unit fragment is unsafe"
  fi
  if [[ -L "$current_link" ]]; then
    previous_target="$(readlink -f -- "$current_link")"
    had_current="true"
  elif [[ -e "$current_link" ]]; then
    fail "existing current path is not a symbolic link"
  fi
  if systemctl is-active --quiet "$new_unit"; then new_unit_was_active="true"; fi
  if systemctl is-enabled --quiet "$new_unit"; then new_unit_was_enabled="true"; fi

  "$dedicated_python" -m venv "$temporary/release/venv"
  cp -a "$bundle_root/payload/agent/." "$temporary/release/"
  cp -a "$bundle_root/payload/shared/." "$temporary/release/"
  mkdir -p "$temporary/release/contracts"
  cp -a "$bundle_root/contracts/." "$temporary/release/contracts/"
  local wheelhouse lock_file
  wheelhouse="$bundle_root/dependencies/wheelhouses/agent-linux-x64"
  lock_file="$bundle_root/dependencies/locks/requirements-agent.lock"
  "$temporary/release/venv/bin/python" -m pip install --no-index --find-links "$wheelhouse" \
    --requirement "$lock_file"

  cat >"$temporary/agent.yaml.staged" <<EOF
server:
  host: "0.0.0.0"
  port: $port
storage:
  workspaces_dir: "$state_root/workspaces"
capabilities:
  languages: [python, powershell, c, cpp, go, dotnet]
evidence:
  max_output_bytes: 1048576
  max_observed_files: 4096
  max_file_bytes: 16777216
  max_snapshot_bytes: 67108864
security:
  enable_token: false
  token: ""
EOF
  verify_staged_agent_imports \
    "$temporary/release" "$temporary/agent.yaml.staged"
  cp -a "$bundle_root/templates/codeconvert-agent.service" "$temporary/codeconvert-agent.service.staged"
  grep -Fxq "WorkingDirectory=/opt/codeconvert/agent/current" \
    "$temporary/codeconvert-agent.service.staged" || fail "new Agent unit has an unexpected working directory"
  grep -Fxq "ExecStart=/opt/codeconvert/agent/current/venv/bin/python -m vm_agent.serve" \
    "$temporary/codeconvert-agent.service.staged" || fail "new Agent unit has an unexpected launcher"
  grep -Fxq "Environment=HOME=$state_root" \
    "$temporary/codeconvert-agent.service.staged" || fail "new Agent unit has an unexpected HOME"
  grep -Fxq "Environment=XDG_CACHE_HOME=$state_root/cache" \
    "$temporary/codeconvert-agent.service.staged" || fail "new Agent unit has an unexpected cache home"
  grep -Fxq "Environment=GOCACHE=$state_root/cache/go-build" \
    "$temporary/codeconvert-agent.service.staged" || fail "new Agent unit has an unexpected Go cache"
  grep -Fxq "ProtectHome=true" \
    "$temporary/codeconvert-agent.service.staged" || fail "new Agent unit must protect /home"
  grep -Fxq "ReadWritePaths=$state_root $log_root" \
    "$temporary/codeconvert-agent.service.staged" || fail "new Agent unit has unexpected writable paths"
}

generate_cleanup_plan() {
  local planner policy
  planner="$bundle_root/installer/install_plan.py"
  policy="$bundle_root/installer/legacy-deployments.json"
  mkdir -p "$install_root"
  "$dedicated_python" "$planner" \
    --policy "$policy" \
    --role agent-linux \
    --output "$cleanup_plan" \
    --purge-agent-workspaces >/dev/null
}

verify_cleanup_plan() {
  local planner policy comparison_plan
  planner="$bundle_root/installer/install_plan.py"
  policy="$bundle_root/installer/legacy-deployments.json"
  "$dedicated_python" "$planner" \
    --policy "$policy" \
    --role agent-linux \
    --validate-plan "$cleanup_plan" >"$validated_plan"
  "$dedicated_python" - "$validated_plan" "$legacy_root" <<'PY'
import json
import os
import sys
from pathlib import Path

plan = json.load(open(sys.argv[1], encoding="utf-8"))
legacy_root = Path(sys.argv[2])
required_keys = {
    "schemaVersion", "role", "createdAt", "purgeAgentWorkspaces", "candidateRoots",
    "delete", "backup", "preserve", "unknown", "candidates",
}
if set(plan) != required_keys or plan["role"] != "agent-linux":
    raise SystemExit("cleanup plan role or shape is invalid")
if plan["purgeAgentWorkspaces"] is not True:
    raise SystemExit("cleanup plan must purge Agent workspaces")
for field in ("unknown", "backup", "preserve"):
    if plan[field] != []:
        raise SystemExit(f"cleanup plan {field} must be empty")
if legacy_root.exists():
    expected_root = str(legacy_root.resolve())
    if plan["candidateRoots"] != [expected_root] or len(plan["candidates"]) != 1:
        raise SystemExit("cleanup plan must contain exactly the known Linux legacy root")
    candidate = plan["candidates"][0]
    if candidate.get("verified") is not True:
        raise SystemExit("legacy candidate is not verified")
    if candidate.get("verificationSource") != "legacy-structure":
        raise SystemExit("legacy candidate did not use the structural signature")
    inventory = {str(child.resolve()) for child in legacy_root.iterdir()}
    if set(plan["delete"]) != inventory:
        raise SystemExit("cleanup plan delete set does not cover the exact direct-child inventory")
    for raw in plan["delete"]:
        target = Path(raw)
        if str(target.parent.resolve()) != expected_root:
            raise SystemExit("cleanup plan contains a non-direct-child target")
else:
    if plan["candidateRoots"] or plan["candidates"] or plan["delete"]:
        raise SystemExit("cleanup plan references a missing legacy root")
PY
  comparison_plan="$temporary/pre-stop-cleanup-plan.json"
  if [[ -f "$comparison_plan" ]]; then
    "$dedicated_python" - "$comparison_plan" "$validated_plan" <<'PY'
import json
import sys

before = json.load(open(sys.argv[1], encoding="utf-8"))
after = json.load(open(sys.argv[2], encoding="utf-8"))
for field in ("candidateRoots", "delete", "backup", "preserve", "unknown", "candidates"):
    if before[field] != after[field]:
        raise SystemExit(f"cleanup plan {field} changed between pre-stop and post-stop inventory")
PY
  else
    cp -a "$validated_plan" "$comparison_plan"
  fi
}

listener_pids() {
  ss -H -ltnp "sport = :$port" 2>/dev/null \
    | grep -oE 'pid=[0-9]+' \
    | cut -d= -f2 \
    | sort -u || true
}

verify_current_unit_identity() {
  local -a pids command_parts
  local receipt main_pid fragment process_cwd command_line cgroup listener_pid
  if [[ "$new_unit_was_active" != "true" ]]; then
    mapfile -t pids < <(listener_pids)
    ((${#pids[@]} == 0)) || fail "port $port is occupied by a non-target process"
    return 0
  fi
  [[ "$had_current" == "true" ]] || fail "active current Agent was not recorded during staging"
  [[ -L "$current_link" ]] || fail "active current Agent has no trusted current release link"
  [[ -f "$install_root/install-receipt.json" && ! -L "$install_root/install-receipt.json" ]] || \
    fail "active current Agent has no trusted install receipt"
  receipt="$install_root/install-receipt.json"
  "$dedicated_python" - "$receipt" "$previous_target" "$install_root" <<'PY' || \
    fail "active current Agent receipt or release target is invalid"
import json
import sys
from pathlib import Path

receipt, previous_target, install_root = sys.argv[1:]
value = json.load(open(receipt, encoding="utf-8"))
if (
    value.get("schemaVersion") != "1.0"
    or value.get("product") != "codeconvert-remote-stack"
    or value.get("role") != "agent-linux"
    or Path(value.get("installRoot", "")) != Path(install_root)
):
    raise SystemExit(1)
target = Path(previous_target)
if target.parent != Path(install_root) / "releases":
    raise SystemExit(1)
if value.get("releaseVersion") != target.name:
    raise SystemExit(1)
manifest_hash = value.get("manifestHash")
if not isinstance(manifest_hash, str) or not manifest_hash.startswith("sha256:") or len(manifest_hash) != 71:
    raise SystemExit(1)
PY
  [[ "$(readlink -f -- "$current_link")" == "$previous_target" ]] || \
    fail "active current Agent link changed during upgrade"
  [[ -f "$new_fragment" && ! -L "$new_fragment" ]] || \
    fail "active current Agent unit fragment is unsafe"
  grep -Fxq "WorkingDirectory=$current_link" "$new_fragment" || \
    fail "active current Agent unit has an unexpected working directory"
  grep -Fxq "ExecStart=$current_link/venv/bin/python -m vm_agent.serve" "$new_fragment" || \
    fail "active current Agent unit has an unexpected launcher"
  main_pid="$(systemctl show "$new_unit" --property=MainPID --value)"
  fragment="$(systemctl show "$new_unit" --property=FragmentPath --value)"
  [[ "$fragment" == "$new_fragment" ]] || fail "active current Agent fragment identity mismatch"
  mapfile -t pids < <(listener_pids)
  ((${#pids[@]} == 1)) || fail "active current Agent must be the unique port $port listener"
  listener_pid="${pids[0]}"
  [[ "$main_pid" =~ ^[1-9][0-9]*$ && "$listener_pid" == "$main_pid" ]] || \
    fail "active current Agent MainPID does not own port $port"
  process_cwd="$(readlink -f -- "/proc/$main_pid/cwd")"
  [[ "$process_cwd" == "$previous_target" ]] || fail "active current Agent cwd is outside its receipt release"
  mapfile -d '' -t command_parts <"/proc/$main_pid/cmdline"
  ((${#command_parts[@]} == 3)) || fail "active current Agent command line has an unexpected shape"
  command_line="${command_parts[0]} ${command_parts[1]} ${command_parts[2]}"
  [[ "$command_line" == "$current_link/venv/bin/python -m vm_agent.serve" ]] || \
    fail "active current Agent command line does not use the current release venv"
  cgroup="$(sed -n 's/^[^:]*:[^:]*://p' "/proc/$main_pid/cgroup" | head -n 1)"
  [[ "$cgroup" == "/system.slice/$new_unit" ]] || fail "active current Agent cgroup identity mismatch"
}

wait_for_port_release() {
  local attempt
  for attempt in {1..40}; do
    local -a pids
    mapfile -t pids < <(listener_pids)
    if ((${#pids[@]} == 0)); then return 0; fi
    sleep 0.5
  done
  fail "port $port was not released by the verified Agent unit"
}

legacy_identity_matches() {
  local fragment="$1" exec_start="$2" working_directory="$3" main_pid="$4"
  local listener_pid="$5" cgroup="$6" process_cwd="$7" command_line="$8"
  [[ "$fragment" == "$legacy_fragment" ]] || return 1
  [[ "$exec_start" == "$legacy_python -m $legacy_module" ]] || return 1
  [[ "$working_directory" == "$legacy_root" ]] || return 1
  [[ "$main_pid" =~ ^[1-9][0-9]*$ && "$listener_pid" == "$main_pid" ]] || return 1
  [[ "$cgroup" == "/system.slice/$legacy_unit" ]] || return 1
  [[ "$process_cwd" == "$legacy_root" ]] || return 1
  [[ "$command_line" == "$legacy_python -m $legacy_module" ]] || return 1
}

verify_legacy_unit_fragment() {
  [[ -f "$legacy_fragment" && ! -L "$legacy_fragment" ]] || return 1
  grep -Fxq "WorkingDirectory=$legacy_root" "$legacy_fragment" || return 1
  grep -Fxq "ExecStart=$legacy_python -m $legacy_module" "$legacy_fragment" || return 1
  local reported_fragment
  reported_fragment="$(systemctl show "$legacy_unit" --property=FragmentPath --value 2>/dev/null)"
  [[ "$reported_fragment" == "$legacy_fragment" ]] || return 1
}

verify_legacy_unit_identity() {
  local -a pids command_parts
  local main_pid fragment exec_start working_directory process_cwd command_line cgroup
  if [[ ! -e "$legacy_root" ]]; then
    legacy_present="false"
    [[ ! -e "$legacy_fragment" && ! -L "$legacy_fragment" ]] || \
      fail "legacy unit exists while the legacy root is absent"
    if [[ "$new_unit_was_active" == "true" ]]; then
      verify_current_unit_identity
      return 0
    fi
    mapfile -t pids < <(listener_pids)
    ((${#pids[@]} == 0)) || fail "port $port is occupied without the known legacy deployment"
    return 0
  fi
  legacy_present="true"
  verify_legacy_unit_fragment || fail "legacy systemd unit metadata does not match the approved identity"
  legacy_fragment_hash="$(sha256sum -- "$legacy_fragment" | awk '{print $1}')"
  if systemctl is-active --quiet "$legacy_unit"; then
    legacy_was_active="true"
    main_pid="$(systemctl show "$legacy_unit" --property=MainPID --value)"
    mapfile -t pids < <(listener_pids)
    ((${#pids[@]} == 1)) || fail "port $port must have exactly one listener"
    fragment="$(systemctl show "$legacy_unit" --property=FragmentPath --value)"
    exec_start="$(sed -n 's/^ExecStart=//p' "$legacy_fragment")"
    working_directory="$(systemctl show "$legacy_unit" --property=WorkingDirectory --value)"
    process_cwd="$(readlink -f -- "/proc/$main_pid/cwd")"
    mapfile -d '' -t command_parts <"/proc/$main_pid/cmdline"
    ((${#command_parts[@]} == 3)) || fail "legacy process command line has an unexpected shape"
    command_line="${command_parts[0]} ${command_parts[1]} ${command_parts[2]}"
    cgroup="$(sed -n 's/^[^:]*:[^:]*://p' "/proc/$main_pid/cgroup" | head -n 1)"
    legacy_identity_matches \
      "$fragment" "$exec_start" "$working_directory" "$main_pid" "${pids[0]}" \
      "$cgroup" "$process_cwd" "$command_line" || \
      fail "legacy unit, process, cgroup, cwd, command line, and port identity do not agree"
  else
    legacy_was_active="false"
    mapfile -t pids < <(listener_pids)
    ((${#pids[@]} == 0)) || fail "port $port is occupied by a non-target process"
  fi
}

stop_legacy_unit() {
  [[ "$legacy_present" == "true" ]] || return 0
  legacy_stopped="true"
  if [[ "$legacy_was_active" == "true" ]]; then
    systemctl stop "$legacy_unit"
  fi
  local attempt
  for attempt in {1..40}; do
    local -a pids
    mapfile -t pids < <(listener_pids)
    if ((${#pids[@]} == 0)); then
      return 0
    fi
    sleep 0.5
  done
  fail "port $port was not released by the exact legacy unit"
}

rollback_new_agent() {
  set +e
  systemctl stop "$new_unit" >/dev/null 2>&1
  local target
  target="$current_link"
  rm -f -- "$target"
  if [[ "$had_current" == "true" ]]; then ln -s "$previous_target" "$current_link"; fi
  if [[ "$had_config" == "true" ]]; then
    cp -a "$temporary/agent.yaml.previous" "$config_path"
  else
    target="$config_path"
    rm -f -- "$target"
  fi
  if [[ "$had_new_unit" == "true" ]]; then
    cp -a "$temporary/codeconvert-agent.service.previous" "$new_fragment"
  else
    target="$new_fragment"
    rm -f -- "$target"
  fi
  systemctl daemon-reload
  if [[ "$new_unit_was_enabled" == "true" ]]; then
    systemctl enable "$new_unit" >/dev/null 2>&1
  else
    systemctl disable "$new_unit" >/dev/null 2>&1
  fi
  if [[ "$new_unit_was_active" == "true" ]]; then systemctl start "$new_unit"; fi
  set -e
}

restore_legacy_unit() {
  [[ "$legacy_stopped" == "true" && "$legacy_was_active" == "true" ]] || return 0
  systemctl start "$legacy_unit" || return 1
  local attempt main_pid
  local -a pids
  for attempt in {1..40}; do
    if systemctl is-active --quiet "$legacy_unit"; then
      main_pid="$(systemctl show "$legacy_unit" --property=MainPID --value)"
      mapfile -t pids < <(listener_pids)
      if ((${#pids[@]} == 1 && pids[0] == main_pid)); then
        legacy_stopped="false"
        return 0
      fi
    fi
    sleep 0.5
  done
  return 1
}

handle_error() {
  local status=$?
  trap - ERR
  if [[ "$new_agent_healthy" != "true" ]]; then
    if [[ "$new_install_mutated" == "true" ]]; then rollback_new_agent || true; fi
    if ! restore_legacy_unit; then
      printf 'installation failed and the exact legacy unit could not be restored\n' >&2
    else
      printf 'installation failed before new Agent health; legacy deployment was left intact\n' >&2
    fi
  fi
  exit "$status"
}

start_new_agent() {
  verify_current_unit_identity
  new_install_mutated="true"
  if [[ "$new_unit_was_active" == "true" ]]; then
    systemctl stop "$new_unit"
    wait_for_port_release
  fi
  mkdir -p "$install_root/releases" "$state_root/workspaces" \
    "$state_root/cache/go-build" "$log_root" \
    "$(dirname -- "$config_path")"
  if [[ ! -e "$release_root" ]]; then
    mv "$temporary/release" "$release_root"
  fi
  install -m 0640 "$temporary/agent.yaml.staged" "$config_path"
  chown root:d9lab "$config_path"
  chown -R d9lab:d9lab "$state_root" "$log_root" "$release_root"
  systemctl stop "$new_unit" 2>/dev/null || true
  local target
  target="$current_link"
  rm -f -- "$target"
  ln -s "$release_root" "$current_link"
  install -m 0644 "$temporary/codeconvert-agent.service.staged" "$new_fragment"
  systemctl daemon-reload
  systemctl enable "$new_unit"
  systemctl start "$new_unit"
}

verify_health_payload() {
  "$dedicated_python" - \
    "http://127.0.0.1:$port/health" \
    "$expected_agent_version" \
    "$expected_contract_hash" <<'PY'
import json
import sys
import urllib.request

with urllib.request.urlopen(sys.argv[1], timeout=3) as response:
    value = json.load(response)
expected = {
    "status": "ok",
    "version": sys.argv[2],
    "contractSetHash": sys.argv[3],
    "os": "linux",
    "arch": "x64",
}
for key, expected_value in expected.items():
    if value.get(key) != expected_value:
        raise SystemExit(f"new Agent health {key} mismatch")
PY
}

wait_for_new_agent_listener() {
  local attempt main_pid
  local -a pids
  for attempt in {1..40}; do
    systemctl is-active --quiet "$new_unit" || \
      fail "new Agent unit exited before binding port $port"
    main_pid="$(systemctl show "$new_unit" --property=MainPID --value)"
    mapfile -t pids < <(listener_pids)
    if [[ "$main_pid" =~ ^[1-9][0-9]*$ ]] && \
       ((${#pids[@]} == 1 && pids[0] == main_pid)); then
      return 0
    fi
    ((${#pids[@]} == 0)) || \
      fail "port $port was claimed by a process other than the new Agent MainPID"
    sleep 0.5
  done
  fail "new Agent did not become the unique port $port listener before timeout"
}

verify_new_agent_health() {
  wait_for_new_agent_listener
  systemctl is-active --quiet "$new_unit" || fail "new Agent unit is not active"
  local main_pid process_cwd command_line cgroup
  local -a pids command_parts
  main_pid="$(systemctl show "$new_unit" --property=MainPID --value)"
  mapfile -t pids < <(listener_pids)
  ((${#pids[@]} == 1 && pids[0] == main_pid)) || fail \
    "new Agent MainPID is not the unique port $port listener"
  process_cwd="$(readlink -f -- "/proc/$main_pid/cwd")"
  [[ "$process_cwd" == "$release_root" ]] || fail "new Agent cwd is outside the staged release"
  mapfile -d '' -t command_parts <"/proc/$main_pid/cmdline"
  ((${#command_parts[@]} == 3)) || fail "new Agent process command line has an unexpected shape"
  command_line="${command_parts[0]} ${command_parts[1]} ${command_parts[2]}"
  [[ "$command_line" == "$current_link/venv/bin/python -m vm_agent.serve" ]] || \
    fail "new Agent command line does not use the current release venv"
  cgroup="$(sed -n 's/^[^:]*:[^:]*://p' "/proc/$main_pid/cgroup" | head -n 1)"
  [[ "$cgroup" == "/system.slice/$new_unit" ]] || fail "new Agent cgroup identity mismatch"
  grep -zFx "HOME=$state_root" "/proc/$main_pid/environ" >/dev/null || \
    fail "new Agent HOME is outside its writable state root"
  grep -zFx "XDG_CACHE_HOME=$state_root/cache" "/proc/$main_pid/environ" >/dev/null || \
    fail "new Agent cache home is outside its writable state root"
  grep -zFx "GOCACHE=$state_root/cache/go-build" "/proc/$main_pid/environ" >/dev/null || \
    fail "new Agent Go cache is outside its writable state root"
  verify_health_payload
  new_agent_healthy="true"
}

write_install_receipt() {
  "$dedicated_python" - "$install_root" "$release_version" "$manifest_hash" <<'PY'
import datetime
import json
import os
import sys
import tempfile

install_root, release_version, manifest_hash = sys.argv[1:]
value = {
    "schemaVersion": "1.0",
    "product": "codeconvert-remote-stack",
    "role": "agent-linux",
    "releaseVersion": release_version,
    "manifestHash": manifest_hash,
    "installRoot": install_root,
    "launchName": "codeconvert-agent.service",
    "installedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(),
}
content = json.dumps(value, indent=2) + "\n"
for name in ("install-receipt.json", ".codeconvert-deployment.json"):
    fd, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=install_root, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, os.path.join(install_root, name))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
PY
}

remove_planned_entry() {
  local root="$1" target="$2" resolved_root resolved_target parent
  [[ -d "$root" && ! -L "$root" ]] || return 1
  [[ -e "$target" && ! -L "$target" ]] || return 1
  resolved_root="$(realpath -e -- "$root")" || return 1
  resolved_target="$(realpath -e -- "$target")" || return 1
  parent="$(dirname -- "$resolved_target")"
  [[ "$resolved_target" != "$resolved_root" && "$parent" == "$resolved_root" ]] || return 1
  rm -rf --one-file-system -- "$target"
}

emit_cleanup_blocked() {
  local -a remaining=()
  if [[ -d "$legacy_root" && ! -L "$legacy_root" ]]; then
    while IFS= read -r -d '' child; do remaining+=("$child"); done \
      < <(find "$legacy_root" -mindepth 1 -maxdepth 1 -print0)
  elif [[ -e "$legacy_root" || -L "$legacy_root" ]]; then
    remaining+=("$legacy_root")
  fi
  if [[ -e "$legacy_fragment" || -L "$legacy_fragment" ]]; then
    remaining+=("$legacy_fragment")
  fi
  "$dedicated_python" - "$release_version" "${remaining[@]}" <<'PY'
import json
import sys

print(json.dumps({
    "status": "cleanup-blocked",
    "role": "agent-linux",
    "releaseVersion": sys.argv[1],
    "remainingPaths": sys.argv[2:],
}, ensure_ascii=False, sort_keys=True))
PY
}

cleanup_legacy_deployment() {
  [[ "$legacy_present" == "true" ]] || return 0
  local planner policy final_plan current_fragment_hash target
  planner="$bundle_root/installer/install_plan.py"
  policy="$bundle_root/installer/legacy-deployments.json"
  final_plan="$temporary/final-cleanup-plan.json"
  if ! "$dedicated_python" "$planner" \
    --policy "$policy" \
    --role agent-linux \
    --validate-plan "$cleanup_plan" >"$final_plan"; then
    emit_cleanup_blocked
    return 3
  fi
  if ! verify_legacy_unit_fragment; then
    emit_cleanup_blocked
    return 3
  fi
  current_fragment_hash="$(sha256sum -- "$legacy_fragment" | awk '{print $1}')"
  if [[ "$current_fragment_hash" != "$legacy_fragment_hash" ]]; then
    emit_cleanup_blocked
    return 3
  fi
  while IFS= read -r -d '' target; do
    if ! remove_planned_entry "$legacy_root" "$target"; then
      emit_cleanup_blocked
      return 3
    fi
  done < <("$dedicated_python" - "$final_plan" <<'PY'
import json
import os
import sys

for target in json.load(open(sys.argv[1], encoding="utf-8"))["delete"]:
    os.write(1, os.fsencode(target) + b"\0")
PY
  )
  if [[ "$(sha256sum -- "$legacy_fragment" | awk '{print $1}')" != "$legacy_fragment_hash" ]]; then
    emit_cleanup_blocked
    return 3
  fi
  if systemctl is-enabled --quiet "$legacy_unit"; then
    if ! systemctl disable "$legacy_unit"; then
      emit_cleanup_blocked
      return 3
    fi
  fi
  target="$legacy_fragment"
  if ! rm -f -- "$target"; then
    emit_cleanup_blocked
    return 3
  fi
  if ! systemctl daemon-reload; then
    emit_cleanup_blocked
    return 3
  fi
  if ! rmdir -- "$legacy_root"; then
    emit_cleanup_blocked
    return 3
  fi
}

verify_final_state() {
  [[ ! -e "$legacy_root" && ! -L "$legacy_root" ]] || fail "legacy root still exists"
  [[ ! -e "$legacy_fragment" && ! -L "$legacy_fragment" ]] || fail "legacy unit fragment still exists"
  [[ "$(systemctl show "$legacy_unit" --property=LoadState --value 2>/dev/null)" == "not-found" ]] || \
    fail "legacy unit remains loaded"
  systemctl is-enabled --quiet "$legacy_unit" 2>/dev/null && fail "legacy unit remains enabled"
  systemctl is-active --quiet "$new_unit" || fail "new Agent is not active after cleanup"
  local main_pid
  local -a pids
  main_pid="$(systemctl show "$new_unit" --property=MainPID --value)"
  mapfile -t pids < <(listener_pids)
  ((${#pids[@]} == 1 && pids[0] == main_pid)) || fail \
    "port $port is not exclusively owned by the new Agent after cleanup"
  verify_health_payload
}

main() {
  parse_arguments "$@"
  if [[ "$dry_run" == "true" ]]; then
    printf '{"role":"agent-linux","mode":"dry-run","installRoot":"%s","port":%s,"cleanupPlan":"%s","mutationsPlanned":false}\n' \
      "$install_root" "$port" "$cleanup_plan"
    return 0
  fi
  preflight
  trap handle_error ERR
  verify_release
  prepare_release
  generate_cleanup_plan
  verify_cleanup_plan
  verify_legacy_unit_identity
  stop_legacy_unit
  generate_cleanup_plan
  verify_cleanup_plan
  start_new_agent
  verify_new_agent_health
  write_install_receipt
  cleanup_legacy_deployment
  verify_final_state
  trap - ERR
  printf '{"role":"agent-linux","mode":"install","status":"installed","installRoot":"%s","releaseVersion":"%s","mutationsPlanned":true}\n' \
    "$install_root" "$release_version"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
