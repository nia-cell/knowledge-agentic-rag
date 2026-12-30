<template>
  <main class="app-shell app-shell-knowledge">
    <aside class="sidebar">
      <div class="brand"><span class="brand-mark"><Glyph name="layers" /></span><span class="brand-name">知识中枢</span></div>
      <nav class="view-tabs" aria-label="视图切换">
        <template v-for="item in menu" :key="item.key">
          <div v-if="item.group" class="nav-caption">{{ item.group }}</div>
          <button class="view-tab" :class="{active:activeView===item.key}" :aria-current="activeView===item.key?'page':undefined"
            :disabled="updatingDocument || deletingDocument || deletingKnowledgeBase" @click="switchView(item.key)">
            <Glyph :name="item.icon"/>{{ item.title }}
          </button>
        </template>
      </nav>
      <slot />
      <a class="docs-link" href="http://localhost:8010/docs" target="_blank" rel="noopener"><Glyph name="book"/>API 文档 ↗</a>
    </aside>
    <section class="page page-knowledge">
      <div class="page-heading">
        <h1>{{ menu.find(item=>item.key===activeView)?.title }}</h1>
        <div class="topbar-tools">
          <span class="environment-pill">
            <i :class="connected ? 'online' : 'offline'"></i>
            {{ connected ? '服务已连接' : '服务未连接' }}
          </span>
          <button class="quiet-button" :disabled="scopeBusy" @click="refreshCurrent"><Glyph name="sync"/>刷新</button>
        </div>
      </div>
      <KnowledgeBaseSelect v-show="activeView!=='activity'" :count="knowledgeCount" :can-write="canWrite" :can-delete="canDelete" :selected-id="selectedKnowledgeBaseId" :busy="scopeBusy" @select="selectKnowledgeBase"
        @busy="deletingKnowledgeBase = $event" @deleted="handleKnowledgeBaseDeleted" />

      <div v-if="notice" class="notice" :class="{ danger: hasError }" role="status">{{ notice }}</div>

      <Workspace v-if="!['chunks','search','import'].includes(activeView)" :view="activeView" :base="selectedKnowledgeBaseId"
        :tenancy="tenancy" :admin="tenancy && canDelete" :writable="canWrite" :refresh="refreshKey+accountVersion"
        @go="switchView" @select="openDoc" @accounts="$emit('accounts')"/>
      <div v-show="['search','import'].includes(activeView)" class="knowledge-layout">
        <section v-show="activeView==='search'" class="workspace-card search-workspace">
          <div class="card-heading">
            <h2><Glyph name="search"/>检索知识</h2>
            <span class="dual-mode">向量检索 + BM25</span>
          </div>
          <form class="search-line" @submit.prevent="searchKnowledge">
            <input v-model="searchQuery" aria-label="检索关键词" placeholder="输入问题或关键词，例如「如何申请退款」" />
            <div class="limit"><span>每路条数</span><input v-model.number="topK" aria-label="每路返回条数" type="number" min="1" max="100" class="top-k" /></div>
            <button :disabled="busy || deletingKnowledgeBase || !selectedKnowledgeBaseId || !searchQuery.trim() || !validTopK"><Glyph name="search"/>搜索</button>
          </form>

          <div v-if="hasSearched" class="match-info">两路共同命中 {{ overlap.size }} 个片段 · 分数仅在各自检索方式内比较</div>
          <div v-if="hasSearched" class="retrieval-results">
            <section v-for="group in resultGroups" :key="group.label" class="retrieval-group">
              <div class="card-heading">
                <h3>{{ group.label }}</h3>
                <span class="muted">{{ group.items.length }} 条</span>
              </div>
              <div v-if="group.items.length" class="result-list">
                <article v-for="item in group.items" :key="item.chunk_id" class="result-item">
                  <span class="result-number">{{ String(item.rank).padStart(2, '0') }}</span>
                  <div>
                    <div class="result-title"><strong>{{ item.title }}</strong><small>得分 {{ item.score }}</small></div>
                    <div class="result-meta">
                      <span v-if="overlap.has(item.chunk_id)" class="status-badge ok">双路命中</span>
                      <span class="status-badge" :class="contextStatusClass(item.context_status)">{{ contextStatusLabel(item.context_status) }}</span>
                      <span v-if="item.heading_path && item.heading_path.length" class="heading-path">{{ item.heading_path.join(' › ') }}</span>
                      <span v-if="item.page_numbers && item.page_numbers.length" class="meta-chip">页码 {{ item.page_numbers.join(', ') }}</span>
                      <span class="meta-chip">{{ item.retrieval_mode === 'contextual' ? '增强检索' : '基础检索' }}</span>
                    </div>
                    <div v-if="item.protected_terms && item.protected_terms.length" class="term-list">
                      <span v-for="term in item.protected_terms" :key="term" class="term-chip">{{ term }}</span>
                    </div>
                    <div v-if="item.context_text" class="context-box compact-context">
                      <span class="section-label">上下文增强</span>
                      <p>{{ item.context_text }}</p>
                    </div>
                    <p><template v-for="(part,i) in highlighted(item.content)" :key="i"><mark v-if="part.hit">{{ part.text }}</mark><template v-else>{{ part.text }}</template></template></p>
                    <p v-if="failureSummary(item)" class="fallback-note">{{ failureSummary(item) }}</p>
                    <div v-if="item.parent_id" class="parent-lookup">
                      <button class="mini-button" type="button" :disabled="Boolean(searchParentLoading[item.parent_id])" @click="toggleParent(item)">
                        {{ searchParentChunks[item.parent_id] ? '收起父块' : (searchParentLoading[item.parent_id] ? '加载父块…' : '查看父块') }}
                      </button>
                      <div v-if="searchParentChunks[item.parent_id]" class="parent-preview">
                        <div class="meta-line">
                          <span class="chunk-type-badge parent">父块 #{{ searchParentChunks[item.parent_id].chunk_index }}</span>
                          <span v-if="searchParentChunks[item.parent_id].heading_path && searchParentChunks[item.parent_id].heading_path.length" class="heading-path">{{ searchParentChunks[item.parent_id].heading_path.join(' › ') }}</span>
                          <span v-if="searchParentChunks[item.parent_id].page_numbers && searchParentChunks[item.parent_id].page_numbers.length" class="meta-chip">页码 {{ searchParentChunks[item.parent_id].page_numbers.join(', ') }}</span>
                        </div>
                        <div class="parent-preview-content">{{ searchParentChunks[item.parent_id].content }}</div>
                      </div>
                    </div>
                    <details class="chunk-meta">
                      <summary>片段信息</summary>
                      <p>Chunk {{ item.chunk_index }} · {{ item.chunk_id }}</p>
                      <p v-if="item.retrieval_text" class="retrieval-text">检索输入：{{ item.retrieval_text }}</p>
                      <dl v-if="contextMetadataEntries(item.context_metadata).length" class="meta-grid">
                        <template v-for="entry in contextMetadataEntries(item.context_metadata)" :key="entry.key">
                          <dt>{{ entry.label }}</dt><dd>{{ entry.value }}</dd>
                        </template>
                      </dl>
                    </details>
                  </div>
                </article>
              </div>
              <div v-else class="workspace-empty">本路没有召回结果</div>
            </section>
          </div>
          
        </section>

        <p class="workspace-empty" v-if="activeView==='import' && !selectedKnowledgeBaseId">请先新建或选择知识库。</p>
        <KnowledgeImport :tenancy="tenancy" v-for="base in (canWrite ? visitedKnowledgeBases : [])" :key="base.id"
          v-show="activeView==='import' && base.id === selectedKnowledgeBaseId"  :knowledge-base-id="base.id" :blocked="deletingKnowledgeBase"
          @busy="importingKnowledge = $event" @imported="handleImported" />
      </div>

      <section v-if="activeView === 'chunks'" class="chunks-view">
        <section class="workspace-card">
          <div class="card-heading">
            <h2>选择文档</h2>
            <span class="muted">{{ documents.length }} 篇文档</span>
          </div>
          <div class="doc-toolbar">
            <div class="doc-field">
              <label class="field-label" for="document-select">文档</label>
              <select id="document-select" v-model="selectedDocumentId" :disabled="updatingDocument || deletingDocument || deletingKnowledgeBase || loadingDocuments || !documents.length" @change="selectDocument">
                <option v-if="!documents.length" value="">{{ loadingDocuments ? '加载中…' : '暂无文档' }}</option>
                <option v-for="doc in documents" :key="doc.id" :value="doc.id">{{ doc.title }} · {{ documentStatusLabel(doc.status) }}</option>
              </select>
            </div>
            <button class="quiet-button" type="button" :disabled="loadingDocuments || updatingDocument || deletingDocument || deletingKnowledgeBase" @click="refreshDocuments">{{ loadingDocuments ? '刷新中…' : '刷新文档' }}</button>
            <SharingPanel v-if="tenancy && mayEdit && activeDocument" :key="'acl-' + selectedDocumentId" :doc-id="selectedDocumentId" :title="activeDocument.title" />
          </div>
          <p v-if="!loadingDocuments && !documents.length" class="workspace-empty">{{ canWrite ? '还没有文档，请先在「检索与导入」中添加或上传。' : '暂无可查看的文档。' }}</p>
          <div v-if="mayEdit && documents.length" class="version-controls">
          <DocumentUpdate :key="selectedDocumentId" :document="activeDocument"
            :loading="loadingChunks || loadingDocuments || Boolean(documentError) || deletingDocument || deletingKnowledgeBase"
            @busy="updatingDocument = $event" @updated="handleDocumentUpdated" @reload="refreshDocuments" />
          <DocumentDelete :key="'delete-' + selectedDocumentId" :document="activeDocument"
            :loading="loadingChunks || loadingDocuments || updatingDocument || deletingKnowledgeBase"
            @busy="deletingDocument = $event" @deleted="handleDocumentDeleted" />
          </div>
        </section>

        <template v-if="documents.length">
          <section class="workspace-card pipeline-card">
            <div v-if="activeDocument" class="doc-summary">
              <div class="doc-summary-title">
                <strong>{{ activeDocument.title }}</strong>
                <span v-if="activeDocument.filename && activeDocument.filename !== activeDocument.title" class="doc-file">{{ activeDocument.filename }}</span>
              </div>
              <div class="doc-summary-meta">
                <span class="status-badge" :class="documentStatusClass(activeDocument.status)">{{ documentStatusLabel(activeDocument.status) }}</span>
                <span class="meta-chip">{{ activeDocument.file_type }}</span>
                <span v-if="activeDocument.version" class="meta-chip">版本 v{{ activeDocument.version }}</span>
                <span class="meta-chip">{{ parentCount }} 父块 · {{ childCount }} 子块</span>
                <span class="meta-chip">创建 {{ formatDate(activeDocument.created_at) }}</span>
                <span class="meta-chip">更新 {{ formatDate(activeDocument.updated_at) }}</span>
              </div>
            </div>
            <p v-if="documentError" class="inline-error">加载文档详情失败：{{ documentError }}</p>
            <div v-else class="step-grid">
              <div class="step-card" :class="parseStep.state">
                <div class="step-head"><span class="step-number">1</span><strong>文件解析</strong><span class="step-state">{{ parseStep.label }}</span></div>
                <p class="step-detail">{{ parseStep.detail }}</p>
              </div>
              <div class="step-card" :class="chunkStep.state">
                <div class="step-head"><span class="step-number">2</span><strong>父子分块</strong><span class="step-state">{{ chunkStep.label }}</span></div>
                <p class="step-detail">{{ chunkStep.detail }}</p>
              </div>
              <div class="step-card" :class="contextStep.state">
                <div class="step-head"><span class="step-number">3</span><strong>上下文增强</strong><span class="step-state">{{ contextStep.label }}</span></div>
                <p class="step-detail">{{ contextStep.detail }}</p>
              </div>
            </div>
          </section>

          <section v-if="!documentError && (documentDetail || loadingChunks || chunks.length)" class="workspace-card">
            <div class="card-heading">
              <div>
                <h2>父子分块结果</h2>
                <p class="muted card-subtitle">每块的正文、元数据、保护术语和上下文增强结果。</p>
              </div>
              <span class="muted">父块 {{ parentChunks.length }} · 子块 {{ childChunks.length }}</span>
            </div>
            <div v-if="loadingChunks" class="workspace-empty">正在加载分块…</div>
            <div v-else-if="!chunks.length" class="workspace-empty">该文档暂无分块。</div>
            <div v-else class="chunk-tree">
              <div v-for="parent in parentChunks" :key="parent.chunk_id" class="parent-group">
                <ChunkCard :chunk="parent" />
                <div v-if="childrenByParent[parent.chunk_id] && childrenByParent[parent.chunk_id].length" class="child-list">
                  <ChunkCard v-for="child in childrenByParent[parent.chunk_id]" :key="child.chunk_id" :chunk="child" nested />
                </div>
              </div>
              <div v-if="orphanChildren.length" class="parent-group">
                <div class="group-heading">无父块的历史子块</div>
                <div class="child-list">
                  <ChunkCard v-for="child in orphanChildren" :key="child.chunk_id" :chunk="child" nested />
                </div>
              </div>
            </div>
          </section>
        </template>
      </section>
    </section>
  </main>
