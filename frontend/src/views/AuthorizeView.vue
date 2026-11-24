<script setup>
import { computed, onMounted, ref } from "vue";
import { useRoute } from "vue-router";
import { PhCursorClick, PhEye, PhPaperPlaneTilt, PhProhibit, PhShieldCheck, PhWarningCircle } from "@phosphor-icons/vue";
import SealLogo from "../components/SealLogo.vue";
import { api } from "../api";
import { session } from "../stores/session";
import { errorText } from "../utils";

const route = useRoute();
const LONG_TTL = 7 * 24 * 3600;
const info = ref(null);
const error = ref("");
const ttl = ref(1800);
const busy = ref(false);

// 只取约定的参数；重复参数（数组）一律当作无效，交给服务端拒绝
const one = (k) => (typeof route.query[k] === "string" ? route.query[k] : "");
const params = computed(() => Object.fromEntries(
  ["client_id", "redirect_uri", "state", "code_challenge", "code_challenge_method"].map((k) => [k, one(k)])));

// 应用名与跳转地址都由服务端给出（登记值），不使用地址栏里的内容
onMounted(async () => {
  try {
    info.value = await api.connectPreview(params.value);
  } catch (e) {
    error.value = errorText(e);
  }
});

async function approve() {
  busy.value = true;
  error.value = "";
  try {
    const long = Number(ttl.value) === LONG_TTL;
    const { redirect_to } = await api.connectApprove({ ...params.value, ttl_seconds: Number(ttl.value), long_lived: long });
    window.location.replace(redirect_to);
  } catch (e) {
    error.value = errorText(e);
    busy.value = false;
  }
}

function deny() {
  busy.value = true;
  window.location.replace(info.value.deny_url);
}
</script>

<template>
  <main id="main" class="consent">
    <section class="panel card">
      <div class="row head"><SealLogo :size="40" /><span class="eyebrow">助手授权</span></div>

      <template v-if="info">
        <h2>{{ info.client_name }} 请求访问您的澜台账户</h2>
        <p class="muted">当前登录：{{ session.user?.name }} {{ session.user?.phone_masked }}</p>

        <ul class="bounds">
          <li class="yes"><PhEye :size="20" aria-hidden="true" /><div><strong>查询</strong><br /><span class="muted">账户余额、流水、收款人、卡片与持有产品</span></div></li>
          <li class="yes"><PhPaperPlaneTilt :size="20" aria-hidden="true" /><div><strong>发起操作</strong><br /><span class="muted">准备转账、支付、理财等操作，须经您确认才会执行</span></div></li>
          <li class="yes"><PhShieldCheck :size="20" aria-hidden="true" /><div><strong>保护性操作</strong><br /><span class="muted">冻结卡片、关闭交易开关、调低额度，可直接生效</span></div></li>
          <li class="yes"><PhCursorClick :size="20" aria-hidden="true" /><div><strong>弹出确认框</strong><br /><span class="muted">由独立的确认执行器弹框，您本人点击（必要时输入验证码）后才执行</span></div></li>
          <li class="no"><PhProhibit :size="20" aria-hidden="true" /><div><strong>不能</strong><br /><span class="muted">自行确认操作，或替您签发、续期授权</span></div></li>
        </ul>

        <div class="field">
          <label for="a-ttl">授权有效期</label>
          <select id="a-ttl" v-model="ttl" class="select" :disabled="busy">
            <option :value="600">10 分钟</option>
            <option :value="1800">30 分钟</option>
            <option :value="3600">60 分钟</option>
            <option :value="LONG_TTL">7 天（长期凭证）</option>
          </select>
          <p v-if="Number(ttl) === LONG_TTL" class="hint">长期凭证 7 天内持续有效，泄露风险更高，不再使用时请及时撤销。</p>
        </div>

        <p class="notice warn">仅在您刚刚从 {{ info.client_name }} 主动发起连接时同意。您可随时在“助手授权”页撤销。</p>
      </template>
      <p v-else-if="!error" class="muted">正在核对授权请求…</p>

      <p v-if="error" class="error-text" role="alert"><PhWarningCircle :size="18" weight="fill" aria-hidden="true" />{{ error }}</p>

      <div v-if="info" class="row actions">
        <button class="btn" type="button" :disabled="busy" @click="deny">取消</button>
        <button class="btn primary" type="button" :disabled="busy" @click="approve">{{ busy ? "处理中…" : "同意授权" }}</button>
      </div>
    </section>
  </main>
</template>

<style scoped>
.consent { min-height: 100vh; display: flex; align-items: center; justify-content: center; padding: var(--space-5) 16px; }
.card { width: 100%; max-width: 520px; display: flex; flex-direction: column; gap: var(--space-4); }
.card h2 { font-size: 1.35rem; }
.field { margin-bottom: 0; }
.bounds { display: flex; flex-direction: column; gap: 14px; }
.bounds li { display: flex; gap: 12px; align-items: flex-start; }
.bounds .yes svg { color: var(--c-success); }
.bounds .no svg { color: var(--risk-blocked); }
.bounds svg { flex: none; margin-top: 3px; }
.actions .btn { flex: 1; }
</style>
