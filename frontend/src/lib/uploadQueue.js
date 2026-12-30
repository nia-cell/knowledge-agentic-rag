export const FILE_ACCEPT = '.txt,.md,.markdown,.json,.pdf,.docx,.pptx,.xlsx,.html,.htm'
export const MAX_FILE_SIZE = 10 * 1024 * 1024

export function validateFile(file) {
  const extension = '.' + file.name.split('.').pop().toLowerCase()
  if (!FILE_ACCEPT.split(',').includes(extension)) return '不支持这种文件格式'
  if (!file.size) return '文件为空，请选择包含内容的文件'
  if (file.size > MAX_FILE_SIZE) return '文件超过 10 MiB，请缩小后重新选择'
  return ''
}

export function fileKey(file) {
  return JSON.stringify([file.name, file.size, file.lastModified])
}

export function createQueueItem(file) {
  const error = validateFile(file)
  return { id: fileKey(file), file, name: file.name, size: file.size,
    status: error ? 'invalid' : 'queued', message: error || '等待导入' }
}

export function sizeLabel(bytes) {
  return bytes < 1024 * 1024 ? (bytes / 1024).toFixed(1) + ' KiB' : (bytes / 1024 / 1024).toFixed(1) + ' MiB'
}

// 单个请求结束后才处理下一个文件，已成功和重复项不会再次提交。
export async function processQueue(items, upload, onSuccess = () => {}) {
  for (const item of items) {
    if (item.status !== 'queued') continue
    item.status = 'processing'
    item.message = '上传并处理文档中，请稍候…'
    try {
      const result = await upload(item.file)
      item.status = result.added_chunks === 0 ? 'duplicate' : 'success'
      item.message = result.added_chunks === 0 ? '已存在，跳过重复导入' : '已导入 ' + result.added_chunks + ' 个知识片段'
      onSuccess(result)
    } catch (error) {
      item.status = 'failed'
      item.message = error?.message || '导入失败，请重试'
    }
  }
}
