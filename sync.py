"""
SDUST 课表 → iCloud 日历 自动同步

每次运行：
  1. 登录教务系统，下载当前学期课表，读出第 1 周日期和调停课记录；
  2. 把每一次课写进 iCloud 里指定的日历（默认“课表”）：新增、更新、删除；
  3. 发现新的调停课记录时，在日历里加一条带提醒的“调课提醒”；课表本身变了（新增、取消、改时间教室）时，
     加一条带提醒的“课表变化”（已经发过调课提醒的课程不重复提醒）；
  4. 读取考试安排，把每场考试写进同一个日历（考场、座位号写在标题和备注里，默认提前一天和一小时提醒）；
  5. 有新公布的成绩时，加一条带提醒的“成绩公布”（假期里课表为空时也照常检查）。

保护规则：
  - 只管理本程序创建的日程（文件名以 sdust- 开头），不碰日历里的其他内容；
  - 你在手机上改过或删过的课，程序以后不再改动它；
  - 已经结束的课不再改动；
  - 课表解析结果为空或一次要删太多时，停止删除并报错，避免误删。

需要的环境变量（GitHub 里配置为 Secrets）：
  JW_USER、JW_PASS              教务系统账号、密码
  ICLOUD_USER、ICLOUD_APP_PASSWORD   Apple ID、App 专用密码
可选：CALENDAR_NAME（默认 课表）、ALARM_MINUTES（默认 15，0 为不提醒）
      EXAMS（默认 on，off 为不同步考试）、EXAM_ALARMS（考试提前几分钟提醒，逗号分隔，默认 1440,60）
      GRADE_NOTICE（成绩公布提醒：detail 写成绩，默认；name 只写课程名；off 不提醒）

用法：python sync.py [--dry-run] [--state state/state.json] [--holidays holidays.json]
"""
import argparse
import getpass
import hashlib
import io
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import xlrd

from sdust_sync import changes as C
from sdust_sync import exams as X
from sdust_sync import grades as G
from sdust_sync import timetable as T
from sdust_sync.holidays import Holidays
from sdust_sync.icloud import CalDAV, CalDAVError
from sdust_sync.jw import JW, JWError, JWRefused, adjustment_key, describe_adjustment

for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

BJ = timezone(timedelta(hours=8))
MAX_DELETE_RATIO = 0.3
WATCHDOG_MINUTES = float(os.environ.get("WATCHDOG_MINUTES", "12"))
# 北京时间 22:00 到次日 08:00：学校防火墙常在这段时间拒绝访问，被拒时安静跳过，不发失败邮件
NIGHT_START, NIGHT_END = 22, 8
STAGE = ["启动"]


def stage(name):
    """记录当前阶段并打印，看门狗超时时能说出卡在哪"""
    STAGE[0] = name
    print("… %s" % name, flush=True)


def start_watchdog(minutes):
    """总时间超过 minutes 就强制退出：网络请求被“慢慢滴数据”拖住时，普通超时管不到"""
    import threading

    def bite():
        print("错误：运行超过 %.0f 分钟仍未结束，强制退出。卡在阶段：%s" % (minutes, STAGE[0]), flush=True)
        os._exit(3)

    t = threading.Timer(minutes * 60, bite)
    t.daemon = True
    t.start()
    return t


def now_bj():
    return datetime.now(BJ).replace(tzinfo=None)


def is_night(t):
    return t.hour >= NIGHT_START or t.hour < NIGHT_END


def env_or_prompt(name, label, secret=False):
    v = os.environ.get(name, "").strip()
    if v:
        return v
    if sys.stdin.isatty():
        return (getpass.getpass if secret else input)(label).strip()
    raise SystemExit("缺少环境变量 %s" % name)


def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    s.setdefault("version", 1)
    s.setdefault("events", {})
    s.setdefault("notices", {"initialized_terms": [], "seen": []})
    return s


def save_state(path, s):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def state_core(s):
    """同步记录里除 last_run（每次运行都变）以外的部分，用来判断这次有没有真正的变化"""
    return json.dumps({k: v for k, v in s.items() if k != "last_run"}, ensure_ascii=False, sort_keys=True)


HEARTBEAT_DAYS = 30


