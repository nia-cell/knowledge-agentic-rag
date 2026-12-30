<template>
  <dialog ref="dialog" class="account-panel" aria-labelledby="account-title" @cancel="guard" @close="reset(); emit('closed')">
    <header>
      <h2 id="account-title">{{ titles[mode] }}</h2>
      <button type="button" class="quiet-button" :disabled="busy" @click="dialog.close()">关闭</button>
    </header>
    <p v-if="error" role="alert" class="danger">{{ error }}</p>
    <p v-if="note" role="status">{{ note }}</p>
    <template v-if="mode === 'users'">
      <div class="account-row">
        <span>{{ users.length }} 个账号</span>
        <button :disabled="busy" @click="edit(null)">新建账号</button>
      </div>
      <p v-if="busy">正在读取账号…</p>
      <div v-for="item in users" :key="item.id" class="account-row">
        <div><strong>{{ item.username }}</strong><small>{{ roles[item.role] }} · {{ item.enabled ? '正常' : '已停用' }}</small></div>
        <span v-if="item.id === user.id">当前账号</span>
        <button v-else class="quiet-button" :disabled="busy" @click="edit(item)">编辑</button>
      </div>
    </template>
    <form v-else @submit.prevent="save">
      <template v-if="mode !== 'password'">
        <label>用户名<input v-model.trim="name" :disabled="!!target" required pattern="[a-zA-Z0-9_.\-]{3,64}" maxlength="64" autocomplete="off" /></label>
        <small v-if="!target">3 至 64 位，可使用英文字母、数字、点、下划线和短横线。</small>
        <label>角色<select v-model="role"><option v-for="(label, key) in roles" :key="key" :value="key">{{ label }}</option></select></label>
        <small>{{ rights[role] }}</small>
        <label v-if="target">账号状态<select v-model="enabled"><option :value="true">正常</option><option :value="false">停用</option></select></label>
      </template>
      <label v-else>当前密码<input v-model="old" type="password" autocomplete="current-password" required maxlength="128" /></label>
      <label>{{ target ? '重置密码（留空保留原密码）' : '新密码' }}
        <input v-model="password" type="password" :required="!target" minlength="12" maxlength="128" placeholder="12 至 128 个字符" autocomplete="new-password" />
      </label>
      <label v-if="password">确认密码<input v-model="confirm" type="password" autocomplete="new-password" required maxlength="128" /></label>
      <small v-if="target">保存后，该账号原有登录会话将失效。</small>
      <footer>
        <button v-if="mode !== 'password'" type="button" class="quiet-button" :disabled="busy" @click="list">返回列表</button>
        <button :disabled="busy">{{ busy ? '保存中…' : '保存' }}</button>
      </footer>
    </form>
  </dialog>
</template>

<script setup>
import { ref } from 'vue'
import { accountRequest } from '../lib/knowledge'
defineProps({ user: Object, roles: Object })
const emit = defineEmits(['changed','closed'])
const titles = { users: '账号管理', create: '新建账号', edit: '编辑账号', password: '修改密码' }
const rights = { employee: '查看文档、分块和检索结果。', manager: '可新建和编辑知识库，企业隔离模式下仅维护自己上传的文档。', admin: '可管理全部账号、删除知识库和重建向量。' }
const dialog = ref(null), mode = ref('users'), users = ref([]), target = ref(null)
const busy = ref(false), error = ref(''), note = ref(''), role = ref('employee'), enabled = ref(true)
const name = ref(''), password = ref(''), old = ref(''), confirm = ref('')
function reset() {
  error.value = note.value = password.value = confirm.value = old.value = ''
  target.value = null
}
function guard(event) { if (busy.value) event.preventDefault() }
function open(action) {
  reset()
  mode.value = action
  dialog.value.showModal()
  if (action === 'users') list()
}
async function list() {
  reset()
  mode.value = 'users'
  busy.value = true
  users.value = []
  try { users.value = await accountRequest('users') }
  catch (e) { error.value = e.message }
  finally { busy.value = false }
}
function edit(item) {
  reset()
  mode.value = item ? 'edit' : 'create'
  target.value = item
  name.value = item?.username ?? ''
  role.value = item?.role ?? 'employee'
  enabled.value = item?.enabled ?? true
}
async function save() {
  if (busy.value) return
  if (password.value !== confirm.value) { error.value = '两次密码不一致'; return }
  busy.value = true
  error.value = ''
  try {
    if (mode.value === 'password') {
      await accountRequest('password', 'PUT', { old_password: old.value, new_password: password.value })
      emit('changed')
      return
    }
    const item = target.value
    const data = { role: role.value, password: password.value || undefined }
    if (item) {
      await accountRequest('users/' + item.id, 'PUT', { ...data, revision: item.revision, enabled: enabled.value })
    } else {
      await accountRequest('users', 'POST', { ...data, username: name.value })
    }
    await list()
    note.value = item ? '账号已更新' : '账号已创建'
  } catch (e) { error.value = e.message }
  finally { busy.value = false }
}
defineExpose({ open })
</script>

<style scoped>
.account-panel { width: min(94vw, 500px); max-height: 86vh; padding: 26px; color: var(--text); background: var(--panel); border: 1px solid var(--line-strong); border-radius: 16px; }
.account-panel::backdrop { background: #000a; }
header, .account-row, footer { display: flex; align-items: center; justify-content: space-between; gap: 14px; }
header { margin-bottom: 22px; }
h2 { font-size: 20px; margin: 0; }
small { display: block; margin-top: 4px; color: var(--text-soft); }
.account-row { border-top: 1px solid var(--line); padding: 14px 0; font-size: 14px; overflow-wrap: anywhere; }
.account-row > :last-child { flex: none; }
footer { justify-content: flex-end; }
</style>
