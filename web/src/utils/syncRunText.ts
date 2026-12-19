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
  WECHAT_FOREGROUND_TIMEOUT: "微信未切到前台。重新点击获取后，请立即从任务栏切回微信，保持「微信支付」聊天可见。",
  WECHAT_WINDOW_HIDDEN: "微信窗口不可见，请从任务栏恢复微信窗口后重试。",
  WECHAT_CHAT_UNCONFIRMED: "滚动后未能确认会话标题。请打开「微信支付」，让账单卡片完整显示后重试。",
  WECHAT_SCROLL_UNSTABLE: "未能定位最新消息。请在「微信支付」中将目标月的账单卡片滚动至可见位置后重试。",
  WECHAT_SEARCH_TIMEOUT: "查找「微信支付」超时。请先在电脑微信打开官方「微信支付」会话，保持窗口可见后重试。",
  WECHAT_COLLECT_TIMEOUT: "微信查找或保存账单超时。请把「微信支付」会话切到前台，确认目标账单可见后重试。",
  WECHAT_COLLECTOR_FAILED: "微信采集组件未能完成。请先检查电脑微信窗口，再重试或使用备用文件导入。",
  WECHAT_COLLECT_CANCELLED: "本机助手已停止，微信采集已取消。",
  WECHAT_SAVE_DIALOG_TIMEOUT: "没有等到保存窗口。请检查电脑微信是否要求二次确认，或重新申请有效的账单。",
  WECHAT_SAVE_PATH_UNVERIFIED: "无法确认「另存为」中的文件名或路径，助手未点击保存。请取消旧窗口后重新获取。",
  WECHAT_SAVE_CONFLICT: "检测到同名文件。请取消覆盖，保留原文件后重新获取。",
  WECHAT_FILE_SAVE_FAILED: "已提交保存，但未在本次任务目录找到完整文件。请检查微信或 Windows 的保存提示。",
  WECHAT_NOT_LOGGED_IN: "请先在这台电脑登录微信并打开微信主窗口。",
  WECHAT_PAY_CHAT_NOT_FOUND: "未能确认会话。请先退出「搜一搜」，从电脑微信聊天列表打开「微信支付」后重试。",
  WECHAT_BILL_PERIOD_NOT_FOUND: "没找到当月可核对的完整卡片。请确认「账单范围」覆盖所选月份，并让「查看详情」露出底部菜单。",
  WECHAT_BILL_PERIOD_MISMATCH: "无法确认文件完整覆盖所选月份，未上传。请核对起止日期后重试。",
  WECHAT_MONTH_EMPTY: "所选月份没有交易，未上传其他月份的记录。",
  WECHAT_MONTH_READ_FAILED: "无法读取微信表格，未上传。请确认文件能正常打开，或使用文件导入。",
  WECHAT_BILL_FILE_REQUIRED: "按账期同步微信只接受该月的账单流水文件。",
  WECHAT_NAVIGATION_INTERRUPTED: "微信窗口被打断。请保持电脑解锁，采集时不要切换窗口。",
  ALIPAY_BROWSER_MISSING: "未找到可用浏览器。请安装 Edge 或 Chrome，或运行 start_all.bat --install-browser。",
  ALIPAY_BROWSER_LAUNCH_FAILED: "浏览器未能打开。请检查 Edge 或 Chrome 能否正常启动，并保持桌面解锁。",
  ALIPAY_LOGIN_TIMEOUT: "扫码登录超时。重新获取后，请在支付宝官方页面完成登录。",
  ALIPAY_PERIOD_NOT_VERIFIED: "支付宝页面的账期与选择不符，未导出。请核对月份再试。",
  SYNC_MONTHS_INVALID: "请选择 1 至 3 个连续月份，结束月份不得早于开始月份或晚于当前月。",
  SYNC_MONTHLY_QUEUE_REPLACED: "旧版的逐月任务已停止。请重新选择起止月份发起一次采集。",
  ALIPAY_RANGE_FILE_COUNT: "支付宝返回了多份账单。请核对日期后在官方页面下载，再通过备用入口导入。",
  ALIPAY_DOWNLOAD_TIMEOUT: "未收到下载文件。请留意支付宝页面是否需要补充验证。",
  ALIPAY_DOWNLOAD_INCOMPLETE: "支付宝下载已开始，但浏览器未完成保存。请查看浏览器下载记录。",
  ALIPAY_EXPORT_FAILED: "没能导出支付宝账单。请检查官方页面提示后重试，或使用备用文件导入。",
  PINGAN_ACCOUNT_INVALID: "请选择已启用且填写尾号的平安借记卡。",
  PINGAN_ACCOUNT_MISMATCH: "卡尾号与归账账户不一致。请选定同一张卡后重试。",
  PINGAN_PERIOD_INVALID: "无法核对账期或流水日期。请在网银按所选月份重新查询。",
  PINGAN_RESULT_NOT_VERIFIED: "未能核对银行页面的卡尾号和查询账期。可从官方页面保存文件后手动导入。",
  PINGAN_DOWNLOAD_TIMEOUT: "未等到文件。请在官方网银完成验证或点击下载。",
  PINGAN_WINDOW_CLOSED: "平安网银窗口已关闭。",
  PINGAN_BROWSER_MISSING: "未找到浏览器，请安装 Edge 或 Chrome。",
  PINGAN_BROWSER_FAILED: "未能打开平安网银窗口，请检查浏览器和网络。",
  PINGAN_FILE_UNSUPPORTED: "本机采集支持 CSV 或 XLSX。旧版 XLS 可另存后手动导入。",
  PINGAN_FILE_UNREADABLE: "无法读取交易明细表，请核对文件后重试或手动导入。",
  PINGAN_FILE_TOO_MANY_ROWS: "文件超过 500 笔，请分段导出后手动导入。",
  PINGAN_MONTH_EMPTY: "该文件没有可入账交易。",
  PINGAN_DOWNLOAD_FAILED: "下载未完整保存，请检查官方网银下载提示。",
  PINGAN_CANCELLED: "本机助手已停止，采集已取消。",
  UNSUPPORTED_TEMPLATE: "未能识别账单表头或文件格式。请查看批次中的格式提示。",
  INVALID_FILE: "无法读取账单文件。请查看批次中的编码或文件格式提示。",
  TOO_MANY_ROWS: "单次最多处理 500 笔交易。请按较短日期范围分别导出，再分批导入。",
  BATCH_TIMEOUT: "账单解析超时。请打开原批次，点击「重试处理」。",
  BATCH_INTERRUPTED: "账单处理被中断。请打开原批次，点击「重试处理」。",
  BATCH_EXPIRED: "原批次已过期，请重新获取账单。",
  CRYPTO_FAILED: "无法解密原文件。请检查本机账本配置，或重新导入原文件。",
  BATCH_FAILED: "账单解析失败。请查看批次中的具体提示。",
  INTERNAL_ERROR: "服务处理出错。请查看批次详情，保留错误码以便排查。",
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
  "请在 60 秒内点击任务栏的微信图标，打开「微信支付」聊天。助手确认后会自动继续，无需再次提交。",
  "正在搜索「微信支付」服务号…",
  "请在电脑微信打开「微信支付」聊天窗口，助手会自动继续。",
  "已打开「微信支付」，正在核对账单流水文件的账期…",
  "已看到文件卡片，正在定位下方的「查看详情」…",
  "当前画面未能确认所选账期，正在查找其他账单卡片…",
  "正在本机核对文件日期，仅提取所选月份的交易…",
  "已定位「账单流水文件 → 查看详情」，正在点击下载…",
  "正在自动保存微信账单 XLSX 文件…",
  "已保存微信账单，正在上传归账…",
]);

