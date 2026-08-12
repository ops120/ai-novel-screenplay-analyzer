#!/usr/bin/env python3
"""Task 1: 验证旧契约基线脚本。

运行后端契约测试 + 前端测试 + 前端构建，
输出 PASS/FAIL 并以对应退出码结束。
"""

import subprocess
import sys


def run(cmd, label, cwd=None):
    print(f"\n{'='*60}")
    print(f"  {label}")
    print(f"  $ {cmd}")
    print(f"{'='*60}")
    r = subprocess.run(cmd, shell=True, cwd=cwd)
    return r.returncode == 0


def main():
    root = subprocess.os.path.dirname(subprocess.os.path.dirname(__file__))
    ok = True

    # 1. 后端契约测试
    ok &= run(
        f"{sys.executable} -m pytest backend/test_legacy_contract_baseline.py -q",
        "backend contract tests",
        cwd=root,
    )

    # 2. 后端全量测试
    ok &= run(
        f"{sys.executable} -m pytest backend -q",
        "backend full tests",
        cwd=root,
    )

    # 3. 前端测试
    ok &= run("npm test --workspace frontend", "frontend tests", cwd=root)

    # 4. 前端构建
    ok &= run("npm run build --workspace frontend", "frontend build", cwd=root)

    print(f"\n{'='*60}")
    if ok:
        print("  BASELINE: ALL PASS ✅")
    else:
        print("  BASELINE: SOME FAILED ❌")
    print(f"{'='*60}")

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
