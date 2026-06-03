import datetime
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

# ===== 固定参数（不需要每次更新）=====
PRIZE_ID = 3542
TARGET_HOUR = 0
TARGET_MINUTE = 0
TARGET_SECOND = 0
CONCURRENT_REQUESTS = 8   # 并发线程数
PRE_FIRE_MS = 150          # 提前多少毫秒开始打（建议 100~200）

ACTID = "3483"
ENCODEID = "2l17s2m5c3b2sk4929"
ACT = "farm"
ACTIVITY_ID = "3483"
SA = "searchpromo_smartfarm_rukouka"
YYFROM = "smart_farm"
ZID = "3zNP7KfJx5JuxUn8RoO1SbLRUBqILJvHHACSDhetcL8wGCi_DN4RzEQaYrLy3Emxk1nTLSLe0J0FID5J-vs-43g"
TYPE = "award"

USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6_1 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 "
    "SP-engine/3.57.0 main/1.0 baiduboxapp/15.58.0.10 (Baidu; P2 16.6.1) NABar/1.0 themeUA=Theme/default"
)

# ===== 运行时动态填入的字段（每次抢购前重新抓包填入）=====
# 在 23:58 左右手动触发一次请求，抓取最新的 token、curTime、Cookie
RUNTIME_TOKEN = ""
RUNTIME_CUR_TIME = ""
RUNTIME_COOKIE = ""


def prompt_runtime_fields():
    """启动时交互式让用户输入最新抓包数据"""
    global RUNTIME_TOKEN, RUNTIME_CUR_TIME, RUNTIME_COOKIE

    print("=" * 60)
    print("  百度农场抢购脚本")
    print("=" * 60)
    print()
    print("请在手机/浏览器上打开百度农场页面，触发一次兑换操作，")
    print("然后从抓包工具里找到 se-act.baidu.com/act/exchange 这条请求，")
    print("把以下字段复制进来（直接回车跳过则使用上次的值）：")
    print()

    val = input("  token（32位MD5，例：d7564d018c972bcd62b98803069bcdcd）: ").strip()
    if val:
        RUNTIME_TOKEN = val

    val = input("  curTime（10位Unix时间戳，例：1779419223）: ").strip()
    if val:
        RUNTIME_CUR_TIME = val

    print()
    print("  Cookie 请整段粘贴，粘贴完后按回车，再输入 END 回车结束：")
    lines = []
    while True:
        line = input()
        if line.strip() == "END":
            break
        lines.append(line)
    val = " ".join(lines).strip()
    if val:
        RUNTIME_COOKIE = val

    print()

    # 校验
    errors = []
    if not RUNTIME_TOKEN or len(RUNTIME_TOKEN) != 32:
        errors.append("token 不合法（应为32位十六进制）")
    if not RUNTIME_CUR_TIME or not RUNTIME_CUR_TIME.isdigit():
        errors.append("curTime 不合法（应为纯数字时间戳）")
    if not RUNTIME_COOKIE:
        errors.append("Cookie 为空")

    if errors:
        print("【错误】以下字段有问题，请重新输入：")
        for e in errors:
            print(f"  - {e}")
        print()
        return False

    # 检查 curTime 是否过期（超过 10 分钟就警告）
    age = int(time.time()) - int(RUNTIME_CUR_TIME)
    if age > 600:
        print(f"【警告】curTime 已经是 {age} 秒前的数据，服务端可能会拒绝（通常允许 5 分钟内）。")
        print("  建议在抢购前 2 分钟内重新抓包。继续？(y/n): ", end="")
        if input().strip().lower() != "y":
            return False
    else:
        print(f"  curTime 新鲜度：{age} 秒前，OK。")

    print()
    return True


def make_headers() -> dict:
    return {
        "Host": "se-act.baidu.com",
        "Connection": "keep-alive",
        "X-Bd-Traceid": uuid.uuid4().hex,   # 每次请求动态生成，避免重放检测
        "Accept": "*/*",
        "Sec-Fetch-Site": "same-site",
        "X-BDBoxApp-NetEngine": "3",
        "Sec-Fetch-Mode": "cors",
        "Origin": "https://m.baidu.com",
        "User-Agent": USER_AGENT,
        "X-BD-QUIC": "1",
        "Sec-Fetch-Dest": "empty",
        "X-TurboNet-Info": "3.0.2102.376",
        "X-From-H3-TRNet": "true",
        "Referer": "https://m.baidu.com/",
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "zh-CN,zh",
        "Cookie": RUNTIME_COOKIE,
    }


def do_exchange(session: requests.Session, attempt: int) -> dict:
    # token 和 curTime 必须配对，用抓包时的原始值
    params = {
        "actid": ACTID,
        "encodeid": ENCODEID,
        "act": ACT,
        "activity_id": ACTIVITY_ID,
        "sa": SA,
        "yyfrom": YYFROM,
        "prizeId": str(PRIZE_ID),
        "type": TYPE,
        "token": RUNTIME_TOKEN,
        "curTime": RUNTIME_CUR_TIME,
        "zid": ZID,
    }
    try:
        resp = session.get(
            "https://se-act.baidu.com/act/exchange",
            params=params,
            headers=make_headers(),
            timeout=8,
        )
        data = resp.json()
        data["_attempt"] = attempt
        return data
    except Exception as e:
        return {"raw": str(e), "_attempt": attempt}