export function syncRunPeriod(task: SyncRunItem) {
  if (task.target_end_month && task.target_end_month !== task.target_month) {
    return `${task.target_month} 至 ${task.target_end_month}`;
  }
  return task.target_month || "实时流水";
}

function alipayWaitText(task: SyncRunItem) {
  // 只渲染已知步骤，日期由归账所选月份计算，不透传桌面环境文本。
  const month = task.target_month;
  const end = task.target_end_month || month;
  const valid = /^\d{4}-(0[1-9]|1[0-2])$/;
  if (month && end && valid.test(month) && valid.test(end)) {
    const [year, number] = end.split("-").map(Number);
    const today = new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" });
    const last = today.startsWith(`${end}-`) ? today.slice(-2) : String(new Date(year, number, 0).getDate());
    const period = syncRunPeriod(task);
    if (task.message?.startsWith("请在支付宝交易记录")) {
      return `请在支付宝「交易时间」点「自定义」，选择 ${month}-01 至 ${end}-${last} 后点「搜索」。归账核对账期后会继续下载。`;
    }
    if (task.message?.startsWith("已核对") && task.message.includes("Excel 格式")) {
      return `已核对 ${period} 账期。请在交易记录中点「Excel 格式」下载账单。`;
    }
    if (task.message?.startsWith("已核对") && task.message.includes("下载验证")) {
      return `已核对 ${period} 账期，正在等待下载。若支付宝要求验证，请在官方窗口完成。`;
    }
  }
  return "等待你在支付宝官方页面扫码或验证，完成后将继续采集。";
}

