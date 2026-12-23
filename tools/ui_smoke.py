"""界面冒烟：不开窗口，把「改参数 → 保存方案 → 清空 → 打开方案」跑一遍。

只验证界面与方案文件之间的接线有没有接错，不测视觉效果：

    python tools/ui_smoke.py

窗口用 withdraw() 藏起来，不会在屏幕上闪。没装图形环境（例如纯 SSH 的
Linux 服务器）时直接跳过并返回 0，不当作失败。
"""
from __future__ import annotations

import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name}" + (f"　{detail}" if detail else ""))
        FAILS.append(name)


def main() -> int:
    try:
        import tkinter as tk
    except ImportError:
        print("跳过：当前 Python 没有 Tkinter")
        return 0

    try:
        probe = tk.Tk()
        probe.destroy()
    except tk.TclError:
        print("跳过：没有可用的图形环境")
        return 0

    from scg import registry
    from scg.ui.window import App

    app = App()
    app.withdraw()          # 不显示窗口，只在后台跑逻辑
    try:
        print("一、初始状态")

        check("标题里有「未命名方案」", "未命名方案" in app.title(), app.title())
        check("初始不是脏状态", app.dirty is False)
        check("初始没有方案路径", app.project_path is None)
        check("Tk 回调异常钩子已挂上",
              bool(getattr(app, "_errorlog_hooked", False))
              and getattr(app.report_callback_exception, "__name__", "") == "_tk_hook")

        print("\n一·五、生成全部、重启确认与默认值标注")

        app._gen_all()
        check("未改参数时生成全部不生成任何场景", app.order == [], str(app.order))

        from scg.ui import window as window_mod
        orig_ask = window_mod.messagebox.askyesno
        asks: list = []
        window_mod.messagebox.askyesno = lambda *a, **k: asks.append(k) or False
        try:
            app._gen_one("stacking")
            check("默认不生成重启场景", "stacking" not in app.results)
            check("重启场景弹出确认框",
                  len(asks) == 1 and asks[0].get("default") == "no", str(asks))
            window_mod.messagebox.askyesno = lambda *a, **k: True
            app._gen_one("stacking")
            check("确认后生成重启场景", "stacking" in app.results)
        finally:
            window_mod.messagebox.askyesno = orig_ask
        check("默认参数段落标了 [默认参数]", "[默认参数]" in app._script_text())
        check("默认参数生成有醒目提示", "默认值" in app.status.cget("text"),
              app.status.cget("text"))
        check("卡片状态显示已生成", "已生成" in app.cards["stacking"].cget("text"),
              app.cards["stacking"].cget("text"))
        check("导航下拉带生成状态符号",
              any("✓" in str(v) for v in app.nav_box.cget("values")),
              str(app.nav_box.cget("values"))[:80])

        app._clear_all()
        app.widgets["vlan_port"]["vlans"][1].set("100,200,300")
        app._gen_all()
        check("生成全部不会顺带生成默认重启场景", "stacking" not in app.results)
        check("生成全部只生成改过参数的场景", app.order == ["vlan_port"], str(app.order))
        check("改过参数的段落不标默认", "[默认参数]" not in app._script_text())

        print("\n一·六、搜索、分组筛选与跳到场景")
        app._clear_all()
        app.search_var.set("聚合")
        shown = [k for k, frame in app._card_order if frame.winfo_manager()]
        check("搜索「聚合」只剩 lag", shown == ["lag"], str(shown))
        app.search_var.set("")
        app.group_var.set("三层")
        app._apply_filter()
        shown = [k for k, frame in app._card_order if frame.winfo_manager()]
        check("分组筛选只剩三层场景",
              bool(shown) and all(registry.get(k).group == "三层" for k in shown),
              str(shown))
        app.group_var.set(window_mod.GROUP_ALL)
        app._apply_filter()
        app.search_var.set("OSPF")      # 先过滤掉目标，再验证跳转会清筛选
        index = app._nav_keys.index("stacking")
        app.nav_box.current(index)
        app._on_nav_selected()
        check("选完后下拉复位", app.nav_var.get() == "", app.nav_var.get())
        check("跳到被筛掉的场景时自动清筛选",
              len([1 for _k, frame in app._card_order if frame.winfo_manager()])
              == len(registry.SCENARIOS), app.search_var.get())
        check("状态汇总显示在工具条", "已生成 0/" in app.scene_meta.cget("text"),
              app.scene_meta.cget("text"))

        # 还原到干净状态，后面的用例按原流程走
        app.widgets["vlan_port"]["vlans"][1].set("10,20,30")
        app._clear_dirty()

        print("\n二、改参数 + 生成")

        # 用 vlan_port 场景的 VLAN 列表参数做样本
        kind, field = app.widgets["vlan_port"]["vlans"]
        field.set("100,200,300")
        app._gen_one("vlan_port")

        check("生成成功", "vlan_port" in app.results)
        check("改参数后标记为脏", app.dirty is True)
        check("标题出现未保存标记 *", app.title().endswith("*"), app.title())
        check("脚本区有内容", "100" in app._script_text())

        print("\n三、保存方案")

        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "冒烟方案.json"

            # 绕过文件对话框，直接写到指定路径
            from scg import project as project_mod
            project_mod.to_file(target, app._collect_project())
            app.project_path = target
            app._clear_dirty()

            check("文件已写出", target.exists())
            check("保存后不再是脏状态", app.dirty is False)
            check("标题显示方案名", "冒烟方案.json" in app.title(), app.title())

            # 记下保存时的样子，后面比对
            saved_params = dict(app.store[("h3c", "vlan_port")])
            check("保存的参数里有 100,200,300",
                  saved_params.get("vlans") == "100,200,300", str(saved_params.get("vlans")))

            print("\n四、清空后再打开")

            app._clear_all()
            check("清空后脚本区为空", app._script_text().strip() == "")
            check("清空后没有生成记录", app.order == [])

            plan, warnings = project_mod.from_file(target)
            check("读文件无警告", warnings == [], str(warnings))

            app._apply_project(plan)
            app.project_path = target
            app._clear_dirty()

            field_after = app.widgets["vlan_port"]["vlans"][1]
            check("参数值回来了", field_after.get() == "100,200,300", field_after.get())
            check("已生成的场景被重新生成", "vlan_port" in app.results)
            check("脚本区内容也回来了", "100" in app._script_text())
            check("打开后不是脏状态", app.dirty is False)

            print("\n五、切厂商不丢参数")

            app.vendor_var.set("huawei")
            app._on_vendor_change()
            check("切到华为后仍能生成", "vlan_port" in app.results)
            # 华为的 VLAN 参数是独立的，切回去应当还是原值
            app.vendor_var.set("h3c")
            app._on_vendor_change()
            check("切回 H3C 参数没被冲掉",
                  app.widgets["vlan_port"]["vlans"][1].get() == "100,200,300",
                  app.widgets["vlan_port"]["vlans"][1].get())

            print("\n六、按路径打开（命令行 / 拖到图标上 / 拖进窗口 都走这里）")

            check("拖放已挂上", app.drop.enabled,
                  "enable() 没成功，窗口内拖放不可用")

            app._clear_all()
            check("打开前脚本区是空的", app._script_text().strip() == "")

            ok = app.open_path(str(target))
            check("open_path 返回成功", ok is True)
            check("参数被载入", app.widgets["vlan_port"]["vlans"][1].get() == "100,200,300",
                  app.widgets["vlan_port"]["vlans"][1].get())
            check("方案路径被记住", app.project_path is not None)
            check("已生成的场景被重算", "vlan_port" in app.results)

            print("\n六·五、主题切换保留视图状态")

            app.pages.select(app.page_doc)
            app._refresh_doc()
            app.update_idletasks()
            app.canvas.yview_moveto(0.5)
            app.out.yview_moveto(0.3)
            app.doc.yview_moveto(0.25)
            app.update_idletasks()
            canvas_before = app.canvas.yview()[0]
            out_before = app.out.yview()[0]
            doc_before = app.doc.yview()[0]
            app.ai_page.intent_input.delete("1.0", "end")
            app.ai_page.intent_input.insert("1.0", "切主题前打了一半")
            app.ai_page._write_intent("AI 结果保留测试", "warn")
            app._toggle_theme()
            app.update_idletasks()
            check("主题切换后停在原页签", app.pages.index(app.pages.select())
                  == app.pages.index(app.page_doc))
            check("参数区滚动位置保留",
                  abs(app.canvas.yview()[0] - canvas_before) < 0.08,
                  f"{canvas_before} -> {app.canvas.yview()[0]}")
            check("脚本区滚动位置保留",
                  abs(app.out.yview()[0] - out_before) < 0.08,
                  f"{out_before} -> {app.out.yview()[0]}")
            check("详解区滚动位置保留",
                  abs(app.doc.yview()[0] - doc_before) < 0.08,
                  f"{doc_before} -> {app.doc.yview()[0]}")
            check("AI 输入保留",
                  app.ai_page.intent_input.get("1.0", "end").strip()
                  == "切主题前打了一半")
            check("AI 输出与着色保留",
                  "AI 结果保留测试" in app.ai_page.intent_out.get("1.0", "end")
                  and bool(app.ai_page.intent_out.tag_ranges("warn")))
            check("卡片状态在重建后没丢",
                  "已生成" in app.cards["vlan_port"].cget("text"),
                  app.cards["vlan_port"].cget("text"))

            print("\n六·六、AI 取消按钮状态")
            page = app.ai_page
            page._start_time = 0.0
            page._busy = True
            page._cancel.clear()
            page.intent_btn.state(["disabled"])
            page.intent_cancel_btn.state(["!disabled"])
            page._cancel_request()
            check("点取消后置位标志", page._cancel.is_set())
            check("状态提示正在取消", "正在取消" in page.intent_status.cget("text"),
                  page.intent_status.cget("text"))
            check("取消按钮随即禁用", page.intent_cancel_btn.instate(["disabled"]))
            page._busy = False
            page._cancel.clear()
            page.intent_btn.state(["!disabled"])

            print("\n六·七、AI 设置弹窗的地址提示与保存校验")
            from scg.ai.config import AIConfig
            from scg.ui import ai_page as ai_page_mod
            dialog = ai_page_mod.SettingsDialog(app, AIConfig(), lambda: None)
            try:
                dialog.vars["base_url"].set("http://api.deepseek.com/v1")
                dialog.key_var.set("sk-test")
                dialog.update_idletasks()
                check("设置弹窗提示公网 http 不安全",
                      "https" in dialog._url_hint_label.cget("text"),
                      dialog._url_hint_label.cget("text"))
                warns: list = []
                orig_warn = window_mod.messagebox.showwarning
                window_mod.messagebox.showwarning = lambda *a, **k: warns.append(a)
                try:
                    check("设置弹窗拒绝保存公网 http", dialog._save() is False)
                finally:
                    window_mod.messagebox.showwarning = orig_warn
                check("弹窗给出拒绝原因", bool(warns) and "https" in str(warns[0]),
                      str(warns))
                dialog.vars["base_url"].set("http://192.168.1.9:11434")
                dialog.key_var.set("")
                dialog.cfg.key = ""
                dialog.key_var.set("")
                dialog.update_idletasks()
                check("内网模型无密钥允许 http",
                      "将连接" in dialog._url_hint_label.cget("text"),
                      dialog._url_hint_label.cget("text"))
                dialog.vars["base_url"].set("https://api.deepseek.com/v1")
                dialog.update_idletasks()
                check("https 地址提示显示实际主机",
                      "api.deepseek.com" in dialog._url_hint_label.cget("text"),
                      dialog._url_hint_label.cget("text"))
            finally:
                dialog.destroy()

            print("\n六·八、体检页 AI 用量与取消按钮")
            from scg import audit as audit_mod
            app.audit_source = "sysname SW1"
            app._last_audit = audit_mod.analyze("sysname SW1")
            app._syntax = None
            app._ai_result = {"findings": [], "note": "", "redacted": 0,
                              "error": "", "usage": {"total_tokens": 12,
                                                     "prompt_tokens": 8,
                                                     "completion_tokens": 4}}
            app._refresh_audit()
            audit_text = app.audit_out.get("1.0", "end")
            check("体检 AI 用量写入报告", "共 12 tokens" in audit_text,
                  audit_text[-120:])
            check("体检取消按钮默认禁用", app.audit_cancel_btn.instate(["disabled"]))
            app._clear_audit()

            app._toggle_theme()      # 切回浅色
            app.pages.select(app.page_main)
            app.update_idletasks()

            print("\n七、命令行参数解析")

            sys.path.insert(0, str(ROOT))
            from main import _pick_path

            check("能从参数里挑出文件", _pick_path(["--foo", str(target)]) == str(target))
            check("跳过选项、只认存在的文件", _pick_path(["--foo"]) == "")
            check("没有参数时返回空", _pick_path([]) == "")

            print("\n八、保存的反馈")

            # 刚打开、没有改动时点保存：不该重写文件，要给个明确的提示
            stat_before = target.stat().st_mtime
            ok = app._save_project()
            check("无改动时保存返回成功", ok is True)
            check("无改动时不重写文件", target.stat().st_mtime == stat_before)
            check("无改动时状态栏有提示",
                  "已是最新" in app.status.cget("text"),
                  app.status.cget("text")[:50])

            # 有改动时保存：写盘 + 绿色提示
            app.widgets["vlan_port"]["pvid"][1].set("199")
            app._gen_one("vlan_port")
            check("改动后标记为脏", app.dirty is True)
            ok = app._save_project()
            check("有改动时保存成功", ok is True)
            check("保存后不再是脏状态", app.dirty is False)
            check("文件确实被改写", target.stat().st_mtime >= stat_before)
            check("状态栏用醒目样式提示",
                  str(app.status.cget("style")).startswith("OK"),
                  str(app.status.cget("style")))

    finally:
        app.destroy()

    print()
    if FAILS:
        print(f"结论：{len(FAILS)} 项未通过")
        return 1
    print("结论：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
