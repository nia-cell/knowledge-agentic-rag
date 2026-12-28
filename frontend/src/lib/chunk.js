export const contextStatusLabels = {
  completed: '已增强',
  cached: '缓存复用',
  skipped: '无需增强',
  failed: '增强失败',
  disabled: '未启用',
  legacy: '历史未增强'
}

export const documentStatusLabels = {
  pending: '等待处理',
  parsing: '解析中',
  indexing: '索引中',
  completed: '已完成',
  failed: '失败'
}

const metadataLabels = {
  model: '模型',
  prompt_version: '提示词版本',
  source: '信息来源',
  requests: '请求次数（含重试）',
  prompt_cache_hit_tokens: '缓存命中 token',
  prompt_cache_miss_tokens: '缓存未命中 token',
  completion_tokens: '输出 token',
  failure_category: '失败类别',
  failure_detail: '失败详情',
  provider_error: '服务错误',
  retries_exhausted: '重试耗尽',
  skip_reason: '跳过原因'
}

const sourceLabels = {
  full_document: '整篇文档',
  parent: '父块'
}

const failureCategoryLabels = {
  provider: '服务失败',
  validation: '校验未通过',
  config: '配置问题',
  internal: '内部错误'
}

const failureDetailLabels = {
  retries_exhausted: '重试耗尽',
  timeout: '请求超时',
  network_error: '网络错误',
  provider_unavailable: '服务不可用',
  invalid_response: '响应格式无效',
  incomplete_output: '输出不完整',
  empty_output: '空输出',
  invalid_type: '非文本输出',
  output_newline: '输出包含换行',
  starts_with_special: '以特殊字符开头',
  matches_source_content: '与原文相同',
  over_token_budget: '超出 token 预算',
  invalid_output: '输出未通过校验',
  invalid_or_oversized_context: '输出未通过校验',
  missing_api_key: '缺少 API Key',
  context_error: '处理异常',
  model_none: '模型返回 NONE'
}

export function contextStatusLabel(status) {
  return contextStatusLabels[status] || status || '未知'
}

export function contextStatusClass(status) {
  if (status === 'completed' || status === 'cached') return 'ok'
  if (status === 'failed') return 'warn'
  return 'off'
}

export function documentStatusLabel(status) {
  return documentStatusLabels[status] || status || '未知'
}

export function documentStatusClass(status) {
  if (status === 'completed') return 'ok'
  if (status === 'failed') return 'warn'
  return 'off'
}

export function failureCategoryLabel(category) {
  return failureCategoryLabels[category] || category || '未知'
}

export function failureDetailLabel(detail) {
  if (!detail) return '未知'
  const value = String(detail)
  if (/^http_\d+$/.test(value)) return 'HTTP ' + value.slice(5)
  return failureDetailLabels[value] || value
}

export function failureSummary(chunk) {
  const meta = chunk?.context_metadata || {}
  const category = meta.failure_category
  const detail = meta.failure_detail || chunk?.fallback_reason
  if (category === 'provider') {
    const suffix = meta.retries_exhausted && meta.provider_error
      ? `（${failureDetailLabel(meta.provider_error)}）`
      : ''
    return `服务失败：${failureDetailLabel(detail)}${suffix}`
  }
  if (category === 'validation') return `校验未通过：${failureDetailLabel(detail)}`
  if (category === 'config') return `配置问题：${failureDetailLabel(detail)}`
  if (category === 'internal') return `内部处理错误：${failureDetailLabel(detail)}`
  if (chunk?.fallback_reason) return `降级原因：${failureDetailLabel(chunk.fallback_reason)}`
  return ''
}

export function contextMetadataEntries(metadata) {
  if (!metadata || typeof metadata !== 'object') return []
  return Object.entries(metadata)
    .filter(([, value]) => value !== null && value !== undefined && value !== '')
    .map(([key, value]) => ({
      key,
      label: metadataLabels[key] || key,
      value: metadataValue(key, value)
    }))
}

function metadataValue(key, value) {
  if (key === 'source') return sourceLabels[value] || value
  if (key === 'failure_category') return failureCategoryLabel(value)
  if (['failure_detail', 'provider_error', 'skip_reason'].includes(key)) return failureDetailLabel(value)
  if (key === 'retries_exhausted') return value ? '是' : '否'
  return value
}

export function formatDate(value) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', { hour12: false })
}
