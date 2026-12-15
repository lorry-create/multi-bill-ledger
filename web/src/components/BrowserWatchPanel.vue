<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, shallowRef, watch } from "vue";
import { RouterLink } from "vue-router";
import PlatformLogo from "./PlatformLogo.vue";
import { FolderOpen, UploadCloud } from "@lucide/vue";
import { ApiError, isDemo } from "../api";
import { ingestBrowserBill, type SyncRunItem } from "../api/sync";
import { auth, errorText, withCsrfRetry } from "../session";
import { clearDirectoryHandle, loadDirectoryHandle, saveDirectoryHandle } from "../utils/directoryHandleStore";

type BillSource = "wechat" | "alipay" | "bank";
type BillDirectory = FileSystemDirectoryHandle & {
  values(): AsyncIterableIterator<FileSystemHandle>;
  requestPermission?: (desc: { mode: "read" }) => Promise<PermissionState>;
};
type PickerWindow = Window & {
  showDirectoryPicker?: (options: { id: string; mode: "read" }) => Promise<BillDirectory>;
};
interface PasswordItem {
  key: string;
  file: File;
  source: BillSource;
  password: string;
  hint: string;
  submitting: boolean;
  fromDirectory: boolean;
}
interface Receipt {
  name: string;
  id: string;
  status: string;
}

const props = defineProps<{ runs?: SyncRunItem[] }>();
const emit = defineEmits<{ uploaded: [] }>();
const supported = window.isSecureContext && typeof (window as PickerWindow).showDirectoryPicker === "function";
const secure = window.isSecureContext;
const includeExisting = ref(false);
const detectBankFiles = ref(false);
const directoryName = ref("");
const savedHandle = shallowRef<BillDirectory | null>(null);
const selecting = ref(false);
const running = ref(false);
const scanning = ref(false);
const uploading = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);
const error = ref("");
const manualErrors = ref<string[]>([]);
const receipts = ref<Receipt[]>([]);
const passwordQueue = ref<PasswordItem[]>([]);
const seen = new Map<string, string>();
const handled = new Map<string, string>();
let directory: BillDirectory | undefined;
let controller: AbortController | undefined;
let session = new AbortController();
let timer: number | undefined;
let mounted = true;
let skipInitialFiles = false;

function billSource(name: string): BillSource | undefined {
  if (/\.(csv|xlsx|zip)$/i.test(name)) {
    const wechat = name.startsWith("微信支付账单");
    const alipay = /^alipay_record/i.test(name) || name.includes("支付宝");
    if (wechat && alipay) return; // 不猜测来源冲突的文件
    if (wechat) return "wechat";
    if (alipay) return "alipay";
  }
  if (detectBankFiles.value && /\.(csv|xlsx|pdf|zip)$/i.test(name) &&
      /(银行|信用卡|对账单|流水|cmb|icbc|ccb|abc|boc|pingan|spdb|citic)/i.test(name)) return "bank";
}

function current(signal: AbortSignal) {
  return mounted && !signal.aborted && !!auth.session?.user.id;
}

function passwordHint(cause: unknown) {
  if (!(cause instanceof ApiError) || cause.status !== 422) return "";
  const code = cause.payload.error.details?.fields?.[0]?.code;
  if (code === "ZIP_PASSWORD_INVALID" || code === "PDF_PASSWORD_INVALID")
    return "密码不正确，请核对平台提供的解压码后重试。";
  if (code === "ZIP_PASSWORD_REQUIRED" || code === "PDF_PASSWORD_REQUIRED")
    return "文件已加密，请输入平台提供的解压码或文件密码，不要输入支付密码。";
  return "";
}

function statusFor(receipt: Receipt) {
  return props.runs?.find((run) => run.import_batch_id === receipt.id)?.status ?? receipt.status;
}

