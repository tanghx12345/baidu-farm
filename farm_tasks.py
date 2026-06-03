"""
百度农场任务自动化脚本
功能：
  1. 领取挂机水滴
  2. 阅读任务（热门小说/今日资讯/热门景点攻略）- 模拟阅读5秒
  3. 趣味答题（10道题，correctNum=10）
  4. 偷水滴（按水滴量排序，偷最多的，每天最多10次）
  5. 其他可完成的任务（selftask搜索类）

使用方法：
  python farm_tasks.py
  程序启动后提示输入 Cookie 和 encodeid（从抓包获取）

多账号模式（推荐）：
  在脚本同级建 accounts/ 文件夹，每个账号一个子目录，例如：
    accounts/A/account.json        {"cookie": "...", "encodeid": "...", "zid": "(可选)"}
    accounts/A/了解热门小说complete包.har
    accounts/A/了解今日资讯complete包.har
    accounts/A/搜热门景点攻略complete包.har
    accounts/A/搜热门知识complete包.har
    accounts/B/...
  然后运行：
    python farm_tasks.py --multi          批量跑所有账号
    python farm_tasks.py --account accounts/A   只跑某一个

  说明：连环任务的 sign / userInfo 与账号绑定，换账号必须重抓 HAR；
  此模式下脚本会优先从账号目录里读 HAR，缺失时才回退到根目录。
"""

import argparse
import json
import os
import random
import re
import time
import urllib.parse
import uuid
import datetime

import requests

import farm_chain

# ===== 固定参数 =====
ACTID = "3483"
ACT = "farm"
ACTIVITY_ID = "3483"
# ZID 已废弃：每个账号必须在 account.json 里配置独立的 zid（从真机抓包获取）
# 共用 ZID 会导致百度风控识别为批量脚本操作，所有账号一起被封
ZID = None  # 不再提供默认值，强制每个账号配置独立 ZID
LOC = "A%2BZRE%2BpmIUIQ80l4C4XtP9oGVUh2WaAc%2Fpi4wwXJd4mbvIA0TKGRds8px1KYYCS56nOdzZfGFnVycJ7awZujIQ%3D%3D"

USER_AGENT_WEB = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6_1 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 "
    "SP-engine/3.57.0 main/1.0 baiduboxapp/15.58.0.10 (Baidu; P2 16.6.1) NABar/1.0 themeUA=Theme/default"
)
USER_AGENT_TALOS = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6_1 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 "
    "SP-engine/3.57.0 baiduboxapp/15.58.0.10 (Baidu; P2 16.6.1) Talos/1.8.14"
)

# ===== 运行时填入 =====
RUNTIME_COOKIE = ""
RUNTIME_ENCODEID = ""
RUNTIME_LABEL = ""
RUNTIME_USER_AGENT_WEB = None  # 账号自定义 UA（Web），None = 用默认 USER_AGENT_WEB
RUNTIME_USER_AGENT_TALOS = None  # 账号自定义 UA（Talos），None = 用默认 USER_AGENT_TALOS
RUNTIME_COOKIE = ""
RUNTIME_ENCODEID = ""
RUNTIME_SA = "searchpromo_smartfarm_rukouka"
RUNTIME_ZID = None  # 必须从 account.json 读取，不再有默认值
RUNTIME_HAR_DIR = ""  # 优先从此目录找 HAR；为空时使用脚本所在目录
RUNTIME_LABEL = ""    # 当前账号标签（用于日志）

# ===== 状态缓存（从各种接口响应里抓取，用于持续显示进度）=====
STATUS = {
    "point": None,          # 水滴余额
    "money": None,          # 金币余额（浇水接口返回）
    "level": None,          # 果树等级
    "progress": None,       # 果树进度
    "threshold": None,      # 果树升级阈值
    "exchange_cost": None,  # 浇一次水消耗
    "earned_today": 0,      # 本次运行累计获得水滴
    "watered_count": 0,     # 本次运行累计浇水次数
}


def reset_status():
    """每个账号开跑前重置状态。"""
    global STATUS
    STATUS = {
        "point": None,
        "money": None,
        "level": None,
        "progress": None,
        "threshold": None,
        "exchange_cost": None,
        "earned_today": 0,
        "watered_count": 0,
    }


def update_status_from_response(data):
    """从浇水 / 答题 / 连环 complete 响应里抓取最新状态。"""
    if not isinstance(data, dict):
        return
    d = data.get("data", data) or {}
    # 浇水接口：data.point + data.money + data.ext.levelData
    point = d.get("point")
    if isinstance(point, (int, str)) and str(point).isdigit():
        STATUS["point"] = int(point)
    money = d.get("money")
    if isinstance(money, (int, str)) and str(money).isdigit():
        STATUS["money"] = int(money)
    ext = d.get("ext", {}) or {}
    ld = ext.get("levelData", {}) or {}
    if "curLevel" in ld:
        STATUS["level"] = ld["curLevel"]
    if "curProgress" in ld:
        STATUS["progress"] = ld["curProgress"]
    # threshold 和 exchangeCost 在嵌套的 levelData.levelData 里
    nested_ld = ld.get("levelData", {}) or {}
    if "threshold" in nested_ld:
        STATUS["threshold"] = nested_ld["threshold"]
    if "exchangeCost" in nested_ld:
        STATUS["exchange_cost"] = nested_ld["exchangeCost"]
    # 任务奖励：data.dispdetail.prizedata.prizeConf.value
    disp = d.get("dispdetail", {}) or {}
    prize = disp.get("prizedata", {}).get("prizeConf", {}) or {}
    val = prize.get("value")
    if isinstance(val, int):
        STATUS["earned_today"] += val


def status_line(label=""):
    """生成一行状态摘要，给每个操作末尾打印。"""
    point = STATUS["point"]
    money = STATUS["money"]
    level = STATUS["level"]
    progress = STATUS["progress"]
    threshold = STATUS["threshold"]
    cost = STATUS["exchange_cost"]
    earned = STATUS["earned_today"]
    watered = STATUS["watered_count"]

    parts = []
    if point is not None:
        parts.append(f"水滴={point}")
    else:
        parts.append("水滴=?")
    if money is not None:
        parts.append(f"金币={money}")
    if level is not None:
        # 百度的 curLevel 从 0 开始，显示时 +1
        display_level = level + 1
        if progress is not None and threshold is not None:
            parts.append(f"果树=Lv{display_level}({progress}/{threshold})")
        else:
            parts.append(f"果树=Lv{display_level}")
    if cost is not None:
        parts.append(f"消耗={cost}/次")
    parts.append(f"本次获得={earned}水滴")
    if watered > 0:
        parts.append(f"已浇={watered}次")
    pfx = f"[{label}] " if label else ""
    return f"[{ts()}] >> {pfx}" + " | ".join(parts)


# ===== 任务定义 =====
# 连环搜索任务：每天通过 register -> 拉搜索页 -> 解析 sign -> complete 的方式自动跑。
# 不再依赖 HAR 文件（旧的 complete_har 字段保留作为离线降级）。
CHAIN_TASKS = [
    {
        "taskId": "3531",
        "name": "热门小说阅读",
        "total": 15,
        "register_type": "search",
        "complete_har": "了解热门小说complete包.har",
    },
    {
        "taskId": "4140",
        "name": "今日资讯阅读",
        "total": 10,
        "register_type": "search",
        "complete_har": "了解今日资讯complete包.har",
    },
    {
        "taskId": "4122",
        "name": "热门景点攻略阅读",
        "total": 20,
        "register_type": "search",
        "complete_har": "搜热门景点攻略complete包.har",
    },
    {
        "taskId": "3677",
        "name": "热门知识阅读",
        "total": 30,
        "register_type": "search",
        "complete_har": "搜热门知识complete包.har",
    },
    # 以下两个原属 READ_TASKS（每天 1 次），现统一走在线连环机制；
    # 服务端若返回多轮 url 会自动跑满，否则一轮就退出。
    {
        "taskId": "3553",
        "name": "搜索任务",
        "total": 5,
        "register_type": "search",
    },
    {
        "taskId": "3837",
        "name": "大水滴搜索任务",
        "total": 5,
        "register_type": "search",
    },
]

# playtype=question 答题任务
# total 是每天可做的总次数（3532 有30次，其余1次）
QUIZ_TASKS = [
    {"taskId": "3532", "type": "question", "name": "趣味答题（主）", "correctNum": 10, "total": 30},
    {"taskId": "3935", "type": "question", "name": "大水滴答题", "correctNum": 10, "total": 1},
    {"taskId": "5893", "type": "question", "name": "农场子答题", "correctNum": 10, "total": 3},
]

STEAL_MAX = 10  # 每天最多偷10次


def ts():
    return datetime.datetime.now().strftime("%H:%M:%S")


def make_headers(use_talos=False):
    # 优先用账号自定义 UA，没有则用默认
    if use_talos:
        ua = RUNTIME_USER_AGENT_TALOS or USER_AGENT_TALOS
    else:
        ua = RUNTIME_USER_AGENT_WEB or USER_AGENT_WEB
    return {
        "Host": "se-act.baidu.com",
        "Connection": "keep-alive",
        "X-Bd-Traceid": uuid.uuid4().hex,
        "dispatch_header": "bdp_dispatch_header",
        "d25-status": "2",
        "Accept": "*/*",
        "statusbar-height": "47",
        "Sec-Fetch-Site": "same-site",
        "X-BDBoxApp-NetEngine": "3",
        "Sec-Fetch-Mode": "cors",
        "Origin": "https://m.baidu.com",
        "User-Agent": ua,
        "X-BD-QUIC": "1",
        "topbar-height": "91",
        "Sec-Fetch-Dest": "empty",
        "X-TurboNet-Info": "3.0.2102.376",
        "X-From-H3-TRNet": "true",
        "Referer": "https://m.baidu.com/",
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "zh-CN,zh",
        "Cookie": RUNTIME_COOKIE,
    }


def base_params(sa=None):
    if not RUNTIME_ZID:
        raise ValueError(
            "ZID 未配置！请在 account.json 里添加 zid 字段（从真机抓包获取）。\n"
            "共用 ZID 会导致所有账号被百度识别为批量脚本操作。"
        )
    return {
        "actid": ACTID,
        "encodeid": RUNTIME_ENCODEID,
        "act": ACT,
        "activity_id": ACTIVITY_ID,
        "sa": sa or RUNTIME_SA,
        "yyfrom": "smart_farm",
        "zid": RUNTIME_ZID,
    }


def get(session, url, params=None, use_talos=False):
    try:
        r = session.get(url, params=params, headers=make_headers(use_talos), timeout=15)
        return r.json()
    except Exception as e:
        return {"status": -1, "raw": str(e)}


# ===== 1. 获取农场主页数据 =====
def get_main_data(session):
    p = base_params()
    p["loc"] = LOC
    data = get(session, "https://se-act.baidu.com/farm/maincardapi", p)
    if data.get("status") == 0:
        print(f"[{ts()}] 主页数据获取成功")
        d = data.get("data", {}) or {}
        act_data = d.get("actData", {}) or {}
        task_list = act_data.get("task", {}).get("module_data", {}).get("taskList", [])
        print(f"[{ts()}] taskList 数量: {len(task_list)}")
        # 把 data 顶层的 encodeid 注入到返回值，方便上层 refresh_encodeid_from_main 提取
        # 实测 encodeid 字段位于 data.encodeid（与 actData 同级），不在 actData 内部
        if "encodeid" in d and "encodeid" not in act_data:
            act_data["encodeid"] = d["encodeid"]
        return act_data
    else:
        print(f"[{ts()}] 主页数据获取失败: {data.get('msg') or data.get('raw')}")
        print(f"[{ts()}] 完整响应: {json.dumps(data, ensure_ascii=False)[:500]}")
        return {}


def refresh_encodeid_from_main(main_data):
    """从 maincardapi 响应里提取最新 encodeid，覆盖 RUNTIME_ENCODEID。
    百度农场的 encodeid 每天会失效，但 maincardapi 本身对旧 encodeid 容忍，
    每次响应都会下发新的有效 encodeid，所以进入农场后用这个值替换。
    实测 encodeid 字段位于响应的 data.encodeid（get_main_data 已把它注入到返回的 actData 里）。"""
    global RUNTIME_ENCODEID
    if not isinstance(main_data, dict):
        return False
    new_eid = main_data.get("encodeid", "")
    if isinstance(new_eid, str) and len(new_eid) >= 10 and new_eid != RUNTIME_ENCODEID:
        old = RUNTIME_ENCODEID
        RUNTIME_ENCODEID = new_eid
        print(f"[{ts()}] encodeid 已自动刷新: {old[:6]}... -> {new_eid[:6]}...")
        return True
    return False


