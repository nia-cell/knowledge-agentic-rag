<template>
  <section class="knowledge-base-bar" aria-label="当前知识库">
    <label for="knowledge-base-select">当前知识库</label>
    <select id="knowledge-base-select" :value="selectedId" :disabled="busy || loading || creating || deleting || preparingDelete || !bases.length" @change="choose">
      <option v-if="!bases.length" value="">{{ loading ? '加载中…' : '暂无知识库' }}</option>
      <option v-for="base in bases" :key="base.id" :value="base.id">{{ base.name }}</option>
    </select>
    <button type="button" class="quiet-button" :disabled="busy || loading || creating || deleting || preparingDelete" @click="openCreate">新建知识库</button>
    <button type="button" class="delete-button" :disabled="busy || loading || creating || deleting || preparingDelete || !selectedId" @click="openDelete">{{ preparingDelete ? '读取中…' : '删除知识库' }}</button>
    <button v-if="errorMessage" type="button" class="mini-button" :disabled="busy || loading" @click="loadBases">重新加载</button>
    <p v-if="errorMessage" class="danger" role="alert">{{ errorMessage }}</p>
    <dialog ref="dialog" class="base-dialog" aria-labelledby="base-create-title" @cancel="cancelDialog">
      <form @submit.prevent="createBase">
        <h3 id="base-create-title">新建知识库</h3>
        <label>知识库名称<input v-model="name" required maxlength="100" :disabled="creating" /></label>
        <label>描述（选填）<textarea v-model="description" rows="3" :disabled="creating"></textarea></label>
        <p v-if="createError" class="danger" role="alert">{{ createError }}</p>
        <div class="base-dialog-actions">
          <button type="button" class="quiet-button" :disabled="creating" @click="dialog.close()">取消</button>
          <button type="submit" :disabled="creating || !name.trim()">{{ creating ? '创建中…' : '创建并切换' }}</button>
        </div>
      </form>
    </dialog>
    <dialog ref="deleteDialog" class="delete-dialog" aria-labelledby="delete-base-title" @cancel="cancelDeleteDialog">
      <h3 id="delete-base-title">删除知识库？</h3>
      <p>确定删除「{{ deleteTarget?.name }}」吗？</p>
      <p>将删除 {{ deleteTarget?.document_count ?? 0 }} 篇文档和 {{ deleteTarget?.total_chunks ?? 0 }} 个知识片段，以及对应的父块、向量和增强缓存。此操作无法撤销。</p>
      <p v-if="deleteError" class="danger" role="alert">{{ deleteError }}</p>
      <div class="delete-dialog-actions">
        <button type="button" class="quiet-button" :disabled="deleting" @click="deleteDialog.close()">取消</button>
        <button v-if="deleteConflict" type="button" class="quiet-button" :disabled="deleting" @click="reloadAfterConflict">刷新列表</button>
        <button type="button" class="delete-button" :disabled="busy || deleting || deleteConflict" @click="confirmDelete">{{ deleting ? '正在删除…' : '确认删除知识库' }}</button>
      </div>
    </dialog>
  </section>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { DEFAULT_KB_ID, requestKnowledgeBases, createKnowledgeBase, deleteKnowledgeBase } from '../lib/knowledge'

const props = defineProps({
  selectedId: { type: String, default: '' },
  busy: { type: Boolean, default: false },
})
const emit = defineEmits(['select', 'busy', 'deleted'])
const bases = ref([])
const loading = ref(false)
const creating = ref(false)
const name = ref('')
const description = ref('')
const errorMessage = ref('')
const createError = ref('')
const dialog = ref(null)
const deleting = ref(false)
const preparingDelete = ref(false)
const deleteTarget = ref(null)
const deleteDialog = ref(null)
const deleteError = ref('')
const deleteConflict = ref(false)
const storageKey = 'knowledge.currentBase'
function savedSelection() {
  try { return localStorage.getItem(storageKey) } catch { return null }
}
function select(base) {
  try {
    if (base) localStorage.setItem(storageKey, base.id)
    else localStorage.removeItem(storageKey)
  } catch { /* 隐私模式下不影响知识库选择 */ }
  emit('select', base)
}
function choose(event) {
  if (props.busy) return
  select(bases.value.find(base => base.id === event.target.value) || null)
}
async function loadBases() {
  if (loading.value || props.busy) return
  loading.value = true
  errorMessage.value = ''
  try {
    bases.value = await requestKnowledgeBases()
    const previous = props.selectedId || savedSelection() || DEFAULT_KB_ID
    const base = bases.value.find(base => base.id === previous)
      || bases.value.find(base => base.id === DEFAULT_KB_ID) || bases.value[0] || null
    select(base)
  } catch (error) {
    errorMessage.value = '加载知识库失败，请重试。' + error.message
  } finally {
    loading.value = false
  }
}
function openCreate() {
  name.value = ''
  description.value = ''
  createError.value = ''
  dialog.value.showModal()
}
function cancelDialog(event) {
  if (creating.value) event.preventDefault()
}
async function createBase() {
  if (creating.value || !name.value.trim()) return
  creating.value = true
  createError.value = ''
  try {
    const base = await createKnowledgeBase(name.value.trim(), description.value.trim())
    bases.value.push(base)
    errorMessage.value = ''
    dialog.value.close()
    select(base)
  } catch (error) {
    createError.value = error.message
  } finally {
    creating.value = false
  }
}
async function openDelete() {
  if (props.busy || preparingDelete.value || deleting.value || !props.selectedId) return
  preparingDelete.value = true
  emit('busy', true)
  let target
  let loaded = false
  try {
    bases.value = await requestKnowledgeBases()
    loaded = true
    target = bases.value.find(base => base.id === props.selectedId)
  } catch (error) {
    errorMessage.value = '读取知识库失败：' + error.message
  } finally {
    preparingDelete.value = false
    emit('busy', false)
  }
  if (!loaded) return
  if (!target) {
    select(bases.value[0] || null)
    errorMessage.value = '原知识库已不存在，已刷新列表。'
    return
  }
  deleteTarget.value = { ...target }
  deleteError.value = ''
  deleteConflict.value = false
  deleteDialog.value.showModal()
}
function cancelDeleteDialog(event) {
  if (deleting.value) event.preventDefault()
}
async function reloadAfterConflict() {
  deleteDialog.value.close()
  await loadBases()
}
async function confirmDelete() {
  if (deleting.value || deleteConflict.value || props.busy || !deleteTarget.value) return
  deleting.value = true
  emit('busy', true)
  deleteError.value = ''
  let result
  try {
    result = await deleteKnowledgeBase(deleteTarget.value.id, deleteTarget.value.updated_at)
    bases.value = bases.value.filter(base => base.id !== deleteTarget.value.id)
    try {
      bases.value = await requestKnowledgeBases()
    } catch {
      result.list_refresh_failed = true
    }
  } catch (error) {
    deleteConflict.value = [404, 409].includes(error.status)
    deleteError.value = deleteConflict.value
      ? '知识库内容已变化或已删除，请刷新列表后重新确认。' : error.message
  } finally {
    deleting.value = false
    emit('busy', false)
  }
  if (result) {
    deleteDialog.value.close()
    select(bases.value.find(base => base.id === DEFAULT_KB_ID) || bases.value[0] || null)
    emit('deleted', result)
  }
}

onMounted(loadBases)
</script>
