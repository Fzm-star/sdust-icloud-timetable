"""同步逻辑离线测试：用内存里的假日历模拟 iCloud（ETag、条件写入），不联网。
运行：python tests/test_sync.py
"""
import copy
import os
import sys
from datetime import date, datetime

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import sync  # noqa: E402
from sdust_sync import timetable as T  # noqa: E402

HDR = [["山东科技大学 学生个人课表"], ["学年学期：2026-2027-1  班级：示例"], ["", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]]


def rows(mon1="高等数学\n王老师;1-16周;1-2节\n讲课学时\n7号楼(J7-115室)", extra=None):
    r = [["第一大节", mon1, "大学英语\n李老师;1-16周;1-2节\n讲课学时\n7号楼(J7-309室)", "", "", "", "", ""],
         ["第二大节", "", "", "电路实验\n宋老师;2-16周(双);3-4节\n实验学时\n11号楼(J11-215室)", "", "", "", ""],
         ["第三大节", "", "", "", "", "", "", ""], ["第四大节", "", "", "", "", "", "", ""], ["第五大节", "", "", "", "", "", "", ""]]
    if extra:
        r[2][4] = extra
    return HDR + r


class FakeCal:
    def __init__(self):
        self.items = {}  # uid -> (ics, etag)
        self.n = 0
        self.calendar_url = "fake://cal/"

    def _etag(self):
        self.n += 1
        return '"e%d"' % self.n

    def find_calendar(self, name):
        return self.calendar_url

    def list_etags(self, prefix="sdust-"):
        return {u: e for u, (_, e) in self.items.items() if u.startswith(prefix)}

    def put(self, uid, ics, etag=None, create=False):
        if create and uid in self.items:
            return 412, ""
        if etag and (uid not in self.items or self.items[uid][1] != etag):
            return 412, ""
        e = self._etag()
        self.items[uid] = (ics, e)
        return 201, e

    def delete(self, uid, etag=None):
        if uid not in self.items:
            return 404
        if etag and self.items[uid][1] != etag:
            return 412
        del self.items[uid]
        return 204

    def get(self, uid):
        if uid not in self.items:
            return 404, ""
        return 200, self.items[uid][0]

    def system_modify(self, uid):
        """模拟 iPhone 自动补地图坐标：加字段、改 ETag，标题时间地点备注不变"""
        ics, _ = self.items[uid]
        self.items[uid] = (ics.replace("END:VEVENT", "X-APPLE-STRUCTURED-LOCATION;VALUE=URI:geo:36.0,120.1\r\nEND:VEVENT"), self._etag())

    def user_edit(self, uid):
        ics, _ = self.items[uid]
        self.items[uid] = (ics.replace("SUMMARY:", "SUMMARY:改"), self._etag())


START = date(2026, 8, 31)
NOW = datetime(2026, 12, 13, 16, 0)  # 第 15 周周日


def desired_of(r):
    p = T.parse_rows(r)
    return T.desired_events(p, START, alarm=15), p


def run(cal, state, r, now=NOW):
    d, _ = desired_of(r)
    return sync.plan_and_apply(cal, state, d, now, dry_run=False), d


def find(d, name, week):
    for uid, (v, h, end) in d.items():
        if any(x.startswith("SUMMARY:" + name) for x in v) and ("本周周次：第%d周" % week) in "".join(v).replace("\\n", "\n"):
            return uid
    raise KeyError((name, week))


def check(label, cond):
    print(("通过  " if cond else "失败  ") + label)
    if not cond:
        raise SystemExit(1)


