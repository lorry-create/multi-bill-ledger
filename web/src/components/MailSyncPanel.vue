<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import {
  ArrowUpRight,
  CheckCircle2,
  LockKeyhole,
  Mail,
  RefreshCw,
  Settings2,
} from "@lucide/vue";
import {
  fetchBillsFromMail,
  getMailSyncConfig,
  saveMailSyncConfig,
  type MailFetchResponse,
  type MailProvider,
  type MailSyncConfig,
} from "../api/mailSync";
import { sources } from "../format";
import { notify } from "../motion";
import { errorText, withCsrfRetry } from "../session";
import PlatformLogo from "./PlatformLogo.vue";

const emit = defineEmits<{ fetched: [] }>();
const config = ref<MailSyncConfig | null>(null);
const configOpen = ref(false);
const saving = ref(false);
const fetching = ref(false);
const error = ref("");
const fetchResult = ref<MailFetchResponse | null>(null);

const form = reactive({
  provider: "qq" as MailProvider,
  imap_host: "imap.qq.com",
  imap_port: 993,
  folder: "INBOX",
  email_address: "",
  auth_code: "",
  test_connection: true,
});

const fetchForm = reactive({
  lookback_days: 30,
  source_filter: "all" as "all" | "wechat" | "alipay" | "bank",
  file_password: "",
});

const currentPreset = computed(() =>
  config.value?.presets.find((p) => p.code === form.provider),
);

function onProviderChange() {
  const preset = currentPreset.value;
  if (preset && preset.code !== "custom") {
    form.imap_host = preset.imap_host;
    form.imap_port = preset.imap_port;
  }
}

async function loadConfig() {
  try {
    const res = await getMailSyncConfig();
    config.value = res;
    form.provider = res.provider;
    form.imap_host = res.imap_host;
    form.imap_port = res.imap_port;
    form.folder = res.folder;
    if (!res.configured) {
      configOpen.value = true;
    }
  } catch (e) {
    error.value = errorText(e);
  }
}

async function handleSave() {
  if (saving.value) return;
  if (!form.email_address.trim()) {
    error.value = "请填写用于接收账单邮件的邮箱地址。";
    return;
  }
  saving.value = true;
  error.value = "";
  try {
    const res = await withCsrfRetry((token) =>
      saveMailSyncConfig(
        {
          provider: form.provider,
          imap_host: form.imap_host.trim(),
          imap_port: Number(form.imap_port) || 993,
          folder: form.folder.trim() || "INBOX",
          email_address: form.email_address.trim(),
          auth_code: form.auth_code.trim() || undefined,
          test_connection: form.test_connection,
        },
        token,
      ),
    );
    config.value = res;
    form.auth_code = "";
    configOpen.value = false;
    notify("邮箱 IMAP 授权配置已加密保存");
  } catch (e) {
    error.value = errorText(e);
  } finally {
    saving.value = false;
  }
}

async function handleFetch() {
  if (fetching.value) return;
  fetching.value = true;
  error.value = "";
  try {
    const res = await withCsrfRetry((token) =>
      fetchBillsFromMail(
        {
          lookback_days: Number(fetchForm.lookback_days) || 30,
          source_filter: fetchForm.source_filter,
          file_password: fetchForm.file_password.trim() || undefined,
        },
        token,
      ),
    );
    fetchResult.value = res;
    fetchForm.file_password = "";
    if (res.imported_count > 0) {
      notify(`已从邮箱自动拉取并导入 ${res.imported_count} 份账单附件`);
      emit("fetched");
    } else if (res.needs_password_count > 0) {
      notify("发现加密账单压缩包/PDF，请填写解压密码后重新拉取");
    } else if ((res.skipped_count ?? 0) > 0) {
      notify(`已扫描最近 ${res.scanned_emails} 封邮件，${res.skipped_count} 份相同账单已自动跳过`);
    } else {
      notify(`已扫描最近 ${res.scanned_emails} 封邮件，暂未发现新的账单附件`);
    }
  } catch (e) {
    error.value = errorText(e);
  } finally {
    fetching.value = false;
  }
}

onMounted(() => {
  void loadConfig();
});
</script>

