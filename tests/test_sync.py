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

    # 同步记录丢失：接管未来的日程，不重复创建；已结束的保持原样
    cal2, st2 = FakeCal(), {"events": {}, "notices": {"initialized_terms": [], "seen": []}}
    _, d2 = run(cal2, st2, base)
    n_past = len([u for u in d2 if d2[u][2] < NOW])
    past_uid = find(d2, "高等数学", 3)
    cal2.user_edit(past_uid)  # 比如你把第 3 周那节拖到了补课日
    edited = cal2.items[past_uid]
    st_lost = {"events": {}, "notices": {"initialized_terms": [], "seen": []}}
    s, _ = run(cal2, st_lost, base)
    check("记录丢失：接管未来日程，不重复创建", 0 < n_past < 40 and s["adopted"] == 40 - n_past and s["created"] == 0 and len(cal2.items) == 40)
    check("记录丢失：已结束的日程保持原样（你改过的不被改回）", s["kept_past"] == n_past and cal2.items[past_uid] == edited
          and past_uid not in st_lost["events"])
    s, _ = run(cal2, st_lost, base)
    check("记录丢失：再次运行也不动已结束的", s["kept_past"] == n_past and s["adopted"] == 0 and s["updated"] == 0 and cal2.items[past_uid] == edited)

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

    # 节假日：第 18 周周五 = 2027-01-01 元旦
    from sdust_sync.holidays import Holidays
    fri = HDR + [["第一大节", "", "", "", "", "体育\n张老师;15-19周;1-2节\n讲课学时\nTY楼(JC区田径场)", "", ""]]
    pf = T.parse_rows(fri)
    h = Holidays()
    plain = T.desired_events(pf, START)
    skipd = T.desired_events(pf, START, holidays=h)
    classes = {u: v for u, v in skipd.items() if "-off-" not in u and "-work-" not in u}
    check("节假日：元旦那节体育不排，其余 4 节照排", len(plain) == 5 and len(classes) == 4
          and not any("20270101T" in "".join(v[0]) for v in classes.values()))
    check("节假日：进度按扣掉放假后重新计算（共 4 次）", all("共4次课" in "".join(v[0]).replace("\\", "") for v in classes.values()))
    marks = {u: v for u, v in skipd.items() if "-off-" in u}
    check("节假日：学期内的元旦加一条全天放假日程", any("SUMMARY:放假：元旦（3 天）" in v[0] and "DTSTART;VALUE=DATE:20270101" in v[0] for v in marks.values()))
    marked = T.desired_events(pf, START, holidays=h, holiday_mode="mark")
    check("节假日：mark 模式照排并标注【放假】", sum("SUMMARY:【放假】体育 - JC区田径场" in v[0] for v in marked.values()) == 1)
    check("节假日：off 模式不处理", len(T.desired_events(pf, START, holidays=h, holiday_mode="off")) == 5)

    # holidays.json 补充：学校额外停课一天、补课说明
    jp = os.path.join(tmp, "holidays.json")
    with open(jp, "w", encoding="utf-8") as f:
        f.write('{"off": {"2026-12-25": "学校运动会停课"}, "work": {"2027-01-09": "补 1 月 1 日（周五）的课"}}')
    h2 = Holidays(jp)
    d2 = T.desired_events(pf, START, holidays=h2)
    check("自定义补充：学校停课日也不排课", len([u for u in d2 if "-off-" not in u and "-work-" not in u]) == 3)
    check("自定义补充：补课说明原样显示", any("SUMMARY:补 1 月 1 日（周五）的课" in v[0] for u, v in d2.items() if "-work-" in u))
    check("缺数据提醒：学期跨到 2028 年时提示", h.missing_years(date(2027, 8, 30), date(2028, 1, 16)) == [2028])

    # 同步：开启节假日后，未来放假日的课删除，已过去的不动
    cal5, st5 = FakeCal(), {"events": {}, "notices": {"initialized_terms": [], "seen": []}}
    sync.plan_and_apply(cal5, st5, plain, NOW, dry_run=False)
    s = sync.plan_and_apply(cal5, st5, skipd, NOW, dry_run=False)
    n_marks = len([u for u in skipd if "-off-" in u or "-work-" in u])  # 学期内：中秋、国庆、元旦 + 国庆两个调休上班日
    check("同步：元旦那节从日历删除、放假和调休日程写入", s["deleted"] == 1 and s["created"] == n_marks == 5
          and not any("20270101T" in ics for ics, _ in cal5.items.values()))

    # 生成的 ics 合规：每行不超过 75 字节
    ics = T.calendar_text([d0[next(iter(d0))][0]])
    check("ics：折行不超过 75 字节、CRLF 换行", max(len(l.encode()) for l in ics.split("\r\n")) <= 75 and "\n" not in ics.replace("\r\n", ""))

    test_exams(base)
    test_changes(base)
    test_grades()
    test_save_if_changed()
    print("全部通过")


