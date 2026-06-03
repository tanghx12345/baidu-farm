"""
百度农场连环搜索任务自动化（无需 HAR）

核心机制（从 har 抓包逆向得出）：
  1. /act/task/register 返回 url：https://m.baidu.com/s?word=...&token=...&sa=...
  2. 用 baiduboxapp NA Bar 头去 GET 该 url，响应是 brotli/gzip 压缩的
     自定义 protobuf 包装，里面嵌着完整 HTML。
  3. HTML 中包含双重 urlencode 的 task/complete URL，
     URL 自带 sign / userInfo / tasknode / token / query / sa，
     直接解码后请求 /task/complete 即可完成本轮任务。
  4. /task/complete 响应里又给出 taskDetail.url（下一轮搜索页 URL），
     循环步骤 2~4，直至 finishall=True 或服务端不再返回 taskDetail。

因此每个连环任务每天只需一次 register，不再需要任何离线 HAR。
"""

import json
import re
import time
import urllib.parse

import brotli
import requests

# 从 farm_tasks 导入 RUNTIME UA（支持 per-account 自定义）
import farm_tasks


# ===== 解码工具 =====
COMPLETE_RE = re.compile(r'task%2Fcomplete%3F[^"<>\s]+?(?=%22|")')


def decompress_search_response(raw_bytes, content_encoding=""):
    """搜索响应外层可能是：原始（未压缩）/ brotli / gzip。
    - 实测线上 NA Bar 接口返回的 chunked 流是未压缩的 protobuf-wrapped HTML，
      第一字节起就是 protobuf 字段，HTML 直接以明文出现。
    - 抓包工具（如 Stream）有时会把整段重新压缩成 br/gzip 再写到 HAR，所以
      离线解析 HAR 时仍要尝试解压。
    策略：先看原始里有没有 `<!DOCTYPE html` 或 `<html`；有就当作未压缩；没有再尝试解压。
    """
    if b"<!DOCTYPE html" in raw_bytes[:4096] or b"<html" in raw_bytes[:4096]:
        return raw_bytes

    ce = (content_encoding or "").lower()
    last_err = None
    for fn_name, fn in (
        ("brotli", lambda b: brotli.decompress(b)),
        ("gzip", lambda b: __import__("gzip").decompress(b)),
        ("zlib_raw", lambda b: __import__("zlib").decompress(b, -15)),
    ):
        if ce == "br" and fn_name != "brotli":
            continue
        try:
            return fn(raw_bytes)
        except Exception as e:
            last_err = e
    raise RuntimeError(f"无法解压搜索响应，最后错误: {last_err}")


def extract_complete_params(decompressed_bytes):
    """从解压后的二进制流里找 HTML，再从 HTML 里解出 task/complete URL 的所有参数。
    返回字典，包含 sign / userInfo / tasknode / token / query / sa / taskid / act / activity / act_ext。
    若 HTML 里没找到（说明该任务今天已做完或 token 失效），返回 None。
    """
    idx = decompressed_bytes.find(b"<!DOCTYPE html")
    if idx < 0:
        idx = decompressed_bytes.find(b"<html")
    if idx < 0:
        return None
    html = decompressed_bytes[idx:].decode("utf-8", "replace")
    m = COMPLETE_RE.search(html)
    if not m:
        return None
    once = urllib.parse.unquote(m.group(0))
    if "?" not in once:
        return None
    qs = urllib.parse.parse_qs(once.split("?", 1)[1], keep_blank_values=True)
    out = {k: urllib.parse.unquote(v[0]) for k, v in qs.items()}
    return out


# ===== 网络层：请求搜索页 =====
NA_BAR_HEADERS_TEMPLATE = {
    "Host": "m.baidu.com",
    "Connection": "keep-alive",
    "d25-status": "2",
    "Accept": "application/x-protobuffer",
    "X-Use-Search-BFF": "1",
    "X-BDBoxApp-NetEngine": "3",
    "User-Agent": "",  # 运行时填充
    "statusbar-height": "47",
    "private-mode": "0",
    "X-BD-QUIC": "1",
    "topbar-height": "91",
    "br_press": "1",
    "X-TurboNet-Info": "3.0.2102.376",
    "X-From-H3-TRNet": "true",
    "Accept-Encoding": "gzip, deflate, br",
    "Accept-Language": "zh-CN,zh",
}


def fetch_search_page(session, search_url, cookie):
    """发 NA Bar 风格的搜索请求，返回 (raw_compressed_bytes, content_encoding)。"""
def fetch_search_page(session, search_url, cookie):
    """请求搜索页，返回 (原始字节, Content-Encoding)。"""
    headers = dict(NA_BAR_HEADERS_TEMPLATE)
    headers["User-Agent"] = farm_tasks.RUNTIME_USER_AGENT_WEB or farm_tasks.USER_AGENT_WEB
    headers["Cookie"] = cookie
    # requests 默认会自动解压 gzip/deflate，但不会处理 br。
    # 我们要拿到原始压缩字节自己处理（用 stream + raw.read），
    # 因为 baidu 那个外层不是标准 HTTP gzip，是「protobuf 头 + 压缩载荷」。
    # 实测：让 requests 自动解压 gzip 后 protobuf 内层还有一段也是 br，
    # 所以直接禁用自动解压更稳。
    headers.pop("Accept-Encoding", None)
    headers["Accept-Encoding"] = "identity"
    r = session.get(search_url, headers=headers, timeout=20, stream=False)
    return r.content, r.headers.get("Content-Encoding", "")


