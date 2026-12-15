# -*- coding: utf-8 -*-
"""luowen_datasource.py —— 把"取数"从算法里剥出来。

## 为什么要剥

原实现 `main.py:176 data_get()` 把三件事焊死在一个函数里：

    url = "http://192.168.10.76/FileBrowser/Download?Path=%2FDataLogs%2FExample.csv"
    auth = HTTPBasicAuth('admin', '123456')
    ...
    fileRoute = "D:\\lW_JianCe\\data_luowen\\Example.csv"
    reader = csv.reader(open(fileRoute))

后果（实测）：
  1. **每次测量都同步发一次 HTTP 请求**。相机不在线时，requests 走完
     连接重试才抛异常，**单次测量实测 21 秒**（`_t_real.py` 输出
     `elapsed_ms: 21033.6`）。产线节拍完全无法接受，且这 21 秒里
     UDP 接收线程若在同一个线程里就会丢帧。
  2. 取数失败时**静默继续**用上一次的 `Example.csv` 算，PLC 拿到的是
     陈旧数据测出来的"合格"结论 —— 这是最危险的一类缺陷。
  3. 凭据、URL、路径全部硬编码，换线要改源码重打包。

## 本模块的做法

    DataSource.fetch() -> (x_data, y_data, info)

  * `info` 里带 `source`（http/cache/file）、`stale_seconds`、`n_points`，
    供上层判断"这份数据是不是新的"。**取数失败返回 ok=False + 原因，
    绝不返回旧数据冒充新数据。**
  * HTTP 超时、凭据、路径全部来自 config。
  * 未配密码时**不发请求**，直接走本地最新 CSV（避免撞 401 拖慢节拍）。
  * 解析逻辑与 `data_get()` 等价（同一套 `ServoToMM=100` / `ReadToMM=10000`
    换算、同一套 `num > -999998` 过滤），保证数值口径不变。
"""

from __future__ import division

import csv
import glob
import io
import os
import time


# ---------------------------------------------------------------- 正文类型判定
#: ``_sniff_payload()`` 的判定结果 -> 给现场看的中文名字
_KIND_TEXT = {
    "csv": "CSV 数据",
    "html": "HTML 网页",
    "json": "JSON 文本",
    "empty": "空正文",
    "binary": "二进制内容",
}


def _no_points_text(where, pinfo, lead=""):
    """「解析出 0 个点」时给一句能指向真因的中文说明。

    三种成因在数据上完全一样（都是 0 个点），但对现场是完全不同的三件事：
    表头/列格式不对要改导出设置，y 全是 -999999 是相机没采到数据要重扫，
    数值本身坏掉是文件被截断或编码错。混成一句「没有可解析的数据行」，
    现场只能反复重下同一个坏文件。
    """
    info = pinfo or {}
    total = info.get("rows_total", 0)
    no_cell = info.get("rows_no_cell", 0)
    bad = info.get("rows_bad_value", 0)
    sent = info.get("rows_sentinel", 0)
    head = ("%s；" % lead) if lead else ""

    if total <= 0:
        return "%s%s：正文是空的，没有任何行" % (head, where)
    if sent and sent >= total:
        return ("%s%s：%d 行全部是 -999999（相机未采到值的哨兵），"
                "没有一个有效点 —— 这一趟大概率没扫到工件或传感器没触发，"
                "请重新采集后再试" % (head, where, sent))
    if no_cell and no_cell >= total:
        return ("%s%s：%d 行里都没有 'x;y' 这样的数据列，"
                "只在表头这类行里看不到数值；请确认导出格式是 "
                "'序号,\"x;y\"'（当前第一列不是数据列）"
                % (head, where, no_cell))
    if bad and bad >= total:
        return ("%s%s：%d 行的数值都转不成数字，文件可能被截断或编码不对"
                % (head, where, bad))

    parts = []
    if no_cell:
        parts.append("%d 行没有数据列" % no_cell)
    if sent:
        parts.append("%d 行是 -999999 哨兵" % sent)
    if bad:
        parts.append("%d 行数值非法" % bad)
    return ("%s%s：共 %d 行，跳过了 %s，没有剩下有效点"
            % (head, where, total, "、".join(parts) or "全部行"))


def _sniff_payload(content):
    """判断 HTTP 正文到底是 CSV，还是被换成了网页/JSON/二进制。

    为什么必须判：现场控制器在路径写错、需要登录跳转、或 URL 指向目录时，
    会**回 HTTP 200 + 一个 HTML 页面**。只看状态码会以为下载成功，接着
    「解析出 0 行」——现场看到的只是一句没有指向性的 no valid rows。

    :return: ``"csv"`` / ``"html"`` / ``"json"`` / ``"empty"`` / ``"binary"``
    """
    if not content:
        return "empty"
    head = content[:1024]
    text = head.decode("utf-8", "ignore")
    # 去 BOM 与前后空白：控制器回的页面可能带 UTF-8 BOM，`lstrip()` 不去 BOM，
    # 于是 `startswith("<!doctype")` 不成立、一路落到最后的 "csv"，接着在
    # 「解析出 0 行」处报出「HTTP 200 但正文没有可解析的数据行」——现场看到的
    # 就是「下载到的是网页」，却指不到真因。
    text = text.lstrip("\ufeff \t\r\n")
    low = text[:512].lower()

    def _looks_html(s):
        # 只认「开头」的几种落法，不做全页 heuristics：正文里偶尔出现一个 "<"
        # 并不说明它是网页，宁可让真正的网页多命中几种开头写法。
        return (s.startswith("<!doctype html") or s.startswith("<html")
                or s.startswith("<!--") or s.startswith("<?xml")
                or s.startswith("<head") or s.startswith("<body")
                or s.startswith("<meta") or s.startswith("<script")
                or "<html" in s[:200] or "<!doctype html" in s[:200])

    if _looks_html(low):
        return "html"                     # 网页/XML 都不是数据，按网页口径报错
    if text[:1] in ("{", "["):
        return "json"
    # 前 1KB 里出现 NUL 或大量不可打印字符 → 二进制（例如 zip/图片/错误页）
    if b"\x00" in head:
        return "binary"
    printable = sum(1 for b in bytearray(head)
                    if b in (9, 10, 13) or 32 <= b < 127 or b >= 0x80)
    if len(head) and printable / float(len(head)) < 0.75:
        return "binary"
    return "csv"


