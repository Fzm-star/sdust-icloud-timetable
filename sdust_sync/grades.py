"""成绩公布提醒

数据来自教务系统“课程成绩查询”（/jsxsd/kscj/cjcx_list，JSON，一次取全部学期）。
用到的字段：cj0708id 成绩记录编号、xnxqid 开课学期、kch 课程编号、kc_mc 课程名称、
zcjstr 成绩（数字或 优/良/中/及格 等）、jd 绩点、xf 学分、ksxz 考试性质（正常考试、补考一…）。

同步记录里只存“见过哪些成绩记录”（编号），不存分数；出现新记录时写一条带提醒的日程。
"""
import hashlib

from . import timetable as T

MODES = ("detail", "name", "off")


def _s(v):
    return "" if v is None else str(v).strip()


def record_key(r):
    k = _s(r.get("cj0708id"))
    if k:
        return k
    return "|".join(_s(r.get(f)) for f in ("xnxqid", "kch", "kc_mc", "ksxz"))


def new_records(rows, seen):
    """rows 里还没见过的记录（按学期、课程名排好）"""
    seen = set(seen or [])
    out = [r for r in rows or [] if isinstance(r, dict) and record_key(r) not in seen]
    return sorted(out, key=lambda r: (_s(r.get("xnxqid")), _s(r.get("kc_mc"))))


def _line(r, detail):
    name = T.normalize_name(r.get("kc_mc")) or _s(r.get("kch")) or "某课程"
    extra = []
    kind = _s(r.get("ksxz"))
    if kind and kind != "正常考试":
        extra.append(kind)
    if detail:
        score = _s(r.get("zcjstr")) or _s(r.get("zcj"))
        if score:
            extra.append("成绩 " + score)
        if _s(r.get("jd")):
            extra.append("绩点 " + _s(r.get("jd")))
        if _s(r.get("xf")):
            extra.append("学分 " + _s(r.get("xf")))
    term = _s(r.get("xnxqid"))
    return "%s%s%s" % (name, "（%s）" % term if term else "", "：" + "，".join(extra) if extra else "")


def describe(records, mode="detail"):
    """→ (标题, 正文)；mode：detail 写成绩，name 只写课程名"""
    if not records:
        return None
    names = []
    for r in records:
        n = T.normalize_name(r.get("kc_mc")) or _s(r.get("kch")) or "某课程"
        if n not in names:
            names.append(n)
    title = "成绩公布：" + (names[0] if len(names) == 1 else "%s 等 %d 门" % (names[0], len(names)))
    body = "\n".join(_line(r, mode == "detail") for r in records)
    body += "\n（来自教务系统课程成绩查询，以教务系统为准）"
    return title, body


def notice_uid(records):
    keys = "|".join(sorted(record_key(r) for r in records))
    return "sdust-notice-grade-" + hashlib.sha1(keys.encode("utf-8")).hexdigest()[:12]