# ===== 2. 领取挂机水滴 =====
def collect_idle(session):
    p = base_params("searchpromo_smartfarm_cash_dati")
    data = get(session, "https://se-act.baidu.com/act/idle/receive", p)
    if data.get("status") == 0:
        update_status_from_response(data)
        idle = data.get("data", {}).get("idleStatus", {})
        asset = data.get("data", {}).get("userAsset", {})
        # 服务端有时不返回 userAsset / point，那就只显示状态
        point = asset.get("point") if asset else None
        if point is not None:
            print(f"[{ts()}] 挂机水滴领取成功 | 当前水滴: {point} | 挂机状态: {idle}")
        else:
            # 没数据时不要显示「?」迷惑用户，明确说明没新水滴
            print(f"[{ts()}] 挂机水滴领取成功（暂无新增挂机水滴 / 已领取过）")
        print(status_line(RUNTIME_LABEL))
    else:
        msg = data.get("msg") or data.get("errmsg") or data.get("raw", "")
        print(f"[{ts()}] 挂机水滴领取失败: {msg}")


# ===== 2.1 每日签到 =====
def do_signin(session):
    """调用 /act/signin/receive 每日签到。"""
    p = base_params()
    data = get(session, "https://se-act.baidu.com/act/signin/receive", p)
    if data.get("status") == 0:
        update_status_from_response(data)
        d = data.get("data", {})
        # 响应里通常带本次签到奖励、连续签到天数等
        prize = (
            d.get("prize", {})
            or d.get("prizeConf", {})
            or d.get("dispdetail", {}).get("prizedata", {}).get("prizeConf", {})
        )
        reward = prize.get("value", "?") if isinstance(prize, dict) else "?"
        print(f"[{ts()}] 签到成功 | 奖励: {reward} 水滴")
        print(status_line(RUNTIME_LABEL))
        return True
    else:
        msg = data.get("msg") or data.get("errmsg") or data.get("raw", "")
        # 「今日已签到」一般 status 不为 0，但属于正常情况
        if "signed" in str(msg).lower() or "已签" in str(msg) or "签过" in str(msg):
            print(f"[{ts()}] 今日已签到")
        else:
            print(f"[{ts()}] 签到失败: {msg}")
        print(status_line(RUNTIME_LABEL))
        return False


def collect_steal_reward(session):
    """领取偷水滴的累积奖励。
    机制：调用 /farm/steal/receive 后，偷到的水滴只是「待领取」状态，
    手动打开页面时浏览器会自动 GET /act/back/asset?source=steal 把累积的偷水滴
    入账（弹动画的那个接口）。脚本偷完水如果不调它，余额就不会更新。
    响应：data.prize.amount_point 是本次入账的偷水合计（多次偷的累加）。
    """
    p = base_params()
    p["source"] = "steal"
    p["tp"] = str(int(time.time()))
    data = get(session, "https://se-act.baidu.com/act/back/asset", p)
    if data.get("status") == 0:
        d = data.get("data", {}) or {}
        prize = d.get("prize", {}) or {}
        amount = prize.get("amount_point", 0) or 0
        try:
            amount = int(amount)
        except (TypeError, ValueError):
            amount = 0
        if amount > 0:
            STATUS["earned_today"] += amount
            print(f"[{ts()}] 偷水滴入账成功 | 本次入账: {amount} 水滴")
        else:
            print(f"[{ts()}] 当前无待领取的偷水滴")
        print(status_line(RUNTIME_LABEL))
        return amount
    msg = data.get("msg") or data.get("errmsg") or data.get("raw", "")
    print(f"[{ts()}] 偷水滴入账失败: {msg}")
    return 0


def _try_claim_condition_task(session, ct_entry):
    """传入一个 conditionTask 元素，按任务类型分别处理：
    - **stage 任务（如 3522）**：扫 stageStatus 找未领且达标的档位，逐个领（每天 0 点重置）
    - **condition 任务（如 3520，"明日待领"大奖）**：跨天累积，无论 stageStatus 长啥样都尝试 tasknode=0
      （领前 status=3 stageStatus=[1,1,1,1,0] 状态下盲调 tasknode=0 即可领走整批奖励）
    返回领到的水滴数总和。"""
    if not isinstance(ct_entry, dict):
        return 0
    task_id = ct_entry.get("taskID")
    task_type = ct_entry.get("taskType", "")
    sd_list = ct_entry.get("stageData", []) or []
    if not sd_list:
        return 0
    sd = sd_list[0]
    cnt_list = sd.get("cntList") or []
    stage_status = sd.get("stageStatus") or []
    current_cnt = int(sd.get("currentCnt", 0) or 0)
    total = 0

    def _do_claim(tasknode_idx, label_extra=""):
        params = {
            "act": ACT,
            "activity": f"farm|{ACTIVITY_ID}",
            "actid": ACTID,
            "encodeid": RUNTIME_ENCODEID,
            "activity_id": ACTIVITY_ID,
            "sa": RUNTIME_SA,
            "yyfrom": "smart_farm",
            "taskid": str(task_id),
            "customType": task_type,
            "tasknode": str(tasknode_idx),
            "zid": RUNTIME_ZID,
        }
        resp = get(session, "https://se-act.baidu.com/task/complete", params, use_talos=True)
        if resp.get("status") == 0:
            update_status_from_response(resp)
            pc = (resp.get("data", {})
                  .get("dispdetail", {})
                  .get("prizedata", {})
                  .get("prizeConf", {}) or {})
            got = int(pc.get("value", 0) or 0)
            STATUS["earned_today"] += got
            print(f"[{ts()}]   阶段奖励领取成功 taskid={task_id} type={task_type} "
                  f"tasknode={tasknode_idx}{label_extra} | 获得: {got} 水滴")
            return got
        else:
            msg = resp.get("msg") or resp.get("errmsg") or resp.get("raw", "")
            print(f"[{ts()}]   阶段奖励领取失败 taskid={task_id} tasknode={tasknode_idx}: {msg}")
            return 0

    if task_type == "condition":
        # 3520 condition 任务：盲调 tasknode=0（"明日待领"机制 = 凌晨过 0 点服务端开领奖）
        # 领前可能 status=3 stageStatus=[1,...,1,0] 或 [1,1,1,0,0] 等不同状态，但服务端只看是否真正可领
        got = _do_claim(0, " (condition 凌晨结算)")
        total += got
        time.sleep(0.6)
        return total

    # stage 任务（3522 那种）：按 stageStatus[i]==0 && currentCnt>=cntList[i] 逐档领
    for i in range(len(cnt_list)):
        if i >= len(stage_status):
            continue
        if int(stage_status[i] or 0) != 0:
            continue
        need = int(cnt_list[i] or 0)
        if current_cnt < need:
            continue
        total += _do_claim(i, f" (need={need})")
        time.sleep(0.6)
    return total


def collect_water_checkin_reward(session, main_data=None):
    """领取浇水累计阶段奖励（conditionTask 模块）。
    抓包来源：领取昨日浇水打卡奖励.har；多账号实测后修正机制。
    机制：
    - 主页 actData.conditionTask.module_data 含两个任务（账号 D 实测）：
      - taskID=3522 type=stage cntList=[5,9,15] → 30/50/80 水滴
      - taskID=3520 type=condition cntList=[5,15,45,80,150] → 100/756/1509/2259/3757 水滴
    - 字段含义：
      - currentCnt = 当前周期内已浇水次数（领完会重置：3520 领满 3 档后 currentCnt=45 又重置）
      - stageStatus[i] = 该档是否已领（0=未领，1=已领）
      - cntList[i] = 该档需要的浇水次数
      - taskStatus 不可靠（实测 D 账号 status=2 时仍能领），不依赖
    - 可领条件：stageStatus[i]==0 且 currentCnt >= cntList[i]
    - 领奖：GET /task/complete?taskid=<X>&customType=<stage|condition>&tasknode=<i>&activity=farm|3483
    """
    if main_data is None:
        main_data = get_main_data(session)
    cond_tasks = main_data.get("conditionTask", {}).get("module_data", []) or []
    if not cond_tasks:
        print(f"[{ts()}] 未找到 conditionTask 模块（账号可能没此活动）")
        return 0

    total = 0
    for ct in cond_tasks:
        sd = (ct.get("stageData") or [{}])[0]
        print(f"[{ts()}]   阶段任务 taskID={ct.get('taskID')} type={ct.get('taskType')} "
              f"status={ct.get('taskStatus')} currentCnt={sd.get('currentCnt')} "
              f"cntList={sd.get('cntList')} stageStatus={sd.get('stageStatus')}")
        total += _try_claim_condition_task(session, ct)
        time.sleep(0.5)

    if total > 0:
        print(f"[{ts()}] 浇水阶段奖励合计: {total} 水滴")
        print(status_line(RUNTIME_LABEL))
    else:
        print(f"[{ts()}] 当前无可领取的浇水阶段奖励")
    return total


# ===== 2.1.1 庄园三连任务（farm_sub）=====
# 抓包来源：种植_领种子.har
# 任务结构（taskId 取自 maincardapi 响应 task.module_data.taskList，position=["farm_sub"]）：
#   5890 meal     吃饭，3 个时段做 → 30 水滴
#   5891 harvest  浇水 3 次       → 100 水滴 + 1 个种子（送 farm_produce 5884）
#   5892 harvest  收获 3 次       → 100 水滴 + 1 个种子
#   5893 question 答题 3 轮       → 80 水滴
# 任务 status：1=可做，2=待领（已完成未领奖），3=已领
# 领奖：GET /act/back/asset?taskId=<X>&source=farm_sub_task
# 种植：GET /farm/produce/plant?plantData={"<land_id>":"<prize_id>",...}
#
# 种子等级表：value 是兑换价值（水滴数），越大越高级。
# 来源：种植_领种子.har 里 m.baidu.com/s?yyfrom=farm_sub 响应的 seed.module_data.seedList。
# 服务端权威值还是来自搜索页，这里只是一份本地兜底，新种子可能没覆盖到。
SEED_VALUE = {
    "5876": 36,    "5877": 70,    "5878": 88,    "5879": 240,
    "5880": 300,   "5881": 600,   "5882": 900,   "5883": 1440,
    "5884": 2100,  "5885": 2880,
}


def do_meal_checkin(session, main_data=None):
    """5890 meal「按时打卡」任务。机制：
    - 任务有 3 个时段（10-12 / 18-20 / 23-24），每段需在窗口内点一次"打卡"按钮，每次送 3 个种子（farm_produce）。
    - 打卡接口：GET /act/task/register?taskId=5890&type=meal&from=taskList&yyfrom=farm_sub&callback=jsonp_<ts>_<rnd>
      响应是 jsonp 包装：jsonp_xxx({...})，里面是 {status, data:{reward:{sub_asset_type,type,value}}}
    - 是否可打卡看 task 5890 的 ext.curSlotFinished（=0 可打）和 curSTime/curETime（当前窗口起止）。
    返回 (打卡成功数, 跳过原因 list)。
    """
    if main_data is None:
        main_data = get_main_data(session)
    tl = main_data.get("task", {}).get("module_data", {}).get("taskList", []) or []
    meal_task = None
    for t in tl:
        ts_d = t.get("taskshow", {}) or {}
        if ts_d.get("taskid") == 5890:
            meal_task = ts_d
            break
    if not meal_task:
        return 0, ["未找到 5890 meal 任务"]

    ext = meal_task.get("ext", {}) or {}
    sched_list = ext.get("allScheduledList", []) or []
    cur_finished = int(ext.get("curSlotFinished", 0) or 0)
    cur_s = int(ext.get("curSTime", 0) or 0)
    cur_e = int(ext.get("curETime", 0) or 0)
    now = int(time.time())

    def _fmt(unix_ts):
        return datetime.datetime.fromtimestamp(int(unix_ts)).strftime("%H:%M:%S") if unix_ts else "?"

    print(f"[{ts()}]   meal 任务进度: 当前时段[{_fmt(cur_s)}~{_fmt(cur_e)}] curSlotFinished={cur_finished}")
    for slot in sched_list:
        s, e, fin = int(slot.get("sTime", 0)), int(slot.get("eTime", 0)), int(slot.get("isFinish", 0))
        in_now = (s <= now <= e)
        print(f"[{ts()}]     时段 {_fmt(s)}~{_fmt(e)} isFinish={fin} {'<- 当前' if in_now else ''}")

    # 是否在当前时段内、且未打卡
    if not (cur_s and cur_e and cur_s <= now <= cur_e):
        # 找下一个未来时段
        future = [s for s in sched_list if int(s.get("sTime", 0)) > now and int(s.get("isFinish", 0)) == 0]
        if future:
            ns = int(future[0].get("sTime", 0))
            print(f"[{ts()}]   当前不在 meal 打卡时段，下次时段开始于 {_fmt(ns)} (unix={ns})")
        else:
            print(f"[{ts()}]   meal 任务今日时段已过 / 全部打满")
        return 0, ["未在打卡时段"]

    if cur_finished:
        print(f"[{ts()}]   当前时段已打卡，等下一时段")
        return 0, ["当前时段已打卡"]

    # 调 register 打卡
    callback = f"jsonp_{int(time.time()*1000)}_{random.randint(1000, 9999)}"
    p = base_params()
    p["yyfrom"] = "farm_sub"
    p["type"] = "meal"
    p["taskId"] = "5890"
    p["from"] = "taskList"
    p["callback"] = callback

    # 这次响应是 jsonp 文本（不是 json），不能用通用 get 函数
    try:
        r = session.get(
            "https://se-act.baidu.com/act/task/register",
            params=p,
            headers=make_headers(False),
            timeout=15,
        )
        text = r.text or ""
    except Exception as ex:
        print(f"[{ts()}]   meal 打卡请求失败: {ex}")
        return 0, [f"网络错误: {ex}"]

    # 剥 jsonp 包装：xxx(<json>)
    m = re.search(r'\((.*)\)\s*;?\s*$', text, re.DOTALL)
    payload_text = m.group(1) if m else text
    try:
        data = json.loads(payload_text)
    except Exception:
        print(f"[{ts()}]   meal 响应解析失败: {text[:200]}")
        return 0, ["响应解析失败"]

    if data.get("status") == 0:
        reward = data.get("data", {}).get("reward", {}) or {}
        sub_type = reward.get("sub_asset_type", "?")
        value = reward.get("value", "?")
        print(f"[{ts()}]   meal 打卡成功 | 奖励: {value} 个 {sub_type}")
        return 1, []
    else:
        msg = data.get("msg") or data.get("errmsg") or "未知"
        print(f"[{ts()}]   meal 打卡失败: {msg}")
        return 0, [str(msg)]


