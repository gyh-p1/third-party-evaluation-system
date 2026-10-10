#!/usr/bin/env bash
set -euo pipefail

install_root="/opt/codeconvert/agent"
config_path="/etc/codeconvert/agent.yaml"
state_root="/var/lib/codeconvert-agent"
log_root="/var/log/codeconvert-agent"
dry_run="false"
purge_data="false"
while (($#)); do
  case "$1" in
    --dry-run) dry_run="true" ;;
    --purge-data) purge_data="true" ;;
    --install-root) shift; install_root="${1:?missing --install-root value}" ;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 2 ;;
  esac
  shift
done
cleanup_plan="$install_root/cleanup-plan.json"
if [[ "$dry_run" == "true" ]]; then
  printf '{"role":"agent-linux","mode":"dry-run","operation":"uninstall","installRoot":"%s","cleanupPlan":"%s","mutationsPlanned":false}\n' "$install_root" "$cleanup_plan"
  exit 0
fi
[[ "$(id -u)" == "0" ]] || { printf 'Linux Agent uninstall requires root\n' >&2; exit 1; }
receipt="$install_root/install-receipt.json"
[[ -f "$receipt" ]] || { printf 'trusted install receipt is missing\n' >&2; exit 1; }
python3 -c 'import json,os,sys; v=json.load(open(sys.argv[1],encoding="utf-8")); assert v.get("schemaVersion")=="1.0" and v.get("product")=="codeconvert-remote-stack" and v.get("role")=="agent-linux" and os.path.realpath(v.get("installRoot",""))==os.path.realpath(sys.argv[2]) and v.get("launchName")=="codeconvert-agent.service"' "$receipt" "$install_root"
python3 -c 'import json,os,sys; root=os.path.realpath(sys.argv[1]); purge=sys.argv[5]=="true"; delete=[root+"/current",root+"/releases","/etc/systemd/system/codeconvert-agent.service"]; delete += [sys.argv[2],sys.argv[3],sys.argv[4]] if purge else []; v={"schemaVersion":"1.0","role":"agent-linux","installRoot":root,"purgeData":purge,"delete":delete,"preserve":[root+"/install-receipt.json",root+"/.codeconvert-deployment.json",root+"/cleanup-plan.json"]}; open(root+"/cleanup-plan.json","w",encoding="utf-8").write(json.dumps(v,indent=2)+"\n")' "$install_root" "$config_path" "$state_root" "$log_root" "$purge_data"
systemctl disable --now codeconvert-agent.service || true
while IFS= read -r target; do
  [[ -n "$target" ]] || continue
  case "$target" in
    "$install_root/current"|"$install_root/releases"|/etc/systemd/system/codeconvert-agent.service|"$config_path"|"$state_root"|"$log_root") ;;
    *) printf 'cleanup-plan.json contains an unsafe target: %s\n' "$target" >&2; exit 1 ;;
  esac
  rm -rf --one-file-system -- "$target"
done < <(python3 -c 'import json,sys; [print(x) for x in json.load(open(sys.argv[1],encoding="utf-8"))["delete"]]' "$cleanup_plan")
systemctl daemon-reload
printf '{"role":"agent-linux","mode":"uninstall","status":"uninstalled","installRoot":"%s","purgeData":%s,"mutationsPlanned":true}\n' "$install_root" "$purge_data"
