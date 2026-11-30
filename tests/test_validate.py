"""validate 回归测试：基准选择、单分类缺失放行、时段判定。

事故背景（2026-11-15 ~ 11-29）：官方下架「蘸酱炸鸡」分类后，
旧逻辑把「昨日有的分类今日缺失」一律判为采集不全，连续 15 天跳过发布且无告警。
修复后：基准取最近一次成功发布的快照；单分类缺失降级为告警放行；
≥2 个分类缺失或整类归零仍判采集不全。
"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mcd_lab import clock, validate


def make_snap(categories, meals_n=100, coupons=9, points=48, calendar=25,
              server_time="2026-11-29T11:00:00.000"):
    return {
        "storeCode": "1450713",
        "serverTime": server_time,
        "capturedAt": server_time,
        "categories": [{"name": c, "meals": []} for c in categories],
        "meals": {f"code{i}": {"name": f"餐品{i}", "currentPrice": "10.0"}
                  for i in range(meals_n)},
        "couponPool": [{"title": f"券{i}", "status": "可领"} for i in range(coupons)],
        "pointsProducts": [{"spuId": i, "spuName": f"商品{i}", "point": 100}
                           for i in range(points)],
        "campaignCalendar": [{"date": "2026年11月29日", "title": f"活动{i}"}
                             for i in range(calendar)],
    }


class ValidateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "data" / "snapshots").mkdir(parents=True)
        self._root_patch = mock.patch.object(validate, "ROOT", self.root)
        self._root_patch.start()
        self.addCleanup(self._root_patch.stop)
        # 默认无 git 基准（回退磁盘倒数第二份）；需要的用例单独覆盖
        self._pub_patch = mock.patch.object(validate, "last_published_snapshot",
                                            return_value=None)
        self._pub_patch.start()
        self.addCleanup(self._pub_patch.stop)

    def write_snap(self, date, snap):
        p = self.root / "data" / "snapshots" / f"{date}.json"
        p.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
        return p

    def run_validate(self, *argv):
        buf = io.StringIO()
        with mock.patch("sys.argv", ["validate", *argv]), contextlib.redirect_stdout(buf):
            code = validate.main()
        return code, buf.getvalue()

    def test_single_missing_category_passes_with_warning(self):
        """单分类缺失（真实下架）→ 放行 + 告警，不再中止发布。"""
        self.write_snap("2026-11-14", make_snap(["人气热卖", "蘸酱炸鸡", "饮品"]))
        self.write_snap("2026-11-29", make_snap(["人气热卖", "饮品"]))
        code, out = self.run_validate()
        self.assertEqual(code, 0)
        self.assertIn("蘸酱炸鸡", out)
        self.assertIn("真实变动", out)

    def test_two_missing_categories_blocks(self):
        """≥2 个分类同时缺失 → 仍判采集不全（退出码 2）。"""
        self.write_snap("2026-11-14", make_snap(["人气热卖", "蘸酱炸鸡", "饮品"]))
        self.write_snap("2026-11-29", make_snap(["人气热卖"]))
        code, out = self.run_validate()
        self.assertEqual(code, 2)
        self.assertIn("分类整体缺失 2 个", out)

    def test_zero_class_blocks(self):
        """整类归零（券池 9→0）→ 采集不全。"""
        self.write_snap("2026-11-14", make_snap(["人气热卖"]))
        self.write_snap("2026-11-29", make_snap(["人气热卖"], coupons=0))
        code, _ = self.run_validate()
        self.assertEqual(code, 2)

    def test_baseline_is_last_published_not_last_on_disk(self):
        """磁盘上有未发布的中间快照时，基准仍取最近成功发布的那份。"""
        published = self.write_snap("2026-11-14", make_snap(["人气热卖", "蘸酱炸鸡", "饮品"]))
        # 11-15 采集后跳过发布（快照只存在于 runner 磁盘，模拟残留）
        self.write_snap("2026-11-15", make_snap(["人气热卖", "饮品"]))
        self.write_snap("2026-11-29", make_snap(["人气热卖", "饮品"]))
        with mock.patch.object(validate, "last_published_snapshot",
                               return_value=published):
            code, out = self.run_validate()
        self.assertEqual(code, 0)
        self.assertIn("2026-11-14.json → 2026-11-29.json", out)

    def test_off_hours_blocks(self):
        """北京时间 23:00 采集 → 时段异常中止。"""
        self.write_snap("2026-11-14", make_snap(["人气热卖"]))
        self.write_snap("2026-11-29", make_snap(["人气热卖"],
                                                server_time="2026-11-29T23:00:00.000"))
        code, out = self.run_validate()
        self.assertEqual(code, 2)
        self.assertIn("不在营业时段", out)

    def test_naive_server_time_is_beijing_wall_clock(self):
        """无时区 serverTime 按北京墙钟解释：18:47 仍在营业时段内。"""
        t = clock.parse_server_time("2026-11-28T18:47:00.000")
        self.assertEqual((t.hour, t.minute), (18, 47))
        self.assertEqual(t.utcoffset().total_seconds(), 8 * 3600)
        self.write_snap("2026-11-14", make_snap(["人气热卖"]))
        self.write_snap("2026-11-28", make_snap(["人气热卖"],
                                                server_time="2026-11-28T18:47:00.000"))
        code, _ = self.run_validate()
        self.assertEqual(code, 0)

    def test_naive_server_time_tz_matrix(self):
        """进程时区矩阵：UTC/北京/纽约下，naive serverTime 都必须按北京墙钟解释。

        回归背景：astimezone() 会把 naive 时间当「进程系统时区」，
        在 UTC runner 上 18:47 → 北京 02:47 误判时段外；
        仅在本机（北京时区）跑测试会假绿，必须强制切换进程时区验证。
        """
        import os
        import time as _time
        old = os.environ.get("TZ")
        try:
            for tz in ("UTC", "Asia/Shanghai", "America/New_York"):
                os.environ["TZ"] = tz
                _time.tzset()
                t = clock.parse_server_time("2026-11-28T18:47:00.000")
                self.assertEqual((t.hour, t.minute), (18, 47), f"TZ={tz}")
                self.assertEqual(t.utcoffset().total_seconds(), 8 * 3600, f"TZ={tz}")
                # 带时区后缀的按真实时刻换算：18:47Z = 北京次日 02:47
                z = clock.parse_server_time("2026-11-28T18:47:00Z")
                self.assertEqual((z.day, z.hour, z.minute), (29, 2, 47), f"TZ={tz}")
                # 显式 +08:00 原样保留
                b = clock.parse_server_time("2026-11-28T18:47:00+08:00")
                self.assertEqual((b.hour, b.minute), (18, 47), f"TZ={tz}")
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            _time.tzset()

    def test_allow_shrink_cannot_override_off_hours(self):
        """人工放行不能豁免时段异常。"""
        self.write_snap("2026-11-14", make_snap(["人气热卖"]))
        self.write_snap("2026-11-29", make_snap(["人气热卖"],
                                                server_time="2026-11-29T07:00:00.000"))
        code, _ = self.run_validate("--allow-shrink")
        self.assertEqual(code, 2)

    def test_single_snapshot_skips(self):
        self.write_snap("2026-11-29", make_snap(["人气热卖"]))
        code, out = self.run_validate()
        self.assertEqual(code, 0)
        self.assertIn("只有一份快照", out)


if __name__ == "__main__":
    unittest.main()