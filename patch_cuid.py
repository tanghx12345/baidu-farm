"""给缺少 BAIDUCUID 的 account.json 打补丁。

百度农场要求 cookie 里有 BAIDUCUID，但桌面 Chrome 抓不到这个值。
本脚本生成一个尽量像真机格式的 CUID，写进指定账号的 account.json。

CUID 格式（从 8 个真机账号反推）：
- 长度固定 57 或 69
- 末尾必为 'A'（大写）—— 看起来是 base64 编码的 padding 字符
- 字符集用 [A-Za-z0-9_-]（base64-url 字符集）
- 字符分布偏向多用小写字母 + 数字 + `_/-`，大写字母占比 20~30%

实测：脚本随机生成的 CUID 仍可能被服务端做高级风控（base64 解码后内容如果不是合法用户标识就会拒绝高价值活动）。本脚本只是把"明显非法"的格式问题修掉，不能保证完全脱风控——
脱风控更可靠的办法是用真机重新登录拿真实 cookie。
"""

import json
import random
import string
import sys
from pathlib import Path

# base64-url 字符集（百度真机 CUID 实际用的字符集）
ALPHABET = string.ascii_letters + string.digits + "_-"


def gen_cuid(length=57):
    """生成长度为 57 或 69、A 结尾的随机 CUID。
    长度限制：必须 57 或 69（base64 padding 后的两种典型长度）。
    """
    if length not in (57, 69):
        raise ValueError("length 必须是 57 或 69")
    # body 是 length-1 个随机字符 + 末尾 'A'
    body = "".join(random.choice(ALPHABET) for _ in range(length - 1))
    return body + "A"


def patch(account_path, length=57, force=False):
    p = Path(account_path)
    obj = json.loads(p.read_text(encoding="utf-8"))
    cookie = obj.get("cookie", "")
    if "BAIDUCUID=" in cookie and not force:
        print(f"[{p}] 已经有 BAIDUCUID，跳过（用 --force 覆盖）。")
        return
    new_cuid = gen_cuid(length=length)

    # 如果 force 且已存在，则替换原值
    if "BAIDUCUID=" in cookie and force:
        import re
        new_cookie = re.sub(r"BAIDUCUID=[^;]+", f"BAIDUCUID={new_cuid}", cookie)
    else:
        new_cookie = cookie.rstrip("; ").rstrip(";") + f"; BAIDUCUID={new_cuid}"

    obj["cookie"] = new_cookie
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[{p}] 已写入 BAIDUCUID（len={length}）={new_cuid[:30]}...{new_cuid[-5:]}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print("用法: python patch_cuid.py [--force] [--length 57|69] accounts/H/account.json [...]")
        print("  --force    覆盖已存在的 BAIDUCUID")
        print("  --length   长度 57 或 69（默认 57）")
        sys.exit(0)
    force = False
    length = 57
    paths = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--force":
            force = True
            i += 1
        elif a == "--length":
            length = int(args[i + 1])
            i += 2
        else:
            paths.append(a)
            i += 1
    for path in paths:
        patch(path, length=length, force=force)