def _short_exc(e):
    """把 requests 的异常压成一行短句，别把整段 stack 塞进界面与日志。

    requests 的 ConnectTimeout 消息里带着 URL、连接池对象地址、内部重试说明，
    一条就几百字；22 条堆起来错误文本有几千字，现场根本没法看。
    """
    name = e.__class__.__name__
    text = str(e)
    if "ConnectTimeout" in name or "ConnectionError" in name:
        host = ""
        try:
            import re
            m = re.search(r"host='([^']+)'", text)
            if m:
                host = m.group(1)
        except Exception:
            pass
        return ("连不上 %s：网络不通或地址/端口不对" % host) if host \
            else "连不上对端：网络不通或地址/端口不对"
    if "ReadTimeout" in name or "Timeout" in name:
        return "连接超时：%s 内没有响应" % "设定时限"
    if "SSLError" in name:
        return "TLS 握手失败"
    if "TooManyRedirects" in name:
        return ("被反复重定向（登录墙循环）：地址指向的是网页不是文件，"
                "或会话没过登录校验")
    if "InvalidURL" in name or "MissingSchema" in name:
        return "地址格式不对：%s" % text[:80]
    return "%s: %s" % (name, text[:120])


def _last_was_connect_failure(strategies):
    """最后一条策略是不是「连 TCP 都没连上」。"""
    if not strategies:
        return False
    detail = str(strategies[-1][1])
    return detail.startswith("连不上") or detail.startswith("连接超时")


def _conn_failure_text(strategies):
    detail = "；".join("%s → %s" % (a, b) for a, b in strategies) or "无"
    return ("连不上控制器：%s。请确认网线/交换机通、相机 IP 与端口填对、"
            "本机与相机在同一网段" % detail)


def _url_base(url):
    """取 ``scheme://host[:port]`` 部分，用于拼登录页与把相对链接绝对化。"""
    try:
        idx = url.find("://")
        if idx < 0:
            return ""
        rest = url[idx + 3:]
        cut = rest.find("/")
        if cut < 0:
            return url
        return url[:idx + 3] + rest[:cut]
    except Exception:
        return ""


def _url_path_query(url):
    """拆出 ``(path, query)``，例：``/FileBrowser/Download`` + ``Path=%2FDataLogs%2FExample.csv``。

    策略③ 需要「目标文件叫什么」才能猜备用下载地址，而这个信息只在原 URL 的
    查询串里，所以单独拆出来。
    """
    try:
        pos = url.find("://")
        rest = url[pos + 3:] if pos >= 0 else url
        cut = rest.find("/")
        if cut < 0:
            return "/", ""
        rest = rest[cut:]
        q = rest.find("?")
        if q < 0:
            return rest, ""
        return rest[:q], rest[q + 1:]
    except Exception:
        return "", ""


def _query_get(query, name):
    """从 ``a=1&b=2`` 里取一个参数（不解码，够用即可）。"""
    try:
        from urllib.parse import unquote
    except ImportError:            # py2 兜底（现场是 py3.6，仅防御）
        from urllib import unquote  # type: ignore
    try:
        for part in (query or "").split("&"):
            if not part:
                continue
            k, _sep, v = part.partition("=")
            if k == name:
                return unquote(v)
    except Exception:
        return ""
    return ""


def _fallback_download_urls(url, base):
    """除了页面里的链接，再按控制器常见下载约定猜几个地址。

    为什么需要这一步：FileBrowser 这类控制器的**下载地址不写在页面里**，它就是
    ``/FileBrowser/Download?Path=<路径>`` 这个固定形式。所以控制器回登录页时，
    从页面里抠链接永远抠不到东西——真正的地址其实一直在**我们自己的 http.url**
    里，只是带了错的口令/没带 cookie 被挡在登录墙外。

    这里按「原路径、原 Path 参数」外加几种常见静态落法拼候选，交给上层逐个试，
    每次尝试都记进 ``strategies``，现场能看清哪一条才通。
    """
    out = []
    try:
        path, query = _url_path_query(url)
        target = _query_get(query, "Path") or _query_get(query, "path")
        fname = target.rsplit("/", 1)[-1] if target else ""
        # ① 原样再试一次 Path（登录成功后用同一地址重下，跳过 POST 环节）
        if target:
            out.append(base + "/FileBrowser/Download?Path=" + target)
        # ② 常见的静态直取：/FileBrowser/files|file/DataLogs/x.csv
        if fname:
            for prefix in ("FileBrowser/files", "FileBrowser/file",
                           "FileBrowser/DataLogs", "files", "data"):
                out.append(base + "/" + prefix + "/" + fname)
            # ③ 把 Path 的目录结构与文件名拼成静态路径
            if target:
                rel = target.lstrip("/")
                if rel:
                    out.append(base + "/FileBrowser/" + rel)
        # ④ 原路径不变、只去掉查询串（少数控制器按 session 定位文件）
        if path and path != "/":
            out.append(base + path)
    except Exception:
        pass
    # 去重且不要把原 URL 自己再试一次（策略① 已经试过了）
    seen = set()
    uniq = []
    for u in out:
        if not u or u == url or u in seen:
            continue
        seen.add(u)
        uniq.append(u)
    return uniq


def _http_get_tolerant(sess, target, headers, tmo, log=None):
    """GET 一个页面，**允许正文读到一半断流**。

    现场 S7-1200 的 Web 服务器（.21）不按 `Content-Length`/`Transfer-Encoding`
    正常收尾，requests 读完正文时会抛
    ``ChunkedEncodingError: ("Connection broken: FileNotFoundError...")``，
    可正文其实已经收到了。若把这种当成硬失败，整条登录链路会直接放弃——
    现场表现就是"同一套代码在 1500 上能下、在 1200 上一条都不试"。

    做法：用 ``stream=True`` 自己读，读到异常就**保留已收到的字节**返回。
    :return: ``(status, headers_dict, body_bytes, err_text)``；连 TCP 都没通时
             ``status`` 为 0 且 ``err_text`` 是「类名: 消息」。调用方必须看
             ``err_text`` 区分「网络根本不通」（该立刻放弃）与「服务器收下请求
             又断开」（多半是没认证，要继续往下试登录）——后者在 S7-1200 上
             表现为 ``ConnectionError('Connection aborted.', RemoteDisconnected)``，
             只看类名会被误判成网络不通。
    """
    log = log or (lambda s: None)
    try:
        r = sess.get(target, headers=headers, timeout=tmo,
                     allow_redirects=True, stream=True)
    except Exception as e:
        return 0, {}, b"", "%s: %s" % (e.__class__.__name__, e)
    body = b""
    try:
        for chunk in r.iter_content(8192):
            if chunk:
                body += chunk
    except Exception as e:
        if body:
            log("读取 %s 正文时断流（已收到 %d 字节，按部分正文继续）：%s"
                % (target, len(body), e.__class__.__name__))
        else:
            try:
                r.close()
            except Exception:
                pass
            return (r.status_code, dict(r.headers), b"",
                    "%s: %s" % (e.__class__.__name__, e))
    try:
        r.close()
    except Exception:
        pass
    return r.status_code, dict(r.headers), body, ""