def do_question_task_5893(session, rounds_left=3):
    """庄园页面的「趣味答题得种子」任务（taskId=5893）。
    抓包来源：种植页面，趣味答题得种子任务.har
    链路（每轮）：
    1. GET /act/task/register?act=farm&taskId=5893&type=question
       响应里 data.completeApi 已经带好 sign / tasknode（无需访问搜索页解 HTML）
    2. GET /task/complete?act=farm&activity=farm|3483&taskid=5893&tasknode=<N>&sign=<X>&correctNum=9
       响应里 asset_type=seedChance value=5 表示获得 5 次种子机会（抽奖券）
       finishall=true 说明 3 轮全部完成
    3. （所有轮次结束后）GET /act/back/asset?taskId=5893&source=farm_sub_task&yyfrom=farm_sub
       兑换 seedChance 为实际种子（prizeId=5884 等）
    rounds_left = 剩余轮次（main_data 里 5893 的 total - finishedNum）。
    返回 (做了几轮, 抽奖券数总和)。"""
    if rounds_left <= 0:
        return 0, 0
    # 先把上一轮可能未领的奖励兑换掉，否则 register 会报 "has unreceived reward"
    claim_farm_sub_task(session, "5893")
    time.sleep(0.8)
    done = 0
    total_chance = 0
    for r in range(rounds_left):
        # 1. register
        params = {
            "act": ACT,
            "taskId": "5893",
            "type": "question",
            "encodeid": RUNTIME_ENCODEID,
            "zid": RUNTIME_ZID,
        }
        reg = get(session, "https://se-act.baidu.com/act/task/register", params, use_talos=True)
        if reg.get("status") != 0:
            msg = reg.get("msg") or reg.get("errmsg") or reg.get("raw", "")
            print(f"[{ts()}]   5893 register 失败（第{r+1}轮）: {msg}")
            break
        complete_api = reg.get("data", {}).get("completeApi", "")
        sign = ""
        tasknode = "0"
        if "sign=" in complete_api:
            sign = complete_api.split("sign=")[1].split("&")[0]
        if "tasknode=" in complete_api:
            tasknode = complete_api.split("tasknode=")[1].split("&")[0]
        if not sign:
            print(f"[{ts()}]   5893 register 响应缺 sign（第{r+1}轮）")
            break

        # 模拟答题用时（避免风控）
        time.sleep(2)

        # 2. complete
        cparams = {
            "act": ACT,
            "activity": f"farm|{ACTIVITY_ID}",
            "sign": sign,
            "taskid": "5893",
            "tasknode": tasknode,
            "trace_id": "",
            "correctNum": "9",
        }
        cresp = get(session, "https://se-act.baidu.com/task/complete", cparams, use_talos=True)
        if cresp.get("status") == 0:
            update_status_from_response(cresp)
            pc = (cresp.get("data", {})
                  .get("dispdetail", {})
                  .get("prizedata", {})
                  .get("prizeConf", {}) or {})
            chance_value = int(pc.get("value", 0) or 0)
            total_chance += chance_value
            done += 1
            finishall = cresp.get("data", {}).get("finishall", False)
            print(f"[{ts()}]   5893 第{r+1}轮 完成 | tasknode={tasknode} | 抽奖券+{chance_value} | finishall={finishall}")
            # 每轮 complete 后立即兑换抽奖券为种子，否则下轮 register 会报 has unreceived reward
            time.sleep(0.8)
            claim_farm_sub_task(session, "5893")
            time.sleep(0.5)
            if finishall:
                break
        else:
            msg = cresp.get("msg") or cresp.get("errmsg") or cresp.get("raw", "")
            print(f"[{ts()}]   5893 complete 失败（第{r+1}轮）: {msg}")
            break
        time.sleep(1)

    # 每轮已经领过了，不再单独调
    return done, total_chance


def claim_farm_sub_task(session, task_id):
    """领取 farm_sub 任务奖励（status=2 状态时调用）。
    返回 (ok, prize_dict)。prize_dict 里 amountVirtualPrize 是种子数，
    ext.virtualPrizeList 是 [{prizeId, prizeSubType}]。"""
    p = base_params()
    p["yyfrom"] = "farm_sub"
    p["taskId"] = str(task_id)
    p["source"] = "farm_sub_task"
    data = get(session, "https://se-act.baidu.com/act/back/asset", p)
    if data.get("status") == 0:
        prize = data.get("data", {}).get("prize", {}) or {}
        ptype = prize.get("type", "")
        amt_point = int(prize.get("amount_point", 0) or 0)
        amt_vp = int(prize.get("amountVirtualPrize", 0) or 0)
        vp_list = (prize.get("ext", {}) or {}).get("virtualPrizeList", []) or []
        if amt_point:
            STATUS["earned_today"] += amt_point
        msg = f"task={task_id} type={ptype}"
        if amt_point:
            msg += f" 水滴+{amt_point}"
        if amt_vp:
            seeds = ",".join(str(v.get("prizeId", "?")) for v in vp_list)
            msg += f" 种子+{amt_vp}(prizeId={seeds})"
        print(f"[{ts()}]   farm_sub 任务领奖成功 | {msg}")
        return True, prize
    else:
        msg = data.get("msg") or data.get("errmsg") or data.get("raw", "")
        # 已领 / 任务未完成 / 无可领 等情况都算"无新奖励"
        print(f"[{ts()}]   farm_sub 任务 {task_id} 不可领: {msg}")
        return False, {}


def do_plant(session, plant_data):
    """调 /farm/produce/plant 在指定土地上种植种子。
    plant_data: {"<land_id>": "<prize_id>", ...}（如 {"2": "5884", "3": "5884"}）。
    传空 dict 也能调，相当于刷新当前 lands+userBag 状态。
    返回响应里的 data dict（包含 lands、userBag、currentSelected）。"""
    p = base_params()
    p["yyfrom"] = "farm_sub"
    p["plantData"] = json.dumps(plant_data, ensure_ascii=False, separators=(",", ":"))
    data = get(session, "https://se-act.baidu.com/farm/produce/plant", p)
    if data.get("status") == 0:
        d = data.get("data", {}) or {}
        return d
    else:
        msg = data.get("msg") or data.get("errmsg") or data.get("raw", "")
        print(f"[{ts()}]   种植失败 plantData={plant_data}: {msg}")
        return {}


def fetch_farm_sub_state(session):
    """从搜索页 m.baidu.com/s?yyfrom=farm_sub 拉 lands + userBag + seedList。
    do_plant({}) 实测不返回 lands，必须靠搜索页拉。
    返回 dict: {lands, userBag, seedList, currentSelected, mainShowCondition}。
    lands/userBag 字段值都是字符串（搜索页风格），上层用 int(x) 转。"""
    url = (
        "https://m.baidu.com/s?yyfrom=farm_sub&word=%E5%86%9C%E5%9C%BA%E5%BA%84%E5%9B%AD"
        "&sa=searchpromo_smartfarm_garden1&ref_sa=searchpromo_smartfarm_rukouka"
        "&branchname=baiduboxapp&mpv=1"
    )
    try:
        r = session.get(url, headers=make_headers(False), timeout=20)
        data = r.json()
    except Exception as ex:
        print(f"[{ts()}]   farm_sub 搜索页拉取失败: {ex}")
        return {}

    # 搜索页响应是 aladdin 嵌套结构，宽度优先找 act_data 容器
    def walk(o):
        if isinstance(o, dict):
            if "lands" in o or "userBag" in o or "seedList" in o:
                yield o
            for v in o.values():
                yield from walk(v)
        elif isinstance(o, list):
            for v in o:
                yield from walk(v)

    state = {"lands": [], "userBag": [], "seedList": [], "currentSelected": ""}
    for container in walk(data):
        if "lands" in container and not state["lands"]:
            state["lands"] = container.get("lands") or []
            state["mainShowCondition"] = container.get("mainShowCondition")
        if "userBag" in container and not state["userBag"]:
            state["userBag"] = container.get("userBag") or []
        if "seedList" in container and not state["seedList"]:
            state["seedList"] = container.get("seedList") or []
        if "currentSelected" in container and not state["currentSelected"]:
            state["currentSelected"] = str(container.get("currentSelected") or "")
    return state


def _land_state_summary(lands):
    """土地状态分类。
    status: 0=未解锁, 1=空闲可种, 2=已种植（生长/成熟中）。
    返回 (by_status, mature_ids, now)。mature_ids 是 status=2 且果实已成熟（now >= produce.mature）的 land id 列表。"""
    by_status = {0: [], 1: [], 2: []}
    mature_ids = []
    now = int(time.time())
    for ld in lands or []:
        s = int(ld.get("status", 0) or 0)
        if s in by_status:
            by_status[s].append(ld)
        if s == 2:
            mature_ts = int((ld.get("produce", {}) or {}).get("mature", 0) or 0)
            if mature_ts and now >= mature_ts:
                mature_ids.append(int(ld.get("id", 0)))
    return by_status, mature_ids, now


def do_harvest(session, land_ids):
    """调 /farm/produce/harvest 收获指定土地（land_ids 是 id 列表，可以一次传多块）。
    响应里包含最新 lands、unlockLand（下一块待解锁地的进度）。
    返回 (ok, data_dict)。"""
    if not land_ids:
        return True, {}
    p = base_params()
    p["yyfrom"] = "farm_sub"
    p["harvestData"] = ",".join(str(int(x)) for x in land_ids)
    data = get(session, "https://se-act.baidu.com/farm/produce/harvest", p)
    if data.get("status") == 0:
        d = data.get("data", {}) or {}
        # 打印解锁进度
        ul = d.get("unlockLand") or {}
        if ul:
            cnt = ul.get("harvestCount", 0)
            need = ul.get("nextCount", 0)
            land_id = ul.get("id", "?")
            cond_prize = ul.get("conditionPrizeId", "?")
            print(f"[{ts()}]   收获成功 harvestData={p['harvestData']} | 下一块地 id={land_id} "
                  f"需种 prizeId={cond_prize} 收 {cnt}/{need} 次")
        else:
            print(f"[{ts()}]   收获成功 harvestData={p['harvestData']}")
        return True, d
    else:
        msg = data.get("msg") or data.get("errmsg") or data.get("raw", "")
        print(f"[{ts()}]   收获失败 harvestData={p['harvestData']}: {msg}")
        return False, {}


def do_land_upgrade(session, land_id):
    """调 /farm/produce/landUpgrade 解锁/升级土地。
    抓包发现：收获次数攒够后，服务端不会自动让 land status: 0→1，必须手动调这个接口。
    landId = 当前 unlockLand.id（即下一块要解锁的地）。
    返回 (ok, data_dict)。data_dict 里 lands 是最新土地状态，unlockLand 切到下一块。"""
    p = base_params()
    p["yyfrom"] = "farm_sub"
    p["landId"] = str(int(land_id))
    data = get(session, "https://se-act.baidu.com/farm/produce/landUpgrade", p)
    if data.get("status") == 0:
        d = data.get("data", {}) or {}
        ul = d.get("unlockLand") or {}
        nl_id = ul.get("id", "?")
        nl_cnt = ul.get("nextCount", 0)
        nl_prize = ul.get("conditionPrizeId", 0)
        print(f"[{ts()}]   土地 {land_id} 解锁成功 | 下一块 id={nl_id} prizeId={nl_prize} 需收 {nl_cnt} 次")
        return True, d
    else:
        msg = data.get("msg") or data.get("errmsg") or data.get("raw", "")
        print(f"[{ts()}]   土地 {land_id} 解锁失败: {msg}")
        return False, {}