def save_if_changed(path, s, baseline, last_run):
    """只有日程、提醒、课表、成绩等记录真的变了才写文件（连同 last_run）；
    没变就不动文件，工作流也就不会产生“更新同步记录”的提交。返回是否写了。
    例外：距上次保存超过 HEARTBEAT_DAYS 天时照样保存一次——公开仓库 60 天没有活动，GitHub 会自动停用定时任务"""
    if state_core(s) == baseline and os.path.exists(path):
        try:
            prev = datetime.strptime((s.get("last_run") or {}).get("time", ""), "%Y-%m-%d %H:%M")
            stale = datetime.strptime(last_run["time"], "%Y-%m-%d %H:%M") - prev >= timedelta(days=HEARTBEAT_DAYS)
        except (ValueError, KeyError, TypeError):
            stale = True
        if not stale:
            print("同步记录没有变化，不保存（本次结果见上方日志）")
            return False
        print("同步记录没有变化，但距上次保存已超过 %d 天，保存一次（避免 GitHub 停用长期没有提交的仓库的定时任务）" % HEARTBEAT_DAYS)
    s["last_run"] = last_run
    save_state(path, s)
    return True


def rows_from_xls(raw):
    sh = xlrd.open_workbook(file_contents=raw).sheet_by_index(0)
    return [[(None if v == "" else v) for v in sh.row_values(r)] for r in range(sh.nrows)]


def check_timetable(parsed, rows):
    """判断课表能不能用来同步：
    ok    —— 有课，正常同步
    empty —— 表格正常但没有课（假期、新学期课表还没排）：安静跳过，不算失败
    error —— 表格看起来有内容却解析不出来（多半是教务系统改了格式）：报错，让人来看"""
    if parsed.courses:
        return "ok", ""
    filled = sum(1 for r in rows if any(c not in (None, "") and str(c).strip() for c in (r or [])))
    if not parsed.error or filled <= 3:
        return "empty", "课表里暂时没有课程（可能是假期，或新学期课表还没排）"
    return "error", "课表解析失败（%s），可能是教务系统改了导出格式" % parsed.error


def notice_time(now):
    """提醒时间：至少留 5 分钟给手机同步，再取整到 5 分钟；深夜改到第二天 07:30"""
    t = (now + timedelta(minutes=10)).replace(second=0, microsecond=0)
    t -= timedelta(minutes=t.minute % 5)
    if t.hour >= 22:
        t = (t + timedelta(days=1)).replace(hour=7, minute=30)
    elif t.hour < 7:
        t = t.replace(hour=7, minute=30)
    return t


def fetch_school(user, pwd, want_exams=True, want_grades=True):
    jw = JW()
    stage("登录教务系统")
    jw.login(user, pwd)
    try:
        t0 = time.time()
        stage("读取当前学期")
        term = jw.current_term()
        stage("读取第 1 周日期")
        week1 = jw.week1_monday(term)
        stage("下载课表")
        raw = jw.download_timetable(term)
        print("已下载课表（%.1f KB，%.0f 秒）" % (len(raw) / 1024, time.time() - t0))
        try:
            stage("读取调停课记录")
            adjust = jw.adjustments(term)
        except JWError as e:
            print("警告：读取调停课记录失败（%s），本次不发调课提醒" % e)
            adjust = None
        exams = None
        if want_exams:
            try:
                stage("读取考试安排")
                exams = jw.exams(term)
            except JWError as e:
                print("警告：读取考试安排失败（%s），本次不改动日历里的考试" % e)
        grades = None
        if want_grades:
            try:
                stage("读取成绩")
                grades = jw.grades()
            except JWError as e:
                print("警告：读取成绩失败（%s），本次不检查成绩" % e)
    finally:
        stage("退出教务系统")
        jw.logout()
    return term, week1, raw, adjust, exams, grades


