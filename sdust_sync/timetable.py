"""课表 xls 解析与日程生成（与网页版 core.js 保持同一套规则）"""
import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

SLOT = {"第一大节": [1, 2], "第二大节": [3, 4], "第三大节": [5, 6], "第四大节": [7, 8], "第五大节": [9, 10]}
WEEKDAY = {"星期一": 1, "星期二": 2, "星期三": 3, "星期四": 4, "星期五": 5, "星期六": 6, "星期日": 7, "星期天": 7}
WD_NAME = ["", "周一", "周二", "周三", "周四", "周五", "周六", "周日"]
DEFAULT_TIMES = ["08:00", "10:10", "14:00", "16:10", "19:00"]
DEFAULT_DURATION = 110


@dataclass
class Course:
    name: str
    teacher: str
    room: str
    weekday: int
    weeks: list
    indexes: list
    kind: str = ""
    location: str = ""


@dataclass
class Event:
    course: Course
    week: int
    start: datetime
    end: datetime
    num: int
    total: int
    week_num: int
    week_total: int
    next_info: str = ""
    next_date: str = ""


@dataclass
class Parsed:
    term: str = ""
    title: str = ""
    courses: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    error: str = ""


def _s(v):
    return "" if v is None else str(v)


def normalize_name(s):
    s = re.sub(r"（[^）]*）", "", _s(s).strip())
    s = re.sub(r"\([^)]*\)", "", s)
    return re.sub(r"\s+", " ", s).strip()


def normalize_room(s):
    c = _s(s).strip()
    m = re.match(r"^[^()（）]*[(（]([^()（）]*)[)）]$", c)
    if m and m.group(1).strip():
        c = m.group(1).strip()
    return re.sub(r"^Js(\d+)", r"S\1", c)


def room_to_location(room, name):
    if not room:
        return ""
    room = normalize_room(room)
    if room in ("未知教室", "线上虚拟教室") or "体育" in _s(name):
        return ""
    if "线上" in room or "虚拟" in room:
        return room
    m = re.match(r"^(J\d+)-\d+室?$", room) or re.match(r"^(S\d+)-\d+室?$", room)
    if m:
        return "山东科技大学" + m.group(1)
    m = re.match(r"^(JB区[^-室]+)", room)
    if m:
        return "山东科技大学" + m.group(1)
    if re.match(r"^实训.+-\d+室?$", room):
        return "山东科技大学工程实训大楼"
    m = re.match(r"^([^-]*?[^\d-])[A-Z]?\d+.*$", room)
    if m:
        return "山东科技大学" + m.group(1)
    return "山东科技大学" + room


def parse_weeks(text):
    text = _s(text)
    if not text:
        return []
    odd, even = "单" in text, "双" in text
    text = re.sub(r"[，、；]", ",", text)
    text = re.sub(r"\[(单|双)?周\]", "", text)
    text = re.sub(r"[(（](单|双)[)）]", "", text)
    weeks = set()
    for part in text.split(","):
        part = part.strip()
        r = re.search(r"(\d+)\s*[-~～－—至]\s*(\d+)", part)
        if r:
            weeks.update(range(int(r.group(1)), int(r.group(2)) + 1))
            continue
        n = re.search(r"(\d+)", part)
        if n:
            weeks.add(int(n.group(1)))
    out = sorted(weeks)
    if odd and not even:
        out = [w for w in out if w % 2 == 1]
    elif even and not odd:
        out = [w for w in out if w % 2 == 0]
    return out


def parse_indexes(text):
    m = re.search(r"(\d+)\s*(?:[-~～－—至]\s*(\d+))?\s*节", _s(text))
    if not m:
        return []
    s, e = int(m.group(1)), int(m.group(2) or m.group(1))
    return list(range(s, e + 1))


def _is_info(line):
    return bool(re.search(r"[;；]", line)) and "周" in line


