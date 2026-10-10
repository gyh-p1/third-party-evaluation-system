#!/usr/bin/env bash
# Phase A 最小烟囱测试：在真实 Intel mac(192.168.195.130 / macOS 13.6.5 / x64)上
# 把 VM Agent 拉起，仅用于验证 /health 报出 os=macos、arch=x64 及已装工具链。
#
# 这不是正式部署：不建 /opt 布局、不装 launchd、不校验 release-manifest 哈希，
# 用一次性 venv + PYTHONPATH 运行，随时 Ctrl-C 停止。正式部署见后续 Phase B。
#
# 安全边界：脚本内不含任何凭据(无 API key / SSH 私钥 / VMware 口令 / token)。
# Agent 同时实现 /run；本脚本只绑 loopback，避免将临时无鉴权执行入口暴露到 NAT 网段。
# pip 安装依赖属一次性 provisioning 网络行为，非样本执行。
#
# 用法(在 mac 上，仓库已完整拷贝到本机)：
#   bash infra/remote-stack/smoke-agent-macos.sh
set -Eeuo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
repo_root="$(cd -- "${script_dir}/../.." && pwd -P)"
venv_dir="${repo_root}/.venv-smoke"
smoke_config="${venv_dir}/agent.smoke.yaml"
workspaces_dir="${repo_root}/.codeconvert-state/smoke-workspaces"
port="9000"

echo "[smoke] repo_root = ${repo_root}"

# 1) 选择 python3 (要求 >= 3.11；macOS 13 系统 CLT 通常只带 3.9，需自备 3.12)
py="$(command -v python3 || true)"
if [ -z "${py}" ]; then
  echo "[smoke] 未找到 python3。先装 Xcode CLT (xcode-select --install) 或 brew install python@3.12" >&2
  exit 1
fi
ver="$("${py}" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
major="${ver%%.*}"; minor="${ver##*.}"
if [ "${major}" -lt 3 ] || { [ "${major}" -eq 3 ] && [ "${minor}" -lt 11 ]; }; then
  echo "[smoke] python3 版本为 ${ver}，agent 目标运行期是 3.12。请安装 3.11+ (推荐 brew install python@3.12) 后重跑。" >&2
  exit 1
fi
echo "[smoke] 使用 python3 = ${py} (${ver})"

# 2) 一次性 venv + 依赖(与根 pyproject.toml 声明一致)
"${py}" -m venv "${venv_dir}"
# shellcheck disable=SC1091
source "${venv_dir}/bin/activate"
python -m pip install --upgrade pip >/dev/null
python -m pip install \
  "pydantic>=2.0.0" "fastapi>=0.100.0" "uvicorn>=0.20.0" "python-multipart>=0.0.9" \
  "httpx>=0.27.0" "PyYAML>=6.0" "jsonschema>=4.26.0" "psutil>=7.0.0"

# 3) 烟囱配置：只绑 127.0.0.1；languages 列全，/health 会按 which 过滤，
#    正好用来核对 mac 上到底装了哪些工具链。token 关闭仅限隔离网烟囱。
mkdir -p "${workspaces_dir}"
cat > "${smoke_config}" <<YAML
server:
  host: "127.0.0.1"
  port: ${port}
storage:
  workspaces_dir: "${workspaces_dir}"
capabilities:
  languages:
    - python
    - powershell
    - c
    - cpp
    - go
    - dotnet
    - ruby
security:
  enable_token: false
  token: "change-me"
YAML

# 4) 启动 agent (PYTHONPATH 复刻仓库 pytest 的三段路径)
export PYTHONPATH="${repo_root}:${repo_root}/packages/evaluation-core:${repo_root}/apps/vm-agent"
export VM_AGENT_CONFIG="${smoke_config}"
echo "[smoke] 启动 agent，绑 127.0.0.1:${port}"
echo "[smoke] 另开一个终端本机自检:  curl -s http://127.0.0.1:${port}/health"
echo "[smoke] 期望看到:               \"os\":\"macos\",\"arch\":\"x64\""
echo "[smoke] 跨主机 Controller 接入须使用正式受管 VM 与同契约部署，不使用本脚本。"
echo "[smoke] 停止: Ctrl-C；清理: rm -rf '${venv_dir}' '${workspaces_dir}'"
exec python -m vm_agent.serve