def plan_and_apply(cal, state, desired, now, dry_run, protect=None):
    """核心同步。返回统计数字。
    protect(uid) 为真的日程即使不在 desired 里也不删除、不停止跟踪（比如这次没取到考试安排）"""
    stats = dict(created=0, updated=0, adopted=0, deleted=0, unchanged=0, kept_user=0, kept_past=0, conflicts=0, failed=0, refreshed=0,
                 guarded=False)
    fields = {"system": {}, "user": {}}  # 只记字段名，用于日志说明
    server = cal.list_etags()
    events = state["events"]
    written = set()

    def note(kind, names):
        for n in names or ["(无法比对)"]:
            fields[kind][n] = fields[kind].get(n, 0) + 1

    def end_str(dt):
        return dt.strftime("%Y%m%dT%H%M")

    # 1) 应该存在的课
    for uid, (vevent, h, end) in desired.items():
        st, srv = events.get(uid), server.get(uid)
        ics = T.calendar_text([vevent])
        if st and st.get("user_changed"):
            stats["kept_user"] += 1
            if h != st.get("hash"):
                stats["conflicts"] += 1
            continue
        if st is None:
            if srv and end < now:
                # 日历里已有、同步记录里没有的已结束日程（记录丢失，或之前因放假等原因移出了记录）：
                # 可能被你改过（比如拖到了补课日），保持原样，不重写
                stats["kept_past"] += 1
                continue
            action = "adopt" if srv else "create"
        elif srv is None:
            # 你在手机上删掉了这节课：以后不再写回
            st["user_changed"] = "deleted"
            stats["kept_user"] += 1
            continue
        elif srv != st.get("etag"):
            # 版本号变了：读回来比对标题、时间、地点、备注，区分“你改的”和“iPhone/iCloud 自动补充的”
            ours = st.get("khash") or (T.key_hash(vevent) if h == st.get("hash") else None)
            code, text = cal.get(uid)
            if code == 404:
                st["user_changed"] = "deleted"
                stats["kept_user"] += 1
                continue
            theirs = T.key_hash(text) if code == 200 else None
            diff = T.changed_fields(vevent, text) if (code == 200 and h == st.get("hash")) else None
            if ours and theirs == ours:
                stats["refreshed"] += 1
                note("system", diff)
                if not dry_run:
                    st["etag"], st["khash"] = srv, ours
                if h == st.get("hash"):
                    stats["unchanged"] += 1
                    continue
                if end < now:
                    stats["kept_past"] += 1
                    continue
                action = "update"
            else:
                st["user_changed"] = "edited"
                stats["kept_user"] += 1
                note("user", diff)
                if h != st.get("hash"):
                    stats["conflicts"] += 1
                continue
        elif h == st.get("hash"):
            stats["unchanged"] += 1
            continue
        elif end < now:
            stats["kept_past"] += 1
            continue
        else:
            action = "update"
        if dry_run:
            stats[{"create": "created", "adopt": "adopted", "update": "updated"}[action]] += 1
            continue
        code, _ = cal.put(uid, ics, etag=srv if action != "create" else None, create=(action == "create"))
        if code in (200, 201, 204):
            events[uid] = {"hash": h, "khash": T.key_hash(vevent), "etag": "", "end": end_str(end)}
            written.add(uid)
            stats[{"create": "created", "adopt": "adopted", "update": "updated"}[action]] += 1
        elif code == 412:
            events.setdefault(uid, {"hash": h, "etag": srv or "", "end": end_str(end)})["user_changed"] = "edited"
            stats["kept_user"] += 1
        else:
            stats["failed"] += 1
            print("警告：写入失败 HTTP %s" % code)

    # 2) 不再存在的课（只处理本程序记录过的）
    gone = [u for u in list(events) if u not in desired and not u.startswith("sdust-notice-") and not (protect and protect(u))]
    deletable = [u for u in gone if server.get(u) and not events[u].get("user_changed")
                 and server.get(u) == events[u].get("etag") and events[u].get("end", "") >= end_str(now)]
    managed = len([u for u in events if not u.startswith("sdust-notice-")])
    if deletable and len(deletable) > 10 and len(deletable) > MAX_DELETE_RATIO * max(managed, 1):
        print("安全保护：这次要删除 %d 节课（共 %d 节），比例过高，已跳过所有删除。请检查课表是否正常。" % (len(deletable), managed))
        stats["failed"] += 1
        stats["guarded"] = True
        gone = []
    for uid in gone:
        if uid in deletable:
            if dry_run:
                stats["deleted"] += 1
                continue
            code = cal.delete(uid, events[uid].get("etag"))
            if code in (200, 204, 404):
                stats["deleted"] += 1
                events.pop(uid, None)
            elif code == 412:
                events.pop(uid, None)
                stats["kept_user"] += 1
            else:
                stats["failed"] += 1
        elif not dry_run:
            events.pop(uid, None)  # 已过去、被你改过或已不存在：保留日历里的样子，不再跟踪

    # 3) 用服务器上的最新 ETag 记录本次写入的日程
    if written and not dry_run:
        fresh = cal.list_etags()
        for uid in written:
            if uid in fresh:
                events[uid]["etag"] = fresh[uid]
            else:
                events.pop(uid, None)
                stats["failed"] += 1
    stats["fields"] = fields
    return stats


