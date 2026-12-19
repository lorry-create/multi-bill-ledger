<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { X } from "@lucide/vue";
import { api, ApiError } from "../api";
import type {
  ResolvedCategory, RuleSuggestionApplyResult, RuleSuggestionItem, RuleSuggestionScanResult,
} from "../api";
import { categories, sources } from "../format";
import { auth, errorText, withCsrfRetry } from "../session";
import PlatformLogo from "./PlatformLogo.vue";

type CheckedSuggestion = RuleSuggestionItem & { selected: boolean; category: ResolvedCategory; error?: string };
const props = defineProps<{ refreshRules: () => Promise<boolean> }>();
const emit = defineEmits<{ close: []; manual: []; viewRule: [id: string] }>();
const dialog = ref<HTMLDialogElement>();
const heading = ref<HTMLElement>();
const result = ref<RuleSuggestionScanResult>();
const candidates = ref<CheckedSuggestion[]>([]);
const receipt = ref<RuleSuggestionApplyResult>();
const receiptLabels = ref<Record<string, string>>({});
const scanError = ref("");
const applyError = ref("");
const loading = ref(false);
const saving = ref(false);
const invalidSnapshot = ref(false);
const refreshingRules = ref(false);
const refreshFailed = ref(false);
const userId = auth.session?.user.id;
let active = true;
let expiryTimer: number | undefined;

const resolvedCategories = Object.entries(categories).filter(([category]) => category !== "pending");
const selected = computed(() => candidates.value.filter((item) => item.selected));
const allSelected = computed(() => !!candidates.value.length && selected.value.length === candidates.value.length);
const canEdit = computed(() => !loading.value && !saving.value && !receipt.value && !invalidSnapshot.value);
const firstCreated = computed(() => receipt.value?.items.find((item) => item.outcome === "created")?.rule_id);
const receiptText = computed(() => {
  const saved = receipt.value;
  if (!saved) return "";
  if (!saved.created_count) return "所选商户已存在规则，本次新增 0 条。";
  return `已新增 ${saved.created_count} 条，${saved.already_exists_count} 条已有规则已跳过。`;
});

const sameSession = () => active && !!userId && userId === auth.session?.user.id;

async function scan() {
  if (!sameSession() || loading.value || saving.value) return;
  if (!receipt.value && candidates.value.some((item) => item.selected || item.category !== item.suggested_category)
    && !window.confirm("重新生成会清空本次核对，继续吗？")) return;
  loading.value = true;
  scanError.value = "";
  try {
    const scanned = await withCsrfRetry((token) => {
      if (!sameSession()) throw new Error("登录账号已切换");
      return api.scanRuleSuggestions({ body: { mode: "local" } }, token);
    });
    if (!sameSession()) return;
    window.clearTimeout(expiryTimer);
    invalidSnapshot.value = false;
    if (scanned.expires_at) {
      expiryTimer = window.setTimeout(() => { invalidSnapshot.value = true; }, Date.parse(scanned.expires_at) - Date.now());
    }
    receipt.value = undefined;
    receiptLabels.value = {};
    refreshFailed.value = false;
    applyError.value = "";
    result.value = scanned;
    candidates.value = scanned.items.map((item) => ({ ...item, selected: false, category: item.suggested_category }));
  } catch (cause) {
    if (sameSession()) scanError.value = errorText(cause);
  } finally {
    if (sameSession()) loading.value = false;
  }
}

function toggleAll() {
  if (!canEdit.value) return;
  const checked = !allSelected.value;
  for (const item of candidates.value) item.selected = checked;
}

async function reloadRules() {
  if (!sameSession() || refreshingRules.value) return;
  refreshingRules.value = true;
  try {
    const loaded = await props.refreshRules();
    if (sameSession()) refreshFailed.value = !loaded;
  } catch {
    if (sameSession()) refreshFailed.value = true;
  } finally {
    if (sameSession()) refreshingRules.value = false;
  }
}