def main():
    base = rows()
    d0, p0 = desired_of(base)
    check("解析：3 门课、高数 16 + 英语 16 + 实验 8 = 40 次", len(p0.courses) == 3 and len(d0) == 40)
    check("解析：实验课只排双周", all(w % 2 == 0 for c in p0.courses if c.name == "电路实验" for w in c.weeks))
    check("解析：教室取括号里的具体教室", {c.room for c in p0.courses} == {"J7-115室", "J7-309室", "J11-215室"})

    cal, st = FakeCal(), {"events": {}, "notices": {"initialized_terms": [], "seen": []}}
    s, _ = run(cal, st, base)
    check("首次运行：新增 40", s["created"] == 40 and len(cal.items) == 40)
    s, _ = run(cal, st, base)
    check("再次运行：全部未变，不重复写入", s["unchanged"] == 40 and s["created"] == 0 and cal.n == 40)

    # iPhone 自动补地点信息：不算你改的，继续管理
    sysu = find(d0, "电路实验", 16)
    cal.system_modify(sysu)
    s, _ = run(cal, st, base)
    check("系统自动改动：识别出来、继续管理", s["refreshed"] == 1 and s["kept_user"] == 0 and not st["events"][sysu].get("user_changed")
          and s["fields"]["system"] == {"X-APPLE-STRUCTURED-LOCATION": 1})
    s, _ = run(cal, st, base)
    check("系统自动改动后再运行：记住新版本，不再读回", s["refreshed"] == 0 and s["unchanged"] == 40)

    # 用户在手机上改了第 16 周的高数
    u16 = find(d0, "高等数学", 16)
    cal.user_edit(u16)
    edited_ics = cal.items[u16][0]
    s, _ = run(cal, st, base)
    check("手机改过的课：保留，不覆盖", s["kept_user"] == 1 and cal.items[u16][0] == edited_ics and s["fields"]["user"] == {"SUMMARY": 1})

    # 用户删了第 15 周……已过去？第 15 周周一已过，换成第 16 周英语
    e16 = find(d0, "大学英语", 16)
    cal.delete(e16)
    s, _ = run(cal, st, base)
    check("手机删掉的课：不写回", e16 not in cal.items and st["events"][e16].get("user_changed") == "deleted")

    # 教务系统把高数换教室（全学期）
    moved = rows(mon1="高等数学\n王老师;1-16周;1-2节\n讲课学时\n7号楼(J7-213室)")
    s, d1 = run(cal, st, moved)
    future_high = [u for u, (v, h, end) in d1.items() if "SUMMARY:高等数学 - J7-213室" in v and end >= NOW]
    check("换教室：未来 1 节高数更新（第 16 周被你改过，不动）", s["updated"] == 0 and s["kept_user"] >= 1 and s["conflicts"] == 1 and s["kept_past"] == 15)
    check("换教室：已结束的课保持原样", all("J7-115室" in cal.items[u][0] for u in d1 if "高等数学" in "".join(d1[u][0]) and d1[u][2] < NOW))

    # 新加一门课
    plus = rows(mon1="高等数学\n王老师;1-16周;1-2节\n讲课学时\n7号楼(J7-213室)", extra="线性代数\n赵老师;10-17周;1-2节\n讲课学时\n7号楼(J7-212室)")
    s, d2 = run(cal, st, plus)
    check("新增课程：线代 8 次全部写入（含已过去的周）", s["created"] == 8)

    # 线代后两周取消（第 16-17 周 → 只到第 15 周）
    cut = rows(mon1="高等数学\n王老师;1-16周;1-2节\n讲课学时\n7号楼(J7-213室)", extra="线性代数\n赵老师;10-15周;1-2节\n讲课学时\n7号楼(J7-212室)")
    s, d3 = run(cal, st, cut)
    check("取消的未来课：删除 2 节", s["deleted"] == 2)

    # 安全保护：课表突然只剩一门课
    before = len(cal.items)
    tiny = HDR + [["第一大节", "", "大学英语\n李老师;1-16周;1-2节\n讲课学时\n7号楼(J7-309室)", "", "", "", "", ""]]
    s, _ = run(cal, st, tiny, now=datetime(2026, 9, 1, 8, 0))  # 学期初：大量未来课程
    check("安全保护：大批删除被拦下", s["deleted"] == 0 and s["failed"] == 1 and len(cal.items) == before)

    # 同步记录丢失：接管已有日程，不重复创建
    cal2, st2 = FakeCal(), {"events": {}, "notices": {"initialized_terms": [], "seen": []}}
    run(cal2, st2, base)
    st_lost = {"events": {}, "notices": {"initialized_terms": [], "seen": []}}
    s, _ = run(cal2, st_lost, base)
    check("记录丢失：接管 40 个已有日程，不重复", s["adopted"] == 40 and len(cal2.items) == 40)

    # 调课提醒
    cal3, st3 = FakeCal(), {"events": {}, "notices": {"initialized_terms": [], "seen": []}}
    rec = {"kcmc": "自动控制原理", "dkbzmc": "停课", "ykkzc": "9-12", "ykcsj": "10506", "yjsmc": "J11-222室", "kkzc": "9", "shzt": "通过"}
    n = sync.handle_notices(cal3, st3, "2026-2027-1", [rec], NOW, dry_run=False)
    check("调课提醒：首次运行只登记不提醒", n == 0 and not cal3.items)
    rec2 = dict(rec, kkzc="10", ykkzc="10-12")
    n = sync.handle_notices(cal3, st3, "2026-2027-1", [rec, rec2], NOW, dry_run=False)
    notice = [v for u, (v, e) in cal3.items.items() if u.startswith("sdust-notice-")]
    check("调课提醒：新记录写入 1 条带提醒的日程", n == 1 and len(notice) == 1 and "TRIGGER:PT0M" in notice[0] and "第10周" in notice[0])
    n = sync.handle_notices(cal3, st3, "2026-2027-1", [rec, rec2], NOW, dry_run=False)
    check("调课提醒：同一条不重复提醒", n == 0 and len(cal3.items) == 1)
    check("提醒时间：深夜推到第二天 07:30", sync.notice_time(datetime(2026, 12, 13, 23, 10)) == datetime(2026, 12, 14, 7, 30))
    check("提醒时间：白天取整到 5 分钟", sync.notice_time(datetime(2026, 12, 13, 16, 2)) == datetime(2026, 12, 13, 16, 10))

    # 试运行不写入
    cal4, st4 = FakeCal(), {"events": {}, "notices": {"initialized_terms": [], "seen": []}}
    d, _ = desired_of(base)
    s = sync.plan_and_apply(cal4, st4, d, NOW, dry_run=True)
    check("试运行：只计数，不写入", s["created"] == 40 and not cal4.items and not st4["events"])

    # 假期 / 课表还没排：安静跳过；格式变了：报错
    vacation = HDR + [[s, "", "", "", "", "", "", ""] for s in ["第一大节", "第二大节", "第三大节", "第四大节", "第五大节"]]
    tiny = [["山东科技大学 学生个人课表"], ["学年学期：2026-2027-2"]]
    garbage = [["标题"]] + [["新格式第%d行" % i, "内容", "内容"] for i in range(10)]
    st_of = lambda r: sync.check_timetable(T.parse_rows(r), r)[0]
    check("课表判断：正常课表 → 同步", st_of(base) == "ok")
    check("课表判断：有表头但没课（假期）→ 跳过", st_of(vacation) == "empty")
    check("课表判断：几乎空白的表 → 跳过", st_of(tiny) == "empty")
    check("课表判断：有内容却认不出表头（格式变了）→ 报错", st_of(garbage) == "error")

    # 主程序整体：假期课表应正常结束、不连 iCloud、记录跳过原因
    import tempfile
    tmp = tempfile.mkdtemp()
    state_path = os.path.join(tmp, "state.json")
    fake_xls = os.path.join(tmp, "x.xls")
    open(fake_xls, "wb").write(b"fake")
    orig_rows, orig_cal, orig_argv = sync.rows_from_xls, sync.CalDAV, sys.argv
    try:
        sync.rows_from_xls = lambda raw: vacation
        sync.CalDAV = lambda *a, **k: (_ for _ in ()).throw(AssertionError("假期不应连接 iCloud"))
        sys.argv = ["sync.py", "--xls", fake_xls, "--state", state_path]
        sync.main()
        saved = sync.load_state(state_path)
        check("主程序：假期课表正常结束、不连 iCloud、记下跳过原因", saved.get("last_run", {}).get("skipped") == "没有课程")
    finally:
        sync.rows_from_xls, sync.CalDAV, sys.argv = orig_rows, orig_cal, orig_argv

    # 生成的 ics 合规：每行不超过 75 字节
    ics = T.calendar_text([d0[next(iter(d0))][0]])
    check("ics：折行不超过 75 字节、CRLF 换行", max(len(l.encode()) for l in ics.split("\r\n")) <= 75 and "\n" not in ics.replace("\r\n", ""))
    print("全部通过")


if __name__ == "__main__":
    main()