def handle_notices(cal, state, term, adjust, now, dry_run, collect=None):
    """collect：传入一个 set，收集这次发了提醒的课程名（课表变化提醒据此去重）"""
    if adjust is None:
        return 0
    nt = state["notices"]
    seen = set(nt.get("seen", []))
    keys = [(adjustment_key(r), r) for r in adjust]
    if term not in nt.get("initialized_terms", []):
        # 首次见到这个学期：已有记录只登记，不提醒（课表里已经包含这些调整）
        if not dry_run:
            nt.setdefault("initialized_terms", []).append(term)
            nt["seen"] = sorted(seen | {k for k, _ in keys})
        print("本学期首次运行：登记已有调停课记录 %d 条，不发提醒" % len(keys))
        return 0
    new = [(k, r) for k, r in keys if k not in seen]
    sent = 0
    for k, r in new:
        text = describe_adjustment(r)
        uid = "sdust-notice-" + hashlib.sha1(k.encode("utf-8")).hexdigest()[:12]
        start = notice_time(now)
        v = T.vevent_lines(uid, "调课提醒：" + text[:60], start, start + timedelta(minutes=10),
                           text + "\n（来自教务系统调停课记录，日历里的课程已按调整后的课表更新）", alarm_at_start=True)
        if collect is not None:
            collect.add(T.normalize_name(r.get("kcmc")))
        if dry_run:
            sent += 1
            continue
        code, _ = cal.put(uid, T.calendar_text([v]), create=True)
        if code in (200, 201, 204, 412):
            seen.add(k)
            sent += 1
        else:
            print("警告：写入调课提醒失败 HTTP %s" % code)
    if not dry_run:
        nt["seen"] = sorted(seen)
    return sent


def handle_changes(cal, state, term, courses, now, dry_run, skip_names=(), guarded=False):
    """课表和上次记录的比，有新增、取消、变动时写一条带提醒的日程。返回 (发出条数, (新增, 取消, 变动) 门数)"""
    snap = C.snapshot(courses)
    prev = state.get("timetable") or {}
    if prev.get("term") != term or "courses" not in prev:
        if not dry_run:
            state["timetable"] = {"term": term, "courses": snap}
        print("课表变化提醒：本学期首次记录课表（%d 条），不发提醒" % len(snap))
        return 0, (0, 0, 0)
    if guarded:
        print("课表变化提醒：这次触发了删除保护，先不比较课表、不更新记录")
        return 0, (0, 0, 0)
    d = C.diff(prev["courses"], snap, skip_names)
    text = C.describe(d)
    if not text:
        if not dry_run:
            state["timetable"] = {"term": term, "courses": snap}
        return 0, (0, 0, 0)
    title, body = text
    uid = C.notice_uid(term, body)
    start = notice_time(now)
    v = T.vevent_lines(uid, title[:70], start, start + timedelta(minutes=10), body, alarm_at_start=True)
    if dry_run:
        return 1, C.counts(d)
    code, _ = cal.put(uid, T.calendar_text([v]), create=True)
    if code not in (200, 201, 204, 412):
        print("警告：写入课表变化提醒失败 HTTP %s，下次再试" % code)
        return 0, C.counts(d)
    state["timetable"] = {"term": term, "courses": snap}
    return 1, C.counts(d)


def handle_grades(cal, state, rows, now, dry_run, mode="detail"):
    """有新成绩记录时写一条带提醒的日程。返回 (发出条数, 新记录数)。
    同步记录只存见过的成绩记录编号；只增不减，查询偶尔失败或为空时不会在恢复后重复提醒"""
    if rows is None or mode == "off":
        return 0, 0
    if not rows:
        return 0, 0
    keys = [G.record_key(r) for r in rows]
    if "grades_seen" not in state:
        if not dry_run:
            state["grades_seen"] = sorted(set(keys))
        print("成绩提醒：首次运行，登记已有成绩 %d 条，不发提醒" % len(set(keys)))
        return 0, 0
    new = G.new_records(rows, state["grades_seen"])
    if not new:
        return 0, 0
    title, body = G.describe(new, mode)
    uid = G.notice_uid(new)
    start = notice_time(now)
    v = T.vevent_lines(uid, title[:70], start, start + timedelta(minutes=10), body, alarm_at_start=True)
    if dry_run:
        return 1, len(new)
    code, _ = cal.put(uid, T.calendar_text([v]), create=True)
    if code not in (200, 201, 204, 412):
        print("警告：写入成绩提醒失败 HTTP %s，下次再试" % code)
        return 0, len(new)
    state["grades_seen"] = sorted(set(state["grades_seen"]) | set(keys))
    return 1, len(new)