</template>

<script setup>
import Workspace from './components/Workspace.vue'
defineEmits(['accounts'])
const props = defineProps({ accountVersion:Number, canWrite: Boolean, canDelete: Boolean, tenancy: Boolean })
import SharingPanel from './components/SharingPanel.vue'
import { accessRequest } from './lib/knowledge'
import { computed, onMounted, ref } from 'vue'
import {
  requestChunk,
  requestContextualizationStatus,
  requestDocument,
  requestDocumentChunks,
  requestDocuments,
  requestKnowledgeStats,
  requestSearch
} from './lib/knowledge'
import {
  contextMetadataEntries,
  contextStatusClass,
  contextStatusLabel,
  documentStatusClass,
  documentStatusLabel,
  failureSummary,
  formatDate
} from './lib/chunk'
import ChunkCard from './components/ChunkCard.vue'
import KnowledgeImport from './components/KnowledgeImport.vue'
import DocumentUpdate from './components/DocumentUpdate.vue'
import DocumentDelete from './components/DocumentDelete.vue'
import KnowledgeBaseSelect from './components/KnowledgeBaseSelect.vue'

const connected = ref(false)
const knowledgeCount = ref('-')
const busy = ref(false)
const notice = ref('')
const hasError = ref(false)
const activeView = ref('overview')
const refreshKey = ref(0)
const menu = computed(()=>[
  {key:'overview',title:'数据概览',icon:'grid',group:'工作空间'},
  {key:'documents',title:'文档管理',icon:'book'},
  ...(props.canWrite?[{key:'import',title:'知识导入',icon:'upload'}]:[]),
  {key:'chunks',title:'分块详情',icon:'layers'},
  {key:'search',title:'双路检索',icon:'search',group:'检索中心'},
  ...(props.tenancy && props.canDelete?[
    {key:'indexes',title:'索引状态',icon:'sync'},
    {key:'permissions',title:'权限管理',icon:'shield',group:'系统管理'},
    {key:'activity',title:'操作日志',icon:'edit'}]:[])
])
function openDoc(id){
  if(loadingDocuments.value || updatingDocument.value || deletingDocument.value || deletingKnowledgeBase.value)return
  selectedDocumentId.value=id
  switchView('chunks')
}
const searched=ref('')
const overlap=computed(()=>{
  const ids=new Set(vectorResults.value.map(v=>v.chunk_id))
  return new Set(bm25Results.value.filter(b=>ids.has(b.chunk_id)).map(b=>b.chunk_id))
})
function highlighted(value){
  const text=value||'', token=searched.value
  if(!token)return [{text}]
  return text.split(token).flatMap((v,i)=>i?[{hit:true,text:token},{text:v}]:[{text:v}])
}
const currentKnowledgeBase = ref(null)
const selectedKnowledgeBaseId = computed(() => currentKnowledgeBase.value?.id || '')
const loadingStats = ref(false)
const importingKnowledge = ref(false)
const deletingKnowledgeBase = ref(false)
const visitedKnowledgeBases = ref([])