def test_save_if_changed():
    import json
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "state", "state.json")
        st = sync.load_state(path)
        base = sync.state_core(st)
        check("保存：文件还不存在时照样写", sync.save_if_changed(path, st, base, {"time": "2026-12-01 07:00"}) and os.path.exists(path))
        raw = open(path, "rb").read()
        st = sync.load_state(path)
        base = sync.state_core(st)
        check("保存：只有 last_run 会变时不写文件", not sync.save_if_changed(path, st, base, {"time": "2026-12-30 19:00"})
              and open(path, "rb").read() == raw)
        st = sync.load_state(path)
        check("保存：超过 30 天没保存时照样保存一次", sync.save_if_changed(path, st, sync.state_core(st), {"time": "2026-12-31 07:00"})
              and json.load(open(path, encoding="utf-8"))["last_run"]["time"] == "2026-12-31 07:00")
        st = sync.load_state(path)
        base = sync.state_core(st)
        st["events"]["sdust-x"] = {"hash": "h", "etag": "e", "end": "20270101T0800"}
        check("保存：记录真变了才写，连同 last_run", sync.save_if_changed(path, st, base, {"time": "2026-12-31 19:00"})
              and json.load(open(path, encoding="utf-8"))["last_run"] == {"time": "2026-12-31 19:00"})


def grade_row(gid, name, score, term="2026-2027-1", kind="正常考试"):
    return {"cj0708id": gid, "kc_mc": name, "zcjstr": score, "jd": "4.0", "xf": "3", "xnxqid": term, "ksxz": kind, "kch": "X" + gid}


def test_grades():
    from sdust_sync import grades as G

    old = [grade_row("A1", "高等数学", "92", "2025-2026-2"), grade_row("A2", "大学英语", "良", "2025-2026-2")]
    t, body = G.describe([grade_row("B1", "电路", "88"), grade_row("B2", "线性代数", "及格", kind="补考一")])
    check("成绩：标题和正文", t == "成绩公布：电路 等 2 门" and "电路（2026-2027-1）：成绩 88，绩点 4.0，学分 3" in body
          and "线性代数（2026-2027-1）：补考一，成绩 及格" in body)
    t, body = G.describe([grade_row("B1", "电路", "88")], mode="name")
    check("成绩：name 模式不写分数", t == "成绩公布：电路" and "88" not in body and "绩点" not in body)
    check("成绩：没有编号时用学期+课程+考试性质", G.record_key({"xnxqid": "t", "kch": "1", "kc_mc": "a", "ksxz": "补考一"}) == "t|1|a|补考一")

    cal, st = FakeCal(), {"events": {}}
    notes = lambda: [u for u in cal.items if u.startswith("sdust-notice-grade-")]  # noqa: E731
    check("成绩：查询失败或关闭时不动记录", sync.handle_grades(cal, st, None, NOW, False) == (0, 0)
          and sync.handle_grades(cal, st, old, NOW, False, mode="off") == (0, 0) and "grades_seen" not in st)
    n = sync.handle_grades(cal, st, old, NOW, False)
    check("成绩：首次只登记，不提醒，记录里没有分数", n == (0, 0) and not notes() and st["grades_seen"] == ["A1", "A2"])
    check("成绩：没有新成绩不提醒", sync.handle_grades(cal, st, old, NOW, False) == (0, 0) and not notes())
    new = old + [grade_row("B1", "电路", "88")]
    check("成绩：试运行不写入、不登记", sync.handle_grades(cal, st, new, NOW, True) == (1, 1) and not notes() and len(st["grades_seen"]) == 2)
    n = sync.handle_grades(cal, st, new, NOW, False)
    v = cal.items[notes()[0]][0] if notes() else ""
    check("成绩：新成绩写入 1 条带提醒的日程", n == (1, 1) and len(notes()) == 1 and "SUMMARY:成绩公布：电路" in v and "TRIGGER:PT0M" in v
          and st["grades_seen"] == ["A1", "A2", "B1"])
    check("成绩：查询为空时不动记录", sync.handle_grades(cal, st, [], NOW, False) == (0, 0) and len(st["grades_seen"]) == 3)
    check("成绩：恢复后不重复提醒", sync.handle_grades(cal, st, new, NOW, False) == (0, 0) and len(notes()) == 1)