def open_calendar(name):
    cal = CalDAV(env_or_prompt("ICLOUD_USER", "Apple ID："), env_or_prompt("ICLOUD_APP_PASSWORD", "App 专用密码（不显示）：", secret=True))
    stage("连接 iCloud 并查找日历")
    cal.find_calendar(name)
    return cal


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只计算要做的改动，不写入日历、不保存状态")
    ap.add_argument("--state", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "state", "state.json"))
    ap.add_argument("--holidays", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "holidays.json"),
                    help="学校额外停课、补课说明的文件（默认与本程序同目录的 holidays.json，没有也可以）")
    ap.add_argument("--xls", help="调试用：用本地 xls 代替从教务系统下载（不读取调停课）")
    args = ap.parse_args()

    if WATCHDOG_MINUTES > 0 and not sys.stdin.isatty():
        start_watchdog(WATCHDOG_MINUTES)
    cal_name = os.environ.get("CALENDAR_NAME", "课表").strip() or "课表"
    alarm = int(os.environ.get("ALARM_MINUTES", "15") or 0)
    want_exams = os.environ.get("EXAMS", "on").strip().lower() not in ("off", "0", "no", "false")
    exam_alarms = X.parse_alarms(os.environ.get("EXAM_ALARMS", "1440,60"))
    grade_mode = (os.environ.get("GRADE_NOTICE", "detail").strip() or "detail").lower()
    if grade_mode not in G.MODES:
        grade_mode = "detail"
    state = load_state(args.state)
    baseline = state_core(state)
    now = now_bj()
    print("运行时间（北京时间）：%s%s" % (now.strftime("%Y-%m-%d %H:%M"), "，试运行模式" if args.dry_run else ""))

    if args.xls:
        with open(args.xls, "rb") as f:
            raw = f.read()
        term, week1, adjust, exams, grades = None, None, None, None, None
    else:
        user = env_or_prompt("JW_USER", "教务系统账号：")
        pwd = env_or_prompt("JW_PASS", "教务系统密码（不显示）：", secret=True)
        term, week1, raw, adjust, exams, grades = fetch_school(user, pwd, want_exams=want_exams, want_grades=grade_mode != "off")
        pwd = None

    rows = rows_from_xls(raw)
    parsed = T.parse_rows(rows)
    term = term or parsed.term
    parsed.term = term
    status, why = check_timetable(parsed, rows)
    if status == "error":
        raise SystemExit("%s，本次不改动日历" % why)
    if status == "empty":
        # 假期里每天都会走到这里：不算失败，不发失败邮件，日历保持原样
        prefix = "::notice::" if os.environ.get("GITHUB_ACTIONS") else ""
        print("%s学期 %s：%s。本次跳过课表同步。" % (prefix, term, why))
        g_sent = 0
        if grades:
            # 成绩多在假期公布：课表为空时也检查
            g_sent, g_new = handle_grades(open_calendar(cal_name), state, grades, now, args.dry_run, grade_mode)
            if g_new:
                print("成绩提醒：%d 条（新公布 %d 门）" % (g_sent, g_new))
        if not args.dry_run:
            save_if_changed(args.state, state, baseline,
                            {"time": now.strftime("%Y-%m-%d %H:%M"), "term": term, "skipped": "没有课程", "grades": g_sent})
        return
    start = week1 or T.guess_start(term)
    if not start:
        raise SystemExit("无法确定第 1 周日期，本次不改动日历")
    print("学期 %s，第 1 周从 %s 开始（%s），%d 条课程安排" % (term, start, "教务系统" if week1 else "估算", len(parsed.courses)))

    mode = (os.environ.get("HOLIDAY_MODE", "skip").strip() or "skip").lower()
    hol = Holidays(args.holidays)
    if mode in ("skip", "mark"):
        last_week = max(w for c in parsed.courses for w in c.weeks)
        term_end = T.monday_of(start) + timedelta(days=7 * last_week - 1)
        missing = hol.missing_years(T.monday_of(start), term_end)
        if missing:
            prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "提示："
            print("%s还没有 %s 年的法定节假日数据（每年 11 月左右国务院公布），这部分日期按正常上课处理。" % (prefix, "、".join(map(str, missing))))
        on_holiday = [e for e in T.build_events(parsed.courses, start) if e.start.date() in hol.off]
        print("节假日：%s，学期内落在放假日的课 %d 节%s" % (
            {"skip": "放假的课不排", "mark": "放假的课标注【放假】"}[mode], len(on_holiday),
            "，已读取 holidays.json 的补充" if hol.extra_loaded else ""))
    desired = T.desired_events(parsed, start, alarm=alarm, holidays=hol, holiday_mode=mode)
    n_exams = 0
    if exams is not None:
        exam_events, bad = X.desired_exams(exams, term, exam_alarms)
        n_exams = len(exam_events)
        desired.update(exam_events)
        print("考试安排：%d 场%s" % (n_exams, "（还没公布，或本学期考试已结束）" if not exams else ""))
        if bad:
            prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "警告："
            print("%s有 %d 场考试的时间认不出来，没有写进日历。时间格式（数字已换成 9）：%s" % (prefix, len(bad), "；".join(sorted(set(bad)))))
    # 没取到考试安排，或列表是空的（考前还没公布、考后被清掉）：日历里已有的考试保持原样
    keep_exams = X.is_exam_uid if (exams is None or not exams) else None
    print("应有日程 %d 个" % len(desired))

    t0 = time.time()
    cal = open_calendar(cal_name)
    stage("同步日程")
    stats = plan_and_apply(cal, state, desired, now, args.dry_run, protect=keep_exams)
    stage("检查调课提醒")
    adjusted = set()
    sent = handle_notices(cal, state, term, adjust, now, args.dry_run, collect=adjusted)
    stage("检查课表变化")
    changed, (n_add, n_rm, n_chg) = handle_changes(cal, state, term, parsed.courses, now, args.dry_run,
                                                   skip_names=adjusted, guarded=stats["guarded"])
    stage("检查成绩")
    g_sent, g_new = handle_grades(cal, state, grades, now, args.dry_run, grade_mode)
    print("iCloud 同步用时 %.0f 秒" % (time.time() - t0))

    print("结果：新增 %(created)d，更新 %(updated)d，接管 %(adopted)d，删除 %(deleted)d，未变 %(unchanged)d，"
          "保留你改过的 %(kept_user)d，保留已结束的 %(kept_past)d，冲突 %(conflicts)d，失败 %(failed)d" % stats)
    if stats["refreshed"]:
        print("iCloud/iPhone 自动修改过的日程 %d 个（标题、时间、地点、备注没变，继续由程序管理）" % stats["refreshed"])
    for kind, label in (("system", "自动修改涉及的字段"), ("user", "你改过的日程涉及的字段")):
        if stats["fields"][kind]:
            print("%s：%s" % (label, "、".join("%s×%d" % kv for kv in sorted(stats["fields"][kind].items()))))
    print("调课提醒：%d 条" % sent)
    if changed or n_add or n_rm or n_chg:
        print("课表变化提醒：%d 条（新增 %d 门、取消 %d 门、变动 %d 门）" % (changed, n_add, n_rm, n_chg))
    if g_new:
        print("成绩提醒：%d 条（新公布 %d 门）" % (g_sent, g_new))
    if stats["conflicts"]:
        print("提示：有 %d 节你在手机上改过的课，教务系统里也变了，程序没有覆盖。" % stats["conflicts"])

    if not args.dry_run:
        save_if_changed(args.state, state, baseline,
                        {"time": now.strftime("%Y-%m-%d %H:%M"), "term": term, "events": len(desired), "exams": n_exams,
                         "stats": stats, "notices": sent, "changes": changed, "grades": g_sent})
    if stats["failed"]:
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except JWRefused as e:
        if is_night(now_bj()):
            # GitHub 的定时任务常推迟几个小时，可能落到夜里；白天的运行会补上，这次不算失败
            prefix = "::notice::" if os.environ.get("GITHUB_ACTIONS") else ""
            print("%s%s。夜里学校常这样拦截，本次跳过，等白天的运行再同步。" % (prefix, e))
            sys.exit(0)
        print("错误：%s（白天也被拒，可能是学校改了访问规则）" % e)
        sys.exit(1)
    except (JWError, CalDAVError) as e:
        print("错误：%s" % e)
        sys.exit(1)