def do_seed_select(session, prize_id):
    """调 /farm/seed/select 设置当前默认选中的种子（UI 偏好，影响"一键种植"等场景；
    对显式 plantData 的接口非必须，但任务奖励种类可能与之挂钩，保险起见做任务前先选好）。
    返回 (ok, curSelectedSeed)。"""
    p = base_params()
    p["yyfrom"] = "farm_sub"
    p["prizeId"] = str(int(prize_id))
    data = get(session, "https://se-act.baidu.com/farm/seed/select", p)
    if data.get("status") == 0:
        cur = (data.get("data", {}) or {}).get("curSelectedSeed", prize_id)
        print(f"[{ts()}]   切换默认种子成功 prizeId={cur}")
        return True, cur
    else:
        msg = data.get("msg") or data.get("errmsg") or data.get("raw", "")
        print(f"[{ts()}]   切换默认种子失败 prizeId={prize_id}: {msg}")
        return False, None


def do_farm_sub_pipeline(session, main_data=None):
    """庄园三连任务串行流程：扫描 farm_sub 任务 → 领可领的 → 把袋子里种子种到空地。

    步骤：
    1. 从 main_data.task.module_data.taskList 找 position=['farm_sub'] 的任务
    2. 凡是 status=2（待领）的，依次调 claim_farm_sub_task 领奖
    3. 调一次 do_plant({}) 拉取最新 lands + userBag
    4. userBag 里 count>0 的种子，挑空地（status=1）种下去（do_plant({land_id: prize_id, ...})）
    """
    print(f"[{ts()}] === 庄园三连任务（farm_sub）开始 ===")
    if main_data is None:
        main_data = get_main_data(session)
    task_list = (
        main_data.get("task", {}).get("module_data", {}).get("taskList", []) or []
    )
    farm_sub_tasks = []
    for t in task_list:
        ts_data = t.get("taskshow", {}) or {}
        pos = ts_data.get("position") or []
        if pos and "farm_sub" in pos:
            farm_sub_tasks.append({
                "taskid": ts_data.get("taskid"),
                "status": int(ts_data.get("status", 0) or 0),
                "customType": (ts_data.get("taskdetail", {}) or {})
                    .get("ext", {}).get("customType", ""),
                "finishedNum": (ts_data.get("taskdetail", {}) or {})
                    .get("ext", {}).get("finishedNum", 0),
                "total": (ts_data.get("taskdetail", {}) or {})
                    .get("ext", {}).get("total", 0),
            })
    if not farm_sub_tasks:
        print(f"[{ts()}]   未找到 farm_sub 任务（可能账号无该活动）")
        return
    for ft in farm_sub_tasks:
        print(f"[{ts()}]   farm_sub 任务 taskid={ft['taskid']} type={ft['customType']} "
              f"status={ft['status']} 进度={ft['finishedNum']}/{ft['total']}")

    # 步骤 1：拉土地状态 + 袋子（来自 farm_sub 搜索页，do_plant({}) 不返回这些字段）。
    state = fetch_farm_sub_state(session)
    lands = state.get("lands", []) or []
    if not lands:
        time.sleep(1.5)
        state = fetch_farm_sub_state(session)
        lands = state.get("lands", []) or []
    if not lands:
        # 搜索页两次都拉不到 lands —— 通常意味着这个账号的 BAIDUCUID 是脚本/工具生成的
        # 不是真实 App 的指纹，服务端把 farm_sub 系列接口全部降级（包括领奖会报 recordID is empty）。
        # 这种情况脚本无法自愈，提前退出避免反复出错日志。
        print(f"[{ts()}]   farm_sub 搜索页无 lands 数据 —— 账号 BAIDUCUID 可能异常（非真机指纹），"
              f"庄园三连任务跳过。其他菜单（1/6/7/8）应该仍可用。")
        print(f"[{ts()}] === 庄园三连任务跳过（账号受风控）===")
        return
    by_status, mature_ids, _ = _land_state_summary(lands)
    print(f"[{ts()}]   土地状态: 已种={len(by_status[2])} 空闲={len(by_status[1])} "
          f"未解锁={len(by_status[0])} 成熟可收={len(mature_ids)}")

    # 步骤 1.5：把当前默认种子切到袋子里 value 最高的（任务奖励/UI 默认种子可能挂钩 currentSelected）。
    user_bag = state.get("userBag", []) or []
    bag_seeds = [s for s in user_bag if int(s.get("count", 0) or 0) > 0]
    cur_selected = str(state.get("currentSelected", "") or "")
    if bag_seeds:
        def seed_value(s):
            return SEED_VALUE.get(str(s.get("prizeId", "")), 0)
        best = max(bag_seeds, key=seed_value)
        best_id = str(best.get("prizeId", ""))
        if best_id and best_id != cur_selected:
            do_seed_select(session, best_id)
            time.sleep(0.5)

    # 步骤 2：收获所有成熟果实（一次提交多块地）。同时也是 5892 harvest 任务的"做"动作。
    harvested_any = False
    upgraded_any = False
    harvest_data = {}
    if mature_ids:
        ok, harvest_data = do_harvest(session, mature_ids)
        if ok:
            harvested_any = True
            # 用收获响应里的最新 lands 覆盖本地状态
            new_lands = harvest_data.get("lands", []) or []
            if new_lands:
                lands = new_lands
                by_status, mature_ids, _ = _land_state_summary(lands)
            time.sleep(1.0)

    # 步骤 2.5：收获完后看是否可解锁下一块地。
    # unlockLand 字段只在 harvest / landUpgrade 响应里，maincardapi / plant 没有；
    # 所以这一步必须紧跟在 do_harvest 后面，并且循环解锁直到不满足条件。
    ul = (harvest_data or {}).get("unlockLand") or {}
    while ul:
        need = int(ul.get("nextCount", 0) or 0)
        cnt = int(ul.get("harvestCount", 0) or 0)
        ul_id = int(ul.get("id", 0) or 0)
        if not ul_id or need <= 0 or cnt < need:
            if ul_id:
                print(f"[{ts()}]   下一块地 id={ul_id} 进度 {cnt}/{need}，未达解锁条件")
            break
        ok, upg_data = do_land_upgrade(session, ul_id)
        if not ok:
            break
        upgraded_any = True
        new_lands = upg_data.get("lands", []) or []
        if new_lands:
            lands = new_lands
            by_status, mature_ids, _ = _land_state_summary(lands)
        # 下一轮：landUpgrade 响应里也带新的 unlockLand
        ul = upg_data.get("unlockLand") or {}
        time.sleep(1.0)

    # 步骤 3：在打卡时段尝试 meal 打卡（5890 任务存在且未全部打满时尝试）
    meal_present = any(ft["taskid"] == 5890 and ft["status"] != 3 for ft in farm_sub_tasks)
    if meal_present:
        do_meal_checkin(session, main_data)
        time.sleep(1.0)

    # 步骤 3.2：5891「给大树浇水得种子」任务推进。
    # 任务条件（从 farm_sub 搜索页 customconfig.cntlist=["3"] 得知）：累计浇水 3 次。
    # 关键坑：浇水接口的 sa 参数必须是 `searchpromo_smartfarm_garden_water`（庄园浇水页来源），
    # 服务端才会把这次浇水算进 5891 任务进度。普通 sa=searchpromo_smartfarm_rukouka 浇水不计入！
    # 浇 3 次 + 访问庄园页面同步进度 + claim_farm_sub_task 兑换种子。
    water_advanced = False
    water_5891 = next((ft for ft in farm_sub_tasks if ft["taskid"] == 5891 and ft["status"] != 3), None)
    # 兜底：之前可能已经浇水满 3 次但奖励没领（main 里 5891 status=3 已隐藏），
    # 试着无脑 claim 一次——无奖可领时函数会返回 ok=False 并打日志，没副作用
    if not water_5891 and any(ft["taskid"] == 5891 for ft in farm_sub_tasks):
        # 还在 main 但 status=3 已领过的情况，跳过
        pass
    elif not water_5891:
        # main 里完全没 5891 —— 兜底尝试领（防止"幽灵已完成但未领"）
        ok_blind, prize_blind = claim_farm_sub_task(session, "5891")
        if ok_blind and prize_blind:
            water_advanced = True
            time.sleep(0.5)
    if water_5891:
        fin = int(water_5891.get("finishedNum") or 0)
        total = int(water_5891.get("total") or 1)
        if fin < total:
            print(f"[{ts()}]   5891 浇水任务未完成（{fin}/{total}），主动浇 3 次推进（sa=garden_water）")
            water_count = 0
            for w in range(3):
                # 直接调浇水接口，sa 改为 garden_water（do_water_once 用的是 base_params 的默认 sa）
                p = base_params("searchpromo_smartfarm_garden_water")
                p["in"] = "amountSmall"
                p["out"] = "point"
                p["value"] = "1"
                resp = get(session, "https://se-act.baidu.com/asset/exchange", p)
                if resp.get("status") == 0:
                    update_status_from_response(resp)
                    water_count += 1
                    d = resp.get("data", {})
                    point = d.get("point", "?")
                    print(f"[{ts()}]     第{w+1}次浇水成功 | 余额={point}")
                else:
                    msg = resp.get("msg") or resp.get("errmsg") or resp.get("raw", "")
                    print(f"[{ts()}]     第{w+1}次浇水失败: {msg}")
                    break
                time.sleep(1.2)
            if water_count >= 3:
                water_advanced = True
                # 访问 farm_sub 搜索页（模拟 UI 重新进入庄园页）触发服务端进度同步
                time.sleep(1.0)
                fetch_farm_sub_state(session)
                time.sleep(1.5)
                # 然后尝试领奖
                ok_claim, _ = claim_farm_sub_task(session, "5891")
                time.sleep(0.8)

    # 步骤 3.5：跑趣味答题任务 5893 question（每天 3 轮，每轮送种子机会）
    question_done = 0
    for ft in farm_sub_tasks:
        if ft["taskid"] == 5893 and ft["status"] != 3:
            fin = int(ft.get("finishedNum") or 0)
            total = int(ft.get("total") or 3)
            rounds_left = max(0, total - fin)
            if rounds_left > 0:
                d, _ = do_question_task_5893(session, rounds_left=rounds_left)
                question_done = d
                time.sleep(1.0)
            break

    # 步骤 4：如果有收获 / meal 打卡 / 解锁 / 答题，任务进度可能变化，重新拉 main_data 看待领状态。
    if harvested_any or meal_present or upgraded_any or question_done or water_advanced:
        main_data = get_main_data(session)
        tl2 = main_data.get("task", {}).get("module_data", {}).get("taskList", []) or []
        farm_sub_tasks = []
        for t in tl2:
            ts_data = t.get("taskshow", {}) or {}
            pos = ts_data.get("position") or []
            if pos and "farm_sub" in pos:
                ext = (ts_data.get("taskdetail", {}) or {}).get("ext", {}) or {}
                farm_sub_tasks.append({
                    "taskid": ts_data.get("taskid"),
                    "status": int(ts_data.get("status", 0) or 0),
                    "customType": ext.get("customType", ""),
                    "finishedNum": ext.get("finishedNum", 0),
                    "total": ext.get("total", 0),
                })

    # 步骤 5：领取已完成的任务（finishedNum >= total 才可领）
    # 注意：status=2 不是"已完成待领"，是"任务可参与"。真正的完成判定看 finishedNum/total。
    claimed_any = False
    for ft in farm_sub_tasks:
        if not ft["taskid"]:
            continue
        fin = int(ft.get("finishedNum") or 0)
        total = int(ft.get("total") or 0)
        if total > 0 and fin >= total and ft["status"] != 3:
            ok, _ = claim_farm_sub_task(session, ft["taskid"])
            claimed_any = claimed_any or ok
            time.sleep(1.0)
        elif fin < total:
            pass  # 未完成，不报错，正常跳过

    # 步骤 6：领奖后袋子里可能有新种子；重新拉 lands+userBag（用搜索页，因为 do_plant({}) 不返回这些）。
    if harvested_any or claimed_any or upgraded_any or question_done or water_advanced or meal_present:
        state = fetch_farm_sub_state(session)
        lands = state.get("lands", []) or []
        by_status, mature_ids, _ = _land_state_summary(lands)
    user_bag = state.get("userBag", []) or []
    bag_seeds = [s for s in user_bag if int(s.get("count", 0) or 0) > 0]
    if not bag_seeds:
        print(f"[{ts()}]   袋子里没有种子可种植")
        if not (claimed_any or harvested_any or upgraded_any or question_done or water_advanced or meal_present):
            print(f"[{ts()}] === 庄园三连任务：无可领 / 无可收 / 无可种 ===")
        else:
            print(f"[{ts()}] === 庄园三连任务结束（无种子可种）===")
        return

    # 步骤 7：按解锁条件决定种植优先级。
    # 如果 unlockLand.conditionPrizeId > 0，优先种那个种子（为了解锁下一块地）。
    # 如果 conditionPrizeId == 0（任意种子），按 SEED_VALUE 降序种（高级种子优先）。
    # unlockLand 来自 harvest / landUpgrade 响应（步骤 2/2.5），如果没收获过就没有这个信息。
    unlock_prize_id = 0
    unlock_need = 0
    unlock_cnt = 0
    # 从最后一次 harvest/landUpgrade 响应里取 unlockLand
    if ul:
        unlock_prize_id = int(ul.get("conditionPrizeId", 0) or 0)
        unlock_need = int(ul.get("nextCount", 0) or 0)
        unlock_cnt = int(ul.get("harvestCount", 0) or 0)

    def seed_value(s):
        return SEED_VALUE.get(str(s.get("prizeId", "")), 0)

    if unlock_prize_id > 0:
        # 有指定种子要求：把指定种子排到最前面，其余按价值降序
        target_seeds = [s for s in bag_seeds if str(s.get("prizeId", "")) == str(unlock_prize_id)]
        other_seeds = [s for s in bag_seeds if str(s.get("prizeId", "")) != str(unlock_prize_id)]
        other_seeds.sort(key=seed_value, reverse=True)
        bag_seeds = target_seeds + other_seeds
        print(f"[{ts()}]   解锁下一块地需种 prizeId={unlock_prize_id} 收 {unlock_cnt}/{unlock_need} 次，优先种该种子")
    else:
        # 无指定种子 / 没有 unlockLand 信息：按价值降序
        bag_seeds.sort(key=seed_value, reverse=True)
        if unlock_need > 0:
            print(f"[{ts()}]   解锁下一块地需任意种子收 {unlock_cnt}/{unlock_need} 次，按价值降序种")

    bag_summary = ", ".join(
        f"{s.get('prizeId')}(value={seed_value(s)} x{s.get('count')})"
        for s in bag_seeds
    )
    print(f"[{ts()}]   袋子（种植顺序）: {bag_summary}")

    # 步骤 8：高级种子先用，分配给 id 升序的空地
    free_lands = sorted([int(ld["id"]) for ld in by_status[1]])
    plant_data = {}
    bag_iter = iter(bag_seeds)
    cur_seed = next(bag_iter, None)
    cur_remaining = int(cur_seed.get("count", 0) or 0) if cur_seed else 0
    for land_id in free_lands:
        # 找下一颗有库存的种子
        while cur_seed is not None and cur_remaining <= 0:
            cur_seed = next(bag_iter, None)
            cur_remaining = int(cur_seed.get("count", 0) or 0) if cur_seed else 0
        if cur_seed is None:
            break
        prize_id = str(cur_seed.get("prizeId", ""))
        if not prize_id:
            cur_remaining = 0
            continue
        plant_data[str(land_id)] = prize_id
        cur_remaining -= 1

    if not plant_data:
        print(f"[{ts()}]   无空闲土地可种植（{len(free_lands)} 块空地 / {len(bag_seeds)} 种种子）")
        return

    print(f"[{ts()}]   开始种植: {plant_data}")
    plant_resp = do_plant(session, plant_data)
    if plant_resp:
        new_by, _, _ = _land_state_summary(plant_resp.get("lands", []))
        print(f"[{ts()}]   种植后土地: 已种={len(new_by[2])} 空闲={len(new_by[1])} 未解锁={len(new_by[0])}")
    print(f"[{ts()}] === 庄园三连任务结束 ===")


