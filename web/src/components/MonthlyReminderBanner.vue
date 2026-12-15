<script setup lang="ts">
import { onMounted, reactive, ref, watch } from "vue";
import {
  AlertCircle,
  ArrowRight,
  Bell,
  BellOff,
  CheckCircle2,
  Settings2,
} from "@lucide/vue";
import {
  getMonthlyReminders,
  updateReminderConfig,
  type MonthlyReminderResponse,
} from "../api/reminders";
import { notify } from "../motion";
import { errorText, withCsrfRetry } from "../session";
import PlatformLogo from "./PlatformLogo.vue";

const props = defineProps<{
  month?: string;
}>();

const data = ref<MonthlyReminderResponse | null>(null);
const loading = ref(false);
const saving = ref(false);
const settingsOpen = ref(false);
const error = ref("");

const form = reactive({
  enabled: true,
  day_of_month: 5,
  remind_wechat: true,
  remind_alipay: true,
  remind_bank_accounts: true,
  remind_reconciliation: true,
});

function syncForm(res: MonthlyReminderResponse) {
  form.enabled = res.config.enabled;
  form.day_of_month = res.config.day_of_month;
  form.remind_wechat = res.config.remind_wechat;
  form.remind_alipay = res.config.remind_alipay;
  form.remind_bank_accounts = res.config.remind_bank_accounts;
  form.remind_reconciliation = res.config.remind_reconciliation;
}

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const res = await getMonthlyReminders(props.month || undefined);
    data.value = res;
    syncForm(res);
  } catch (e) {
    error.value = errorText(e);
  } finally {
    loading.value = false;
  }
}

async function saveConfig() {
  if (saving.value) return;
  saving.value = true;
  error.value = "";
  try {
    await withCsrfRetry((token) =>
      updateReminderConfig(
        {
          enabled: form.enabled,
          day_of_month: Math.min(28, Math.max(1, Number(form.day_of_month) || 5)),
          remind_wechat: form.remind_wechat,
          remind_alipay: form.remind_alipay,
          remind_bank_accounts: form.remind_bank_accounts,
          remind_reconciliation: form.remind_reconciliation,
        },
        token,
      ),
    );
    settingsOpen.value = false;
    notify("按月提醒设置已保存");
    await load();
  } catch (e) {
    error.value = errorText(e);
  } finally {
    saving.value = false;
  }
}

async function toggleDismiss() {
  if (!data.value || saving.value) return;
  saving.value = true;
  error.value = "";
  const nextDismiss = data.value.dismissed ? "" : data.value.target_month;
  try {
    await withCsrfRetry((token) =>
      updateReminderConfig({ dismissed_month: nextDismiss }, token),
    );
    notify(
      nextDismiss
        ? `已收起 ${data.value.target_month} 账期提醒`
        : `已恢复 ${data.value.target_month} 账期提醒`,
    );
    await load();
  } catch (e) {
    error.value = errorText(e);
  } finally {
    saving.value = false;
  }
}

watch(
  () => props.month,
  () => {
    void load();
  },
);

onMounted(() => {
  void load();
});
</script>

