"""契约与结构自检：不联网、不开窗口。

锁定几类「改 A 容易悄悄弄坏 B」的约定：

1. 场景注册表：key 唯一、参数 key 唯一、默认值非空、每个场景至少一家厂商支持。
2. 厂商契约：VENDORS 四家齐全且顺序稳定；每家 ``_HANDLERS`` 只引用存在的场景、
   handler 可调用、``supports()`` 与 ``_HANDLERS`` 一致、``generate()`` 不认未知场景。
3. 公共层：``base.if_blocks`` 在四家都产出同样的结构，只在退出命令 / range 写法上不同。
4. 详解：``Block.doc`` 概念键优先于正则；inspect 场景四家都带 doc 键且覆盖率 100%。
5. 会话层 ``Session``：默认参数判定（含勾选框归一）、脚本默认值标注、覆盖率缓存失效、
   方案往返、跨厂商转换搬运端口。

跑法::

    python tools/contract_test.py
"""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scg import explain, registry                        # noqa: E402
from scg.model import Kind                               # noqa: E402
from scg.session import Session, is_default_params       # noqa: E402
from scg.vendors import BY_KEY, VENDORS, generate, supports   # noqa: E402
from scg.vendors import base as vbase                    # noqa: E402

FAILS: list = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name}" + (f"　{detail}" if detail else ""))
        FAILS.append(name)


def defaults(scenario) -> dict:
    return {p.key: p.default for p in scenario.params}


# ==========================================================================
# 1. 场景注册表
# ==========================================================================

def test_registry() -> None:
    keys = [s.key for s in registry.SCENARIOS]
    check("场景 key 唯一", len(keys) == len(set(keys)))
    for s in registry.SCENARIOS:
        pkeys = [p.key for p in s.params]
        check(f"{s.key} 参数 key 唯一", len(pkeys) == len(set(pkeys)))
        check(f"{s.key} 有分组与摘要", bool(s.group and s.summary and s.name))
        for p in s.params:
            check(f"{s.key}.{p.key} 默认值非 None",
                  p.default is not None, repr(p.default))
        check(f"{s.key} 至少一家厂商支持",
              any(supports(v.key, s.key) for v in VENDORS))

    # 默认值判定：所有场景用默认参数都应判定为「没改过」
    for s in registry.SCENARIOS:
        check(f"{s.key} 默认参数判定", is_default_params(s, defaults(s)))
    # 勾选框默认 "0" 时界面收集成 ""，两者要判定为同一回事
    for s in registry.SCENARIOS:
        for p in s.params:
            if p.kind == Kind.BOOL and str(p.default).strip() == "0":
                params = defaults(s)
                params[p.key] = ""
                check(f"{s.key}.{p.key} 勾选框归一",
                      is_default_params(s, params))
                break


# ==========================================================================
# 2. 厂商契约
# ==========================================================================

def test_vendors() -> None:
    check("四家厂商齐全", [v.key for v in VENDORS] == ["h3c", "huawei", "cisco", "ruijie"],
          str([v.key for v in VENDORS]))
    known = {s.key for s in registry.SCENARIOS}
    for vendor in VENDORS:
        mod = BY_KEY[vendor.key]
        handlers = getattr(mod, "_HANDLERS", None)
        check(f"{vendor.key} 有 _HANDLERS 表", isinstance(handlers, dict))
        if not isinstance(handlers, dict):
            continue
        unknown = [k for k in handlers if k not in known]
        check(f"{vendor.key} handler 都对应已知场景", not unknown, str(unknown))
        bad = [k for k, fn in handlers.items() if not callable(fn)]
        check(f"{vendor.key} handler 全部可调用", not bad, str(bad))
        for key in known:
            check(f"{vendor.key} supports({key}) 与 _HANDLERS 一致",
                  supports(vendor.key, key) == (key in handlers))
        check(f"{vendor.key} 暴露 generate()", callable(getattr(mod, "generate", None)))
        try:
            generate(vendor.key, "不存在的场景", {}, registry.SCENARIOS[0])
        except ValueError:
            pass
        except Exception as exc:  # noqa: BLE001
            check(f"{vendor.key} 未知场景报 ValueError", False, repr(exc))
        else:
            check(f"{vendor.key} 未知场景报 ValueError", False, "没有抛异常")


# ==========================================================================
# 3. 公共层
# ==========================================================================