const searchQuery = ref('')
const topK = ref(5)
const hasSearched = ref(false)
const vectorResults = ref([])
const bm25Results = ref([])
const searchParentChunks = ref({})
const searchParentLoading = ref({})
const validTopK = computed(() => Number.isInteger(topK.value) && topK.value >= 1 && topK.value <= 100)
const resultGroups = computed(() => [
  { label: '向量召回', items: vectorResults.value },
  { label: 'BM25 召回', items: bm25Results.value }
])

const documents = ref([])
const selectedDocumentId = ref('')
const documentDetail = ref(null)
const documentError = ref('')
const chunks = ref([])
const loadingDocuments = ref(false)
const updatingDocument = ref(false)
const deletingDocument = ref(false)
const loadingChunks = ref(false)
const contextConfig = ref(null)
let documentLoadSeq = 0
const scopeBusy = computed(() => busy.value || loadingStats.value || loadingDocuments.value ||
  loadingChunks.value || updatingDocument.value || deletingDocument.value || importingKnowledge.value || deletingKnowledgeBase.value)

const selectedDocument = computed(() =>
  documents.value.find((doc) => doc.id === selectedDocumentId.value) || null
)
const managedId = ref('')
const mayEdit = computed(() => props.canWrite && (!props.tenancy || props.canDelete || managedId.value === selectedDocumentId.value))
const activeDocument = computed(() => documentDetail.value || selectedDocument.value || null)
const childChunks = computed(() => chunks.value.filter((chunk) => chunk.chunk_type === 'child'))
const parentChunks = computed(() =>
  chunks.value
    .filter((chunk) => chunk.chunk_type === 'parent')
    .slice()
    .sort((left, right) => left.chunk_index - right.chunk_index)
)
const childrenByParent = computed(() => {
  const grouped = {}
  for (const child of childChunks.value) {
    const key = child.parent_id || '__orphan__'
    if (!grouped[key]) grouped[key] = []
    grouped[key].push(child)
  }
  for (const list of Object.values(grouped)) {
    list.sort((left, right) => left.chunk_index - right.chunk_index)
  }
  return grouped
})
const parentIdSet = computed(() => new Set(parentChunks.value.map((chunk) => chunk.chunk_id)))
const orphanChildren = computed(() =>
  childChunks.value.filter((child) => !child.parent_id || !parentIdSet.value.has(child.parent_id))
)
const parentCount = computed(() =>
  chunks.value.length ? parentChunks.value.length : (selectedDocument.value?.parent_chunks ?? 0)
)
const childCount = computed(() =>
  chunks.value.length ? childChunks.value.length : (selectedDocument.value?.total_chunks ?? 0)
)