# ===== 2.2 浇水（消耗水滴换树苗成长进度）=====
def do_water_once(session, value=1):
    """调用 /asset/exchange 浇水。
    value = 一次性浇水次数（客户端「一键浇 N 次」就是把 N 传给服务端，由服务端扣 N×消耗水滴）。
    返回 (ok, 当前剩余水滴, 最新exchangeCost, 描述, condition_tasks)
    condition_tasks 是响应里 conditionTask 数组（用来检测阶段奖励触发）。"""
    p = base_params()
    p["in"] = "amountSmall"
    p["out"] = "point"
    p["value"] = str(int(value))
    data = get(session, "https://se-act.baidu.com/asset/exchange", p)
    if data.get("status") == 0:
        update_status_from_response(data)  # 更新状态缓存
        d = data.get("data", {})
        cur_point = d.get("point", "?")
        ext = d.get("ext", {}) or {}
        level_data = ext.get("levelData", {}) or {}
        cur_level = level_data.get("curLevel", "?")
        cur_progress = level_data.get("curProgress", "?")
        # threshold 和 exchangeCost 在嵌套的 levelData.levelData 里
        nested_ld = level_data.get("levelData", {}) or {}
        threshold = nested_ld.get("threshold", "?")
        new_cost = nested_ld.get("exchangeCost", None)
        # 浇水响应里也带 conditionTask 状态（领取昨日浇水打卡奖励.har 揭示），
        # 实际字段在 data.ext.taskData（数组），不是 conditionTask。
        # 每个元素结构：{taskID, taskType, taskStatus, prizeData, stageData}。taskStatus=0 表示当前可领。
        cond_tasks = ext.get("taskData") or []
        return True, cur_point, new_cost, f"等级={cur_level} 进度={cur_progress}/{threshold}", cond_tasks
    else:
        msg = data.get("msg") or data.get("errmsg") or data.get("raw", "")
        return False, None, None, msg, []


def do_water_all(session, main_data=None, batch_per_call=None, max_total=None):
    """一直浇水直到水滴不足或达到上限。

    策略：
    - 从 main_data 里读取 level.module_data.oneClick（如 [100,50,10] 表示一次最多能浇 100/50/10）和
      level.module_data.levelData.exchangeCost（每次浇水消耗）。
    - 若不传 batch_per_call，则根据当前水滴量自动选最大档（点击一次能浇 N 次）。
    - 安全上限：max_total 限制最多调用接口的总次数，默认 100（避免死循环）。
    """
    if main_data is None:
        try:
            main_data = get_main_data(session)
        except Exception:
            main_data = {}

    level_top = main_data.get("level", {}) if main_data else {}
    level_module = level_top.get("module_data", {}) if level_top else {}
    one_click = level_module.get("oneClick") or [1]
    if not isinstance(one_click, list):
        one_click = [one_click]
    level_data = level_module.get("levelData", {}) or {}
    exchange_cost = int(level_data.get("exchangeCost", 1) or 1)
    # 当前可用余额：从 level.module_data.curProgress 或其他字段读
    cur_point = 0
    try:
        cur_point = int(level_module.get("point", 0) or 0)
    except Exception:
        pass
    if cur_point <= 0:
        # 备用：从 idle.currentWater 估算（但这个是挂机水滴，不是总余额）
        try:
            cur_point = int(main_data.get("idle", {}).get("currentWater", 0) or 0)
        except Exception:
            pass

    print(f"[{ts()}] === 开始浇水 ===")
    print(f"[{ts()}] 每次浇水消耗={exchange_cost}水滴 | 一键档位={one_click} | 当前余额(估)={cur_point}")

    if max_total is None:
        max_total = 100
    if batch_per_call is None:
        # 自动选档：按从大到小遍历，取「能完整凑出一次档位」的最大值
        def pick_batch(p):
            for v in sorted([int(x) for x in one_click], reverse=True):
                if p >= v * exchange_cost:
                    return v
            return 1
    else:
        def pick_batch(*_):
            return int(batch_per_call)

    total_done = 0
    last_point = None
    for i in range(1, max_total + 1):
        batch = pick_batch(last_point if last_point is not None else cur_point)
        ok, point, new_cost, info, cond_tasks = do_water_once(session, batch)
        if not ok:
            # status != 0 可能是：1) 水滴不足  2) 等级满了需要收获  3) 其他错误
            # 如果 batch > 1，尝试降档重试（可能是单次浇太多导致的限制）
            if batch > 1:
                retry_batch = max(1, batch // 2)
                print(f"[{ts()}]   第 {i} 次浇水（batch={batch}）失败: {info}，尝试降档重试（batch={retry_batch}）")
                ok2, point2, new_cost2, info2, cond_tasks2 = do_water_once(session, retry_batch)
                if ok2:
                    total_done += retry_batch
                    last_point = int(point2) if isinstance(point2, (int, str)) and str(point2).isdigit() else None
                    if new_cost2 is not None:
                        exchange_cost = int(new_cost2)
                    print(f"[{ts()}]   重试成功，本次浇 {retry_batch} 次 | 余额={point2} | {info2}")
                    if last_point is not None and last_point < exchange_cost:
                        print(f"[{ts()}]   水滴不足（{last_point} < {exchange_cost}），结束浇水")
                        break
                    time.sleep(1.5)
                    continue
                else:
                    print(f"[{ts()}]   重试仍失败: {info2}，结束浇水")
                    break
            else:
                print(f"[{ts()}]   第 {i} 次浇水（batch={batch}）失败: {info}，结束浇水")
                break
        total_done += batch
        last_point = int(point) if isinstance(point, (int, str)) and str(point).isdigit() else None
        # 更新 exchange_cost（等级升级后消耗会变化）
        if new_cost is not None:
            exchange_cost = int(new_cost)
        print(f"[{ts()}]   第 {i} 次浇水成功，本次浇 {batch} 次 | 余额={point} | 消耗={exchange_cost}/次 | {info}")
        # 没有 point 信息或者 batch * cost > point 就停止
        if last_point is not None and last_point < exchange_cost:
            print(f"[{ts()}]   水滴不足（{last_point} < {exchange_cost}），结束浇水")
            break
        time.sleep(1.5)
    else:
        print(f"[{ts()}]   达到 max_total={max_total} 上限，结束")

    STATUS["watered_count"] += total_done
    print(f"[{ts()}] === 浇水完成，共浇 {total_done} 次，剩余 {last_point} 水滴 ===")
    print(status_line(RUNTIME_LABEL))
    # 浇完后立刻尝试领取阶段奖励（conditionTask）。
    # 浇水响应里 cntList=null 无法在循环里直接判断，所以这里重新拉主页拿完整数据。
    if total_done > 0:
        print(f"[{ts()}] === 检查浇水阶段奖励 ===")
        collect_water_checkin_reward(session)
    return total_done


# ===== 3. 刷新资产 =====
def refresh_asset(session, source="task"):
    p = base_params("searchpromo_smartfarm_cash_dati")
    p["source"] = source
    p["tp"] = str(int(time.time()))
    data = get(session, "https://se-act.baidu.com/act/back/asset", p)
    if data.get("status") == 0:
        prize = data.get("data", {}).get("prize", {})
        asset = data.get("data", {}).get("newUserAsset", {})
        earned = prize.get("amount_point", 0)
        total = asset.get("point", "?") if asset else "?"
        print(f"[{ts()}] 资产刷新 source={source} | 本次获得: {earned} | 总水滴: {total}")
        return data.get("data", {})
    else:
        msg = data.get("msg") or data.get("errmsg") or data.get("raw", "")
        # "no unreceived asset" 是正常状态，不是错误
        if "unreceived" in str(msg).lower() or "no" in str(msg).lower():
            print(f"[{ts()}] 当前无未领取奖励")
        else:
            print(f"[{ts()}] 资产刷新失败: {msg}")
        return {}


# ===== 4. 注册任务（获取 sign 和 tasknode） =====
def register_task(session, task_id, task_type):
    # 使用完整参数（与 register_2 抓包一致）
    params = {
        "actid": ACTID,
        "encodeid": RUNTIME_ENCODEID,
        "act": ACT,
        "activity_id": ACTIVITY_ID,
        "sa": RUNTIME_SA,
        "yyfrom": "smart_farm",
        "type": task_type,
        "taskId": task_id,
        "source": "point",
        "zid": RUNTIME_ZID or ZID,
    }
    data = get(session, "https://se-act.baidu.com/act/task/register", params, use_talos=True)
    if data.get("status") == 0:
        complete_api = data.get("data", {}).get("completeApi", "")
        sign = ""
        tasknode = "0"
        if "sign=" in complete_api:
            sign = complete_api.split("sign=")[1].split("&")[0]
        if "tasknode=" in complete_api:
            tasknode = complete_api.split("tasknode=")[1].split("&")[0]
        if not sign:
            print(f"[{ts()}]   警告: sign 为空，completeApi={complete_api[:200]}")
        return sign, tasknode
    else:
        msg = data.get("msg") or data.get("errmsg") or data.get("raw", "")
        print(f"[{ts()}]   注册失败 taskId={task_id}: {msg}")
        return "", "0"


# ===== 5. 完成任务 =====
def complete_task(session, task_id, sign, tasknode="0", correct_num=None):
    if not sign:
        print(f"[{ts()}]   跳过 complete，sign 为空 taskId={task_id}")
        return False
    params = {
        "act": ACT,
        "activity": f"farm|{ACTIVITY_ID}",
        "sign": sign,
        "taskid": task_id,
        "tasknode": tasknode,
        "trace_id": "",
    }
    if correct_num is not None:
        params["correctNum"] = str(correct_num)

    data = get(session, "https://se-act.baidu.com/task/complete", params, use_talos=True)
    if data.get("status") == 0:
        update_status_from_response(data)  # 更新状态缓存
        prize_conf = (
            data.get("data", {})
            .get("dispdetail", {})
            .get("prizedata", {})
            .get("prizeConf", {})
        )
        reward = prize_conf.get("value", 0)
        print(f"[{ts()}]   完成成功 taskId={task_id} tasknode={tasknode} | 奖励: {reward} 水滴")
        return True
    else:
        msg = data.get("msg") or data.get("errmsg") or data.get("raw", "")
        print(f"[{ts()}]   完成失败 taskId={task_id}: {msg}")
        return False


# ===== 6. 连环搜索任务（如热门小说阅读，每天 15 次）=====
def _parse_qs_dict(url):
    """从一个 URL 中拆出查询参数字典（值保持 URL 编码后的原文）。"""
    qs = url.split("?", 1)[1] if "?" in url else url
    out = {}
    for pair in qs.split("&"):
        if not pair:
            continue
        if "=" in pair:
            k, v = pair.split("=", 1)
        else:
            k, v = pair, ""
        out[k] = v
    return out


def _resolve_har_path(har_name):
    """优先从 RUNTIME_HAR_DIR 找 HAR；找不到再退回脚本同目录。"""
    if os.path.isabs(har_name) and os.path.exists(har_name):
        return har_name
    candidates = []
    if RUNTIME_HAR_DIR:
        candidates.append(os.path.join(RUNTIME_HAR_DIR, har_name))
    candidates.append(har_name)  # 当前工作目录
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), har_name))
    for p in candidates:
        if os.path.exists(p):
            return p
    return har_name  # 故意返回原值，让调用方报「找不到文件」


