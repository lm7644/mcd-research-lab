"""新版网关包装格式回归测试（2026-12-10~13 CI 连续失败事故）。

事故：官方 MCP 网关无公告改版，query-meals 返回
「# API Response Information …」markdown 包装，旧版紧凑 {"success" 锚点
失配 → McpError: 未找到 JSON 载荷 → 整条管道连续 4 天失败。

修复后提取顺序（client._extract_payload）：
① 旧版紧凑锚点 → ② markdown 代码块（跳过响应结构示例围栏）
→ ③ 全文扫描含 success 键对象 → ③b 含 data 键围栏兜底
→ ④ structuredContent（call_json 调用侧兜底）。

全部用例经 ScriptedHTTP 模拟传输层，无真实网络请求。
"""
import json
import os
import unittest
from unittest import mock

from mcd_lab.client import McpClient, McpError

from test_client_retry import (INIT_OK, NOTIFY_202, FakeResponse,
                               ScriptedHTTP, rpc_result)

# ---- 事故日志逐字还原的新版包装头（CI log 2026-12-13 前 120 字符） ----

WRAPPER_HEAD = (
    "# API Response Information\n\n"
    "Below is the response from an API call. To help you understand the data, "
    "I've provided:\n\n1. "
)

SCHEMA_FENCE = (
    "The response structure (JSON Schema):\n\n"
    "```json\n"
    '{"type": "object", "properties": {"success": {"type": "boolean"},'
    ' "data": {"type": "object"}}}\n'
    "```\n\n"
)

MENU_PAYLOAD = json.dumps({
    "success": True,
    "data": {
        "categories": [{"name": "人气热卖", "meals": []}],
        "meals": {"9900005456": {"name": "麦辣鸡腿汉堡三件套",
                                 "currentPrice": "33.5"}},
    },
}, ensure_ascii=False)


def wrapped(body_json, pretty=False, with_schema=True, lang="json"):
    """构造新版包装：说明文字 +（可选）结构示例围栏 + 真实响应围栏。"""
    payload = json.dumps(json.loads(body_json), ensure_ascii=False,
                         indent=2) if pretty else body_json
    head = WRAPPER_HEAD + ("2. The response structure.\n3. The actual response.\n\n"
                           if with_schema else "2. The actual response.\n\n")
    schema = SCHEMA_FENCE if with_schema else ""
    return head + schema + "The actual response:\n\n```%s\n%s\n```\n" % (
        lang, payload)


class _WrappedBase(unittest.TestCase):
    def setUp(self):
        env_patch = mock.patch.dict(os.environ)
        env_patch.start()
        os.environ.pop("MCD_MCP_TOKEN", None)
        os.environ.pop("MCD_MCP_URL", None)
        self.addCleanup(env_patch.stop)
        sleep_patch = mock.patch("time.sleep")
        self.sleep = sleep_patch.start()
        self.addCleanup(sleep_patch.stop)
        self.http = ScriptedHTTP([INIT_OK, NOTIFY_202])
        http_patch = mock.patch("urllib.request.urlopen", new=self.http)
        http_patch.start()
        self.addCleanup(http_patch.stop)
        self.client = McpClient(token="test-token")


class WrappedPayloadTest(_WrappedBase):
    """新版 markdown 包装的各级提取路径。"""

    def test_incident_format_compact_json_in_fence(self):
        # 事故最小还原：包装头 + ```json 紧凑载荷（无结构示例）
        self.http.queue(rpc_result(wrapped(MENU_PAYLOAD, with_schema=False)))
        categories, meals = self.client.menu("1450713")
        self.assertEqual(categories[0]["name"], "人气热卖")
        self.assertEqual(meals["9900005456"]["currentPrice"], "33.5")

    def test_pretty_printed_json_in_fence(self):
        # 美化缩进：'{ "success"' 带空格，旧锚点必失配，代码块路径接住
        self.http.queue(rpc_result(wrapped(MENU_PAYLOAD, pretty=True)))
        _, meals = self.client.menu("1450713")
        self.assertIn("9900005456", meals)

    def test_schema_fence_skipped_real_response_wins(self):
        # 结构示例围栏（JSON Schema）在前：不得误当业务载荷
        self.http.queue(rpc_result(wrapped(MENU_PAYLOAD, pretty=True,
                                           with_schema=True)))
        obj = self.client.call_json("query-meals", storeCode="1450713")
        self.assertTrue(obj["success"])
        self.assertIn("meals", obj["data"])

    def test_reordered_keys_full_text_scan(self):
        # 键序变化（success 不在首位）且无围栏：全文扫描路径
        text = WRAPPER_HEAD + '2. The actual response.\n\n' + \
            '{"code": 200, "data": {"meals": {}}, "success": true}\n'
        self.http.queue(rpc_result(text))
        obj = self.client.call_json("query-meals", storeCode="1450713")
        self.assertTrue(obj["success"])

    def test_fence_without_lang_tag(self):
        self.http.queue(rpc_result(wrapped(MENU_PAYLOAD, lang="")))
        _, meals = self.client.menu("1450713")
        self.assertIn("9900005456", meals)

    def test_success_envelope_stripped_data_fence(self):
        # 网关剥掉 success 外壳、只给 data：③b 兜底
        body = json.dumps({"data": {"categories": [], "meals": {}}},
                          ensure_ascii=False)
        self.http.queue(rpc_result(wrapped(body, with_schema=True)))
        obj = self.client.call_json("query-meals", storeCode="1450713")
        self.assertIn("data", obj)

    def test_busy_message_in_wrapped_fence_retried(self):
        # 新包装下的业务限流：仍走 TRANSIENT_BIZ 退避重试
        busy = json.dumps({"success": False, "message": "太火爆了，请稍后再试"},
                          ensure_ascii=False)
        ok = json.dumps({"success": True, "data": {"x": 1}}, ensure_ascii=False)
        self.http.queue(rpc_result(wrapped(busy)), rpc_result(wrapped(ok)))
        obj = self.client.call_json("query-meals", storeCode="1450713")
        self.assertEqual(obj["data"], {"x": 1})
        self.assertEqual(self.sleep.call_args_list, [mock.call(2)])

    def test_structured_content_fallback(self):
        # text 是纯说明无 JSON：structuredContent 兜底
        body = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {
            "content": [{"type": "text", "text": WRAPPER_HEAD + "2. done."}],
            "structuredContent": {"success": True, "data": {"x": 7}},
        }}, ensure_ascii=False)
        self.http.queue(FakeResponse(body))
        obj = self.client.call_json("query-meals", storeCode="1450713")
        self.assertEqual(obj["data"], {"x": 7})

    def test_no_payload_anywhere_still_raises(self):
        # 纯错误文本：多级兜底后仍无载荷 → 保持「未找到 JSON 载荷」报错口径
        self.http.queue(rpc_result(WRAPPER_HEAD + "2. 服务器开小差了。"))
        with self.assertRaisesRegex(McpError, "未找到 JSON 载荷"):
            self.client.call_json("query-meals", storeCode="1450713")

    def test_nearby_store_wrapped_and_plain_text(self):
        stores = json.dumps({"success": True, "data": [
            {"storeCode": "1450713", "storeName": "丽江店"}]},
            ensure_ascii=False)
        self.http.queue(rpc_result(wrapped(stores)))
        self.assertEqual(self.client.nearby_store("丽江", "万达")["storeName"],
                         "丽江店")
        self.http.queue(rpc_result("未找到符合条件的门店"))
        with self.assertRaisesRegex(McpError, "未找到门店数据"):
            self.client.nearby_store("丽江", "不存在")


if __name__ == "__main__":
    unittest.main()
