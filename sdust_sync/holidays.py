"""法定节假日与调休上班日

数据来自国务院办公厅每年 11 月左右发布的《关于 X 年部分节假日安排的通知》：
  2026 年：https://www.news.cn/politics/20251104/88bcffd88ae249e58c699b8772548e3d/c.html
  2027 年：https://www.gov.cn/zhengce/content/202611/content_7085101.htm（国办发明电〔2026〕10号）
每年新通知发布后，在 NATIONAL 里补一年即可。

学校自己的额外停课、补课说明，可以写在仓库根目录的 holidays.json 里（格式见 README）。
"""
import json
import os
from datetime import date, timedelta

# 年份 -> [(节日, 放假开始, 放假结束, [调休上班日...])]
NATIONAL = {
    2026: [
        ("元旦", "2026-01-01", "2026-01-03", ["2026-01-04"]),
        ("春节", "2026-02-15", "2026-02-23", ["2026-02-14", "2026-02-28"]),
        ("清明节", "2026-04-04", "2026-04-06", []),
        ("劳动节", "2026-05-01", "2026-05-05", ["2026-05-09"]),
        ("端午节", "2026-06-19", "2026-06-21", []),
        ("中秋节", "2026-09-25", "2026-09-27", []),
        ("国庆节", "2026-10-01", "2026-10-07", ["2026-09-20", "2026-10-10"]),
    ],
    2027: [
        ("元旦", "2027-01-01", "2027-01-03", []),
        ("春节", "2027-02-05", "2027-02-13", ["2027-01-31", "2027-02-14"]),
        ("清明节", "2027-04-03", "2027-04-05", []),
        ("劳动节", "2027-05-01", "2027-05-05", ["2027-05-08"]),
        ("端午节", "2027-06-09", "2027-06-09", []),
        ("中秋节", "2027-09-15", "2027-09-15", []),
        ("国庆节", "2027-10-01", "2027-10-07", ["2027-09-26", "2027-10-09"]),
    ],
}


def _d(s):
    y, m, d = map(int, str(s).split("-"))
    return date(y, m, d)


class Holidays:
    """off：{日期: 名称}（不上课）；work：{日期: 说明}（调休上班 / 补课提示）"""

    def __init__(self, extra_path=None):
        self.off, self.work, self.periods = {}, {}, []
        for year, items in NATIONAL.items():
            for name, a, b, works in items:
                a, b = _d(a), _d(b)
                self.periods.append((name, a, b))
                d = a
                while d <= b:
                    self.off[d] = name
                    d += timedelta(days=1)
                for w in works:
                    self.work[_d(w)] = "调休上班日（%s）" % name
        self.extra_loaded = False
        if extra_path and os.path.exists(extra_path):
            self._load_extra(extra_path)

    def _load_extra(self, path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        for k, v in (data.get("off") or {}).items():
            d = _d(k)
            self.off[d] = str(v or "学校停课")
            self.work.pop(d, None)
            self.periods.append((self.off[d], d, d))
        for k, v in (data.get("work") or {}).items():
            d = _d(k)
            self.work[d] = str(v or "补课日")
            self.off.pop(d, None)
        self.extra_loaded = True

    def years(self):
        return set(NATIONAL)

    def missing_years(self, first, last):
        """学期跨到还没有国家安排数据的年份时，返回这些年份"""
        return sorted(y for y in range(first.year, last.year + 1) if y not in NATIONAL)
