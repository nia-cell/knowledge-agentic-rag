<template>
  <section class="knowledge-import" :aria-labelledby="'import-heading-' + knowledgeBaseId">
    <div class="import-heading">
      <h2 :id="'import-heading-' + knowledgeBaseId">导入知识</h2>
      <span v-if="tenancy"><Glyph name="shield"/>新文档默认仅上传者和企业管理员可见，可在分块详情中授权</span>
    </div>
    <div class="import-methods">
      <section class="workspace-card import-workspace" :aria-labelledby="'text-import-heading-' + knowledgeBaseId">
        <div class="card-heading">
          <h3 :id="'text-import-heading-' + knowledgeBaseId"><Glyph name="edit"/>手动添加文本</h3>
          <span class="meta-chip">适合短说明与 FAQ</span>
        </div>
        <form @submit.prevent="submitText">
          <label><span>文档标题</span><input v-model="title" required placeholder="例如：退款补充政策" :disabled="textBusy" /></label>
          <label><span>知识正文</span><textarea v-model="content" required rows="6" :disabled="textBusy" placeholder="填写完整知识内容，也可以使用 Markdown 章节标题"></textarea></label>
          <div class="side-actions">
            <button type="submit" :disabled="working || !title.trim() || !content.trim()">{{ textBusy ? '正在添加…' : '添加文本知识' }}</button>
          </div>
          <p v-if="textMessage" class="import-feedback" :class="{ danger: textError }" role="status">{{ textMessage }}</p>
        </form>
      </section>

      <section class="workspace-card import-workspace" :aria-labelledby="'file-import-heading-' + knowledgeBaseId" :aria-busy="uploading">
        <div class="card-heading">
          <h3 :id="'file-import-heading-' + knowledgeBaseId"><Glyph name="upload"/>上传文件</h3>
          <span class="meta-chip">支持批量选择</span>
        </div>
        <button type="button" class="file-picker" :class="{dragging}" @dragover.prevent="dragging=!working" @dragleave="dragging=false" @drop.prevent="dropFiles" :disabled="working" @click="fileInput.click()">
          <span class="file-picker-symbol" aria-hidden="true"><Glyph name="upload"/></span>
          <strong>{{ dragging ? '松开以加入队列' : '拖拽文件到这里，或点击选择' }}</strong>
        </button>
        <input ref="fileInput" type="file" :accept="FILE_ACCEPT" multiple hidden :disabled="working" aria-label="选择知识库文件" @change="selectFiles" />
        <p class="muted upload-hint">支持 PDF、DOCX、PPTX、XLSX、Markdown、HTML、TXT、JSON<br />单个文件最大 10 MiB</p>
        <template v-if="queue.length">
          <div class="upload-summary" role="status">
            <strong>已处理 {{ finished }} / {{ queue.length }} 个文件</strong>
            <span>{{ successCount }} 成功 · {{ duplicateCount }} 重复跳过 · {{ errorCount }} 失败或不可上传</span>
          </div>
          <progress class="upload-progress" :value="finished" :max="queue.length" aria-label="文件处理进度"></progress>
          <ul class="upload-queue" aria-label="待导入文件及处理结果">
            <li v-for="item in queue" :key="item.id" class="upload-row">
              <div class="upload-file-info">
                <strong :title="item.name">{{ item.name }}</strong>
                <span>{{ sizeLabel(item.size) }}</span>
                <p :class="{ danger: ['failed', 'invalid'].includes(item.status) }" role="status">{{ item.message }}</p>
              </div>
              <div class="upload-row-actions">
                <span class="status-badge" :class="statusClass(item.status)">{{ statusLabel(item.status) }}</span>
                <button v-if="item.status === 'failed'" type="button" class="mini-button" :disabled="working" @click="retryOne(item)">重试</button>
                <button type="button" class="mini-button" :aria-label="'移除文件 ' + item.name" :disabled="working" @click="remove(item)">移除</button>
              </div>
              <div class="stages" v-if="!['duplicate','invalid'].includes(item.status)" aria-label="导入阶段">
                <span v-for="(name,i) in steps" :key="name" :class="{
                  finished:item.status==='success'||(item.status==='processing' && i<item.stage),
                  current:item.status==='processing' && i===item.stage
                }">{{ name }}</span>
              </div>
            </li>
          </ul>
          <div class="upload-actions">
            <button type="button" :disabled="working || !pendingCount" @click="startUpload">{{ uploading ? '正在导入…' : '开始导入（' + pendingCount + '）' }}</button>
            <button v-if="failedCount" type="button" class="quiet-button" :disabled="working" @click="retryFailed">重试失败文件</button>
            <button type="button" class="quiet-button" :disabled="working" @click="queue = []">清空列表</button>
          </div>
          <p v-if="uploading" class="muted upload-hint">文件依次处理，解析和增强可能需要一段时间。请保持页面打开。</p>
        </template>
        <p v-if="selectionMessage" class="import-feedback" role="status">{{ selectionMessage }}</p>
      </section>
    </div>
  </section>
