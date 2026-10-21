#!/usr/bin/env bash
# Install or upgrade the managed macOS Agent from the same immutable remote-stack
# ZIP used by the Controller and the Windows/Linux Agents. Run as the d9lab GUI user.
set -Eeuo pipefail

bundle_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
install_root="$HOME/CodeConvertRemote/Stack/Agent"
state_root="$HOME/CodeConvertRemote/State/Agent"
plist_path="$HOME/Library/LaunchAgents/com.codeconvert.vm-agent.plist"
label="com.codeconvert.vm-agent"
python="${CODECONVERT_MACOS_PYTHON:-$HOME/.local/bin/python3.12}"
uv="${CODECONVERT_MACOS_UV:-$HOME/codeconvert-provision/uv-venv/bin/uv}"
expected_contract_hash="sha256:53a6cb1bb7be5377fb3fdcc19754ec7a48badb58e1d143c16885cafc0693fad7"
confirm_no_active_jobs=false
dry_run=false
upgrade=false
stage=""
activated=false
switched=false
previous_release=""

fail() { printf '%s\n' "$*" >&2; exit 1; }

for argument in "$@"; do
  case "$argument" in
    --dry-run) dry_run=true ;;
    --upgrade) upgrade=true ;;
    --confirm-no-active-jobs) confirm_no_active_jobs=true ;;
    *) fail "unknown argument: $argument" ;;
  esac
done

[[ "$(uname -s)" == "Darwin" && "$(uname -m)" == "x86_64" ]] || fail "macOS x64 is required"
[[ "$(id -un)" == "d9lab" ]] || fail "run as d9lab, without sudo"
[[ -x "$python" ]] || fail "CPython 3.12 runtime is missing: $python"
"$python" -c 'import platform,sys; assert sys.version_info[:3] == (3,12,10) and platform.machine() == "x86_64"' || fail "CPython 3.12.10 x64 is required"
[[ -x "$uv" && "$("$uv" --version)" == "uv 0.12.22 "* ]] || fail "pinned uv 0.12.22 provisioning tool is required"
[[ -f "$bundle_root/release-manifest.json" ]] || fail "release manifest is missing"
"$python" "$bundle_root/installer/verify_release.py" "$bundle_root" >/dev/null || fail "release integrity check failed"

identity_output="$("$python" - "$bundle_root/release-manifest.json" "$expected_contract_hash" <<'PY'
import json,sys
with open(sys.argv[1], encoding="utf-8") as stream:
    manifest = json.load(stream)
if manifest.get("contractSetHash") != sys.argv[2]:
    raise SystemExit("release contractSetHash is not the approved Mac contract set")
if "macos-x64" not in manifest.get("targetPlatforms", []):
    raise SystemExit("release has no macOS x64 target")
for field in ("releaseVersion", "manifestHash"):
    print(manifest[field])