const parseStep = computed(() => {
  if (loadingChunks.value) return { state: 'pending', label: '加载中', detail: '' }
  const doc = activeDocument.value
  if (!doc) return { state: 'pending', label: '等待加载', detail: '' }
  const parsed = doc.parsed_content
  if (parsed || doc.content) {
    const source = parsed?.docling_input_source
    const sourceLabel = source === 'native_parser'
      ? '原生解析器'
      : source === 'blocks_adapter'
        ? 'blocks 适配'
        : (source || '已保存解析结果')
    return { state: 'done', label: '已完成', detail: `来源：${sourceLabel}` }
  }
  if (doc.status === 'pending') return { state: 'pending', label: '等待处理', detail: '尚未开始解析' }
  if (doc.status === 'parsing') return { state: 'pending', label: '解析中', detail: '服务端正在解析文档' }
  if (doc.status === 'failed') return { state: 'warn', label: '失败', detail: doc.error_message || '文档处理失败' }
  return { state: 'off', label: '未保存', detail: '历史数据没有解析结果' }
})

const chunkStep = computed(() => {
  if (loadingChunks.value) return { state: 'pending', label: '加载中', detail: '' }
  const doc = activeDocument.value
  if (!doc) return { state: 'pending', label: '等待加载', detail: '' }
  if (chunks.value.length) {
    const version = doc.chunking_version
    return {
      state: 'done',
      label: '已完成',
      detail: `父块 ${parentChunks.value.length} · 子块 ${childChunks.value.length}${version ? ` · ${version}` : ' · 未记录版本'}`
    }
  }
  if (doc.status === 'pending' || doc.status === 'parsing' || doc.status === 'indexing') {
    return { state: 'pending', label: doc.status === 'indexing' ? '处理中' : '等待处理', detail: '尚未生成分块' }
  }
  if (doc.status === 'failed') return { state: 'warn', label: '失败', detail: doc.error_message || '文档处理失败' }
  return { state: 'off', label: '无分块', detail: '服务端没有返回分块' }
})