async function submitFile(file: File, source: BillSource, signal: AbortSignal, password?: string) {
  const result = await withCsrfRetry((token) => {
    if (!current(signal)) throw new DOMException("Stopped", "AbortError");
    return ingestBrowserBill(source, file, token, signal, password ? { filePassword: password } : undefined);
  });
  if (!current(signal)) return;
  if (!result?.batch_id) throw new Error("Missing batch ID");
  const status = result.batch_status === "completed" ? "completed" : result.run_status;
  receipts.value = [
    { id: result.batch_id, name: file.name, status },
    ...receipts.value.filter((entry) => entry.id !== result.batch_id),
  ].slice(0, 8);
  emit("uploaded");
}

async function receive(file: File, source: BillSource, signal: AbortSignal, fromDirectory: boolean) {
  try {
    await submitFile(file, source, signal);
  } catch (cause) {
    if (!current(signal)) return;
    const hint = passwordHint(cause);
    if (!hint) throw cause;
    const key = `${source}:${file.name}:${file.size}:${file.lastModified}`;
    if (!passwordQueue.value.some((item) => item.key === key))
      passwordQueue.value.push({ key, file, source, hint, password: "", submitting: false, fromDirectory });
  }
}

async function importFiles(files?: FileList | null) {
  const signal = session.signal;
  if (!files?.length || isDemo || uploading.value || !current(signal)) return;
  uploading.value = true;
  manualErrors.value = [];
  try {
    for (const file of Array.from(files)) {
      if (!current(signal)) break;
      const source = billSource(file.name);
      if (!source || !file.size) {
        manualErrors.value.push(`${file.name}：${file.size ? "未识别来源或格式，请在手动导入页指定平台。" : "文件为空，请重新导出。"}`);
        continue;
      }
      try {
        await receive(file, source, signal, false);
      } catch (cause) {
        if (current(signal)) manualErrors.value.push(`${file.name}：${errorText(cause)}`);
      }
    }
  } finally {
    if (current(signal)) uploading.value = false;
  }
}

function chooseFiles(event: Event) {
  const input = event.target as HTMLInputElement;
  void importFiles(input.files);
  input.value = ""; // 允许修正后重新选择同一个文件
}

function dismissPasswordItem(item: PasswordItem) {
  item.password = "";
  passwordQueue.value = passwordQueue.value.filter((entry) => entry.key !== item.key);
}

async function submitPasswordItem(item: PasswordItem) {
  const signal = item.fromDirectory ? controller?.signal : session.signal;
  const password = item.password;
  if (!signal || !current(signal) || !password.trim() || item.submitting) return;
  item.submitting = true;
  item.password = "";
  try {
    await submitFile(item.file, item.source, signal, password);
    if (current(signal)) dismissPasswordItem(item);
  } catch (cause) {
    if (current(signal)) item.hint = passwordHint(cause) || errorText(cause);
  } finally {
    item.submitting = false;
  }
}

function stop() {
  controller?.abort();
  controller = undefined;
  window.clearTimeout(timer);
  running.value = false;
  scanning.value = false;
  directory = undefined;
  directoryName.value = "";
  skipInitialFiles = false;
  includeExisting.value = false;
  detectBankFiles.value = false;
  seen.clear();
  handled.clear();
  for (const item of passwordQueue.value) {
    if (item.fromDirectory) dismissPasswordItem(item);
  }
}

async function scan() {
  const handle = directory;
  const signal = controller?.signal;
  if (!handle || !signal || !current(signal) || scanning.value || !running.value) return;
  scanning.value = true;
  try {
    for await (const entry of handle.values()) {
      if (!current(signal)) return;
      if (entry.kind !== "file") continue;
      const source = billSource(entry.name);
      if (!source) continue;
      let file: File;
      try {
        file = await (entry as FileSystemFileHandle).getFile();
      } catch (cause) {
        if (cause instanceof DOMException && cause.name === "NotFoundError") continue;
        throw cause;
      }
      if (!current(signal)) return;
      const stamp = `${file.size}:${file.lastModified}`;
      if (skipInitialFiles) {
        handled.set(entry.name, stamp);
        continue;
      }
      const stable = seen.get(entry.name) === stamp;
      seen.set(entry.name, stamp);
      if (!file.size || !stable || handled.get(entry.name) === stamp) continue;
      try {
        await receive(file, source, signal, true);
      } catch (cause) {
        if (!current(signal)) return;
        if (!(cause instanceof ApiError) || ![413, 415, 422].includes(cause.status)) throw cause;
        error.value = `${file.name} 未上传：${errorText(cause)} 可尝试手动导入。`;
      }
      if (current(signal)) handled.set(entry.name, stamp);
    }
    if (current(signal)) skipInitialFiles = false;
  } catch (cause) {
    if (!current(signal)) return;
    if (cause instanceof DOMException && ["NotAllowedError", "NotFoundError", "SecurityError"].includes(cause.name)) {
      stop();
      error.value = "目录已失效或没有读取权限。请重新选文件夹，或直接选择文件。";
    } else {
      running.value = false;
      error.value = errorText(cause) + " 监听已暂停，可重新开始或直接选择文件。";
    }
  } finally {
    if (current(signal)) {
      scanning.value = false;
      if (running.value) timer = window.setTimeout(() => void scan(), 3000);
    }
  }
}