<template>
  <section
    v-if="data"
    class="monthly-reminder"
    :class="{
      complete: data.all_complete,
      dismissed: data.dismissed || !data.config.enabled,
    }"
    aria-label="按月账单导入与对账提醒"
  >
    <header class="reminder-head">
      <div class="reminder-title">
        <CheckCircle2 v-if="data.all_complete" :size="18" class="icon-ok" />
        <BellOff v-else-if="!data.config.enabled || data.dismissed" :size="18" class="icon-muted" />
        <Bell v-else :size="18" class="icon-warn" />
        <div>
          <strong>
            {{ data.target_month }} 账单核查清单
            <span class="reminder-pill" :class="{ ok: data.all_complete }">
              <template v-if="!data.config.enabled">提醒已关闭</template>
              <template v-else-if="data.all_complete">当前无待办</template>
              <template v-else-if="data.dismissed">本月已收起</template>
              <template v-else>{{ data.items.length }} 项待处理</template>
            </span>
          </strong>
          <small class="muted">
            每月 {{ data.config.day_of_month }} 日提醒核查；已有记录不代表整月账单齐全。
          </small>
        </div>
      </div>

      <div class="reminder-head-actions">
        <button
          v-if="data.config.enabled && !data.all_complete"
          type="button"
          class="reminder-ghost-btn"
          :disabled="saving"
          @click="toggleDismiss"
        >
          {{ data.dismissed ? "展开提醒" : "本月已悉" }}
        </button>
        <button
          type="button"
          class="reminder-ghost-btn"
          @click="settingsOpen = !settingsOpen"
        >
          <Settings2 :size="14" /> 设置
        </button>
      </div>
    </header>

    <div v-if="error" class="alert error" role="alert">{{ error }}</div>

    <!-- 来源覆盖状态条 -->
    <div v-if="data.coverage.length && data.config.enabled" class="coverage-strip">
      <RouterLink
        v-for="cov in data.coverage"
        :key="cov.key"
        :to="cov.action_route"
        class="coverage-chip"
        :class="cov.status"
      >
        <PlatformLogo :source="cov.source" :size="15" />
        <span>{{ cov.label }}</span>
        <small>
          <template v-if="cov.status === 'complete'">已有 {{ cov.transaction_count }} 笔</template>
          <template v-else-if="cov.status === 'pending_batch'">待核对</template>
          <template v-else>未导入</template>
        </small>
      </RouterLink>
    </div>

    <!-- 待办动作列表 -->
    <ul
      v-if="data.config.enabled && !data.dismissed && data.items.length"
      class="reminder-items"
    >
      <li
        v-for="item in data.items"
        :key="item.id"
        class="reminder-item"
        :class="item.severity"
      >
        <AlertCircle :size="15" class="item-icon" />
        <div class="item-copy">
          <strong>{{ item.title }}</strong>
          <span class="muted">{{ item.detail }}</span>
        </div>
        <RouterLink :to="item.action_route" class="item-action">
          {{ item.action_label }} <ArrowRight :size="13" />
        </RouterLink>
      </li>
    </ul>

    <!-- 提醒配置面板 -->
    <form v-if="settingsOpen" class="reminder-settings" @submit.prevent="saveConfig">
      <div class="settings-grid">
        <label class="check-opt">
          <input v-model="form.enabled" type="checkbox" />
          开启按月账单提醒
        </label>
        <label class="day-opt">
          每月提醒日
          <input v-model.number="form.day_of_month" type="number" min="1" max="28" />
          日
        </label>
        <label class="check-opt">
          <input v-model="form.remind_wechat" type="checkbox" />
          检查微信支付
        </label>
        <label class="check-opt">
          <input v-model="form.remind_alipay" type="checkbox" />
          检查支付宝
        </label>
        <label class="check-opt">
          <input v-model="form.remind_bank_accounts" type="checkbox" />
          检查已建银行卡 / 信用卡
        </label>
        <label class="check-opt">
          <input v-model="form.remind_reconciliation" type="checkbox" />
          检查跨来源待对账
        </label>
      </div>
      <div class="settings-actions">
        <button type="button" class="reminder-ghost-btn" @click="settingsOpen = false">
          取消
        </button>
        <button type="submit" class="primary-btn" :disabled="saving">
          {{ saving ? "保存中…" : "保存提醒设置" }}
        </button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.monthly-reminder {
  background: var(--surface, #fff);
  border: 1px solid var(--line, #dbe4f0);
  border-radius: 14px;
  padding: 14px 16px;
  margin-bottom: 18px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.monthly-reminder.complete {
  border-color: #bbf7d0;
  background: #f8fffb;
}

.reminder-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.reminder-title {
  display: flex;
  align-items: center;
  gap: 10px;
}

.reminder-title strong {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 0.95rem;
}

.reminder-title small {
  display: block;
  font-size: 0.8rem;
  margin-top: 2px;
}

.icon-ok {
  color: #16a34a;
  flex-shrink: 0;
}

.icon-warn {
  color: #2563eb;
  flex-shrink: 0;
}

.icon-muted {
  color: #94a3b8;
  flex-shrink: 0;
}

.reminder-pill {
  font-size: 0.75rem;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background: #eff6ff;
  color: #1d4ed8;
}

.reminder-pill.ok {
  background: #dcfce7;
  color: #15803d;
}

.reminder-head-actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.reminder-ghost-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 1px solid var(--line, #cbd5e1);
  background: transparent;
  color: var(--muted, #475569);
  border-radius: 8px;
  padding: 4px 10px;
  font-size: 0.82rem;
  cursor: pointer;
}

.reminder-ghost-btn:hover {
  background: #f1f5f9;
}

.coverage-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.coverage-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 0.82rem;
  text-decoration: none;
  color: inherit;
  border: 1px solid #e2e8f0;
  background: #f8fafc;
}

.coverage-chip.complete {
  border-color: #bbf7d0;
  background: #f0fdf4;
  color: #166534;
}

.coverage-chip.pending_batch {
  border-color: #fde68a;
  background: #fffbeb;
  color: #92400e;
}

.coverage-chip.missing {
  border-style: dashed;
  color: #475569;
}

.coverage-chip small {
  font-weight: 600;
  opacity: 0.85;
}

.reminder-items {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.reminder-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  font-size: 0.86rem;
}

.reminder-item.warning {
  background: #fffbeb;
  border-color: #fde68a;
}

.item-icon {
  color: #2563eb;
  flex-shrink: 0;
}

.reminder-item.warning .item-icon {
  color: #d97706;
}

.item-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex: 1;
  min-width: 0;
}

.item-copy span {
  font-size: 0.8rem;
}

.item-action {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
  font-size: 0.82rem;
  font-weight: 600;
  color: var(--accent, #2563eb);
  text-decoration: none;
}

.item-action:hover {
  text-decoration: underline;
}

.reminder-settings {
  border-top: 1px dashed var(--line, #cbd5e1);
  padding-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.settings-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 12px 18px;
  align-items: center;
  font-size: 0.85rem;
}

.check-opt,
.day-opt {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.day-opt input {
  width: 58px;
  padding: 3px 6px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  font: inherit;
}

.settings-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
