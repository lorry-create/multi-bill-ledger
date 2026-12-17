<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  AlertTriangle,
  ArrowRight,
  Download,
  FileSpreadsheet,
  ImageUp,
  LockKeyhole,
  Check,
  X,
} from "@lucide/vue";
import { api } from "../api";
import type { Batch, IngestionMethod, Source } from "../api";
import {
  downloadGenericBankTemplate,
  formatAccountLabel,
  listAccounts,
} from "../api/accounts";
import type { AccountItem } from "../api/accounts";
import { download } from "../format";
import { notify } from "../motion";
import { errorText, withCsrfRetry } from "../session";
import PlatformLogo from "../components/PlatformLogo.vue";

const route = useRoute();
const router = useRouter(),
  source = ref<Source>("wechat"),
  method = ref<IngestionMethod>("file"),
  file = ref<File | null>(null),
  accountId = ref(""),
  filePassword = ref(""),
  accounts = ref<AccountItem[]>([]),
  dragging = ref(false),
  busy = ref(false),
  error = ref(""),
  duplicateBatch = ref<Batch | null>(null);
const fileInput = ref<HTMLInputElement | null>(null);

const isPdfSelected = computed(
  () =>
    source.value === "bank" &&
    method.value === "file" &&
    Boolean(file.value?.name.toLowerCase().endsWith(".pdf")),
);
const isZipSelected = computed(
  () =>
    method.value === "file" &&
    Boolean(file.value?.name.toLowerCase().endsWith(".zip")),
);
const needsOptionalPassword = computed(
  () => isPdfSelected.value || isZipSelected.value,
);

onMounted(async () => {
  const qSource = route.query.source;
  if (qSource === "wechat" || qSource === "alipay" || qSource === "bank") {
    source.value = qSource;
  }
  const qAcc = route.query.account_id;
  if (typeof qAcc === "string" && qAcc) {
    accountId.value = qAcc;
  }
  try {
    accounts.value = (await listAccounts(false)).items;
    if (
      source.value === "bank" &&
      !accountId.value &&
      accounts.value.length === 1
    ) {
      accountId.value = accounts.value[0].id;
    }
  } catch {
    accounts.value = [];
  }
});

function selectSource(next: Source) {
  if (source.value === next) return;
  source.value = next;
  clearFile();
  if (next === "bank") {
    method.value = "file";
    if (!accountId.value && accounts.value.length === 1) {
      accountId.value = accounts.value[0].id;
    }
  }
}

async function handleDownloadTemplate() {
  try {
    const blob = await downloadGenericBankTemplate();
    download(blob, "归账_通用银行卡流水模板.csv");
    notify("已下载通用银行卡流水模板");
  } catch (e) {
    error.value = errorText(e);
  }
}

