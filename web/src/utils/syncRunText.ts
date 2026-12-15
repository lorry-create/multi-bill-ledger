import type { SyncRunItem } from "../api/sync";

// Keep both the current-run card and history on the same fixed copy. Native
// collector messages may include local paths, account names or window titles.
const WECHAT_INIT = "微信采集组件初始化超时。请保持 Windows 已解锁后重试。";
const WECHAT_OCR_INIT = "微信账单识别组件初始化超时。请重试，或使用文件导入。";
const hints = new Map(Object.entries({
  LOCAL_AGENT_DESKTOP_UNAVAILABLE: "请在已登录、未锁屏的 Windows 桌面双击 start_all.bat，不能通过云端启动电脑应用。",
  LOCAL_AGENT_DEPS_MISSING: "桌面采集组件未安装完整，请重新运行 start_all.bat。",
  LOCAL_AGENT_INSTALL_FAILED: "未能安装桌面采集组件。请检查网络后重试，或使用备用文件导入。",
  NON_INTERACTIVE_SESSION: "请解锁 Windows 桌面，从桌面双击 start_all.bat 后再试。",
  WECHAT_AUTO_DEPS_MISSING: "缺少 Windows 微信采集组件，请在本机重新运行 start_all.bat。",
  WECHAT_WINDOW_TIMEOUT: "查找电脑微信窗口超时。请解锁桌面并保持已登录的微信窗口可见。",
  WECHAT_COLLECT_TIMEOUT: "微信查找或保存账单超时。请把「微信支付」会话切到前台，确认目标账单可见后重试。",
  WECHAT_COLLECTOR_FAILED: "微信采集组件未能完成。请先检查电脑微信窗口，再重试或使用备用文件导入。",
  WECHAT_COLLECT_CANCELLED: "本机助手已停止，微信采集已取消。",
  WECHAT_SAVE_DIALOG_TIMEOUT: "没有等到保存窗口。请检查电脑微信是否要求二次确认，或重新申请有效的账单。",
  WECHAT_FILE_SAVE_FAILED: "没有保存到账单文件。请检查微信下载提示或使用备用文件导入。",
  WECHAT_NOT_LOGGED_IN: "请先在这台电脑登录微信并打开微信主窗口。",
  WECHAT_PAY_CHAT_NOT_FOUND: "请在电脑微信中打开「微信支付」会话，保持窗口可见。",
  WECHAT_BILL_PERIOD_NOT_FOUND: "没找到当月的「账单流水文件」。请核对月份；如尚未收到，先在手机微信申请该月账单。",
  WECHAT_BILL_PERIOD_MISMATCH: "微信账单文件的日期范围与本次账期不符，请核对后重试。",
  WECHAT_BILL_FILE_REQUIRED: "按账期同步微信只接受该月的账单流水文件。",
  WECHAT_NAVIGATION_INTERRUPTED: "微信窗口被打断。请保持电脑解锁，采集时不要切换窗口。",
  ALIPAY_BROWSER_MISSING: "未找到可用浏览器。请安装 Edge 或 Chrome，或运行 start_all.bat --install-browser。",
  ALIPAY_BROWSER_LAUNCH_FAILED: "浏览器未能打开。请检查 Edge 或 Chrome 能否正常启动，并保持桌面解锁。",
  ALIPAY_LOGIN_TIMEOUT: "扫码登录超时。重新获取后，请在支付宝官方页面完成登录。",
  ALIPAY_PERIOD_NOT_VERIFIED: "支付宝页面的账期与选择不符，未导出。请核对月份再试。",
  ALIPAY_DOWNLOAD_TIMEOUT: "未收到下载文件。请留意支付宝页面是否需要补充验证。",
  ALIPAY_EXPORT_FAILED: "没能导出支付宝账单。请检查官方页面提示后重试，或使用备用文件导入。",
  SYNC_RUN_TIMEOUT: "采集超时。请检查助手和平台登录状态，再重新获取。",
}));

export function syncErrorHint(code?: string | null, legacyMessage?: string | null) {
  if (code === "WECHAT_OCR_INIT_TIMEOUT") return WECHAT_OCR_INIT;
  if (code === "WECHAT_INIT_TIMEOUT") {
    // Previous versions reused the INIT code for OCR. Match only the exact old copy.
    return legacyMessage === WECHAT_OCR_INIT ? WECHAT_OCR_INIT : WECHAT_INIT;
  }
  return hints.get(code ?? "");
}

const wechatStages = new Set([
  "正在检查 Windows 桌面并初始化微信采集组件…",
  "正在查找已登录的电脑版微信窗口…",
  "正在初始化微信账单识别组件…",
  "正在定位 PC 微信「微信支付」账单流水文件卡片…",
  "请将电脑版微信切到前台，助手确认窗口后继续。",
  "正在搜索「微信支付」服务号…",
  "最新消息没有账单文件，正在向上查找微信支付历史…",
  "已定位「账单流水文件 → 查看详情」，正在点击下载…",
  "正在自动保存微信账单 XLSX 文件…",
  "已保存微信账单，正在上传归账…",
]);

export function syncRunText(task?: SyncRunItem) {
  if (!task) return "";
  switch (task.status) {
    case "queued": return task.browser_upload ? "已提交，等待解析。" : "已提交，等待桌面助手接收。";
    case "waiting_login": return task.source === "alipay"
      ? "等待你在支付宝官方页面扫码或验证，完成后将继续采集。"
      : "请在电脑微信中完成登录或验证。";
    case "running":
      if (task.browser_upload || task.source === "bank") return "正在处理账单文件。";
      if (task.source === "alipay") return "正在获取支付宝账单。如页面要求扫码或下载验证，请本人完成。";
      return task.message && wechatStages.has(task.message) ? task.message : "微信采集进行中，请保持微信窗口可见。";
    case "failed":
      return syncErrorHint(task.error_code, task.message) ||
        (task.import_batch_id ? "处理未完成，请打开批次检查。" : "处理未完成，可检查平台与本机助手状态，或使用备用文件导入。");
    case "needs_review": return task.import_batch_id ? "已导入，待核对，尚未入账。" : "待核对，暂未返回批次，请查看历史。";
    case "completed": return task.imported_count > 0 ? `已入账 ${task.imported_count} 笔。` : "处理结束，无新增入账。";
    default: return "请查看同步历史确认结果。";
  }
}
