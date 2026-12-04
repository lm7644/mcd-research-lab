"""行情部·差异引擎：对比两日快照 → 《麦麦行情日报》+ README 今日行情区块重写。

用法：python -m mcd_lab.diff            # 自动取最近两份快照
"""
import json
from pathlib import Path

from . import clock

ROOT = Path(__file__).resolve().parent.parent
README_BEGIN = "<!-- MARKET:BEGIN -->"
README_END = "<!-- MARKET:END -->"


def load_snapshots():
    files = sorted((ROOT / "data" / "snapshots").glob("*.json"))
    if not files:
        raise SystemExit("未找到任何快照，请先运行 python -m mcd_lab.snapshot")
    if len(files) < 2:
        return None, json.loads(files[-1].read_text(encoding="utf-8")), files[-1]
    return (json.loads(files[-2].read_text(encoding="utf-8")),
            json.loads(files[-1].read_text(encoding="utf-8")), files[-1])


def yuan(v):
    """query-meals 的价格是元的字符串；容错处理。"""
    try:
        return float(str(v))
    except (TypeError, ValueError):
        return None


def diff_menus(old_meals, new_meals):
    changes = []
    for code, nm in new_meals.items():
        om = old_meals.get(code)
        if om is None:
            changes.append({"type": "new", "code": code, "name": nm["name"],
                            "price": yuan(nm.get("currentPrice"))})
            continue
        a, b = yuan(om.get("currentPrice")), yuan(nm.get("currentPrice"))
        if a is not None and b is not None and abs(a - b) >= 0.01:
            changes.append({"type": "up" if b > a else "down", "code": code,
                            "name": nm["name"], "from": a, "to": b,
                            "delta": round(b - a, 2)})
    for code, om in old_meals.items():
        if code not in new_meals:
            changes.append({"type": "gone", "code": code, "name": om["name"],
                            "price": yuan(om.get("currentPrice"))})
    return changes


def merge_same_meal_new(changes):
    """同一商品在菜单里可能对应多个内部编码（名称与价格完全相同），日报按商品合并为一行。"""
    seen = set()
    merged = []
    for c in changes:
        if c["type"] == "new":
            key = (c["name"], c["price"])
            if key in seen:
                continue
            seen.add(key)
        merged.append(c)
    return merged


def key_of_coupon(c):
    return c.get("title", "")


def diff_sets(old_list, new_list, key):
    old_keys = {key(x) for x in old_list}
    new_keys = {key(x) for x in new_list}
    added, removed = [], []
    seen_add, seen_rm = set(), set()
    for x in new_list:
        k = key(x)
        if k not in old_keys and k not in seen_add:
            seen_add.add(k)
            added.append(x)
    for x in old_list:
        k = key(x)
        if k not in new_keys and k not in seen_rm:
            seen_rm.add(k)
            removed.append(x)
    return added, removed


def key_of_calendar(e):
    """活动日历按标题去重：date 字段带「今日/往期回顾」相对标签，隔日滚动不算增删。"""
    return (e.get("title") or "").strip()


def diff_coupon_status(old_list, new_list):
    """同名券的状态变化（如 可领→已领完）：券池增删之外的第三类变动。"""
    old = {c.get("title", ""): c.get("status", "") for c in old_list}
    out, seen = [], set()
    for c in new_list:
        t = c.get("title", "")
        s = c.get("status", "")
        if t in old and old[t] != s and t not in seen:
            seen.add(t)
            out.append({"title": t, "from": old[t], "to": s})
    return out