const pinganStages = new Set([
  "已登录，正在打开账户菜单。",
  "正在打开交易明细。",
  "已选择上月，正在核对起止日期。",
  "正在设置网银起止日期。",
  "请在平安网银设置所选账期的起止日期，再点击查询。助手核对后会继续。",
  "请在平安网银核对所选银行卡和账期，再点击查询。",
  "已触发网银查询，等待所选月的交易明细。",
  "已核对网银结果中的卡片、日期区间和交易日期。",
  "已自动点击网银下载，正在接收文件。",
  "已选择模板 1 并自动确认下载。",
]);

export function syncRunText(task?: SyncRunItem) {
  if (!task) return "";
  switch (task.status) {
    case "queued":
      if (task.browser_upload) return "已提交，等待解析。";
      return task.source === "wechat"
        ? "已提交，等待桌面助手接收。现在请切回电脑微信，保持「微信支付」聊天窗口可见。"
        : "已提交，等待桌面助手接收。";
    case "waiting_login":
      if (task.source === "bank") {
        return task.message && pinganStages.has(task.message) ? task.message : "请在平安官方窗口登录并完成身份验证。";
      }
      return task.source === "alipay" ? alipayWaitText(task) : "请在电脑微信中完成登录或验证。";
    case "running":
      if (task.browser_upload || (task.source === "bank" && task.import_batch_id)) return "正在处理账单文件。";
      if (task.source === "bank") {
        return task.message && pinganStages.has(task.message) ? task.message : "正在打开平安网银窗口。";
      }
      if (task.source === "alipay") return "正在获取支付宝账单。如页面要求扫码或下载验证，请本人完成。";
      return task.message && wechatStages.has(task.message) ? task.message : "微信采集进行中，请保持微信窗口可见。";
    case "failed":
      if (task.error_code === "TOO_MANY_ROWS" && task.import_batch_id &&
          task.source === "alipay" && task.trigger_type === "manual" && !task.browser_upload) {
        return "账单超过 500 笔。请打开原批次，点「重试处理」分批核对，无需重新扫码。";
      }
      return syncErrorHint(task.error_code, task.message) ||
        (task.import_batch_id ? "文件已收到，处理失败。请查看批次详情。" : "处理未完成，可检查平台与本机助手状态，或使用备用文件导入。");
    case "needs_review": return task.import_batch_id ? "已导入，待核对，尚未入账。" : "待核对，暂未返回批次，请查看历史。";
    case "completed": return task.imported_count > 0 ? `已入账 ${task.imported_count} 笔。` : "处理结束，无新增入账。";
    default: return "请查看同步历史确认结果。";
  }
}