const contextStep = computed(() => {
  if (loadingChunks.value) return { state: 'pending', label: '加载中', detail: '' }
  const children = childChunks.value
  const total = children.length
  const modelText = contextConfig.value?.model ? ` · ${contextConfig.value.model}` : ''
  if (!total) {
    const doc = activeDocument.value
    if (doc && ['pending', 'parsing', 'indexing'].includes(doc.status)) {
      return { state: 'pending', label: '等待处理', detail: '子块生成后调用上下文模型' }
    }
    return { state: 'off', label: '无子块', detail: '没有可增强的子块' }
  }
  const counts = { completed: 0, cached: 0, skipped: 0, failed: 0, disabled: 0, legacy: 0, other: 0 }
  const failures = { provider: 0, validation: 0, config: 0, other: 0 }
  for (const child of children) {
    const status = child.context_status || 'legacy'
    if (Object.prototype.hasOwnProperty.call(counts, status)) counts[status] += 1
    else counts.other += 1
    if (status === 'failed') {
      const category = child.context_metadata?.failure_category
      if (category === 'provider' || category === 'validation' || category === 'config') {
        failures[category] += 1
      } else {
        failures.other += 1
      }
    }
  }
  const ok = counts.completed + counts.cached
  const parts = []
  if (ok) parts.push(`已增强 ${ok}`)
  if (counts.skipped) parts.push(`无需增强 ${counts.skipped}`)
  if (failures.provider) parts.push(`服务失败 ${failures.provider}`)
  if (failures.validation) parts.push(`校验未通过 ${failures.validation}`)
  if (failures.config) parts.push(`配置问题 ${failures.config}`)
  if (failures.other) parts.push(`失败 ${failures.other}`)
  if (counts.disabled) parts.push(`未启用 ${counts.disabled}`)
  if (counts.legacy) parts.push(`历史未增强 ${counts.legacy}`)
  if (counts.other) parts.push(`其他 ${counts.other}`)
  const detail = `${parts.join(' · ') || '无状态'} / 共 ${total}${modelText}`
  if (counts.failed) {
    return { state: 'warn', label: counts.failed === total ? '全部失败' : '部分失败', detail }
  }
  if (ok + counts.skipped === total) return { state: 'done', label: '已完成', detail }
  if (counts.disabled === total) return { state: 'off', label: '未启用', detail }
  if (counts.legacy === total) return { state: 'off', label: '历史数据', detail }
  return { state: 'pending', label: '部分完成', detail }
})