def _load_chain_seed_from_har(har_path):
    """从 complete 抓包里提取下一轮所需的种子参数。

    抓包记录的是「第 N 轮 complete」，它的响应里包含「第 N+1 轮」的
    completeApi 和 url。我们从中拿到下一轮可用的 sign / tasknode / query /
    token / sa；同时从抓包请求里取 userInfo（同会话不变）。
    """
    real_path = _resolve_har_path(har_path)
    with open(real_path, "r", encoding="utf-8") as f:
        har = json.load(f)
    entry = har["log"]["entries"][0]
    req_q = {q["name"]: q["value"] for q in entry["request"]["queryString"]}
    resp_text = entry["response"]["content"]["text"]
    # 响应是 JSON，不是 jsonp
    body = json.loads(resp_text)
    detail = body["data"]["dispdetail"]["prizedata"]["taskDetail"]
    next_complete_api = detail["completeApi"]
    next_url = detail["url"]
    next_qs = _parse_qs_dict(next_complete_api)
    page_qs = _parse_qs_dict(next_url)

    # token 在 page url 里是 yy_task@..,search_selftask@..,config@..,params@..
    # complete 请求只取前两段（yy_task + search_selftask 或 question）
    token_full = urllib.parse.unquote(page_qs.get("token", ""))
    token_pairs = token_full.split(",")
    token_for_complete = ",".join(token_pairs[:2]) if len(token_pairs) >= 2 else token_full

    return {
        "sign": next_qs.get("sign", ""),
        "tasknode": next_qs.get("tasknode", "1"),
        "sa": next_qs.get("sa") or page_qs.get("sa", ""),
        "query": urllib.parse.unquote(page_qs.get("word", "")),
        "token": token_for_complete,
        "userInfo": urllib.parse.unquote(req_q.get("userInfo", "")),
        "act_ext": "{}",
    }


def _chain_complete_once(session, task_id, seed):
    """用当前 seed 发一轮 complete，返回 (ok, reward, next_seed_or_None)。"""
    params = {
        "act": ACT,
        "act_ext": seed.get("act_ext", "{}"),
        "activity": f"farm|{ACTIVITY_ID}",
        "query": seed["query"],
        "sa": seed["sa"],
        "sign": seed["sign"],
        "taskid": task_id,
        "tasknode": seed["tasknode"],
        "token": seed["token"],
        "userInfo": seed["userInfo"],
    }
    data = get(session, "https://se-act.baidu.com/task/complete", params, use_talos=True)
    if data.get("status") != 0:
        msg = data.get("msg") or data.get("errmsg") or data.get("raw", "")
        return False, 0, None, msg

    disp = data.get("data", {}).get("dispdetail", {})
    reward = disp.get("prizedata", {}).get("prizeConf", {}).get("value", 0)
    finishall = data.get("data", {}).get("finishall", False)

    if finishall:
        return True, reward, None, "finishall"

    detail = disp.get("prizedata", {}).get("taskDetail") or {}
    next_api = detail.get("completeApi", "")
    next_url = detail.get("url", "")
    if not next_api or not next_url:
        return True, reward, None, "no-next-detail"

    next_qs = _parse_qs_dict(next_api)
    page_qs = _parse_qs_dict(next_url)
    token_full = urllib.parse.unquote(page_qs.get("token", ""))
    token_pairs = token_full.split(",")
    token_for_complete = ",".join(token_pairs[:2]) if len(token_pairs) >= 2 else token_full

    next_seed = {
        "sign": next_qs.get("sign", ""),
        "tasknode": next_qs.get("tasknode", "1"),
        "sa": next_qs.get("sa") or seed["sa"],
        "query": urllib.parse.unquote(page_qs.get("word", "")),
        "token": token_for_complete,
        "userInfo": seed["userInfo"],
        "act_ext": "{}",
    }
    return True, reward, next_seed, "ok"


def do_chain_task(session, task):
    """连环搜索任务执行流程：
    1. 在线模式（默认）：调 /act/task/register 拿初始搜索 url，
       调 farm_chain.run_chain_for_task 自动循环（无需 HAR）。
    2. 兜底模式：在线模式失败且 task 配了 complete_har，则降级到旧的「读 HAR 拿种子」方式。
    """
    task_id = task["taskId"]
    name = task["name"]
    total = task.get("total", 15)
    register_type = task.get("register_type", "search")
    print(f"[{ts()}] 开始连环任务: {name} (taskId={task_id}, 目标 {total} 次)")

    # ---- 在线模式 ----
    register_params = {
        "actid": ACTID,
        "encodeid": RUNTIME_ENCODEID,
        "act": ACT,
        "activity_id": ACTIVITY_ID,
        "sa": RUNTIME_SA,
        "yyfrom": "smart_farm",
        "type": register_type,
        "taskId": task_id,
        "source": "point",
        "zid": RUNTIME_ZID or ZID,
    }

    def log(msg):
        print(f"[{ts()}]   {msg}")

    try:
        done = farm_chain.run_chain_for_task(
            session,
            RUNTIME_COOKIE,
            register_params,
            total_rounds=total,
            sleep_between=(8, 15),  # 8~15秒随机，模拟真人阅读
            log=log,
        )
        if done > 0:
            time.sleep(0.8)
            refresh_asset(session, "task")
            print(f"[{ts()}] {name} 共完成 {done} 轮")
            return done
        # 在线 0 轮 → 可能是 register 失败 / 任务今日已做完，往下尝试 HAR 兜底
        print(f"[{ts()}]   在线模式 0 轮，尝试 HAR 兜底")
    except Exception as e:
        print(f"[{ts()}]   在线模式异常: {e}，尝试 HAR 兜底")

    # ---- HAR 兜底 ----
    har_path = task.get("complete_har")
    if not har_path:
        print(f"[{ts()}] {name} 无 complete_har 配置，结束")
        return 0
    try:
        seed = _load_chain_seed_from_har(har_path)
    except Exception as e:
        print(f"[{ts()}]   读取种子失败 {har_path}: {e}")
        return 0

    if not seed.get("sign") or not seed.get("userInfo"):
        print(f"[{ts()}]   种子缺失 sign 或 userInfo，跳过")
        return 0

    print(f"[{ts()}]   种子加载完毕：起始 tasknode={seed['tasknode']} query={seed['query']}")

    done = 0
    for i in range(1, total + 1):
        round_label = f"{i}/{total}"
        cur_query = seed["query"]
        cur_node = seed["tasknode"]
        print(f"[{ts()}]   第 {round_label} 轮 模拟阅读5秒 query={cur_query} tasknode={cur_node}")
        time.sleep(5)

        ok, reward, next_seed, status = _chain_complete_once(session, task_id, seed)
        if not ok:
            print(f"[{ts()}]   第 {i} 轮 complete 失败: {status}")
            break

        done += 1
        print(f"[{ts()}]   第 {i} 轮 完成 +{reward} 水滴 ({status})")
        time.sleep(0.8)
        refresh_asset(session, "task")

        if next_seed is None:
            print(f"[{ts()}]   服务端未返回下一轮链路 ({status})，结束")
            break
        seed = next_seed
        time.sleep(2)

    print(f"[{ts()}] {name} 共完成 {done} 轮")
    return done


# ===== 7. 执行答题任务（支持多轮循环）=====
def do_quiz_task(session, task):
    task_id = task["taskId"]
    name = task["name"]
    correct_num = task.get("correctNum", 10)
    total_rounds = task.get("total", 1)
    print(f"[{ts()}] 开始答题任务: {name} (taskId={task_id}, 最多{total_rounds}轮)")

    done = 0
    for round_i in range(1, total_rounds + 1):
        sign, tasknode = register_task(session, task_id, task["type"])
        if not sign:
            # task all complete 或其他终止错误，停止循环
            break

        print(f"[{ts()}]   第{round_i}轮 模拟答题中（等待3秒）...")
        time.sleep(3)

        ok = complete_task(session, task_id, sign, tasknode=tasknode, correct_num=correct_num)
        if ok:
            done += 1
            # 每轮完成后立即领取奖励，避免 has unreceived reward
            time.sleep(0.8)
            asset = refresh_asset(session, "task")
            # 如果 finishall=True 说明全部做完了
            if not asset:
                # no unreceived asset 也正常，继续下一轮
                pass
        else:
            # complete 失败，停止
            break

        time.sleep(1)

    print(f"[{ts()}] {name} 完成 {done} 轮")


# ===== 8. 偷水滴 =====
def _fetch_steal_candidates(session):
    """拉取所有可偷目标（好友+陌生人），返回按 value 降序排列的列表"""
    candidates = []

    # 好友列表（分页，每页20，直到空为止，最多拉30页）
    for pn in range(1, 31):
        p = base_params()
        p["pn"] = str(pn)
        p["rn"] = "20"
        data = get(session, "https://se-act.baidu.com/farm/steal/friendList", p)
        if data.get("status") != 0:
            break
        friends = data.get("data", {}).get("friendList", [])
        if not friends:
            break
        for f in friends:
            if f.get("status") == 1 and f.get("value", 0) > 0:
                candidates.append(f)
        # 如果这页不足20条，说明已到末尾
        if len(friends) < 20:
            break
        time.sleep(0.3)

    # 陌生人列表
    p = base_params()
    data = get(session, "https://se-act.baidu.com/farm/steal/strangerList", p)
    if data.get("status") == 0:
        for f in data.get("data", {}).get("friendList", []):
            if f.get("status") == 1 and f.get("value", 0) > 0:
                candidates.append(f)

    # 去重（同一个 uidStr 可能出现在好友和陌生人列表）
    seen = set()
    unique = []
    for c in candidates:
        uid = c.get("uidStr", "")
        if uid not in seen:
            seen.add(uid)
            unique.append(c)

    # 按水滴量降序
    unique.sort(key=lambda x: x.get("value", 0), reverse=True)
    return unique


def _get_steal_task_types(session, uid_str, is_friend=0):
    """查询目标的可偷 taskTypes"""
    p = base_params()
    p["stolenUidStr"] = uid_str
    p["isFriend"] = str(is_friend)
    data = get(session, "https://se-act.baidu.com/farm/steal/userInfo", p)
    if data.get("status") == 0:
        prizes = data.get("data", {}).get("prize", [])
        # 取 value > 0 的任务类型
        types = [item["taskType"] for item in prizes if item.get("value", 0) > 0]
        return ",".join(types)
    return ""


def _do_steal_one(session, uid_str, task_types):
    """对单个目标执行偷取"""
    p = base_params()
    p["stolenUidStr"] = uid_str
    p["stolenData"] = f'{{"taskTypes":"{task_types}"}}'
    data = get(session, "https://se-act.baidu.com/farm/steal/receive", p)
    if data.get("status") == 0:
        prizes = data.get("data", {}).get("prize", [])
        total = sum(item.get("stolenValue", 0) for item in prizes)
        return True, total
    else:
        msg = data.get("msg") or data.get("errmsg") or ""
        return False, msg