<template>
  <section class="mail-sync-card" aria-label="邮箱账单自动取件与微信快速导入">
    <header class="mail-head">
      <div class="mail-title">
        <Mail :size="20" class="mail-icon" />
        <div>
          <h2>邮箱账单自动拉取（IMAP）</h2>
          <small class="muted">
            手机微信 / 支付宝 / 银行 App 点一次“导出账单发邮箱”，这里一键拉取 `.zip / .csv / .xlsx / .pdf` 并内存解密自动入账。
          </small>
        </div>
      </div>
      <div class="mail-head-actions">
        <span v-if="config?.configured" class="mail-status ok">
          <CheckCircle2 :size="14" /> 已绑定 {{ config.email_masked }}
        </span>
        <button
          type="button"
          class="secondary-btn"
          @click="configOpen = !configOpen"
        >
          <Settings2 :size="14" />
          {{ configOpen ? "收起配置" : config?.configured ? "修改邮箱" : "配置邮箱" }}
        </button>
      </div>
    </header>

    <div v-if="error" class="alert error" role="alert">{{ error }}</div>

    <!-- 邮箱 IMAP 配置表单 -->
    <form v-if="configOpen" class="mail-config-form" @submit.prevent="handleSave">
      <div class="mail-grid">
        <label>
          邮箱服务商
          <select v-model="form.provider" @change="onProviderChange">
            <option
              v-for="preset in config?.presets || []"
              :key="preset.code"
              :value="preset.code"
            >
              {{ preset.label }}
            </option>
          </select>
        </label>
        <label>
          接收账单的邮箱地址
          <input
            v-model="form.email_address"
            type="email"
            required
            :placeholder="config?.email_masked ? `已绑定 ${config.email_masked}（修改请重填）` : '例如 yourname@qq.com'"
          />
        </label>
        <label>
          IMAP 授权码（AES-GCM 加密保存）
          <input
            v-model="form.auth_code"
            type="password"
            autocomplete="off"
            :placeholder="
              config?.has_auth_code
                ? '留空沿用已保存的授权码'
                : '请输入邮箱 IMAP 授权码（非登录密码）'
            "
          />
        </label>
        <label v-if="form.provider === 'custom'">
          IMAP 服务器
          <input v-model="form.imap_host" type="text" placeholder="imap.example.com" />
        </label>
        <label v-if="form.provider === 'custom'">
          IMAP 端口
          <input v-model.number="form.imap_port" type="number" min="1" max="65535" placeholder="993" />
        </label>
        <label v-if="form.provider === 'custom'">
          邮箱文件夹
          <input v-model="form.folder" type="text" placeholder="INBOX" />
        </label>
      </div>
      <p v-if="currentPreset?.hint" class="preset-hint muted">
        提示：{{ currentPreset.hint }}
      </p>
      <div class="mail-form-footer">
        <label class="test-conn-opt">
          <input v-model="form.test_connection" type="checkbox" />
          保存前测试 IMAP 登录连通性
        </label>
        <button type="submit" class="primary-btn" :disabled="saving">
          {{ saving ? "验证并保存中…" : "保存邮箱配置" }}
        </button>
      </div>
    </form>

    <!-- 一键拉取栏 -->
    <div v-if="config?.configured" class="mail-fetch-bar">
      <label>
        <span>回溯天数</span>
        <select v-model.number="fetchForm.lookback_days">
          <option :value="7">最近 7 天</option>
          <option :value="30">最近 30 天</option>
          <option :value="90">最近 90 天</option>
        </select>
      </label>
      <label>
        <span>来源</span>
        <select v-model="fetchForm.source_filter">
          <option value="all">全部（微信/支付宝/银行）</option>
          <option value="wechat">仅微信支付</option>
          <option value="alipay">仅支付宝</option>
          <option value="bank">仅银行卡</option>
        </select>
      </label>
      <label class="pwd-input">
        <span><LockKeyhole :size="13" /> 解压/PDF 密码（可选，仅内存解密）</span>
        <input
          v-model="fetchForm.file_password"
          type="password"
          autocomplete="off"
          placeholder="如 ZIP 6 位解压码"
        />
      </label>
      <button
        type="button"
        class="primary-btn fetch-btn"
        :disabled="fetching"
        @click="handleFetch"
      >
        <RefreshCw :size="15" :class="{ spinning: fetching }" />
        {{ fetching ? "正在连接邮箱拉取…" : "一键从邮箱拉取账单" }}
      </button>
    </div>

    <!-- 拉取结果明细 -->
    <div v-if="fetchResult" class="mail-results">
      <div class="mail-results-summary">
        扫描 {{ fetchResult.scanned_emails }} 封邮件 · 匹配
        {{ fetchResult.matched_attachments }} 份账单附件 · 成功导入
        <strong>{{ fetchResult.imported_count }}</strong> 份
        <template v-if="(fetchResult.skipped_count ?? 0) > 0">
          · 已跳过重复 {{ fetchResult.skipped_count }} 份
        </template>
        <template v-if="fetchResult.needs_password_count > 0">
          · <span class="warn-text">{{ fetchResult.needs_password_count }} 份需填写解压密码</span>
        </template>
      </div>
      <ul v-if="fetchResult.items.length" class="mail-result-list">
        <li
          v-for="(item, idx) in fetchResult.items"
          :key="`${item.file_name}-${idx}`"
          class="mail-result-row"
          :class="item.status"
        >
          <PlatformLogo :source="item.detected_source" :size="18" />
          <div class="mail-item-copy">
            <strong>{{ item.file_name }}</strong>
            <small class="muted">
              {{ sources[item.detected_source] }} · {{ item.email_subject }} ·
              {{ item.message }}
            </small>
          </div>
          <RouterLink
            v-if="item.batch_id"
            :to="`/import/${item.batch_id}`"
            class="batch-link"
          >
            前往核对 <ArrowUpRight :size="13" />
          </RouterLink>
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.mail-sync-card {
  background: var(--surface, #fff);
  border: 1px solid var(--line, #e2e8f0);
  border-radius: 16px;
  padding: 18px 20px;
  margin-bottom: 20px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.mail-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.mail-title {
  display: flex;
  align-items: flex-start;
  gap: 10px;
}

.mail-title h2 {
  margin: 0;
  font-size: 1.05rem;
}

.mail-icon {
  color: var(--accent, #2563eb);
  margin-top: 2px;
  flex-shrink: 0;
}

.mail-head-actions {
  display: inline-flex;
  align-items: center;
  gap: 10px;
}

.mail-status.ok {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 0.82rem;
  font-weight: 600;
  background: #dcfce7;
  color: #15803d;
}

.wechat-pc-tip {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  color: #166534;
  font-size: 0.85rem;
  line-height: 1.5;
}

.wechat-pc-tip code {
  background: rgba(22, 101, 52, 0.08);
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 0.8rem;
}

.mail-config-form {
  border-top: 1px dashed var(--line, #cbd5e1);
  padding-top: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.mail-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 12px;
}

.mail-grid label,
.mail-fetch-bar label {
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: 0.84rem;
}

.mail-grid input,
.mail-grid select,
.mail-fetch-bar input,
.mail-fetch-bar select {
  padding: 7px 10px;
  border-radius: 8px;
  border: 1px solid var(--line, #cbd5e1);
  background: var(--surface, #fff);
  font: inherit;
}

.preset-hint {
  margin: 0;
  font-size: 0.82rem;
}

.mail-form-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.test-conn-opt {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.85rem;
}

.mail-fetch-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 12px;
  padding-top: 4px;
}

.pwd-input {
  flex: 1;
  min-width: 200px;
}

.pwd-input span {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.fetch-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 38px;
}

.mail-results {
  border-top: 1px solid var(--line, #e2e8f0);
  padding-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.mail-results-summary {
  font-size: 0.86rem;
}

.warn-text {
  color: #b45309;
  font-weight: 600;
}

.mail-result-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.mail-result-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  font-size: 0.86rem;
}

.mail-result-row.needs_password {
  background: #fffbeb;
  border-color: #fde68a;
}

.mail-item-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex: 1;
  min-width: 0;
}

.batch-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
  font-weight: 600;
  color: var(--accent, #2563eb);
  text-decoration: none;
}

.spinning {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