def parse_cell(text):
    lines = [l.strip() for l in re.split(r"\r?\n", _s(text)) if l.strip()]
    out, i = [], 0
    while i < len(lines):
        name, teacher, weeks, room, idx, step, kind = lines[i], "未知教师", [], "未知教室", [], 4, ""
        info = lines[i + 1] if i + 1 < len(lines) else None
        if info is not None:
            if _is_info(info):
                parts = [p.strip() for p in re.split(r"[;；]", info)]
                teacher = parts[0] or "未知教师"
                wk = next((p for p in parts[1:] if "周" in p), "")
                weeks = parse_weeks(wk)
                for p in parts[1:]:
                    idx = parse_indexes(p)
                    if idx:
                        break
                j = i + 2
                while j < len(lines) and not (j + 1 < len(lines) and _is_info(lines[j + 1])):
                    if re.match(r"^\S{1,6}学时$", lines[j]):
                        kind = lines[j]
                    else:
                        room = lines[j]
                    j += 1
                step = j - i
            else:
                tm = re.match(r"^([^(（]+)[(（][^)）]*[)）]", info)
                teacher = tm.group(1).strip() if tm else info
                if i + 2 < len(lines):
                    weeks = parse_weeks(lines[i + 2])
                if i + 3 < len(lines):
                    room = lines[i + 3]
        if name and weeks:
            out.append({"name": normalize_name(name), "teacher": teacher, "weeks": weeks, "room": normalize_room(room),
                        "indexes": idx, "kind": re.sub(r"学时$", "", kind)})
        i += step
    return out


def parse_rows(rows):
    """rows：二维列表，第一行对应 Excel 第一行"""
    p = Parsed()
    header, days = -1, []
    for r in range(min(8, len(rows))):
        row = rows[r] or []
        found = [(c, WEEKDAY[_s(row[c]).strip()]) for c in range(1, len(row)) if _s(row[c]).strip() in WEEKDAY]
        if found:
            header, days = r, found
            break
    for h in range(max(header, 0)):
        line = " ".join(_s(x) for x in (rows[h] or [])).strip()
        if not p.title and "课表" in line:
            p.title = line
        t = re.search(r"(\d{4})\s*-\s*(\d{4})\s*-\s*([123])", line)
        if t and not p.term:
            p.term = "%s-%s-%s" % t.groups()
    if header < 0:
        p.error = "没有找到星期标题行"
        return p
    raw = []
    for i in range(header + 1, len(rows)):
        row = rows[i] or []
        joined = " ".join(_s(x) for x in row)
        nm = re.search(r"备注[：:]\s*(.*)$", joined)
        if nm:
            p.notes += [s.strip() for s in re.split(r"[;；]", nm.group(1)) if s.strip()]
            continue
        label = _s(row[0] if row else "")
        if "第" not in label:
            continue
        slot = SLOT.get(label.strip().split("\n")[0].strip(), [])
        if not slot:
            continue
        for col, wd in days:
            cell = row[col] if col < len(row) else None
            if cell is None or not _s(cell).strip():
                continue
            for c in parse_cell(cell):
                raw.append(Course(c["name"], c["teacher"], c["room"], wd, c["weeks"], c["indexes"] or slot, c["kind"]))
    # 与原版一致：按 (课程, 教师, 教室) 归并顺序展开
    order, groups = [], {}
    for c in raw:
        k = (c.name, c.teacher, c.room)
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(c)
    for k in order:
        for c in groups[k]:
            c.location = room_to_location(c.room, c.name)
            p.courses.append(c)
    return p


def monday_of(d):
    return d - timedelta(days=d.weekday())


