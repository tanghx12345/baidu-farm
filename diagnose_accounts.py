"""批量诊断百度农场账号健康状态

检查项：
1. cookie 有效性（能否拉到主页）
2. 水滴余额是否显示
3. 签到任务状态
4. 答题任务奖励档位（通过 taskList 里的 prizedata 判断）
5. BAIDUCUID 格式是否合规
"""

import json
import sys
from pathlib import Path

# 复用 farm_tasks.py 的函数
sys.path.insert(0, str(Path(__file__).parent))
import requests
from farm_tasks import load_account_dir, get_main_data, base_params

# 全局变量（会被 load_account_dir 修改）
import farm_tasks
def get_runtime_vars():
    return (
        farm_tasks.RUNTIME_COOKIE,
        farm_tasks.RUNTIME_ENCODEID,
        farm_tasks.RUNTIME_LABEL,
        farm_tasks.RUNTIME_USER_AGENT_WEB,
        farm_tasks.RUNTIME_ZID
    )

def check_cuid_format(cookie):
    """检查 BAIDUCUID 格式"""
    for part in cookie.split("; "):
        if part.startswith("BAIDUCUID="):
            cuid = part.split("=", 1)[1]
            length = len(cuid)
            ends_with_a = cuid.endswith("A")
            valid_charset = all(c in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-" for c in cuid)
            is_valid = length in (57, 69) and ends_with_a and valid_charset
            return {
                "cuid": cuid[:20] + "..." + cuid[-5:] if len(cuid) > 25 else cuid,
                "length": length,
                "ends_with_A": ends_with_a,
                "valid_charset": valid_charset,
                "is_valid": is_valid,
                "issue": None if is_valid else f"长度{length}{'✓' if length in (57,69) else '✗'} 结尾{'A✓' if ends_with_a else cuid[-1]+'✗'}"
            }
    return {"cuid": "缺失", "is_valid": False, "issue": "cookie 里没有 BAIDUCUID"}

def diagnose_account(account_dir):
    """诊断单个账号"""
    account_path = Path(account_dir)
    result = {
        "label": account_path.name,
        "path": str(account_path),
        "cookie_valid": False,
        "main_page_ok": False,
        "point_visible": False,
        "point_value": None,
        "signin_status": None,
        "quiz_reward": None,
        "cuid_check": None,
        "issues": []
    }

    # 加载账号配置
    try:
        load_account_dir(account_dir)  # 这个函数没有返回值，只修改全局变量
        cookie, encodeid, label, ua, zid = get_runtime_vars()

        # 读取 account.json 获取 label
        cfg_path = account_path / "account.json"
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        result["label"] = cfg.get("label", account_path.name)
        result["cookie_valid"] = True
    except Exception as e:
        result["issues"].append(f"配置加载失败: {e}")
        return result

    # 检查 CUID 格式
    result["cuid_check"] = check_cuid_format(cookie)
    if not result["cuid_check"]["is_valid"]:
        result["issues"].append(f"CUID格式异常: {result['cuid_check']['issue']}")

    # 拉取主页
    try:
        session = requests.Session()
        main_data = get_main_data(session)
        result["main_page_ok"] = True

        # 检查水滴余额
        if "point" in main_data:
            result["point_visible"] = True
            result["point_value"] = main_data["point"]
        else:
            result["issues"].append("主页不返回水滴余额（point 字段缺失）")

        # 检查签到任务状态
        task_list = main_data.get("taskList", [])
        for task in task_list:
            if task.get("taskid") == 3483:  # 签到任务
                status = task.get("task_status", -1)
                result["signin_status"] = status
                if status == -1:
                    result["issues"].append("签到任务状态异常 (status=-1)")
                elif status == 3:
                    pass  # 已签到，正常
                break

        # 检查答题任务奖励档位
        for task in task_list:
            if task.get("taskid") == 3532:  # 趣味答题（主）
                prize_data = task.get("prizedata", {})
                prize_conf = prize_data.get("prizeConf", )
                reward = prize_conf.get("value", 0)
                result["quiz_reward"] = reward
                if reward < 100:
                    result["issues"].append(f"答题奖励降级: {reward}水滴/次（正常应≥400）")
                break

    except Exception as e:
        result["issues"].append(f"主页拉取失败: {e}")

    return result

def print_report(results):
    """打印诊断报告"""
    print("\n" + "="*80)
    print("百度农场账号健康诊断报告")
    print("="*80)

    healthy = []
    degraded = []
    broken = []

    for r in results:
        label = r["label"]
        if not r["main_page_ok"]:
            broken.append(label)
            status = "❌ 已失效"
        elif r["issues"]:
            degraded.append(label)
            status = "⚠️  风控降级"
        else:
            healthy.append(label)
            status = "✅ 正常"

        print(f"\n[{label}] {status}")
        print(f"  路径: {r['path']}")

        if r["cuid_check"]:
            cuid_status = "✓" if r["cuid_check"]["is_valid"] else "✗"
            print(f"  CUID: {cuid_status} {r['cuid_check']['cuid']} (长度{r['cuid_check']['length']})")

        if r["main_page_ok"]:
            point_str = f"{r['point_value']}水滴" if r["point_visible"] else "不可见"
            print(f"  水滴余额: {point_str}")

            if r["signin_status"] is not None:
                signin_map = {1: "可签到", 2: "待领取", 3: "已签到", -1: "状态异常"}
                print(f"  签到状态: {signin_map.get(r['signin_status'], r['signin_status'])}")

            if r["quiz_reward"] is not None:
                print(f"  答题奖励: {r['quiz_reward']}水滴/次")

        if r["issues"]:
            print(f"  问题:")
            for issue in r["issues"]:
                print(f"    - {issue}")

    print("\n" + "="*80)
    print(f"统计: 正常{len(healthy)}个 | 降级{len(degraded)}个 | 失效{len(broken)}个")
    if healthy:
        print(f"  正常: {', '.join(healthy)}")
    if degraded:
        print(f"  降级: {', '.join(degraded)}")
    if broken:
        print(f"  失效: {', '.join(broken)}")
    print("="*80 + "\n")

def main():
    accounts_dir = Path(__file__).parent / "accounts"
    if not accounts_dir.exists():
        print(f"错误: accounts 目录不存在: {accounts_dir}")
        return

    # 扫描所有账号目录
    account_dirs = [d for d in accounts_dir.iterdir() if d.is_dir() and (d / "account.json").exists()]
    if not account_dirs:
        print(f"错误: 在 {accounts_dir} 下没找到任何账号")
        return

    print(f"找到 {len(account_dirs)} 个账号，开始诊断...\n")

    results = []
    for account_dir in sorted(account_dirs, key=lambda d: d.name):
        print(f"正在检查 [{account_dir.name}]...", end=" ", flush=True)
        result = diagnose_account(str(account_dir))
        results.append(result)
        print("完成")

    print_report(results)

    # 分析黑号机制
    print("\n" + "="*80)
    print("黑号机制分析")
    print("="*80)
    print("""
百度农场的风控体系（基于逆向分析 + 实测）：

1. **格式校验层**（BAIDUCUID 格式）
   - 检查点: 长度 57/69、结尾 'A'、字符集 [A-Za-z0-9_-]
   - 影响: 格式不合规 → farm_sub 任务（庄园）直接拒绝
   - 绕过: 无法绕过，必须用合规 CUID

2. **设备信任层**（CUID 信任度）
   - 检查点: CUID 是否在百度设备库里（真机 vs 脚本生成）
   - 影响: 新 CUID / 脚本生成 CUID → 奖励降级到 1 水滴
   - 绕过: 理论不可行，CUID 是设备指纹的一部分，服务端有完整设备画像

3. **行为风控层**（操作模式）
   - 检查点: 任务完成速度、时间分布、UA/IP 一致性
   - 影响: 脚本化特征明显 → 任务拒绝 / 奖励降级
   - 绕过: 加随机延迟、模拟真实操作序列（但成本高）

4. **账号信誉层**（历史行为）
   - 检查点: 注册时长、活跃度、是否有真实搜索/浏览记录
   - 影响: 新号 / 纯薅羊毛号 → 前 1-2 周奖励最低档
   - 绕过: 养号（真机正常使用 1-2 周）

**关键发现**（H 账号实测）：
- 替换 CUID 后，格式校验通过（farm_sub 能用）
- 但设备信任丢失，所有任务奖励降到 1 水滴
- 说明百度的风控是**多层联动**，单独绕过一层没用

**结论**：
❌ 无法通过技术手段"跳过黑号获得正常水滴数"
✅ 唯一可行方案：
   1. 用真机重新登录，抓取真实 cookie（包含真实 CUID）
   2. 或者养号 1-2 周洗白（真机正常使用）
   3. 接受现状，黑号只跑低价值任务（签到/挂机）
""")
    print("="*80 + "\n")

if __name__ == "__main__":
    main()