async function apply() {
  if (!sameSession() || !canEdit.value || !selected.value.length) return;
  const submitted = [...selected.value];
  for (const item of candidates.value) item.error = "";
  applyError.value = "";
  saving.value = true;
  try {
    const saved = await withCsrfRetry((token) => {
      if (!sameSession()) throw new Error("登录账号已切换");
      return api.applyRuleSuggestions({ body: { items: submitted.map(({ candidate_token, category }) => ({ candidate_token, category })) } }, token);
    });
    if (!sameSession()) return;
    receipt.value = saved;
    receiptLabels.value = Object.fromEntries(saved.items.map(({ index, outcome }) => [submitted[index].candidate_token, {
      created: "已采纳", already_exists: "已有规则", duplicate_request: "重复项已跳过",
    }[outcome]]));
    void reloadRules();
  } catch (cause) {
    if (!sameSession()) return;
    applyError.value = errorText(cause);
    if (cause instanceof ApiError) {
      if (cause.status === 404 || cause.status === 409) invalidSnapshot.value = true;
      if (cause.status === 422) {
        for (const field of cause.payload.error.details.fields ?? []) {
          const match = /^items\[(\d+)\]/.exec(field.field);
          const item = match && submitted[Number(match[1])];
          if (item) item.error = field.message;
        }
      }
    }
  } finally {
    if (sameSession()) saving.value = false;
  }
}

function close() {
  if (!saving.value) emit("close");
}

onMounted(() => {
  dialog.value?.showModal();
  heading.value?.focus();
  void scan();
});
onBeforeUnmount(() => {
  active = false;
  window.clearTimeout(expiryTimer);
  dialog.value?.close();
});
</script>

<template>
  <dialog ref="dialog" class="edit-dialog suggestion-dialog" aria-labelledby="rule-suggestion-title" @cancel.prevent="close">
    <div class="suggestion-layout">
      <header class="dialog-head suggestion-head">
        <div>
          <h2 id="rule-suggestion-title" ref="heading" tabindex="-1">智能生成规则建议</h2>
          <p>从已入账账单识别商户。核对后采纳，规则用于后续导入。</p>
        </div>
        <button type="button" class="icon-btn" aria-label="关闭规则建议" :disabled="saving" @click="close">
          <X :size="20" />
        </button>
      </header>
      <div class="suggestion-body" :aria-busy="loading || saving">
        <p v-if="loading" role="status">正在读取已入账账单，生成分类建议…</p>
        <p v-if="scanError" class="alert error" role="alert">{{ scanError }}</p>
        <template v-if="result">
          <p>已扫描 {{ result.scope.scanned_count }} 笔已入账账单</p>
          <p v-if="result.scope.truncated" class="muted">本次仅扫描最近入账的 {{ result.scope.limit }} 笔。</p>
          <p v-if="result.candidate_limit_reached" class="muted">本次最多展示 100 条，可采纳后重新扫描。</p>
          <p v-if="result.exclusions.aggregator_transactions" class="alert" role="status">
            已跳过 {{ result.exclusions.aggregator_transactions }} 笔支付渠道流水（{{ result.exclusions.aggregator_merchants }} 个平台商户组合）。例如支付宝、财付通或银联清算，这类名称可能对应多个实际商户。
          </p>
          <p v-if="result.exclusions.existing_rule_merchants" class="muted">
            已跳过 {{ result.exclusions.existing_rule_merchants }} 个已有规则的商户组合，含停用规则。
          </p>
          <p v-if="result.exclusions.unreadable_transactions" class="muted">
            有 {{ result.exclusions.unreadable_transactions }} 笔账单暂无法读取，已跳过。
          </p>
          <p v-if="result.exclusions.ambiguous_merchants || result.exclusions.unrecognized_merchants" class="muted">
            已跳过分类依据冲突或未命中词典的商户。
          </p>
          <div v-if="!candidates.length && !loading" class="empty-state">
            <strong>{{ result.scope.scanned_count ? "暂时没有可生成的分类规则" : "还没有已入账账单" }}</strong>
            <span v-if="!result.scope.scanned_count">请先核对并确认导入，再生成建议。</span>
            <button type="button" class="secondary-btn" @click="emit('manual')">手动新增规则</button>
          </div>
          <template v-if="candidates.length">
            <label class="suggestion-select-all">
              <input type="checkbox" :checked="allSelected" :indeterminate.prop="!!selected.length && !allSelected"
                :disabled="!canEdit" @change="toggleAll" /> 全选当前建议
            </label>
            <ul class="suggestion-list">
              <li v-for="item in candidates" :key="item.candidate_token" class="suggestion-row">
                <label class="suggestion-pick">
                  <input v-model="item.selected" type="checkbox" :disabled="!canEdit"
                    :aria-label="`采纳 ${sources[item.source]} ${item.merchant_normalized}`" />
                  <PlatformLogo :source="item.source" :size="28" />
                  <span><strong>{{ item.merchant_normalized }}</strong><small>{{ sources[item.source] }} · 本地识别</small></span>
                </label>
                <p>{{ item.reason }} · 已入账支出 {{ item.match_count }} 笔<span v-if="item.evidence_count < item.match_count">，其中 {{ item.evidence_count }} 笔支持此建议</span></p>
                <label class="suggestion-category">
                  <span>采纳类别</span>
                  <select v-model="item.category" :disabled="!canEdit"
                    :aria-label="`修改 ${sources[item.source]} ${item.merchant_normalized} 的建议类别`"
                    :aria-invalid="!!item.error" @change="item.error = ''">
                    <option v-for="[category, label] in resolvedCategories" :key="category" :value="category">{{ label }}</option>
                  </select>
                </label>
                <small v-if="item.category !== item.suggested_category" class="muted">已修改建议类别</small>
                <small v-if="receiptLabels[item.candidate_token]" class="muted">{{ receiptLabels[item.candidate_token] }}</small>
                <p v-if="item.error" class="alert error" role="alert">{{ item.error }}</p>
              </li>
            </ul>
          </template>
        </template>
        <p v-if="applyError" class="alert error" role="alert">{{ applyError }}</p>
        <p v-else-if="invalidSnapshot && !receipt" class="alert" role="status">规则建议已过期，请重新生成。</p>
        <div v-if="receipt" class="alert" role="status">
          {{ receiptText }}<span v-if="receipt.duplicate_request_count">另跳过 {{ receipt.duplicate_request_count }} 条重复项。</span>
        </div>
        <p v-if="refreshFailed" class="alert" role="status">
          规则已保存，列表暂未刷新。
          <button type="button" class="text-btn" :disabled="refreshingRules" @click="reloadRules">刷新规则列表</button>
        </p>
      </div>
      <footer class="suggestion-footer">
        <p v-if="!receipt" class="muted" aria-live="polite">已选 {{ selected.length }} 条 · 采纳后用于后续导入</p>
        <button type="button" class="secondary-btn" :disabled="loading || saving || refreshingRules" @click="scan">
          {{ scanError ? "重试生成" : "重新生成" }}
        </button>
        <button v-if="receipt && firstCreated" type="button" class="primary-btn"
          :disabled="refreshingRules || refreshFailed" @click="emit('viewRule', firstCreated)">查看新增规则</button>
        <button v-else-if="!receipt" type="button" class="primary-btn" :disabled="!canEdit || !selected.length" @click="apply">
          {{ saving ? "正在采纳…" : `采纳所选规则（${selected.length}）` }}
        </button>
        <button v-else type="button" class="primary-btn" @click="close">完成</button>
      </footer>
    </div>
  </dialog>