def _slot_time(index, times):
    t = times[(index - 1) // 2] if (index - 1) // 2 < len(times) else "08:00"
    h, m = t.split(":")
    return int(h), int(m)


def _at(start, week, weekday, hm, plus=0):
    d = monday_of(start) + timedelta(days=(week - 1) * 7 + weekday - 1)
    return datetime(d.year, d.month, d.day, hm[0], hm[1]) + timedelta(minutes=plus)


def class_date(start, week, weekday):
    return monday_of(start) + timedelta(days=(week - 1) * 7 + weekday - 1)


def build_events(courses, start, times=None, duration=DEFAULT_DURATION, skip_dates=None):
    """skip_dates：不上课的日期（放假）。这些日子的课不生成，也不计入“第几次课、共几次”"""
    times = times or DEFAULT_TIMES
    skip = skip_dates or set()
    by_key = {}
    for c in courses:
        by_key.setdefault((c.name, c.teacher), [])
        for w in c.weeks:
            if class_date(start, w, c.weekday) in skip:
                continue
            by_key[(c.name, c.teacher)].append((w, c.weekday, c.indexes[0]))
    for v in by_key.values():
        v.sort()
    evs = []
    for c in courses:
        allv = by_key[(c.name, c.teacher)]
        for w in c.weeks:
            if class_date(start, w, c.weekday) in skip:
                continue
            pos = allv.index((w, c.weekday, c.indexes[0]))
            this_week = [e for e in allv if e[0] == w]
            week_pos = this_week.index(allv[pos])
            nxt = allv[pos + 1] if pos + 1 < len(allv) else None
            info, nd = "", ""
            if nxt:
                diff, wn = nxt[0] - w, WD_NAME[nxt[1]]
                info = ("本" + wn) if diff == 0 else ("下" + wn) if diff == 1 else ("%d周后%s" % (diff, wn)) if diff <= 4 else ("第%d周%s" % (nxt[0], wn))
                ndt = _at(start, nxt[0], nxt[1], (0, 0))
                nd = ndt.strftime("%Y/%m/%d")
            evs.append(Event(c, w, _at(start, w, c.weekday, _slot_time(c.indexes[0], times)),
                             _at(start, w, c.weekday, _slot_time(c.indexes[-1], times), duration),
                             pos + 1, len(allv), week_pos + 1, len(this_week), info, nd))
    evs.sort(key=lambda e: e.start)
    return evs


def title(c, with_room=True):
    if not with_room or c.room == "未知教室":
        return c.name
    return "%s - %s" % (c.name, c.room)


def description(e, progress=True):
    lines = ["任课教师：" + e.course.teacher, "本周周次：第%d周" % e.week]
    if e.course.kind:
        lines.append("课程类型：" + e.course.kind)
    if progress:
        lines.append("课程进度：第%d次课，共%d次课，剩%d次课" % (e.num, e.total, e.total - e.num))
        lines.append("本周进度：第%d次课，共%d次课，剩%d次课" % (e.week_num, e.week_total, e.week_total - e.week_num))
        if e.next_info:
            lines.append("下次上课：" + ("%s(%s)" % (e.next_date, e.next_info) if e.next_date else e.next_info))
    return "\n".join(lines)


# ---------- iCalendar ----------

def esc(s):
    return _s(s).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n")


def fold(line):
    out, cur, n, limit = [], "", 0, 75
    for ch in line:
        b = len(ch.encode("utf-8"))
        if n + b > limit:
            out.append(cur)
            cur, n = " ", 1
        cur += ch
        n += b
    out.append(cur)
    return "\r\n".join(out)


VTIMEZONE = ["BEGIN:VTIMEZONE", "TZID:Asia/Shanghai", "BEGIN:STANDARD", "DTSTART:19700101T000000",
             "TZOFFSETFROM:+0800", "TZOFFSETTO:+0800", "TZNAME:CST", "END:STANDARD", "END:VTIMEZONE"]


def vevent_lines(uid, summary, start, end, desc="", location="", alarm=0, stamp=None, alarm_at_start=False):
    L = ["BEGIN:VEVENT", "UID:" + uid,
         "DTSTAMP:" + (stamp or datetime.utcnow()).strftime("%Y%m%dT%H%M%SZ"),
         "DTSTART;TZID=Asia/Shanghai:" + start.strftime("%Y%m%dT%H%M%S"),
         "DTEND;TZID=Asia/Shanghai:" + end.strftime("%Y%m%dT%H%M%S"),
         "SUMMARY:" + esc(summary)]
    if desc:
        L.append("DESCRIPTION:" + esc(desc))
    if location:
        L.append("LOCATION:" + esc(location))
    if alarm_at_start:
        L += ["BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:" + esc(summary), "TRIGGER:PT0M", "END:VALARM"]
    elif alarm and alarm > 0:
        L += ["BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:" + esc(summary), "TRIGGER:-PT%dM" % alarm, "END:VALARM"]
    L.append("END:VEVENT")
    return L


def allday_lines(uid, summary, first, last, desc="", stamp=None):
    """全天日程，覆盖 first..last（含两端）"""
    L = ["BEGIN:VEVENT", "UID:" + uid,
         "DTSTAMP:" + (stamp or datetime.utcnow()).strftime("%Y%m%dT%H%M%SZ"),
         "DTSTART;VALUE=DATE:" + first.strftime("%Y%m%d"),
         "DTEND;VALUE=DATE:" + (last + timedelta(days=1)).strftime("%Y%m%d"),
         "SUMMARY:" + esc(summary), "TRANSP:TRANSPARENT"]
    if desc:
        L.append("DESCRIPTION:" + esc(desc))
    L.append("END:VEVENT")
    return L


def calendar_text(vevents, name="课表"):
    L = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//sdust-timetable//sync//ZH", "CALSCALE:GREGORIAN",
         "X-WR-CALNAME:" + esc(name), "X-WR-TIMEZONE:Asia/Shanghai"] + VTIMEZONE
    for v in vevents:
        L += v
    L.append("END:VCALENDAR")
    return "\r\n".join(fold(x) for x in L) + "\r\n"


