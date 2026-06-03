# 如何从真机获取 ZID

## 为什么需要独立的 ZID？

**ZID 是百度的设备指纹标识**，用于识别设备唯一性。

**之前的问题**：
- 所有 12 个账号共用同一个硬编码的 ZID
- 百度看到：同一设备短时间内登录 12 个账号做相同任务
- 结果：**100% 确定是脚本批量操作** → 所有账号一起被封

**现在的要求**：
- 每个账号必须有独立的 ZID（从真机抓包获取）
- 不同的 ZID = 不同的设备 = 降低批量操作特征

---

## 方法 1：使用 Charles/Fiddler 抓包（推荐）

### 准备工作
1. 电脑安装抓包工具：
   - **Charles**（Mac/Windows）：https://www.charlesproxy.com/
   - **Fiddler**（Windows）：https://www.telerik.com/fiddler

2. 手机和电脑连接同一 WiFi

3. 配置手机代理：
   - 手机 WiFi 设置 → 代理 → 手动
   - 服务器：电脑的 IP 地址
   - 端口：8888（Charles）或 8866（Fiddler）

4. 安装证书（抓 HTTPS 必须）：
   - Charles：Help → SSL Proxying → Install Charles Root Certificate on a Mobile Device
   - Fiddler：Tools → Options → HTTPS → Export Root Certificate

### 抓包步骤
1. 打开抓包工具，开始监听

2. 手机打开百度 App，登录要抓包的账号

3. 进入百度农场（搜索"百度农场"或从活动入口进入）

4. 在抓包工具里找到任意一个发往 `se-act.baidu.com` 的请求

5. 查看请求参数，找到 `zid` 字段：
   ```
   https://se-act.baidu.com/farm/maincardapi?actid=3483&encodeid=xxx&zid=3zNP7KfJx5JuxUn8RoO1SbLRUBqILJvHHACSDhetcL8zoO_Ns1fcObmdPDG3E6oO0GIT-ScYFY_hb0J_dM3eFkg&...
   ```

6. 复制 `zid` 的值（88 字符的 base64 字符串）

---

## 方法 2：使用 HTTP Catcher（iOS 推荐）

### 准备工作
1. App Store 下载 **HTTP Catcher**（付费，但很好用）

2. 打开 HTTP Catcher，点击"开始抓包"

3. 按提示安装 VPN 配置文件和证书

### 抓包步骤
1. HTTP Catcher 开始抓包

2. 切换到百度 App，登录要抓包的账号

3. 进入百度农场

4. 回到 HTTP Catcher，停止抓包

5. 找到任意一个 `se-act.baidu.com` 的请求

6. 查看请求详情 → Query Parameters → 找到 `zid`

7. 长按复制 `zid` 的值

---

## 方法 3：使用 Packet Capture（Android 推荐）

### 准备工作
1. Google Play 下载 **Packet Capture**（免费）

2. 打开 Packet Capture，授予 VPN 权限

### 抓包步骤
1. Packet Capture 点击"开始"

2. 切换到百度 App，登录要抓包的账号

3. 进入百度农场

4. 回到 Packet Capture，停止抓包

5. 找到 `se-act.baidu.com` 的请求

6. 查看请求详情，找到 `zid` 参数

7. 复制 `zid` 的值

---

## 将 ZID 添加到配置文件

假设你抓到的 ZID 是：
```
3zNP7KfJx5JuxUn8RoO1SbLRUBqILJvHHACSDhetcL8zoO_Ns1fcObmdPDG3E6oO0GIT-ScYFY_hb0J_dM3eFkg
```

编辑对应账号的 `account.json`（如 `accounts/A/account.json`）：

```json
{
  "cookie": "BAIDUID=xxx; BDUSS=xxx; ...",
  "encodeid": "310iq2xxx",
  "zid": "3zNP7KfJx5JuxUn8RoO1SbLRUBqILJvHHACSDhetcL8zoO_Ns1fcObmdPDG3E6oO0GIT-ScYFY_hb0J_dM3eFkg",
  "label": "A"
}
```

**重要**：
- `zid` 字段必须添加，否则脚本会报错
- 每个账号的 ZID 必须不同（从各自的真机抓包获取）
- ZID 是 88 字符的 base64 字符串

---

## 批量处理 12 个账号

**建议顺序**：
1. 先处理 1-2 个最重要的账号，测试是否恢复正常
2. 如果恢复，再处理其他账号
3. 每个账号抓包时：
   - 真机登录该账号
   - 抓包获取 ZID
   - 添加到对应的 `account.json`
   - 测试该账号是否能正常运行

**注意事项**：
- 不要在同一台手机上快速切换账号抓包（会被识别为批量操作）
- 建议分散到不同时间段抓包（如每天抓 2-3 个）
- 如果有多台手机，可以同时抓包（每台手机一个账号）

---

## 验证 ZID 是否生效

添加 ZID 后，运行脚本测试：

```bash
python -X utf8 farm_tasks.py --account accounts/A --choice 7
```

**成功标志**：
- 不再报错"缺少 zid 字段"
- 签到成功
- 主页返回水滴余额（不再是 `水滴=?`）

**如果仍然被风控**：
- 说明账号已经被百度标记，需要养号 1-2 周洗白
- 或者这个 ZID 也被标记了（换个手机重新抓）

---

## 常见问题

### Q1: 抓不到 HTTPS 请求？
A: 确保已安装证书，并在抓包工具里启用 SSL Proxying（Charles）或 HTTPS 解密（Fiddler）

### Q2: 找不到 `zid` 参数？
A: 确保抓的是 `se-act.baidu.com` 域名的请求，不是其他域名

### Q3: ZID 会过期吗？
A: ZID 是设备指纹，理论上不会过期。但如果：
- 手机重装系统
- 百度 App 重装
- 清除 App 数据
可能会导致 ZID 变化，需要重新抓包

### Q4: 可以用模拟器抓包吗？
A: 不推荐。模拟器的设备指纹容易被识别为异常设备，可能导致 ZID 被标记

### Q5: 12 个账号都要抓包太麻烦了，能不能只抓 1 个？
A: 不行。共用 ZID 就是导致所有账号被封的原因。必须每个账号独立抓包。

---

## 总结

**核心原则**：
- 每个账号 = 独立的设备指纹（CUID + ZID + UA）
- 不要共用任何设备标识
- 不要短时间内批量操作

**投入产出比**：
- 如果你有 12 个账号，抓包需要 1-2 小时
- 但这是恢复账号的唯一办法
- 如果不想花时间，建议只保留 1-2 个最重要的账号

