<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import {
  ArrowUpRight,
  CreditCard,
  Download,
  Landmark,
  Pencil,
  Plus,
  Trash2,
  X,
} from "@lucide/vue";
import {
  accountTypeLabels,
  bankLabels,
  createAccount,
  deleteAccount,
  downloadGenericBankTemplate,
  listAccounts,
  patchAccount,
} from "../api/accounts";
import type { AccountItem, AccountType, BankCode } from "../api/accounts";
import { download } from "../format";
import { notify } from "../motion";
import { errorText, withCsrfRetry } from "../session";

const bankOptions = Object.entries(bankLabels) as [BankCode, string][];
const accountTypeOptions = Object.entries(accountTypeLabels) as [AccountType, string][];

const accounts = ref<AccountItem[]>([]);
const loading = ref(true);
const error = ref("");
const savingId = ref("");
const downloadingTpl = ref(false);

const showModal = ref(false);
const editingTarget = ref<AccountItem | null>(null);
const submitting = ref(false);
const formError = ref("");

const form = reactive<{
  bank_code: BankCode;
  bank_name: string;
  alias: string;
  card_last4: string;
  account_type: AccountType;
}>({
  bank_code: "pingan",
  bank_name: "",
  alias: "",
  card_last4: "",
  account_type: "debit",
});

const enabledCount = computed(() => accounts.value.filter((a) => a.enabled).length);

async function load() {
  loading.value = true;
  try {
    accounts.value = (await listAccounts(true)).items;
    error.value = "";
  } catch (e) {
    error.value = errorText(e);
  } finally {
    loading.value = false;
  }
}

onMounted(load);

function openCreate() {
  editingTarget.value = null;
  form.bank_code = "pingan";
  form.bank_name = "";
  form.alias = "";
  form.card_last4 = "";
  form.account_type = "debit";
  formError.value = "";
  showModal.value = true;
}

function openEdit(item: AccountItem) {
  editingTarget.value = item;
  form.bank_code = item.bank_code;
  form.bank_name = item.bank_code === "other" ? item.bank_name : "";
  form.alias = item.alias;
  form.card_last4 = item.card_last4 ?? "";
  form.account_type = item.account_type;
  formError.value = "";
  showModal.value = true;
}

function closeModal() {
  if (submitting.value) return;
  showModal.value = false;
  formError.value = "";
}

async function submitForm() {
  const alias = form.alias.trim();
  const last4 = form.card_last4.trim();
  if (!alias) {
    formError.value = "请输入账户别名，例如「平安工资卡」。";
    return;
  }
  if (last4 && !/^\d{4}$/.test(last4)) {
    formError.value = "卡号尾号须为 4 位数字，可留空。";
    return;
  }
  const customBankName =
    form.bank_code === "other"
      ? form.bank_name.trim() || "其他银行"
      : bankLabels[form.bank_code];

  submitting.value = true;
  formError.value = "";
  try {
    if (editingTarget.value) {
      const target = editingTarget.value;
      await withCsrfRetry((token) =>
        patchAccount(
          target.id,
          {
            expected_version: target.version,
            bank_code: form.bank_code,
            bank_name: customBankName,
            alias,
            card_last4: last4 || null,
            account_type: form.account_type,
          },
          token,
        ),
      );
      notify(`已更新账户「${alias}」`);
    } else {
      await withCsrfRetry((token) =>
        createAccount(
          {
            bank_code: form.bank_code,
            bank_name: customBankName,
            alias,
            card_last4: last4 || null,
            account_type: form.account_type,
          },
          token,
        ),
      );
      notify(`已添加银行账户「${alias}」`);
    }
    showModal.value = false;
    await load();
  } catch (e) {
    formError.value = errorText(e);
    if ((e as { status?: number }).status === 409) await load();
  } finally {
    submitting.value = false;
  }
}

async function toggleEnabled(item: AccountItem, next: boolean) {
  savingId.value = item.id;
  try {
    await withCsrfRetry((token) =>
      patchAccount(
        item.id,
        { expected_version: item.version, enabled: next },
        token,
      ),
    );
    notify(next ? `已启用账户「${item.alias}」` : `已停用账户「${item.alias}」`);
    await load();
  } catch (e) {
    error.value = errorText(e);
  } finally {
    savingId.value = "";
  }
}