function showNotice(message, error = false) {
  notice.value = message
  hasError.value = error
}

function switchView(view) {
  if (updatingDocument.value || deletingDocument.value || deletingKnowledgeBase.value) return
  if (activeView.value === view) return
  activeView.value = view
  showNotice('')
  if(view==='chunks') loadDocuments()
  window.scrollTo(0,0)
}

async function loadStats() {
  const baseId = selectedKnowledgeBaseId.value
  if (!baseId) return
  loadingStats.value = true
  try {
    const data = await requestKnowledgeStats(baseId)
    if (baseId !== selectedKnowledgeBaseId.value) return
    knowledgeCount.value = data.total_chunks
    connected.value = true
  } catch (error) {
    connected.value = false
    knowledgeCount.value = '-'
    if (baseId === selectedKnowledgeBaseId.value) showNotice('无法连接知识库服务：' + error.message, true)
  } finally {
    if (baseId === selectedKnowledgeBaseId.value) loadingStats.value = false
  }
}

async function loadContextConfig() {
  try {
    contextConfig.value = await requestContextualizationStatus()
  } catch {
    contextConfig.value = null
  }
}

async function refreshCurrent() {
  refreshKey.value++
  await loadStats()
  if (activeView.value === 'chunks') await loadDocuments()
}