def do_steal(session, main_data):
    stolen_info = main_data.get("mainIP", {}).get("stolen", {})
    finish_num = stolen_info.get("finishNum", 0)
    total_num = stolen_info.get("totalNum", STEAL_MAX)
    remaining = total_num - finish_num
    print(f"[{ts()}] 偷水滴: 今日已偷 {finish_num}/{total_num} 次，还可偷 {remaining} 次")

    if remaining <= 0:
        print(f"[{ts()}] 今日偷水滴次数已用完")
        return

    print(f"[{ts()}] 正在拉取可偷目标列表（按水滴量排序）...")
    candidates = _fetch_steal_candidates(session)
    print(f"[{ts()}] 找到 {len(candidates)} 个可偷目标")
    if not candidates:
        print(f"[{ts()}] 没有可偷目标")
        return

    # 打印前10名
    for i, c in enumerate(candidates[:10]):
        print(f"  #{i+1} {c.get('uname','?')} value={c.get('value',0)}")

    # 控制最坏情况下的扫描深度：最多查 remaining*4 个候选，
    # 或者连续 8 个候选都「无可偷任务」就停止（说明列表前段都被自己/别人偷过了）
    max_attempts = max(remaining * 4, 20)
    empty_streak_limit = 8

    success = 0
    attempts = 0
    empty_streak = 0
    for i, target in enumerate(candidates):
        if success >= remaining:
            break
        if attempts >= max_attempts:
            print(f"[{ts()}]   已尝试 {attempts} 个候选仍未偷满，停止")
            break

        uid_str = target.get("uidStr", "")
        uname = target.get("uname", "?")
        value = target.get("value", 0)

        attempts += 1
        # 查询可偷的 taskTypes
        task_types = _get_steal_task_types(session, uid_str)
        if not task_types:
            empty_streak += 1
            print(f"[{ts()}]   {uname} 无可偷任务，跳过 (连续空 {empty_streak}/{empty_streak_limit})")
            if empty_streak >= empty_streak_limit:
                print(f"[{ts()}]   连续 {empty_streak} 个候选都没有可偷任务，停止扫描")
                break
            time.sleep(0.5)
            continue
        empty_streak = 0  # 命中一次有效目标就重置

        ok, result = _do_steal_one(session, uid_str, task_types)
        if ok:
            print(f"[{ts()}]   第{success+1}次 偷 {uname}（{value}滴）成功，偷到 {result} 水滴")
            success += 1
        else:
            print(f"[{ts()}]   第{success+1}次 偷 {uname} 失败: {result}")
            if "limit" in str(result).lower() or "finish" in str(result).lower():
                break

        time.sleep(1.5)

    print(f"[{ts()}] 偷水滴完成，本次成功 {success} 次（扫描了 {attempts} 个候选）")
    print(status_line(RUNTIME_LABEL))

    # 偷水后必须再调一次 source=steal 把待领取水滴落入余额（手动打开页面时弹动画的那个调用）
    if success > 0:
        time.sleep(1)
        print(f"[{ts()}] 触发偷水滴入账（领取累积奖励）...")
        collect_steal_reward(session)


# ===== 9. 检查任务状态并执行 =====
def run_tasks(session, main_data):
    """执行答题任务和对话任务（阅读/搜索类全部走 CHAIN_TASKS / 菜单 6）。"""
    task_module = main_data.get("task", {}).get("module_data", {})
    task_list = task_module.get("taskList", [])

    # 建立 taskId -> 状态 的映射（status=1 可做，status=2 已完成，status=3 已领取）
    task_status = {}
    for t in task_list:
        tid = str(t.get("taskId", ""))
        status = t.get("status", 0)
        task_status[tid] = status

    print(f"\n[{ts()}] === 开始执行答题任务 ===")
    for task in QUIZ_TASKS:
        tid = task["taskId"]
        s = task_status.get(tid, -1)
        if s == 1:
            do_quiz_task(session, task)
            time.sleep(2)
        elif s in (2, 3):
            print(f"[{ts()}] 跳过 {task['name']} (taskId={tid})：已完成")
        else:
            print(f"[{ts()}] 尝试 {task['name']} (taskId={tid}, status={s})")
            do_quiz_task(session, task)
            time.sleep(2)

    print(status_line(RUNTIME_LABEL))


def run_chain_tasks(session):
    import random
    print(f"\n[{ts()}] === 开始执行连环任务（如热门小说阅读 15 次）===")
    for i, task in enumerate(CHAIN_TASKS):
        do_chain_task(session, task)
        # 任务间随机等 60~180 秒（1~3 分钟），模拟真人分批进农场
        if i < len(CHAIN_TASKS) - 1:
            delay = random.randint(60, 180)
            print(f"[{ts()}] 等待 {delay} 秒后继续下一个任务...")
            time.sleep(delay)
    print(status_line(RUNTIME_LABEL))


# ===== 交互式输入 =====
def prompt_fields():
    global RUNTIME_COOKIE, RUNTIME_ENCODEID, RUNTIME_SA

    print("=" * 60)
    print("  百度农场任务自动化脚本")
    print("=" * 60)
    print()
    print("请从抓包工具里找到 se-act.baidu.com/farm/maincardapi 这条请求，")
    print("复制以下字段（直接回车跳过则使用上次的值）：")
    print()

    val = input("  Cookie（整段粘贴，粘贴完输入 END 回车）:\n").strip()
    if val and val != "END":
        lines = [val]
        while True:
            line = input()
            if line.strip() == "END":
                break
            lines.append(line)
        RUNTIME_COOKIE = " ".join(lines).strip()
    elif val == "END":
        pass  # 空cookie，用上次的

    val = input("\n  encodeid（例：1jns22m5c3b2sk4929）: ").strip()
    if val:
        RUNTIME_ENCODEID = val

    val = input(f"  sa 参数（直接回车用默认 {RUNTIME_SA}）: ").strip()
    if val:
        RUNTIME_SA = val

    print()
    if not RUNTIME_COOKIE:
        print("【错误】Cookie 不能为空")
        return False
    if not RUNTIME_ENCODEID:
        print("【错误】encodeid 不能为空")
        return False
    return True