def _is_hard_connect_error(text):
    """这条错误是不是「网络根本不通、后面不用再试」。

    ``RemoteDisconnected`` / ``ConnectionError('Connection aborted.')`` 在现场
    很常见：PLC 收下请求但因为我们没带会话直接掐掉连接。这种情况必须继续
    往下走登录流程，否则现场表现就是「1200 上一条策略都不试就报连不上」。

    注意 ``ConnectionError`` 这个名字两种含义都有，所以要看消息文本里有没有
    ``RemoteDisconnected`` / ``aborted`` 才能区分。
    """
    s = str(text or "")
    if not s:
        return False
    for soft in ("RemoteDisconnected", "aborted", "ProtocolError",
                 "ChunkedEncoding", "SSLError", "TooManyRedirects",
                 "ContentDecoding", "InvalidURL", "MissingSchema"):
        if soft in s:
            return False
    return ("ConnectTimeout" in s or "ConnectionError" in s
            or "ConnectionRefused" in s or "NewConnection" in s
            or "timed out" in s or "超时" in s)


def _sie_browser_nav_url(url, base):
    """拼出「经门户进入文件浏览器」的地址，让会话拿到文件访问权。

    实测：登录成功后直接 GET ``/Filebrowser?Path=/DataLogs/123.csv&RAW``
    会回一页 16 KB 的网页；先走进
    ``/Portal/Portal.mwsl?PriNav=Filebrowser&Path=/DataLogs/`` 再取，
    才回文件本体（带 ``Content-Disposition: attachment;filename="123.csv"``）。

    :return: 导航 URL；取不到目标目录时返回空串（调用方跳过这一步）。
    """
    if not base:
        return ""
    path, query = _url_path_query(url)
    target = _query_get(query, "Path") or _query_get(query, "path")
    if not target:
        return ""
    folder = target.rsplit("/", 1)[0] or "/"
    from urllib.parse import quote
    return (base + "/Portal/Portal.mwsl?PriNav=Filebrowser&Path="
            + quote(folder))


def _host_of(base):
    """从 ``https://192.168.10.115`` 取主机名，供 cookies.set 指定 domain。"""
    try:
        rest = base.split("://", 1)[-1]
        return rest.split("/", 1)[0].split(":", 1)[0]
    except Exception:
        return ""


def _sie_parse_login_form(html):
    """从西门子 PLC 的登录页里抠出真实表单地址与字段名。

    现场两台设备的登录页（S7-1200/1500 Web 服务器）长这样::

        <form ... action="https://192.168.10.115/FormLogin" method="POST"
              id="loginForm">
        <input type="hidden" name="Redirection" value="">
        <input type="text"  name="Login"    maxlength="40">
        <input type="password" name="Password" maxlength="32">
        <button type="submit" onclick="setLoginCookie();">

    我们最早是硬猜 ``/FileBrowser/Login`` + ``username/password``，与现场完全
    对不上，所以登录永远拿不到会话。这里直接读页面，不猜。

    :return: ``(action, method, fields)``；``fields`` 是
             ``[(name, value, is_hidden), ...]``。取不到表单时返回全空。
    """
    try:
        import re
    except Exception:
        return "", "", []
    txt = html or ""
    # 门户页里有好几个 <form>（语言选择、日期设置、登录），第一个不是登录表单。
    # 认「含 password 输入框」的那一个：现场实测取第一个会拿到
    # /Portal/ChangeLanguage.mwsl，POST 上去 404，白等一轮。
    chosen = ""
    for m in re.finditer(r"<form\b[^>]*>(.*?)</form>", txt, re.I | re.S):
        if re.search(r'type\s*=\s*["\']password["\']', m.group(1), re.I):
            chosen = m.group(1)
            action, method = "", "post"
            tag = m.group(0)[:m.group(0).find(">") + 1]
            a = re.search(r'action\s*=\s*"([^"]*)"', tag, re.I) or \
                re.search(r"action\s*=\s*'([^']*)'", tag, re.I)
            if a:
                action = a.group(1).strip()
            mm = re.search(r'method\s*=\s*"([^"]*)"', tag, re.I)
            if mm:
                method = (mm.group(1) or "post").strip().lower()
            break
    if not chosen:
        return "", "", []
    fields = []
    for tag in re.findall(r"<input\b[^>]*>", chosen, re.I):
        n = re.search(r'name\s*=\s*"([^"]*)"', tag, re.I) or \
            re.search(r"name\s*=\s*'([^']*)'", tag, re.I)
        if not n:
            continue
        name = n.group(1)
        v = re.search(r'value\s*=\s*"([^"]*)"', tag, re.I) or \
            re.search(r"value\s*=\s*'([^']*)'", tag, re.I)
        typ = re.search(r'type\s*=\s*"([^"]*)"', tag, re.I)
        is_hidden = bool(typ and (typ.group(1) or "").lower() == "hidden")
        fields.append((name, v.group(1) if v else "", is_hidden))
    return action, method, fields


def _sie_pick_fields(fields, user, pwd):
    """把用户/密码填进表单字段：认 Login/Password 这类名字，认不出就按顺序。"""
    out = {}
    text_slots, pwd_slots = [], []
    for name, value, is_hidden in fields:
        if is_hidden:
            out[name] = value
            continue
        low = name.lower()
        if "pass" in low or "pwd" in low:
            pwd_slots.append(name)
        elif "log" in low or "user" in low or "name" in low:
            text_slots.append(name)
        else:
            out[name] = value
    if text_slots:
        out[text_slots[0]] = user or ""
    if pwd_slots:
        out[pwd_slots[0]] = pwd or ""
    if not text_slots and not pwd_slots:
        # 页面里没有可识别的输入框（例如整页是 JS 渲染的）：按西门子约定兜底
        out.setdefault("Login", user or "")
        out.setdefault("Password", pwd or "")
    return out


def _sie_origin_headers(base, referer=None):
    """西门子表单登录强制要 Origin/Referer，缺了直接回 400 BAD REQUEST。

    实测：只带 User-Agent 与表单正文 → 400；补上 Origin + Referer → 302 成功。
    这是本模块最早登录不上、现场看着像"账号密码错"的真因。
    """
    h = {}
    if base:
        h["Origin"] = base
    if referer:
        h["Referer"] = referer
    return h


