"""课表变化提醒：和上次记录的课表比，按课程列出新增、取消、变动

只比课程本身（课程名、教师、星期、节次、周次、教室），不比日程内容，
所以切换节假日模式、进度编号变化之类不会触发提醒。
"""
import hashlib

from . import timetable as T


def snapshot(courses):
    """课程列表 → 可存进 state 的简单结构（排好序，便于比较）"""
    items = [{"n": c.name, "t": c.teacher or "", "d": int(c.weekday), "i": sorted(int(x) for x in c.indexes),
              "w": sorted(int(x) for x in c.weeks), "r": c.room or ""} for c in courses]
    return sorted(items, key=lambda x: (x["n"], x["d"], x["i"], x["w"], x["r"], x["t"]))


def fmt_weeks(weeks):
    """[1,2,3,5,7,8] → '1-3,5,7-8周'"""
    ws = sorted(set(weeks))
    if not ws:
        return ""
    parts, a = [], ws[0]
    prev = a
    for w in ws[1:] + [None]:
        if w is not None and w == prev + 1:
            prev = w
            continue
        parts.append(str(a) if a == prev else "%d-%d" % (a, prev))
        if w is not None:
            a = prev = w
    return "第" + ",".join(parts) + "周"


def fmt_entry(x):
    idx = x["i"]
    slot = ("第%d节" % idx[0]) if len(idx) == 1 else ("第%d-%d节" % (idx[0], idx[-1])) if idx else ""
    room = x["r"] if x["r"] and x["r"] != "未知教室" else ""
    return " ".join(p for p in (T.WD_NAME[x["d"]] + slot, fmt_weeks(x["w"]), room) if p)


def _key(x):
    return "%s|%d|%s|%s|%s|%s" % (x["n"], x["d"], x["i"], x["w"], x["r"], x["t"])


def diff(old, new, skip_names=()):
    """返回 {"added": {课程名: [条目]}, "removed": {...}, "changed": {课程名: (原条目, 现条目)}}
    skip_names：这次已经发过调课提醒的课程，不再重复提醒"""
    def group(items):
        g = {}
        for x in items:
            g.setdefault(x["n"], []).append(x)
        return g

    go, gn = group(old), group(new)
    out = {"added": {}, "removed": {}, "changed": {}}
    for name in sorted(set(go) | set(gn)):
        if name in skip_names:
            continue
        a, b = go.get(name, []), gn.get(name, [])
        if not a:
            out["added"][name] = b
        elif not b:
            out["removed"][name] = a
        else:
            ka, kb = {_key(x) for x in a}, {_key(x) for x in b}
            if ka != kb:
                out["changed"][name] = ([x for x in a if _key(x) not in kb], [x for x in b if _key(x) not in ka])
    return out


def counts(d):
    return len(d["added"]), len(d["removed"]), len(d["changed"])


def describe(d):
    """→ (标题, 正文)；没有变化返回 None"""
    names = list(d["added"]) + list(d["removed"]) + list(d["changed"])
    if not names:
        return None
    lines = []
    for name, xs in d["added"].items():
        lines.append("新增：%s（%s）" % (name, "；".join(fmt_entry(x) for x in xs)))
    for name, xs in d["removed"].items():
        lines.append("取消：%s（原来 %s）" % (name, "；".join(fmt_entry(x) for x in xs)))
    for name, (a, b) in d["changed"].items():
        lines.append("变动：%s" % name)
        for x in a:
            lines.append("  原来：%s%s" % (fmt_entry(x), "（%s）" % x["t"] if x["t"] and any(y["t"] != x["t"] for y in b) else ""))
        for x in b:
            lines.append("  现在：%s%s" % (fmt_entry(x), "（%s）" % x["t"] if x["t"] and any(y["t"] != x["t"] for y in a) else ""))
    head = names[0] if len(names) == 1 else "%s 等 %d 门" % (names[0], len(names))
    if len(names) == 1:
        kind = "新增" if d["added"] else "取消" if d["removed"] else "变动"
        title = "课表变化：%s%s" % (kind, head)
    else:
        title = "课表变化：%s" % head
    body = "\n".join(lines) + "\n（教务系统里的课表变了，日历里的课程已按新课表更新）"
    return title, body


def notice_uid(term, body):
    return "sdust-notice-chg-" + hashlib.sha1(("%s|%s" % (term, body)).encode("utf-8")).hexdigest()[:12]