# ===== 多账号支持 =====
def load_account_dir(account_dir):
    """读取账号目录里的 account.json，覆盖 RUNTIME_*。"""
    global RUNTIME_COOKIE, RUNTIME_ENCODEID, RUNTIME_SA, RUNTIME_ZID
    global RUNTIME_HAR_DIR, RUNTIME_LABEL
    global RUNTIME_USER_AGENT_WEB, RUNTIME_USER_AGENT_TALOS

    cfg_path = os.path.join(account_dir, "account.json")
    if not os.path.exists(cfg_path):
        raise FileNotFoundError(f"找不到 {cfg_path}")
    with open(cfg_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    cookie = cfg.get("cookie", "").strip()
    encodeid = cfg.get("encodeid", "").strip()
    zid = cfg.get("zid", "").strip()

    if not cookie:
        raise ValueError(f"{cfg_path} 必须包含非空的 cookie")

    # ZID 必须配置（从真机抓包获取）
    if not zid:
        raise ValueError(
            f"{cfg_path} 缺少 zid 字段！\n"
            f"【重要】所有账号共用同一个 ZID 会被百度识别为批量脚本，导致全部账号被封。\n"
            f"请用真机登录此账号，抓包百度农场任何一个请求，找到 zid 参数（88 字符的 base64 字符串），\n"
            f"添加到 {cfg_path} 里：\n"
            f'  {{\n'
            f'    "cookie": "...",\n'
            f'    "encodeid": "...",\n'
            f'    "zid": "从真机抓包获取的 ZID",\n'
            f'    "label": "账号标签"\n'
            f'  }}\n'
            f"ZID 示例：3zNP7KfJx5JuxUn8RoO1SbLRUBqILJvHHACSDhetcL8zoO_Ns1fcObmdPDG3E6oO0GIT-ScYFY_hb0J_dM3eFkg"
        )

    # encodeid 可选：缺失时用占位符，运行时会被 refresh_encodeid_from_main 自动覆盖

    RUNTIME_COOKIE = cookie
    RUNTIME_ENCODEID = encodeid or "placeholder"
    RUNTIME_SA = cfg.get("sa", "searchpromo_smartfarm_rukouka")
    RUNTIME_ZID = zid
    RUNTIME_HAR_DIR = os.path.abspath(account_dir)
    RUNTIME_LABEL = cfg.get("label", "") or os.path.basename(os.path.normpath(account_dir))

    # 加载自定义 UA（如果有）
    custom_ua = cfg.get("user_agent", "").strip()
    if custom_ua:
        # 如果 UA 里有 Talos，就同时设置两个；否则只设置 WEB，TALOS 自动加 Talos 后缀
        RUNTIME_USER_AGENT_WEB = custom_ua
        if "Talos" in custom_ua:
            RUNTIME_USER_AGENT_TALOS = custom_ua
        else:
            # 自动生成 Talos 版本：去掉末尾可能的 NABar/themeUA，加 Talos/1.8.14
            base = custom_ua.split(" NABar")[0].split(" themeUA")[0]
            RUNTIME_USER_AGENT_TALOS = f"{base} Talos/1.8.14"
    else:
        RUNTIME_USER_AGENT_WEB = None
        RUNTIME_USER_AGENT_TALOS = None


def list_account_dirs(root):
    """枚举 root/ 下含 account.json 的子目录。"""
    if not os.path.isdir(root):
        return []
    out = []
    for name in sorted(os.listdir(root)):
        sub = os.path.join(root, name)
        if os.path.isdir(sub) and os.path.exists(os.path.join(sub, "account.json")):
            out.append(sub)
    return out


# 优先阶段任务集合：签到 + 偷水（不含浇水，留给菜单 12 的 5891 任务用）
PRIORITY_CHOICES = {"7", "4"}
# 慢任务集合：除优先项之外的全部
SLOW_CHOICES = {"1", "3", "6", "8"}


def parse_menu_choice(choice):
    choices = set()
    if "5" in choice:
        return {"1", "3", "4", "6", "7", "8", "12"}
    if "10" in choice.split(","):
        return set(PRIORITY_CHOICES)
    for c in choice.split(","):
        choices.add(c.strip())
    return choices


def run_session(choices):
    """根据 choices 集合（"1"~"4","6"）执行任务，复用当前 RUNTIME_* 配置。"""
    session = requests.Session()
    label = f"[{RUNTIME_LABEL}] " if RUNTIME_LABEL else ""

    print(f"\n[{ts()}] {label}=== 获取农场主页数据 ===")
    main_data = get_main_data(session)
    if not main_data:
        print(f"{label}获取主页数据失败，请检查 Cookie 和 encodeid")
        return False

    # 自动刷新 encodeid（用响应里的当天有效值覆盖 account.json 里的旧值）
    refresh_encodeid_from_main(main_data)

    idle = main_data.get("idle", {})
    print(f"[{ts()}] {label}挂机水滴: {idle.get('currentWater', '?')}/{idle.get('currentMax', '?')}")
    stolen = main_data.get("mainIP", {}).get("stolen", {})
    print(f"[{ts()}] {label}今日已偷: {stolen.get('finishNum', '?')}/{stolen.get('totalNum', '?')} 次")

    # 从主页数据初始化果树状态（不消耗水滴）。水滴余额只能在做任务时获取。
    level_module = main_data.get("level", {}).get("module_data", {})
    if level_module:
        STATUS["level"] = level_module.get("curLevel")
        STATUS["progress"] = level_module.get("curProgress")
        ld = level_module.get("levelData", {}) or {}
        STATUS["threshold"] = ld.get("threshold")
        STATUS["exchange_cost"] = ld.get("exchangeCost")
        print(status_line(RUNTIME_LABEL))

    if "7" in choices:
        print(f"\n[{ts()}] {label}=== 每日签到 ===")
        do_signin(session)
        time.sleep(1)

        print(f"\n[{ts()}] {label}=== 领取浇水累计阶段奖励 ===")
        collect_water_checkin_reward(session, main_data)
        time.sleep(1)

    if "1" in choices:
        print(f"\n[{ts()}] {label}=== 领取挂机水滴 ===")
        collect_idle(session)
        time.sleep(1)

    if "3" in choices:
        run_tasks(session, main_data)

    if "4" in choices:
        print(f"\n[{ts()}] {label}=== 偷水滴 ===")
        do_steal(session, main_data)

    if "2" in choices or "6" in choices:
        run_chain_tasks(session)

    if "12" in choices:
        print(f"\n[{ts()}] {label}=== 庄园三连任务 ===")
        do_farm_sub_pipeline(session, main_data)

    if "8" in choices:
        print(f"\n[{ts()}] {label}=== 浇水 ===")
        do_water_all(session, main_data)

    print(f"\n[{ts()}] {label}=== 全部任务执行完毕 ===")
    print(f"[{ts()}] {label}最终资产刷新:")
    refresh_asset(session, "task")
    return True


# ===== 主流程 =====
def resolve_account_dirs(accounts_dir, names=None):
    """根据传入的账号名列表（如 ['A', 'B']）解析出对应的账号目录。
    names 为空时返回 accounts_dir 下全部账号目录。"""
    all_dirs = list_account_dirs(accounts_dir)
    if not names:
        return all_dirs
    by_name = {os.path.basename(d): d for d in all_dirs}
    out = []
    missing = []
    for n in names:
        n = n.strip()
        if not n:
            continue
        if n in by_name:
            out.append(by_name[n])
        else:
            missing.append(n)
    if missing:
        print(f"[{ts()}] 警告：找不到这些账号目录：{missing}（已知: {list(by_name)}）")
    return out


def run_all_accounts(accounts_dir, choices, names=None):
    """批量跑账号。names 为 None/空则跑所有；否则只跑指定名字。"""
    dirs = resolve_account_dirs(accounts_dir, names)
    if not dirs:
        print(f"没有可跑的账号（accounts_dir={accounts_dir}, names={names}）")
        return False
    print(f"将跑 {len(dirs)} 个账号: {[os.path.basename(d) for d in dirs]}")
    for d in dirs:
        print("\n" + "#" * 60)
        print(f"# 账号 {os.path.basename(d)}")
        print("#" * 60)
        try:
            load_account_dir(d)
            reset_status()  # 每个账号开始前重置状态缓存
        except Exception as e:
            print(f"[{ts()}] 加载账号 {d} 失败: {e}")
            continue
        try:
            run_session(choices)
        except Exception as e:
            print(f"[{ts()}] [{RUNTIME_LABEL}] 运行异常: {e}")
        time.sleep(2)
    return True


def run_two_phase(accounts_dir, names=None, slow_choices=None):
    """两阶段批量执行：
    阶段 1（优先）：所有账号依次只跑 签到 + 领前一天浇水奖励 + 偷水
    阶段 2（慢任务）：所有账号依次跑剩余任务（默认 1,3,6,8 = 挂机/答题/连环/浇水）
    Why: 签到/领奖晚了水会被偷，偷水晚了别人也偷光了。优先把水拿稳后再慢慢做耗时任务。
    """
    if slow_choices is None:
        slow_choices = set(SLOW_CHOICES)

    print(f"\n[{ts()}] ========== 阶段 1：优先抢救（签到 + 领奖 + 偷水）==========")
    ok1 = run_all_accounts(accounts_dir, set(PRIORITY_CHOICES), names=names)

    if slow_choices:
        print(f"\n[{ts()}] ========== 阶段 2：慢任务（{sorted(slow_choices)}） ==========")
        ok2 = run_all_accounts(accounts_dir, slow_choices, names=names)
        return ok1 and ok2
    return ok1


def parse_hhmm(text):
    """解析 'HH:MM' 字符串为 (hour, minute)，失败返回 None。"""
    text = (text or "").strip()
    if not text:
        return None
    parts = text.split(":")
    if len(parts) != 2:
        return None
    try:
        h, m = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return (h, m)


def parse_hhmm_list(text):
    """解析 'HH:MM,HH:MM,...' 多个时间点。空或全无效返回空列表。"""
    if not text:
        return []
    times = []
    for part in str(text).split(","):
        hm = parse_hhmm(part)
        if hm:
            times.append(hm)
    return times


def seconds_until(hour, minute, now=None):
    """计算从现在到「下一次出现 HH:MM」的秒数。已过则跳到明天。"""
    now = now or datetime.datetime.now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += datetime.timedelta(days=1)
    return int((target - now).total_seconds()), target


def _next_target_from_list(hhmm_list, now=None):
    """从 hhmm_list 中找下一次最近的时间点。返回 (target_datetime, hour, minute)。"""
    now = now or datetime.datetime.now()
    candidates = []
    for h, m in hhmm_list:
        target = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if target <= now:
            target += datetime.timedelta(days=1)
        candidates.append((target, h, m))
    candidates.sort(key=lambda x: x[0])
    return candidates[0]


def run_scheduled_loop(hhmm_list, accounts_dir, names=None, mode="full"):
    """每天 hhmm_list 里的每个时间点都跑一次任务。
    hhmm_list: [(h, m), ...] 一个或多个时间点，按时间顺序循环触发。
    mode:
      - "full": 全部任务（菜单 5）
      - "priority": 只跑签到 + 领奖 + 偷水（PRIORITY_CHOICES）
      - "two_phase": 先所有账号优先 pass，再所有账号慢任务（推荐凌晨用）
      - "garden": 庄园三连任务（菜单 12）
    names 为 None/空则跑全部账号。Ctrl+C 可以中断。"""
    mode_label = {
        "full": "全部任务",
        "priority": "优先任务（签到+领奖+偷水）",
        "two_phase": "两阶段（先优先后慢任务）",
        "garden": "庄园三连任务（菜单 12）",
    }.get(mode, mode)
    scope = f"账号 {names}" if names else "全部账号"
    times_str = ", ".join(f"{h:02d}:{m:02d}" for h, m in hhmm_list)
    print(
        f"[{ts()}] 定时模式启动：每天 {times_str} 自动跑 {mode_label}（{scope}），按 Ctrl+C 退出"
    )
    while True:
        target, h, m = _next_target_from_list(hhmm_list)
        secs = int((target - datetime.datetime.now()).total_seconds())
        target_str = target.strftime("%Y-%m-%d %H:%M:%S")
        print(f"[{ts()}] 下次执行: {target_str}（{secs} 秒后，约 {secs/3600:.2f} 小时）")
        try:
            while True:
                remaining = (target - datetime.datetime.now()).total_seconds()
                if remaining <= 0:
                    break
                time.sleep(min(60, remaining))
        except KeyboardInterrupt:
            print(f"\n[{ts()}] 已收到 Ctrl+C，定时模式退出")
            return

        print(f"\n[{ts()}] === 到点啦（{h:02d}:{m:02d}），开始跑 {scope} {mode_label} ===")
        try:
            if mode == "two_phase":
                run_two_phase(accounts_dir, names=names)
            elif mode == "priority":
                run_all_accounts(accounts_dir, set(PRIORITY_CHOICES), names=names)
            elif mode == "garden":
                run_all_accounts(accounts_dir, {"12"}, names=names)
            else:
                run_all_accounts(accounts_dir, parse_menu_choice("5"), names=names)
        except KeyboardInterrupt:
            print(f"\n[{ts()}] 任务执行被 Ctrl+C 中断，退出定时模式")
            return
        except Exception as e:
            print(f"[{ts()}] 本轮执行异常: {e}（继续等待下次）")
        time.sleep(60)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--account", help="单账号目录，包含 account.json 和该账号的 HAR")
    parser.add_argument("--multi", action="store_true", help="批量跑 accounts/ 下所有账号")
    parser.add_argument("--accounts-dir", default="accounts", help="多账号根目录，默认 accounts")
    parser.add_argument(
        "--accounts",
        default="",
        help="指定要跑的账号目录名（accounts/ 下的子目录名），多个用逗号分隔，如 A 或 A,B。不传 = 全部账号。",
    )
    parser.add_argument(
        "--choice",
        default="",
        help='任务选项，如 "1,2,3,4,6" 或 "5"（全部）；不填则交互询问',
    )
    parser.add_argument(
        "--schedule",
        default="",
        help='定时模式，HH:MM 或多个时间逗号分隔（如 10:00,18:00,23:00），每天该时间自动跑任务。',
    )
    parser.add_argument(
        "--schedule-mode",
        default="two_phase",
        choices=["full", "priority", "two_phase", "garden"],
        help='定时执行模式：full=全部任务（菜单 5）；priority=签到+领奖+偷水；two_phase=先优先 pass 再慢任务（默认）；garden=庄园三连任务（菜单 12）',
    )
    parser.add_argument(
        "--priority",
        action="store_true",
        help="立即批量跑所有账号的「优先任务」（签到+领奖+偷水），跑完即退出。常用于凌晨抢救。",
    )
    parser.add_argument(
        "--two-phase",
        action="store_true",
        help="立即批量两阶段执行：所有账号先跑优先任务，再跑慢任务。",
    )
    args = parser.parse_args()

    # 解析 --accounts，得到要跑的账号名字列表（None 表示全部）
    names = None
    if args.accounts:
        names = [s.strip() for s in args.accounts.split(",") if s.strip()]

    # 命令行直接 --priority：批量跑优先任务即退
    if args.priority:
        run_all_accounts(args.accounts_dir, set(PRIORITY_CHOICES), names=names)
        return

    # 命令行直接 --two-phase：两阶段执行即退
    if args.two_phase:
        run_two_phase(args.accounts_dir, names=names)
        return

    # 命令行直接 --schedule 指定时间（支持多个：10:00,18:00,23:00）
    if args.schedule:
        hhmm_list = parse_hhmm_list(args.schedule)
        if not hhmm_list:
            print(f"--schedule 时间格式错误：{args.schedule!r}，请用 HH:MM 或多个用逗号分隔（如 10:00,18:00,23:00）")
            return
        run_scheduled_loop(hhmm_list, args.accounts_dir, names=names, mode=args.schedule_mode)
        return

    menu_text = (
        "选择要执行的操作（可多选，用逗号分隔）：\n"
        "  1. 领取挂机水滴\n"
        "  2. 执行阅读/搜索任务（与 6 等价）\n"
        "  3. 执行答题任务\n"
        "  4. 偷水滴（最多10次）\n"
        "  5. 全部执行（1+3+4+6+7+8+12）\n"
        "  6. 连环任务（小说15+资讯10+景点20+知识30+搜索5+大水滴搜索5）\n"
        "  7. 每日签到\n"
        "  8. 浇水（消耗水滴换树苗成长进度）\n"
        "  9. 定时模式（每天某时刻自动跑，可选 full/priority/two_phase）\n"
        " 10. 优先任务（签到+领3520/3522+偷水+浇水，凌晨抢救用）\n"
        " 11. 两阶段批量（所有账号先跑优先 pass，再跑慢任务）\n"
        " 12. 庄园三连任务（farm_sub：领奖+种植，含 meal/harvest/question）"
    )

    # 多账号 / 指定账号路径模式：先决定 choices，再循环跑
    if args.account or args.multi:
        if args.choice:
            choices = parse_menu_choice(args.choice)
        else:
            print(menu_text)
            raw_choice = input("请输入选项: ").strip()
            # 选 10 → 立即跑优先任务
            if raw_choice == "10":
                if args.multi:
                    run_all_accounts(args.accounts_dir, set(PRIORITY_CHOICES), names=names)
                else:
                    load_account_dir(args.account)
                    reset_status()
                    run_session(set(PRIORITY_CHOICES))
                return
            # 选 11 → 立即两阶段（仅多账号有意义）
            if raw_choice == "11":
                if not args.multi:
                    print("两阶段模式只在 --multi 下有意义，请改用 --multi")
                    return
                run_two_phase(args.accounts_dir, names=names)
                return
            # 选 9 → 进入定时模式
            if raw_choice == "9":
                hhmm_list = []
                while not hhmm_list:
                    raw_t = input("请输入每天执行时间（HH:MM，多个用逗号，如 10:00,18:00,23:00）: ")
                    hhmm_list = parse_hhmm_list(raw_t)
                    if not hhmm_list:
                        print("格式错误，请重新输入")
                mode = input("定时模式 [1=两阶段(默认)/2=全部/3=仅优先/4=庄园三连]: ").strip() or "1"
                mode_map = {"1": "two_phase", "2": "full", "3": "priority", "4": "garden"}
                sched_mode = mode_map.get(mode, "two_phase")
                if names is None:
                    all_names = [os.path.basename(d) for d in list_account_dirs(args.accounts_dir)]
                    print(f"可选账号: {all_names}")
                    raw_names = input(
                        "请输入要跑的账号名（逗号分隔，回车=全部）: "
                    ).strip()
                    if raw_names:
                        names = [s.strip() for s in raw_names.split(",") if s.strip()]
                run_scheduled_loop(hhmm_list, args.accounts_dir, names=names, mode=sched_mode)
                return
            choices = parse_menu_choice(raw_choice)

    if args.multi:
        run_all_accounts(args.accounts_dir, choices, names=names)
        return

    if args.account:
        load_account_dir(args.account)
        reset_status()  # 单账号模式也重置状态
        run_session(choices)
        return

    # 交互模式（兼容老用法）
    while not prompt_fields():
        pass

    print()
    print(menu_text)
    raw_choice = input("请输入选项: ").strip()
    if raw_choice == "9":
        hhmm_list = []
        while not hhmm_list:
            raw_t = input("请输入每天执行时间（HH:MM，多个用逗号，如 10:00,18:00,23:00）: ")
            hhmm_list = parse_hhmm_list(raw_t)
            if not hhmm_list:
                print("格式错误，请重新输入")
        mode = input("定时模式 [1=两阶段(默认)/2=全部/3=仅优先/4=庄园三连]: ").strip() or "1"
        mode_map = {"1": "two_phase", "2": "full", "3": "priority", "4": "garden"}
        sched_mode = mode_map.get(mode, "two_phase")
        all_names = [os.path.basename(d) for d in list_account_dirs(args.accounts_dir)]
        if all_names:
            print(f"可选账号: {all_names}")
            raw_names = input("请输入要跑的账号名（逗号分隔，回车=全部）: ").strip()
            if raw_names:
                names = [s.strip() for s in raw_names.split(",") if s.strip()]
        run_scheduled_loop(hhmm_list, args.accounts_dir, names=names, mode=sched_mode)
        return
    if raw_choice == "10":
        reset_status()
        run_session(set(PRIORITY_CHOICES))
        return
    if raw_choice == "11":
        print("两阶段模式只在多账号下有意义，请用 --multi 模式")
        return
    choices = parse_menu_choice(raw_choice)
    reset_status()  # 交互模式也重置状态
    run_session(choices)


if __name__ == "__main__":
    main()
