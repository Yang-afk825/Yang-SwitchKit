"""出错日志与全局异常钩子。

为什么需要它
------------
打包成窗口程序（PyInstaller ``--windowed``）后没有控制台，未捕获的异常
写到 stderr 也没人看得见。用户反馈「点了没反应」时，如果没有日志，
就只能靠复现；有日志至少能看到 traceback 和版本号。

所有未捕获异常统一落到::

    %APPDATA%\\YangSwitchKit\\logs\\error.log

覆盖三条链路：主线程（``sys.excepthook``）、后台线程（``threading.excepthook``）、
Tk 事件回调（``Tk.report_callback_exception``，Tk 会吞掉回调异常）。

只记时间、版本、来源和 traceback。**不记参数值、配置内容或密钥**——
日志是准备给用户发出来排障的，不能变成第二份凭据。
"""
from __future__ import annotations

import os
import pathlib
import sys
import threading
import traceback
from datetime import datetime

from . import __version__

#: 与 AI 配置同一个数据目录，都是在 %APPDATA% 下
APP_DIR = "YangSwitchKit"
LOG_DIR_NAME = "logs"
LOG_NAME = "error.log"

#: 单个日志文件上限，超过就滚成 error.log.1（只保留一份旧文件）
MAX_BYTES = 512 * 1024

_HOOKS = {"sys": False, "threading": False}


def app_data_dir() -> pathlib.Path:
    """%APPDATA%\\YangSwitchKit。拿不到 APPDATA 时退回用户主目录。"""
    root = os.environ.get("APPDATA")
    base = pathlib.Path(root) if root else pathlib.Path.home() / ".config"
    return base / APP_DIR


def log_dir() -> pathlib.Path:
    return app_data_dir() / LOG_DIR_NAME


def log_path() -> pathlib.Path:
    return log_dir() / LOG_NAME


def _rotate_if_needed(path: pathlib.Path, incoming: int) -> None:
    """当前日志加上这次要写的量会超过上限，就先滚走。失败不抛异常。"""
    try:
        if path.is_file() and path.stat().st_size + incoming > MAX_BYTES:
            old = path.with_name(LOG_NAME + ".1")
            os.replace(path, old)
    except OSError:
        pass


def write_error(context: str, exc_type, exc, tb) -> str:
    """追加一条错误记录，返回日志文件路径。

    写日志本身失败时静默返回空串——不能因为「记日志」再抛一次异常
    把原始问题盖住。线程安全：多线程同时出错时用锁串行化写入。
    """
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    body = "".join(traceback.format_exception(exc_type, exc, tb))
    entry = (f"[{stamp}] Yang-SwitchKit {__version__} | {context}\n"
             f"{body}"
             + ("\n" if not body.endswith("\n") else ""))
    data = entry.encode("utf-8", "replace")
    path = log_path()
    with _WRITE_LOCK:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _rotate_if_needed(path, len(data))
            with path.open("a", encoding="utf-8") as fh:
                fh.write(entry)
            return str(path)
        except Exception:  # noqa: BLE001 —— 磁盘满 / 无权限都不该影响主流程
            return ""


_WRITE_LOCK = threading.Lock()


def install(root=None) -> None:
    """安装异常钩子。可重复调用（幂等）。

    ``root`` 传 Tk 窗口时额外接管 ``report_callback_exception``；
    不传只管 ``sys`` 与 ``threading``（可以在创建窗口之前调用）。
    """
    if not _HOOKS["sys"]:
        prev = sys.excepthook

        def _sys_hook(et, ev, tb):
            write_error("main", et, ev, tb)
            # 有控制台时保留默认行为，源码方式运行仍然能直接在终端看到红色堆栈
            if prev is not None and sys.stderr is not None:
                try:
                    prev(et, ev, tb)
                except Exception:  # noqa: BLE001
                    pass

        sys.excepthook = _sys_hook
        _HOOKS["sys"] = True

    if not _HOOKS["threading"]:
        prev_thread = threading.excepthook

        def _thread_hook(args):
            name = getattr(getattr(args, "thread", None), "name", "") or "background"
            write_error(f"thread:{name}", args.exc_type, args.exc_value,
                        args.exc_traceback)
            if prev_thread is not None and sys.stderr is not None:
                try:
                    prev_thread(args)
                except Exception:  # noqa: BLE001
                    pass

        threading.excepthook = _thread_hook
        _HOOKS["threading"] = True

    if root is not None and not getattr(root, "_errorlog_hooked", False):
        def _tk_hook(exc, val, tb):
            # Tk 会吞掉回调里的异常并调用这个钩子；这里只落盘，不再弹窗，
            # 免得在错误处理路径里再触发一次错误循环
            write_error("tk-callback", exc, val, tb)

        root.report_callback_exception = _tk_hook
        root._errorlog_hooked = True


def open_log_dir() -> pathlib.Path:
    """确保日志目录存在并用系统文件管理器打开。"""
    target = log_dir()
    target.mkdir(parents=True, exist_ok=True)
    if hasattr(os, "startfile"):          # Windows
        os.startfile(str(target))         # noqa: S606
    elif sys.platform == "darwin":
        import subprocess
        subprocess.Popen(["open", str(target)])
    else:
        import subprocess
        subprocess.Popen(["xdg-open", str(target)])
    return target