def render_report(today_snap, yesterday_snap, changes, coupons_diff, cal_diff, points_diff,
                  coupon_status=()):
    date = today_snap.get("capturedAt", "")[:10]
    lines = [f"# 麦麦行情日报 · {date}", ""]
    meals = today_snap["meals"]
    lines.append(f"> 数据来源：麦当劳中国官方 MCP 实时接口 · 门店 {today_snap['storeCode']} · "
                 f"在售 {len(meals)} 项。本日报由 GitHub Action 自动生成，历史报告见本目录。")
    lines.append("")

    if yesterday_snap is None:
        lines.append("## 📌 首期基线")
        lines.append("")
        lines.append("今日为观察首日，建立价格基线。明日起开始输出逐日变动（涨价/降价/上新/下架/券池/活动）。")
    else:
        ups = [c for c in changes if c["type"] == "up"]
        downs = [c for c in changes if c["type"] == "down"]
        news = [c for c in changes if c["type"] == "new"]
        gones = [c for c in changes if c["type"] == "gone"]
        lines.append("## 🔺 涨价 / 🔻 降价")
        lines.append("")
        if not ups and not downs:
            lines.append("今日价格无变动，麦门平稳。")
        for c in ups + downs:
            icon = "🔺" if c["type"] == "up" else "🔻"
            lines.append(f"- {icon} **{c['name']}** ¥{c['from']} → ¥{c['to']}（{c['delta']:+.2f}）")
        if news:
            lines.append("")
            lines.append("## 🆕 上新")
            for c in news:
                lines.append(f"- **{c['name']}** ¥{c['price']}")
        if gones:
            lines.append("")
            lines.append("## 💀 下架")
            for c in gones:
                lines.append(f"- {c['name']}（昨日 ¥{c['price']}）")
        ca_add, ca_rm = cal_diff
        if ca_add or ca_rm:
            lines.append("")
            lines.append("## 📅 活动日历变动")
            for e in ca_add:
                lines.append(f"- 🆕 {e.get('date','')} {e.get('title','')}")
            for e in ca_rm:
                lines.append(f"- 🔚 {e.get('date','')} {e.get('title','')}")
    cp_add, cp_rm = coupons_diff
    if cp_add or cp_rm or coupon_status or yesterday_snap is None:
        lines.append("")
        lines.append("## 🎟️ 当前可领券池（麦麦省）")
        for c in today_snap["couponPool"]:
            lines.append(f"- {c['title']}（{c['status']}）")
        for s in coupon_status:
            lines.append(f"- 🔄 {s['title']} 状态：{s['from']} → {s['to']}")
    pp_add, pp_rm = points_diff
    if pp_add or pp_rm:
        lines.append("")
        lines.append("## 💰 积分商城变动")
        for p in pp_add[:10]:
            lines.append(f"- 🆕 {p.get('spuName')}（{p.get('point')} 积分）")
        for p in pp_rm[:10]:
            lines.append(f"- ⬇️ {p.get('spuName')}（{p.get('point')} 积分）")
    lines.append("")
    lines.append("---")
    lines.append("*麦麦研究所 · 行情部自动出品 · 数据来自麦当劳官方 MCP，仅供参考。*")
    return "\n".join(lines)


def readme_brief(report_md, max_lines=20):
    """取日报核心段做摘要：按「## 」整节切分，避免把章节标题和条目切散。"""
    blocks, cur = [], []
    for ln in report_md.splitlines()[2:]:
        if ln.strip() == "---":
            break
        if ln.startswith("## "):
            if cur:
                blocks.append(cur)
            cur = [ln]
        else:
            cur.append(ln)
    if cur:
        blocks.append(cur)

    out, count = [], 0
    for block in blocks:
        while block and not block[-1].strip():
            block.pop()
        if not block:
            continue
        need = len(block) + (1 if out else 0)
        if out and count + need > max_lines:
            break
        out.extend([""] + block if out else block)
        count += need
    return "\n".join(out) + "\n\n"


def rewrite_readme_block(report_md):
    readme = ROOT / "README.md"
    if not readme.exists():
        return
    text = readme.read_text(encoding="utf-8")
    brief = readme_brief(report_md)
    if README_BEGIN in text and README_END in text:
        pre = text.split(README_BEGIN)[0]
        post = text.split(README_END)[1]
        readme.write_text(f"{pre}{README_BEGIN}\n{brief}{README_END}{post}", encoding="utf-8")
        print("README 今日行情区块已更新")


def main():
    old, new, new_file = load_snapshots()
    if old is None:
        changes, coupons_diff, cal_diff, points_diff = [], ([], []), ([], []), ([], [])
        coupon_status = []
    else:
        changes = merge_same_meal_new(diff_menus(old["meals"], new["meals"]))
        coupons_diff = diff_sets(old["couponPool"], new["couponPool"], key_of_coupon)
        coupon_status = diff_coupon_status(old["couponPool"], new["couponPool"])
        cal_diff = diff_sets(old.get("campaignCalendar", []), new.get("campaignCalendar", []),
                             key_of_calendar)
        points_diff = diff_sets(old.get("pointsProducts", []), new.get("pointsProducts", []),
                                lambda p: str(p.get("spuId")))
    report = render_report(new, old, changes, coupons_diff, cal_diff, points_diff, coupon_status)
    date_str = clock.today(new.get("serverTime")).isoformat()
    out = ROOT / "docs" / "market" / f"{date_str}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    (ROOT / "data" / "market").mkdir(parents=True, exist_ok=True)
    (ROOT / "data" / "market" / f"{date_str}.json").write_text(
        json.dumps({"changes": changes}, ensure_ascii=False, indent=1), encoding="utf-8")
    site_data = ROOT / "docs" / "data"
    site_data.mkdir(parents=True, exist_ok=True)
    (site_data / "market-latest.json").write_text(json.dumps({
        "date": date_str, "isBaseline": old is None,
        "changes": changes, "couponPool": new.get("couponPool", []),
        "couponStatus": coupon_status,
    }, ensure_ascii=False, indent=1), encoding="utf-8")  # 稳定文件名，供在线 Demo 读取
    print(f"行情日报已生成: {out}")
    rewrite_readme_block(report)


if __name__ == "__main__":
    main()
