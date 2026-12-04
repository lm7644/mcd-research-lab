"""券池状态变化检测回归测试（diff_coupon_status）。

背景：券池原先只按标题做增删对比，同名券状态变化（可领→已领完）被漏报。
"""
import unittest

from mcd_lab.diff import diff_coupon_status


class CouponStatusTest(unittest.TestCase):
    def test_status_change_detected(self):
        old = [{"title": "麦辣鸡翅券", "status": "可领"}]
        new = [{"title": "麦辣鸡翅券", "status": "已领完"}]
        out = diff_coupon_status(old, new)
        self.assertEqual(out, [{"title": "麦辣鸡翅券", "from": "可领", "to": "已领完"}])

    def test_no_change_empty(self):
        old = [{"title": "A", "status": "可领"}]
        new = [{"title": "A", "status": "可领"}]
        self.assertEqual(diff_coupon_status(old, new), [])

    def test_added_removed_not_status(self):
        """新增/下架券不属于状态变化（由 diff_sets 负责）。"""
        old = [{"title": "A", "status": "可领"}]
        new = [{"title": "B", "status": "可领"}]
        self.assertEqual(diff_coupon_status(old, new), [])

    def test_dedup_same_title(self):
        old = [{"title": "A", "status": "可领"}]
        new = [{"title": "A", "status": "已领完"}, {"title": "A", "status": "已领完"}]
        self.assertEqual(len(diff_coupon_status(old, new)), 1)

    def test_missing_status_field(self):
        old = [{"title": "A"}]
        new = [{"title": "A", "status": "可领"}]
        out = diff_coupon_status(old, new)
        self.assertEqual(out, [{"title": "A", "from": "", "to": "可领"}])


if __name__ == "__main__":
    unittest.main()