function clearFile() {
  file.value = null;
  filePassword.value = "";
  error.value = "";
  if (fileInput.value) fileInput.value.value = "";
}
const uploadStatusText: Record<Batch["status"], string> = {
  uploaded: "等待处理",
  processing: "正在识别",
  pending_review: "等待确认",
  completed: "已完成入账",
  failed: "处理失败",
};
function formatDupTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}
function selectFiles(files?: FileList | null) {
  if (!files?.length || busy.value) return;
  const f = files[0];
  const multiple = files.length > 1;
  clearFile();
  if (multiple) {
    error.value = "这里每次只导入一个文件，请单独选择。";
    return;
  }
  const image = method.value === "screenshot";
  const limit = image ? 5 : 10;
  if (f.size > limit * 1024 * 1024) {
    error.value = (image ? "截图" : "账单文件") + "不能超过 " + limit + " MiB。";
    return;
  }
  const allowBankPdf = source.value === "bank" && !image;
  const validExt = image
    ? /^image\/(png|jpeg)$/.test(f.type) || /\.(png|jpe?g)$/i.test(f.name)
    : allowBankPdf
      ? /\.(csv|xlsx|zip|pdf)$/i.test(f.name)
      : /\.(csv|xlsx|zip)$/i.test(f.name);
  if (!validExt) {
    error.value = image
      ? "请选择 PNG 或 JPEG 图片。"
      : allowBankPdf
        ? "银行卡账单支持 CSV、XLSX、ZIP 或 PDF 电子流水文件。"
        : "请选择 CSV、XLSX 或平台导出的 ZIP 压缩包文件。";
    return;
  }
  file.value = f;
}
function choose(e: Event) {
  selectFiles((e.target as HTMLInputElement).files);
}
function onDrop(e: DragEvent) {
  dragging.value = false;
  selectFiles(e.dataTransfer?.files);
}
function switchMethod(next: IngestionMethod) {
  if (next === method.value) return;
  clearFile();
  method.value = next;
  dragging.value = false;
}
async function submit() {
  if (busy.value || !file.value) return;
  const f = file.value;
  busy.value = true;
  error.value = "";
  duplicateBatch.value = null;
  try {
    const body: {
      source: Source;
      ingestion_method: IngestionMethod;
      file: File;
      account_id?: string;
      file_password?: string;
    } = {
      source: source.value,
      ingestion_method: method.value,
      file: f,
    };
    if (source.value === "bank" && accountId.value) {
      body.account_id = accountId.value;
    }
    if (needsOptionalPassword.value && filePassword.value.trim()) {
      body.file_password = filePassword.value.trim();
    }
    const batch = await withCsrfRetry((token) =>
      api.createImport({ body }, token),
    );
    filePassword.value = "";
    const hasDupAlert =
      Boolean(batch.duplicate_match) ||
      batch.issues.some(
        (x) =>
          x.code === "DUPLICATE_FILE_UPLOADED" ||
          x.code === "SIMILAR_IMAGE_UPLOADED",
      );
    if (hasDupAlert) {
      duplicateBatch.value = batch;
      return;
    }
    router.push(`/import/${batch.id}`);
  } catch (e) {
    error.value = errorText(e);
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <section class="ingest-sheet">
    <header class="page-head">
      <div>
        <h1>导入账单</h1>
        <p>上传流水文件或交易截图，识别后逐笔核对。</p>
      </div>
    </header>
    <section v-reveal class="upload-main">
      <fieldset class="ingest-source">
        <legend>账单来源</legend>
        <div class="source-grid">
          <button
            class="source-option"
            :class="{ selected: source === 'wechat' }"
            :aria-pressed="source === 'wechat'"
            :disabled="busy"
            @click="selectSource('wechat')"
          >
            <PlatformLogo source="wechat" :size="30" />
            <span><strong>微信支付</strong></span
            ><span class="radio-dot"></span></button
          ><button
            class="source-option"
            :class="{ selected: source === 'alipay' }"
            :aria-pressed="source === 'alipay'"
            :disabled="busy"
            @click="selectSource('alipay')"
          >
            <PlatformLogo source="alipay" :size="30" />
            <span><strong>支付宝</strong></span
            ><span class="radio-dot"></span></button
          ><button
            class="source-option"
            :class="{ selected: source === 'bank' }"
            :aria-pressed="source === 'bank'"
            :disabled="busy"
            @click="selectSource('bank')"
          >
            <PlatformLogo source="bank" :size="30" />
            <span><strong>银行卡</strong></span
            ><span class="radio-dot"></span>
          </button>
        </div>
      </fieldset>

      <div v-if="source === 'bank'" class="bank-options-box">
        <div class="bank-account-row">
          <label class="bank-account-field">
            <span>归账银行账户（可选）</span>
            <select v-model="accountId" :disabled="busy">
              <option value="">暂不绑定具体账户</option>
              <option v-for="acc in accounts" :key="acc.id" :value="acc.id">
                {{ formatAccountLabel(acc) }}
              </option>
            </select>
          </label>
          <RouterLink to="/accounts" class="text-btn bank-manage-link">
            管理银行账户
          </RouterLink>
        </div>
        <div class="bank-template-bar">
          <span>自动识别平安银行、建设银行、招商银行、工商银行 CSV / XLSX / 加密 PDF 流水。</span>
          <button
            type="button"
            class="text-btn template-dl-btn"
            :disabled="busy"
            @click="handleDownloadTemplate"
          >
            <Download :size="14" /> 下载通用模板
          </button>
        </div>
      </div>

      <fieldset class="ingest-method">
        <legend>导入内容</legend>
        <div class="method-tabs">
          <button
            :class="{ active: method === 'file' }"
            :aria-pressed="method === 'file'"
            :disabled="busy"
            @click="switchMethod('file')"
          >
            <FileSpreadsheet :size="18" />账单文件</button
          ><button
            :class="{ active: method === 'screenshot' }"
            :aria-pressed="method === 'screenshot'"
            :disabled="busy"
            @click="switchMethod('screenshot')"
          >
            <ImageUp :size="18" />交易截图
          </button>
        </div>
      </fieldset>
      <label
        class="dropzone"
        :class="{ dragging, 'has-file': file, 'is-uploading': busy }"
        @dragover.prevent="dragging = true"
        @dragleave.prevent="dragging = false"
        @drop.prevent="onDrop"
        ><input
          ref="fileInput"
          :key="`${source}-${method}`"
          type="file"
          :aria-label="method === 'file' ? '选择账单文件' : '选择交易截图'"
          :disabled="busy"
          :accept="
            method === 'file'
              ? source === 'bank'
                ? '.csv,.xlsx,.zip,.pdf,application/zip,application/pdf'
                : '.csv,.xlsx,.zip,application/zip'
              : '.png,.jpg,.jpeg,image/png,image/jpeg'
          "
          @change="choose"
        /><span class="file-pocket" aria-hidden="true">
          <span class="pocket-paper" :key="method">
            <FileSpreadsheet v-if="method === 'file'" :size="22" />
            <ImageUp v-else :size="22" />
          </span>
          <span class="pocket-front">
            <Check v-if="file" :size="19" :stroke-width="3" />
            <svg v-else width="19" height="19" viewBox="0 0 20 20" fill="none">
              <path d="M10 16V4m-5 5 5-5 5 5" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>
            </svg>
          </span>
        </span
        ><strong>{{ file ? "点击或拖入新文件替换" : method === "file" ? "选择或拖入账单文件" : "选择或拖入交易截图" }}</strong
        ><span>{{
          method === "file"
            ? source === "bank"
              ? "CSV、XLSX、ZIP、PDF（支持银行加密电子流水），不超过 10 MiB"
              : "CSV、XLSX、ZIP（支持微信/支付宝原始加密压缩包），不超过 10 MiB"
            : "PNG、JPEG，单张图片不超过 5 MiB"
        }}</span></label
      >
      <div v-if="file" class="selected-file" role="status"><FileSpreadsheet v-if="method === 'file'" :size="19" /><ImageUp v-else :size="19" /><span><strong>{{ file.name }}</strong><small>{{ (file.size / 1024).toFixed(1) }} KB · {{ busy ? '上传处理中' : '已就绪，等待导入' }}</small></span><button type="button" class="icon-btn" aria-label="移除已选文件" :disabled="busy" @click="clearFile"><X :size="17" /></button></div>

      <label v-if="needsOptionalPassword" class="pdf-password-box">
        <span class="pdf-pwd-label">
          <LockKeyhole :size="15" />
          {{
            isZipSelected
              ? "ZIP 解压密码（如未加密可留空）"
              : "PDF 打开密码（如未加密可留空）"
          }}
        </span>
        <input
          v-model="filePassword"
          type="password"
          autocomplete="off"
          :placeholder="
            isZipSelected
              ? '例如微信服务号或支付宝短信发送的 6 位解压码'
              : '例如身份证后 6 位或银行短信密码'
          "
          :disabled="busy"
        />
        <small>密码仅用于在服务端内存中一次性解密该文件，绝不记录日志或写入数据库。</small>
      </label>

      <p v-if="error" class="form-error" role="alert">{{ error }}</p>
      <div class="upload-action">
        <span>逐笔确认后计入月报</span>
        <button class="primary-btn" :disabled="busy || !file" @click="submit">
          {{ busy ? "正在上传…" : "开始导入" }} <ArrowRight :size="18" />
        </button>
      </div>
    </section>
  </section>
  <div
    v-if="duplicateBatch"
    class="modal-backdrop"
    @click.self="duplicateBatch = null"
  >
    <section
      class="edit-dialog dup-upload-dialog"
      role="dialog"
      aria-modal="true"
      aria-label="重复账单上传提醒"
    >
      <div class="dialog-head">
        <div>
          <h2 class="dup-upload-title">
            <AlertTriangle :size="18" />
            {{
              duplicateBatch.duplicate_match?.match_type === "similar_image"
                ? "检测到高度相似的账单截图"
                : "检测到此前已上传过该账单"
            }}
          </h2>
          <p>为避免同一笔交易被重复记入账本，请先确认是否需要继续导入。</p>
        </div>
        <button
          class="icon-btn"
          aria-label="关闭"
          @click="duplicateBatch = null"
        >
          <X :size="20" />
        </button>
      </div>

      <div v-if="duplicateBatch.duplicate_match" class="dup-upload-box">
        <p>
          <strong>历史文件：</strong>{{ duplicateBatch.duplicate_match.file_name }}
        </p>
        <p>
          <strong>上次上传：</strong
          >{{ formatDupTime(duplicateBatch.duplicate_match.created_at) }}
        </p>
        <p>
          <strong>批次状态：</strong
          >{{ uploadStatusText[duplicateBatch.duplicate_match.status] }}
          （{{
            duplicateBatch.duplicate_match.created_count > 0
              ? `已正式入账 ${duplicateBatch.duplicate_match.created_count} 笔`
              : "尚未正式入账"
          }}）
        </p>
      </div>
      <div v-else class="dup-upload-box">
        <p>
          {{
            duplicateBatch.issues
              .map((i) => i.message)
              .join("；") || "该账单与历史上传重合，请注意核对。"
          }}
        </p>
      </div>

      <div class="dialog-actions">
        <button
          type="button"
          class="secondary-btn"
          @click="router.push('/transactions')"
        >
          查看已入账单
        </button>
        <button
          v-if="duplicateBatch.duplicate_match"
          type="button"
          class="secondary-btn"
          @click="
            router.push(`/import/${duplicateBatch.duplicate_match.batch_id}`)
          "
        >
          查看历史批次
        </button>
        <button
          type="button"
          class="primary-btn"
          @click="router.push(`/import/${duplicateBatch.id}`)"
        >
          仍要前往逐笔核对
        </button>
      </div>
    </section>
  </div>
</template>
<style scoped>
.ingest-sheet { width: min(100%, 720px); margin: 0 auto; }
.ingest-sheet .page-head { margin-bottom: 22px; }
.ingest-sheet .upload-main {
  padding: clamp(18px, 3vw, 36px);
  border-radius: 18px;
  background: #fff;
}
.ingest-sheet fieldset { min-width: 0; margin: 0 0 22px; padding: 0; border: 0; }
.ingest-sheet legend { padding: 0 0 9px; color: #405b77; font-size: 13px; font-weight: 650; }
.ingest-sheet .source-grid { margin: 0; gap: 10px; grid-template-columns: repeat(3, minmax(0, 1fr)); }
.ingest-sheet .source-option { min-height: 55px; padding: 9px 13px; gap: 8px; border-radius: 10px; }
.bank-options-box {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: -6px 0 22px;
  padding: 14px 16px;
  border-radius: 12px;
  background: #f4f8fd;
  border: 1px solid #d4e3f3;
}
.bank-account-row {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  flex-wrap: wrap;
}
.bank-account-field {
  flex: 1;
  min-width: 220px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.bank-account-field span {
  font-size: 12px;
  font-weight: 600;
  color: #35526f;
}
.bank-account-field select {
  height: 40px;
  padding: 0 10px;
  border-radius: 9px;
  border: 1px solid #c5d7ea;
  background: #fff;
  color: #17304a;
}
.bank-manage-link {
  height: 40px;
  display: inline-flex;
  align-items: center;
  font-size: 13px;
}
.bank-template-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 12px;
  color: #516c87;
}
.template-dl-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
}
.pdf-password-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 14px;
  padding: 13px 15px;
  border-radius: 12px;
  background: #f5f9ff;
  border: 1px solid #c5dbf2;
}
.pdf-pwd-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: #1d3c5e;
}
.pdf-password-box input {
  height: 40px;
  padding: 0 12px;
  border-radius: 9px;
  border: 1px solid #bfd5eb;
  background: #fff;
}
.pdf-password-box small {
  font-size: 12px;
  color: #55708b;
}
@media (max-width: 600px) {
  .ingest-sheet .source-grid { gap: 6px; }
  .ingest-sheet .source-option { display: flex; flex-direction: column; padding: 10px 2px; gap: 6px; justify-content: center; }
  .ingest-sheet .source-option .radio-dot { display: none; }
  .ingest-sheet .source-option.selected { color: #1456b8; border-color: #3878d8; }
  .ingest-sheet .ingest-method .method-tabs { display: grid; width: 100%; grid-template-columns: 1fr 1fr; }
  .ingest-sheet .method-tabs button { padding-inline: 4px; justify-content: center; }
}
.ingest-sheet .method-tabs { margin: 0; display: inline-flex; max-width: 100%; border-bottom: none; }
.ingest-sheet .method-tabs button { padding-block: 8px; color: #526b86; }
.ingest-sheet .method-tabs button.active { color: #1456b8; }
.ingest-sheet .upload-action button:disabled { opacity: 1; background: #e5effc; color: #50698b; box-shadow: none; border-color: transparent; }
.ingest-sheet .source-option { color: #193d68; }
.file-pocket {
  position: relative;
  display: grid;
  justify-items: center;
  width: 74px;
  height: 52px;
  margin: 13px 0 7px;
  border-radius: 6px 9px 10px 10px;
  background: #265fbf;
  box-shadow: 0 9px 16px -7px #205bae61;
}
.file-pocket::before {
  content: "";
  position: absolute;
  left: 0;
  top: -5px;
  width: 33px;
  height: 10px;
  background: #265fbf;
  border-radius: 7px 9px 0 0;
}
.pocket-paper {
  position: absolute;
  top: -12px;
  padding-top: 5px;
  width: 54px;
  height: 48px;
  display: flex;
  justify-content: center;
  color: #2466bc;
  background: white;
  border: 1px solid #b9d6fc;
  border-radius: 6px;
  transform: rotate(-7deg);
}
.pocket-front {
  position: absolute;
  inset: 14px -1px 0;
  color: white;
  border-radius: 7px 7px 10px 10px;
  display: grid;
  place-items: center;
  background: linear-gradient(160deg,#7cbcff,#2764d0 86%);
  box-shadow: inset 0 1px 1px #d4f1ff;
  transform-origin: bottom;
}
@media (prefers-reduced-motion: no-preference) {
  .pocket-paper { transition: transform .4s var(--ease-arrive); animation: pocket-in .4s var(--ease-arrive); }
  .pocket-front { transition: transform .4s var(--ease-arrive); }
  .dropzone:not(.has-file):is(:hover,:focus-within,.dragging) .pocket-paper { transform: translateY(-7px) rotate(3deg); }
  .dropzone:not(.has-file):is(:hover,:focus-within,.dragging) .pocket-front { transform: perspective(140px) rotateX(-16deg); }
  .dropzone.has-file .pocket-paper { transform: translateY(8px); }
}
@keyframes pocket-in { from { opacity: 0; transform: translateY(12px); } }
.ingest-sheet .dropzone {
  margin: 0;
  min-height: clamp(160px, 22vh, 220px);
  padding: 20px 12px;
  border-radius: 12px;
  background-color: #f8fbff;
  background-image: radial-gradient(#7b9abb33 .7px, transparent .8px);
  background-size: 9px 9px;
}
.ingest-sheet .dropzone:focus-within { outline: 3px solid #5491dd; outline-offset: 3px; }
.ingest-sheet .dropzone.has-file, .ingest-sheet .dropzone.dragging { background-color: #eaf3ff; }
.ingest-sheet .dropzone > span:last-child { color: #526c88; text-align: center; font-size: 12px; line-height: 1.6; }
.ingest-sheet .dropzone > strong { font-size: 15px; }
.ingest-sheet .dropzone > *:not(input) { pointer-events: none; }
.ingest-sheet .upload-action { margin: 22px 0 0; gap: 12px; align-items: center; justify-content: space-between; }
.ingest-sheet .upload-action > span { color: #526c88; font-size: 12px; }
.dup-upload-dialog {
  width: min(100%, 560px);
}
.dup-upload-title {
  display: flex;
  align-items: center;
  gap: 8px;
  color: #b25200;
}
.dup-upload-box {
  display: grid;
  gap: 6px;
  margin: 12px 0 18px;
  padding: 14px 16px;
  border-radius: 12px;
  background: #fff7ea;
  border: 1px solid #f2c474;
  font-size: 13px;
  color: #7c4a03;
}
.dup-upload-box p {
  margin: 0;
}
</style>
