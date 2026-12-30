<script setup>
import { ref, computed, watch } from 'vue'
import { accessRequest, accountRequest, requestKnowledgeBases, requestDocuments } from '../lib/knowledge'
import { documentStatusClass, documentStatusLabel, formatDate } from '../lib/chunk'
import SharingPanel from './SharingPanel.vue'
const props = defineProps({view:String, base:String, admin:Boolean, tenancy:Boolean, writable:Boolean, refresh:Number})
const emit = defineEmits(['select','go','accounts'])
const bases=ref([]), docs=ref([]), policies=ref({}), index=ref(null), directory=ref({departments:[]})
const users=ref([]), events=ref([]), error=ref(''), monitorError=ref(''), pending=ref(false)
const query=ref(''), filter=ref(''), page=ref(1), measured=ref('')
const rights={company:'企业全员',selected:'指定成员',private:'私有'}
const roles={admin:'企业管理员',manager:'知识库管理员',employee:'普通员工'}
const actions={upload_knowledge:'上传文件',add_knowledge:'添加文本',update_document_file:'替换文件',update_document_content:'修改正文',delete_document:'删除文档',reindex_document:'重建文档索引',create_knowledge_base:'新建知识库',update_knowledge_base:'编辑知识库',delete_knowledge_base:'删除知识库',create_user:'新建账号',update_user:'修改账号',reindex_embeddings:'重建向量',set_access:'文档授权',create_department:'创建部门',set_members:'调整成员'}
const operation = e => actions[e.action_name.replace(/^op:/,'')] || e.action_name
let turn=0
const reloadAfterClose=ref(false)
function afterClose(){ if(reloadAfterClose.value){reloadAfterClose.value=false;load()} }
async function load(){
  const id=++turn, base=props.base, view=props.view
  pending.value=true
  error.value=monitorError.value=''
  let data={}, status=null
  try {
    const jobs=[]
    function read(name,promise){ jobs.push(promise.then(value=>{data[name]=value})) }
    if(view==='overview') read('bases',requestKnowledgeBases())
    if(base && ['overview','documents','permissions'].includes(view)){
      read('docs',requestDocuments(base))
      if(props.tenancy && view!=='overview') read('policies',accessRequest('bases/'+base+'/visibility'))
    }
    if(base && props.admin && ['overview','indexes'].includes(view)){
      jobs.push(accessRequest('bases/'+base+'/indexes').then(v=>{status=v}).catch(()=>{if(id===turn) monitorError.value='暂时无法核验索引，请刷新重试'}))
    }
    if(view==='permissions' && props.admin){
      read('users',accountRequest('users'))
      read('directory',accessRequest('directory'))
    }
    if(view==='activity' && props.admin) read('logs',accessRequest('activity'))
    await Promise.all(jobs)
    if(id!==turn)return
    bases.value=data.bases||[]
    docs.value=(data.docs||[]).sort((a,b)=>Date.parse(b.updated_at)-Date.parse(a.updated_at))
    users.value=data.users||[]
    directory.value=data.directory||{departments:[]}
    events.value=data.logs||[]
    policies.value=data.policies||{}
    index.value=status
    measured.value=new Date().toLocaleTimeString('zh-CN',{hour12:false})
  }catch(e){if(id===turn)error.value=e.message}
  finally{if(id===turn)pending.value=false}
}
watch(()=>[props.view,props.base,props.refresh],()=>{page.value=1;load()},{immediate:true})
watch(()=>[props.view,props.base],()=>{query.value='';filter.value=''})
watch([query,filter],()=>{page.value=1})
const sum=key=>bases.value.reduce((a,b)=>a+Number(b[key]||0),0)
const metrics=computed(()=>[
  ['book','知识库',bases.value.length,'个'],['edit','可见文档',sum('document_count'),'篇'],
  ['layers','检索子块',sum('total_chunks'),'个'],['grid','上下文父块',sum('parent_chunks'),'个']
])
const format=d=>(d.file_type||'未知').toUpperCase()
const formats=computed(()=>{
  const counts=new Map()
  for(const d of docs.value)counts.set(format(d),(counts.get(format(d))||0)+1)
  return [...counts].sort((a,b)=>b[1]-a[1])
})
const colors=['#346df4','#14ac98','#9163e8','#e6a238','#ed7186','#55aed8']
const pie=computed(()=>{
  let end=0
  return 'conic-gradient('+formats.value.map(([,n],i)=>{
    const start=end
    end+=100*n/docs.value.length
    return colors[i%colors.length]+' '+start+'% '+end+'%'
  }).join(',')+')'
})
const statuses=computed(()=>[...new Set(docs.value.map(d=>d.status))])
const selected=computed(()=>{
  let q=query.value.trim().toLowerCase()
  if(props.view==='activity')return events.value.filter(e=>(!filter.value || operation(e)===filter.value) && [operation(e),e.username,e.resource_id,e.label].join(' ').toLowerCase().includes(q))
  return docs.value.filter(d=>(!filter.value||d.status===filter.value)&&[d.title,d.filename,format(d)].join(' ').toLowerCase().includes(q))
})
const rows=computed(()=>selected.value.slice((page.value-1)*10,page.value*10))
const pages=computed(()=>Math.max(1,Math.ceil(selected.value.length/10)))
const memberNames=u=>directory.value.departments.filter(g=>g.users.includes(u.id)).map(g=>g.name).join('、')||'未分配'
const docName=e=>rights[e.label]||e.label||e.resource_id||'—'
const syncText=computed(()=>index.value?.synced?'已同步':'待核对')
</script>
<template>
  <div class="desk">
    <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
    <p v-else-if="pending" role="status" class="muted">正在读取数据…</p>
    <template v-else>
      <template v-if="view==='overview'">
        <div class="section-top"><h2>全部知识库</h2><span>仅统计当前账号可见内容</span></div>
        <div class="metrics">
          <article v-for="[icon,label,num,unit] in metrics" :key="label" class="workspace-card metric">
            <span class="icon-tile"><Glyph :name="icon"/></span><div>{{ label }}<div><strong>{{ num.toLocaleString() }}</strong> {{ unit }}</div></div>
          </article>
        </div>
        <div class="section-top"><h2>当前知识库</h2><span>{{ measured }} 更新</span></div>
        <div class="dash-grid">
          <section class="workspace-card">
            <div class="section-top"><h3>文档格式分布</h3><span>共 {{ docs.length }} 篇</span></div>
            <div v-if="docs.length" class="chart-wrap">
              <div class="ring" :style="{background:pie}"><div><strong>{{ docs.length }}</strong>文档</div></div>
              <div class="legend"><div v-for="([type,n],i) in formats" :key="type"><i :style="{background:colors[i%colors.length]}"/>{{ type }} <strong>{{ n }} 篇</strong> {{ Math.round(100*n/docs.length) }}%</div></div>
            </div>
            <p v-else class="workspace-empty">暂无可见文档</p>
          </section>
          <section class="workspace-card">
            <div class="section-top"><h3>{{ admin?'索引状态':'文档处理' }}</h3><button class="mini-button" @click="emit('go',admin?'indexes':'documents')">查看详情 →</button></div>
            <p v-if="monitorError" class="danger">{{ monitorError }}</p>
            <template v-else-if="index">
              <div class="fact"><span>HNSW 向量索引</span><b>{{ index.ready?'可用':'精确检索' }}</b></div>
              <div class="fact"><span>BM25 倒排索引</span><b>{{ index.bm_count===null?'未加载':index.bm_count+' 个子块' }}</b></div>
              <div class="fact"><span>向量维度</span><b>{{ index.dimension }} 维</b></div>
              <div class="fact"><span>双库同步</span><strong :class="index.synced?'success':'danger'">{{ syncText }}</strong></div>
            </template>
            <template v-else><div class="fact" v-for="s in statuses" :key="s"><span>{{ documentStatusLabel(s) }}</span><b>{{ docs.filter(d=>d.status===s).length }} 篇</b></div><p v-if="!statuses.length" class="muted">暂无数据</p></template>
          </section>
        </div>
        <section class="workspace-card">
          <div class="section-top"><h3>最近更新</h3><button class="mini-button" @click="emit('go','documents')">全部文档 →</button></div>
          <button v-for="d in docs.slice(0,5)" :key="d.id" class="recent" @click="emit('select',d.id)"><small>{{ format(d) }}</small><strong>{{ d.title }}</strong><span :class="['status-badge',documentStatusClass(d.status)]">{{ documentStatusLabel(d.status) }}</span><time>{{ formatDate(d.updated_at) }}</time></button>
          <p v-if="!docs.length" class="muted">暂无可见文档</p>
        </section>
      </template>
      <template v-if="view==='indexes'">
        <p v-if="monitorError" class="notice danger">{{ monitorError }}</p>
        <template v-else-if="index">
          <section class="workspace-card">
            <div class="section-top"><h3>发布批次 #{{ index.published }}</h3><b :class="index.synced?'success':'danger'">{{ syncText }} · {{ measured }}</b></div>
            <div class="sync-line"><span>MySQL 业务子块 <b>{{ index.business }}</b></span>→<span>PostgreSQL 子块 <b>{{ index.total }}</b></span>→<span>有效向量 <b>{{ index.vectors }}</b></span></div>
            <p v-if="index.jobs.length" class="danger">未完成任务　{{ index.jobs.map(j=>j.state+' × '+j.n).join('，') }}</p>
            <p class="muted">按当前发布批次、记录数量、模型维度及未完成任务核对。此检查不逐条比对向量内容。</p>
          </section>
          <div class="dash-grid">
            <section class="workspace-card"><h3>HNSW 向量索引</h3>
              <div class="fact"><span>物理索引</span><b>{{ index.hnsw?'有效':'未就绪' }}</b></div>
              <div class="fact"><span>检索策略</span><b>{{ index.ready?'自适应选路':'精确检索' }}</b></div>
              <div class="fact"><span>精确检索阈值</span><b>{{ index.threshold }} 个子块</b></div>
              <div class="fact"><span>嵌入模型</span><b>{{ index.model }}</b></div>
              <div class="fact"><span>向量维度</span><b>{{ index.dimension }}</b></div>
            </section>
            <section class="workspace-card"><h3>BM25 倒排索引</h3>
              <div class="fact"><span>当前进程</span><b>{{ index.bm_version==null?'尚未加载':index.bm_version===index.published?'版本一致':'等待刷新' }}</b></div>
              <div class="fact"><span>索引版本</span><b>{{ index.bm_version??'—' }}</b></div>
              <div class="fact"><span>已索引子块</span><b>{{ index.bm_count??'—' }}</b></div>
              <div class="fact"><span>词项数</span><b>{{ index.terms??'—' }}</b></div>
              <p class="muted">按命中规模选择稀疏或稠密评分路径。</p>
            </section>
          </div>
        </template>
        <p v-else class="muted">请先选择知识库</p>
      </template>
      <section v-if="view==='permissions'" class="workspace-card">
        <div class="section-top"><h3>账号与部门</h3><div class="tool-row">
          <SharingPanel @saved="reloadAfterClose=true" @closed="afterClose"/>
          <button class="quiet-button" @click="emit('accounts')"><Glyph name="team"/>账号管理</button>
        </div></div>
        <p class="muted">{{ users.length }} 个账号 · {{ directory.departments.length }} 个部门</p>
        <div class="table-scroll"><table><thead><tr><th>用户名</th><th>角色</th><th>所在部门</th><th>状态</th></tr></thead>
          <tbody><tr v-for="u in users" :key="u.id"><td data-label="用户名">{{ u.username }}</td><td data-label="角色">{{ roles[u.role] }}</td><td data-label="所在部门">{{ memberNames(u) }}</td><td data-label="状态" :class="u.enabled?'success':'danger'">{{ u.enabled?'已启用':'已停用' }}</td></tr></tbody>
        </table></div>
      </section>
      <section v-if="['documents','permissions','activity'].includes(view)" class="workspace-card">
        <div class="section-top"><h3>{{ view==='activity'?'最近 200 条记录':view==='permissions'?'文档授权':'文档列表' }}</h3>
          <button v-if="view==='documents' && writable" @click="emit('go','import')"><Glyph name="upload"/>导入知识</button>
        </div>
        <div class="filters">
          <input v-model="query" type="search" aria-label="筛选列表" :placeholder="view==='activity'?'搜索操作人、操作或对象':'搜索标题、文件名或格式'"/>
          <select v-if="view==='activity'" v-model="filter" aria-label="操作类型"><option value="">全部操作</option><option v-for="op in [...new Set(events.map(operation))]" :key="op">{{ op }}</option></select>
          <select v-else v-model="filter" aria-label="解析状态"><option value="">全部状态</option><option v-for="s in statuses" :key="s" :value="s">{{ documentStatusLabel(s) }}</option></select>
        </div>
        <div v-if="view==='activity'" class="table-scroll"><table><thead><tr><th>时间</th><th>操作人</th><th>操作</th><th>对象 / 范围</th><th>结果</th></tr></thead>
          <tbody><tr v-for="e in rows" :key="e.id"><td data-label="时间">{{ formatDate(e.created_at) }}</td><td data-label="操作人">{{ e.username||'—' }}</td><td data-label="操作">{{ operation(e) }}</td>
            <td data-label="对象 / 范围">{{ docName(e) }}<small v-if="e.resource_id && e.label">{{ e.resource_id }}</small></td><td data-label="结果" :class="e.status<300?'success':'danger'">{{ e.status<300?'成功':'失败 '+e.status }}</td></tr></tbody></table>
        </div>
        <div v-else class="table-scroll"><table><thead><tr><th>文档</th><th>格式</th><th>解析状态</th><th>子块</th><th>可见范围</th><th>更新时间</th><th>操作</th></tr></thead>
          <tbody><tr v-for="d in rows" :key="d.id"><td data-label="文档"><strong>{{ d.title }}</strong><small v-if="d.filename!==d.title">{{ d.filename }}</small></td>
            <td data-label="格式">{{ format(d) }}</td><td data-label="解析状态"><span :class="['status-badge',documentStatusClass(d.status)]">{{ documentStatusLabel(d.status) }}</span></td>
            <td data-label="子块">{{ d.total_chunks }}</td><td data-label="可见范围">{{ tenancy?(rights[policies[d.id]?.visibility]||'未知'):'全平台' }}</td>
            <td data-label="更新时间">{{ formatDate(d.updated_at) }}</td><td data-label="操作"><div class="tool-row"><button class="mini-button" @click="emit('select',d.id)">详情</button>
            <SharingPanel v-if="writable && policies[d.id]?.manage" :doc-id="d.id" :title="d.title" @saved="reloadAfterClose=true" @closed="afterClose"/></div></td>
          </tr></tbody></table></div>
        <p v-if="!rows.length" class="workspace-empty">{{ query||filter?'没有符合条件的记录':view==='activity'?'暂无操作记录':'暂无可见文档' }}</p>
        <div class="pager"><span>共 {{ selected.length }} 条</span><button class="mini-button" :disabled="page<=1" @click="page--">上一页</button>{{ page }} / {{ pages }}<button class="mini-button" :disabled="page>=pages" @click="page++">下一页</button></div>
      </section>
    </template>
  </div>
</template>