def test_changes(base):
    from sdust_sync import changes as C

    check("变化提醒：周次写法", C.fmt_weeks([1, 2, 3, 5, 7, 8]) == "第1-3,5,7-8周" and C.fmt_weeks([4]) == "第4周")
    p0 = T.parse_rows(base)
    moved = T.parse_rows(rows(mon1="高等数学\n王老师;1-16周;1-2节\n讲课学时\n7号楼(J7-201室)"))
    added = T.parse_rows(rows(extra="线性代数\n赵老师;10-16周;5-6节\n讲课学时\n7号楼(J7-401室)"))
    gone = T.parse_rows(rows(mon1=""))
    d = C.diff(C.snapshot(p0.courses), C.snapshot(added.courses))
    check("变化提醒：认出新增课程", list(d["added"]) == ["线性代数"] and not d["removed"] and not d["changed"])
    t, body = C.describe(d)
    check("变化提醒：新增的写法", t == "课表变化：新增线性代数" and "新增：线性代数（周四第5-6节 第10-16周 J7-401室）" in body)
    d = C.diff(C.snapshot(p0.courses), C.snapshot(moved.courses))
    t, body = C.describe(d)
    check("变化提醒：认出换教室", list(d["changed"]) == ["高等数学"] and "原来：周一第1-2节 第1-16周 J7-115室" in body
          and "现在：周一第1-2节 第1-16周 J7-201室" in body)
    d = C.diff(C.snapshot(p0.courses), C.snapshot(gone.courses))
    check("变化提醒：认出取消课程", list(d["removed"]) == ["高等数学"] and C.describe(d)[0] == "课表变化：取消高等数学")
    check("变化提醒：没变化时不提醒", C.describe(C.diff(C.snapshot(p0.courses), C.snapshot(p0.courses))) is None)
    check("变化提醒：已发调课提醒的课程不重复", C.describe(C.diff(C.snapshot(p0.courses), C.snapshot(moved.courses), {"高等数学"})) is None)

    cal, st = FakeCal(), {"events": {}, "notices": {"initialized_terms": [], "seen": []}}
    term = "2026-2027-1"
    notes = lambda: [u for u in cal.items if u.startswith("sdust-notice-chg-")]  # noqa: E731
    n, c = sync.handle_changes(cal, st, term, p0.courses, NOW, dry_run=False)
    check("变化提醒：本学期首次只记录，不提醒", n == 0 and not notes() and st["timetable"]["term"] == term)
    n, c = sync.handle_changes(cal, st, term, p0.courses, NOW, dry_run=False)
    check("变化提醒：课表没变不提醒", n == 0 and not notes())
    n, c = sync.handle_changes(cal, st, term, added.courses, NOW, dry_run=True)
    check("变化提醒：试运行不写入、不更新记录", n == 1 and not notes() and len(st["timetable"]["courses"]) == len(C.snapshot(p0.courses)))
    n, c = sync.handle_changes(cal, st, term, added.courses, NOW, dry_run=False, guarded=True)
    check("变化提醒：触发删除保护时不比较", n == 0 and not notes())
    n, c = sync.handle_changes(cal, st, term, added.courses, NOW, dry_run=False)
    v = cal.items[notes()[0]][0] if notes() else ""
    check("变化提醒：写入 1 条带提醒的日程", n == 1 and c == (1, 0, 0) and len(notes()) == 1 and "TRIGGER:PT0M" in v
          and "SUMMARY:课表变化：新增线性代数" in v)
    n, c = sync.handle_changes(cal, st, term, added.courses, NOW, dry_run=False)
    check("变化提醒：同一变化只提醒一次", n == 0 and len(notes()) == 1)
    n, c = sync.handle_changes(cal, st, term, moved.courses, NOW, dry_run=False, skip_names={"高等数学"})
    check("变化提醒：调课提醒已覆盖的课程跳过，其余照常提醒", n == 1 and c == (0, 1, 0) and len(notes()) == 2)
    n, c = sync.handle_changes(cal, st, "2026-2027-2", p0.courses, NOW, dry_run=False)
    check("变化提醒：换学期只记录", n == 0 and len(notes()) == 2 and st["timetable"]["term"] == "2026-2027-2")
    rec = {"kcmc": "高等数学（双语）", "dkbzmc": "调课", "kkzc": "10", "ykcsj": "10102", "kcsj": "10304", "shzt": "通过"}
    got = set()
    sync.handle_notices(FakeCal(), {"notices": {"initialized_terms": [term], "seen": []}}, term, [rec], NOW, dry_run=False, collect=got)
    check("变化提醒：调课提醒收集到的课程名与课表一致", got == {"高等数学"})


def exam_row(name, when, room="J7-115", seat="12", kch="X001"):
    return {"kskcmc": name, "kssj": when, "js_mc": room, "zwh": seat, "kch": kch, "ksxq": "示例校区",
            "zkzh": "", "ksccmc": "第1场", "jsxm": "王老师", "bzywmc": ""}