async function removeAccount(item: AccountItem) {
  if (
    !window.confirm(
      `确定删除「${item.alias}」？已入账的历史交易不会被删除，仅解除账户关联。`,
    )
  ) {
    return;
  }
  savingId.value = item.id;
  try {
    await withCsrfRetry((token) => deleteAccount(item.id, token));
    notify(`已删除账户「${item.alias}」`);
    await load();
  } catch (e) {
    error.value = errorText(e);
  } finally {
    savingId.value = "";
  }
}

async function handleDownloadTemplate() {
  downloadingTpl.value = true;
  try {
    const blob = await downloadGenericBankTemplate();
    download(blob, "归账_通用银行卡流水模板.csv");
    notify("已下载通用银行卡流水 CSV 模板");
  } catch (e) {
    error.value = errorText(e);
  } finally {
    downloadingTpl.value = false;
  }
}
</script>

<template>
  <section class="account-page">
    <header class="page-head">
      <div>
        <h1>银行账户</h1>
        <p>按银行卡归档流水，在全部账单中按账户筛选。</p>
      </div>
      <div class="account-head-actions">
        <span v-if="!loading && !error" class="account-count">
          {{ enabledCount }} / {{ accounts.length }} 个启用
        </span>
        <button
          type="button"
          class="secondary-btn"
          :disabled="downloadingTpl"
          @click="handleDownloadTemplate"
        >
          <Download :size="15" /> 通用流水模板
        </button>
        <button type="button" class="primary-btn" @click="openCreate">
          <Plus :size="17" /> 新增账户
        </button>
      </div>
    </header>

    <div v-if="error" class="alert error" role="alert">{{ error }}</div>

    <div class="account-body">
      <div v-if="loading" class="empty-state">正在读取银行账户…</div>
      <div v-else-if="!accounts.length" v-reveal class="empty-state account-empty">
        <div v-flow-in-view class="account-empty-art" aria-hidden="true">
          <span class="account-preview-back"></span>
          <span class="account-preview-front">
            <Landmark :size="24" />
            <span class="preview-card-chip"></span>
            <span class="preview-card-lines"><i></i><i></i><i></i><i></i></span>
          </span>
        </div>
        <strong>还没有添加银行账户</strong>
        <span>先登记一张常用银行卡（如平安银行储蓄卡），导入 CSV、XLSX 或加密 PDF 流水时即可自动关联。</span>
        <div class="empty-actions">
          <button type="button" class="primary-btn" @click="openCreate">
            <Plus :size="16" /> 新增第一张银行卡
          </button>
          <RouterLink to="/import?source=bank" class="text-btn">直接前往导入银行卡账单</RouterLink>
        </div>
      </div>

      <div v-else class="account-grid">
        <article
          v-for="(item, index) in accounts"
          :key="item.id"
          v-reveal="{ delay: index * 70 }"
          v-flow-in-view
          class="account-card"
          :class="{ disabled: !item.enabled }"
        >
          <div class="account-card-top">
            <div class="account-identity">
              <span class="bank-badge" :class="item.bank_code">
                <CreditCard :size="19" />
              </span>
              <div>
                <h2>{{ item.alias }}</h2>
                <small>
                  {{ item.bank_name }} · {{ accountTypeLabels[item.account_type] }}
                </small>
              </div>
            </div>
            <label class="switch" :aria-label="`启用 ${item.alias}`">
              <input
                type="checkbox"
                :checked="item.enabled"
                :disabled="savingId === item.id"
                @change="
                  toggleEnabled(
                    item,
                    ($event.target as HTMLInputElement).checked,
                  )
                "
              />
              <span></span>
            </label>
          </div>

          <div class="card-tail-row">
            <svg class="card-engraving" viewBox="0 0 480 112" preserveAspectRatio="none" aria-hidden="true">
              <path v-for="n in 23" :key="n"
                :d="`M-24 ${112 + n * 2} C182 ${145 - n * 2} 238 ${8 + n * 5} 320 ${52 - n * 3} S463 ${155 - n * 9} 516 ${42 + n * 3}`" />
            </svg>
            <span class="card-mask">
              {{ item.card_last4 ? `••••  ••••  ••••  ${item.card_last4}` : "未登记卡尾号" }}
            </span>
            <span class="card-state-tag" :class="{ active: item.enabled }">
              {{ item.enabled ? "使用中" : "已停用" }}
            </span>
          </div>

          <div class="account-card-actions">
            <RouterLink
              :to="{
                path: '/import',
                query: { source: 'bank', account_id: item.id },
              }"
              class="primary-btn compact-btn"
            >
              导入流水 <ArrowUpRight :size="14" />
            </RouterLink>
            <RouterLink
              :to="{
                path: '/transactions',
                query: { source: 'bank', account_id: item.id },
              }"
              class="secondary-btn compact-btn"
            >
              查看明细
            </RouterLink>
            <div class="icon-group">
              <button
                type="button"
                class="icon-btn"
                aria-label="编辑账户"
                :disabled="savingId === item.id"
                @click="openEdit(item)"
              >
                <Pencil :size="15" />
              </button>
              <button
                type="button"
                class="icon-btn danger"
                aria-label="删除账户"
                :disabled="savingId === item.id"
                @click="removeAccount(item)"
              >
                <Trash2 :size="15" />
              </button>
            </div>
          </div>
        </article>
      </div>
    </div>

    <footer class="bank-support-note">
      <strong>支持哪些流水？</strong>
      <p>平安、建行、招行和工行支持 CSV、XLSX 和银行 App 导出的加密 PDF。其他银行请使用通用流水模板。</p>
      <small>PDF 密码仅用于本次解密，不会保存到数据库。</small>
    </footer>
  </section>

  <div
    v-if="showModal"
    class="modal-backdrop"
    role="dialog"
    aria-modal="true"
    aria-labelledby="account-modal-title"
    @click.self="closeModal"
  >
    <section class="edit-dialog account-dialog">
      <div class="dialog-head">
        <div>
          <h2 id="account-modal-title">
            {{ editingTarget ? "编辑银行账户" : "新增银行账户" }}
          </h2>
          <p>别名与卡尾号均经 AES-GCM 加密存储，仅本人可见。</p>
        </div>
        <button
          type="button"
          class="icon-btn"
          aria-label="关闭弹窗"
          @click="closeModal"
        >
          <X :size="18" />
        </button>
      </div>

      <form class="account-form" @submit.prevent="submitForm">
        <div class="form-row-two">
          <label class="field-item">
            <span>所属银行</span>
            <select v-model="form.bank_code" :disabled="submitting">
              <option
                v-for="[code, label] in bankOptions"
                :key="code"
                :value="code"
              >
                {{ label }}
              </option>
            </select>
          </label>
          <label class="field-item">
            <span>账户类型</span>
            <select v-model="form.account_type" :disabled="submitting">
              <option
                v-for="[code, label] in accountTypeOptions"
                :key="code"
                :value="code"
              >
                {{ label }}
              </option>
            </select>
          </label>
        </div>

        <label v-if="form.bank_code === 'other'" class="field-item">
          <span>自定义银行名称</span>
          <input
            v-model="form.bank_name"
            type="text"
            maxlength="40"
            placeholder="例如：浦发银行、中信银行"
            :disabled="submitting"
          />
        </label>

        <label class="field-item">
          <span>账户别名</span>
          <input
            v-model="form.alias"
            type="text"
            maxlength="40"
            placeholder="例如：平安工资卡、招行日常消费卡"
            :disabled="submitting"
            required
          />
        </label>

        <label class="field-item">
          <span>卡号后 4 位（可选）</span>
          <input
            v-model="form.card_last4"
            type="text"
            inputmode="numeric"
            maxlength="4"
            placeholder="例如：8848"
            :disabled="submitting"
          />
          <small>仅登记后 4 位用于区分多张卡，无需输入完整卡号。</small>
        </label>

        <p v-if="formError" class="form-error" role="alert">{{ formError }}</p>

        <div class="dialog-actions">
          <button
            type="button"
            class="secondary-btn"
            :disabled="submitting"
            @click="closeModal"
          >
            取消
          </button>
          <button type="submit" class="primary-btn" :disabled="submitting">
            {{ submitting ? "保存中…" : editingTarget ? "保存修改" : "保存账户" }}
          </button>
        </div>
      </form>
    </section>
  </div>
