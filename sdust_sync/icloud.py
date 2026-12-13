"""极简 CalDAV 客户端（为 iCloud 日历测试过，含国内 caldav.icloud.com.cn）"""
import base64
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

HOSTS = ["https://caldav.icloud.com.cn", "https://caldav.icloud.com"]
NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav", "cs": "http://calendarserver.org/ns/"}


class CalDAVError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class CalDAV:
    def __init__(self, user, app_password, hosts=None):
        self.auth = "Basic " + base64.b64encode(("%s:%s" % (user, app_password)).encode()).decode()
        self.hosts = hosts or HOSTS
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        self.calendar_url = None

    def request(self, method, url, body=None, headers=None, depth=None, retries=2):
        h = {"Authorization": self.auth, "User-Agent": "sdust-timetable-sync/1.0"}
        if body is not None:
            h["Content-Type"] = "application/xml; charset=utf-8" if method in ("PROPFIND", "REPORT") else "text/calendar; charset=utf-8"
        if depth is not None:
            h["Depth"] = str(depth)
        h.update(headers or {})
        data = body.encode("utf-8") if isinstance(body, str) else body
        for attempt in range(retries + 1):
            for _ in range(5):
                req = urllib.request.Request(url, data=data, headers=h, method=method)
                try:
                    time.sleep(0.25)
                    with self.opener.open(req, timeout=30) as r:
                        return r.status, dict(r.headers), r.read().decode("utf-8", "replace"), url
                except urllib.error.HTTPError as e:
                    if e.code in (301, 302, 307, 308) and e.headers.get("Location"):
                        url = urllib.parse.urljoin(url, e.headers["Location"])
                        continue
                    if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                        time.sleep(5 * (attempt + 1))
                        break
                    return e.code, dict(e.headers or {}), (e.read() or b"").decode("utf-8", "replace"), url
                except OSError as e:
                    if attempt >= retries:
                        raise CalDAVError("连接 iCloud 失败：%s" % e)
                    time.sleep(5 * (attempt + 1))
                    break
        raise CalDAVError("iCloud 请求多次失败：%s %s" % (method, url))

    @staticmethod
    def _href(xml_text, prop):
        try:
            el = ET.fromstring(xml_text).find(".//%s/d:href" % prop, NS)
        except ET.ParseError:
            return None
        return el.text.strip() if el is not None and el.text else None

    def find_calendar(self, name):
        principal = None
        for host in self.hosts:
            st, _, tx, fu = self.request("PROPFIND", host + "/", '<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>', depth=0)
            if st == 207 and self._href(tx, "d:current-user-principal"):
                principal = urllib.parse.urljoin(fu, self._href(tx, "d:current-user-principal"))
                break
        if not principal:
            raise CalDAVError("iCloud 登录失败：请检查 Apple ID 和 App 专用密码")
        st, _, tx, fu = self.request("PROPFIND", principal, '<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><c:calendar-home-set/></d:prop></d:propfind>', depth=0)
        home = self._href(tx, "c:calendar-home-set")
        if st != 207 or not home:
            raise CalDAVError("没找到 iCloud 日历主目录（HTTP %s）" % st)
        home = urllib.parse.urljoin(fu, home)
        st, _, tx, fu = self.request("PROPFIND", home, '<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:displayname/><d:resourcetype/></d:prop></d:propfind>', depth=1)
        if st != 207:
            raise CalDAVError("列出 iCloud 日历失败（HTTP %s）" % st)
        names = []
        for resp in ET.fromstring(tx).findall("d:response", NS):
            if resp.find(".//d:resourcetype/c:calendar", NS) is None:
                continue
            dn = resp.findtext(".//d:displayname", default="", namespaces=NS)
            names.append(dn)
            if dn == name:
                self.calendar_url = urllib.parse.urljoin(fu, resp.findtext("d:href", default="", namespaces=NS)).rstrip("/") + "/"
                return self.calendar_url
        # 公开仓库的日志所有人可见：只报数量，不列出你其他日历的名字
        raise CalDAVError("iCloud 里没有名为“%s”的日历（共找到 %d 个其他日历）。请在 iPhone 日历 App 里新建一个 iCloud 日历并命名为“%s”" % (name, len(names), name))

    def list_etags(self, prefix="sdust-"):
        """日历里由本程序管理的日程：{uid: etag}"""
        st, _, tx, fu = self.request("PROPFIND", self.calendar_url, '<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>', depth=1)
        if st != 207:
            raise CalDAVError("读取日程列表失败（HTTP %s）" % st)
        out = {}
        for resp in ET.fromstring(tx).findall("d:response", NS):
            href = urllib.parse.unquote(resp.findtext("d:href", default="", namespaces=NS))
            base = href.rstrip("/").rsplit("/", 1)[-1]
            if base.startswith(prefix) and base.endswith(".ics"):
                out[base[:-4]] = (resp.findtext(".//d:getetag", default="", namespaces=NS) or "").strip()
        return out

    def _url(self, uid):
        return self.calendar_url + urllib.parse.quote(uid) + ".ics"

    def get(self, uid):
        """读回一个日程：返回 (状态码, ics 文本)"""
        st, _, tx, _ = self.request("GET", self._url(uid))
        return st, tx

    def put(self, uid, ics, etag=None, create=False):
        headers = {"If-None-Match": "*"} if create else ({"If-Match": etag} if etag else {})
        st, hd, tx, _ = self.request("PUT", self._url(uid), ics, headers=headers)
        return st, (hd.get("ETag") or hd.get("Etag") or "").strip()

    def delete(self, uid, etag=None):
        st, _, _, _ = self.request("DELETE", self._url(uid), headers={"If-Match": etag} if etag else None)
        return st