PY
)"
release_version="$(printf '%s\n' "$identity_output" | sed -n '1p')"
manifest_hash="$(printf '%s\n' "$identity_output" | sed -n '2p')"
[[ -n "$release_version" && -n "$manifest_hash" ]] || fail "release identity is incomplete"
release_root="$install_root/releases/$release_version"
[[ ! -e "$release_root" && ! -L "$release_root" ]] || fail "release already exists; refusing to replace it"
launchctl print "gui/$(id -u)" >/dev/null 2>&1 || fail "d9lab GUI launchd domain is unavailable"
if [[ "$upgrade" == true ]]; then
  [[ -L "$install_root/current" && -f "$plist_path" && -f "$install_root/install-receipt.json" ]] || fail "trusted current Agent installation is missing"
  previous_release="$(readlink "$install_root/current")"
  case "$previous_release" in "$install_root"/releases/*) ;; *) fail "current link escapes the managed release root" ;; esac
  [[ -d "$previous_release" && "$(dirname "$previous_release")" == "$install_root/releases" ]] || fail "current release is unsafe"
  previous_contract_hash="$("$python" - "$install_root/install-receipt.json" "$plist_path" "$label" "$install_root" "$previous_release" <<'PY'
import hashlib, json, plistlib, sys
from pathlib import Path
receipt = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
plist = plistlib.loads(Path(sys.argv[2]).read_bytes())
label, install_root, previous = sys.argv[3:]
assert receipt.get("role") == "agent-macos" and receipt.get("releaseVersion") == Path(previous).name
contracts = Path(previous) / "contracts" / "evaluation"
schemas = sorted(contracts.rglob("*.schema.json"), key=lambda path: path.relative_to(contracts).as_posix())
assert schemas, "installed contract set is missing"
digest = hashlib.sha256()
for path in schemas:
    assert path.is_file() and not path.is_symlink(), "installed contract file is unsafe"
    digest.update(path.relative_to(contracts).as_posix().encode("utf-8"))
    digest.update(b"\0")
    digest.update(path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n").encode("utf-8"))
    digest.update(b"\0")
contract_hash = "sha256:" + digest.hexdigest()
assert receipt.get("contractSetHash") == contract_hash, "installed receipt and contract set differ"
assert plist.get("Label") == label
assert plist.get("ProgramArguments") == [f"{install_root}/current/venv/bin/python", "-m", "vm_agent.serve"]
assert plist.get("WorkingDirectory") == f"{install_root}/current"
print(contract_hash)
PY
  )" || fail "current Agent receipt or contract identity is invalid"
  launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1 || fail "managed LaunchAgent is unavailable"
  health="$(/usr/bin/curl -fsS --max-time 3 http://127.0.0.1:9000/health)" || fail "current Agent health is unavailable"
  printf '%s' "$health" | "$python" -c 'import json,sys; v=json.load(sys.stdin); assert v["os"]=="macos" and v["contractSetHash"]==sys.argv[1]' "$previous_contract_hash" || fail "current Agent identity is invalid"
else
  [[ ! -e "$install_root/current" && ! -L "$install_root/current" ]] || fail "current Agent already exists; pass --upgrade"
  [[ ! -e "$plist_path" && ! -L "$plist_path" ]] || fail "LaunchAgent already exists; refusing to take over its service"
  if /usr/sbin/lsof -nP -iTCP:9000 -sTCP:LISTEN 2>/dev/null | /usr/bin/grep -q .; then
    fail "port 9000 already has a listener"
  fi
fi

if [[ "$dry_run" == true ]]; then
  printf '{"role":"agent-macos","mode":"dry-run","status":"ready","releaseVersion":"%s","contractSetHash":"%s","upgrade":%s,"mutationsPlanned":false}\n' "$release_version" "$expected_contract_hash" "$upgrade"
  exit 0
fi
[[ "$confirm_no_active_jobs" == true ]] || fail "pass --confirm-no-active-jobs after checking Controller and Agent state"

cleanup() {
  if [[ -n "$stage" && -d "$stage" ]]; then
    case "$stage" in "$install_root"/.stage.*) rm -rf -- "$stage" ;; esac
  fi
  if [[ "$activated" != true && "$switched" == true ]]; then
    launchctl bootout "gui/$(id -u)/$label" >/dev/null 2>&1 || true
    [[ ! -L "$install_root/current" ]] || rm -f -- "$install_root/current"
    if [[ "$upgrade" == true ]]; then
      ln -s -- "$previous_release" "$install_root/current"
      launchctl bootstrap "gui/$(id -u)" "$plist_path" >/dev/null 2>&1 || true
    else
      [[ ! -f "$plist_path" ]] || rm -f -- "$plist_path"
    fi
  fi
}
trap cleanup EXIT

mkdir -p -- "$install_root/releases" "$state_root/workspaces" "$HOME/Library/LaunchAgents"
stage="$(mktemp -d "$install_root/.stage.XXXXXXXX")"
cp -R "$bundle_root/payload/agent/." "$stage/"
cp -R "$bundle_root/payload/shared/." "$stage/"
mkdir -p "$stage/contracts"
cp -R "$bundle_root/contracts/." "$stage/contracts/"
"$uv" venv --python "$python" "$stage/venv" >/dev/null
"$uv" pip install --python "$stage/venv/bin/python" --no-index --find-links "$bundle_root/dependencies/wheelhouses/agent-macos-x64" --requirement "$bundle_root/dependencies/locks/requirements-agent.lock" >/dev/null
PYTHONPATH="$stage" "$stage/venv/bin/python" -c 'import evaluation_core.contract_manifest; import vm_agent.serve' || fail "Agent import check failed"

if [[ "$upgrade" != true ]]; then
cat > "$install_root/agent.yaml" <<YAML
server:
  host: "0.0.0.0"
  port: 9000
storage:
  workspaces_dir: "$state_root/workspaces"
capabilities:
  languages: [python, powershell, c, cpp, go, dotnet, ruby]
evidence:
  max_output_bytes: 1048576
  max_observed_files: 4096
  max_file_bytes: 16777216
  max_snapshot_bytes: 67108864
YAML
fi

mv -- "$stage" "$release_root"
stage=""
if [[ "$upgrade" == true ]]; then
  launchctl bootout "gui/$(id -u)/$label" || fail "could not stop the managed LaunchAgent"
  for _ in $(seq 1 30); do
    if ! /usr/sbin/lsof -nP -iTCP:9000 -sTCP:LISTEN 2>/dev/null | /usr/bin/grep -q .; then break; fi
    sleep 1
  done
  if /usr/sbin/lsof -nP -iTCP:9000 -sTCP:LISTEN 2>/dev/null | /usr/bin/grep -q .; then
    launchctl bootstrap "gui/$(id -u)" "$plist_path" >/dev/null 2>&1 || true
    fail "port 9000 remained occupied after managed Agent stop"
  fi
  switched=true
  rm -f -- "$install_root/current"
fi
ln -s -- "$release_root" "$install_root/current"
switched=true
if [[ "$upgrade" != true ]]; then
cat > "$plist_path" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key><array>
    <string>$install_root/current/venv/bin/python</string>
    <string>-m</string><string>vm_agent.serve</string>
  </array>
  <key>WorkingDirectory</key><string>$install_root/current</string>
  <key>EnvironmentVariables</key><dict>
    <key>PYTHONPATH</key><string>$install_root/current</string>
    <key>VM_AGENT_CONFIG</key><string>$install_root/agent.yaml</string>
    <key>PATH</key><string>$install_root/current/venv/bin:$HOME/.dotnet/tools:$HOME/.dotnet:/usr/local/go/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$state_root/agent.stdout.log</string>
  <key>StandardErrorPath</key><string>$state_root/agent.stderr.log</string>
</dict></plist>
PLIST
fi
chmod 600 "$plist_path" "$install_root/agent.yaml"
/usr/bin/plutil -lint "$plist_path" >/dev/null || fail "LaunchAgent plist is invalid"
launchctl bootstrap "gui/$(id -u)" "$plist_path" || fail "LaunchAgent bootstrap failed"

healthy=false
for _ in $(seq 1 30); do
  if health="$(/usr/bin/curl -fsS --max-time 2 http://127.0.0.1:9000/health 2>/dev/null)"; then
    if printf '%s' "$health" | "$python" -c 'import json,sys; v=json.load(sys.stdin); assert v["status"]=="ok" and v["os"]=="macos" and v["arch"]=="x64" and v["contractSetHash"]==sys.argv[1] and "python" in v["languages"]' "$expected_contract_hash"; then
      healthy=true
      break
    fi
  fi
  sleep 1
done
[[ "$healthy" == true ]] || fail "Agent health did not reach the expected Mac identity"

if [[ "$upgrade" == true ]]; then
  receipt_backup="$install_root/install-receipt.json.before-$release_version"
  [[ ! -e "$receipt_backup" ]] || fail "previous receipt backup already exists"
  cp -p -- "$install_root/install-receipt.json" "$receipt_backup"
fi
"$python" - "$install_root/install-receipt.json" "$release_version" "$manifest_hash" "$expected_contract_hash" <<'PY'
import json,sys
from pathlib import Path
path = Path(sys.argv[1])
path.write_text(json.dumps({"schemaVersion":"1.0","role":"agent-macos","releaseVersion":sys.argv[2],"manifestHash":sys.argv[3],"contractSetHash":sys.argv[4]}, sort_keys=True)+"\n", encoding="utf-8")
PY
activated=true
printf '{"role":"agent-macos","mode":"install","status":"installed","releaseVersion":"%s","contractSetHash":"%s"}\n' "$release_version" "$expected_contract_hash"