KEY_FIELDS = ("SUMMARY", "DTSTART", "DTEND", "LOCATION", "DESCRIPTION")


def vevent_props(lines):
    """VEVENT（不含 VALARM）的属性：{名称: 值}。lines 可以是未折行的行列表，也可以是 ics 文本"""
    if isinstance(lines, str):
        raw = lines.replace("\r\n", "\n").split("\n")
        lines = []
        for l in raw:
            if l[:1] in (" ", "\t") and lines:
                lines[-1] += l[1:]
            else:
                lines.append(l)
    props, inside, depth = {}, False, 0
    for l in lines:
        if l == "BEGIN:VEVENT":
            inside = True
            continue
        if not inside:
            continue
        if l == "END:VEVENT":
            break
        if l.startswith("BEGIN:"):
            depth += 1
            continue
        if l.startswith("END:"):
            depth -= 1
            continue
        if depth or ":" not in l:
            continue
        k, v = l.split(":", 1)
        props.setdefault(k.split(";", 1)[0].upper(), v)
    return props


def key_hash(lines):
    """只看标题、时间、地点、备注：判断是不是“人”改过"""
    p = vevent_props(lines)
    for k in ("DTSTART", "DTEND"):
        v = p.get(k, "")
        if re.match(r"^\d{8}T\d{6}Z$", v):  # UTC 写法换算回北京时间再比较
            p[k] = (datetime.strptime(v, "%Y%m%dT%H%M%SZ") + timedelta(hours=8)).strftime("%Y%m%dT%H%M%S")
    body = "\n".join("%s=%s" % (k, p.get(k, "")) for k in KEY_FIELDS)
    return hashlib.sha1(body.encode("utf-8")).hexdigest()[:16]


def changed_fields(ours, theirs):
    a, b = vevent_props(ours), vevent_props(theirs)
    skip = {"DTSTAMP", "LAST-MODIFIED", "SEQUENCE", "CREATED"}
    return sorted(k for k in set(a) | set(b) if k not in skip and a.get(k) != b.get(k))


def content_hash(vevent):
    """不含 DTSTAMP 的内容指纹，用来判断日程是否需要更新"""
    body = "\n".join(x for x in vevent if not x.startswith("DTSTAMP:"))
    return hashlib.sha1(body.encode("utf-8")).hexdigest()[:16]


