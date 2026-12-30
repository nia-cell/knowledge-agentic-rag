const API_BASE = '/api'
export const DEFAULT_KB_ID = '00000000-0000-4000-8000-000000000001'

let accessToken = ''
export function setToken(token) { accessToken = token }

export function accessRequest(path, method = 'GET', body) {
  return requestJson('/access/' + path, {
    method, headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined
  })
}

export function accountRequest(path, method = 'GET', body) {
  return requestJson('/auth/' + path, {
    method, headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined
  })
}

async function requestJson(path, options = {}) {
  const token = accessToken
  const headers = new Headers(options.headers)
  if (token) headers.set('Authorization', 'Bearer ' + token)
  const response = await fetch(API_BASE + path, { ...options, headers, cache: 'no-store' })
  if (response.status === 401 && token && token === accessToken && path !== '/auth/password') {
    window.dispatchEvent(new Event('knowledge-session-ended'))
  }
  const data = await response.json()
  if (!response.ok) {
    const detail = data.detail ?? response.statusText
    const error = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    error.status = response.status
    throw error
  }
  return data
}

function knowledgeBaseQuery(id) {
  if (!id) throw new Error('请先选择知识库')
  return new URLSearchParams({ knowledge_base_id: id })
}

export function requestKnowledgeBases() {
  return requestJson('/knowledge/bases')
}

export function createKnowledgeBase(name, description = '') {
  return requestJson('/knowledge/bases', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, description })
  })
}

export function updateKnowledgeBase(base, name, description) {
  const params = new URLSearchParams({ expected_updated_at: base.updated_at })
  return requestJson(`/knowledge/bases/${base.id}?${params}`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, description })
  })
}

export function requestKnowledgeStats(knowledgeBaseId) {
  return requestJson('/knowledge/stats?' + knowledgeBaseQuery(knowledgeBaseId))
}

export function requestDocuments(knowledgeBaseId) {
  knowledgeBaseQuery(knowledgeBaseId)
  return requestJson(`/knowledge/bases/${knowledgeBaseId}/documents`)
}

export function requestDocument(documentId) {
  return requestJson(`/knowledge/documents/${documentId}`)
}

export function requestDocumentChunks(documentId, { chunkType, parentId } = {}) {
  const params = new URLSearchParams()
  if (chunkType) params.set('chunk_type', chunkType)
  if (parentId) params.set('parent_id', parentId)
  const query = params.toString()
  return requestJson(`/knowledge/documents/${documentId}/chunks` + (query ? `?${query}` : ''))
}

export function requestChunk(chunkId) {
  return requestJson(`/knowledge/chunks/${chunkId}`)
}

export function requestContextualizationStatus() {
  return requestJson('/knowledge/contextualization')
}

export function requestSearch(query, topK, knowledgeBaseId) {
  const params = knowledgeBaseQuery(knowledgeBaseId)
  params.set('query', query)
  params.set('top_k', String(topK))
  return requestJson('/search?' + params, { method: 'POST' })
}

export function addKnowledge(documents, knowledgeBaseId) {
  return requestJson('/knowledge/add?' + knowledgeBaseQuery(knowledgeBaseId), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ documents })
  })
}

export function uploadKnowledge(file, knowledgeBaseId, job) {
  const body = new FormData()
  body.append('file', file)
  return requestJson('/knowledge/upload?' + knowledgeBaseQuery(knowledgeBaseId), { method: 'POST', body, headers: job ? {'X-Upload-ID':job} : {} })
}


export function updateDocumentFile(documentId, file, expectedVersion) {
  const body = new FormData()
  body.append('file', file)
  const params = new URLSearchParams({ expected_version: String(expectedVersion) })
  return requestJson('/knowledge/documents/' + encodeURIComponent(documentId) + '/file?' + params,
    { method: 'PUT', body })
}

export function deleteDocument(documentId, expectedVersion) {
  const params = new URLSearchParams({ expected_version: String(expectedVersion) })
  return requestJson('/knowledge/documents/' + encodeURIComponent(documentId) + '?' + params,
    { method: 'DELETE' })
}

export function deleteKnowledgeBase(id, updatedAt) {
  const params = new URLSearchParams()
  if (updatedAt) params.set('expected_updated_at', updatedAt)
  return requestJson('/knowledge/bases/' + encodeURIComponent(id) + (params.size ? '?' + params : ''),
    { method: 'DELETE' })
}
