<template>
  <div class="document-update" :aria-busy="updating">
    <div class="card-heading">
      <h3>上传新版本</h3>
      <span v-if="document?.version" class="meta-chip">当前版本 v{{ document.version }}</span>
    </div>
    <div class="update-actions">
      <button type="button" class="quiet-button" :disabled="!canSelect" @click="fileInput.click()">选择新版文件</button>
      <input ref="fileInput" type="file" hidden :accept="FILE_ACCEPT" :disabled="!canSelect" aria-label="选择文档新版本" @change="selectFile" />
      <div v-if="selectedFile" class="update-file">
        <strong>{{ selectedFile.name }}</strong>
        <span>{{ sizeLabel(selectedFile.size) }}</span>
        <button type="button" class="mini-button" :disabled="updating" @click="clearFile">移除</button>
      </div>
      <button type="button" :disabled="!selectedFile || !canSelect || conflict" @click="submitUpdate">{{ updating ? '正在更新…' : '更新文档' }}</button>
    </div>
    <p v-if="selectedFile && document" class="update-target">更新「{{ document.title }}」，文档 ID 保持不变。</p>
    <p v-if="message" class="update-feedback" :class="{ danger: failed }" role="status">{{ message }}</p>
    <button v-if="conflict" type="button" class="mini-button" :disabled="updating || loading" @click="emit('reload')">刷新文档</button>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { updateDocumentFile } from '../lib/knowledge'
import { FILE_ACCEPT, sizeLabel, validateFile } from '../lib/uploadQueue'

const props = defineProps({
  document: { type: Object, default: null },
  loading: { type: Boolean, default: false },
})
const emit = defineEmits(['updated', 'reload', 'busy'])
const fileInput = ref(null)
const selectedFile = ref(null)
const selectedVersion = ref(null)
const updating = ref(false)
const message = ref('')
const failed = ref(false)
const conflict = ref(false)
const canSelect = computed(() => !updating.value && !props.loading &&
  props.document?.status === 'completed' && Number.isInteger(props.document?.version))

watch(() => props.document?.id, (id, previous) => {
  if (id !== previous) {
    selectedFile.value = null
    selectedVersion.value = null
    message.value = ''
    conflict.value = false
    failed.value = false
  }
})
watch(() => props.document?.version, (version, previous) => {
  if (version !== previous && !updating.value) {
    selectedFile.value = null
    selectedVersion.value = null
    if (conflict.value) {
      message.value = '已加载最新版本，请重新选择新版文件。'
      failed.value = false
    }
    conflict.value = false
  }
})

function clearFile() {
  selectedFile.value = null
  selectedVersion.value = null
}
function selectFile(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file || !canSelect.value) return
  clearFile()
  message.value = validateFile(file)
  failed.value = Boolean(message.value)
  if (failed.value) return
  selectedFile.value = file
  selectedVersion.value = props.document.version
}
async function submitUpdate() {
  if (!selectedFile.value || !canSelect.value || conflict.value) return
  const id = props.document.id
  const version = selectedVersion.value
  updating.value = true
  failed.value = false
  message.value = '正在处理新版文件…'
  emit('busy', true)
  try {
    const result = await updateDocumentFile(id, selectedFile.value, version)
    message.value = result.updated
      ? '更新成功，版本 v' + result.previous_version + ' → v' + result.version
      : '文件内容未变化，保留版本 v' + result.version
    clearFile()
    emit('updated', result)
  } catch (error) {
    failed.value = true
    conflict.value = error.status === 409
    message.value = conflict.value
      ? '文档版本已变化，请先刷新文档，再重新选择新版文件。'
      : error.message
  } finally {
    updating.value = false
    emit('busy', false)
  }
}
</script>
