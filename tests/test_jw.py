"""教务系统登录流程离线测试：模拟超时，确认登录提交不会被原样重发。
运行：python tests/test_jw.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from sdust_sync import jw as J  # noqa: E402

J.time.sleep = lambda s: None  # 测试里不等待


class FakeServer:
    """每次 flag=sess 生成新参数；登录时只认最近一次的参数（模拟一次性）"""

    def __init__(self, timeout_on_post=0, wrong=False):
        self.n = 0
        self.current = None
        self.posts = []
        self.timeout_on_post = timeout_on_post
        self.wrong = wrong

    def open(self, req, timeout=None):
        url, data = req.full_url, req.data
        if url.endswith("/") and data is None:
            return Resp(url, b'<input name="loginToken" value="tok">')
        if "flag=sess" in url:
            self.n += 1
            self.current = "s%04d" % self.n + "x" * 60 + "#" + "1" * 40
            return Resp(url, self.current.encode())
        if url.endswith("method=logon"):
            self.posts.append(data)
            expected = J.urllib.parse.urlencode({"loginMethod": "logon", "userlanguage": "0", "userAccount": "u", "userPassword": "",
                                                  "encoded": J.encode_login("u", "p", self.current), "loginToken": "tok"}).encode()
            if len(self.posts) <= self.timeout_on_post:
                self.current = "consumed"  # 服务器已处理，但响应丢了
                raise TimeoutError("timed out")
            if data == expected and not self.wrong:
                return Resp(J.BASE + "/jsxsd/framework/xsMainV.htmlx", b"ok")
            return Resp(url, b'<form name="loginForm"><font id="showMsg">pw wrong</font></form>')
        raise AssertionError(url)


class Refusing:
    """模拟夜里学校防火墙：所有请求都返回 HTTP 483"""

    def __init__(self):
        self.calls = 0

    def open(self, req, timeout=None):
        self.calls += 1
        raise J.urllib.error.HTTPError(req.full_url, 483, "", {}, None)


class Flaky:
    """课表下载依次返回给定内容；记录下载和打开课表页的次数"""

    def __init__(self, bodies):
        self.bodies = list(bodies)
        self.prints = 0
        self.lists = 0

    def open(self, req, timeout=None):
        if "xskb_print.do" in req.full_url:
            self.prints += 1
            return Resp(req.full_url, self.bodies.pop(0))
        if "xskb_list.do" in req.full_url:
            self.lists += 1
            return Resp(req.full_url, b"<html></html>")
        raise AssertionError(req.full_url)


class Resp:
    def __init__(self, url, body):
        self.url, self.body = url, body
        self.headers = {"Content-Type": "text/html;charset=utf-8"}

    def geturl(self):
        return self.url

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def check(label, cond):
    print(("通过  " if cond else "失败  ") + label)
    if not cond:
        raise SystemExit(1)


def main():
    s = FakeServer(timeout_on_post=1)
    j = J.JW()
    j.opener = s
    j.login("u", "p")
    check("登录提交超时：从头重走流程后成功", j.main_url.endswith("xsMainV.htmlx"))
    check("登录提交超时：没有原样重发（取了 2 次新参数、提交 2 次）", s.n == 2 and len(s.posts) == 2 and s.posts[0] != s.posts[1])

    s = FakeServer(wrong=True)
    j = J.JW()
    j.opener = s
    try:
        j.login("u", "p")
        ok = False
    except J.JWError as e:
        ok = "pw wrong" in str(e)
    check("密码真错：最多尝试 2 次后报错，不无限重试", ok and len(s.posts) == 2)

    s = FakeServer()
    j = J.JW()
    j.opener = s
    j.login("u", "p")
    check("正常情况：一次成功", len(s.posts) == 1)

    r = Refusing()
    j = J.JW()
    j.opener = r
    try:
        j.login("u", "p")
        ok = False
    except J.JWRefused as e:
        ok = "483" in str(e)
    check("学校防火墙拒绝（HTTP 483）：直接报“拒绝访问”，不反复重试", ok and r.calls == 1)

    XLS = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest"
    f = Flaky([b"<script>alert('\xe7\xb3\xbb\xe7\xbb\x9f\xe7\xb9\x81\xe5\xbf\x99 202411100805');</script>", XLS])
    j = J.JW()
    j.opener = f
    check("课表下载先拿到短网页：重新打开课表页后再下载成功", j.download_timetable("t") == XLS and f.prints == 2 and f.lists == 1)

    f = Flaky([b"<html>busy 202411100805</html>"] * 2)
    j = J.JW()
    j.opener = f
    try:
        j.download_timetable("t")
        ok = False
    except J.JWError as e:
        ok = "busy" in str(e) and "202411100805" not in str(e)
    check("课表下载两次都失败：报错里带上网页文字，长串数字打码", ok and f.prints == 2)
    print("全部通过")


if __name__ == "__main__":
    main()
