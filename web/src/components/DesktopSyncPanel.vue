<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue";
import { RouterLink } from "vue-router";
import { ArrowUpRight, LoaderCircle } from "@lucide/vue";
import PlatformLogo from "./PlatformLogo.vue";
import { ApiError, isDemo } from "../api";
import { listAccounts, type AccountItem } from "../api/accounts";
import {
  bindAndStartLocalAgent, createSyncRun, getLocalAgentStatus, getSyncRun,
  installLocalAgentDeps, listSyncConnectors, listSyncRuns,
  type SyncConnectorList, type SyncRunItem,
} from "../api/sync";
import { auth, errorText, withCsrfRetry } from "../session";
import { syncErrorHint, syncRunText } from "../utils/syncRunText";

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
  checkingSubmission.value = false;
  for (const source of platforms) {
    stopTracking(source);
    delete lastTerminal[source];
    delete tasks[source];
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

watch(() => auth.session?.user.id, () => {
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

async function prepare(source: Platform, signal: AbortSignal) {
  if (source === "bank" && !local) throw new SetupIssue("请在本机打开归账后获取平安银行流水。");
  const online = connected(await listSyncConnectors(signal), source);
  check(signal);
  if (!local) {
    if (online) return;
    throw new SetupIssue("没有已绑定的在线助手。请在 Windows 电脑双击 start_all.bat，从本机打开归账。");
  }
  let device = await getLocalAgentStatus(signal);
  check(signal);
  if (!device.available || device.desktop_ready === false)
    throw new SetupIssue(syncErrorHint("LOCAL_AGENT_DESKTOP_UNAVAILABLE"));
  if (!device.running && device.missing_deps?.length) {
    progress[source] = "首次使用，正在安装桌面采集组件，可能需要几分钟…";
    device = await withCsrfRetry((token) => {
      check(signal);
      return installLocalAgentDeps(token, signal);
    });
    check(signal);
    if (device.missing_deps?.length) throw new SetupIssue("组件尚未安装完成。请检查网络并重新运行 start_all.bat。");
  }
  if (source !== "wechat" && device.browser_ready === false) throw new SetupIssue(syncErrorHint("ALIPAY_BROWSER_MISSING"));
  if (device.running && online) return;
  if (!device.running) {
    progress[source] = "正在绑定并启动本机助手…";
    device = await withCsrfRetry((token) => {
      check(signal);
      return bindAndStartLocalAgent({ auto_create_token: true, token_name: "归账本机按需采集" }, token, signal);
    });
    check(signal);
    if (!device.running) throw new SetupIssue("助手未成功启动。请查看高级选项中的助手状态。");
  }
  progress[source] = "等待本机助手上线…";
  for (let i = 0; i < 20; i++) {
    if (i) await wait(signal);
    check(signal);
    const data = await listSyncConnectors(signal);
    check(signal);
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

function desktopRun(run: SyncRunItem, source: Platform) {
  return run.source === source && run.trigger_type === "manual" && !run.browser_upload &&
    !!run.target_month && (source !== "bank" || !!run.account_id);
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
    const pending = runs.find((row) => desktopRun(row, source) && active(row) && row.id !== lastTerminal[source]);
    if (pending?.target_month) {
      months[source] = pending.target_month;
      if (source === "bank" && pending.account_id) bankAccount.value = pending.account_id;
      track(source, pending);
      if (unknownSubmission.value === source) unknownSubmission.value = undefined;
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
    const latest = await listSyncRuns({ source, limit: 100 }, signal);
    check(signal);
    if (unknownSubmission.value !== source) return;
    const pending = latest.items.find((run) => desktopRun(run, source) && active(run));
    if (pending?.target_month) {
      months[source] = pending.target_month;
      if (source === "bank" && pending.account_id) bankAccount.value = pending.account_id;
      track(source, pending);
    } else {
      errors[source] = "服务端没有返回该平台正在进行的任务。请确认同步历史有无新的批次，再决定是否重新获取。";
    }
    unknownSubmission.value = undefined;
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

async function acquire(source: Platform) {
  if (isDemo || !auth.session || props.busy || occupied.value) return;
  const chosen = months[source];
  const account = bankAccount.value;
  const signal = session.signal;
  delete tasks[source];
  errors[source] = "";
  if (source === "bank" && (!local || !bankAccounts.value.some((row) => row.id === account))) {
    errors[source] = syncErrorHint("PINGAN_ACCOUNT_INVALID") || "";
    return;
  }
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(chosen) || chosen > month()) {
    errors[source] = "请选择当前月或更早的账期。";
    return;
  }
  preparing.value = source;
  progress[source] = "正在检查采集条件…";
  let submitted = false;
  try {
    await prepare(source, signal);
    check(signal);
    progress[source] = "正在提交采集任务…";
    const run = await withCsrfRetry((token) => {
      check(signal);
      submitted = true;
      return createSyncRun({
        source, target_month: chosen, require_review: true, ...(source === "bank" ? { account_id: account } : {}),
      }, token, signal);
    });
    check(signal);
    if (!run?.id || run.source !== source || run.target_month !== chosen ||
        (source === "bank" && run.account_id !== account)) throw new Error("未收到匹配的任务回执。");
    track(source, run);
  } catch (cause) {
    if (signal.aborted) return;
    const code = cause instanceof ApiError ? cause.payload?.error?.code : "";
    const uncertain = submitted && (!(cause instanceof ApiError) || cause.status >= 500 || code === "SYNC_RUN_IN_PROGRESS");
    if (uncertain) unknownSubmission.value = source;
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
</script>

<template>
  <section aria-label="自动获取账单">
    <p v-if="isDemo" class="notice">演示模式不会连接支付账户，请登录真实账本后使用。</p>
    <p v-else-if="local" class="notice">
      请在已解锁的 Windows 桌面操作。首次点击将按需联网安装、绑定并启动本机助手。仅获取所选账期，上传至当前归账服务后由你核对。
    </p>
    <p v-else class="notice">
      远程网页不能操作你当前的电脑。任务只会发给此账号已绑定的在线助手，请在对应电脑完成登录。首次使用请在 Windows 本机运行 start_all.bat。
    </p>
    <div class="platform-grid">
      <article v-for="source in shownPlatforms" :key="source" :aria-busy="preparing === source || active(tasks[source])">
        <h2><PlatformLogo :source="source" :size="34" /> {{ labels[source] }}</h2>
        <p v-if="source === 'wechat'">请先登录电脑微信，在「微信支付」里打开「账单流水文件」卡片所在的会话，让账单范围和「查看详情」可见。跨月文件在本机筛选，只上传所选月份的交易。</p>
        <p v-else-if="source === 'alipay'">请在支付宝官方窗口扫码并完成下载验证。若仍显示「最近一周」，请选「自定义」，设置所选月份的起止日期后点「搜索」。</p>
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
          <label>账期
            <input type="month" v-model="months[source]" :max="month()"
              :aria-label="monthLabels[source]"
              :disabled="occupied || busy || isDemo" @change="delete tasks[source]; errors[source] = ''" />
          </label>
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
          <template v-else-if="tasks[source]">
            <p :class="{ issue: tasks[source]?.status === 'failed' }">{{ syncRunText(tasks[source]) }}</p>
            <small v-if="tasks[source]?.status === 'failed' && syncErrorHint(tasks[source]?.error_code)">
              错误码 {{ tasks[source]?.error_code }}
            </small>
            <RouterLink v-if="tasks[source]?.import_batch_id && (tasks[source]?.status === 'needs_review' || tasks[source]?.status === 'failed')"
              :to="'/import/' + encodeURIComponent(tasks[source]?.import_batch_id || '')">
              {{ tasks[source]?.status === 'failed' ? '查看批次' : '去核对' }} <ArrowUpRight :size="16" />
            </RouterLink>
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
.feedback:empty { display: none; }
.feedback p { color: #184e86; overflow-wrap: anywhere; }
.feedback a { width: fit-content; color: #145ebe; font-weight: 600; margin-top: .4rem; }
.feedback .issue { color: #972b2b; }
.feedback small { display: block; margin-top: 4px; color: #87403a; overflow-wrap: anywhere; }
.spinning { animation: spin 1s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
</style>
