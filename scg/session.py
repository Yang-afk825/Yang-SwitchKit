"""界面无关的会话状态：参数、生成结果、脚本拼装与方案读写。

为什么单独一层
--------------
``ui/window.py`` 同时管画控件、读输入、存方案、导出和换主题。把这些
「跟 Tk 无关、只跟数据有关」的规则收到这里之后：

* 命令生成、默认参数判定、覆盖率统计、方案打包可以脱离图形环境直接测
  （见 ``tools/contract_test.py``）；
* 界面层只做两件事：把控件值读进来交给 :class:`Session`，
  再把结果刷回控件。

硬边界：本模块不 import tkinter、不弹窗、不碰任何控件。
"""
from __future__ import annotations

from . import compose, convert, explain, project, registry
from .model import GenResult, Kind
from .vendors import VENDORS, generate, get_vendor, supports

#: 脚本框里独占一行的分隔线
RULE = "#" + "-" * 68
APP_NAME = "Yang-SwitchKit"


def _norm_default(param) -> str:
    """参数的默认值，统一成界面收集值时的写法（勾选框收成 "1" / ""）。"""
    raw = str(param.default if param.default is not None else "").strip()
    if param.kind == Kind.BOOL:
        return "1" if raw.lower() in ("1", "true", "yes", "on", "是") else ""
    return raw


def is_default_params(scenario, params: dict) -> bool:
    """这组参数是不是和场景默认值完全一样（用户一个字段都没改）。

    勾选框要归一：参数表里默认值写 "0"，界面收集出来是 ""，两者是同一个意思。
    """
    params = params or {}
    for param in scenario.params:
        raw = params.get(param.key)
        value = "" if raw is None else str(raw).strip()
        if param.kind == Kind.BOOL:
            value = "1" if value.lower() in ("1", "true", "yes", "on", "是") else ""
        if value != _norm_default(param):
            return False
    return True