def test_shared_helpers() -> None:
    body = ["port link-type trunk"]
    for key, exit_cmd in (("h3c", " quit"), ("huawei", " quit"),
                          ("cisco", " exit"), ("ruijie", " exit")):
        mod = BY_KEY[key]
        got = mod._if_blocks(["GigabitEthernet1/0/1", "GigabitEthernet1/0/2"], body)
        check(f"{key} 连续端口合并成 interface range",
              len(got) > 0 and got[0].startswith("interface range "), str(got[:2]))
        check(f"{key} 接口块退出命令", got[-1] == exit_cmd, repr(got[-1]))
        single = mod._if_blocks(["GigabitEthernet1/0/1"], body)
        check(f"{key} 单端口不合并", single[0] == "interface GigabitEthernet1/0/1",
              single[0])
        check(f"{key} 空端口列表返回空", mod._if_blocks([], body) == [])

    # 公共实现本身对不同 range 写法的委托
    out = vbase.if_blocks(["Gi1/0/1", "Gi1/0/2"], ["x"], exit_cmd=" exit",
                          range_expr=lambda a, b: f"{a} - {b.rsplit('/', 1)[-1]}")
    check("if_blocks 接受自定义 range 写法", out[0] == "interface range Gi1/0/1 - 2", out[0])


# ==========================================================================
# 4. 详解：doc 键优先、正则兜底
# ==========================================================================

def test_explain_docs() -> None:
    for key, mod in BY_KEY.items():
        scenario = registry.get("inspect")
        result = generate(key, "inspect", defaults(scenario), scenario)
        docs = [b.doc for b in result.blocks if b.doc]
        check(f"{key} 巡检块带 doc 键", len(docs) >= 6, str(docs))
        for title in docs:
            doc = explain.doc_by_title(title)
            check(f"{key} doc 键可解析 {title}", doc is not None and key in doc.forms)
            # 走 doc 键时不再依赖正则：拿一条完全不存在的命令也能命中同一概念
            check(f"{key} doc 键优先于正则",
                  doc is not None and explain.match(key, "这不是一条命令", title) is doc)
        hit, total, miss = explain.coverage(key, result)
        check(f"{key} 巡检详解覆盖 100%", hit == total and total > 0,
              f"{hit}/{total} {miss[:2]}")

    # 没给 doc 键时必须退回正则：随便一条标准命令还能解释出来
    doc = explain.match("h3c", "system-view")
    check("无 doc 键时正则兜底", doc is not None and doc.title == "进入系统视图")
    # 同一行重复匹配走缓存
    info = explain.match.cache_info()
    explain.match("h3c", "system-view")
    check("match 结果被缓存", explain.match.cache_info().hits > info.hits)


# ==========================================================================
# 5. 会话层
# ==========================================================================

def test_session() -> None:
    sess = Session()
    scenario = registry.get("vlan_port")
    base_params = defaults(scenario)
    sess.store[(sess.vendor_key, "vlan_port")] = base_params

    check("默认参数生成成功", sess.generate("vlan_port", base_params))
    text = sess.script_text(True)
    check("默认参数段落有 [默认参数] 标注", "[默认参数]" in text)
    check("纯命令模式不带注释标注", "[默认参数]" not in sess.plain_text())

    changed = dict(base_params, vlans="100,200")
    sess.store[(sess.vendor_key, "vlan_port")] = changed
    check("改过参数生成成功", sess.generate("vlan_port", changed))
    check("改过参数后不再标默认", "[默认参数]" not in sess.script_text(True))

    first = sess.coverage()
    second = sess.coverage()
    check("覆盖率统计有缓存", first is second)
    check("覆盖率 100%", first[0] == first[1] and first[1] > 0, str(first[:2]))

    trunk = dict(changed, port_type="trunk")
    sess.generate("vlan_port", trunk)
    third = sess.coverage()
    check("重新生成后覆盖率缓存失效", third is not first and third[0] == third[1],
          str(third[:2]))

    # 方案往返
    plan = sess.to_project(comments=True, theme="light")
    restored = Session()
    todo = restored.load_project(plan)
    check("方案装回待生成场景", todo == ["vlan_port"], str(todo))
    check("方案装回参数", restored.store[(restored.vendor_key, "vlan_port")]["vlans"] == "100,200")
    check("装载后尚未生成", restored.results == {} and restored.order == [])
    check("装载清空转换说明", restored.convert_note == [])

    for key in todo:
        restored.store[(restored.vendor_key, key)] = dict(
            restored.store[(restored.vendor_key, key)])
        restored.generate(key, restored.store[(restored.vendor_key, key)])
    moved, report, skipped = restored.convert_to("huawei")
    check("跨厂商搬运 1 个场景", moved == 1 and not skipped, f"{moved}/{skipped}")
    check("端口编号换算记录里有目标写法",
          any("0/0/" in str(new) for _old, new in report), str(report[:2]))
    check("目标厂商参数已写入 store",
          ("huawei", "vlan_port") in restored.store)


def main() -> int:
    print("一、场景注册表")
    test_registry()
    print("\n二、厂商契约")
    test_vendors()
    print("\n三、公共层")
    test_shared_helpers()
    print("\n四、详解 doc 键")
    test_explain_docs()
    print("\n五、会话层")
    test_session()
    print()
    if FAILS:
        print(f"结论：{len(FAILS)} 项未通过")
        return 1
    print("结论：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
