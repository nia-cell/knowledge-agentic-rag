<template>
  <article class="chunk-card" :class="[chunk.chunk_type, { nested }]">
    <header class="chunk-header">
      <div class="chunk-title">
        <span class="chunk-type-badge" :class="chunk.chunk_type">
          {{ chunk.chunk_type === 'parent' ? '父块' : '子块' }} #{{ chunk.chunk_index }}
        </span>
        <span v-if="chunk.table_header_repeated" class="meta-chip">重复表头</span>
        <span v-if="chunk.legacy_chunk_id" class="meta-chip">历史迁移</span>
        <span v-if="isChild" class="status-badge" :class="statusClass">{{ statusLabel }}</span>
      </div>
      <button class="mini-button" type="button" @click="copyId">{{ copied ? '已复制' : '复制 ID' }}</button>
    </header>

    <div class="meta-line">
      <span v-if="headingText" class="heading-path">{{ headingText }}</span>
      <span v-if="pageText" class="meta-chip">页码 {{ pageText }}</span>
      <span v-if="offsetText" class="meta-chip">偏移 {{ offsetText }}</span>
      <span v-if="isChild" class="meta-chip">{{ retrievalModeLabel }}</span>
      <span v-if="!isChild" class="meta-chip">回查上下文</span>
    </div>

    <div v-if="terms.length" class="term-list">
      <span v-for="term in terms" :key="term" class="term-chip">{{ term }}</span>
    </div>

    <p class="chunk-content">
      <template v-for="(part, index) in contentParts" :key="index">
        <mark v-if="part.term" class="term-highlight">{{ part.text }}</mark>
        <template v-else>{{ part.text }}</template>
      </template>
    </p>

    <section v-if="isChild" class="chunk-context">
      <div v-if="chunk.context_text" class="context-box">
        <span class="section-label">上下文增强</span>
        <p>{{ chunk.context_text }}</p>
      </div>
      <p v-else class="muted chunk-note">{{ statusNote }}</p>

      <details class="chunk-details">
        <summary>检索输入（向量化 / BM25 使用）</summary>
        <p class="retrieval-text">{{ chunk.retrieval_text || chunk.content }}</p>
      </details>

      <p v-if="failureSummary(chunk)" class="fallback-note">{{ failureSummary(chunk) }}</p>

      <details v-if="metadataEntries.length" class="chunk-details">
        <summary>增强元数据</summary>
        <dl class="meta-grid">
          <template v-for="entry in metadataEntries" :key="entry.key">
            <dt>{{ entry.label }}</dt>
            <dd>{{ entry.value }}</dd>
          </template>
        </dl>
      </details>
    </section>

    <p v-else class="muted chunk-note">父块用于回查上下文，不参与向量化和上下文增强。</p>
  </article>
</template>

<script setup>
import { computed, ref } from 'vue'
import { contextMetadataEntries, contextStatusClass, contextStatusLabel, failureSummary } from '../lib/chunk'

const props = defineProps({
  chunk: { type: Object, required: true },
  nested: { type: Boolean, default: false }
})

const copied = ref(false)
let copiedTimer

const isChild = computed(() => props.chunk.chunk_type === 'child')
const statusLabel = computed(() => contextStatusLabel(props.chunk.context_status))
const statusClass = computed(() => contextStatusClass(props.chunk.context_status))
const headingText = computed(() => (props.chunk.heading_path || []).join(' › '))
const pageText = computed(() => (props.chunk.page_numbers || []).join(', '))
const offsetText = computed(() => {
  const start = props.chunk.start_offset
  const end = props.chunk.end_offset
  if (start === null || start === undefined || end === null || end === undefined) return ''
  return `${start}–${end}`
})
const terms = computed(() => props.chunk.protected_terms || [])
const metadataEntries = computed(() => contextMetadataEntries(props.chunk.context_metadata))
const retrievalModeLabel = computed(() => (
  props.chunk.retrieval_mode === 'contextual' ? '增强检索' : '基础检索'
))
const statusNote = computed(() => {
  switch (props.chunk.context_status) {
    case 'disabled':
      return '上下文增强未启用'
    case 'failed':
      return '上下文增强失败，当前使用基础索引'
    case 'skipped':
      return '模型判断本片段无需补充背景'
    case 'legacy':
      return '历史片段，尚未生成增强背景'
    case 'completed':
      return '上下文增强已完成，但未返回背景文本'
    default:
      return '暂无增强背景'
  }
})

const contentParts = computed(() => {
  const content = props.chunk.content || ''
  const matchedTerms = terms.value
    .filter(Boolean)
    .slice()
    .sort((left, right) => right.length - left.length)
  if (!content || !matchedTerms.length) return [{ text: content }]
  const escaped = matchedTerms.map((term) => term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
  const pattern = new RegExp(`(${escaped.join('|')})`, 'gi')
  const parts = []
  let cursor = 0
  for (const match of content.matchAll(pattern)) {
    if (match.index > cursor) parts.push({ text: content.slice(cursor, match.index) })
    parts.push({ text: match[0], term: true })
    cursor = match.index + match[0].length
  }
  if (cursor < content.length) parts.push({ text: content.slice(cursor) })
  return parts.length ? parts : [{ text: content }]
})

async function copyId() {
  try {
    if (!navigator.clipboard) return
    await navigator.clipboard.writeText(props.chunk.chunk_id)
    copied.value = true
    clearTimeout(copiedTimer)
    copiedTimer = setTimeout(() => { copied.value = false }, 1500)
  } catch {
    copied.value = false
  }
}
</script>