def _html_download_links(html, base):
    """从 HTML 里抠出可能的下载链接。

    两种都要认：

    * FileBrowser 的 ``Download?Path=...``（现场这台控制器就是这种）
    * 直接的 ``*.csv`` 文件链接（有些控制器/静态目录直接给文件路径）

    控制器回登录页/目录页时，正文里往往仍带着真正的下载链接（带 token 或
    带完整 Path）。把这些挑出来直接试，是最后一条能自动救回来的路。
    只认这两种形态是有意的：无差别跟进页面里的所有链接会把登录页、帮助页、
    甚至退出登录都点一遍，比不救更糟。
    """
    links = []
    try:
        import re
        patterns = (
            r"""(?:href|src|action)\s*=\s*["']([^"']*Download\?[^"']*)["']""",
            r"""(?:href|src|action)\s*=\s*["']([^"']*\.csv(?:\?[^"']*)?)["']""",
        )
        for pattern in patterns:
            for m in re.finditer(pattern, html, re.I):
                link = m.group(1).replace("&amp;", "&").strip()
                if not link:
                    continue
                if link.startswith("http://") or link.startswith("https://"):
                    pass
                elif link.startswith("/"):
                    link = base + link
                else:
                    link = base + "/" + link
                if link not in links:
                    links.append(link)
    except Exception:
        pass
    return links


#: 旧程序 ``main.py:data_get()`` 里硬编码的控制器口令。现场一直用这组值，
#: 新程序把口令挪进设置后没填就会「下载到登录页」——所以未配置时按它兜一次，
#: 让升级后的行为与原程序一致；设置里填了口令就一律以设置为准。
LEGACY_HTTP_PWD = "123456"
LEGACY_HTTP_USER = "admin"


# 会话缓存：现场 S7-1200 每发一次 HTTP 请求要 3 秒左右，一次取数要
# 「取门户页 → 登录 → 导航 → 下载」四趟，每件工件都重新走一遍就是 12~15 秒，
# 节拍根本跟不上。这里把登录后的 Session 按 (站点, 用户名, 密码) 缓存起来，
# 下一件直接带 cookie 下载，实测降到 1 趟。
_SESSION_CACHE = {}


def _new_http_session():
    """建一个关掉证书校验的 Session（现场 PLC 是自签名证书）。"""
    import requests

    session = requests.Session()
    # 现场 PLC 的 Web 服务器是自签名证书，且 TLS 握手要 5 秒以上。不关校验则
    # 直接 SSLError；`verify=False` 只在读现场这台设备用，不涉及外网。
    try:
        session.verify = False
        import urllib3
        urllib3.disable_warnings()
    except Exception:
        pass
    return session


def _session_for(base, user, pwd):
    """取（或建）该站点的复用会话。切换账号或站点会自动换一个。"""
    key = (str(base or ""), str(user or ""), str(pwd or ""))
    session = _SESSION_CACHE.get(key)
    if session is None:
        session = _new_http_session()
        _SESSION_CACHE[key] = session
    return session


def reset_http_sessions():
    """丢弃所有缓存会话（改密码、对端重启、或测试要干净起点时用）。"""
    for s in list(_SESSION_CACHE.values()):
        try:
            s.close()
        except Exception:
            pass
    _SESSION_CACHE.clear()


