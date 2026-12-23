"""出错日志自检：写入、滚动、钩子幂等，全部在临时目录里跑，不碰真实 %APPDATA%。

跑法::

    python tools/errorlog_test.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FAILS: list = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name}" + (f"　{detail}" if detail else ""))
        FAILS.append(name)


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="scg-log-")
    os.environ["APPDATA"] = tmp
    from scg import __version__, errorlog

    path = errorlog.log_path()
    check("日志落在临时 APPDATA 下", str(path).startswith(tmp), str(path))
    check("日志文件名", path.name == "error.log", path.name)

    print("一、写入")
    try:
        raise ValueError("boom-42")
    except ValueError:
        import sys as _sys
        errorlog.write_error("unit-test", *_sys.exc_info())
    body = path.read_text(encoding="utf-8")
    check("包含版本号", f"Yang-SwitchKit {__version__}" in body)
    check("包含来源标记", "| unit-test" in body)
    check("包含异常类型与消息", "ValueError: boom-42" in body, body[:200])
    check("包含 Traceback", "Traceback (most recent call last)" in body)

    print("\n二、滚动")
    big = "x" * 300_000
    for _ in range(4):
        try:
            raise RuntimeError(big)
        except RuntimeError:
            import sys as _sys
            errorlog.write_error("rotate", *_sys.exc_info())
    old = path.with_name(path.name + ".1")
    check("超过上限后生成旧日志", old.is_file(), str(old))
    check("当前日志小于上限", path.stat().st_size <= errorlog.MAX_BYTES,
          str(path.stat().st_size))
    check("只保留一份旧日志", not path.with_name(path.name + ".2").exists())

    print("\n三、写日志失败不抛异常")
    # 把日志路径换成「目录占着文件位置」，写不进去也不该把调用方带崩
    os.environ["APPDATA"] = str(pathlib.Path(tmp) / "broken")
    errorlog.log_path().parent.mkdir(parents=True, exist_ok=True)
    errorlog.log_path().mkdir()          # 同名目录顶掉文件
    try:
        raise KeyError("x")
    except KeyError:
        import sys as _sys
        result = errorlog.write_error("broken", *_sys.exc_info())
    check("写不进去时返回空串", result == "", result)
    os.environ["APPDATA"] = tmp

    print("\n四、钩子安装幂等")
    before_sys = sys.excepthook
    errorlog.install()
    first = sys.excepthook
    errorlog.install()
    check("重复 install 不重复包装", sys.excepthook is first)
    check("sys 钩子已替换", first is not before_sys)

    print()
    if FAILS:
        print(f"结论：{len(FAILS)} 项未通过")
        return 1
    print("结论：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