def event_uid(term, e, used):
    base = "sdust-%s-%s" % (term, hashlib.sha1(("%s|%d|%d|%d" % (e.course.name, e.week, e.course.weekday, e.course.indexes[0])).encode("utf-8")).hexdigest()[:12])
    uid, k = base, 2
    while uid in used:
        uid, k = "%s-%d" % (base, k), k + 1
    used.add(uid)
    return uid


def desired_events(parsed, start, alarm=15, with_room=True, progress=True, times=None, duration=DEFAULT_DURATION,
                   holidays=None, holiday_mode="skip"):
    """返回 {uid: (vevent_lines, hash, end_datetime)}
    holidays：sdust_sync.holidays.Holidays；holiday_mode：skip（放假的课不排）/ mark（照排，标题加【放假】）/ off（不处理）"""
    out, used = {}, set()
    use = holidays is not None and holiday_mode in ("skip", "mark")
    skip = set(holidays.off) if use and holiday_mode == "skip" else None
    for e in build_events(parsed.courses, start, times, duration, skip_dates=skip):
        uid = event_uid(parsed.term, e, used)
        name, desc = title(e.course, with_room), description(e, progress)
        off = holidays.off.get(e.start.date()) if use else None
        if off:  # 只有 mark 模式会走到这里
            name, desc = "【放假】" + name, "当天放假：%s\n%s" % (off, desc)
        v = vevent_lines(uid, name, e.start, e.end, desc, e.course.location, alarm)
        out[uid] = (v, content_hash(v), e.end)
    if not use or not parsed.courses:
        return out
    # 学期范围内的放假、调休上班日，各加一条全天日程
    first = monday_of(start)
    last = first + timedelta(days=7 * max(w for c in parsed.courses for w in c.weeks) - 1)
    seen = set()
    for name, a, b in holidays.periods:
        a2, b2 = max(a, first), min(b, last)
        if a2 > b2 or (a2, b2, name) in seen:
            continue
        seen.add((a2, b2, name))
        uid = "sdust-%s-off-%s" % (parsed.term, a2.strftime("%Y%m%d"))
        if uid in out:
            continue
        days = (b2 - a2).days + 1
        v = allday_lines(uid, "放假：%s" % name if days == 1 else "放假：%s（%d 天）" % (name, days), a2, b2,
                         "这几天的课%s。数据来自国务院办公厅节假日安排或你在 holidays.json 里的补充。" %
                         ("没有排进日历" if holiday_mode == "skip" else "标题前加了【放假】"))
        out[uid] = (v, content_hash(v), datetime(b2.year, b2.month, b2.day, 23, 59))
    for d, note in sorted(holidays.work.items()):
        if first <= d <= last:
            uid = "sdust-%s-work-%s" % (parsed.term, d.strftime("%Y%m%d"))
            text = note if "补" in note and "调休" not in note else "%s：留意学校补课安排" % note
            v = allday_lines(uid, text, d, d, "国家安排这天上班，学校通常会通知补哪天的课；日历里没有自动排课。")
            out[uid] = (v, content_hash(v), datetime(d.year, d.month, d.day, 23, 59))
    return out


def guess_start(term):
    """教务系统取不到第 1 周时的兜底估算（与网页版一致）"""
    known = {"2025-2026-1": date(2025, 9, 1), "2026-2027-1": date(2026, 8, 31)}
    if term in known:
        return known[term]
    m = re.match(r"(\d{4})-(\d{4})-([123])", term or "")
    if not m:
        return None
    y1, n = int(m.group(1)), int(m.group(3))
    s = date(y1, 9, 1)
    fall = s + timedelta(days=(7 - s.weekday()) % 7) if s.weekday() >= 5 else monday_of(s)
    if n == 1:
        return fall
    d = fall + timedelta(weeks=26)
    return d + timedelta(weeks=20) if n == 3 else d
