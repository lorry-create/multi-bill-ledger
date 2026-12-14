<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import { RouterLink } from "vue-router";
import { ApiError, isDemo } from "../api";
import { ingestBrowserBill } from "../api/sync";
import { auth, errorText, withCsrfRetry } from "../session";
import {
  clearDirectoryHandle,
  loadDirectoryHandle,
  saveDirectoryHandle,
} from "../utils/directoryHandleStore";

type BillSource = "wechat" | "alipay" | "bank";
type BillDirectory = FileSystemDirectoryHandle & {
  values(): AsyncIterableIterator<FileSystemHandle>;
  queryPermission?: (desc?: { mode?: "read" | "readwrite" }) => Promise<PermissionState>;
  requestPermission?: (desc?: { mode?: "read" | "readwrite" }) => Promise<PermissionState>;
};
type PickerWindow = Window & {
  showDirectoryPicker?: (options: { id: string; mode: "read" }) => Promise<BillDirectory>;
};

interface PasswordQueueItem {
  key: string;
  name: string;
  source: BillSource;
  file: File;
  stamp: string;
  password: string;
  hint: string;
  submitting: boolean;
}

const PASSWORD_CODES = new Set([
  "ZIP_PASSWORD_REQUIRED",
  "ZIP_PASSWORD_INVALID",
  "PDF_PASSWORD_REQUIRED",
  "PDF_PASSWORD_INVALID",
]);

const emit = defineEmits<{ uploaded: [] }>();
const supported =
  window.isSecureContext && typeof (window as PickerWindow).showDirectoryPicker === "function";
const includeExisting = ref(false);
const detectBankFiles = ref(true);
const directoryName = ref("");
const savedHandle = ref<BillDirectory | null>(null);
const selecting = ref(false);
const running = ref(false);
const scanning = ref(false);
const error = ref("");
const lastBatch = ref("");
const uploads = ref(0);
const passwordQueue = ref<PasswordQueueItem[]>([]);

const seen = new Map<string, string>();
const handled = new Map<string, string>();
let directory: BillDirectory | undefined;
let ownerId: string | undefined;
let controller: AbortController | undefined;
let timer: number | undefined;
let mounted = true;
let skipInitialFiles = false;

function billSource(name: string): BillSource | undefined {
  const lower = name.toLowerCase();
  if (/^微信支付账单(?:流水文件|明细)/.test(name) && /\.(csv|xlsx|zip)$/i.test(lower)) {
    return "wechat";
  }
  if (/^微信支付账单/.test(name) && /\.zip$/i.test(lower)) {
    return "wechat";
  }
  if ((/^alipay_record/i.test(name) || lower.includes("支付宝")) && /\.(csv|xlsx|zip)$/i.test(lower)) {
    return "alipay";
  }
  if (
    detectBankFiles.value &&
    /\.(csv|xlsx|pdf|zip)$/i.test(lower) &&
    /(银行|信用卡|对账单|流水|cmb|icbc|ccb|abc|boc|pingan|spdb|citic)/i.test(name)
  ) {
    return "bank";
  }
  return undefined;
}

function extractFieldCode(cause: unknown): string | undefined {
  if (!(cause instanceof ApiError)) return undefined;
  return cause.payload?.error?.details?.fields?.[0]?.code;
}

function enqueuePasswordItem(
  name: string,
  source: BillSource,
  file: File,
  stamp: string,
  hint: string,
) {
  const key = `${name}:${stamp}`;
  if (passwordQueue.value.some((item) => item.key === key)) return;
  passwordQueue.value.push({
    key,
    name,
    source,
    file,
    stamp,
    password: "",
    hint,
    submitting: false,
  });
}

function pause() {
  running.value = false;
  controller?.abort();
  window.clearTimeout(timer);
}

function stop() {
  pause();
  directory = undefined;
  ownerId = undefined;
  skipInitialFiles = false;
  directoryName.value = "";
  seen.clear();
  handled.clear();
}

function isCurrent(signal: AbortSignal) {
  return mounted && !signal.aborted && auth.session?.user.id === ownerId;
}