</template>

<script setup>
import { computed, ref } from 'vue'
import { addKnowledge, uploadKnowledge, accessRequest } from '../lib/knowledge'
import { FILE_ACCEPT, createQueueItem, fileKey, processQueue, sizeLabel } from '../lib/uploadQueue'

const props = defineProps({
  tenancy: Boolean, knowledgeBaseId: { type: String, required: true }, blocked: { type: Boolean, default: false } })
const emit = defineEmits(['imported', 'busy'])
const title = ref('')
const content = ref('')
const textBusy = ref(false)
const textMessage = ref('')
const textError = ref(false)
const uploading = ref(false)
const queue = ref([])
const fileInput = ref(null)
const selectionMessage = ref('')
const working = computed(() => textBusy.value || uploading.value || props.blocked || !props.knowledgeBaseId)
const count = (status) => queue.value.filter(item => item.status === status).length
const pendingCount = computed(() => count('queued'))
const successCount = computed(() => count('success'))
const duplicateCount = computed(() => count('duplicate'))
const failedCount = computed(() => count('failed'))
const errorCount = computed(() => count('failed') + count('invalid'))
const finished = computed(() => queue.value.filter(item => !['queued', 'processing'].includes(item.status)).length)

function statusLabel(status) {
  return { queued: '等待', processing: '处理中', success: '成功', duplicate: '已跳过', failed: '失败', invalid: '不可上传' }[status]
}
function statusClass(status) {
  return { queued: 'off', processing: 'pending', success: 'done', duplicate: 'off', failed: 'warn', invalid: 'warn' }[status]
}
const dragging=ref(false)
const steps=['上传','解析','分块','向量化','入库']
function dropFiles(event){
  dragging.value=false
  queueFiles(event.dataTransfer.files)
}
function selectFiles(event){
  queueFiles(event.target.files)
  event.target.value=''
}
function queueFiles(files) {
  if (working.value) return
  const known = new Set(queue.value.map(item => item.id))
  let duplicates = 0
  for (const file of files || []) {
    if (known.has(fileKey(file))) {
      duplicates++
      continue
    }
    const item = createQueueItem(file)
    known.add(item.id)
    queue.value.push(item)
  }
  selectionMessage.value = duplicates ? '已忽略 ' + duplicates + ' 个列表中已有的文件' : ''
}
async function trackedUpload(file, baseId) {
  const item=queue.value.find(row=>row.file===file)
  const job=props.tenancy && globalThis.crypto?.randomUUID?.()
  item.stage=job ? 0 : -1
  let done=false, timer
  async function poll(){
    try {
      const {stage}=await accessRequest('progress/'+job)
      if(!done && Number.isInteger(stage))item.stage=stage
    } catch { if(!done)item.stage=-1 }
    if(!done)timer=setTimeout(poll,600)
  }
  if(job)timer=setTimeout(poll,300)
  try { return await uploadKnowledge(file, baseId, job) }
  finally { done=true;clearTimeout(timer) }
}
function remove(item) {
  if (!working.value) queue.value = queue.value.filter(row => row.id !== item.id)
}
async function runUpload(selected) {
  if (working.value || !selected.some(item => item.status === 'queued')) return
  const baseId = props.knowledgeBaseId
  uploading.value = true
  emit('busy', true)
  selectionMessage.value = ''
  try {
    await processQueue(selected, file => trackedUpload(file, baseId), data => emit('imported', data))
  } finally {
    uploading.value = false
    emit('busy', false)
  }
}
function startUpload() {
  return runUpload(queue.value)
}
function retryOne(item) {
  if (working.value) return
  item.status = 'queued'
  return runUpload([item])
}
function retryFailed() {
  if (working.value) return
  const failed = queue.value.filter(item => item.status === 'failed')
  for (const item of failed) item.status = 'queued'
  return runUpload(failed)
}
async function submitText() {
  if (working.value || !title.value.trim() || !content.value.trim()) return
  const baseId = props.knowledgeBaseId
  textBusy.value = true
  emit('busy', true)
  textError.value = false
  textMessage.value = '正在添加文本知识…'
  try {
    const data = await addKnowledge([{ title: title.value.trim(), content: content.value.trim() }], baseId)
    emit('imported', data)
    title.value = ''
    content.value = ''
    textMessage.value = data.message
  } catch (error) {
    textError.value = true
    textMessage.value = error.message
  } finally {
    textBusy.value = false
    emit('busy', false)
  }
}
</script>
