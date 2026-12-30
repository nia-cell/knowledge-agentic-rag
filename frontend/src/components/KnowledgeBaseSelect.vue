<template>
  <section class="knowledge-base-bar" aria-label="当前知识库">
    <label for="knowledge-base-select"><Glyph name="book"/>当前知识库</label>
    <select id="knowledge-base-select" :value="selectedId" :disabled="busy || loading || saving || deleting || readingBase || !bases.length" @change="choose">
      <option v-if="!bases.length" value="">{{ loading ? '加载中…' : '暂无知识库' }}</option>
      <option v-for="base in bases" :key="base.id" :value="base.id">{{ base.name }}</option>
    </select>
    <span class="chunk-total"><strong>{{ count }}</strong> 个知识片段</span>
    <button type="button" class="quiet-button" :disabled="busy || loading || saving || deleting || readingBase" v-if="canWrite" @click="openCreate"><Glyph name="plus"/>新建知识库</button>
    <button type="button" class="quiet-button" :disabled="busy || loading || saving || deleting || readingBase || !selectedId" v-if="canWrite" @click="openExisting('edit')"><Glyph name="edit"/>编辑知识库</button>
    <button type="button" class="delete-button" :disabled="busy || loading || saving || deleting || readingBase || !selectedId" v-if="canDelete" @click="openExisting('delete')"><Glyph name="trash"/>删除知识库</button>
    <button v-if="errorMessage" type="button" class="mini-button" :disabled="busy || loading" @click="loadBases">重新加载</button>
    <p v-if="errorMessage" class="danger" role="alert">{{ errorMessage }}</p>
    <dialog ref="dialog" class="base-dialog" aria-labelledby="base-form-title" @cancel="cancelDialog">
      <form @submit.prevent="saveBase">
        <h3 id="base-form-title">{{ editTarget ? '编辑知识库' : '新建知识库' }}</h3>
        <label>知识库名称<input v-model="name" required maxlength="100" :disabled="saving" /></label>
        <label>描述（选填）<textarea v-model="description" rows="3" :disabled="saving"></textarea></label>
        <p v-if="saveError" class="danger" role="alert">{{ saveError }}</p>
        <div class="base-dialog-actions">
          <button type="button" class="quiet-button" :disabled="saving" @click="dialog.close()">取消</button>
          <button type="submit" :disabled="saving || !name.trim()">{{ editTarget ? (saving ? '保存中…' : '保存修改') : (saving ? '创建中…' : '创建并切换') }}</button>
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
import { DEFAULT_KB_ID, requestKnowledgeBases, createKnowledgeBase, updateKnowledgeBase, deleteKnowledgeBase } from '../lib/knowledge'

const props = defineProps({
  count: [Number, String],
  canWrite: Boolean,
  canDelete: Boolean,
  selectedId: { type: String, default: '' },
  busy: { type: Boolean, default: false },
})
const emit = defineEmits(['select', 'busy', 'deleted'])
const bases = ref([])
const loading = ref(false)
const saving = ref(false)
const editTarget = ref(null)
const name = ref('')
const description = ref('')
const errorMessage = ref('')
const saveError = ref('')
const dialog = ref(null)
const deleting = ref(false)
const readingBase = ref(false)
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
  openForm(null)
}
function openForm(target) {
  editTarget.value = target
  name.value = target?.name ?? ''
  description.value = target?.description ?? ''
  saveError.value = ''
  dialog.value.showModal()
}
function cancelDialog(event) {
  if (saving.value) event.preventDefault()
}
async function saveBase() {
  if (saving.value || !name.value.trim()) return
  saving.value = true
  saveError.value = ''
  try {
    const target = editTarget.value
    let base
    if (target) {
      const updated = await updateKnowledgeBase(target, name.value.trim(), description.value.trim())
      base = { ...target, ...updated }
      bases.value = bases.value.map(item => item.id === base.id ? base : item)
    } else {
      base = await createKnowledgeBase(name.value.trim(), description.value.trim())
      bases.value.push(base)
    }
    errorMessage.value = ''
    dialog.value.close()
    select(base)
  } catch (error) {
    saveError.value = error.message
  } finally {
    saving.value = false
  }
}
async function openExisting(action) {
  if (props.busy || readingBase.value || deleting.value || !props.selectedId) return
  readingBase.value = true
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
    readingBase.value = false
    emit('busy', false)
  }
  if (!loaded) return
  if (!target) {
    select(bases.value[0] || null)
    errorMessage.value = '原知识库已不存在，已刷新列表。'
    return
  }
  if (action === 'edit') {
    openForm(target)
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
