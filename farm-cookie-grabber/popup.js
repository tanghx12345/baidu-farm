// 百度农场关键 cookie 白名单。BDUSS / BAIDUID 是核心登录态；
// STOKEN / PTOKEN / SAVEUSERID / UBI / H_WISE_SIDS / BDPASSGATE 等是辅助态。
// 这里只过滤明显无关的（统计/埋点类），其他都带上以贴近真实浏览器请求。
const SKIP_PREFIXES = [
  "BAIDU_DUP_lcr",  // 广告点击流，无关
  "WLS_",            // 弱登录/统计
  "_DUP_",
];

function isUselessCookie(name) {
  if (!name) return true;
  for (const p of SKIP_PREFIXES) {
    if (name.startsWith(p)) return true;
  }
  return false;
}

async function grabCookies() {
  // 取 .baidu.com 域所有 cookie（包含 m.baidu.com / passport / wappass 等子域）
  const cookies = await chrome.cookies.getAll({ domain: ".baidu.com" });
  if (!cookies || cookies.length === 0) return { cookieStr: "", count: 0, hasBduss: false };

  const filtered = cookies.filter(c => !isUselessCookie(c.name));
  const cookieStr = filtered.map(c => `${c.name}=${c.value}`).join("; ");
  const hasBduss = filtered.some(c => c.name === "BDUSS");
  const hasBaiduid = filtered.some(c => c.name === "BAIDUID");
  const hasCuid = filtered.some(c => c.name === "BAIDUCUID");
  return { cookieStr, count: filtered.length, hasBduss, hasBaiduid, hasCuid };
}

// 拿当前活动标签页的 UA（这样如果你在 DevTools 切了移动端模拟，能拿到移动端 UA）。
// 如果拿不到（比如 popup 打开时 activeTab 是 chrome:// 页），就退到 popup 自己的 UA。
async function grabUserAgent() {
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !tab.id || (tab.url || "").startsWith("chrome")) {
      return navigator.userAgent;
    }
    const results = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => navigator.userAgent,
    });
    return (results && results[0] && results[0].result) || navigator.userAgent;
  } catch (e) {
    return navigator.userAgent;
  }
}

let lastJsonText = "";
let lastFilename = "account.json";

function setStatus(text, cls) {
  const el = document.getElementById("status");
  el.textContent = text;
  el.className = "status " + (cls || "");
}

document.getElementById("grab").addEventListener("click", async () => {
  setStatus("抓取中...", "");
  const label = (document.getElementById("label").value || "X").trim() || "X";
  const { cookieStr, count, hasBduss, hasBaiduid, hasCuid } = await grabCookies();
  const ua = await grabUserAgent();

  if (!cookieStr) {
    setStatus("没拿到任何 .baidu.com cookie。请先在当前浏览器登录 baidu.com 再试。", "warn");
    document.getElementById("output").textContent = "(空)";
    return;
  }

  const obj = {
    cookie: cookieStr,
    encodeid: "",
    label: label,
    user_agent: ua,
  };
  const jsonText = JSON.stringify(obj, null, 2);
  lastJsonText = jsonText;
  lastFilename = "account.json";
  document.getElementById("output").textContent = jsonText;
  document.getElementById("copy").disabled = false;
  document.getElementById("download").disabled = false;

  let msg = `抓取成功：共 ${count} 个 cookie。`;
  if (!hasBduss) msg += " ⚠️ 没找到 BDUSS（请确认已登录百度账号）。";
  if (!hasBaiduid) msg += " ⚠️ 没找到 BAIDUID。";
  if (!hasCuid) msg += " ⚠️ 没找到 BAIDUCUID（农场会报 lost cuid！请先访问一次 m.baidu.com 再抓）。";
  const allOk = hasBduss && hasBaiduid && hasCuid;
  setStatus(msg, allOk ? "ok" : "warn");
});

document.getElementById("copy").addEventListener("click", async () => {
  if (!lastJsonText) return;
  try {
    await navigator.clipboard.writeText(lastJsonText);
    setStatus("已复制到剪贴板。直接粘贴到 accounts/" + (document.getElementById("label").value || "X") + "/account.json", "ok");
  } catch (e) {
    setStatus("复制失败: " + e.message, "warn");
  }
});

document.getElementById("download").addEventListener("click", () => {
  if (!lastJsonText) return;
  const blob = new Blob([lastJsonText], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = lastFilename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  setStatus("已下载 account.json，请放进 accounts/" + (document.getElementById("label").value || "X") + "/ 目录", "ok");
});