def test_now():
    """立即发一次请求，验证抓包数据是否有效"""
    print("【测试模式】立即发送一次请求，验证数据有效性...")
    session = requests.Session()
    result = do_exchange(session, 1)
    status = result.get("status", result.get("errno", "?"))
    msg = result.get("msg") or result.get("errmsg") or result.get("raw", "")
    print(f"  响应 status={status}  msg={msg}")
    print()

    if status == 0:
        print("  >>> 领取成功！（测试时就成功了，不需要等凌晨）")
    elif status == 30122:
        print("  >>> 库存不足（stock limit by total）—— 数据有效，等凌晨补货后再抢。")
    elif "token" in str(msg).lower() or status in (10001, 10002, 40001, 40003):
        print("  >>> Token 校验失败，请重新抓包获取最新 token 和 curTime。")
    elif "expire" in str(msg).lower() or "timestamp" in str(msg).lower():
        print("  >>> 时间戳过期，请在抢购前 2 分钟内重新抓包。")
    elif status == 30001:
        print("  >>> 已经领取过了。")
    else:
        print(f"  >>> 未知响应，完整内容：{json.dumps(result, ensure_ascii=False)}")

    return status


def wait_until_target():
    now = datetime.datetime.now()
    target = now.replace(hour=TARGET_HOUR, minute=TARGET_MINUTE, second=TARGET_SECOND, microsecond=0)
    if target <= now:
        target += datetime.timedelta(days=1)

    wait_secs = (target - now).total_seconds()
    print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')}] 等待到 {target.strftime('%Y-%m-%d %H:%M:%S')}，还需 {wait_secs:.1f} 秒")
    print("（提示：在 23:58 左右重新抓包更新 token，然后重启脚本）")
    print()

    # 粗等到提前 PRE_FIRE_MS 毫秒前
    fire_time = target - datetime.timedelta(milliseconds=PRE_FIRE_MS)
    while datetime.datetime.now() < fire_time:
        remaining = (fire_time - datetime.datetime.now()).total_seconds()
        if remaining > 60:
            time.sleep(10)
        elif remaining > 5:
            time.sleep(1)
        else:
            time.sleep(0.01)

    print(f"[{datetime.datetime.now().strftime('%H:%M:%S.%f')}] 进入抢购窗口，开始并发！")


def snipe():
    """并发抢购主逻辑"""
    sessions = [requests.Session() for _ in range(CONCURRENT_REQUESTS)]
    success = False

    with ThreadPoolExecutor(max_workers=CONCURRENT_REQUESTS) as executor:
        futures = {
            executor.submit(do_exchange, sessions[i], i + 1): i
            for i in range(CONCURRENT_REQUESTS)
        }
        for future in as_completed(futures):
            result = future.result()
            attempt = result.get("_attempt", "?")
            status = result.get("status", result.get("errno", "?"))
            msg = result.get("msg") or result.get("errmsg") or result.get("raw", "")
            ts = datetime.datetime.now().strftime("%H:%M:%S.%f")
            print(f"  [{ts}] 线程{attempt} status={status} msg={msg}")

            if status == 0:
                print(f"\n>>> 线程{attempt} 领取成功！")
                print(json.dumps(result, ensure_ascii=False, indent=2))
                success = True

    if not success:
        print("\n>>> 第一轮并发未成功，继续单线程重试...")
        session = requests.Session()
        for i in range(1, 11):
            result = do_exchange(session, i)
            status = result.get("status", result.get("errno", "?"))
            msg = result.get("msg") or result.get("errmsg") or result.get("raw", "")
            ts = datetime.datetime.now().strftime("%H:%M:%S.%f")
            print(f"  [{ts}] 重试{i} status={status} msg={msg}")
            if status == 0:
                print(f"\n>>> 重试{i} 领取成功！")
                print(json.dumps(result, ensure_ascii=False, indent=2))
                success = True
                break
            if status not in (30122,):
                print("  遇到非库存错误，停止重试。")
                break
            time.sleep(0.3)

    if not success:
        print("\n>>> 未能抢到，本次结束。")


def main():
    # 1. 让用户输入最新抓包数据
    while not prompt_runtime_fields():
        pass

    # 2. 询问是否先测试
    print("是否立即发一次测试请求验证数据？(y/n，推荐 y): ", end="")
    if input().strip().lower() != "n":
        status = test_now()
        # token 错误就不继续
        if status in (10001, 10002, 40001, 40003):
            print("Token 有问题，请重新抓包后再运行脚本。")
            return

    # 3. 询问是否进入定时抢购
    print(f"是否等待到凌晨 {TARGET_HOUR:02d}:{TARGET_MINUTE:02d}:{TARGET_SECOND:02d} 自动抢购？(y/n): ", end="")
    if input().strip().lower() != "y":
        print("已退出，不进行定时抢购。")
        return

    # 4. 等待并抢购
    wait_until_target()
    snipe()


if __name__ == "__main__":
    main()