async function scan() {
  const handle = directory;
  const signal = controller?.signal;
  if (!handle || !signal || !isCurrent(signal)) return;
  scanning.value = true;
  try {
    for await (const entry of handle.values()) {
      if (!isCurrent(signal)) return;
      if (entry.kind !== "file") continue;
      const source = billSource(entry.name);
      if (!source) continue;
      const file = await (entry as FileSystemFileHandle).getFile();
      if (!isCurrent(signal)) return;
      const stamp = `${file.size}:${file.lastModified}`;
      if (skipInitialFiles) {
        handled.set(entry.name, stamp);
        continue;
      }
      const stable = seen.get(entry.name) === stamp;
      seen.set(entry.name, stamp);
      if (file.size === 0 || !stable || handled.get(entry.name) === stamp) continue;

      try {
        const result = await withCsrfRetry((token) => {
          if (!isCurrent(signal)) return Promise.reject(new DOMException("Stopped", "AbortError"));
          return ingestBrowserBill(source, file, token, signal);
        });
        if (!isCurrent(signal)) return;
        handled.set(entry.name, stamp);
        lastBatch.value = result.batch_id;
        uploads.value += 1;
        emit("uploaded");
      } catch (cause) {
        const code = (cause as { status?: number } | null)?.status;
        const fieldCode = extractFieldCode(cause);
        if (code === 422 && fieldCode && PASSWORD_CODES.has(fieldCode)) {
          handled.set(entry.name, stamp);
          enqueuePasswordItem(entry.name, source, file, stamp, errorText(cause));
          continue;
        }
        if (code === 413 || code === 415 || code === 422) {
          handled.set(entry.name, stamp);
          error.value = `${entry.name} 未上传，请通过手动上传检查文件。${errorText(cause)}`;
          continue;
        }
        throw cause;
      }
    }
    if (isCurrent(signal)) skipInitialFiles = false;
  } catch (cause) {
    if (isCurrent(signal)) {
      if (cause instanceof DOMException && cause.name === "NotAllowedError") {
        stop();
        error.value = "目录读取权限已失效，请重新选择或恢复账单目录。";
      } else {
        pause();
        error.value = errorText(cause);
      }
    }
  } finally {
    scanning.value = false;
    if (isCurrent(signal)) timer = window.setTimeout(() => void scan(), 3000);
  }
}

async function submitPasswordItem(item: PasswordQueueItem) {
  const pwd = item.password.trim();
  if (!pwd || item.submitting) return;
  item.submitting = true;
  error.value = "";
  const ac = new AbortController();
  try {
    const result = await withCsrfRetry((token) =>
      ingestBrowserBill(item.source, item.file, token, ac.signal, { filePassword: pwd }),
    );
    item.password = "";
    passwordQueue.value = passwordQueue.value.filter((x) => x.key !== item.key);
    lastBatch.value = result.batch_id;
    uploads.value += 1;
    emit("uploaded");
  } catch (cause) {
    item.password = "";
    const fieldCode = extractFieldCode(cause);
    if (fieldCode && PASSWORD_CODES.has(fieldCode)) {
      item.hint = errorText(cause);
    } else {
      error.value = `${item.name} 解密上传失败：${errorText(cause)}`;
    }
  } finally {
    item.submitting = false;
  }
}

function dismissPasswordItem(item: PasswordQueueItem) {
  item.password = "";
  passwordQueue.value = passwordQueue.value.filter((x) => x.key !== item.key);
}

function start() {
  if (!directory || scanning.value || auth.session?.user.id !== ownerId) return;
  controller = new AbortController();
  error.value = "";
  running.value = true;
  void scan();
}

async function activateDirectory(handle: BillDirectory, userId: string) {
  directory = handle;
  directoryName.value = handle.name;
  ownerId = userId;
  skipInitialFiles = !includeExisting.value;
  lastBatch.value = "";
  uploads.value = 0;
  savedHandle.value = handle;
  await saveDirectoryHandle(userId, handle);
  start();
}

async function chooseDirectory() {
  const userId = auth.session?.user.id;
  if (!supported || isDemo || !userId) return;
  selecting.value = true;
  error.value = "";
  try {
    const handle = await (window as PickerWindow).showDirectoryPicker!({
      id: "guizhang-bill-folder",
      mode: "read",
    });
    if (!mounted || auth.session?.user.id !== userId) return;
    await activateDirectory(handle, userId);
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") {
      error.value = "未能授权该目录。可以选择专用账单文件夹，或使用手动上传。";
    } else {
      error.value = "无法读取目录，请重新授权，或使用手动上传。";
    }
  } finally {
    selecting.value = false;
  }
}

async function resumeSavedDirectory() {
  const userId = auth.session?.user.id;
  const handle = savedHandle.value;
  if (!supported || isDemo || !userId || !handle) return;
  selecting.value = true;
  error.value = "";
  try {
    const state = handle.requestPermission
      ? await handle.requestPermission({ mode: "read" })
      : "granted";
    if (state !== "granted") {
      error.value = "未能恢复目录读取权限，请重新选择目录。";
      return;
    }
    if (!mounted || auth.session?.user.id !== userId) return;
    await activateDirectory(handle, userId);
  } catch {
    savedHandle.value = null;
    await clearDirectoryHandle(userId);
    error.value = "原目录句柄已失效，请重新选择账单目录。";
  } finally {
    selecting.value = false;
  }
}

async function refreshSavedHandle() {
  savedHandle.value = null;
  const userId = auth.session?.user.id;
  if (!supported || isDemo || !userId) return;
  const handle = await loadDirectoryHandle(userId);
  if (mounted && auth.session?.user.id === userId && handle) {
    savedHandle.value = handle as BillDirectory;
  }
}

watch(
  () => auth.session?.user.id,
  () => {
    stop();
    lastBatch.value = "";
    uploads.value = 0;
    error.value = "";
    passwordQueue.value = [];
    void refreshSavedHandle();
  },
  { flush: "sync" },
);

onMounted(() => {
  void refreshSavedHandle();
});

onBeforeUnmount(() => {
  mounted = false;
  stop();
});
</script>

