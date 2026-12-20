<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue";
import { RouterLink } from "vue-router";
import { ArrowUpRight, LoaderCircle } from "@lucide/vue";
import PlatformLogo from "./PlatformLogo.vue";
import { ApiError, isDemo } from "../api";
import { listAccounts, type AccountItem } from "../api/accounts";
import type { AssistantClientAction } from "../api/client.generated";
import { assistantInbox, assistantOwner, takeAssistantAction } from "../assistant/actionInbox";
import { syncAction } from "../assistant/contracts";
import {
  bindAndStartLocalAgent, createMonthlySyncRuns, createSyncRun, getLocalAgentStatus, getMonthlySyncRuns, getSyncRun,
  installLocalAgentDeps, listSyncConnectors, listSyncRuns,
  type SyncConnectorList, type SyncMonthlyRunGroup, type SyncRunItem,
} from "../api/sync";
import { auth, errorText, withCsrfRetry } from "../session";
import { syncErrorHint, syncRunPeriod, syncRunText } from "../utils/syncRunText";

const props = defineProps<{ runs: SyncRunItem[]; busy?: boolean }>();
const emit = defineEmits<{ changed: []; busy: [value: boolean] }>();
const platforms = ["wechat", "alipay", "bank"] as const;
type Platform = (typeof platforms)[number];
const local = ["localhost", "127.0.0.1", "[::1]"].includes(window.location.hostname);
const shownPlatforms = local ? platforms : platforms.filter((source) => source !== "bank");
const labels = { wechat: "电脑微信", alipay: "支付宝", bank: "平安银行" };
const monthLabels = { wechat: "微信账期", alipay: "支付宝账期", bank: "平安账期" };
const actions = { wechat: "自动获取微信账单", alipay: "打开支付宝获取账单", bank: "打开平安网银获取流水" };