</template>

<style scoped>
.suggestion-dialog {
  width: min(720px, calc(100% - 24px));
  margin: auto;
  padding: 0;
  border: 1px solid #cddceb;
  overflow: hidden;
  color: inherit;
}
.suggestion-dialog::backdrop { background: rgb(25 25 35 / 32%); backdrop-filter: blur(5px); }
.suggestion-layout { display: flex; flex-direction: column; max-height: min(85dvh, 780px); }
.suggestion-head, .suggestion-body, .suggestion-footer { padding: 14px 20px; }
.suggestion-head { margin: 0; }
.suggestion-head p { margin: 4px 0 0; }
.suggestion-body { overflow: auto; border-block: 1px solid #dfebf6; }
.suggestion-body > :first-child { margin-top: 0; }
.suggestion-select-all, .suggestion-pick, .suggestion-category { display: flex; align-items: center; gap: 8px; }
.suggestion-list { padding: 0; margin: 8px 0; list-style: none; }
.suggestion-row { border-top: 1px solid #dfebf6; padding-block: 12px; overflow-wrap: anywhere; }
.suggestion-pick small { display: block; }
.suggestion-row p { margin: 6px 0; }
.suggestion-footer { display: flex; flex-wrap: wrap; justify-content: flex-end; align-items: center; gap: 8px; }
.suggestion-footer p { margin: 0 auto 0 0; }
@media (max-width: 520px) {
  .suggestion-head, .suggestion-body, .suggestion-footer { padding-inline: 12px; }
  .suggestion-footer p { width: 100%; }
}
</style>