async function loadDocuments() {
  const baseId = selectedKnowledgeBaseId.value
  if (!baseId || loadingDocuments.value) return
  loadingDocuments.value = true
  loadContextConfig()
  try {
    const data = await requestDocuments(baseId)
    if (baseId !== selectedKnowledgeBaseId.value) return
    documents.value = data
    connected.value = true
    if (!data.some((doc) => doc.id === selectedDocumentId.value)) {
      selectedDocumentId.value = data[0]?.id || ''
    }
    if (selectedDocumentId.value) {
      await loadDocument(selectedDocumentId.value)
    } else {
      documentLoadSeq++
      documentDetail.value = null
      documentError.value = ''
      chunks.value = []
    }
  } catch (error) {
    connected.value = false
    showNotice('加载文档列表失败：' + error.message, true)
  } finally {
    loadingDocuments.value = false
  }
}

function refreshDocuments() {
  return loadDocuments()
}

function selectDocument() {
  if (selectedDocumentId.value) loadDocument(selectedDocumentId.value)
}

async function loadDocument(documentId) {
  const baseId = selectedKnowledgeBaseId.value
  const seq = ++documentLoadSeq
  loadingChunks.value = true
  documentDetail.value = null
  documentError.value = ''
  chunks.value = []
  try {
    const [detail, rows] = await Promise.all([
      requestDocument(documentId),
      requestDocumentChunks(documentId)
    ])
    if (seq !== documentLoadSeq || baseId !== selectedKnowledgeBaseId.value) return
    documentDetail.value = detail
    if (props.tenancy && props.canWrite && !props.canDelete) {
      managedId.value = ''
      accessRequest('documents/' + documentId).then(() => {
        if (seq === documentLoadSeq && selectedDocumentId.value === documentId) managedId.value = documentId
      }).catch(() => {})
    }
    chunks.value = rows
    connected.value = true
  } catch (error) {
    if (seq !== documentLoadSeq || baseId !== selectedKnowledgeBaseId.value) return
    documentError.value = error.message
  } finally {
    if (seq === documentLoadSeq) loadingChunks.value = false
  }
}