function month(offset = 0) {
  const [year, current] = new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" }).split("-").map(Number);
  const day = new Date(year, current - 1 + offset, 1);
  return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, "0")}`;
}
const months = reactive({ wechat: month(), alipay: month(-1), bank: month(-1) });
const endMonths = reactive({ alipay: "", bank: "" });
const progress = reactive({ wechat: "", alipay: "", bank: "" });
const errors = reactive({ wechat: "", alipay: "", bank: "" });
const bankAccounts = ref<AccountItem[]>([]);
const bankAccount = ref("");
const bankAccountsUnavailable = ref(false);
const tasks = reactive<Partial<Record<Platform, SyncRunItem>>>({});
const preparing = ref<Platform>();
const timers = new Map<Platform, number>();
const readers = new Map<Platform, AbortController>();
const lastTerminal: Partial<Record<Platform, string>> = {};
const unknownSubmission = ref<Platform>();
const unknownMonthlyRequest = ref<string>();
let unknownAssistant: { action: AssistantClientAction; seen: Set<string> } | undefined;
const checkingSubmission = ref(false);
let session = new AbortController();

function active(task?: SyncRunItem) {
  return !!task && ["queued", "running", "waiting_login"].includes(task.status);
}
// One desktop/foreground window at a time. A login must not race another click.
const occupied = computed(() => !!preparing.value || !!unknownSubmission.value || platforms.some((source) => active(tasks[source])));
watch(occupied, (value) => emit("busy", value), { flush: "sync" });

class SetupIssue extends Error {}

function stop() {
  session.abort();
  preparing.value = unknownSubmission.value = undefined;
  unknownMonthlyRequest.value = undefined;
  unknownAssistant = undefined;
  checkingSubmission.value = false;
  for (const source of platforms) {
    stopTracking(source);
    delete lastTerminal[source];
    delete tasks[source];
    if (source !== "wechat") endMonths[source] = "";
    progress[source] = errors[source] = "";
  }
}

async function refreshBankAccounts(signal: AbortSignal) {
  if (!local || isDemo || !auth.session) return;
  bankAccountsUnavailable.value = false;
  try {
    const result = await listAccounts(false);
    if (signal.aborted) return;
    bankAccounts.value = result.items.filter((account) =>
      account.enabled && account.bank_code === "pingan" && account.account_type === "debit" &&
      !!account.card_last4 && /^[0-9]{4}$/.test(account.card_last4));
    if (!bankAccounts.value.some((account) => account.id === bankAccount.value)) {
      bankAccount.value = bankAccounts.value.length === 1 ? (bankAccounts.value[0]?.id ?? "") : "";
    }
  } catch (cause) {
    if (signal.aborted) return;
    bankAccountsUnavailable.value = true;
    if (cause instanceof ApiError && cause.status === 401) errorText(cause);
  }
}

watch(() => (auth.session?.user.id ?? "") + ":" + (auth.generation ?? 0), () => {
  stop();
  session = new AbortController();
  months.wechat = month();
  months.alipay = month(-1);
  months.bank = month(-1);
  bankAccounts.value = [];
  bankAccount.value = "";
  void refreshBankAccounts(session.signal);
}, { flush: "sync", immediate: true });
onBeforeUnmount(stop);

function connected(data: SyncConnectorList, source: Platform) {
  if (source !== "bank" && !data.items.find((item) => item.source === source)?.enabled)
    throw new SetupIssue("此平台未启用，请在「高级选项」开启该平台的自动同步。");
  return data.agent_online;
}

function check(signal: AbortSignal) {
  if (signal.aborted || !auth.session) throw new DOMException("Stopped", "AbortError");
}

function wait(signal: AbortSignal) {
  return new Promise<void>((resolve) => {
    const done = () => {
      signal.removeEventListener("abort", done);
      window.clearTimeout(timer);
      resolve();
    };
    const timer = window.setTimeout(done, 1500);
    signal.addEventListener("abort", done, { once: true });
  });
}

async function prepare(source: Platform, signal: AbortSignal, ensureCurrent: () => void) {
  if (source === "bank" && !local) throw new SetupIssue("请在本机打开归账后获取平安银行流水。");
  const online = connected(await listSyncConnectors(signal), source);
  ensureCurrent();
  if (!local) {
    if (online) return;
    throw new SetupIssue("没有已绑定的在线助手。请在 Windows 电脑双击 start_all.bat，从本机打开归账。");
  }
  let device = await getLocalAgentStatus(signal);
  ensureCurrent();
  if (!device.available || device.desktop_ready === false)
    throw new SetupIssue(syncErrorHint("LOCAL_AGENT_DESKTOP_UNAVAILABLE"));
  if (!device.running && device.missing_deps?.length) {
    progress[source] = "首次使用，正在安装桌面采集组件，可能需要几分钟…";
    device = await withCsrfRetry((token) => {
      ensureCurrent();
      return installLocalAgentDeps(token, signal);
    });
    ensureCurrent();
    if (device.missing_deps?.length) throw new SetupIssue("组件尚未安装完成。请检查网络并重新运行 start_all.bat。");
  }
  if (source !== "wechat" && device.browser_ready === false) throw new SetupIssue(syncErrorHint("ALIPAY_BROWSER_MISSING"));
  if (device.running && online) return;
  if (!device.running) {
    progress[source] = "正在绑定并启动本机助手…";
    device = await withCsrfRetry((token) => {
      ensureCurrent();
      return bindAndStartLocalAgent({ auto_create_token: true, token_name: "归账本机按需采集" }, token, signal);
    });
    ensureCurrent();
    if (!device.running) throw new SetupIssue("助手未成功启动。请查看高级选项中的助手状态。");
  }
  progress[source] = "等待本机助手上线…";
  for (let i = 0; i < 20; i++) {
    if (i) await wait(signal);
    ensureCurrent();
    const data = await listSyncConnectors(signal);
    ensureCurrent();
    if (connected(data, source)) return;
  }
  throw new SetupIssue("未收到助手心跳，本次未提交任务。请在高级选项检查助手状态。");
}

// Each active run has one read loop. An authoritative terminal history row
// can stop it; late replies and temporary network failures cannot reopen it.
function stopTracking(source: Platform) {
  window.clearTimeout(timers.get(source));
  timers.delete(source);
  readers.get(source)?.abort();
  readers.delete(source);
}

function accept(source: Platform, next: SyncRunItem) {
  tasks[source] = next;
  errors[source] = "";
  if (!active(next)) {
    lastTerminal[source] = next.id;
    stopTracking(source);
  }
}

function track(source: Platform, task: SyncRunItem) {
  stopTracking(source);
  accept(source, task);
  if (!active(task)) return;
  const reader = new AbortController();
  readers.set(source, reader);
  const { signal } = reader;
  const current = () => !signal.aborted && readers.get(source) === reader &&
    tasks[source]?.id === task.id && active(tasks[source]);
  const read = async () => {
    timers.delete(source);
    if (!current()) return;
    let delay = 2000;
    try {
      const next = await getSyncRun(task.id, signal);
      if (!current()) return;
      if (next.id !== task.id || next.source !== source) throw new Error("任务不匹配");
      const changed = tasks[source]?.status !== next.status;
      accept(source, next);
      if (changed || !active(next)) emit("changed");
    } catch (cause) {
      if (!current()) return;
      if (cause instanceof ApiError && cause.status === 401) {
        errorText(cause); // Expired session: clear via the same auth reset as other views.
        return;
      }
      errors[source] = "暂时无法确认进度，正在重新查询。无需重复提交。";
      delay = 5000;
    } finally {
      if (current()) timers.set(source, window.setTimeout(read, delay));
    }
  };
  timers.set(source, window.setTimeout(read, 2000));
}

function clearResult(source: Platform) {
  delete tasks[source];
  errors[source] = "";
}

function trackSelection(source: Platform, run: SyncRunItem) {
  if (run.target_month) months[source] = run.target_month;
  if (source !== "wechat") endMonths[source] = run.target_end_month ?? "";
  if (source === "bank" && run.account_id) bankAccount.value = run.account_id;
  track(source, run);
}

function acceptRange(
  source: Platform, group: SyncMonthlyRunGroup, requestId: string, start: string, end: string, account: string,
) {
  const [run] = group.items;
  if (group.request_id !== requestId || group.items.length !== 1 || !run?.id ||
      run.source !== source || run.monthly_request_id !== requestId ||
      run.target_month !== start || run.target_end_month !== end ||
      (source === "bank" && run.account_id !== account)) {
    throw new Error("未收到匹配的账期任务回执。");
  }
  trackSelection(source, run);
}

function monthLimit(start: string) {
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(start)) return month();
  const [year, number] = start.split("-").map(Number);
  const date = new Date(year, number + 1, 1);
  const limit = `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`;
  return limit < month() ? limit : month();
}

function desktopRun(run: SyncRunItem, source: Platform) {
  return run.source === source && run.trigger_type === "manual" && !run.browser_upload &&
    !!run.target_month && (source !== "bank" || !!run.account_id);
}

function matchesUncertainAction(run: SyncRunItem) {
  if (unknownMonthlyRequest.value) return run.monthly_request_id === unknownMonthlyRequest.value;
  if (!unknownAssistant || unknownAssistant.action.params.source !== run.source) return true;
  const { action, seen } = unknownAssistant;
  return !seen.has(run.id) && run.target_month === action.params.start_month &&
    (run.target_end_month || run.target_month) === action.params.end_month &&
    (run.account_id ?? null) === action.params.account_id;
}

// Do not adopt a filtered/irrelevant row as the result of an accepted run.
// A confirmed review can advance to completed, but not the other way around.
function mergeHistory(runs: SyncRunItem[]) {
  if (isDemo || !auth.session || session.signal.aborted) return;
  for (const source of shownPlatforms) {
    const previous = tasks[source];
    if (previous) {
      const terminal = runs.find((row) => row.id === previous.id && row.source === source && !active(row));
      if (terminal && (active(previous) || (previous.status === "needs_review" && terminal.status === "completed")))
        accept(source, terminal);
      continue;
    }
    if (preparing.value === source) continue;
    const candidates = runs.filter((row) => desktopRun(row, source) && active(row) &&
      row.id !== lastTerminal[source] && matchesUncertainAction(row));
    const pending = unknownAssistant && candidates.length !== 1 ? undefined : candidates[0];
    if (pending?.target_month) {
      trackSelection(source, pending);
      if (unknownSubmission.value === source && (!unknownMonthlyRequest.value || unknownMonthlyRequest.value === pending.monthly_request_id)) {
        unknownSubmission.value = unknownMonthlyRequest.value = undefined;
        unknownAssistant = undefined;
      }
    }
  }
}

watch(() => props.runs, mergeHistory, { immediate: true });

// A dropped POST response may still have created a run. Check the server
// without the history filters before re-enabling actions; never replay the write.
async function recoverSubmission(source: Platform) {
  if (unknownSubmission.value !== source || checkingSubmission.value || !auth.session) return;
  const { signal } = session;
  checkingSubmission.value = true;
  try {
    if (unknownMonthlyRequest.value) {
      const id = unknownMonthlyRequest.value;
      try {
        const group = await getMonthlySyncRuns(id, signal);
        check(signal);
        if (source === "wechat") throw new Error("微信只支持单月");
        acceptRange(source, group, id, months[source], endMonths[source], bankAccount.value);
      } catch (cause) {
        if (!(cause instanceof ApiError) || cause.status !== 404) throw cause;
        check(signal);
        errors[source] = "未找到本次提交的账期任务。请核对同步历史后再重新获取。";
      }
      unknownSubmission.value = unknownMonthlyRequest.value = undefined;
      unknownAssistant = undefined;
      emit("changed");
      return;
    }
    const latest = await listSyncRuns({ source, limit: 100 }, signal);
    check(signal);
    if (unknownSubmission.value !== source) return;
    const candidates = latest.items.filter((run) => desktopRun(run, source) && active(run) && matchesUncertainAction(run));
    const pending = unknownAssistant && candidates.length !== 1 ? undefined : candidates[0];
    if (pending?.target_month) {
      trackSelection(source, pending);
    } else {
      errors[source] = "服务端没有返回该平台正在进行的任务。请确认同步历史有无新的批次，再决定是否重新获取。";
    }
    unknownSubmission.value = undefined;
    unknownAssistant = undefined;
    emit("changed");
  } catch (cause) {
    if (!signal.aborted && unknownSubmission.value === source) {
      if (cause instanceof ApiError && cause.status === 401) errorText(cause);
      else errors[source] = "暂时无法核查提交状态，请恢复本机服务或网络后再查。不要重新发起。";
    }
  } finally {
    if (!signal.aborted) checkingSubmission.value = false;
  }
}

async function acquire(source: Platform, authorization?: AssistantClientAction) {
  if (isDemo || !auth.session || props.busy || occupied.value) return;
  const start = months[source];
  const end = source === "wechat" ? start : endMonths[source] || start;
  const account = bankAccount.value;
  const signal = session.signal;
  clearResult(source);
  if (source === "bank" && (!local || !bankAccounts.value.some((row) => row.id === account))) {
    errors[source] = syncErrorHint("PINGAN_ACCOUNT_INVALID") || "";
    return;
  }
  if (![start, end].every((value) => /^\d{4}-(0[1-9]|1[0-2])$/.test(value)) ||
      start < "1000-01" || end < start || end > monthLimit(start)) {
    errors[source] = syncErrorHint("SYNC_MONTHS_INVALID") || "";
    return;
  }
  preparing.value = source;
  progress[source] = "正在检查采集条件…";
  let submitted = false;
  let requestId: string | undefined;
  const owner = authorization ? assistantOwner() : null;
  const seen = new Set(props.runs.map(run => run.id));
  function checkAuthorization() {
    check(signal);
    if (authorization && (owner !== assistantOwner() || !syncAction(authorization) ||
        months[source] !== start || (source !== "wechat" && (endMonths[source] || start) !== end) ||
        (source === "bank" && bankAccount.value !== account))) {
      throw new SetupIssue("助手授权已失效，请重新确认同步参数。");
    }
  }
  try {
    checkAuthorization();
    await prepare(source, signal, checkAuthorization);
    checkAuthorization();
    progress[source] = "正在提交采集任务…";
    if (source !== "wechat" && end !== start) {
      requestId = authorization?.request_id ?? crypto.randomUUID();
      const group = await withCsrfRetry((token) => {
        checkAuthorization();
        submitted = true;
        return createMonthlySyncRuns({ request_id: requestId!, source, start_month: start, end_month: end,
          ...(source === "bank" ? { account_id: account } : {}) }, token, signal);
      });
      check(signal);
      acceptRange(source, group, requestId, start, end, account);
      return;
    }
    const run = await withCsrfRetry((token) => {
      checkAuthorization();
      submitted = true;
      return createSyncRun({
        source, target_month: start, require_review: true, ...(source === "bank" ? { account_id: account } : {}),
      }, token, signal);
    });
    check(signal);
    if (!run?.id || run.source !== source || run.target_month !== start ||
        (source === "bank" && run.account_id !== account)) throw new Error("未收到匹配的任务回执。");
    track(source, run);
  } catch (cause) {
    if (signal.aborted) return;
    const code = cause instanceof ApiError ? cause.payload?.error?.code : "";
    const uncertain = submitted && (!(cause instanceof ApiError) || cause.status >= 500 || code === "SYNC_RUN_IN_PROGRESS");
    if (uncertain) {
      unknownSubmission.value = source;
      unknownMonthlyRequest.value = code === "SYNC_RUN_IN_PROGRESS" ? undefined : requestId;
      if (authorization) unknownAssistant = { action: authorization, seen };
    }
    if (cause instanceof ApiError && cause.status === 401) {
      errorText(cause);
      return;
    }
    errors[source] = uncertain
      ? "未收到回执，任务可能已提交。请先查询提交状态，不要重新发起。"
      : syncErrorHint(code) || (cause instanceof SetupIssue ? cause.message : "无法完成采集请求，请检查本机服务与网络后再试。");
  } finally {
    if (!signal.aborted) {
      progress[source] = "";
      preparing.value = undefined;
      if (submitted) {
        mergeHistory(props.runs);
        emit("changed");
      }
    }
  }
}

watch(() => assistantInbox?.value, async (ticket) => {
  if (!ticket) return;
  const action = takeAssistantAction(ticket);
  if (!action) return;
  const { source, start_month, end_month, account_id } = action.params;
  const signal = session.signal;
  if (!local || isDemo || props.busy || occupied.value) {
    errors[source] = "当前无法启动助手同步，请检查本机及进行中的任务。";
    return;
  }
  if (source === "bank") await refreshBankAccounts(signal);
  if (signal.aborted || ticket.owner !== assistantOwner() || !syncAction(action)) return;
  if (props.busy || occupied.value || (source === "bank" && (
    bankAccountsUnavailable.value || !bankAccounts.value.some(row => row.id === account_id)
  ))) {
    errors[source] = "账户或助手状态已变化，请重新确认。";
    return;
  }
  months[source] = start_month;
  if (source !== "wechat") endMonths[source] = end_month;
  if (source === "bank") bankAccount.value = account_id ?? "";
  await acquire(source, action);
}, { immediate: true, flush: "post" });
</script>

<template>
  <section aria-label="自动获取账单">
    <p v-if="isDemo" class="notice">演示模式不会连接支付账户，请登录真实账本后使用。</p>
    <p v-else-if="local" class="notice">
      请在已解锁的 Windows 桌面操作。首次点击将按需联网安装、绑定并启动本机助手。仅获取所选账期，上传至当前归账服务后由你核对。
    </p>
    <p v-else class="notice">
      公网页面不会操作你当前的电脑。微信、支付宝任务会发给绑定此账号的在线 Windows 助手，请到该电脑完成官方验证。平安自动采集暂限本机版。
      <RouterLink to="/import">没有可用设备？导入官方账单文件</RouterLink>。
    </p>
    <div class="platform-grid">
      <article v-for="source in shownPlatforms" :key="source" :aria-busy="preparing === source || active(tasks[source])">
        <h2><PlatformLogo :source="source" :size="34" /> {{ labels[source] }}</h2>
        <p v-if="source === 'wechat'">请先登录电脑微信，在「微信支付」里打开「账单流水文件」卡片所在的会话，让账单范围和「查看详情」可见。跨月文件在本机筛选，只上传所选月份的交易。</p>
        <p v-else-if="source === 'alipay'">请在支付宝官方窗口扫码并完成下载验证。若仍显示「最近一周」，请选「自定义」，设置账期起止日期后点「搜索」。</p>
        <p v-else>请在平安官方窗口登录并完成身份验证。助手会进入交易明细，核对卡片和账期后查询、下载。账单进入归账待核对。</p>
        <template v-if="source === 'bank'">
          <label class="bank-account">平安借记卡
            <select v-model="bankAccount" :disabled="occupied || busy || isDemo">
              <option value="">选择平安借记卡</option>
              <option v-for="account in bankAccounts" :key="account.id" :value="account.id">
                {{ account.alias }} · 尾号 {{ account.card_last4 }}
              </option>
            </select>
          </label>
          <button v-if="bankAccountsUnavailable" type="button" class="text-btn" @click="refreshBankAccounts(session.signal)">重试读取账户</button>
          <RouterLink v-else-if="!bankAccounts.length && !isDemo" to="/accounts">添加平安借记卡和尾号</RouterLink>
        </template>
        <div class="controls">
          <div class="period-fields">
            <label>{{ source === "wechat" ? "账期" : "开始月份" }}
              <input type="month" v-model="months[source]" :max="month()"
                :aria-label="source === 'wechat' ? monthLabels[source] : monthLabels[source] + '开始月份'"
                :disabled="occupied || busy || isDemo" @change="clearResult(source)" />
            </label>
            <template v-if="source !== 'wechat'">
              <label>结束月份
                <input type="month" v-model="endMonths[source]" :min="months[source]" :max="monthLimit(months[source])"
                  :aria-label="monthLabels[source] + '结束月份'" :disabled="occupied || busy || isDemo"
                  @change="clearResult(source)" />
              </label>
              <small class="period-note">最多连续 3 个月。结束月份留空时只获取开始月。</small>
            </template>
          </div>
          <button type="button" class="primary-btn"
            :disabled="isDemo || !auth.session || occupied || busy || (source === 'bank' && !bankAccount)" @click="acquire(source)">
            <LoaderCircle v-if="preparing === source || active(tasks[source])" :size="16" class="spinning" />
            {{ preparing === source ? "准备中…" : active(tasks[source]) ? "获取中…" : actions[source] }}
          </button>
        </div>
        <div class="feedback" role="status" aria-live="polite">
          <template v-if="errors[source]">
            <p class="issue">{{ errors[source] }}</p>
            <button v-if="unknownSubmission === source" type="button" class="secondary-btn"
              :disabled="checkingSubmission" @click="recoverSubmission(source)">
              {{ checkingSubmission ? "正在查询…" : "查询提交状态" }}
            </button>
          </template>
          <p v-else-if="progress[source]">{{ progress[source] }}</p>
          <template v-else>
            <div v-for="task in tasks[source] ? [tasks[source]] : []" :key="task.id" class="task-feedback">
              <strong v-if="task.target_end_month">{{ syncRunPeriod(task) }}</strong>
              <p :class="{ issue: task.status === 'failed' }">{{ syncRunText(task) }}</p>
              <small v-if="task.status === 'queued' && task.target_end_month && task.target_end_month !== task.target_month">
                跨月任务需要支持范围采集的助手认领；排队不表示已导入，请勿重复提交。
              </small>
              <small v-if="task.status === 'failed' && syncErrorHint(task.error_code)">错误码 {{ task.error_code }}</small>
              <RouterLink v-if="task.import_batch_id && (task.status === 'needs_review' || task.status === 'failed')"
                :to="'/import/' + encodeURIComponent(task.import_batch_id)">
                {{ task.status === 'failed' ? '查看批次' : '去核对' }} <ArrowUpRight :size="16" />
              </RouterLink>
            </div>
          </template>
        </div>
      </article>
    </div>
  </section>
</template>

<style scoped>
section { margin-block: .75rem 1.25rem; color: #16304b; }
.notice, article p { margin: 0; line-height: 1.6; color: #48617b; font-size: .89rem; }
.platform-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 340px), 1fr)); gap: 1rem; margin-top: .9rem; }
article { display: flex; flex-direction: column; gap: .9rem; padding: 1.25rem; border: 1px solid #cfdeed; border-radius: 16px; background: white; min-width: 0; }
h2, .controls, .feedback a { display: flex; align-items: center; gap: .65rem; }
h2 { margin: 0; font-size: 1.1rem; }
.controls { margin-top: auto; align-items: flex-end; flex-wrap: wrap; }
.controls label { flex: 1 1 145px; display: grid; gap: .25rem; color: #48617b; font-size: .82rem; }
.controls input { min-width: 0; width: 100%; height: 42px; border: 1px solid #c9daec; border-radius: 10px; background: white; color: #17304a; padding-inline: .5rem; }
.bank-account { display: grid; gap: .25rem; color: #48617b; font-size: .82rem; }
.bank-account select { width: 100%; min-height: 42px; padding-inline: .5rem; color: #17304a; border: 1px solid #c9daec; border-radius: 10px; background: white; }
.controls button { min-height: 42px; flex: 1 1 155px; }
.period-fields { flex: 1 1 150px; min-width: 0; display: grid; gap: .45rem; }
.period-note { color: #48617b; line-height: 1.55; }
.feedback:empty { display: none; }
.feedback p { color: #184e86; overflow-wrap: anywhere; }
.feedback a { width: fit-content; color: #145ebe; font-weight: 600; margin-top: .4rem; }
.feedback .issue { color: #972b2b; }
.feedback small { display: block; margin-top: 4px; color: #87403a; overflow-wrap: anywhere; }
.spinning { animation: spin 1s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
</style>
