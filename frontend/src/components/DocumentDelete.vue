<template>
  <div class="document-delete">
    <button type="button" class="delete-button" :disabled="!canDelete" @click="openConfirmation">删除当前文档</button>
    <dialog ref="dialog" class="delete-dialog" aria-labelledby="delete-title" @cancel="cancelDialog">
      <h3 id="delete-title">删除文档？</h3>
      <p>确定删除「{{ target?.title }}」吗？</p>
      <p>对应分块、向量和增强缓存会一起删除。此操作无法撤销。</p>
      <p v-if="errorMessage" class="danger" role="alert">{{ errorMessage }}</p>
      <div class="delete-dialog-actions">
        <button type="button" class="quiet-button" :disabled="deleting" @click="dialog.close()">取消</button>
        <button type="button" class="delete-button" :disabled="deleting || conflict" @click="confirmDelete">{{ deleting ? '正在删除…' : '确认删除' }}</button>
      </div>
    </dialog>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { deleteDocument } from '../lib/knowledge'

const props = defineProps({
  document: { type: Object, default: null },
  loading: { type: Boolean, default: false },
})
const emit = defineEmits(['busy', 'deleted'])
const dialog = ref(null)
const target = ref(null)
const deleting = ref(false)
const conflict = ref(false)
const errorMessage = ref('')
const canDelete = computed(() => !props.loading && !deleting.value &&
  props.document && ['completed', 'failed'].includes(props.document.status) &&
  Number.isInteger(props.document.version))

function openConfirmation() {
  if (!canDelete.value) return
  target.value = { id: props.document.id, title: props.document.title, version: props.document.version }
  conflict.value = false
  errorMessage.value = ''
  dialog.value.showModal()
}
function cancelDialog(event) {
  if (deleting.value) event.preventDefault()
}
async function confirmDelete() {
  if (deleting.value || conflict.value || !target.value) return
  deleting.value = true
  errorMessage.value = ''
  emit('busy', true)
  let result
  try {
    result = await deleteDocument(target.value.id, target.value.version)
  } catch (error) {
    conflict.value = [404, 409].includes(error.status)
    errorMessage.value = conflict.value ? '文档已变化或已删除，请取消并刷新文档后重试。' : error.message
  } finally {
    deleting.value = false
    emit('busy', false)
  }
  if (result) {
    dialog.value.close()
    emit('deleted', result)
  }
}
</script>
