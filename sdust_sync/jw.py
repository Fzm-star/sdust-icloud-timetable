"""山东科技大学教务系统（强智）客户端：登录、下载课表、读取开学日期与调停课记录"""
import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

BASE = "https://jwglxt.sdust.edu.cn"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


class JWError(Exception):
    pass


class JWRefused(JWError):
    """教务系统直接拒绝访问（学校防火墙返回 HTTP 483 等）。夜里常见，重试也没用"""


# 学校防火墙拦截时返回的状态码（不是标准 HTTP 状态码）
REFUSED_CODES = (483,)


def encode_login(account, password, sess):
    """照搬登录页 loginajax() 的拼接规则"""
    parts = sess.split("#")
    scode, sxh = parts[0], (parts[1] if len(parts) > 1 else "")
    code = account + "%%%" + password + "%%%" + " "
    out, i = [], 0
    while i < len(code):
        if i < 55:
            n = int(sxh[i]) if i < len(sxh) and sxh[i].isdigit() else 0
            out.append(code[i] + scode[:n])
            scode = scode[n:]
            i += 1
        else:
            out.append(code[i:])
            break
    return "".join(out)


class JW:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(self.jar))
        self.main_url = BASE + "/"

    def _req(self, path, data=None, referer=None, retries=2):
        """retries 只用于可以安全重发的请求；登录提交必须传 retries=0"""
        url = path if path.startswith("http") else BASE + path
        body = urllib.parse.urlencode(data).encode() if isinstance(data, dict) else data
        last = None
        for attempt in range(retries + 1):
            req = urllib.request.Request(url, data=body, headers={"User-Agent": UA, "Referer": referer or self.main_url})
            t0 = time.time()
            try:
                time.sleep(0.4)
                with self.opener.open(req, timeout=30) as r:
                    return r.geturl(), r.headers.get("Content-Type", ""), r.read()
            except OSError as e:  # 网络抖动时重试
                if isinstance(e, urllib.error.HTTPError) and e.code in REFUSED_CODES:
                    raise JWRefused("教务系统拒绝访问（HTTP %d）" % e.code)
                last = e
                short = path.split("?")[0]
                if attempt < retries:
                    print("  网络问题（%s，%.0f 秒），%d 秒后重试：%s" % (type(e).__name__, time.time() - t0, 3 * (attempt + 1), short))
                    time.sleep(3 * (attempt + 1))
                else:
                    print("  网络问题（%s，%.0f 秒），放弃：%s" % (type(e).__name__, time.time() - t0, short))
        raise JWError("访问教务系统失败：%s" % last)

    @staticmethod
    def _text(raw, ctype=""):
        m = re.search(r"charset=([\w-]+)", ctype or "")
        for enc in ([m.group(1)] if m else []) + ["utf-8", "gbk"]:
            try:
                return raw.decode(enc)
            except (LookupError, UnicodeDecodeError):
                continue
        return raw.decode("utf-8", "replace")

    def _login_once(self, account, password):
        """完整走一遍登录流程。返回 None 表示成功，否则返回服务器给的错误信息"""
        self.jar.clear()
        self.main_url = BASE + "/"
        _, ct, raw = self._req("/")
        page = self._text(raw, ct)
        tok = re.search(r'name="loginToken"[^>]*value="([^"]*)"', page)
        if 'id="SafeCodeImg"' in page:
            raise JWError("教务系统登录页出现了验证码，自动登录暂时无法使用")
        # 拼接参数和登录提交都和服务器端会话一一对应，不能单独重发
        _, ct, raw = self._req("/Logon.do?method=logon&flag=sess", data=b"", retries=0)
        sess = self._text(raw, ct).strip()
        if "#" not in sess:
            return "获取登录参数失败：%s" % sess[:40]
        form = {"loginMethod": "logon", "userlanguage": "0", "userAccount": account, "userPassword": "",
                "encoded": encode_login(account, password, sess), "loginToken": tok.group(1) if tok else ""}
        final, ct, raw = self._req("/Logon.do?method=logon", data=form, retries=0)
        html = self._text(raw, ct)
        if "Logon.do" in final or 'name="loginForm"' in html:
            err = re.search(r'id="showMsg"[^>]*>([^<]+)<', html)
            return err.group(1).strip() if err else "原因未知"
        self.main_url = final
        return None

    def login(self, account, password, attempts=2):
        """网络中断或被拒时从头重新登录；最多 2 次，避免密码真错时连续试错"""
        t0, last = time.time(), None
        for i in range(attempts):
            try:
                last = self._login_once(account, password)
            except JWError as e:
                if "验证码" in str(e) or isinstance(e, JWRefused):
                    raise
                last = str(e)
            if last is None:
                print("教务系统登录成功（%.0f 秒%s）" % (time.time() - t0, "，第 %d 次尝试" % (i + 1) if i else ""))
                return
            if i + 1 < attempts:
                print("  教务系统登录未成功（%s），15 秒后从头重试" % last)
                time.sleep(15)
        raise JWError("教务系统登录失败：%s" % last)

    def current_term(self):
        """个人课表页里默认选中的学年学期"""
        _, ct, raw = self._req("/jsxsd/xskb/xskb_list.do?viweType=0", referer=BASE + "/jsxsd/xskb/xskb_list.do")
        html = self._text(raw, ct)
        sel = re.search(r'<select[^>]*name="xnxq01id"[^>]*>(.*?)</select>', html, re.S)
        if sel:
            m = re.search(r'<option[^>]*value="([^"]+)"[^>]*selected', sel.group(1)) or re.search(r'<option[^>]*selected[^>]*value="([^"]+)"', sel.group(1))
            if m:
                return m.group(1)
        raise JWError("没能从个人课表页读出当前学期")

    def week1_monday(self, term):
        """个人中心“周次”下拉框第一项即第 1 周周一；取不到返回 None"""
        _, ct, raw = self._req("/jsxsd/framework/xsMain_new.jsp", referer=self.main_url)
        html = self._text(raw, ct)
        if term not in html:
            return None
        sel = re.search(r'<select[^>]*id="week"[^>]*>(.*?)</select>', html, re.S)
        if not sel:
            return None
        for val, label in re.findall(r'<option[^>]*value="(\d{4}-\d{2}-\d{2})"[^>]*>\s*([^<]*)', sel.group(1)):
            if "第一周" in label or label.strip() in ("第1周", "1"):
                y, m, d = map(int, val.split("-"))
                return date(y, m, d)
        return None

    @classmethod
    def _snippet(cls, raw, ctype=""):
        """服务器返回的短网页里的文字（去掉标签，长串数字打码），便于在日志里看出是什么提示"""
        text = re.sub(r"<[^>]*>", " ", cls._text(raw, ctype))
        text = re.sub(r"\d{6,}", "***", re.sub(r"\s+", " ", text)).strip()
        return text[:80] or "（没有文字）"

    def download_timetable(self, term, attempts=2):
        """下载“学期理论课表”xls 原文件。偶尔会拿到一小段网页而不是文件：
        先重新打开课表页，等一会再下载一次"""
        list_url = "/jsxsd/xskb/xskb_list.do?viweType=0"
        for i in range(attempts):
            _, ct, raw = self._req("/jsxsd/xskb/xskb_print.do?" + urllib.parse.urlencode({"xnxq01id": term}),
                                   referer=BASE + list_url)
            if raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
                if i:
                    print("  第 %d 次下载课表成功" % (i + 1))
                return raw
            why = "%s，%d 字节，内容：%s" % (ct, len(raw), self._snippet(raw, ct))
            if i + 1 < attempts:
                print("  下载的课表不是 xls 文件（%s），10 秒后重新打开课表页再试" % why)
                time.sleep(10)
                self._req(list_url, referer=self.main_url)
        raise JWError("下载的课表不是 xls 文件（%s）" % why)

    def adjustments(self, term):
        """调停课明细（教务系统官方记录）"""
        _, ct, raw = self._req("/jsxsd/xskb/loadTtkMxList", data={"xnxqid": term, "page": "1", "limit": "200"},
                               referer=BASE + "/jsxsd/xskb/xskb_ttkmx.do")
        try:
            data = json.loads(self._text(raw, ct))
        except ValueError:
            raise JWError("调停课接口返回的不是 JSON")
        return data.get("data") or []

    def exams(self, term):
        """考试安排（我的考试 → 考试安排查询）。页面用 layui 表格以 GET 加 pageNum/pageSize 取 JSON；
        不带分页参数会得到旧版空页面。xqlb 留空即期初、期中、期末全部"""
        q = urllib.parse.urlencode({"pageNum": 1, "pageSize": 200, "xnxqid": term, "xqlb": ""})
        _, ct, raw = self._req("/jsxsd/xsks/xsksap_list?" + q, referer=BASE + "/jsxsd/xsks/xsksap_query")
        try:
            data = json.loads(self._text(raw, ct))
        except ValueError:
            raise JWError("考试安排接口返回的不是 JSON")
        if not isinstance(data, dict) or data.get("code") not in (0, "0", None):
            raise JWError("考试安排接口返回异常：%s" % str(data.get("msg") if isinstance(data, dict) else "")[:60])
        rows = data.get("data") or []
        return [r for r in rows if isinstance(r, dict)]

    def grades(self):
        """全部学期的课程成绩。参数照“课程成绩查询”页面点“查询”时发送的：只勾“显示补重成绩”、显示全部成绩；
        “仅显示辅修”“仅显示不及格”不勾时不能带上这两个参数，否则查不到"""
        q = urllib.parse.urlencode({"kksj": "", "kcxz": "", "kcsx": "", "kcmc": "", "xsfs": "all", "sfxsbcxq": "1",
                                    "pageNum": 1, "pageSize": 1000})
        _, ct, raw = self._req("/jsxsd/kscj/cjcx_list?" + q, referer=BASE + "/jsxsd/kscj/cjcx_frm")
        try:
            data = json.loads(self._text(raw, ct))
        except ValueError:
            raise JWError("成绩接口返回的不是 JSON")
        if not isinstance(data, dict) or data.get("code") not in (0, "0", None):
            raise JWError("成绩接口返回异常：%s" % str(data.get("msg") if isinstance(data, dict) else "")[:60])
        return [r for r in (data.get("data") or []) if isinstance(r, dict)]

    def logout(self):
        try:
            self._req("/jsxsd/xk/LoginToXk?method=exit", retries=0)
        except JWError:
            pass