# ===== complete 接口 =====
COMPLETE_HEADERS_TEMPLATE = {
    "Host": "se-act.baidu.com",
    "Accept": "application/json",
    "Content-Type": "application/json",
    "User-Agent": "",  # 运行时填充
    "Accept-Language": "zh-CN,zh-Hans;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
}


def call_complete(session, params, cookie):
    """调用 https://se-act.baidu.com/task/complete?<params>。"""
    headers = dict(COMPLETE_HEADERS_TEMPLATE)
    headers["User-Agent"] = farm_tasks.RUNTIME_USER_AGENT_TALOS or farm_tasks.USER_AGENT_TALOS
    headers["Cookie"] = cookie
    r = session.get(
        "https://se-act.baidu.com/task/complete",
        params=params,
        headers=headers,
        timeout=20,
    )
    try:
        return r.json()
    except Exception:
        return {"status": -1, "raw": r.text[:400]}


# ===== 主流程：register -> 链 =====
def call_register(session, register_params, cookie):
    """调用 /act/task/register，返回 (url, raw_resp)。url 是搜索页 URL。"""
    headers = dict(NA_BAR_HEADERS_TEMPLATE)
    headers["Host"] = "se-act.baidu.com"
    headers["Cookie"] = cookie
    headers["Accept"] = "*/*"
    headers["User-Agent"] = farm_tasks.RUNTIME_USER_AGENT_TALOS or farm_tasks.USER_AGENT_TALOS
    r = session.get(
        "https://se-act.baidu.com/act/task/register",
        params=register_params,
        headers=headers,
        timeout=20,
    )
    try:
        data = r.json()
    except Exception:
        return "", {"status": -1, "raw": r.text[:400]}
    url = data.get("data", {}).get("url", "")
    return url, data


def run_chain_for_task(
    session,
    cookie,
    register_params,
    total_rounds,
    sleep_between=5.0,
    log=print,
):
    """完整跑一个连环任务。

    register_params: 调用 register 用的 query 参数（含 actid/encodeid/zid/taskId/type/sa 等）。
    total_rounds: 想完成的总轮数（如热门小说=15）。
    sleep_between: 模拟阅读秒数。可以是固定值（如 5.0）或 (min, max) 元组（如 (8, 15) 表示 8~15s 随机）。
    """
    import random

    url, reg_resp = call_register(session, register_params, cookie)
    if not url:
        log(f"register 失败: {json.dumps(reg_resp, ensure_ascii=False)[:300]}")
        return 0

    log(f"register 成功，初始搜索 url: {url[:200]}...")

    done = 0
    for i in range(1, total_rounds + 1):
        # 1. 拉搜索页，提取 complete 参数
        try:
            raw, ce = fetch_search_page(session, url, cookie)
            decomp = decompress_search_response(raw, ce)
        except Exception as e:
            log(f"  第 {i} 轮 拉/解搜索页失败: {e}")
            break
        params = extract_complete_params(decomp)
        if not params:
            log(f"  第 {i} 轮 HTML 中没找到 complete URL（任务可能已完成或 token 失效）")
            break
        log(
            f"  第 {i}/{total_rounds} 轮 取得 sign={params.get('sign','')[:8]}... "
            f"tasknode={params.get('tasknode')} query={params.get('query')}"
        )

        # 2. 模拟阅读（随机延迟）
        if isinstance(sleep_between, tuple) and len(sleep_between) == 2:
            delay = random.uniform(sleep_between[0], sleep_between[1])
        else:
            delay = float(sleep_between)
        if delay > 0:
            time.sleep(delay)

        # 3. 调 complete
        comp = call_complete(session, params, cookie)
        if comp.get("status") != 0:
            msg = comp.get("msg") or comp.get("errmsg") or comp.get("raw", "")
            log(f"  第 {i} 轮 complete 失败: {msg}")
            break
        done += 1
        prize = (
            comp.get("data", {})
            .get("dispdetail", {})
            .get("prizedata", {})
            .get("prizeConf", {})
            .get("value", 0)
        )
        log(f"  第 {i} 轮 完成 +{prize} 水滴")

        # 4. 取下一轮 url
        finishall = comp.get("data", {}).get("finishall", False)
        if finishall:
            log(f"  服务端 finishall=True，结束")
            break
        next_url = (
            comp.get("data", {})
            .get("dispdetail", {})
            .get("prizedata", {})
            .get("taskDetail", {})
            .get("url", "")
        )
        if not next_url:
            log(f"  服务端未返回下一轮 url，结束")
            break
        url = next_url

        time.sleep(1.5)

    log(f"任务完成 {done}/{total_rounds} 轮")
    return done


# ===== 自测：用之前抓包的搜索 URL 离线验证解析 =====
def _selftest_offline():
    """用 search_1.html 离线验证 extract_complete_params 的回归正确性。"""
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    p = os.path.join(here, "search_1.html")
    if not os.path.exists(p):
        print("缺 search_1.html，跳过离线自测")
        return
    html_bytes = open(p, "rb").read()
    out = extract_complete_params(html_bytes)
    print("离线自测结果:")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _selftest_offline()
