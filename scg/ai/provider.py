"""传输层：唯一会发网络请求的地方。

只实现一种协议
-------------
OpenAI 的 ``/chat/completions`` 事实上已经成了行业接口。DeepSeek、通义、
智谱、月之暗面、vLLM、ollama 全都提供兼容实现，区别只在 ``base_url``
和 ``model`` 两个字符串。写一个类 + 可配置地址，覆盖全部，
换供应商不用改代码、不用发版。

为什么用 urllib 而不是 requests
------------------------------
这个项目打包成 11 MB 单文件，卖点是双击即用、不装环境。多引入一个
第三方库就会多一层 PyInstaller 的隐式依赖风险，而我们要的只是
「POST 一段 json，逐行读回响应」这一件事，标准库够用。

本模块不做的事
-------------
不碰 Tkinter，不碰 registry，不拼业务提示词。它只认 messages 进、
文本出。这样 ``tools/ai_test.py`` 可以在没有界面、没有网络的情况下
用假响应测完整个解析链路。
"""
from __future__ import annotations

import dataclasses
import io
import json
import re
import socket
import time
import urllib.error
import urllib.request

from .. import __version__
from .config import (OVERALL_DEADLINE, PROBE_TIMEOUT, AIConfig,
                     check_base_url)

#: 有些网关会拦空 UA，带一个正常的
_USER_AGENT = f"YangSwitchKit/{__version__} (+https://github.com/Yang-afk825)"

#: 错误码 → 给用户看的一句话。顺序无关，按 code 取。
_MESSAGES = {
    "not_configured": "还没配置接口地址或模型名，当前是纯离线模式",
    "network": "连不上服务器，检查网络或接口地址",
    "timeout": "服务器没有在限定时间内响应，可以重试",
    "auth": "密钥无效或已失效，去设置里重新填",
    "rate_limit": "请求太频繁或余额不足，稍后再试",
    "bad_request": "服务端拒绝了请求，多半是模型名写错了",
    "server": "服务端出错，不是你的问题，稍后重试",
    "bad_format": "模型没有按要求返回结构化的内容",
    "web_unavailable": "当前版本没有可用的联网组件",
    "cancelled": "已取消本次请求",
    "insecure_url": "接口地址不安全，已被拒绝",
}


class AIError(Exception):
    """一次 AI 调用失败。``code`` 给程序判断，``message`` 直接给用户看。"""

    def __init__(self, code: str, message: str = "", raw: str = ""):
        self.code = code
        self.raw = raw
        super().__init__(message or _MESSAGES.get(code, "调用失败"))

    def user_message(self) -> str:
        return str(self) or _MESSAGES.get(self.code, "调用失败")


def extract_json(text: str):
    """从模型回复里抠出 JSON。

    模型很少老老实实只吐一段 json：常见的是套一层 ```json 围栏、
    前面加一句「好的，解析结果如下：」、或者在末尾再补一句解释。
    三种都兜住，兜不住抛 bad_format 并把原文带上，让用户自己判断。
    """
    body = (text or "").strip()
    if not body:
        raise AIError("bad_format", "模型返回了空内容", text)

    fenced = re.search(r"```(?:json|JSON)?\s*(.+?)```", body, re.S)
    if fenced:
        body = fenced.group(1).strip()

    try:
        return json.loads(body)
    except Exception:  # noqa: BLE001
        pass

    start, end = body.find("{"), body.rfind("}")
    if 0 <= start < end:
        try:
            return json.loads(body[start:end + 1])
        except Exception:  # noqa: BLE001
            pass

    raise AIError("bad_format", "模型返回的不是合法 JSON，原文已保留", text)