def decode_slot(code):
    """'10304' -> (1, 3, 4)：星期一第 3-4 节"""
    m = re.match(r"^(\d)(\d{2})(\d{2})$", str(code or ""))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def describe_adjustment(r):
    """把一条调停课记录写成一句话"""
    wd = ["", "周一", "周二", "周三", "周四", "周五", "周六", "周日"]

    def slot(code):
        s = decode_slot(code)
        return "%s第%d-%d节" % (wd[s[0]], s[1], s[2]) if s else str(code or "")

    name, kind = r.get("kcmc") or "某课程", r.get("dkbzmc") or "调整"
    weeks = r.get("kkzc") or r.get("ykkzc") or ""
    before = "%s %s" % (slot(r.get("ykcsj")), r.get("yjsmc") or "")
    if "停" in kind:
        text = "%s：第%s周 %s 停课" % (name, weeks, before.strip())
    else:
        after_w = r.get("xkkzc") or weeks
        after = "%s %s" % (slot(r.get("kcsj")), r.get("jsmc") or "")
        text = "%s：第%s周 %s → 第%s周 %s" % (name, weeks, before.strip(), after_w, after.strip())
    status = r.get("shzt") or ""
    if status and status != "通过":
        text += "（状态：%s）" % status
    return "%s %s" % (kind, text)


def adjustment_key(r):
    fields = ["kch", "kcmc", "teacher_name", "dkbzmc", "ykkzc", "ykcsj", "yjsmc", "kkzc", "xkkzc", "kcsj", "jsmc", "shzt"]
    return "|".join(str(r.get(f) or "") for f in fields)
