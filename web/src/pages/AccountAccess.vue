<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useRoute, RouterLink } from "vue-router";
import { ApiError, isDemo } from "../api";
import { auth, errorText } from "../session";
import { ArrowLeft } from "@lucide/vue";
import BrandMark from "../components/BrandMark.vue";
import ParticleField from "../components/ParticleField.vue";

const route = useRoute();
const reset = computed(() => route.path === "/reset-password");
const username = ref(""), phone = ref(""), password = ref(""), confirmation = ref("");
const captcha = ref(""), captchaId = ref(""), image = ref("");
const error = ref(""), success = ref(""), busy = ref(false), loadingImage = ref(false);
const passwordVisible = ref(false);
let imageVersion = 0;

async function request(path: string, body?: unknown) {
  const response = await fetch("/api/auth/" + path, {
    method: body ? "POST" : "GET", credentials: "include", cache: "no-store",
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const payload = await response.json();
  if (!response.ok) throw new ApiError(response.status, payload);
  return payload;
}
async function refreshImage() {
  const version = ++imageVersion;
  captcha.value = ""; captchaId.value = ""; image.value = "";
  if (isDemo) { error.value = "请连接真实后端后注册或重置密码。"; return; }
  loadingImage.value = true;
  try {
    const value = await request("captcha?purpose=" + (reset.value ? "reset" : "register"));
    if (version !== imageVersion) return;
    captchaId.value = value.captcha_id;
    image.value = value.image;
  } catch (cause) { if (version === imageVersion) error.value = errorText(cause); }
  finally { if (version === imageVersion) loadingImage.value = false; }
}
async function submit() {
  error.value = ""; success.value = "";
  if (password.value !== confirmation.value) { error.value = "两次输入的密码不一致。"; return; }
  if (!/[A-Za-z]/.test(password.value) || !/\d/.test(password.value)) {
    error.value = "密码须同时包含字母和数字。"; return;
  }
  busy.value = true;
  const recovering = reset.value;
  try {
    const value = await request(recovering ? "reset-password" : "register", {
      username: username.value.trim(), phone: phone.value.trim(),
      password: password.value, confirm_password: confirmation.value,
      captcha_id: captchaId.value, captcha: captcha.value,
    });
    if (recovering) auth.session = null;
    success.value = value.message;
    password.value = ""; confirmation.value = ""; captcha.value = "";
    captchaId.value = ""; image.value = "";
  } catch (cause) {
    error.value = errorText(cause);
    await refreshImage();
  } finally { busy.value = false; }
}
watch(reset, () => {
  error.value = ""; success.value = ""; password.value = ""; confirmation.value = "";
  void refreshImage();
});
onMounted(refreshImage);
</script>

<template>
  <main class="access-page">
    <div v-flow-in-view class="workspace-atmosphere access-atmosphere" aria-hidden="true"><ParticleField ambient /></div>
    <section class="access-card" :aria-label="reset ? '重置密码' : '注册账号'">
      <header class="access-top"><BrandMark class="access-mark" /><RouterLink to="/login" class="back-link"><ArrowLeft :size="15" />返回登录</RouterLink></header>
      <h1>{{ reset ? "重置密码" : "注册归账账号" }}</h1>
      <p>{{ reset ? "填写账号和绑定手机号，验证后设置新密码。" : "创建自己的账本，账号支持字母、数字和下划线。" }}</p>
      <div v-if="success" role="status" class="access-success">
        <p>{{ success }}</p>
        <RouterLink to="/login" class="primary-btn">去登录</RouterLink>
      </div>
      <form v-else @submit.prevent="submit">
        <fieldset :disabled="busy">
          <label for="access-username">账号</label>
          <input id="access-username" v-model="username" required minlength="3" maxlength="32"
            pattern="[A-Za-z0-9_]{3,32}" autocomplete="username" placeholder="3–32 位字母、数字或下划线" />
          <label for="access-phone">{{ reset ? "绑定手机号" : "手机号" }}</label>
          <input id="access-phone" v-model="phone" type="tel" inputmode="tel" autocomplete="tel-national"
            required pattern="1[3-9][0-9]{9}" maxlength="11" placeholder="11 位中国大陆手机号" />
          <label for="access-password">{{ reset ? "新密码" : "设置密码" }}</label>
          <input id="access-password" v-model="password" :type="passwordVisible ? 'text' : 'password'"
            required minlength="8" maxlength="128" autocomplete="new-password" placeholder="8–128 位，包含字母和数字" />
          <label for="access-confirm">确认密码</label>
          <input id="access-confirm" v-model="confirmation" :type="passwordVisible ? 'text' : 'password'"
            required minlength="8" maxlength="128" autocomplete="new-password" placeholder="再次输入密码" />
          <label class="show-password"><input v-model="passwordVisible" type="checkbox" />显示密码</label>
          <label for="access-captcha">图片验证码</label>
          <div class="captcha-row">
            <input id="access-captcha" v-model="captcha" required maxlength="5" autocomplete="off"
              placeholder="输入图片字符" />
            <button type="button" class="captcha-button" :disabled="loadingImage" aria-label="换一张验证码" @click="refreshImage">
              <img v-if="image" :src="image" alt="验证码图片，无法辨认时点击换一张" width="210" height="72" />
              <span v-else>{{ loadingImage ? "正在加载…" : "加载验证码" }}</span>
            </button>
          </div>
          <small>不区分大小写，5 分钟有效。点击图片可换一张。</small>
          <p v-if="error" class="form-error" role="alert">{{ error }}</p>
          <button type="submit" class="primary-btn access-submit" :disabled="!captchaId || loadingImage">
            {{ busy ? "正在提交…" : reset ? "确认重置密码" : "创建账号" }}
          </button>
        </fieldset>
      </form>
      <p v-if="reset" class="access-note">旧演示账号未绑定手机号时，需由管理员处理。请妥善保管账号和手机号。</p>
      <RouterLink v-if="!success" :to="reset ? '/register' : '/reset-password'">
        {{ reset ? "注册新账号" : "忘记密码？" }}
      </RouterLink>
    </section>
  </main>
</template>

<style scoped>
.access-page { min-height:100vh; padding:40px 20px; background:#f3f7fc; display:grid; place-items:center; }
.access-card { width:min(100%,480px); padding:30px; border:1px solid #dce5f1; border-radius:20px; background:white; box-shadow:0 16px 40px #1836500a; }
h1 { margin:18px 0 8px; font-size:28px; }
p { color:#52677e; line-height:1.6; }
fieldset { padding:0; margin:0; border:0; min-width:0; }
label { display:block; margin:14px 0 6px; font-weight:600; }
input:not([type=checkbox]) { width:100%; min-width:0; border:1px solid #c8d7e8; border-radius:9px; padding:11px; background:#fafcff; box-sizing:border-box; }
input:focus { outline:2px solid #8cb5ed; outline-offset:1px; }
.show-password { display:flex; gap:8px; align-items:center; font-size:13px; }
.captcha-row { display:flex; gap:12px; align-items:center; }
.captcha-row input { flex:1; }
.captcha-button { padding:0; border:1px solid #dce5f1; border-radius:8px; background:#eef4fb; width:180px; flex-shrink:0; overflow:hidden; min-height:56px; }
.captcha-button img { display:block; width:100%; height:auto; }
small,.access-note { color:#63758a; font-size:12px; }
.access-submit { margin:20px 0 14px; width:100%; justify-content:center; }
.access-success { padding:12px 0 22px; }
.access-page { position: relative; isolation: isolate; min-height: 100dvh; background: #f3f7fd; }
.access-atmosphere { inset: 0; height: 100%; max-height: 900px; mask-image: linear-gradient(#000, #0009, transparent); }
.access-card { position: relative; z-index: 1; width: min(100%, 500px); padding: 32px 36px; border-radius: 25px; border-color: #ffffff; background: #ffffffed; box-shadow: 0 18px 50px #284f7e12, inset 0 0 0 1px #dce8f4; }
.access-top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 24px; }
.access-mark { width: 43px; height: 43px; }
.access-top .back-link { display: inline-flex; gap: 6px; align-items: center; min-height: 44px; color: #416795; font-size: 13px; }
.access-card h1 { color: #203d60; font-size: 29px; letter-spacing: -.03em; }
.access-card > p { margin-bottom: 23px; font-size: 13px; }
.access-card label { font-size: 13px; color: #2e4d70; }
.access-card input:not([type='checkbox']) { min-height: 47px; padding-inline: 13px; border-radius: 11px; background: #f6faff; border-color: #d2e0f0; transition: border-color .18s ease, background-color .18s ease; }
.access-card input:focus { background: #fff; outline: 2px solid #a8c9f2; border-color: #5186c9; }
.access-card .captcha-row { gap: 10px; }
.access-card .captcha-button { width: 44%; min-height: 48px; border-radius: 11px; }
.access-card .access-submit { min-height: 48px; border-radius: 12px; background-image: linear-gradient(125deg, #3473c5, #326fca 52%, #285fae); }
@media(max-width:480px) { .access-card { padding:22px; } .captcha-button { width:145px; } }
</style>