def test_exams(base):
    from sdust_sync import exams as X

    # 时间解析：几种常见写法
    D = datetime
    cases = {
        "2027-01-05 08:00~10:00": (D(2027, 1, 5, 8, 0), D(2027, 1, 5, 10, 0)),
        "2027-01-05 08:00-2027-01-05 10:00": (D(2027, 1, 5, 8, 0), D(2027, 1, 5, 10, 0)),
        "2027年1月5日 8:00至9:30": (D(2027, 1, 5, 8, 0), D(2027, 1, 5, 9, 30)),
        "2027-01-05(星期二) 14:00-16:00": (D(2027, 1, 5, 14, 0), D(2027, 1, 5, 16, 0)),
        "2027-01-05 08:00": (D(2027, 1, 5, 8, 0), D(2027, 1, 5, 10, 0)),
    }
    check("考试：时间写法都能认出", all(X.parse_time(k) == v for k, v in cases.items()))
    check("考试：认不出的返回 None", X.parse_time("待定") is None and X.parse_time("") is None and X.parse_time(None) is None
          and X.parse_time("2027-01-05 10:00~08:00") is None)
    check("考试：提醒设置", X.parse_alarms("1440,60") == (1440, 60) and X.parse_alarms("0") == () and X.parse_alarms("") == ())

    rows_a = [exam_row("高等数学", "2027-01-05 08:00~10:00"), exam_row("大学英语", "2027-01-07 14:00~16:00", "J7-309", "3", "X002"),
              exam_row("电路", "时间待定", kch="X003")]
    ex, bad = X.desired_exams(rows_a, "2026-2027-1")
    check("考试：认出 2 场，1 场时间待定（日志只给格式）", len(ex) == 2 and bad == ["时间待定"])
    check("考试：日志里的格式不含数字", X.mask("2027-01-05 08:00") == "9999-99-99 99:99")
    v = ex[next(u for u in ex if any("高等数学" in x for x in ex[u][0]))][0]
    check("考试：标题含考场和座位号", "SUMMARY:考试：高等数学 J7-115 座位12" in v)
    check("考试：两个提醒（提前一天、一小时）", "TRIGGER:-PT1440M" in v and "TRIGGER:-PT60M" in v and v[-1] == "END:VEVENT")
    check("考试：备注里有座位号和来源", any(x.startswith("DESCRIPTION:") and "座位号：12" in x for x in v))
    check("考试：同一门课两场时 UID 不重复",
          len(X.desired_exams([exam_row("物理", "2026-11-01 08:00~10:00"), exam_row("物理", "2027-01-09 08:00~10:00")], "t")[0]) == 2)

    # 同步流程
    d_base, _ = desired_of(base)
    cal, st = FakeCal(), {"events": {}, "notices": {"initialized_terms": [], "seen": []}}
    past = exam_row("期中测验", "2026-11-20 08:00~10:00", kch="X009")

    def go(rows, protect=None):
        d = dict(d_base)
        d.update(X.desired_exams(rows, "2026-2027-1")[0])
        return sync.plan_and_apply(cal, st, d, NOW, dry_run=False, protect=protect)

    s = go(rows_a + [past])
    exams_in_cal = lambda: [u for u in cal.items if X.is_exam_uid(u)]  # noqa: E731
    check("考试同步：3 场写进日历", s["created"] == 40 + 3 and len(exams_in_cal()) == 3)

    s = go([], protect=X.is_exam_uid)
    check("考试同步：列表为空时不删已有考试", s["deleted"] == 0 and len(exams_in_cal()) == 3
          and len([u for u in st["events"] if X.is_exam_uid(u)]) == 3)

    moved = [exam_row("高等数学", "2027-01-06 08:00~10:00", "J7-201", "5")]
    uid_math = next(u for u in exams_in_cal() if "高等数学" in cal.items[u][0])
    s = go(moved + [past])
    check("考试同步：改时间考场原地更新，撤掉的未来考试删除，已考完的保留",
          s["updated"] == 1 and s["deleted"] == 1 and uid_math in cal.items and "20270106T080000" in cal.items[uid_math][0]
          and not any("大学英语" in cal.items[u][0] for u in exams_in_cal()) and any("期中测验" in cal.items[u][0] for u in exams_in_cal()))

    s = go(moved)
    check("考试同步：已考完的从记录里消失也不删", s["deleted"] == 0 and any("期中测验" in cal.items[u][0] for u in exams_in_cal()))

    cal.user_edit(uid_math)
    s = go([exam_row("高等数学", "2027-01-08 08:00~10:00")])
    check("考试同步：你改过的考试不再覆盖", s["kept_user"] >= 1 and "20270106T080000" in cal.items[uid_math][0])


if __name__ == "__main__":
    main()
