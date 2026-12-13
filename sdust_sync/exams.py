"""考试安排 → 日程

数据来自教务系统“我的考试 → 考试安排查询”（/jsxsd/xsks/xsksap_list，JSON）。
字段名取自该页面的表格配置：
  kssj 考试时间  js_mc 考场  ksxq 考试校区  kch 课程编号  kskcmc 课程名称  jsxm 授课教师
  zwh 座位号  zkzh 准考证号  ksccmc 考试场次  bzywmc 备注
考试安排一般在考前才出现在系统里，考完一段时间后又会被清掉；所以列表为空时不删除日历里已有的考试。
"""
import hashlib
import re
from datetime import datetime

from . import timetable as T

PREFIX_PART = "-exam-"
DEFAULT_ALARMS = (24 * 60, 60)  # 提前一天、提前一小时

_DATE = r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?"
_TIME = r"(\d{1,2})\s*[:：]\s*(\d{2})"
_SEP = r"\s*(?:-|~|～|—|－|至|到)+\s*"


def _s(v):
    return "" if v is None else str(v).strip()


def mask(text):
    """把数字换成 9，用于在（可能公开的）日志里说明格式而不泄露内容"""
    return re.sub(r"\d", "9", _s(text))[:40]


def parse_time(text):
    """'2027-01-05 08:00~10:00' 等写法 → (开始, 结束)；认不出返回 None。
    也认：'2027-01-05 08:00-2027-01-05 10:00'、'2027年1月5日 8:00至10:00'、
    '2027-01-05(星期二) 08:00-10:00'。没有结束时间时按 2 小时算。"""
    s = _s(text)
    m = re.search(_DATE + r"[^\d]*?" + _TIME + r"(?:" + _SEP + r"(?:" + _DATE + r"[^\d]*?)?" + _TIME + r")?", s)
    if not m:
        return None
    g = m.groups()
    try:
        y, mo, d = int(g[0]), int(g[1]), int(g[2])
        start = datetime(y, mo, d, int(g[3]), int(g[4]))
        if g[8] is not None:
            if g[5] is not None:
                y, mo, d = int(g[5]), int(g[6]), int(g[7])
            end = datetime(y, mo, d, int(g[8]), int(g[9]))
        else:
            end = start.replace(hour=min(start.hour + 2, 23))
    except ValueError:
        return None
    if end <= start:
        return None
    return start, end


def _alarm_lines(summary, minutes):
    out = []
    for n in minutes:
        if n and n > 0:
            out += ["BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:" + T.esc(summary), "TRIGGER:-PT%dM" % n, "END:VALARM"]
    return out


def parse_alarms(text):
    """'1440,60' → (1440, 60)；空或 0 表示不提醒"""
    vals = []
    for p in re.split(r"[,，\s]+", _s(text)):
        if p.isdigit() and int(p) > 0:
            vals.append(int(p))
    return tuple(vals)


def exam_uid(term, row, start, used):
    key = "%s|%s" % (_s(row.get("kch")), T.normalize_name(row.get("kskcmc")))
    uid = "sdust-%s%s%s" % (term, PREFIX_PART, hashlib.sha1(key.encode("utf-8")).hexdigest()[:12])
    if uid in used:  # 同一门课有两场（比如期中、期末）：再按日期区分
        key += "|" + start.strftime("%Y%m%d%H%M")
        uid = "sdust-%s%s%s" % (term, PREFIX_PART, hashlib.sha1(key.encode("utf-8")).hexdigest()[:12])
    k = 2
    base = uid
    while uid in used:
        uid, k = "%s-%d" % (base, k), k + 1
    used.add(uid)
    return uid


def desired_exams(rows, term, alarms=DEFAULT_ALARMS):
    """返回 ({uid: (vevent_lines, hash, end)}, [认不出的时间格式])"""
    out, used, bad = {}, set(), []
    for r in sorted(rows or [], key=lambda r: (_s(r.get("kssj")), _s(r.get("kch")))):
        name = T.normalize_name(r.get("kskcmc")) or _s(r.get("kch")) or "考试"
        when = parse_time(r.get("kssj"))
        if not when:
            bad.append(mask(r.get("kssj")) or "（空）")
            continue
        start, end = when
        room, seat = _s(r.get("js_mc")), _s(r.get("zwh"))
        summary = "考试：" + name + (" " + T.normalize_room(room) if room else "") + (" 座位%s" % seat if seat else "")
        info = [("考场", room), ("考试校区", _s(r.get("ksxq"))), ("座位号", seat), ("准考证号", _s(r.get("zkzh"))),
                ("考试场次", _s(r.get("ksccmc"))), ("课程编号", _s(r.get("kch"))), ("授课教师", _s(r.get("jsxm"))),
                ("备注", _s(r.get("bzywmc")))]
        desc = "\n".join("%s：%s" % kv for kv in info if kv[1])
        desc += "\n（来自教务系统考试安排，请以学校通知和准考证为准）"
        uid = exam_uid(term, r, start, used)
        v = T.vevent_lines(uid, summary, start, end, desc, T.room_to_location(room, ""), alarm=0)
        v = v[:-1] + _alarm_lines(summary, alarms) + v[-1:]
        out[uid] = (v, T.content_hash(v), end)
    return out, bad


def is_exam_uid(uid):
    return PREFIX_PART in uid