def _http_fetch_csv(url, user, pwd, headers, timeout, connect_timeout, log=None,
                    session=None):
    """尽最大努力**真的下到 CSV 正文**，而不是拿到一页 HTML 就回去解析。

    为什么不能只用 Basic 认证一次 GET：现场控制器（FileBrowser）在请求没带
    登录 cookie 时，会回 **HTTP 200 + 登录页/目录页**。旧程序 `data_get()`
    只判 `status_code == 200 and content` 就把正文写进缓存，于是缓存里躺着一页
    HTML，之后每次都"解析出 0 行"，而这台机器上换用别的本地 CSV 又是好的——
    现场看起来就是「联网下载异常、本地能过」。

    依次尝试：
      ① Basic 认证直连（与旧程序完全一致，能通就用它）
      ② 表单登录拿 cookie 再下（FileBrowser 的常见登录口与字段名都试一遍）
      ③ 从回帧 HTML 里挑出真实下载链接再下

    :return: ``(content_or_None, strategies, err)``；``strategies`` 是
             ``[(策略名, 结果说明), ...]``，随 ``FetchResult.info`` 回给界面，
             现场能直接看到卡在哪一步。
    """
    log = log or (lambda s: None)
    strategies = []
    tmo = (min(connect_timeout, timeout), timeout)
    # 总预算：控制器回 200 + 登录页时，11~13 条策略会一条条各等到 http.timeout_s，
    # 现场实测一次取数卡 20 秒（每件都这样，节拍直接崩）。这里给整轮一个上限，
    # 超了就带着已试过的记录返回，不再继续试后面的策略。
    # 预算取 max(connect_timeout*2, 8s)：正常能下的现场 2 趟请求就结束，
    # 走不到这个上限；真正掉线时由下面的「硬连接失败」提前返回。
    try:
        budget = max(8.0, float(connect_timeout) * 2.0)
    except (TypeError, ValueError):
        budget = 8.0
    budget = min(budget, 60.0)
    t_start = time.time()

    def _out_of_budget():
        return (time.time() - t_start) >= budget

    def _tmo_now():
        """按剩余预算收窄单次请求的超时。

        只检查「进函数前还有没有预算」挡不住最后一条：它可能刚好在预算边界
        上开始，然后自己再等满 http.timeout_s（现场实测 12 秒里有 10 秒是这
        一条）。把读超时也压到剩余预算，整轮才能真正封在预算附近。
        """
        remain = budget - (time.time() - t_start)
        if remain <= 0.5:
            remain = 0.5
        return (min(connect_timeout, remain), min(timeout, remain))
    try:
        import requests
        from requests.auth import HTTPBasicAuth
    except ImportError as e:
        return None, strategies, "缺少 requests 库，无法联网下载：%s" % (e,)

    def _try_get(sess, target, why, extra_headers=None):
        if _out_of_budget():
            return None
        req_headers = headers
        if extra_headers:
            req_headers = dict(headers)
            req_headers.update(extra_headers)
        # 用容错读取：S7-1200 的 Web 服务器收尾不干净，正文收全了却会在最后
        # 抛 ChunkedEncodingError。直接调 sess.get() 会把这份本已到手的正文丢掉。
        status, resp_headers, body, err_name = _http_get_tolerant(
            sess, target, req_headers, _tmo_now(), log)
        if not status:
            if _is_hard_connect_error(err_name):
                strategies.append((why, "连不上对端：网络不通或地址/端口不对"))
            else:
                strategies.append((why, "服务器收下请求后直接断开（%s）："
                                   "多半是没带有效会话" % (err_name or "无响应")))
            return None
        kind = _sniff_payload(body)
        strategies.append((why, "HTTP %d，%s，%d 字节"
                           % (status, _KIND_TEXT.get(kind, kind),
                              len(body))))
        if status == 200 and kind == "csv":
            return body
        # 不是 CSV 就把这块正文留着：它多半就是登录页/目录页，策略③ 可以直接
        # 从里面抠下载链接，不必为同一个 URL 再 GET 一次（相机慢时要白等一整个
        # http.timeout_s）。
        if kind == "html" and len(body) > seen_html[1]:
            seen_html[0] = body.decode("utf-8", "ignore")
            seen_html[1] = len(body)
        return None

    session = session or _new_http_session()
    # 见过的那一页 HTML（策略①/② 顺手留下的）与它的字节数，供策略③ 复用
    seen_html = [None, 0]
    tried = [0]
    try:
        # ⓪ 复用上一次已登录的会话直接取：S7-1200 一趟请求约 3 秒，四趟就是
        # 十几秒，每件工件重登一次节拍跟不上。会话还有效时这一趟就拿到文件。
        if session.cookies.get("siemens_ad_session"):
            base0 = _url_base(url)
            fast_headers = dict(headers)
            fast_headers["Referer"] = (
                base0 + "/Portal/Portal.mwsl?PriNav=Filebrowser")
            tried[0] += 1
            got = _try_get(session, url, "复用已登录会话", fast_headers)
            if got is not None:
                return got, strategies, None
            # 会话过期（控制器重启/超时）就清掉 cookie 重新走完整登录，
            # 否则后面每一步都会拿到 302 转圈。
            try:
                session.cookies.clear()
            except Exception:
                pass
            strategies.append(("复用已登录会话", "会话已失效，改为重新登录"))

        # ① 与旧程序一致：Basic 认证直连下载地址
        session.auth = HTTPBasicAuth(user or "", pwd or "")
        tried[0] += 1
        got = _try_get(session, url, "Basic 认证直连")
        if got is not None:
            return got, strategies, None
        # 第①步连 TCP 都没连上 → 网络/地址问题，后面 21 次只会把节拍拖死。
        # 现场相机掉线时这个兜底尤其重要：一次取数不能等 20 秒。
        if _last_was_connect_failure(strategies):
            return None, strategies, _conn_failure_text(strategies)

        # ② 西门子 PLC（S7-1200/1500）Web 服务器的 FileBrowser 登录。
        # 这是现场实际用的那套：先取门户页，置 coming_from_login，再 POST
        # /FormLogin（字段 Login/Password，且必须带 Origin/Referer），拿到
        # siemens_ad_session 之后，/Filebrowser?Path=...&RAW 才会回文件本体；
        # 没登录时它回 302 + siemens_automation_filebrowser_error=17/18，
        # requests 跟下去会变成 30 次重定向循环（TOO MANY REDIRECTS）。
        base = _url_base(url)
        if base:
            try:
                _st, _hd, _body, _en = _http_get_tolerant(
                    session, base + "/Portal/Portal.mwsl", headers, tmo, log)
                portal_html = _body.decode("utf-8", "ignore")
                action, method, fields = _sie_parse_login_form(portal_html)
                if action:
                    if not action.lower().startswith("http"):
                        action = base + ("" if action.startswith("/") else "/") \
                            + action
                    session.cookies.set("coming_from_login", "true",
                                        domain=_host_of(base), path="/")
                    form = _sie_pick_fields(fields, user or "", pwd or "")
                    hdr2 = dict(headers)
                    hdr2.update(_sie_origin_headers(
                        base, base + "/Portal/Portal.mwsl"))
                    # 登录是 POST，不能复用 GET 的容错函数；这里单独发一次，
                    # 并且同样容忍「正文收全了才断流」的情况（S7-1200 的毛病），
                    # 因为会话 cookie 在那之前就已经到位了。
                    try:
                        lr = session.post(action, data=form, headers=hdr2,
                                          timeout=_tmo_now(), allow_redirects=True,
                                          stream=True)
                        lr_status = lr.status_code
                        try:
                            for _c in lr.iter_content(8192):
                                pass
                        except Exception:
                            pass
                        try:
                            lr.close()
                        except Exception:
                            pass
                    except Exception as e:
                        strategies.append(("西门子登录 %s" % action,
                                           _short_exc(e)))
                        lr_status = 0
                    err_c = session.cookies.get(
                        "siemens_automation_filebrowser_error")
                    if session.cookies.get("siemens_ad_session"):
                        strategies.append(
                            ("西门子登录 %s" % action,
                             "HTTP %d，已拿到会话；字段 %s"
                             % (lr_status, ",".join(sorted(form)))))
                        # 登录后必须先经门户进入一次 FileBrowser，控制器才会把
                        # 文件区标记为"本次会话可访问"；跳过这一步直接取
                        # /Filebrowser?Path=...&RAW 会回 302 或一整页网页。
                        nav = _sie_browser_nav_url(url, base)
                        if nav:
                            try:
                                session.get(nav, headers=headers, timeout=_tmo_now(),
                                            allow_redirects=True)
                                strategies.append(("进入文件浏览器", nav))
                            except Exception as e:
                                strategies.append(("进入文件浏览器", _short_exc(e)))
                        # 取文件的请求必须带 Referer 指到门户的文件浏览器页，
                        # 缺了它控制器回 302（跟随下去就是转圈），而带了它才回
                        # 文件本体 —— 这是实测唯一有效的组合，与是否先导航无关。
                        dl_headers = dict(headers)
                        dl_headers["Referer"] = nav or (
                            base + "/Portal/Portal.mwsl?PriNav=Filebrowser")
                        got = _try_get(session, url, "西门子登录后下载",
                                       extra_headers=dl_headers)
                        if got is not None:
                            return got, strategies, None
                    else:
                        strategies.append(
                            ("西门子登录 %s" % action,
                             "HTTP %d，没拿到会话%s；表单字段 %s"
                             % (lr.status_code,
                                "（错误码 %s）" % err_c if err_c else "",
                                ",".join(sorted(form)))))
                else:
                    strategies.append(("西门子登录",
                                       "门户页里没找到登录表单"))
            except Exception as e:
                strategies.append(("西门子登录", _short_exc(e)))

        # ②b 通用表单登录拿 cookie 再下（非西门子的老控制器用这套）
        logged_in = False
        if base:
            session.auth = None
            # 只试两组最常见的字段名：试满 5×4=20 次会让相机掉线时的取数卡十几秒，
            # 而现场控制器（若有登录口）用的就是前两组之一。
            field_sets = (("username", "password"), ("user", "pass"))
            endpoints = [base + "/FileBrowser/Login", base + "/FileBrowser/"]
            logged_in = False
            for ep in endpoints:
                for ukey, pkey in field_sets:
                    if _out_of_budget():
                        break
                    try:
                        lr = session.post(ep, data={ukey: user or "",
                                                    pkey: pwd or ""},
                                          headers=headers, allow_redirects=True,
                                          timeout=_tmo_now())
                    except Exception as e:
                        strategies.append(("表单登录 %s" % ep, _short_exc(e)))
                        continue
                    if lr.status_code in (200, 302, 303) and session.cookies:
                        strategies.append(("表单登录 %s" % ep,
                                           "HTTP %d，字段 %s/%s，已拿到 cookie"
                                           % (lr.status_code, ukey, pkey)))
                        logged_in = True
                        break
                    # 没拿到 cookie 也要留一行，否则现场看不出「登录没成」
                    strategies.append(("表单登录 %s" % ep,
                                       "HTTP %d，字段 %s/%s，没拿到 cookie"
                                       % (lr.status_code, ukey, pkey)))
                if logged_in:
                    break
            if logged_in:
                got = _try_get(session, url, "登录后下载")
                if got is not None:
                    return got, strategies, None

        # ③ 从回帧 HTML 里找真实下载链接
        page = None
        # 登录成功后页面内容会变，必须重新取；登录没成功时策略① 拿到的就是
        # 同一页，直接复用，省掉一次完整 GET（相机慢时这一步要等 http.timeout_s）。
        if logged_in:
            try:
                pr = session.get(url, headers=headers, allow_redirects=True,
                                 timeout=_tmo_now())
                if pr.status_code == 200 and \
                        _sniff_payload(pr.content or b"") == "html":
                    page = (pr.content or b"").decode("utf-8", "ignore")
            except Exception as e:
                strategies.append(("取页面找链接", _short_exc(e)))
        elif seen_html[0]:
            page = seen_html[0]
            strategies.append(("复用已取到的页面", "直接解析策略①② 收到的 HTML，"
                                                  "不再重复下载"))
        if page:
            for link in _html_download_links(page, base)[:5]:
                got = _try_get(session, link, "HTML 内链接")
                if got is not None:
                    return got, strategies, None

        # ③b 页面里没链接时，按控制器常见的下载约定直接猜地址。
        # FileBrowser 这类控制器的下载地址根本不写在页面里，它就是
        # /FileBrowser/Download?Path=... 这个固定形式——真正的地址一直在我们
        # 自己的 http.url 里，只是刚才没带上有效会话。探测完页面还不成，就照
        # 这个约定把候选再走一遍，每次尝试都留痕。
        guess = _fallback_download_urls(url, base) if base else []
        for link in guess[:8]:
            if _out_of_budget():
                strategies.append(("总时间预算用尽",
                                   "已等 %.1f 秒仍未下到 CSV，停止继续尝试" % budget))
                break
            short = link[len(base):] if link.startswith(base) else link
            got = _try_get(session, link, "备用地址 " + short)
            if got is not None:
                return got, strategies, None
    finally:
        try:
            session.close()
        except Exception:
            pass

    detail = "；".join("%s → %s" % (a, b) for a, b in strategies) or "无"
    err = ("联网下载没拿到 CSV 数据文件（耗时 %.1f 秒，已尝试 %d 种方式：%s）。"
           "请确认 http.url 填的是文件下载地址而不是页面地址；"
           "若控制器需要登录，先在浏览器登录，再复制「下载」按钮上的完整链接"
           "（通常带 ?auth=<token>）填回 http.url"
           % (time.time() - t_start, len(strategies), detail))
    log("http fetch failed: %s" % detail)
    return None, strategies, err


