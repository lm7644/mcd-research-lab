"""麦当劳中国 MCP 客户端（零依赖，仅标准库）。

协议要点（2026-10 实测）：
- Streamable HTTP，单端点；initialize 成功后响应头带回 Mcp-Session-Id，后续请求需携带
- 响应为 JSON 或 SSE（data: 行），notification 类消息返回 202 空 body
- 工具返回的 text = 官方 prompt 指引 + 内嵌业务 JSON（从首个 {"success" 起，用 raw_decode 截取）
- 限流 600 次/分钟/Token，429 时指数退避重试
- 价格口径：query-meals 的 currentPrice 单位为元（字符串）；calculate-price 与
  modification.price 单位为分（整数）
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

DEFAULT_URL = "https://mcp.mcd.cn/mcp-servers/mcd-mcp"


class McpError(RuntimeError):
    pass


class McpClient:
    def __init__(self, token=None, url=None):
        self.token = token or os.environ.get("MCD_MCP_TOKEN")
        if not self.token:
            raise McpError("缺少 MCD_MCP_TOKEN（在 https://open.mcd.cn/mcp 控制台申请）")
        self.url = url or os.environ.get("MCD_MCP_URL", DEFAULT_URL)
        self.session_id = None
        self._id = 0
        info = self._rpc("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "mcd-research-lab", "version": "0.1.0"},
        })
        if "error" in info:
            raise McpError(f"initialize 失败: {info['error']}")
        self._rpc("notifications/initialized", notify=True)

    def _headers(self):
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self.token}",
        }
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        return h

    def _rpc(self, method, params=None, notify=False):
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            self._id += 1
            body["id"] = self._id
        raw = ""
        for attempt in range(5):
            try:
                req = urllib.request.Request(
                    self.url, data=json.dumps(body).encode("utf-8"),
                    headers=self._headers())
                with urllib.request.urlopen(req, timeout=60) as r:
                    if self.session_id is None:
                        self.session_id = r.headers.get("Mcp-Session-Id")
                    raw = r.read().decode("utf-8")
                break
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503) and attempt < 4:
                    time.sleep(2 ** attempt)
                    continue
                raise McpError(f"{method} HTTP {e.code}: {e.read().decode('utf-8')[:200]}")
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                # 网络层瞬断（连接超时/被重置/DNS 抖动）与 429/5xx 同路径退避重试：
                # 2026-11-07 CI 即因 connect timed out（60s）一次未重试而整条流水线失败。
                if attempt < 4:
                    time.sleep(2 ** attempt)
                    continue
                raise McpError(
                    f"{method} 网络错误（重试 5 次仍失败）: {type(e).__name__}: {e}")
        if not raw.strip():
            return {}
        for line in raw.splitlines():
            if line.startswith("data:"):
                try:
                    return json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"error": {"message": raw[:200]}}

    def call(self, name, **arguments):
        """调用工具，返回原始 text（可能含 prompt 指引 + 内嵌 JSON）。"""
        r = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if "error" in r:
            raise McpError(f"{name}: {r['error'].get('message', r['error'])}")
        result = r.get("result", {})
        if result.get("isError"):
            raise McpError(f"{name}: {result}")
        return "".join(c.get("text", "") for c in result.get("content", [])
                       if c.get("type") == "text")

    # 业务层瞬时限流文案（HTTP 200 但 success=false）：与传输层 429 同等退避重试。
    # 2026-12-06 实测 query-meals 返回「太火爆了，请稍后再试」导致整条管道失败。
    TRANSIENT_BIZ = ("太火爆", "请稍后再试", "稍后重试", "系统繁忙", "请求过于频繁")

    def call_json(self, name, **arguments):
        """调用工具并提取内嵌业务 JSON；业务级限流按指数退避重试。"""
        for attempt in range(3):
            text = self.call(name, **arguments)
            m = re.search(r'\{"success"', text)
            if not m:
                raise McpError(f"{name}: 未找到 JSON 载荷: {text[:120]}")
            obj, _ = json.JSONDecoder().raw_decode(text[m.start():])
            if obj.get("success", True):
                return obj
            msg = str(obj.get("message", obj))
            if attempt < 2 and any(k in msg for k in self.TRANSIENT_BIZ):
                time.sleep(2 ** (attempt + 1))  # 2s、4s
                continue
            raise McpError(f"{name}: {msg}")
        raise McpError(f"{name}: 重试后仍失败")

    # ---- 常用封装 ----

    def menu(self, store_code):
        j = self.call_json("query-meals", storeCode=store_code,
                           orderType=1, beType=1)
        d = j["data"]
        return d["categories"], d["meals"]

    def meal_detail(self, store_code, code):
        j = self.call_json("query-meal-detail", storeCode=store_code,
                           orderType=1, beType=1, code=code)
        return j.get("data") or {}

    def calculate_price(self, store_code, items):
        """items: [{productCode, quantity, ...}]，返回价格单位为分。"""
        j = self.call_json("calculate-price", storeCode=store_code,
                           orderType=1, beType=1, items=items)
        return j.get("data") or {}

    def nearby_store(self, city, keyword):
        text = self.call("query-nearby-stores", beType=1, searchType=2,
                         city=city, keyword=keyword)
        m = re.search(r'\{"success"', text)
        if not m:  # 无匹配门店时接口可能返回纯文本，避免 AttributeError
            raise McpError(f"query-nearby-stores: 未找到门店数据: {text[:120]}")
        obj, _ = json.JSONDecoder().raw_decode(text[m.start():])
        return obj["data"][0] if obj.get("data") else {}
