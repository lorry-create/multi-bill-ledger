<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from "vue";
import { RouterLink } from "vue-router";
import { isDemo } from "../api";
import { ingestBrowserBill } from "../api/sync";
import { auth, errorText, withCsrfRetry } from "../session";

type BillSource = "wechat" | "alipay";
type BillDirectory = FileSystemDirectoryHandle & {
  values(): AsyncIterableIterator<FileSystemHandle>;
};
type PickerWindow = Window & {
  showDirectoryPicker?: (options: { id: string; mode: "read" }) => Promise<BillDirectory>;
};

const emit = defineEmits<{ uploaded: [] }>();
const supported = window.isSecureContext &&
  typeof (window as PickerWindow).showDirectoryPicker === "function";
const includeExisting = ref(false);
const directoryName = ref("");
const selecting = ref(false);
const running = ref(false);
const scanning = ref(false);
const error = ref("");
const lastBatch = ref("");
const uploads = ref(0);

const seen = new Map<string, string>();
const handled = new Map<string, string>();
let directory: BillDirectory | undefined;
let ownerId: string | undefined;
let controller: AbortController | undefined;
let timer: number | undefined;
let mounted = true;
let skipInitialFiles = false;

function billSource(name: string): BillSource | undefined {
  if (!/\.(csv|xlsx)$/i.test(name)) return;
  if (/^微信支付账单(?:流水文件|明细)/.test(name)) return "wechat";
  if (/^alipay_record/i.test(name)) return "alipay";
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
      // The browser may list a file before the download has finished.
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
        if (code === 413 || code === 415 || code === 422) {
          handled.set(entry.name, stamp);
          error.value = `${entry.name} 未上传，请通过手动上传检查文件。 ${errorText(cause)}`;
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
        error.value = "目录读取权限已失效，请重新选择账单目录。";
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

function start() {
  if (!directory || scanning.value || auth.session?.user.id !== ownerId) return;
  controller = new AbortController();
  error.value = "";
  running.value = true;
  void scan();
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
    directory = handle;
    directoryName.value = handle.name;
    ownerId = userId;
    skipInitialFiles = !includeExisting.value;
    lastBatch.value = "";
    uploads.value = 0;
    start();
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

watch(() => auth.session?.user.id, () => {
  stop();
  lastBatch.value = "";
  uploads.value = 0;
  error.value = "";
}, { flush: "sync" });
onBeforeUnmount(() => {
  mounted = false;
  stop();
});
</script>

<template>
  <section class="browser-watch-panel" aria-labelledby="browser-watch-title">
    <div>
      <h2 id="browser-watch-title">网页账单目录监听</h2>
      <p>授权一个账单目录。网页打开期间，新发现的微信或支付宝 CSV、XLSX 会上传为待核对批次。</p>
      <p v-if="isDemo">演示模式下可查看界面。登录真实账本后可以启用目录监听。</p>
      <p v-else-if="!supported">当前浏览器或连接无法授权目录。可以手动上传，或用支持目录授权的浏览器访问 HTTPS 站点。</p>
      <label v-else-if="!directoryName">
        <input v-model="includeExisting" type="checkbox" />
        同时处理目录中已有的匹配账单
      </label>
      <p v-if="directoryName" role="status">
        {{ running ? "正在监听" : "已暂停" }} {{ directoryName }} · 已提交 {{ uploads }} 份
      </p>
      <p v-if="error" class="watch-error" role="alert">{{ error }}</p>
    </div>
    <div class="watch-actions">
      <button
        v-if="supported && !isDemo && !directoryName"
        type="button"
        class="secondary-btn"
        :disabled="selecting || scanning || !auth.session"
        @click="chooseDirectory"
      >{{ selecting ? "等待授权…" : "选择目录并监听" }}</button>
      <button v-if="directoryName && !running" type="button" class="secondary-btn" :disabled="scanning" @click="start()">继续监听</button>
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
  align-items: center;
  gap: 1rem;
  border: 1px solid var(--line, #dce4ed);
  border-radius: 12px;
  background: var(--surface, #fff);
  padding: 1.125rem;
  margin-block: 1rem;
}
.browser-watch-panel h2 {
  font-size: 1rem;
  margin: 0 0 0.375rem;
}
.browser-watch-panel p {
  margin: 0.375rem 0;
}
.watch-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
.watch-error {
  color: #9c262b;
}
</style>