function start() {
  if (!directory || scanning.value || running.value || !auth.session) return;
  controller ??= new AbortController();
  error.value = "";
  running.value = true;
  void scan();
}

function activateDirectory(handle: BillDirectory, userId: string) {
  directory = handle;
  directoryName.value = handle.name;
  skipInitialFiles = !includeExisting.value;
  savedHandle.value = handle;
  void saveDirectoryHandle(userId, handle);
  start();
}

async function chooseDirectory(restore = false) {
  const userId = auth.session?.user.id;
  const signal = session.signal;
  if (!supported || isDemo || !userId || selecting.value || directory) return;
  selecting.value = true;
  error.value = "";
  try {
    const handle = restore
      ? savedHandle.value
      : await (window as PickerWindow).showDirectoryPicker!({ id: "guizhang-bill-folder", mode: "read" });
    if (!handle || !current(signal)) return;
    if (restore && handle.requestPermission) {
      const state = await handle.requestPermission({ mode: "read" });
      if (!current(signal)) return;
      if (state !== "granted") {
        error.value = "目录未获授权，请重新选择文件夹，或直接选择文件。";
        return;
      }
    }
    if (current(signal)) activateDirectory(handle, userId);
  } catch (cause) {
    if (!current(signal)) return;
    if (restore && cause instanceof DOMException && cause.name === "NotFoundError") {
      savedHandle.value = null;
      void clearDirectoryHandle(userId);
    }
    error.value = "未获得目录读取权限，请重新选择文件夹，或直接选择文件。";
  } finally {
    if (current(signal)) selecting.value = false;
  }
}

async function refreshSavedHandle() {
  const userId = auth.session?.user.id;
  const signal = session.signal;
  if (!supported || isDemo || !userId) return;
  const handle = await loadDirectoryHandle(userId);
  if (current(signal) && !savedHandle.value && handle) savedHandle.value = handle as BillDirectory;
}

function resetSession() {
  session.abort();
  stop();
  for (const item of passwordQueue.value) item.password = "";
  passwordQueue.value = [];
  receipts.value = [];
  manualErrors.value = [];
  savedHandle.value = null;
  selecting.value = uploading.value = false;
  error.value = "";
  if (fileInput.value) fileInput.value.value = "";
}

watch(() => auth.session?.user.id, () => {
  resetSession();
  session = new AbortController();
  void refreshSavedHandle();
}, { flush: "sync" });

onMounted(() => void refreshSavedHandle());
onBeforeUnmount(() => {
  mounted = false;
  resetSession();
});
</script>

