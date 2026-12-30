<template>
  <button class="theme-picker" type="button" @click="toggleTheme" :aria-label="dark?'切换浅色模式':'切换深色模式'" :title="dark?'切换浅色模式':'切换深色模式'"><Glyph :name="dark?'sun':'moon'"/></button>
  <main v-if="pending || (!user && !anonymous)" class="sign-in">
    <section class="welcome">
      <div class="brand"><span class="brand-mark"><Glyph name="layers" /></span><span class="brand-name">知识中枢</span></div>
      <div class="welcome-copy">
        <img src="./knowledge.svg" alt="" />
        <h2>企业知识库平台</h2>
        <p>集中管理企业文档，快速检索所需知识</p>
      </div>
    </section>
    <section class="identity-card">
      <p v-if="pending">正在连接知识库…</p>
      <template v-else-if="unavailable">
        <p class="danger" role="alert">无法获取登录配置，请检查后端服务。</p>
        <button @click="connect">重试</button>
      </template>
      <form v-else @submit.prevent="login">
        <div class="login-title"><h1>欢迎登录</h1><p>请使用企业账号登录知识中枢</p></div>
        <label for="login-user">用户名</label>
        <div class="login-field"><Glyph name="user"/><input id="login-user" v-model.trim="username" placeholder="请输入用户名" autocomplete="username" required maxlength="64" /></div>
        <label for="login-secret">密码</label>
        <div class="login-field"><Glyph name="lock"/><input id="login-secret" v-model="password" :type="reveal ? 'text' : 'password'" placeholder="请输入密码" required maxlength="128" autocomplete="current-password" />
          <button type="button" class="eye" :aria-label="reveal ? '隐藏密码' : '显示密码'" @click="reveal = !reveal"><Glyph :name="reveal ? 'hidden' : 'eye'" /></button>
        </div>
        <p v-if="message" role="status">{{ message }}</p>
        <button class="login-submit" :disabled="busy">{{ busy ? '登录中…' : '登录' }} <Glyph name="arrow"/></button>
        <div class="privacy"><Glyph name="shield"/>登录后仅可查看已授权的知识内容</div>
      </form>
    </section>
  </main>
  <App v-else :account-version="accountVersion" @accounts="panel.open('users')" :tenancy="tenancy" :can-write="can('write')" :can-delete="can('delete_base')">
    <template v-if="user">
      <div class="side-profile"><b>{{ user.username.slice(0,1).toUpperCase() }}</b><span class="identity-name">{{ user.username }}<small>{{ user.tenant ? user.tenant + ' · ' : '' }}{{ roles[user.role] }}</small></span></div>

      <button v-if="!tenancy && can('accounts')" class="quiet-button" @click="panel.open('users')"><Glyph name="team"/>账号管理</button>
      <button class="quiet-button" @click="panel.open('password')"><Glyph name="lock"/>修改密码</button>
      <button class="quiet-button" :disabled="busy" @click="logout"><Glyph name="exit"/>退出登录</button>
      <AccountPanel @closed="accountVersion++" ref="panel" :user="user" :roles="roles" @changed="end('密码已更新，请重新登录。')" />
    </template>
  </App>
</template>

<script setup>
import { onMounted, onUnmounted, ref } from 'vue'
import App from './App.vue'
const accountVersion=ref(0)
const dark=ref(false)
try { dark.value=localStorage.getItem('knowledge.theme')==='dark' } catch {}
function setTheme(){ document.documentElement.dataset.theme=dark.value?'dark':'light' }
function toggleTheme(){
  dark.value=!dark.value
  setTheme()
  try{localStorage.setItem('knowledge.theme',document.documentElement.dataset.theme)}catch{}
}
setTheme()
import AccountPanel from './components/AccountPanel.vue'
import { accountRequest, setToken } from './lib/knowledge'

const reveal = ref(false)
const tenancy = ref(false)
const roles = { employee: '普通员工', manager: '知识库管理员', admin: '企业管理员' }
const username = ref(''), password = ref(''), user = ref(null), panel = ref(null)
const pending = ref(true), unavailable = ref(false), anonymous = ref(false)
const busy = ref(false), message = ref('')
let timer
const can = right => anonymous.value || user.value?.permissions.includes(right)
async function connect() {
  pending.value = true
  try {
    const data = await accountRequest('status')
    unavailable.value = typeof data.enabled !== 'boolean'
    anonymous.value = data.enabled === false
  } catch { unavailable.value = true }
  finally { pending.value = false }
}
function end(text) {
  reveal.value = false
  clearTimeout(timer)
  setToken('')
  user.value = null
  password.value = ''
  message.value = text
}
function expired() { end('登录已失效，请重新登录。') }
async function login() {
  if (busy.value) return
  busy.value = true
  try {
    const data = await accountRequest('login', 'POST', { username: username.value, password: password.value })
    setToken(data.access_token)
    const organization = await accountRequest('organization')
    tenancy.value = organization.tenancy
    user.value = { ...data.user, ...organization }
    timer = setTimeout(expired, data.expires_in * 1000)
  } catch (e) { setToken(''); message.value = e.message }
  finally { reveal.value = false; busy.value = false; password.value = '' }
}
async function logout() {
  busy.value = true
  try { await accountRequest('logout', 'POST'); end('已退出登录。') }
  catch { end('本机已退出，未能确认服务端会话状态。') }
  finally { busy.value = false }
}
onMounted(() => {
  window.addEventListener('knowledge-session-ended', expired)
  connect()
})
onUnmounted(() => {
  reveal.value = false
  clearTimeout(timer)
  window.removeEventListener('knowledge-session-ended', expired)
})
</script>