<template>
  <section class="browser-watch-panel" aria-labelledby="browser-watch-title">
    <div class="watch-body">
      <h2 id="browser-watch-title">网页账单目录监听（零安装 · 本地/公网通用）</h2>
      <p>
        授权一个本地账单目录（如「下载」或专用文件夹）。PC 微信点击「查看详情 → 保存」或导出账单到此目录后，网页将在
        3 秒内自动抓取 `.csv / .xlsx / .zip / .pdf` 入账。
      </p>
      <p v-if="isDemo">演示模式下可查看界面。登录真实账本后可以启用目录监听。</p>
      <p v-else-if="!supported">
        当前浏览器或非 HTTPS 连接暂不支持目录授权（支持桌面版 Chrome / Edge），可使用下方邮箱拉取或手动上传。
      </p>
      <div v-else-if="!directoryName" class="watch-options">
        <label>
          <input v-model="includeExisting" type="checkbox" />
          同时处理目录中已有的匹配账单
        </label>
        <label>
          <input v-model="detectBankFiles" type="checkbox" />
          同时识别银行对账单 / 加密 PDF（按文件名匹配）
        </label>
      </div>
      <p v-if="directoryName" role="status" class="watch-status">
        {{ running ? "正在监听" : "已暂停" }} <strong>{{ directoryName }}</strong> · 已提交 {{ uploads }} 份
      </p>
      <p v-if="error" class="watch-error" role="alert">{{ error }}</p>

      <!-- 加密文件待输密码队列（纯内存输入，不持久化） -->
      <div v-if="passwordQueue.length" class="pwd-queue" role="region" aria-label="加密账单待输入密码">
        <div v-for="item in passwordQueue" :key="item.key" class="pwd-item">
          <div class="pwd-item-meta">
            <strong>加密账单：{{ item.name }}</strong>
            <small>{{ item.hint }}</small>
          </div>
          <form class="pwd-item-form" @submit.prevent="submitPasswordItem(item)">
            <input
              v-model="item.password"
              type="password"
              autocomplete="off"
              placeholder="输入 6 位解压码或 PDF 密码（仅内存解密）"
            />
            <button type="submit" class="primary-btn" :disabled="item.submitting || !item.password.trim()">
              {{ item.submitting ? "解密中…" : "解密上传" }}
            </button>
            <button type="button" class="secondary-btn" @click="dismissPasswordItem(item)">
              跳过
            </button>
          </form>
        </div>
      </div>
    </div>

    <div class="watch-actions">
      <button
        v-if="supported && !isDemo && !directoryName && savedHandle"
        type="button"
        class="primary-btn"
        :disabled="selecting || scanning || !auth.session"
        @click="resumeSavedDirectory"
      >
        {{ selecting ? "恢复权限中…" : `一键恢复监听 (${savedHandle.name})` }}
      </button>
      <button
        v-if="supported && !isDemo && !directoryName"
        type="button"
        class="secondary-btn"
        :disabled="selecting || scanning || !auth.session"
        @click="chooseDirectory"
      >
        {{ selecting ? "等待授权…" : savedHandle ? "重选目录" : "选择目录并监听" }}
      </button>
      <button
        v-if="directoryName && !running"
        type="button"
        class="secondary-btn"
        :disabled="scanning"
        @click="start()"
      >
        继续监听
      </button>
      <button v-if="directoryName" type="button" class="secondary-btn" @click="stop">停止监听</button>
      <RouterLink v-if="lastBatch" :to="`/import/${lastBatch}`" class="secondary-btn">核对最新批次</RouterLink>
      <RouterLink to="/import" class="secondary-btn">手动上传</RouterLink>
    </div>
  </section>
</template>

<style scoped>
.browser-watch-panel {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-start;
  gap: 1rem;
  border: 1px solid var(--line, #dce4ed);
  border-radius: 12px;
  background: var(--surface, #fff);
  padding: 1.125rem;
  margin-block: 1rem;
}
.watch-body {
  flex: 1 1 360px;
}
.browser-watch-panel h2 {
  font-size: 1rem;
  margin: 0 0 0.375rem;
}
.browser-watch-panel p {
  margin: 0.375rem 0;
  font-size: 0.9rem;
}
.watch-options {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem 1.25rem;
  margin-top: 0.5rem;
  font-size: 0.875rem;
}
.watch-options label {
  display: inline-flex;
  align-items: center;
  gap: 0.375rem;
}
.watch-status {
  color: #166534;
}
.watch-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
.watch-error {
  color: #9c262b;
}
.pwd-queue {
  margin-top: 0.75rem;
  display: grid;
  gap: 0.5rem;
}
.pwd-item {
  border: 1px solid #f59e0b;
  background: #fffbeb;
  border-radius: 8px;
  padding: 0.625rem 0.75rem;
}
.pwd-item-meta {
  display: flex;
  flex-direction: column;
  gap: 0.2rem;
  margin-bottom: 0.5rem;
}
.pwd-item-meta small {
  color: #92400e;
}
.pwd-item-form {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
.pwd-item-form input {
  flex: 1 1 220px;
}
</style>