<template>
  <section class="browser-watch-panel" aria-label="微信与支付宝文件导入">
    <div class="source-tips">
      <span><PlatformLogo source="wechat" :size="22" /> 微信：在账单中申请下载，用于个人对账。</span>
      <span><PlatformLogo source="alipay" :size="22" /> 支付宝：在账单中导出交易明细，选择用于个人对账。</span>
    </div>
    <p class="privacy">
      仅导入你有权处理的账单。选取或匹配到的文件将上传至当前归账服务，未确认的新交易不计入月报。
    </p>
    <p v-if="isDemo" class="watch-error" role="status">演示模式不会上传文件，请登录真实账本后使用。</p>

    <div class="import-options">
      <div class="import-option folder">
        <h2><FolderOpen :size="20" /> 文件夹自动收取</h2>
        <p>先选一个专用文件夹，再将导出的原文件保存到这里。每 3 秒检查一次，文件稳定后上传。</p>
        <p class="hint">只读当前目录，不读子目录。默认跳过已有文件，离开本页即停止。</p>
        <p v-if="!secure" class="watch-error" role="status">
          当前连接不安全，无法监听目录。处理真实账单前请切换到 HTTPS 或本机 localhost。
        </p>
        <p v-else-if="!supported" class="watch-error" role="status">
          当前浏览器不支持文件夹授权。可直接选择文件，或改用电脑上的 Chrome / Edge。
        </p>
        <template v-else-if="!isDemo && !directoryName">
          <div class="watch-actions">
            <button v-if="savedHandle" type="button" class="primary-btn" :disabled="selecting || !auth.session"
              @click="chooseDirectory(true)">恢复监听：{{ savedHandle.name }}</button>
            <button type="button" :class="savedHandle ? 'secondary-btn' : 'primary-btn'"
              :disabled="selecting || !auth.session" @click="chooseDirectory()">
              {{ selecting ? "等待授权…" : savedHandle ? "重选文件夹" : "选择账单文件夹" }}
            </button>
          </div>
          <label><input v-model="includeExisting" type="checkbox" :disabled="selecting" /> 也处理文件夹里已有的匹配账单</label>
          <details>
            <summary>文件名规则与其他来源</summary>
            <p class="hint">仅识别「微信支付账单」或 alipay_record 开头、或含「支付宝」的 CSV、XLSX、ZIP 文件。</p>
            <label><input v-model="detectBankFiles" type="checkbox" :disabled="selecting" /> 额外匹配银行账单（含 PDF）</label>
            <p class="hint">按银行名、流水等关键词匹配，可能误选其他文档。请只在专用目录中开启。</p>
          </details>
        </template>
        <template v-if="directoryName">
          <p role="status" class="watch-status">
            {{ !running ? "已暂停" : scanning && skipInitialFiles ? "正在跳过已有文件" : "正在监听" }}：{{ directoryName }}
          </p>
          <div class="watch-actions">
            <button v-if="!running" type="button" class="primary-btn" :disabled="scanning" @click="start">继续监听</button>
            <button type="button" class="secondary-btn" @click="stop">停止监听</button>
          </div>
        </template>
        <p v-if="error" class="watch-error" role="alert">{{ error }}</p>
      </div>

      <div class="import-option drop" @dragover.prevent @drop.prevent="importFiles($event.dataTransfer?.files)">
        <h2><UploadCloud :size="20" /> 直接导入</h2>
        <p>将账单拖到这里，或一次选择多个原文件。保留微信、支付宝导出时的文件名。</p>
        <p class="hint">CSV、XLSX、ZIP{{ detectBankFiles ? "、银行 PDF" : "" }} · 加密文件会单独提示输入解压码</p>
        <input ref="fileInput" hidden type="file" multiple aria-label="选择账单文件"
          :accept="detectBankFiles ? '.csv,.xlsx,.zip,.pdf' : '.csv,.xlsx,.zip'" @change="chooseFiles" />
        <div class="watch-actions">
          <button type="button" :class="supported ? 'secondary-btn' : 'primary-btn'"
            :disabled="isDemo || uploading || !auth.session" @click="fileInput?.click()">
            {{ uploading ? "正在上传…" : "选择账单文件" }}
          </button>
        </div>
        <p class="hint">改过文件名或要导入其他格式？<RouterLink to="/import">手动指定来源</RouterLink></p>
        <ul v-if="manualErrors.length" class="watch-error" role="alert">
          <li v-for="(message, index) in manualErrors" :key="index">{{ message }}</li>
        </ul>
      </div>
    </div>

    <section v-if="passwordQueue.length" class="pwd-queue" aria-label="待解密的账单">
      <form v-for="item in passwordQueue" :key="item.key" class="pwd-item"
        @submit.prevent="submitPasswordItem(item)">
        <div class="pwd-item-meta">
          <strong>{{ item.file.name }}</strong>
          <small role="status">{{ item.hint }} 密码仅用于本次解密，不保存。</small>
        </div>
        <div class="pwd-item-form">
          <input v-model="item.password" type="password" autocomplete="off" :disabled="item.submitting"
            :aria-label="item.file.name + ' 解压密码'" placeholder="文件解压密码" />
          <button type="submit" class="primary-btn" :disabled="item.submitting || !item.password.trim()">
            {{ item.submitting ? "解密中…" : "解密并上传" }}
          </button>
          <button type="button" class="secondary-btn" :disabled="item.submitting" @click="dismissPasswordItem(item)">跳过</button>
        </div>
      </form>
    </section>

    <div v-if="receipts.length" class="receipts" role="status">
      <div v-for="item in receipts" :key="item.id" class="receipt">
        <span>
          <strong>{{ item.name }}</strong>
          {{ statusFor(item) === "completed" ? "已复用原批次，未重复入账" :
            statusFor(item) === "failed" ? "解析失败，请查看原因" :
            statusFor(item) === "needs_review" ? "待核对" : "已提交，等待解析" }}
        </span>
        <RouterLink :to="`/import/${encodeURIComponent(item.id)}`" class="secondary-btn">
          {{ statusFor(item) === "completed" || statusFor(item) === "failed" ? "查看批次" : "去核对" }}
        </RouterLink>
      </div>
    </div>
  </section>