class FetchResult(object):
    """取数结果。`ok=False` 时 `x`/`y` 为空，`error` 说明原因。"""

    __slots__ = ("ok", "x", "y", "info", "error")

    def __init__(self, ok, x=None, y=None, info=None, error=None):
        self.ok = ok
        self.x = x or []
        self.y = y or []
        self.info = info or {}
        self.error = error

    def __repr__(self):
        return ("FetchResult(ok=%r n=%d source=%r stale=%r err=%r)"
                % (self.ok, len(self.x), self.info.get("source"),
                   self.info.get("stale_seconds"), self.error))


class DataSource(object):
    """按配置取一份 XY 曲线数据。

    :param cfg:  luowen_config.Config 实例（或任何有 get/get_float/get_int 的对象）
    :param log: 日志回调，签名 log(str)
    """

    def __init__(self, cfg, log=None):
        self.cfg = cfg
        self.log = log or (lambda s: None)
        self._last_ok = None          # (timestamp, FetchResult) 仅供诊断

    # ------------------------------------------------------------ 入口
    def fetch(self, csv_path=None):
        """取一份数据。csv_path 优先（离线复算/自测用），否则走配置。"""
        if csv_path:
            return self._from_file(csv_path, source="explicit")

        if self.cfg.get_bool("flags.prefer_local_csv", False):
            r = self._from_newest_csv()
            if r.ok:
                return r
            self.log("local csv unavailable: %s" % r.error)

        # ① 取数口令。
        # 设置里没填密码时**不再直接跳过 HTTP**：旧程序 main.py:data_get() 一直
        # 用硬编码的 admin/123456，现场控制器就是按这组口令工作的，升级后一填空
        # 就"联网下载失败、本地能过"。这里退回旧程序那组口令再试一次，并在日志
        # 与返回体里标明「用的是默认口令」，提示去参数页改成正式口令。
        user, pwd, placeholder = self.cfg.http_credentials()
        legacy_creds = False
        if placeholder:
            user = user or LEGACY_HTTP_USER
            pwd = LEGACY_HTTP_PWD
            legacy_creds = True
            self.log("http password not configured: 按旧程序默认口令 %s 试一次"
                     "（请到「参数设置 → 联网下载」填写正式口令）" % user)
        if not str(user or "").strip():
            self.log("http user not configured -> skip download, use local csv")
            return self._from_newest_csv()

        r = self._from_http(user, pwd)
        if legacy_creds:
            r.info["legacy_credentials"] = True
        if r.ok:
            return r

        # ② HTTP 失败 → 降级本地最新 CSV，但**标记 stale 并告警**
        self.log("http fetch failed (%s) -> fallback to local csv" % r.error)
        r2 = self._from_newest_csv()
        if r2.ok:
            r2.info["fallback_from"] = "http"
            r2.info["http_error"] = r.error
            self.log("FALLBACK: using local csv %r (stale=%rs)"
                     % (r2.info.get("path"), r2.info.get("stale_seconds")))
            return r2
        return FetchResult(False, error="http+local both failed: %s / %s"
                           % (r.error, r2.error))

    # ------------------------------------------------------------ HTTP
    def _from_http(self, user, pwd):
        url = self.cfg.get("http.url")
        timeout = self.cfg.get_float("http.timeout_s", 10.0)
        connect_timeout = self.cfg.get_float("http.connect_timeout_s", 5.0)
        cache = self.cfg.get("path.csv_cache")

        try:
            import requests
            from requests.auth import HTTPBasicAuth
        except ImportError as e:
            return FetchResult(False, error="requests missing: %s" % e)

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Referer": url.rsplit("/", 1)[0] + "/",
        }
        t0 = time.time()
        # 多策略下载：Basic 认证拿到 HTML 时，再试「表单登录后下载」与
        # 「从 HTML 里抠出真实下载链接」。现场控制器（FileBrowser）在
        # 未携带登录 cookie 时会回 200 + 登录页，光靠 Basic 认证下不到 CSV。
        # 复用该站点的会话：登录一次之后，后面的工件只花一趟请求就能下到文件。
        # 换站点 / 换账号会自动换一个新 Session（见 _session_for）。
        sess = _session_for(_url_base(url), user, pwd)
        content, strategy_log, err = _http_fetch_csv(
            url, user, pwd, headers, timeout, connect_timeout, log=self.log,
            session=sess)
        if content is None:
            info = {"source": "http", "url": url, "bytes": 0,
                    "http_ms": round((time.time() - t0) * 1000.0, 1),
                    "stale_seconds": 0.0, "strategies": strategy_log}
            return FetchResult(False, info=info, error=err)

        elapsed = time.time() - t0
        info = {"source": "http", "url": url, "bytes": len(content),
                "http_ms": round(elapsed * 1000.0, 1), "stale_seconds": 0.0,
                "strategies": strategy_log}

        # ① 先判正文到底是不是 CSV。
        # 现场控制器在「路径不对 / 需要登录跳转 / 目录列表页」这几种情况下会回
        # HTTP 200 + 一个 HTML 页面（实测 3321 字节 `<!DOCTYPE html>`）。原先直接
        # 当 CSV 解析只会得到「no valid rows」，看不出是「下载到的是网页」；
        # 更糟的是它会把这段 HTML 原子写进 csv_cache，下一件工件继续用这份坏缓存
        # 当「旧数据」凑合算——现场表现就是「联网下载解析异常，本地却能过」。
        kind = _sniff_payload(content)
        info["payload_kind"] = kind
        head = (content or b"")[:400].decode("utf-8", "ignore")
        info["first_line"] = (head.splitlines() or [""])[0][:200]
        if kind != "csv":
            return FetchResult(
                False, info=info,
                error=("HTTP 200 但正文不是 CSV（%s，%d 字节，首行：%r）。"
                       "常见原因：http.url 指向了目录列表页或需要登录跳转，"
                       "而不是文件下载地址；请用浏览器直接访问该 URL，"
                       "确认它直接下载 Example.csv 再填回来"
                       % (_KIND_TEXT.get(kind, kind), len(content),
                          info["first_line"][:80])))

        # ② 确认是 CSV 才原子写缓存（缓存写失败不影响本次测量）
        if cache:
            try:
                d = os.path.dirname(cache)
                if d and not os.path.isdir(d):
                    os.makedirs(d)
                tmp = cache + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(content)
                os.replace(tmp, cache)
                info["cache"] = cache
            except Exception as e:
                self.log("cache write failed (ignored): %s" % e)

        text = content.decode("utf-8", "ignore")
        x, y, pinfo = self._parse(text)
        info.update(pinfo)
        if not x:
            return FetchResult(False, info=info,
                               error="http payload had no valid rows")
        return FetchResult(True, x, y, info)

    # ------------------------------------------------------------ 本地
    def _from_newest_csv(self):
        csv_dir = self.cfg.get("path.csv_dir")
        pattern = os.path.join(csv_dir, "*.csv")
        files = [(os.path.getmtime(p), p) for p in glob.glob(pattern)]
        if not files:
            # 退到缓存文件。这份缓存可能是上一件、甚至上周的，必须把"多旧"
            # 一起报出去：界面只写"已回退到缓存文件"时，现场没法判断这次
            # 测量用的是不是陈数据。
            cache = self.cfg.get("path.csv_cache")
            if cache and os.path.isfile(cache):
                r = self._from_file(cache, source="cache")
                try:
                    r.info["stale_seconds"] = round(
                        time.time() - os.path.getmtime(cache), 1)
                except Exception:
                    pass
                return r
            return FetchResult(False, error="no csv in %r" % csv_dir)
        files.sort(reverse=True)
        mtime, path = files[0]
        r = self._from_file(path, source="local_csv")
        r.info["stale_seconds"] = round(time.time() - mtime, 1)
        return r

    def _from_file(self, path, source="file"):
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except Exception as e:
            return FetchResult(False, error="%s: %s" % (e.__class__.__name__, e))
        # 老版本会在下载失败时把 HTML 页面写进 csv_cache（只判了 HTTP 200），
        # 那份坏缓存留着的话，本地取数会永远"解析 0 行"。这里如实指出是网页，
        # 而不是给一句没有指向性的 no valid rows。
        kind = _sniff_payload(raw)
        if kind != "csv":
            return FetchResult(
                False,
                info={"source": source, "path": path, "bytes": len(raw),
                      "payload_kind": kind},
                error=("文件不是 CSV（%s，%d 字节）：%s。"
                       "如果是下载缓存，删掉它让程序重新下载"
                       % (_KIND_TEXT.get(kind, kind), len(raw), path)))
        text = raw.decode("utf-8", "ignore")
        x, y, pinfo = self._parse(text)
        info = {"source": source, "path": path, "bytes": len(raw),
                "payload_kind": kind}
        info.update(pinfo)
        if not x:
            return FetchResult(False, info=info,
                               error=_no_points_text(path, pinfo))
        return FetchResult(True, x, y, info)

    # ------------------------------------------------------------ 解析
    def _parse(self, text):
        """与 main.py:199-221 等价的解析，但更宽容。

        支持的两种行格式：
            `1,"+27976;-24435"`      现场相机导出（第 2 列是 "x;y"）
            `+27976;-24435`          纯两列
        换算：x = |x - x_first| / ServoToMM；y = y / ReadToMM。

        行分成三类，必须分开计数：表头这类「没有 x;y 列」的行、转不成浮点的
        坏行、以及 y 为 -999999 哨兵（相机未采到值）的行。三类混在一个
        skipped 里时，现场只看得到「0 行」，分不清是格式不对、文件坏了，
        还是这一趟相机根本没采到数据。
        """
        servo_mm = self.cfg.get_float("unit.servo_to_mm", 100.0)
        read_mm = self.cfg.get_float("unit.read_to_mm", 10000.0)

        x_data = []
        y_data = []
        x_f = None
        skipped = 0
        total = 0
        no_cell = 0
        bad_value = 0
        sentinel = 0

        reader = csv.reader(io.StringIO(text))
        for row in reader:
            if not row:
                continue
            total += 1
            # 找出这一行里真正承载 "x;y" 的那一列
            cell = None
            if len(row) >= 2 and ";" in row[1]:
                cell = row[1]
            elif ";" in row[0]:
                cell = row[0]
            if cell is None:
                skipped += 1
                no_cell += 1
                continue

            sl = cell.split(";")
            if len(sl) < 2:
                skipped += 1
                bad_value += 1
                continue
            try:
                xv = float(sl[0])
                yv = float(sl[1])
            except (TypeError, ValueError):
                skipped += 1
                bad_value += 1
                continue
            if yv <= -999998:                 # 与 data_get() 同一过滤口径
                skipped += 1
                sentinel += 1
                continue
            if x_f is None:
                x_f = xv
            x_data.append(abs(xv - x_f) / servo_mm)
            y_data.append(yv / read_mm)

        info = {
            "n_points": len(x_data),
            "rows_total": total,
            "rows_skipped": skipped,
            # 三类分开回传，界面据此能说清「为什么是 0 行」
            "rows_no_cell": no_cell,
            "rows_bad_value": bad_value,
            "rows_sentinel": sentinel,
        }
        if x_data:
            info["x_span_mm"] = round(x_data[-1] - x_data[0], 4)
        return x_data, y_data, info


