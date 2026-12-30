<template>
  <button type="button" class="quiet-button" :disabled="busy" @click="open">
    <Glyph :name="docId ? 'shield' : 'org'"/> {{ docId ? '文档权限'  : '部门管理' }}
  </button>
  <dialog ref="modal" class="sharing" :aria-labelledby="titleId" @close="emit('closed')" @cancel="guard">
    <header>
      <h2 :id="titleId">{{ docId ? '文档可见范围' : '部门与成员' }}</h2>
      <button class="quiet-button" :disabled="busy" @click="modal.close()">关闭</button>
    </header>
    <p v-if="error" class="danger" role="alert">{{ error }}</p>
    <p v-if="note" role="status">{{ note }}</p>
    <p v-if="busy">处理中…</p>
    <div v-if="data && !busy">
      <template v-if="docId">
        <strong>{{ title }}</strong>
        <p>上传者和本企业管理员始终可读。共享只授予阅读权限。</p>
        <label>可见范围
          <select v-model="mode">
            <option value="private">仅上传者和本企业管理员</option>
            <option value="company">本企业全员</option>
            <option value="selected">指定部门或用户</option>
          </select>
        </label>
        <fieldset v-if="mode === 'selected'">
          <legend>授权部门</legend>
          <small v-if="!data.departments.length">暂无部门，请联系企业管理员创建。</small>
          <label v-for="d in data.departments" :key="d.id" class="choice">
            <input type="checkbox" v-model="groups" :value="d.id" />{{ d.name }}
          </label>
        </fieldset>
      </template>
      <template v-else>
        <form @submit.prevent="create">
          <input v-model.trim="newName" required maxlength="100" aria-label="新部门名称" placeholder="新部门名称" />
          <button :disabled="!newName">创建部门</button>
        </form>
        <label v-if="data.departments.length">选择部门
          <select v-model="department" @change="members">
            <option v-for="d in data.departments" :key="d.id" :value="d.id">{{ d.name }}</option>
          </select>
        </label>
        <p v-else>创建部门后即可从企业账号中选择成员。</p>
      </template>
      <fieldset v-if="docId ? mode === 'selected' : department">
        <legend>{{ docId ? '直接授权用户' : '部门成员' }}</legend>
        <label v-for="u in data.users" :key="u.id" class="choice">
          <input type="checkbox" v-model="users" :value="u.id" />{{ u.username }}
        </label>
      </fieldset>
      <footer>
        <button type="button" class="quiet-button" @click="load">重新读取</button>
        <button v-if="docId || department" :disabled="docId && mode === 'selected' && !users.length && !groups.length" @click="save">
          {{ docId ? '保存权限' : '保存成员' }}
        </button>
      </footer>
    </div>
  </dialog>
</template>

<script setup>
import { ref, useId } from 'vue'
import { accessRequest } from '../lib/knowledge'
const titleId=useId()
const emit=defineEmits(['saved','closed'])
const props = defineProps({ docId: String, title: String })
const modal = ref(), data = ref(), busy = ref(false)
const error = ref(''), note = ref(''), newName = ref(''), department = ref('')
const mode = ref('private'), groups = ref([]), users = ref([])
function guard(e) { if (busy.value) e.preventDefault() }
function members() {
  users.value = [...(data.value.departments.find(d => d.id === department.value)?.users || [])]
}
function open() {
  modal.value.showModal()
  newName.value = ''
  load()
}
async function run(fn) {
  if (busy.value) return
  busy.value = true
  error.value = note.value = ''
  try { await fn() } catch (e) { error.value = e.message }
  finally { busy.value = false }
}
async function read() {
  data.value = null
  data.value = await accessRequest(props.docId ? 'documents/' + props.docId : 'directory')
  if (props.docId) {
    mode.value = data.value.visibility
    groups.value = data.value.selected_departments
    users.value = data.value.selected_users
  } else {
    if (!data.value.departments.some(d => d.id === department.value)) department.value = data.value.departments[0]?.id || ''
    members()
  }
}
function load() { return run(read) }
function create() {
  return run(async () => {
    department.value = (await accessRequest('departments','POST',{ name:newName.value })).id
    newName.value = ''
    emit('saved')
    await read()
    note.value = '已创建部门，请选择成员并保存。'
  })
}
function save() {
  return run(async () => {
    if (props.docId) {
      const selected = mode.value === 'selected'
      await accessRequest('documents/' + props.docId,'PUT',{
        visibility:mode.value, revision:data.value.revision,
        users:selected ? users.value : [], departments:selected ? groups.value : []
      })
    } else {
      await accessRequest('departments/' + department.value + '/members','PUT',{
        users:users.value, version:data.value.version
      })
    }
    emit('saved')
    await read()
    note.value = '已保存，后续检索将使用最新权限。'
  })
}
</script>

<style scoped>
.sharing { width:min(94vw,500px); max-height:88vh; padding:26px; border:1px solid var(--line-strong); border-radius:16px; background:var(--panel); color:var(--text); }
.sharing::backdrop { background:#000a }
header,footer,form,.choice { display:flex; align-items:center; gap:12px }
header, footer { justify-content:space-between }
header, form { margin-bottom:20px }
footer, fieldset { margin-top:20px }
h2 { margin:0; font-size:20px }
p, label, small { font-size:14px; color:var(--text-soft); overflow-wrap:anywhere }
strong { overflow-wrap:anywhere }
select { width:100%; margin-top:8px }
fieldset { border:1px solid var(--line-strong); border-radius:10px; max-height:26vh; overflow:auto }
.choice { padding:7px 0 }
.choice input { width:16px; height:16px; accent-color:var(--accent) }
button { white-space:nowrap }
</style>