</template>

<style scoped>
.browser-watch-panel {
  margin-block: 1rem;
  color: #16304b;
  overflow-wrap: anywhere;
}
.source-tips, .watch-actions, .receipt, .source-tips span, .import-option h2,
.import-option label, .pwd-item-form {
  display: flex;
  align-items: center;
  gap: .55rem;
}
.source-tips, .watch-actions, .receipt, .pwd-item-form {
  flex-wrap: wrap;
}
.source-tips {
  gap: .5rem 1.5rem;
  font-size: .875rem;
}
.source-tips span { min-width: 0; }
.browser-watch-panel p { margin: 0; line-height: 1.65; font-size: .92rem; }
.browser-watch-panel .privacy { margin: .75rem 0 1.1rem; }
.browser-watch-panel .privacy, .browser-watch-panel .hint, .import-option label,
.import-option summary { font-size: .82rem; color: #48617b; }
.import-options {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 320px), 1fr));
  gap: 1rem;
}
.import-option {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: .65rem;
  border: 1px solid #cfdeed;
  border-radius: 16px;
  background: #fff;
  padding: clamp(1rem, 2vw, 1.5rem);
  min-width: 0;
}
.import-option.drop { border: 1px dashed #91afcb; background: #f6faff; }
.import-option h2 { margin: 0; font-size: 1.08rem; }
.import-option summary { cursor: pointer; }
.import-option details { max-width: 100%; }
.import-option details p { margin-block: .4rem; }
.import-option label input { width: 16px; height: 16px; accent-color: #145ebe; }
.watch-actions { margin-block: .4rem; max-width: 100%; }
.watch-actions button { max-width: 100%; overflow-wrap: anywhere; white-space: normal; }
.watch-error { color: #972b2b; }
ul.watch-error { margin: 0; padding-left: 1rem; font-size: .84rem; }
.watch-status { color: #155c49; }
.receipts, .pwd-queue { display: grid; gap: .5rem; margin-top: .9rem; }
.receipt, .pwd-item { padding: .8rem 1rem; border-radius: 12px; border: 1px solid #ccdeef; background: #fff; }
.receipt { justify-content: space-between; font-size: .9rem; }
.receipt strong { margin-right: .5rem; }
.pwd-item { border-color: #eac073; background: #fffbeb; }
.pwd-item-meta { display: grid; gap: .25rem; margin-bottom: .5rem; }
.pwd-item-meta small { color: #85420e; }
.pwd-item-form input { flex: 1 1 220px; min-width: 0; }
</style>