# ---------------------------------------------------------------- 连通性探针
def probe_http_csv(url, user=None, password=None, timeout_s=10.0, preview=5,
                   connect_timeout_s=5.0, cfg=None):
    """真发一次 HTTP GET，把「能不能取到、取到的是什么」原样告诉界面。

    为什么单独造一个而不是复用 ``DataSource.fetch``：

      * ``fetch`` 会**写缓存**、会在失败时**降级本地 CSV**——用来做连通性测试
        就污染了现场数据（测一次就把 csv_cache 覆盖成本次正文），而且失败时
        返回的是"本地那份能读"，界面会误以为网络通了；
      * 这个函数严格只读：不写 ``path.csv_cache``、不读本地 CSV、不改全局状态。

    返回体字段：
        ok         bool          是否取到且解析出有效数据行
        err        str|None      中文失败原因（连不上/超时/401/404/正文没数据）
        url        str           实际请求的地址
        status     int|None      HTTP 状态码；连接阶段就失败时为 None
        bytes      int           正文字节数（没取到为 0）
        ms         float         耗时（毫秒）
        rows       int           解析出的有效点数
        preview    list          前 ``preview`` 个点 ``[{"x":..,"y":..}, ...]``
        parsed_ok  bool          解析出了有效行（与 ok 基本等价，保留以便区分
                                 「HTTP 通了但正文没数据」这一具体情形）
        first_line str           正文第一行（最多 200 字符，便于人工核对）
    """
    out = {
        "ok": False, "err": None, "url": str(url or ""), "status": None,
        "bytes": 0, "ms": 0.0, "rows": 0, "preview": [],
        "parsed_ok": False, "first_line": "",
        # 契约字段恒定存在：前端「测试下载」面板按 payload_kind 判断
        # 「拿到的是数据文件还是网页」。失败时也必须给出该键，否则前端
        # 只能显示空白行，现场看不出到底是没下到还是下到了网页。
        "payload_kind": None, "payload_kind_text": "",
    }
    if not str(url or "").strip():
        out["err"] = "URL 为空，请先在「参数」里配置 http.url"
        return out

    try:
        import requests
        from requests.auth import HTTPBasicAuth
    except ImportError as e:
        out["err"] = "缺少 requests 库，无法测试 HTTP 取数：%s" % (e,)
        return out

    try:
        timeout = float(timeout_s)
    except (TypeError, ValueError):
        timeout = 10.0
    timeout = max(0.5, min(60.0, timeout))
    try:
        connect_timeout = float(connect_timeout_s)
    except (TypeError, ValueError):
        connect_timeout = 5.0
    connect_timeout = max(0.5, min(60.0, connect_timeout))

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Referer": str(url).rsplit("/", 1)[0] + "/",
    }

    t0 = time.time()
    content = None
    # 与测量路径用同一套多策略下载：测试面板说「能下」，正式测量就必须真能下到
    content, strategies, err = _http_fetch_csv(
        str(url), user or "", password or "", headers,
        timeout, connect_timeout,
        session=_session_for(_url_base(url), user or "", password or ""))
    out["strategies"] = strategies
    out["ms"] = round((time.time() - t0) * 1000.0, 1)
    if content is None:
        out["err"] = err
        return out
    out["status"] = 200
    out["bytes"] = len(content)
    out["payload_kind"] = _sniff_payload(content)
    out["payload_kind_text"] = _KIND_TEXT.get(out["payload_kind"],
                                             out["payload_kind"])
    text = content.decode("utf-8", "ignore")
    out["first_line"] = (text.splitlines() or [""])[0][:200]

    # 解析口径必须与测量时一致。传进来的 cfg 优先（页面侧传的是 App._cfg()，
    # 带 data_root 覆盖）；没传才退回全局默认，这样测试面板与正式测量不会
    # 因为读了两份不同配置而在换算系数上分叉。
    if cfg is None:
        try:
            import luowen_config as _cfg_mod
            cfg = _cfg_mod.get_config()
        except Exception:
            cfg = None
    if cfg is None:
        # 拿不到配置就别瞎猜换算系数，宁可明确报错
        out["err"] = "读取本机配置失败，无法按 SERVO_TO_MM/READ_TO_MM 解析"
        return out

    ds = DataSource(cfg)
    xs, ys, pinfo = ds._parse(text)
    out["rows"] = len(xs)
    out["parsed_ok"] = bool(xs)
    try:
        n = int(preview)
    except (TypeError, ValueError):
        n = 5
    n = max(0, min(50, n))
    out["preview"] = [{"x": round(xs[i], 4), "y": round(ys[i], 4)}
                      for i in range(min(n, len(xs)))]
    if not xs:
        out["err"] = _no_points_text(out.get("url") or "HTTP 正文", pinfo,
                                     lead="HTTP 200 但正文里没有可解析的数据行"
                                          "（第一行：%r）"
                                          % out["first_line"][:60])
        return out
    out["ok"] = True
    return out


if __name__ == "__main__":
    import luowen_config as _c

    cfg = _c.get_config()
    ds = DataSource(cfg, log=print)
    r = ds.fetch()
    print(r)
    print("info:", r.info)
    if r.ok:
        print("first 5 y:", r.y[:5])