class Session:
    """一次使用过程里的全部数据状态。

    字段与 ``project.Project`` 对齐，方便整份存 / 整份取；
    唯一例外是 ``results``（GenResult）和 ``errors``，它们是生成层的产物。
    """

    def __init__(self) -> None:
        self.vendor_key: str = VENDORS[0].key if VENDORS else ""
        self.store: dict = {}       # (厂商, 场景) -> {参数: 值}
        self.results: dict = {}     # 场景 key -> GenResult（当前厂商）
        self.errors: dict = {}      # 场景 key -> 出错信息
        self.order: list = []       # 已经生成过的场景，按生成顺序
        self.convert_note: list = []  # [str]，见 convert.heading_lines()
        self._cov_cache = None

    # ==================================================================
    # 厂商与生成
    # ==================================================================

    def vendor(self):
        return get_vendor(self.vendor_key)

    def generate(self, scenario_key: str, params: dict) -> bool:
        """按当前厂商生成一个场景，结果 / 错误写进会话。返回是否成功。"""
        scenario = registry.get(scenario_key)
        self._cov_cache = None
        if not supports(self.vendor_key, scenario_key):
            self.errors[scenario_key] = f"{self.vendor().name} 不支持本场景"
            self.results.pop(scenario_key, None)
            return False

        try:
            result = generate(self.vendor_key, scenario_key, params, scenario)
        except ValueError as exc:
            self.errors[scenario_key] = str(exc)
            self.results.pop(scenario_key, None)
            return False
        except Exception as exc:  # noqa: BLE001
            self.errors[scenario_key] = f"生成失败：{exc}"
            self.results.pop(scenario_key, None)
            return False

        self.results[scenario_key] = result
        self.errors.pop(scenario_key, None)
        if scenario_key not in self.order:
            self.order.append(scenario_key)
        return True

    def reset_results(self, clear_order: bool = False) -> None:
        """清掉生成结果，保留（或一并清掉）已生成顺序。"""
        self.results.clear()
        self.errors.clear()
        if clear_order:
            self.order.clear()
        self._cov_cache = None

    def active_keys(self) -> list:
        return [s.key for s in registry.SCENARIOS if s.key in self.results]

    def params_of(self, scenario_key: str) -> dict:
        """某场景已存储的参数；没存过时返回该场景的默认值。"""
        scenario = registry.get(scenario_key)
        stored = self.store.get((self.vendor_key, scenario_key))
        if stored is None:
            return {p.key: p.default for p in scenario.params}
        return stored

    def is_default(self, scenario_key: str) -> bool:
        """这个场景当前是不是全默认参数（用于脚本区打「默认参数」提醒）。"""
        scenario = registry.get(scenario_key)
        return is_default_params(scenario, self.params_of(scenario_key))

    # ==================================================================
    # 脚本拼装
    # ==================================================================

    def script_text(self, comments: bool = True) -> str:
        """左侧脚本区的完整文本。``comments=False`` 时只留可粘贴的命令。"""
        keys = self.active_keys()
        if not keys:
            return ""
        if not comments:
            return self.plain_text(keys)

        vendor = self.vendor()
        width = 68
        out = [
            "#" + "=" * width,
            f"# {vendor.name} · {vendor.platform}",
            f"# {APP_NAME} · 一键配置脚本 · 共 {len(keys)} 个场景",
            "# 下发前请核对软件版本与端口名",
            "#" + "=" * width,
        ]
        if self.convert_note:
            out.append("#" + "-" * width)
            for line in self.convert_note:
                out.append(f"# [转换] {line}")
            out.append("#" + "-" * width)
        for index, key in enumerate(keys, 1):
            scenario = registry.get(key)
            result = self.results[key]
            out.append("")
            out.append(RULE)
            out.append(f"# 【{index}】{scenario.name}　（{scenario.group}）")
            out.append(RULE)
            if self.is_default(key):
                out.append("# [默认参数] 本段没有改过参数，按默认值生成，下发前请逐项核对")
            for block in result.blocks:
                if block.title:
                    out.append("")
                    out.append(f"# ---- {block.title} ----")
                if block.comment:
                    for line in block.comment.splitlines():
                        out.append(f"# {line}" if line.strip() else "#")
                out.extend(block.lines)
            if result.warnings:
                out.append("")
                for item in result.warnings:
                    out.append(f"# [风险] {item}")
            if result.notes:
                out.append("")
                for item in result.notes:
                    out.append(f"# [提示] {item}")
        out.append("")
        out.append("#" + "=" * width)
        out.append("# 说明：命令格式仅供参考！相同配置核对后复制粘贴到设备即可。")
        out.append("#" + "=" * width)

        failed = [k for k in self.order if k in self.errors]
        if failed:
            out.append("")
            for key in failed:
                out.append(f"# [未生成] {registry.get(key).name}：{self.errors[key]}")
        # 多个场景拼在一起会有重复的 system-view 和好几次保存，
        # 同一条提示也可能被 registry 和厂商模块各写一遍，这里统一收干净
        return "\n".join(
            compose.tidy_commands(compose.dedup_lines(out), self.vendor_key))

    def plain_text(self, keys=None) -> str:
        """只输出命令本身：分节标题、说明、风险提示、IOS 的 ! 注释全部去掉。"""
        keys = list(keys) if keys is not None else self.active_keys()
        out: list = []
        for key in keys:
            result = self.results[key]
            start = len(out)
            for block in result.blocks:
                for line in block.lines:
                    text = line.rstrip()
                    if not text.strip():
                        continue
                    if text.lstrip()[:1] in ("#", "!"):
                        continue
                    out.append(text)
            if len(out) > start:
                out.append("")
        while out and not out[-1].strip():
            out.pop()
        return "\n".join(compose.tidy_commands(out, self.vendor_key))

    def merged(self):
        """把当前全部结果合成一个 GenResult，给详解页与覆盖率统计用。"""
        keys = self.active_keys()
        if not keys:
            return None
        merged = GenResult(
            vendor_name=self.vendor().name,
            scenario_name=f"当前脚本区已生成的 {len(keys)} 个配置场景",
        )
        for key in keys:
            merged.blocks.extend(self.results[key].blocks)
            merged.notes.extend(self.results[key].notes)
            merged.warnings.extend(self.results[key].warnings)
        return merged

    def coverage(self):
        """详解覆盖率 ``(命中, 总数, 未识别列表)``，按当前结果缓存。

        生成或清空时失效；``_refresh_output`` 与 ``_refresh_doc`` 共用同一份，
        一次刷新只做一遍全量匹配。
        """
        if self._cov_cache is None:
            merged = self.merged()
            if merged is None:
                self._cov_cache = (0, 0, [])
            else:
                self._cov_cache = explain.coverage(self.vendor_key, merged)
        return self._cov_cache

    # ==================================================================
    # 方案文件与厂商转换
    # ==================================================================

    def to_project(self, comments: bool, theme: str) -> project.Project:
        """把会话状态打包成 ``project.Project``（参数值全部转成普通 dict）。"""
        params: dict = {}
        for (vendor_key, scenario_key), values in self.store.items():
            params.setdefault(vendor_key, {})[scenario_key] = dict(values)
        return project.Project(
            vendor=self.vendor_key,
            params=params,
            order=list(self.order),
            comments=bool(comments),
            theme="dark" if theme == "dark" else "light",
        )

    def load_project(self, plan: project.Project) -> list:
        """装入方案里的参数、厂商和已生成顺序。

        返回需要重新生成的场景 key（按方案里的顺序，已过滤未知场景）；
        真正生成由界面在表单重建后逐个调 ``generate`` 完成。
        """
        self.store.clear()
        for vendor_key, scenes in plan.params.items():
            for scenario_key, values in scenes.items():
                self.store[(vendor_key, scenario_key)] = dict(values)

        valid = {v.key for v in VENDORS}
        self.vendor_key = plan.vendor if plan.vendor in valid else (
            VENDORS[0].key if VENDORS else "")
        self.results.clear()
        self.errors.clear()
        self.order.clear()
        self.convert_note = []
        self._cov_cache = None
        known = {s.key for s in registry.SCENARIOS}
        return [key for key in plan.order if key in known]

    def convert_to(self, dst_key: str) -> tuple:
        """把当前厂商已生成的场景参数搬到 ``dst_key``。

        返回 ``(搬了几个, 端口换算说明列表, 被跳过的场景名列表)``；
        只改会话里的参数，不切厂商、不弹窗，界面负责反馈与刷新。
        """
        todo = [k for k in self.order if k in self.results]
        src_key = self.vendor_key
        dst = get_vendor(dst_key)
        report: list = []
        moved = 0
        skipped: list = []
        for scenario_key in todo:
            scenario = registry.get(scenario_key)
            if not supports(dst_key, scenario_key):
                skipped.append(scenario.name)
                continue
            params = self.store.get((src_key, scenario_key))
            if params is None:
                params = {p.key: p.default for p in scenario.params}
            new_params, pairs = convert.convert_params(
                params, scenario, src_key, dst_key)
            self.store[(dst_key, scenario_key)] = new_params
            moved += 1
            for pair in pairs:
                if pair not in report:
                    report.append(pair)
        return moved, report, skipped

