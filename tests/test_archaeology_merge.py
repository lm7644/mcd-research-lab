"""考古部原始数据保留逻辑回归测试。

背景：data/archaeology.json 曾只写本次采集成功的条目——
--limit 截断或接口瞬断时，仍在菜单里的餐品组合树会静默丢失，
与图鉴页（磁盘存量）不一致。修复后：仍在菜单、本次未重采的条目沿用上一份。
本测试直接验证合并语义（与 main() 中落盘前逻辑一致）。
"""
import unittest


def merge_archive(fresh, prev_archive, meals):
    """main() 落盘前的合并逻辑抽离：菜单内未重采条目沿用旧档。"""
    archive = dict(fresh)
    for code in meals:
        if code not in archive and code in prev_archive:
            archive[code] = prev_archive[code]
    return archive


class ArchiveMergeTest(unittest.TestCase):
    def setUp(self):
        self.meals = {
            "A": {"name": "巨无霸套餐", "currentPrice": "30.0"},
            "B": {"name": "板烧鸡腿堡套餐", "currentPrice": "25.0"},
            "C": {"name": "麦辣鸡翅", "currentPrice": "12.0"},
        }
        self.prev = {
            "A": {"name": "巨无霸套餐", "rounds": ["old-A"]},
            "B": {"name": "板烧鸡腿堡套餐", "rounds": ["old-B"]},
            "GONE": {"name": "已下架套餐", "rounds": ["old-GONE"]},
        }

    def test_unrecollected_live_meal_kept(self):
        """本次只采到 A（limit/瞬断），B 仍在菜单 → 沿用旧档。"""
        fresh = {"A": {"name": "巨无霸套餐", "rounds": ["new-A"]}}
        out = merge_archive(fresh, self.prev, self.meals)
        self.assertEqual(out["A"]["rounds"], ["new-A"])  # 新采的覆盖旧档
        self.assertEqual(out["B"]["rounds"], ["old-B"])  # 未重采的保留
        self.assertNotIn("GONE", out)  # 已不在菜单的不保留

    def test_failed_meal_page_kept_consistent(self):
        """接口失败的餐品：页面保留（live_pages 含全部菜单），数据也应保留。"""
        fresh = {"A": {"name": "巨无霸套餐", "rounds": ["new-A"]}}
        out = merge_archive(fresh, self.prev, self.meals)
        self.assertIn("B", out)

    def test_no_prev_archive(self):
        fresh = {"A": {"name": "巨无霸套餐", "rounds": ["new-A"]}}
        out = merge_archive(fresh, {}, self.meals)
        self.assertEqual(set(out), {"A"})

    def test_new_meal_not_in_prev(self):
        """新上架餐品只存在于本次采集结果。"""
        fresh = {"C": {"name": "麦辣鸡翅", "rounds": ["new-C"]}}
        out = merge_archive(fresh, self.prev, self.meals)
        self.assertEqual(out["C"]["rounds"], ["new-C"])
        self.assertIn("A", out)
        self.assertIn("B", out)


if __name__ == "__main__":
    unittest.main()