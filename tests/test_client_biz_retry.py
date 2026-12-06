"""业务级限流重试回归测试（call_json TRANSIENT_BIZ）。

背景：2026-12-06 query-meals 返回 HTTP 200 + success=false「太火爆了，请稍后再试」，
传输层重试覆盖不到业务层错误，整条管道失败。修复后按 2s/4s 退避重试最多 3 次。
"""
import unittest
from unittest import mock

from mcd_lab.client import McpClient, McpError

from test_client_retry import INIT_OK, FakeResponse, ScriptedHTTP, rpc_result

BUSY = '官方指引… {"success": false, "message": "太火爆了，请稍后再试"}'
OK = '官方指引… {"success": true, "data": {"x": 1}}'
FATAL = '官方指引… {"success": false, "message": "门店不存在"}'


def make_client(http):
    with mock.patch("urllib.request.urlopen", http), \
         mock.patch("mcd_lab.client.time.sleep"):
        return McpClient(token="test-token")


class BizRetryTest(unittest.TestCase):
    def test_busy_then_success(self):
        """业务限流一次后重试成功，退避 2s。"""
        http = ScriptedHTTP([INIT_OK, FakeResponse(b""),
                             rpc_result(BUSY, 2), rpc_result(OK, 3)])
        c = make_client(http)
        with mock.patch("urllib.request.urlopen", http), \
             mock.patch("mcd_lab.client.time.sleep") as sl:
            obj = c.call_json("query-meals", storeCode="1")
        self.assertEqual(obj["data"], {"x": 1})
        sl.assert_called_once_with(2)

    def test_busy_three_times_raises(self):
        """连续 3 次业务限流 → 抛错（退避 2s、4s）。"""
        http = ScriptedHTTP([INIT_OK, FakeResponse(b""),
                             rpc_result(BUSY, 2), rpc_result(BUSY, 3), rpc_result(BUSY, 4)])
        c = make_client(http)
        with mock.patch("urllib.request.urlopen", http), \
             mock.patch("mcd_lab.client.time.sleep") as sl:
            with self.assertRaises(McpError):
                c.call_json("query-meals", storeCode="1")
        self.assertEqual([x.args[0] for x in sl.call_args_list], [2, 4])

    def test_fatal_no_retry(self):
        """非瞬时业务错误（门店不存在）不重试，立即抛错。"""
        http = ScriptedHTTP([INIT_OK, FakeResponse(b""), rpc_result(FATAL, 2)])
        c = make_client(http)
        with mock.patch("urllib.request.urlopen", http), \
             mock.patch("mcd_lab.client.time.sleep") as sl:
            with self.assertRaises(McpError):
                c.call_json("query-meals", storeCode="1")
        sl.assert_not_called()


if __name__ == "__main__":
    unittest.main()