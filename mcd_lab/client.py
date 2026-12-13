"""麦当劳中国 MCP 客户端（零依赖，仅标准库）。

协议要点（2026-10 实测）：
- Streamable HTTP，单端点；initialize 成功后响应头带回 Mcp-Session-Id，后续请求需携带
- 响应为 JSON 或 SSE（data: 行），notification 类消息返回 202 空 body
- 工具返回的 text = 官方 prompt 指引 + 内嵌业务 JSON。旧版为紧凑 {"success" 锚点；
  2026-12-10 起网关改版为「# API Response Information」markdown 包装（JSON 入代码块、
  可能美化缩进/键序变化），提取器按 代码块→旧锚点→全文扫描→structuredContent 多级兜底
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
        return self._call_result(name, arguments)[0]

    def _call_result(self, name, arguments):
        """返回 (拼装 text, structuredContent)。structuredContent 为 MCP 标准
        结构化结果字段（2025-06-18 规范），服务端若提供则作为最可靠的载荷来源。"""
        r = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if "error" in r:
            raise McpError(f"{name}: {r['error'].get('message', r['error'])}")
        result = r.get("result", {})
        if result.get("isError"):
            raise McpError(f"{name}: {result}")
        text = "".join(c.get("text", "") for c in result.get("content", [])
                       if c.get("type") == "text")
        return text, result.get("structuredContent")

    # 业务层瞬时限流文案（HTTP 200 但 success=false）：与传输层 429 同等退避重试。
    # 2026-12-06 实测 query-meals 返回「太火爆了，请稍后再试」导致整条管道失败。
    TRANSIENT_BIZ = ("太火爆", "请稍后再试", "稍后重试", "系统繁忙", "请求过于频繁")

    # ---- 内嵌业务 JSON 提取（多级兜底） ----
    # 2026-12-10~13 连续 4 天 CI 失败：官方网关无公告改版，query-meals 返回
    # 「# API Response Information …」markdown 包装，旧版紧凑 {"success" 锚点失配。
    # 提取顺序：① 旧版紧凑锚点（保持既定口径）→ ② markdown 代码块内 JSON
    # → ③ 全文逐 '{' 扫描含 success 键的对象 → ④ structuredContent（调用侧兜底）。

    _FENCE_RE = re.compile(r"```[a-zA-Z0-9_-]*[ \t]*\r?\n(.*?)```", re.DOTALL)

    @staticmethod
    def _is_schema(obj):
        """JSON Schema 结构示例（包装说明里的「响应结构」围栏），非业务载荷。"""
        return obj.get("type") == "object" and "properties" in obj

    @classmethod
    def _extract_payload(cls, text):
        """从工具返回 text 中提取业务 JSON 对象；找不到返回 None。

        顺序：① markdown 代码块（新版包装，跳过 Schema 示例）→ ② 旧版紧凑
        {"success" 锚点 → ③ 全文扫描含 success 键对象（跳过 Schema）
        → ③b 含 data 键围栏兜底（网关剥壳场景）。
        """
        # ① markdown 代码块：新版包装把 JSON 放进 ```json 围栏（可能美化缩进）。
        # 说明里可能先出现「响应结构示例」围栏（JSON Schema，properties 内也有
        # success/data 字样）——显式跳过，不能只按子串匹配。
        fences = []
        for block in cls._FENCE_RE.findall(text):
            block = block.strip()
            if not block.startswith("{"):
                continue
            try:
                obj = json.loads(block)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict) or cls._is_schema(obj):
                continue
            fences.append(obj)
        for obj in fences:
            if "success" in obj:
                return obj
        # ② 旧版口径：首个紧凑 {"success"（含 {"success":false 的限流文案）。
        # 置于围栏之后：Schema 示例文本里的 {"success" 子串不得抢在真实载荷前。
        m = re.search(r'\{"success"', text)
        if m:
            try:
                obj, _ = json.JSONDecoder().raw_decode(text[m.start():])
                if isinstance(obj, dict) and not cls._is_schema(obj):
                    return obj
            except json.JSONDecodeError:
                pass
        # ③ 全文扫描：任意位置的 JSON 对象（键序/空格不再假设），取首个含 success 键者
        decoder = json.JSONDecoder()
        for m in re.finditer(r"\{", text):
            try:
                obj, _ = decoder.raw_decode(text[m.start():])
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and "success" in obj \
                    and not cls._is_schema(obj):
                return obj
        # ③b 网关若剥掉 success 外壳：退而取首个含 data 键的围栏对象
        for obj in fences:
            if "data" in obj:
                return obj
        return None

    def call_json(self, name, **arguments):
        """调用工具并提取内嵌业务 JSON；业务级限流按指数退避重试。"""
        for attempt in range(3):
            text, structured = self._call_result(name, arguments)
            obj = self._extract_payload(text)
            if obj is None and isinstance(structured, dict) \
                    and "success" in structured:
                obj = structured  # ④ 服务端结构化结果兜底
            if obj is None:
                # 诊断文本加长到 400 字符：2026-12 事故中 120 字符只够看到包装头，
                # 不足以判断载荷形态，排查多花了一轮 CI。
                raise McpError(f"{name}: 未找到 JSON 载荷: {text[:400]}")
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
        try:
            obj = self.call_json("query-nearby-stores", beType=1, searchType=2,
                                 city=city, keyword=keyword)
        except McpError as e:
            # 无匹配门店时接口可能返回纯文本：保持原「未找到门店数据」提示口径
            raise McpError(str(e).replace("未找到 JSON 载荷", "未找到门店数据"))
        return obj["data"][0] if obj.get("data") else {}