async function toggleParent(item) {
  const baseId = selectedKnowledgeBaseId.value
  const parentId = item.parent_id
  if (!parentId) return
  if (searchParentChunks.value[parentId]) {
    const next = { ...searchParentChunks.value }
    delete next[parentId]
    searchParentChunks.value = next
    return
  }
  if (searchParentLoading.value[parentId]) return
  searchParentLoading.value = { ...searchParentLoading.value, [parentId]: true }
  try {
    const chunk = await requestChunk(parentId)
    if (baseId !== selectedKnowledgeBaseId.value) return
    searchParentChunks.value = { ...searchParentChunks.value, [parentId]: chunk }
  } catch (error) {
    if (baseId === selectedKnowledgeBaseId.value) showNotice('加载父块失败：' + error.message, true)
  } finally {
    const next = { ...searchParentLoading.value }
    delete next[parentId]
    searchParentLoading.value = next
  }
}

async function searchKnowledge() {
  if (busy.value || !selectedKnowledgeBaseId.value || !validTopK.value || !searchQuery.value.trim()) return
  const baseId = selectedKnowledgeBaseId.value
  busy.value = true
  showNotice('检索中…')
  try {
    const query=searchQuery.value.trim()
    hasSearched.value=false
    const data = await requestSearch(query, topK.value, baseId)
    if (baseId !== selectedKnowledgeBaseId.value) return
    searched.value=query
    vectorResults.value = data.vector_results
    bm25Results.value = data.bm25_results
    hasSearched.value = true
    connected.value = true
    showNotice('检索完成')
  } catch (error) {
    showNotice('检索失败：' + error.message, true)
  } finally {
    busy.value = false
  }
}

async function handleDocumentDeleted(result) {
  const cleanup = result.file_cleanup || {}
  const warning = cleanup.failed || cleanup.outside_uploads
  showNotice(warning ? '文档与索引已删除，部分源文件未清理。' : '文档及对应分块、索引已删除。', Boolean(warning))
  await handleDocumentUpdated()
}

async function handleDocumentUpdated() {
  // 清理旧检索展示，避免仍展示已替换的片段。
  vectorResults.value = []
  bm25Results.value = []
  searchParentChunks.value = {}
  hasSearched.value = false
  await refreshCurrent()
}

function handleImported(data) {
  if (data.knowledge_base_id !== selectedKnowledgeBaseId.value) return
  knowledgeCount.value = data.total_chunks
  refreshKey.value++
  connected.value = true
  if (activeView.value === 'chunks') loadDocuments()
}

async function selectKnowledgeBase(base) {
  if (scopeBusy.value) return
  if (base?.id === selectedKnowledgeBaseId.value) {
    currentKnowledgeBase.value = base
    return
  }
  currentKnowledgeBase.value = base
  if (base && !visitedKnowledgeBases.value.some(item => item.id === base.id)) visitedKnowledgeBases.value.push({ id: base.id })
  documentLoadSeq++
  documents.value = []
  selectedDocumentId.value = ''
  documentDetail.value = null
  documentError.value = ''
  chunks.value = []
  vectorResults.value = []
  bm25Results.value = []
  searchParentChunks.value = {}
  searchParentLoading.value = {}
  hasSearched.value = false
  knowledgeCount.value = base ? '-' : 0
  showNotice('')
  await refreshCurrent()
}

function handleKnowledgeBaseDeleted(result) {
  visitedKnowledgeBases.value = visitedKnowledgeBases.value.filter(base => base.id !== result.knowledge_base_id)
  const cleanup = result.file_cleanup || {}
  const warning = cleanup.failed || cleanup.outside_uploads || result.list_refresh_failed
  showNotice(warning ? '知识库和索引已删除，部分文件或列表刷新未完成。' : '知识库及其中的文档、分块和索引已删除。', Boolean(warning))
}

onMounted(loadContextConfig)
</script>