class Provider:
    """一次请求一个实例，不要跨线程复用。

    ``on_chunk`` 会在**调用方所在线程**里被反复调用（也就是 worker 线程）。
    它只应该做「把文本塞进队列」这种动作，绝不能碰任何界面控件。
    """

    def __init__(self, cfg: AIConfig, on_chunk=None, should_cancel=None):
        self.cfg = cfg
        self.on_chunk = on_chunk
        self.last_raw = ""      # 上一次的完整响应原文，排查用
        #: 返回 True 表示用户已经点了取消；在发起前和每读到一个流片段时检查
        self.should_cancel = should_cancel
        self.last_usage = {}    # 最近一次请求的 usage（服务端返回时才有）
        self.usage_total = {}   # 本次 Provider 实例所有请求累计的 usage

    # ------------------------------------------------------------------
    # 取消 / 用量
    # ------------------------------------------------------------------

    def _check_cancel(self) -> None:
        should_cancel = getattr(self, "should_cancel", None)
        if should_cancel is not None and should_cancel():
            raise AIError("cancelled")

    def _record_usage(self, data) -> None:
        """服务端返回 usage 时记录；没返回就什么都不做（不伪造 token 数）。"""
        usage = data.get("usage") if isinstance(data, dict) else None
        if not isinstance(usage, dict):
            return
        clean = {k: int(v) for k, v in usage.items()
                 if isinstance(v, (int, float)) and not isinstance(v, bool)}
        if not clean:
            return
        if not hasattr(self, "last_usage"):
            self.last_usage = {}
        if not hasattr(self, "usage_total"):
            self.usage_total = {}
        self.last_usage = dict(clean)
        for k, v in clean.items():
            self.usage_total[k] = self.usage_total.get(k, 0) + v

    # ------------------------------------------------------------------
    # 对外
    # ------------------------------------------------------------------

    def chat(self, messages: list, want_json: bool = True) -> str:
        """发一轮对话，返回模型输出的完整文本。"""
        if not self.cfg.ready():
            raise AIError("not_configured")

        try:
            return self._post(messages, want_json)
        except AIError as exc:
            # 部分服务端不认 response_format，400 且提到这个字段时去掉重试一次。
            # 这不是「自动重试」——自动重试是指超时/限流后重发，那是替用户烧钱；
            # 这里是一次协议兼容性降级，只发生一次，且只在明确是这个原因时。
            low = (exc.raw or "").lower()
            if (want_json and exc.code == "bad_request"
                    and ("response_format" in low or "json_object" in low)):
                return self._post(messages, False)
            raise

    def test(self) -> str:
        """连通性 + 鉴权测试。返回一句模型输出（可能为空串）。

        判成功的标准是 **HTTP 200 且响应能解析成 JSON**，不是「模型吐字了」。
        早先这里只要 1 个 token，结果 ollama 和一部分模型在 ``max_tokens=1``
        时返回的 content 是空的（预算被 role 或换行吃掉），配置全对却报
        「服务端返回了空响应」——这正是用户反馈的那类假失败。
        """
        messages = [{"role": "user", "content": "ping"}]
        return self._post(messages, False, max_tokens=8)

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _payload(self, messages: list, want_json: bool, max_tokens: int) -> dict:
        body = {
            "model": self.cfg.model,
            "messages": messages,
            # 这是参数抽取任务，不是创作。温度高只会让它在端口号上瞎编。
            "temperature": 0.1,
            "max_tokens": max_tokens,
            "stream": bool(self.cfg.stream),
        }
        if want_json:
            body["response_format"] = {"type": "json_object"}
        return body

    def _request(self, payload: bytes) -> urllib.request.Request:
        """拼请求。单独拆出来是为了能离线断言「空密钥不发 Authorization」。"""
        headers = {
            "Content-Type": "application/json",
            "User-Agent": _USER_AGENT,
            # 明确要求不压缩：省掉一层 gzip 解包，也避免个别网关强制压缩
            "Accept-Encoding": "identity",
            "Accept": "text/event-stream" if self.cfg.stream else "application/json",
        }
        # 本地 ollama 不认密钥，也不该收到一个空的 Bearer 头：
        # 有的网关（nginx auth_request、one-api 转发）看到空值直接 401/403
        if self.cfg.key:
            headers["Authorization"] = f"Bearer {self.cfg.key}"

        return urllib.request.Request(
            self.cfg.endpoint(), data=payload, method="POST", headers=headers)

    def _post(self, messages: list, want_json: bool, max_tokens: int = 1200) -> str:
        # 传输层再挡一次：配置文件可能被手改成 http:// 公网地址，
        # 密钥和配置内容不能明文发出去（设置弹窗保存时已经拦了一道）
        url_err = check_base_url(self.cfg.base_url, self.cfg.key)
        if url_err:
            raise AIError("insecure_url", url_err)
        self._check_cancel()
        self.last_usage = {}
        payload = json.dumps(self._payload(messages, want_json, max_tokens),
                             ensure_ascii=False).encode("utf-8")
        req = self._request(payload)

        deadline = time.monotonic() + OVERALL_DEADLINE
        try:
            with urllib.request.urlopen(req, timeout=self.cfg.timeout) as resp:
                self._check_cancel()
                if self.cfg.stream:
                    text = self._read_stream(resp, deadline)
                else:
                    text = self._read_plain(resp)
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc) from None
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, socket.timeout):
                raise AIError("timeout") from None
            raise AIError("network", f"连不上服务器：{reason}") from None
        except (socket.timeout, TimeoutError):
            raise AIError("timeout") from None
        except AIError:
            raise
        except Exception as exc:  # noqa: BLE001 —— 读流过程中断、解码失败等
            raise AIError("network", f"请求中断：{exc}") from None

        self.last_raw = text
        return text

    def _read_plain(self, resp) -> str:
        raw = resp.read()
        body = raw.decode("utf-8", "replace")
        # 个别网关会无视 stream=false 照样回 SSE，按流再解一次
        if body.lstrip().startswith(("data:", "event:")):
            return self._read_stream(io.BytesIO(raw), time.monotonic() + OVERALL_DEADLINE)
        try:
            data = json.loads(body)
        except Exception:  # noqa: BLE001
            raise AIError("bad_format", "服务端返回的不是 JSON", body[:800]) from None
        self._record_usage(data)
        return self._content_of(data, body)

    def _read_stream(self, resp, deadline: float) -> str:
        """逐行读 SSE。

        只做展示用的增量回调，最终结果仍然是拼起来的完整文本——
        不做增量 JSON 解析。模型的 json 可能在第 200 个字才闭合，
        边收边解析只会带来一堆半截状态。

        有些网关会忽略 ``stream`` 参数、直接返回一整段普通 JSON。
        所以非 ``data:`` 开头的行不直接丢，收起来做兜底解析。
        """
        parts: list = []
        plain: list = []

        for raw in resp:
            self._check_cancel()
            if time.monotonic() > deadline:
                raise AIError("timeout", f"响应超过 {OVERALL_DEADLINE} 秒，已中断")
            line = raw.decode("utf-8", "replace").strip()
            if not line or line.startswith(":"):
                continue
            if not line.startswith("data:"):
                # 网关忽略了 stream，或者在 SSE 之前先吐了一行纯 json 错误体
                if line.startswith("{"):
                    plain.append(line)
                continue

            payload = line[5:].strip()      # 注意 data: 后面可能有也可能没有空格
            if payload == "[DONE]":
                break
            if not payload:
                continue

            try:
                chunk = json.loads(payload)
            except Exception:  # noqa: BLE001
                continue                    # 单条坏片段不该让整次请求失败

            if isinstance(chunk, dict):
                if chunk.get("base_resp"):
                    self._raise_vendor_error(chunk, payload)
                self._record_usage(chunk)   # usage 可能在 choices 为空的最后一帧

            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            piece = delta.get("content") or ""
            if piece:
                parts.append(piece)
                if self.on_chunk is not None:
                    self.on_chunk(piece)
            if choices[0].get("finish_reason"):
                # 不在这里 break：有的网关在结束帧后还会补一帧 choices=[] 的
                # usage，再跟一行 [DONE]；读到头才能把用量记下来
                continue

        text = "".join(parts)
        if text.strip():
            return text

        # 兜底：压根没有 SSE 帧，按普通 JSON 处理
        if plain:
            body = "".join(plain)
            try:
                data = json.loads(body)
                self._record_usage(data)
                return self._content_of(data, body)
            except AIError:
                raise
            except Exception:  # noqa: BLE001
                raise AIError("bad_format", "服务端返回的内容无法解析", body[:800]) from None

        raise AIError("bad_format",
                      f"服务端返回了空响应（{self.cfg.endpoint()}）", text)

    def _content_of(self, data: dict, raw: str) -> str:
        if isinstance(data, dict):
            self._raise_vendor_error(data, raw)
        try:
            return data["choices"][0]["message"]["content"] or ""
        except Exception:  # noqa: BLE001
            # MiniMax 旧版：{"reply": "…", "choices": [{"messages": [{"content": "…"}]}]}
            if isinstance(data, dict):
                if isinstance(data.get("reply"), str):
                    return data["reply"]
                try:
                    return data["choices"][0]["messages"][0]["content"] or ""
                except Exception:  # noqa: BLE001
                    pass
            err = ""
            if isinstance(data, dict):
                err = data.get("error")
                if isinstance(err, dict):
                    err = err.get("message") or ""
                err = str(err or data.get("message") or "")
            raise AIError(*self._classify_text(err), raw[:800]) from None

    def _raise_vendor_error(self, data: dict, raw: str) -> None:
        """认几家「HTTP 200 但在 body 里报错」的实现。

        MiniMax 旧版接口就是典型：鉴权失败返回 200，错误码藏在
        ``base_resp.status_code`` 里。只认 HTTP 状态码的话，密钥填错
        会被报成「响应里没有可用的内容」，用户根本想不到去查密钥。
        """
        resp = data.get("base_resp")
        if not isinstance(resp, dict):
            return
        code = resp.get("status_code")
        if not isinstance(code, int) or code == 0:
            return

        msg = str(resp.get("status_msg") or "").strip()
        kind = {1002: "rate_limit", 1004: "auth", 1008: "rate_limit",
                1013: "server", 2013: "bad_request"}.get(code, "server")
        base = _MESSAGES.get(kind, "调用失败")
        detail = f"错误码 {code}" + (f"：{msg}" if msg else "")
        raise AIError(kind, f"{base}（{detail}）", raw[:800])

    @staticmethod
    def _classify_text(detail: str) -> tuple:
        """按服务端的错误文案判断类别，返回 (code, 提示语)。"""
        low = (detail or "").lower()
        if "not found" in low and ("pull" in low or "model" in low):
            return ("bad_request",
                    f"这个模型不在这台机器上：{detail}。"
                    "本地模型要先 ollama pull 一次")
        if "invalid api key" in low or "unauthorized" in low or "authentication" in low:
            return ("auth", f"密钥无效或已失效：{detail}")
        return ("bad_format", detail or "响应里没有可用的内容")

    def _http_error(self, exc: urllib.error.HTTPError) -> AIError:
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""

        detail = ""
        parsed = None
        try:
            parsed = json.loads(body)
            err = parsed.get("error")
            if isinstance(err, dict):
                detail = err.get("message") or ""
            else:
                detail = err or parsed.get("message") or ""
        except Exception:  # noqa: BLE001
            detail = body[:200].strip()

        # 有些实现连 4xx/5xx 也把错误码放在 base_resp 里，先按它判
        if isinstance(parsed, dict):
            try:
                self._raise_vendor_error(parsed, body)
            except AIError as exc:
                return exc

        if exc.code == 404:
            # ollama 的「模型没下载」也是 404，别一律推给地址写错
            hint = detail or body[:200]
            if "model" in hint.lower() and ("not found" in hint.lower()
                                            or "pull" in hint.lower()):
                return AIError(*self._classify_text(hint), raw=body[:800])
            return AIError(
                "bad_request",
                f"找不到这个接口（HTTP 404）：{self.cfg.endpoint()}。"
                "地址多半少写了 /v1，或者把完整接口地址又填了一次",
                raw=body[:800])

        code = {401: "auth", 403: "auth", 429: "rate_limit"}.get(exc.code, "")
        if not code:
            code = "bad_request" if 400 <= exc.code < 500 else "server"

        base = _MESSAGES.get(code, "调用失败")
        msg = f"{base}（HTTP {exc.code}）" + (f"：{detail}" if detail else "")
        return AIError(code, msg, raw=body[:800])


def probe(cfg: AIConfig) -> tuple:
    """设置页的「测试连接」。返回 (成功与否, 一句话)。不抛异常。

    测试用的是**自己的一份配置**：强制非流式、放宽超时。
    流式只影响展示，测它没有意义；而本地 ollama 加载模型的时间
    远超日常请求的超时设置，不改这一项就必然误报。
    """
    trial = dataclasses.replace(cfg, stream=False,
                                timeout=max(cfg.timeout, PROBE_TIMEOUT))
    try:
        Provider(trial).test()
    except AIError as exc:
        return False, exc.user_message()
    except Exception as exc:  # noqa: BLE001
        return False, f"测试失败：{exc}"
    return True, f"连通正常，模型 {cfg.model}"
