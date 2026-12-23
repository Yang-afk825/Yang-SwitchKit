"""一键跑完全部自检脚本。

用法::

    python tools/run_all.py          # 离线自检（不联网、不需要图形环境）
    python tools/run_all.py --ui     # 连同界面冒烟（需要带 Tkinter 的 Python）
    python tools/run_all.py --only smoke_test,ai_test

每个脚本在独立子进程里跑，避免互相污染模块状态（例如 errorlog_test 会改
APPDATA）。任一失败退出码为 1，方便直接挂进 CI 或本地提交前跑。
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import time

# Windows CI（英文系统）的控制台默认 cp1252，中文和 ✓ 会直接编码失败；
# 统一把本进程与子进程的输出编码钉成 UTF-8
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"

#: 离线自检：不联网，普通 Python 就能跑（界面函数在 import 前不会碰 Tk）
OFFLINE = (
    ("smoke_test", "四厂商 × 场景全组合"),
    ("golden_test", "116 组 × 2 变体快照对比 + 详解覆盖率"),
    ("convert_test", "跨厂商参数搬运与端口换算"),
    ("project_test", "方案文件读写与容错"),
    ("compose_test", "多场景合并去重"),
    ("changekit_test", "变更包：现状 / 命令 / 回滚 / 验收 / 影响范围"),
    ("snapshot_test", "从现网配置读现状"),
    ("test_rollback", "回滚脚本推导与基线精确恢复"),
    ("test_blueprint", "整机开局依赖重排"),
    ("test_audit", "安全体检规则"),
    ("test_baseline", "基线恢复与已知错误回归"),
    ("ai_test", "AI 模块离线自检（规则 / 脱敏 / 解析 / 地址安全 / 取消 / 用量）"),
    ("errorlog_test", "错误日志写入 / 滚动 / 写失败 / 钩子幂等"),
    ("contract_test", "注册表 / 厂商 / 公共层 / 详解 doc 键 / 会话契约"),
    ("view_audit", "多场景视图位置审计"),
)
UI = ("ui_smoke", "界面冒烟（接线 / 生成全部 / 筛选导航 / 主题保持 / AI 取消 / 方案）")


def run_one(name: str, desc: str) -> bool:
    script = TOOLS / f"{name}.py"
    start = time.perf_counter()
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=str(ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env,
    )
    cost = time.perf_counter() - start
    output = (proc.stdout or "") + (proc.stderr or "")
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    ok = proc.returncode == 0
    mark = "通过" if ok else "失败"
    print(f"[{mark}] {name:<16} {cost:5.1f}s  {desc}"
          + (f"  —  {last}" if last else ""), flush=True)
    if not ok:
        print("---- 输出 ----")
        for line in output.splitlines():
            print("  " + line)
        print("--------------", flush=True)
    return ok


def main() -> int:
    args = sys.argv[1:]
    with_ui = "--ui" in args
    only = None
    if "--only" in args:
        idx = args.index("--only")
        if idx + 1 < len(args):
            only = {item.strip() for item in args[idx + 1].split(",") if item.strip()}

    plan = list(OFFLINE)
    if with_ui:
        plan.append(UI)
    if only is not None:
        pool = list(OFFLINE) + [UI]
        plan = [item for item in pool if item[0] in only]

    failed = 0
    for name, desc in plan:
        if not run_one(name, desc):
            failed += 1

    print()
    if failed:
        print(f"结论：{failed}/{len(plan)} 个脚本未通过")
        return 1
    print(f"结论：全部通过（{len(plan)} 个脚本）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
