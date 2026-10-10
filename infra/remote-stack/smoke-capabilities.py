#!/usr/bin/env python3
# Phase A 零依赖烟囱：直接在真实 mac 上运行 VM Agent 的能力探测代码，
# 确认 Darwin -> os=macos、x86_64 -> arch=x64，并列出实际可用的工具链。
#
# 不装 pip 依赖、不建 venv、不联网、不起 HTTP —— 用系统 python3 即可。
# 只读 platform / shutil.which，不执行任何转换样本；脚本内无任何凭据。
# 验证范围：归一化(Darwin->macos、x86_64->x64)与工具链 which 探测，
#          即 /health 的 os/arch/languages 来源；不覆盖 HTTP 与 Controller 可达性。
#
# 用法(在 mac 仓库根目录):  python3 infra/remote-stack/smoke-capabilities.py
from __future__ import annotations

import importlib.util
import json
import platform
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CAP_PATH = REPO_ROOT / "apps" / "vm-agent" / "vm_agent" / "app" / "capabilities.py"

# 与 vm_profiles.yaml 的 macos.supported_languages 对齐，which 会过滤出真正装了的。
LANGUAGES = ["python", "powershell", "c", "cpp", "go", "dotnet", "ruby"]


def _load_capabilities():
    # 按文件路径独立加载，绕开包 __init__，capabilities.py 仅依赖标准库。
    spec = importlib.util.spec_from_file_location("_cc_capabilities", CAP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    if not CAP_PATH.is_file():
        print("[smoke] 找不到 capabilities.py: %s" % CAP_PATH)
        return 1
    cap = _load_capabilities()
    result = cap.detect_agent_capabilities(LANGUAGES)
    print("raw platform.system()  = %r" % platform.system())
    print("raw platform.machine() = %r" % platform.machine())
    print(json.dumps(result, indent=2, ensure_ascii=False))
    ok = result.get("os") == "macos" and result.get("arch") == "x64"
    print("[smoke] os=macos & arch=x64 -> %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