</template>

<style scoped>
.account-page {
  width: min(100%, 1020px);
  margin: 0 auto;
}
.account-head-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.account-count {
  font-size: 12px;
  color: #54708b;
}
.account-body {
  margin-top: 16px;
}
.empty-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 12px;
  margin-top: 8px;
}
.account-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 18px;
}
.account-card {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 20px;
  border-radius: 16px;
  background: #ffffff;
  border: 1px solid #d7e4f1;
  box-shadow: 0 8px 24px rgba(20, 48, 82, 0.04);
}
.account-card.disabled {
  opacity: 0.72;
}
.account-card-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.account-identity {
  display: flex;
  align-items: center;
  gap: 12px;
}
.bank-badge {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  border-radius: 12px;
  background: #0f4c81;
  color: #fff;
  flex: none;
}
.bank-badge.pingan {
  background: linear-gradient(135deg, #ea580c, #c2410c);
}
.bank-badge.ccb {
  background: linear-gradient(135deg, #0b5ed7, #084298);
}
.bank-badge.cmb {
  background: linear-gradient(135deg, #c81e1e, #9b1c1c);
}
.bank-badge.icbc {
  background: linear-gradient(135deg, #b91c1c, #7f1d1d);
}
.account-identity h2 {
  margin: 0;
  font-size: 16px;
  color: #16304b;
}
.account-identity small {
  display: block;
  margin-top: 3px;
  font-size: 12px;
  color: #5a738d;
}
.account-card-top .switch {
  display: grid;
  position: relative;
  place-items: center;
  width: 44px;
  height: 36px;
}
.card-tail-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 14px;
  border-radius: 12px;
  background: #f5f9fd;
  border: 1px solid #e4eef7;
}
 .card-engraving {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  fill: none;
  stroke: #bbebff;
  stroke-opacity: .34;
  stroke-width: .85;
  pointer-events: none;
}
.card-mask, .card-state-tag { position: relative; }
.card-mask {
  font-family: inherit;
  font-weight: 600;
  font-size: 14px;
  letter-spacing: 0.06em;
  color: #1f3c5c;
}
.card-state-tag {
  font-size: 12px;
  padding: 2px 9px;
  border-radius: 999px;
  background: #eef4fa;
  color: #5b748e;
}
.card-state-tag.active {
  background: #e7f6ef;
  color: #166534;
}
.account-card-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.compact-btn {
  height: 34px;
  padding: 0 12px;
  font-size: 13px;
}
.icon-group {
  margin-left: auto;
  display: flex;
  gap: 4px;
}
.icon-btn.danger:hover {
  color: #b91c1c;
  background: #fee2e2;
}
 .bank-support-note p { margin: 3px 0; }
.bank-support-note small { color: #526e8b; font-size: 12px; }
.bank-support-note {
  margin-top: 22px;
  padding: 14px 16px;
  border-radius: 12px;
  background: #f2f7fc;
  border: 1px solid #d4e3f2;
  font-size: 13px;
  line-height: 1.7;
  color: #46617d;
}
.account-dialog {
  width: min(94vw, 520px);
}
.account-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin-top: 16px;
}
.form-row-two {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.field-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.field-item span {
  font-size: 13px;
  font-weight: 600;
  color: #294664;
}
.field-item input,
.field-item select {
  height: 42px;
  padding: 0 12px;
  border-radius: 10px;
  border: 1px solid #c9daec;
  background: #fff;
  color: #17304a;
}
.field-item small {
  font-size: 12px;
  color: #5d7791;
}
@media (max-width: 720px) {
  .account-grid,
  .form-row-two {
    grid-template-columns: 1fr;
  }
}
</style>
