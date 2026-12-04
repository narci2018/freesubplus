console.log('[APP] Script loaded');
console.log('[CFPROXY DEBUG] Script loaded');
const { createApp, ref, computed, onMounted, nextTick, watch } = Vue;



const RECOMMENDED_SOURCES = [
  "https://zip.cm.edu.kg/all.txt",
  "https://bestcf.pages.dev/domain/all.txt",
  "https://bestcf.pages.dev/domain/mini.txt",
  "https://bestcf.pages.dev/domain/Domain-Asia.txt",
  "https://bestcf.pages.dev/vps789/top10.txt",
  "https://bestcf.pages.dev/vps789/top20.txt",
  "https://bestcf.pages.dev/vps789/top50.txt",
  "https://bestcf.pages.dev/vps789/top100.txt",
  "https://bestcf.pages.dev/domain/Domain-AI-VPS789.txt",
  "https://bestcf.pages.dev/domain/ygkkk/all.txt",
  "https://bestcf.pages.dev/domain/qms/all.txt",
  "https://bestcf.pages.dev/domain/fiatnorm/all.txt",
  "https://bestcf.pages.dev/domain/senflare/all.txt",
  "https://bestcf.pages.dev/domain/wuya/all.txt",
  "https://bestcf.pages.dev/domain/ircf/all.txt",
  "https://bestcf.pages.dev/domain/Domain-TOP.txt",
  "https://bestcf.pages.dev/wetest/ipv4.txt",
  "https://bestcf.pages.dev/uouin/all.txt",
  "https://bestcf.pages.dev/xinyitang3/ipv4.txt",
  "https://bestcf.pages.dev/luoli/all.txt",
  "https://bestcf.pages.dev/cfyes/ipv4.txt",
  "https://bestcf.pages.dev/cfyes/ipv6.txt",
  "https://addressesapi.090227.xyz/CloudFlareYes",
  "https://bestcf.pages.dev/tiancheng/all.txt",
  "https://bestcf.pages.dev/tiancheng/mini.txt",
  "https://bestcf.pages.dev/tiancheng/hk.txt",
  "https://bestcf.pages.dev/tiancheng/sg.txt",
  "https://bestcf.pages.dev/tiancheng/jp.txt",
  "https://bestcf.pages.dev/tiancheng/kr.txt",
  "https://bestcf.pages.dev/tiancheng/us.txt",
  "https://bestcf.pages.dev/s5gy/all.txt",
  "https://bestcf.pages.dev/s5gy/mini.txt",
  "https://bestcf.pages.dev/s5gy/hk.txt",
  "https://bestcf.pages.dev/s5gy/sg.txt",
  "https://bestcf.pages.dev/s5gy/jp.txt",
  "https://bestcf.pages.dev/s5gy/kr.txt",
  "https://bestcf.pages.dev/s5gy/us.txt",
  "https://bestcf.pages.dev/s5gy/tw.txt",
  "https://bestcf.pages.dev/gslege/Cfxyz.txt",
  "https://bestcf.pages.dev/gslege/SG.txt",
  "https://bestcf.pages.dev/gslege/DE.txt",
  "https://bestcf.pages.dev/gslege/US.txt",
  "https://cf.junzhen.qzz.io/best_ips.txt",
  "https://cf.junzhen.qzz.io/best_ips_bj.txt",
  "https://raw.githubusercontent.com/svip-s/cloudflare_ip/refs/heads/main/best_ips.txt",
  "https://raw.githubusercontent.com/love-ztm/cfip/refs/heads/main/best_ips.txt",
  "https://raw.githubusercontent.com/love-ztm/cfip/refs/heads/main/ubest_ips.txt",
  "https://bestcf.pages.dev/zhixuanwang/ipv4-onlyip.txt",
  "https://addressesapi.090227.xyz/ip.164746.xyz",
  "https://bestcf.pages.dev/vvhan/ipv4.txt",
  "https://bestcf.pages.dev/vvhan/ipv6.txt",
  "https://bestcf.pages.dev/nirevil/ipv4.txt",
  "https://bestcf.pages.dev/nirevil/ipv6.txt",
  "https://raw.githubusercontent.com/ymyuuu/IPDB/refs/heads/main/BestCF/bestcfv4.txt",
  "https://raw.githubusercontent.com/ymyuuu/IPDB/refs/heads/main/BestCF/bestcfv6.txt",
  "https://raw.githubusercontent.com/yuanxiawan/cfipv4db/refs/heads/main/cfip.txt",
  "https://bestcf.pages.dev/cmliu/all.txt",
  "https://bestcf.pages.dev/cmliu2/all.txt",
  "https://bestcf.pages.dev/moistr/all.txt",
  "https://bestcf.pages.dev/lzj/all.txt",
  "https://bestcf.pages.dev/lajiao/all.txt",
  "https://bestcf.pages.dev/kristi/all.txt",
  "https://raw.githubusercontent.com/joname1/BestCFip/refs/heads/main/ipv4.txt",
  "https://raw.githubusercontent.com/joname1/BestCFip/refs/heads/main/ipv6.txt",
  "https://raw.githubusercontent.com/Senflare/Senflare-IP/refs/heads/main/IPlist-Pro.txt",
  "https://bestcf.pages.dev/ircf/ipv4.txt",
  "https://raw.githubusercontent.com/einsitang/my-fast-cf-ip/refs/heads/master/fastips.txt",
  "https://raw.githubusercontent.com/hubbylei/bestcf/refs/heads/main/bestcf.txt",
  "https://raw.githubusercontent.com/gshtwy/CF-DNS-Clone/refs/heads/main/wetest-cloudflare-v4.txt",
  "https://warp-masque-bestip.pages.dev/?ips=50&level=all&port=random",
  "https://warp-masque-bestip.pages.dev/?ips=50&level=p0&port=random",
  "https://warp-masque-bestip.pages.dev/?ips=50&level=198&port=random",
  "https://warp-masque-bestip.pages.dev/?ips=50&level=193&port=random",
  "https://warp-masque-bestip.pages.dev/?ips=50&level=192&port=random",
  "https://bestcf.pages.dev/random-region/mix2.txt",
  "https://090227.pages.dev/bestcf?isp=all&ips=20",
  "https://randomip.pages.dev/?c=all&n=50&p=random",
  "https://bestcf.pages.dev/tiancheng2/all.txt",
  "https://bestcf.pages.dev/tiancheng3/all.txt"
];

createApp({
  setup() {
    const currentTab = ref('dashboard');
    const tabs = [
      { id: 'dashboard', name: '仪表盘', icon: 'layout-dashboard' },
      { id: 'sources', name: '订阅源管理', icon: 'server' },
      { id: 'naming', name: '节点命名规则', icon: 'tag' },
      { id: 'cf', name: 'Cloudflare 优选', icon: 'sparkles' },
      { id: 'cfproxy', name: 'CF 代理节点', icon: 'shield-check' },
      { id: 'console', name: '运行控制台', icon: 'terminal' },
      { id: 'settings', name: '系统设置', icon: 'settings' },
      { id: 'residential', name: '住宅IP管理', icon: 'home' },
    ];

    const status = ref({
      is_running: false,
      current_stage: 'idle',
      progress: { current: 0, total: 0, percentage: 0 },
      last_run: null,
      last_status: '就绪',
      last_node_count: 0,
      last_residential_count: 0,
      output_files: []
    });

    const stats = ref({
      total_nodes: 0,
      residential_nodes: 0,
      by_proto: {},
      top_countries: {}
    });

    const config = ref({
      port: 18168,
      scheduler: { enabled: true, interval_hours: 6 },
      naming_rule: { template: '{flag} {cname} {idx:02d}{tag}{risk_tag} - {lat_str}-{spd_str}' },
      cf_clean_ip: { enabled: true, custom_ips: [], top_n_to_use: 3 },
      network: { front_proxy: '', max_workers: 32 },
      github_sync: { enabled: false, token: '', repo: '', branch: 'main', target_dir: 'output', cdn_links: {} }
    });

    const sources = ref([]);
    const cleanIps = ref([]);
    const testingCf = ref(false);
    const logs = ref([]);
    const customIpsText = ref('');
    const showAddModal = ref(false);
    const newSource = ref({ name: '', url: '' });
    const showEditModal = ref(false);
    const editSourceForm = ref({ id: '', name: '', url: '', enabled: true });

    // Toast
    const toast = ref({ show: false, message: '' });
    const showToast = (msg) => {
      toast.value = { show: true, message: msg };
      setTimeout(() => { toast.value.show = false; }, 3000);
    };

    // --- 节点列表弹窗状态 ---
    const showNodesModal = ref(false);
    const nodesModalFilter = ref('all');
    const nodesList = ref([]);
    const loadingNodes = ref(false);
    const nodesSearch = ref('');
    const nodesProtoFilter = ref('ALL');
    const nodesPage = ref(1);
    const nodesPerPage = ref(30);

    const availableProtos = computed(() => {
      const set = new Set();
      nodesList.value.forEach(n => { if (n.proto) set.add(n.proto); });
      return Array.from(set).sort();
    });

    const filteredNodes = computed(() => {
      let list = nodesList.value;
      const kw = nodesSearch.value.trim().toLowerCase();
      if (kw) {
        list = list.filter(n => 
          (n.tag && n.tag.toLowerCase().includes(kw)) ||
          (n.server && n.server.toLowerCase().includes(kw)) ||
          (n.proto && n.proto.toLowerCase().includes(kw)) ||
          (String(n.port).includes(kw))
        );
      }
      if (nodesProtoFilter.value !== 'ALL') {
        list = list.filter(n => n.proto === nodesProtoFilter.value);
      }
      return list;
    });

    const totalNodesPages = computed(() => Math.ceil(filteredNodes.value.length / nodesPerPage.value) || 1);

    const paginatedNodes = computed(() => {
      const start = (nodesPage.value - 1) * nodesPerPage.value;
      return filteredNodes.value.slice(start, start + nodesPerPage.value);
    });

    const openNodesModal = async (filter) => {
      nodesModalFilter.value = filter;
      showNodesModal.value = true;
      loadingNodes.value = true;
      nodesSearch.value = '';
      nodesProtoFilter.value = 'ALL';
      nodesPage.value = 1;
      nextTick(() => { lucide.createIcons(); });
      try {
        const r = await fetch(`/api/nodes?filter=${filter}`);
        if (r.ok) {
          const d = await r.json();
          nodesList.value = d.nodes || [];
        }
      } catch (e) {
        showToast('获取节点列表失败: ' + e);
      } finally {
        loadingNodes.value = false;
        nextTick(() => { lucide.createIcons(); });
      }
    };

    const copyAllFilteredNodes = () => {
      const uris = filteredNodes.value.map(n => n.raw_uri || `${n.proto.toLowerCase()}://${n.server}:${n.port}#${encodeURIComponent(n.tag)}`).filter(Boolean);
      if (!uris.length) {
        showToast('当前无可用节点链接');
        return;
      }
      copyText(uris.join('\n'));
      showToast(`已成功复制 ${uris.length} 个节点链接到剪贴板！`);
    };

    const copyNodeUri = (node) => {
      const uri = node.raw_uri || `${node.proto.toLowerCase()}://${node.server}:${node.port}#${encodeURIComponent(node.tag)}`;
      copyText(uri);
    };

    const getProtoBadgeClass = (proto) => {
      const p = (proto || '').toUpperCase();
      if (p.includes('VLESS')) return 'bg-cyan-500/20 text-cyan-300 border border-cyan-500/30';
      if (p.includes('VMESS')) return 'bg-indigo-500/20 text-indigo-300 border border-indigo-500/30';
      if (p.includes('SS') || p.includes('SHADOWSOCKS')) return 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/30';
      if (p.includes('TROJAN')) return 'bg-amber-500/20 text-amber-300 border border-amber-500/30';
      if (p.includes('HYSTERIA') || p.includes('TUIC')) return 'bg-rose-500/20 text-rose-300 border border-rose-500/30';
      return 'bg-slate-800 text-slate-300 border border-white/10';
    };

    // --- 批量导入订阅源弹窗状态 ---
    const showBatchModal = ref(false);
    const batchUrlsText = ref('');
    const batchPrefix = ref('');

    const openBatchSourceModal = () => {
      showBatchModal.value = true;
      nextTick(() => { lucide.createIcons(); });
    };

    const fillRecommendedSources = () => {
      batchUrlsText.value = RECOMMENDED_SOURCES.join('\n');
      showToast(`已填入 ${RECOMMENDED_SOURCES.length} 个优质订阅源`);
    };

    const getBatchUrlCount = () => {
      return batchUrlsText.value.split('\n').map(s => s.trim()).filter(s => s.startsWith('http://') || s.startsWith('https://')).length;
    };

    const confirmBatchAddSources = async () => {
      const urls = batchUrlsText.value.split('\n').map(s => s.trim()).filter(s => s.startsWith('http://') || s.startsWith('https://'));
      if (!urls.length) {
        showToast('请在文本框中输入至少一个合法的 HTTP/HTTPS 链接');
        return;
      }
      try {
        const r = await fetch('/api/sources/batch', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ urls: urls, prefix: batchPrefix.value })
        });
        const res = await r.json();
        if (r.ok) {
          showToast(`导入成功！新增 ${res.added_count} 个订阅源 (跳过重复 ${res.skipped_count} 个)`);
          showBatchModal.value = false;
          batchUrlsText.value = '';
          fetchSources();
        } else {
          showToast('导入失败: ' + res.detail);
        }
      } catch (e) {
        showToast('批量导入异常: ' + e);
      }
    };

    // --- GitHub 同步弹窗状态 ---
    const showGitHubModal = ref(false);
    const testingGitHub = ref(false);
    const syncingGitHub = ref(false);
    const loadingGhHistory = ref(false);
    const ghHistory = ref([]);
    const ghNodeCounts = ref({ total: 0, general: 0, residential: 0, clash: 0, v2ray: 0, singbox: 0 });
    const ghForm = ref({
      enabled: false,
      token: '',
      repo: '',
      branch: 'main',
      target_dir: 'output'
    });

    const loadGitHubHistory = async () => {
      loadingGhHistory.value = true;
      try {
        const r = await fetch('/api/github-sync/history?limit=50');
        if (r.ok) {
          const d = await r.json();
          ghHistory.value = d.history || [];
          nextTick(() => { if (window.lucide) lucide.createIcons(); });
        }
      } catch (e) {
        console.error('加载 GitHub 历史异常:', e);
      } finally {
        loadingGhHistory.value = false;
      }
    };

    const clearGitHubHistory = async () => {
      if (!confirm('确定要清空所有 GitHub 更新历史记录吗？')) return;
      try {
        const r = await fetch('/api/github-sync/history', { method: 'DELETE' });
        if (r.ok) {
          showToast('更新历史记录已清空');
          ghHistory.value = [];
        }
      } catch (e) {
        showToast('清空异常: ' + e);
      }
    };

    const openGitHubModal = async () => {
      showGitHubModal.value = true;
      loadGitHubHistory();
      nextTick(() => { if (window.lucide) lucide.createIcons(); });
      try {
        const r = await fetch('/api/github-sync');
        if (r.ok) {
          const d = await r.json();
          const cfg = d.config || {};
          ghForm.value = {
            enabled: cfg.enabled || false,
            token: cfg.token || '',
            repo: cfg.repo || '',
            branch: cfg.branch || 'main',
            target_dir: cfg.target_dir || 'output'
          };
          if (d.node_counts) {
            ghNodeCounts.value = d.node_counts;
          }
          if (d.history && Array.isArray(d.history)) {
            ghHistory.value = d.history;
          }
        }
      } catch (e) {}
    };

    const getJsdelivrUrl = (filename) => {
      const repo = (ghForm.value.repo || '').trim().replace(/^\/|\/$/g, '');
      const branch = (ghForm.value.branch || 'main').trim();
      const dir = (ghForm.value.target_dir || 'output').trim().replace(/^\/|\/$/g, '');
      const path = dir ? `${dir}/${filename}` : filename;
      const targetRepo = repo || '<用户名>/<仓库名>';
      return `https://cdn.jsdelivr.net/gh/${targetRepo}@${branch}/${path}`;
    };

    const getGithubRawUrl = (filename) => {
      const repo = (ghForm.value.repo || '').trim().replace(/^\/|\/$/g, '');
      const branch = (ghForm.value.branch || 'main').trim();
      const dir = (ghForm.value.target_dir || 'output').trim().replace(/^\/|\/$/g, '');
      const path = dir ? `${dir}/${filename}` : filename;
      const targetRepo = repo || '<用户名>/<仓库名>';
      return `https://raw.githubusercontent.com/${targetRepo}/${branch}/${path}`;
    };

    const testGitHubConnection = async () => {
      if (!ghForm.value.token || !ghForm.value.repo) {
        showToast('请先输入 GitHub Token 和仓库名称');
        return;
      }
      testingGitHub.value = true;
      try {
        const r = await fetch('/api/github-sync/test', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(ghForm.value)
        });
        const res = await r.json();
        if (res.status === 'ok') {
          showToast(res.message);
        } else {
          showToast('连接失败: ' + res.message);
        }
      } catch (e) {
        showToast('测试网络异常: ' + e);
      } finally {
        testingGitHub.value = false;
      }
    };

    const saveGitHubConfig = async () => {
      try {
        const r = await fetch('/api/github-sync', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(ghForm.value)
        });
        if (r.ok) {
          showToast('GitHub 同步配置已成功保存！');
          fetchConfig();
          showGitHubModal.value = false;
        } else {
          showToast('保存失败');
        }
      } catch (e) {
        showToast('保存异常: ' + e);
      }
    };

    const syncGitHubNow = async () => {
      syncingGitHub.value = true;
      try {
        const r = await fetch('/api/github-sync/now', { method: 'POST' });
        const res = await r.json();
        if (r.ok && res.status === 'ok') {
          showToast(res.message);
          fetchStatus();
          await loadGitHubHistory();
        } else {
          showToast('同步失败: ' + (res.message || res.detail));
          await loadGitHubHistory();
        }
      } catch (e) {
        showToast('同步异常: ' + e);
      } finally {
        syncingGitHub.value = false;
      }
    };

    const nameTags = [
      { key: '{flag}', desc: '国旗Emoji' },
      { key: '{cname}', desc: '地区中文全称' },
      { key: '{cc}', desc: '国家代码HK/TW' },
      { key: '{idx:02d}', desc: '两位序号01' },
      { key: '{tag}', desc: '家宽标识' },
      { key: '{risk_tag}', desc: '风控分数' },
      { key: '{lat_str}', desc: '延迟如93ms' },
      { key: '{spd_str}', desc: '带宽如45Mbps' },
      { key: '{proto}', desc: '协议类型' },
    ];

    const insertTag = (tagKey) => {
      config.value.naming_rule.template += tagKey;
    };

    const previewNodeName = computed(() => {
      let tmpl = config.value.naming_rule?.template || '{flag} {cname} {idx:02d}{tag} - {lat_str}-{spd_str}';
      return tmpl
        .replace('{flag}', '🇭🇰')
        .replace('{cname}', '中国香港 (Hong Kong)')
        .replace('{country}', '中国香港 (Hong Kong)')
        .replace('{cc}', 'HK')
        .replace('{idx:02d}', '01')
        .replace('{idx}', '1')
        .replace('{tag}', ' (家宽)')
        .replace('{risk_tag}', '')
        .replace('{lat_str}', '93ms')
        .replace('{latency}', '93ms')
        .replace('{spd_str}', '45Mbps')
        .replace('{speed}', '45Mbps')
        .replace('{proto}', 'VLESS');
    });

    const subUrl = (filename) => {
      const host = window.location.host;
      const protocol = window.location.protocol;
      return `${protocol}//${host}/sub/${filename}`;
    };

    const copyText = (text) => {
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(text);
      } else {
        const inp = document.createElement('input');
        inp.value = text;
        document.body.appendChild(inp);
        inp.select();
        document.execCommand('copy');
        document.body.removeChild(inp);
      }
      showToast('链接已复制到剪贴板！');
    };

    const stageName = (st) => {
      const names = {
        idle: '空闲',
        starting: '正在准备启动',
        preparing: '校验 sing-box 内核及环境',
        fetching: '抓取全部上游订阅源',
        parsing: '协议特征智能解包解析',
        optimizing_cf: 'Cloudflare 优选 IP 注入',
        prefiltering: 'DoH + 端口连通性预检',
        probing: '多进程真实隧道 HTTPS 测活',
        chain_retest: '家宽双跳链式复测',
        exporting: '生成多格式客户端订阅'
      };
      return names[st] || st;
    };

    const getLogColor = (line) => {
      if (line.includes('[错误]') || line.includes('❌') || line.includes('[✗]')) return 'text-red-400';
      if (line.includes('🎉') || line.includes('[+]') || line.includes('[✓]')) return 'text-emerald-400';
      if (line.includes('🚀') || line.includes('===') || line.includes('优选') || line.includes('[⚡]')) return 'text-cyan-300 font-bold';
      if (line.includes('进度:')) return 'text-indigo-300';
      return 'text-slate-300';
    };

    const clearLogs = () => { logs.value = []; };

    // --- API Calls ---
    const fetchStatus = async () => {
      try {
        const r = await fetch('/api/status');
        if (r.ok) status.value = await r.json();
      } catch (e) {}
    };

    const fetchStats = async () => {
      try {
        const r = await fetch('/api/stats');
        if (r.ok) {
          stats.value = await r.json();
          renderCharts();
        }
      } catch (e) {}
    };

    const fetchConfig = async () => {
      try {
        const r = await fetch('/api/config');
        if (r.ok) {
          const cfg = await r.json();
          config.value = cfg;
          customIpsText.value = (cfg.cf_clean_ip?.custom_ips || []).join('\n');
        }
      } catch (e) {}
    };

    const fetchSources = async () => {
      try {
        const r = await fetch('/api/sources');
        if (r.ok) {
          const list = await r.json();
          // 按成功次数降序排列，按失败次数升序排列
          sources.value = list.sort((a, b) => {
            const scA = a.success_count || 0;
            const scB = b.success_count || 0;
            if (scB !== scA) return scB - scA;
            const fcA = a.fail_count || 0;
            const fcB = b.fail_count || 0;
            return fcA - fcB;
          });
          nextTick(() => { lucide.createIcons(); });
        }
      } catch (e) {}
    };

    const fetchCleanIps = async () => {
      try {
        const r = await fetch('/api/cf-clean-ips');
        if (r.ok) {
          const d = await r.json();
          cleanIps.value = d.clean_ips || [];
        }
      } catch (e) {}
    };

    const testCleanIps = async () => {
      testingCf.value = true;
      try {
        const r = await fetch('/api/cf-clean-ips/test', { method: 'POST' });
        if (r.ok) {
          const d = await r.json();
          cleanIps.value = d.clean_ips || [];
          showToast('Clean IP 测速更新完成！');
        }
      } catch (e) {
        showToast('测速失败: ' + e);
      } finally {
        testingCf.value = false;
      }
    };

    const triggerRun = async () => {
      try {
        const r = await fetch('/api/run', { method: 'POST' });
        const res = await r.json();
        if (r.ok) {
          showToast(res.message);
          fetchStatus();
          currentTab.value = 'console';
        } else {
          showToast('失败: ' + res.detail);
        }
      } catch (e) {
        showToast('请求异常: ' + e);
      }
    };

    const toggleSource = async (id) => {
      try {
        const r = await fetch(`/api/sources/${id}/toggle`, { method: 'POST' });
        if (r.ok) fetchSources();
      } catch (e) {}
    };

    // --- 批量选中与删除订阅源 ---
    const selectedSourceIds = ref([]);

    const isAllSourcesSelected = computed(() => {
      if (!sources.value || sources.value.length === 0) return false;
      return sources.value.length === selectedSourceIds.value.length;
    });

    const toggleSelectAllSources = () => {
      if (isAllSourcesSelected.value) {
        selectedSourceIds.value = [];
      } else {
        selectedSourceIds.value = sources.value.map(s => s.id);
      }
    };

    const batchDeleteSources = async () => {
      const count = selectedSourceIds.value.length;
      if (count === 0) {
        showToast('请先勾选需要删除的订阅源');
        return;
      }
      if (!confirm(`确定要批量删除选中的 ${count} 个订阅源吗？删除后不可撤销。`)) return;
      try {
        const r = await fetch('/api/sources/batch-delete', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ids: selectedSourceIds.value })
        });
        const res = await r.json();
        if (r.ok && res.status === 'ok') {
          showToast(`已成功批量删除 ${res.deleted_count} 个订阅源！`);
          selectedSourceIds.value = [];
          fetchSources();
        } else {
          showToast('批量删除失败: ' + (res.detail || '未知错误'));
        }
      } catch (e) {
        showToast('批量删除异常: ' + e);
      }
    };

    const deleteSource = async (id) => {
      if (!confirm('确认删除此订阅源吗？')) return;
      try {
        const r = await fetch(`/api/sources/${id}`, { method: 'DELETE' });
        if (r.ok) {
          showToast('已删除订阅源');
          selectedSourceIds.value = selectedSourceIds.value.filter(item => item !== id);
          fetchSources();
        }
      } catch (e) {}
    };

    const openAddSourceModal = () => {
      newSource.value = { name: '', url: '' };
      showAddModal.value = true;
      nextTick(() => { lucide.createIcons(); });
    };

    const confirmAddSource = async () => {
      if (!newSource.value.url) return;
      try {
        const r = await fetch('/api/sources', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(newSource.value)
        });
        if (r.ok) {
          showToast('添加成功');
          showAddModal.value = false;
          fetchSources();
        }
      } catch (e) {
        showToast('添加失败');
      }
    };

    const openEditSourceModal = (src) => {
      editSourceForm.value = {
        id: src.id,
        name: src.name || '',
        url: src.url || '',
        enabled: src.enabled !== false
      };
      showEditModal.value = true;
      nextTick(() => { lucide.createIcons(); });
    };

    const confirmEditSource = async () => {
      if (!editSourceForm.value.url) {
        showToast('订阅源链接不能为空');
        return;
      }
      try {
        const r = await fetch(`/api/sources/${editSourceForm.value.id}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            name: editSourceForm.value.name,
            url: editSourceForm.value.url,
            enabled: editSourceForm.value.enabled
          })
        });
        if (r.ok) {
          showToast('订阅源修改已保存！');
          showEditModal.value = false;
          fetchSources();
        } else {
          const res = await r.json();
          showToast('修改失败: ' + (res.detail || '未知错误'));
        }
      } catch (e) {
        showToast('保存修改异常: ' + e);
      }
    };

    const testSource = async (src) => {
      showToast(`正在测试抓取: ${src.name}...`);
      try {
        const r = await fetch('/api/sources/test', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ url: src.url })
        });
        const res = await r.json();
        if (res.status === 'ok') {
          showToast(`测试成功! 提取到 ${res.node_count} 个节点`);
        } else {
          showToast(`拉取失败: ${res.message}`);
        }
      } catch (e) {
        showToast('测试网络异常');
      } finally {
        fetchSources();
      }
    };

    const saveNamingRule = async () => {
      try {
        const r = await fetch('/api/config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ naming_rule: config.value.naming_rule })
        });
        if (r.ok) showToast('命名规则已保存！');
      } catch (e) {
        showToast('保存失败');
      }
    };

    const saveCleanIpConfig = async () => {
      const ips = customIpsText.value.split('\n').map(s => s.trim()).filter(Boolean);
      config.value.cf_clean_ip.custom_ips = ips;
      try {
        const r = await fetch('/api/config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ cf_clean_ip: config.value.cf_clean_ip })
        });
        if (r.ok) {
          showToast('Cloudflare 优选设置已保存！');
          fetchCleanIps();
        }
      } catch (e) {
        showToast('保存失败');
      }
    };

    const saveGlobalSettings = async () => {
      try {
        const r = await fetch('/api/config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            scheduler: config.value.scheduler,
            network: config.value.network
          })
        });
        if (r.ok) showToast('全局配置已成功保存！');
      } catch (e) {
        showToast('保存失败');
      }
    };

    // --- 统一定时任务管理 ---
    const scheduledTasks = ref([]);
    const loadingTasks = ref(false);
    const taskRunning = ref({});

    const fetchScheduledTasks = async () => {
      loadingTasks.value = true;
      try {
        const r = await fetch('/api/tasks');
        const d = await r.json();
        if (d.status === 'ok') {
          scheduledTasks.value = d.tasks || [];
        }
      } catch (e) {
        console.error('获取定时任务失败:', e);
      } finally {
        loadingTasks.value = false;
      }
    };

    const toggleTask = async (task) => {
      const newEnabled = !task.enabled;
      try {
        const r = await fetch(`/api/tasks/${task.id}/toggle`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled: newEnabled })
        });
        const d = await r.json();
        if (d.status === 'ok') {
          task.enabled = newEnabled;
          showToast(`任务 [${task.name}] 已${newEnabled ? '启用' : '停用'}`);
          fetchScheduledTasks();
          fetchConfig();
        } else {
          showToast('切换失败: ' + (d.detail || '未知错误'));
        }
      } catch (e) {
        showToast('请求异常');
      }
    };

    const saveTaskRule = async (task) => {
      try {
        const r = await fetch(`/api/tasks/${task.id}/update`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ rule_value: task.rule_value })
        });
        const d = await r.json();
        if (d.status === 'ok') {
          showToast(`任务 [${task.name}] 规则已保存！`);
          fetchScheduledTasks();
          fetchConfig();
        } else {
          showToast('保存失败: ' + (d.detail || '表达式不合法'));
        }
      } catch (e) {
        showToast('请求异常');
      }
    };

    const triggerTaskNow = async (task) => {
      taskRunning.value[task.id] = true;
      try {
        const r = await fetch(`/api/tasks/${task.id}/run`, {
          method: 'POST'
        });
        const d = await r.json();
        if (d.status === 'ok') {
          showToast(`已成功触发任务: ${task.name}`);
          setTimeout(fetchScheduledTasks, 1500);
        } else {
          showToast('触发失败: ' + (d.detail || d.message));
        }
      } catch (e) {
        showToast('触发异常');
      } finally {
        taskRunning.value[task.id] = false;
      }
    };


    // --- SSE Real-time Logs ---
    let eventSource = null;
    const startLogStream = () => {
      if (eventSource) eventSource.close();
      eventSource = new EventSource('/api/logs/stream');
      eventSource.onmessage = (ev) => {
        if (ev.data && !ev.data.startsWith(':')) {
          logs.value.push(ev.data);
          if (logs.value.length > 2000) logs.value.shift();
          nextTick(() => {
            const el = document.getElementById('terminal-box');
            if (el) el.scrollTop = el.scrollHeight;
          });
        }
      };
    };

    // --- Chart.js Rendering ---
    let protoChart = null;
    let countryChart = null;

    const renderCharts = () => {
      nextTick(() => {
        // 1. Proto Chart
        const pCtx = document.getElementById('protoChart');
        if (pCtx && stats.value.by_proto) {
          const labels = Object.keys(stats.value.by_proto);
          const data = Object.values(stats.value.by_proto);
          if (protoChart) protoChart.destroy();
          protoChart = new Chart(pCtx, {
            type: 'doughnut',
            data: {
              labels: labels.map(l => l.toUpperCase()),
              datasets: [{
                data: data,
                backgroundColor: ['#38bdf8', '#818cf8', '#34d399', '#f59e0b', '#ec4899', '#a855f7'],
                borderColor: '#0f172a',
                borderWidth: 2
              }]
            },
            options: {
              responsive: true,
              maintainAspectRatio: false,
              plugins: { legend: { position: 'bottom', labels: { color: '#94a3b8', font: { size: 11 } } } }
            }
          });
        }

        // 2. Country Chart
        const cCtx = document.getElementById('countryChart');
        if (cCtx && stats.value.top_countries) {
          const labels = Object.keys(stats.value.top_countries);
          const data = Object.values(stats.value.top_countries);
          if (countryChart) countryChart.destroy();
          countryChart = new Chart(cCtx, {
            type: 'bar',
            data: {
              labels: labels,
              datasets: [{
                label: '节点数量',
                data: data,
                backgroundColor: 'rgba(99, 102, 241, 0.7)',
                borderColor: '#6366f1',
                borderRadius: 6
              }]
            },
            options: {
              responsive: true,
              maintainAspectRatio: false,
              plugins: { legend: { display: false } },
              scales: {
                x: { ticks: { color: '#94a3b8', font: { size: 10 } }, grid: { display: false } },
                y: { ticks: { color: '#94a3b8' }, grid: { color: 'rgba(255,255,255,0.05)' } }
              }
            }
          });
        }
      });
    };

    // =========================================================================
    // PROBER & CFBOX & CUSTOM_SUB MODULES
    // =========================================================================
    const proberStatus = ref({ is_testing: false, raw_count: 0, tested_count: 0, countries_count: 0 });
    const proberPoolType = ref('tested');
    const proberPoolData = ref({});
    const proberSelectedCountry = ref('');
    const proberIpListText = ref('');
    const loadingProberPool = ref(false);

    // CFBox
    const cfboxConfig = ref({
      enabled: false,
      url: '',
      uuid: '',
      custom_path: '',
      max_nodes: 499,
      default_per_country: 0,
      country_rules: {}
    });
    const countryRulesList = ref([]);
    const syncingCfbox = ref(false);
    const cfboxSyncMsg = ref('');
    const showDeployModal = ref(false);
    const deploying = ref(false);
    const deployForm = ref({
      account_id: '',
      api_token: '',
      project_name: 'cfbox',
      uuid: '',
      custom_path: ''
    });

    // Custom Sub
    const customZones = ref([]);
    const selectedZone = ref('HK');
    const zoneCidrs = ref([]);
    const customJobs = ref({});
    const scanForm = ref({
      country: 'HK',
      country_name: '中国香港',
      ports: '443,8443,2053',
      cidrsText: ''
    });
    const scanProgress = ref({ scanned: 0, total: 0, is_running: false, results: [] });
    const scanningCustom = ref(false);

    // --- Prober Methods ---
    async function fetchProberStatus() {
      try {
        const res = await fetch('/api/prober/status?t=' + Date.now());
        if (res.ok) proberStatus.value = await res.json();
      } catch (e) { console.error('fetchProberStatus error', e); }
    }

    async function fetchProberPool(type) {
      if (type) proberPoolType.value = type;
      loadingProberPool.value = true;
      try {
        const res = await fetch(`/api/pool/${proberPoolType.value}?t=${Date.now()}`);
        const data = await res.json();
        if (data.status === 'ok') {
          proberPoolData.value = data.data || {};
          const countries = Object.keys(proberPoolData.value).sort();
          if (!proberSelectedCountry.value || !proberPoolData.value[proberSelectedCountry.value]) {
            proberSelectedCountry.value = countries[0] || '';
          }
          updateProberIpList();
        } else {
          proberPoolData.value = {};
          proberIpListText.value = data.message || '节点池暂未生成';
        }
      } catch (e) {
        toast('加载节点池失败: ' + e.message, 'error');
      } finally {
        loadingProberPool.value = false;
      }
    }

    function updateProberIpList() {
      const list = proberPoolData.value[proberSelectedCountry.value] || [];
      proberIpListText.value = list.join('\n');
    }

    async function triggerProberRaw() {
      try {
        const res = await fetch('/api/trigger_update_raw', { method: 'POST' });
        if (res.ok) toast('已触发基础池抓取更新！', 'success');
      } catch (e) { toast('触发失败: ' + e.message, 'error'); }
    }

    async function triggerProberTested() {
      try {
        const res = await fetch('/api/trigger_update_tested', { method: 'POST' });
        const data = await res.json();
        if (data.status === 'busy') {
          toast('测速洗池正在进行中，请耐心等待...', 'info');
          return;
        }
        toast('已启动优选池测速洗池！', 'success');
        proberStatus.value.is_testing = true;
        const interval = setInterval(async () => {
          await fetchProberStatus();
      console.log('[DEBUG] after fetchProberStatus');
          if (!proberStatus.value.is_testing) {
            clearInterval(interval);
            toast('测速洗池完成！正在刷新面板...', 'success');
            await fetchProberPool('tested');
          }
        }, 5000);
      } catch (e) { toast('触发测速失败: ' + e.message, 'error'); }
    }

    async function triggerUpdateMMDB() {
      try {
        const res = await fetch('/api/update_mmdb', { method: 'POST' });
        if (res.ok) toast('已在后台开始更新 GeoLite2 离线数据库', 'info');
      } catch (e) { toast('更新异常: ' + e.message, 'error'); }
    }

    // --- CFBox Methods ---
    async function fetchCfboxConfig() {
      try {
        const res = await fetch('/api/cfbox/config?t=' + Date.now());
        const data = await res.json();
        cfboxConfig.value = data;
        countryRulesList.value = Object.entries(data.country_rules || {}).map(([cc, limit]) => ({ cc, limit }));
      } catch (e) { console.error('fetchCfboxConfig error', e); }
    }

    function addCountryRuleRow() {
      countryRulesList.value.push({ cc: '', limit: 5 });
    }

    function removeCountryRuleRow(idx) {
      countryRulesList.value.splice(idx, 1);
    }

    async function saveCfboxConfig() {
      const rules = {};
      countryRulesList.value.forEach(r => {
        if (r.cc && r.cc.trim()) {
          rules[r.cc.trim().toUpperCase()] = parseInt(r.limit) || 0;
        }
      });
      cfboxConfig.value.country_rules = rules;
      try {
        const res = await fetch('/api/cfbox/config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(cfboxConfig.value)
        });
        if (res.ok) {
          toast('✅ CFBox 联动配置保存成功！', 'success');
        } else {
          toast('保存失败: ' + (await res.text()), 'error');
        }
      } catch (e) { toast('保存异常: ' + e.message, 'error'); }
    }

    async function triggerCfboxSync() {
      syncingCfbox.value = true;
      cfboxSyncMsg.value = '正在向线上 CFBox 推送优选节点...';
      try {
        const res = await fetch('/api/cfbox/sync', { method: 'POST' });
        const data = await res.json();
        if (data.status === 'ok') {
          cfboxSyncMsg.value = '✅ ' + data.message;
          toast(data.message, 'success');
        } else {
          cfboxSyncMsg.value = '❌ 同步失败: ' + data.message;
          toast('同步失败: ' + data.message, 'error');
        }
      } catch (e) {
        cfboxSyncMsg.value = '❌ 请求异常: ' + e.message;
      } finally {
        syncingCfbox.value = false;
      }
    }

    function openDeployModal() {
      showDeployModal.value = true;
    }

    async function submitDeployCFBox() {
      if (!deployForm.value.account_id || !deployForm.value.api_token) {
        toast('请填写 Cloudflare Account ID 和 API Token！', 'warning');
        return;
      }
      deploying.value = true;
      try {
        const res = await fetch('/api/cfbox/deploy', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(deployForm.value)
        });
        const data = await res.json();
        if (res.ok) {
          toast('🚀 部署任务已在后台启动！约需 1~2 分钟发布至 Pages', 'success');
          showDeployModal.value = false;
        } else {
          toast('部署触发失败: ' + JSON.stringify(data), 'error');
        }
      } catch (e) {
        toast('部署异常: ' + e.message, 'error');
      } finally {
        deploying.value = false;
      }
    }

    // --- CFProxy State ---
    const cfproxyConfig = ref({ global_enabled: true, concurrency: 5, instances: [] });
    const syncingCfproxy = ref(false);
    const cfproxySyncMsg = ref('');
    const cfproxyCountries = ref([]);
    const loadingCfproxyCountries = ref(false);
    const showCfproxyAddModal = ref(false);
    const editingCfproxyInst = ref(null);
    const cfproxyForm = ref({
      name: '',
      channel_type: 'cfbox',
      url: '',
      uuid: '',
      custom_path: '',
      admin_password: '',
      push_mode: 'rules',
      max_nodes: 499,
      default_per_country: 0,
      country_rules: {},
      selected_countries: []
    });
    const ALL_COUNTRIES = ref([
      { code: 'US', name: '美国' }, { code: 'HK', name: '香港' }, { code: 'TW', name: '台湾' },
      { code: 'JP', name: '日本' }, { code: 'SG', name: '新加坡' }, { code: 'GB', name: '英国' },
      { code: 'DE', name: '德国' }, { code: 'FR', name: '法国' }, { code: 'NL', name: '荷兰' },
      { code: 'CA', name: '加拿大' }, { code: 'AU', name: '澳大利亚' }, { code: 'KR', name: '韩国' },
      { code: 'PL', name: '波兰' }, { code: 'IT', name: '意大利' }, { code: 'ES', name: '西班牙' },
      { code: 'SE', name: '瑞典' }, { code: 'NO', name: '挪威' }, { code: 'FI', name: '芬兰' },
      { code: 'DK', name: '丹麦' }, { code: 'CH', name: '瑞士' }, { code: 'AT', name: '奥地利' },
      { code: 'BE', name: '比利时' }, { code: 'IE', name: '爱尔兰' }, { code: 'PT', name: '葡萄牙' },
      { code: 'GR', name: '希腊' }, { code: 'CZ', name: '捷克' }, { code: 'RO', name: '罗马尼亚' },
      { code: 'BG', name: '保加利亚' }, { code: 'HR', name: '克罗地亚' }, { code: 'SK', name: '斯洛伐克' },
      { code: 'HU', name: '匈牙利' }, { code: 'LT', name: '立陶宛' }, { code: 'LV', name: '拉脱维亚' },
      { code: 'EE', name: '爱沙尼亚' }, { code: 'RU', name: '俄罗斯' }, { code: 'UA', name: '乌克兰' },
      { code: 'BR', name: '巴西' }, { code: 'MX', name: '墨西哥' }, { code: 'AR', name: '阿根廷' },
      { code: 'CL', name: '智利' }, { code: 'CO', name: '哥伦比亚' }, { code: 'PE', name: '秘鲁' },
      { code: 'IN', name: '印度' }, { code: 'PK', name: '巴基斯坦' }, { code: 'BD', name: '孟加拉' },
      { code: 'LK', name: '斯里兰卡' }, { code: 'TH', name: '泰国' }, { code: 'VN', name: '越南' },
      { code: 'MY', name: '马来西亚' }, { code: 'ID', name: '印度尼西亚' }, { code: 'PH', name: '菲律宾' },
      { code: 'AU', name: '澳大利亚' }, { code: 'NZ', name: '新西兰' }, { code: 'ZA', name: '南非' },
      { code: 'AE', name: '阿联酋' }, { code: 'SA', name: '沙特阿拉伯' }, { code: 'IL', name: '以色列' },
      { code: 'TR', name: '土耳其' }, { code: 'EG', name: '埃及' }, { code: 'KE', name: '肯尼亚' },
      { code: 'NG', name: '尼日利亚' }, { code: 'MA', name: '摩洛哥' }, { code: 'TN', name: '突尼斯' },
      { code: 'SG', name: '新加坡' }, { code: 'KR', name: '韩国' }, { code: 'CN', name: '中国' },
      { code: 'MN', name: '蒙古' }, { code: 'KZ', name: '哈萨克斯坦' }, { code: 'UZ', name: '乌兹别克斯坦' },
      { code: 'CY', name: '塞浦路斯' }, { code: 'MT', name: '马耳他' }, { code: 'LU', name: '卢森堡' },
      { code: 'SI', name: '斯洛文尼亚' }, { code: 'RS', name: '塞尔维亚' }, { code: 'BA', name: '波黑' },
      { code: 'ME', name: '黑山' }, { code: 'MK', name: '北马其顿' }, { code: 'AL', name: '阿尔巴尼亚' },
      { code: 'MD', name: '摩尔多瓦' }, { code: 'BY', name: '白俄罗斯' }, { code: 'GE', name: '格鲁吉亚' },
      { code: 'AM', name: '亚美尼亚' }, { code: 'AZ', name: '阿塞拜疆' }, { code: 'UA', name: '乌克兰' },
      { code: 'SC', name: '塞舌尔' }, { code: 'GT', name: '危地马拉' }, { code: 'PA', name: '巴拿马' },
      { code: 'CR', name: '哥斯达黎加' }, { code: 'HN', name: '洪都拉斯' }, { code: 'SV', name: '萨尔瓦多' },
      { code: 'NI', name: '尼加拉瓜' }, { code: 'BO', name: '玻利维亚' }, { code: 'PY', name: '巴拉圭' },
      { code: 'UY', name: '乌拉圭' }, { code: 'EC', name: '厄瓜多尔' }, { code: 'VE', name: '委内瑞拉' },
      { code: 'JP', name: '日本' }, { code: 'CN', name: '中国' }, { code: 'TW', name: '台湾' }
    ]);

    // --- CFProxy Methods ---
    async function fetchCfproxyConfig() {
      try {
        const res = await fetch('/api/cfproxy/config?t=' + Date.now());
        const data = await res.json();
        console.log('[CFProxy] fetchCfproxyConfig response:', JSON.stringify(data));
        if (data.status === 'ok') cfproxyConfig.value = data.config;
        else cfproxyConfig.value = data;
        console.log('[CFProxy] cfproxyConfig.value after fetch:', JSON.stringify(cfproxyConfig.value));
      } catch (e) { console.error('fetchCfproxyConfig error', e); }
    }

    async function saveCfproxyConfig() {
      try {
        const res = await fetch('/api/cfproxy/config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            global_enabled: cfproxyConfig.value.global_enabled,
            concurrency: cfproxyConfig.value.concurrency
          })
        });
        const data = await res.json();
        if (data.status === 'ok') toast('✅ CFProxy 配置保存成功！', 'success');
        else toast('保存失败: ' + (data.message || '未知错误'), 'error');
      } catch (e) { toast('保存异常: ' + e.message, 'error'); }
    }

    async function triggerCfproxySync(instanceId) {
      syncingCfproxy.value = true;
      try {
        const res = await fetch(`/api/cfproxy/sync?instance_id=${instanceId || ''}`, { method: 'POST' });
        const data = await res.json();
        if (data.status === 'ok') {
          cfproxySyncMsg.value = '✅ ' + data.message;
          toast(data.message, 'success');
          console.log('[CFPROXY DEBUG] Calling fetchCfproxyConfig');
      await fetchCfproxyConfig();
      console.log('[DEBUG] after fetchCfproxyConfig');
        } else {
          cfproxySyncMsg.value = '❌ ' + data.message;
          toast('同步失败: ' + data.message, 'error');
        }
      } catch (e) {
        cfproxySyncMsg.value = '❌ 请求异常: ' + e.message;
        toast('同步失败: ' + e.message, 'error');
      } finally {
        syncingCfproxy.value = false;
      }
    }

    async function fetchCfproxyCountries() {
      loadingCfproxyCountries.value = true;
      try {
        const res = await fetch('/api/cfproxy/countries?t=' + Date.now());
        const data = await res.json();
        if (data.status === 'ok') cfproxyCountries.value = data.countries || [];
      } catch (e) { console.error('fetchCfproxyCountries error', e); }
      finally { loadingCfproxyCountries.value = false; }
    }

    function openAddCfproxyInstance() {
      editingCfproxyInst.value = null;
      cfproxyForm.value = {
        name: '',
        channel_type: 'cfbox',
        url: '',
        uuid: '',
        custom_path: '',
        admin_password: '',
        push_mode: 'rules',
        max_nodes: 499,
        default_per_country: 0,
        country_rules: {},
        selected_countries: []
      };
      showCfproxyAddModal.value = true;
    }

    function editCfproxyInstance(inst) {
      editingCfproxyInst.value = inst;
      cfproxyForm.value = {
        name: inst.name || '',
        channel_type: inst.channel_type || 'cfbox',
        url: inst.url || '',
        uuid: inst.uuid || '',
        custom_path: inst.custom_path || '',
        admin_password: inst.admin_password || '',
        push_mode: inst.push_mode || 'rules',
        max_nodes: inst.max_nodes || 499,
        default_per_country: inst.default_per_country || 0,
        country_rules: inst.country_rules || {},
        selected_countries: inst.selected_countries || []
      };
      // Convert country_rules dict to rule list for editing
      cfproxyRuleList.value = Object.entries(cfproxyForm.value.country_rules).map(([cc, n]) => ({ cc, n }));
      showCfproxyAddModal.value = true;
    }

    async function deleteCfproxyInstance(instId) {
      if (!confirm('确定删除该 CFProxy 实例？')) return;
      try {
        const res = await fetch('/api/cfproxy/instance/delete', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: instId })
        });
        const data = await res.json();
        if (data.status === 'ok') {
          toast('✅ 实例已删除', 'success');
          console.log('[CFPROXY DEBUG] Calling fetchCfproxyConfig');
      await fetchCfproxyConfig();
        } else {
          toast('删除失败: ' + (data.message || '未知错误'), 'error');
        }
      } catch (e) { toast('删除异常: ' + e.message, 'error'); }
    }

    async function toggleCfproxyInstance(instId) {
      try {
        await fetch('/api/cfproxy/instance/toggle', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: instId })
        });
        console.log('[CFPROXY DEBUG] Calling fetchCfproxyConfig');
      await fetchCfproxyConfig();
      } catch (e) { toast('操作失败: ' + e.message, 'error'); }
    }

    function toggleCfproxyCountrySelection(code) {
      const sel = cfproxyForm.value.selected_countries;
      const idx = sel.indexOf(code);
      if (idx >= 0) sel.splice(idx, 1);
      else sel.push(code);
    }

    const cfproxyRuleList = ref([]);

    function addCfproxyRule() {
      cfproxyRuleList.value.push({ cc: 'US', n: cfproxyForm.value.default_per_country || 10 });
    }

    function removeCfproxyRule(cc) {
      cfproxyRuleList.value = cfproxyRuleList.value.filter(r => r.cc !== cc);
    }

    async function saveCfproxyInstance() {
      const form = cfproxyForm.value;
      console.log('[CFProxy] saveCfproxyInstance called');
      console.log('[CFProxy] form before:', JSON.stringify(form, null, 2));
      if (!form.url) { toast('请填写服务地址！', 'warning'); return; }
      if (form.push_mode === 'rules') {
        // Convert rule list to country_rules dict
        form.country_rules = {};
        for (const r of cfproxyRuleList.value) {
          form.country_rules[r.cc] = r.n;
        }
      }
      console.log('[CFProxy] form after rule conversion:', JSON.stringify(form, null, 2));
      const payload = { ...form };
      if (editingCfproxyInst.value && editingCfproxyInst.value.id) {
        payload.id = editingCfproxyInst.value.id;
      }
      console.log('[CFProxy] payload to send:', JSON.stringify(payload, null, 2));
      try {
        const res = await fetch('/api/cfproxy/instance/save', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        });
        const data = await res.json();
        console.log('[CFProxy] save response:', JSON.stringify(data, null, 2));
        if (data.status === 'ok') {
          toast('✅ 实例保存成功！', 'success');
          showCfproxyAddModal.value = false;
          console.log('[CFPROXY DEBUG] Calling fetchCfproxyConfig');
      await fetchCfproxyConfig();
        } else {
          toast('保存失败: ' + (data.message || '未知错误'), 'error');
        }
      } catch (e) { toast('保存异常: ' + e.message, 'error'); }
    }

    async function triggerCfproxySyncAll() {
      syncingCfproxy.value = true;
      cfproxySyncMsg.value = '正在向所有 CFProxy 实例推送优选节点...';
      try {
        const res = await fetch('/api/cfproxy/sync', { method: 'POST' });
        const data = await res.json();
        if (data.status === 'ok') {
          cfproxySyncMsg.value = '✅ ' + data.message;
          toast(data.message, 'success');
          console.log('[CFPROXY DEBUG] Calling fetchCfproxyConfig');
      await fetchCfproxyConfig();
        } else {
          cfproxySyncMsg.value = '❌ ' + data.message;
          toast('同步失败: ' + data.message, 'error');
        }
      } catch (e) {
        cfproxySyncMsg.value = '❌ 请求异常: ' + e.message;
        toast('同步失败: ' + e.message, 'error');
      } finally {
        syncingCfproxy.value = false;
      }
    }

    // --- Custom Sub Methods ---
    async function fetchCustomZones() {
      try {
        const res = await fetch('/api/custom_sub/zones?t=' + Date.now());
        const data = await res.json();
        customZones.value = data.zones || [];
        if (!selectedZone.value && customZones.value.length) {
          selectedZone.value = customZones.value[0];
          await loadZoneCidrs(selectedZone.value);
        }
      } catch (e) { console.error('fetchCustomZones error', e); }
    }

    async function loadZoneCidrs(zone) {
      selectedZone.value = zone;
      scanForm.value.country = zone;
      try {
        const res = await fetch(`/api/custom_sub/zone/${zone}?t=${Date.now()}`);
        const data = await res.json();
        zoneCidrs.value = data.cidrs || [];
        scanForm.value.cidrsText = zoneCidrs.value.join('\n');
      } catch (e) { console.error('loadZoneCidrs error', e); }
    }

    async function fetchCustomJobs() {
      try {
        const res = await fetch('/api/custom_sub/jobs?t=' + Date.now());
        customJobs.value = await res.json();
      } catch (e) { console.error('fetchCustomJobs error', e); }
    }

    async function triggerCustomScan() {
      const cidrs = scanForm.value.cidrsText.split('\n').map(s => s.trim()).filter(Boolean);
      const ports = scanForm.value.ports.split(',').map(s => parseInt(s.trim())).filter(p => !isNaN(p));
      if (!cidrs.length) {
        toast('请先选择或输入至少一个 CIDR 网段！', 'warning');
        return;
      }
      scanningCustom.value = true;
      try {
        const res = await fetch('/api/custom_sub/scan', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            country: scanForm.value.country,
            country_name: scanForm.value.country_name,
            cidrs: cidrs,
            ports: ports
          })
        });
        const data = await res.json();
        if (data.status === 'busy') {
          toast('扫描正在进行中，请耐心等待', 'info');
        } else {
          toast('扫描已启动！正在探测可用 IP...', 'success');
        }
        pollScanProgress();
      } catch (e) {
        toast('启动扫描异常: ' + e.message, 'error');
        scanningCustom.value = false;
      }
    }

    let scanPollTimer = null;
    function pollScanProgress() {
      if (scanPollTimer) clearInterval(scanPollTimer);
      scanPollTimer = setInterval(async () => {
        try {
          const res = await fetch('/api/custom_sub/progress?t=' + Date.now());
          const data = await res.json();
          scanProgress.value = data;
          if (!data.is_running) {
            clearInterval(scanPollTimer);
            scanningCustom.value = false;
            toast(`扫描完成！筛选出 ${data.results?.length || 0} 个可用 IP`, 'success');
          }
        } catch (e) {
          clearInterval(scanPollTimer);
          scanningCustom.value = false;
        }
      }, 3000);
    }

    async function executeCustomJob(job_id) {
      try {
        const res = await fetch(`/api/custom_sub/jobs/${job_id}/execute`, { method: 'POST' });
        if (res.ok) toast(`任务 ${job_id} 已在后台开始执行`, 'info');
      } catch (e) { toast('执行异常: ' + e.message, 'error'); }
    }

    async function deleteCustomJob(job_id) {
      if (!confirm(`确定要删除定制任务 ${job_id} 吗？`)) return;
      try {
        const res = await fetch(`/api/custom_sub/jobs/${job_id}`, { method: 'DELETE' });
        if (res.ok) {
          toast('任务已删除', 'success');
          await fetchCustomJobs();
        }
      } catch (e) { toast('删除失败: ' + e.message, 'error'); }
    }

    
    // =========================================================================
    // 住宅 IP 管理与持久化中间件 (Residential IP Pool Middleware)
    // =========================================================================
    const resStats = ref({
      total_nodes: 0,
      alive_nodes: 0,
      dead_nodes: 0,
      archived_nodes: 0,
      countries_count: 0,
      avg_ping_ms: 0,
      last_collected_time: 0,
      last_probed_time: 0,
      last_archived_probed_time: 0,
      is_collecting: false,
      is_probing: false,
      is_probing_archived: false,
      probe_progress: { current: 0, total: 0, percentage: 0, current_node: '' }
    });
    const resCountries = ref([]);
    const resSelectedCountry = ref('ALL');
    const resNodesData = ref({ total: 0, count: 0, nodes: [] });
    const resLoadingNodes = ref(false);
    const resSearch = ref('');
    const resFilterAlive = ref(true);
    const resSortBy = ref('ping');
    const resStatusFilter = ref('active');
    const resPage = ref(1);
    const resLimit = ref(30);
    const resProbingSingle = ref({});

    const totalResPages = computed(() => {
      const t = resNodesData.value.total || 0;
      return Math.ceil(t / resLimit.value) || 1;
    });

    const setResLimit = (val) => {
      resLimit.value = Number(val);
      resPage.value = 1;
      fetchResidentialNodes();
    };

    const prevResPage = () => {
      if (resPage.value > 1) {
        resPage.value--;
        fetchResidentialNodes();
      }
    };

    const nextResPage = () => {
      if (resPage.value < totalResPages.value) {
        resPage.value++;
        fetchResidentialNodes();
      }
    };

    const goToResPage = (p) => {
      if (p >= 1 && p <= totalResPages.value) {
        resPage.value = p;
        fetchResidentialNodes();
      }
    };

    // 弹窗与设置
    const showOvpnModal = ref(false);
    const ovpnModalData = ref({ node_id: '', config: '', loading: false });
    const showResConfigModal = ref(false);
    const resConfigForm = ref({
      sources_text: '',
      probe_concurrency: 100,
      probe_timeout_seconds: 3.0,
      max_fail_count: 3,
      auto_poll_interval_minutes: 20,
      auto_poll_enabled: true,
      archived_probe_enabled: true,
      archived_probe_interval_days: 7
    });
    const savingResConfig = ref(false);

    const fetchResidentialStats = async () => {
      try {
        const resp = await fetch('/api/residential/stats');
        const d = await resp.json();
        if (d.code === 0 && d.data) {
          resStats.value = d.data;
        }
      } catch (e) {
        console.error('fetchResidentialStats error:', e);
      }
    };

    const fetchResidentialCountries = async () => {
      try {
        const resp = await fetch('/api/residential/countries');
        const d = await resp.json();
        if (d.code === 0 && d.data) {
          resCountries.value = d.data;
        }
      } catch (e) {
        console.error('fetchResidentialCountries error:', e);
      }
    };

    const fetchResidentialNodes = async () => {
      resLoadingNodes.value = true;
      try {
        const params = new URLSearchParams({
          alive_only: resFilterAlive.value ? 'true' : 'false',
          sort_by: resSortBy.value,
          status: resStatusFilter.value,
          limit: String(resLimit.value),
          offset: String((resPage.value - 1) * resLimit.value)
        });
        if (resSelectedCountry.value && resSelectedCountry.value !== 'ALL') {
          params.append('country', resSelectedCountry.value);
        }
        if (resSearch.value.trim()) {
          params.append('search', resSearch.value.trim());
        }
        const resp = await fetch('/api/residential/nodes?' + params.toString());
        const d = await resp.json();
        if (d.code === 0 && d.data) {
          resNodesData.value = d.data;
        }
      } catch (e) {
        console.error('fetchResidentialNodes error:', e);
      } finally {
        resLoadingNodes.value = false;
        nextTick(() => { if (window.lucide) lucide.createIcons(); });
      }
    };

    const selectResidentialCountry = (cc) => {
      resSelectedCountry.value = cc;
      resPage.value = 1;
      fetchResidentialNodes();
    };

    const triggerResidentialCollect = async () => {
      showToast('正在从公开源与镜像站拉取住宅节点...');
      resStats.value.is_collecting = true;
      try {
        const resp = await fetch('/api/residential/collect', { method: 'POST' });
        const d = await resp.json();
        showToast(d.message || '拉取完成');
        await fetchResidentialStats();
        await fetchResidentialCountries();
        await fetchResidentialNodes();
      } catch (e) {
        showToast('拉取失败: ' + e.message);
      } finally {
        resStats.value.is_collecting = false;
      }
    };

    const triggerResidentialProbe = async () => {
      showToast('异步高并发探活引擎已在后台启动...');
      resStats.value.is_probing = true;
      try {
        const resp = await fetch('/api/residential/probe', { method: 'POST' });
        const d = await resp.json();
        showToast(d.message || '探活已启动');
      } catch (e) {
        showToast('探活启动失败: ' + e.message);
      }
    };

    const triggerResidentialPurge = async () => {
      if (!confirm('确认清理所有连续失败达到淘汰阈值的死节点吗？（淘汰节点将转入冷库归档，不会从磁盘删除，每周自动探活复活）')) return;
      try {
        const resp = await fetch('/api/residential/purge', { method: 'POST' });
        const d = await resp.json();
        showToast(d.message || '清理完成');
        await fetchResidentialStats();
        await fetchResidentialCountries();
        await fetchResidentialNodes();
      } catch (e) {
        showToast('清理失败: ' + e.message);
      }
    };

    const triggerResidentialProbeArchived = async () => {
      showToast('正在启动归档池（冷休眠节点）后台低并发复活探活...');
      resStats.value.is_probing_archived = true;
      try {
        const resp = await fetch('/api/residential/probe_archived', { method: 'POST' });
        const d = await resp.json();
        showToast(d.message || '归档池唤醒探活已启动');
      } catch (e) {
        showToast('唤醒探活启动失败: ' + e.message);
      }
    };

    const triggerSingleProbe = async (node) => {
      resProbingSingle.value[node.node_id] = true;
      try {
        const resp = await fetch('/api/residential/probe_single', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ node_id: node.node_id })
        });
        const d = await resp.json();
        if (d.code === 0 && d.data) {
          node.is_alive = d.data.is_alive;
          node.ping_ms = d.data.ping_ms;
          node.fail_count = d.data.fail_count;
          node.last_probe_time = d.data.last_probe_time;
          showToast(`节点 ${node.node_id} 探活完成: ${node.is_alive ? '可用 (延迟 ' + node.ping_ms + 'ms)' : '离线超时'}`);
        }
      } catch (e) {
        showToast('单点探活失败: ' + e.message);
      } finally {
        resProbingSingle.value[node.node_id] = false;
      }
    };

    const openOvpnModal = async (node) => {
      showOvpnModal.value = true;
      ovpnModalData.value = {
        node_id: node.node_id,
        hostname: node.hostname || '',
        ddns_domain: node.ddns_domain || '',
        use_ddns: true, // 默认开启 DDNS 自愈，家庭宽带换 IP 自动重连
        config: '',
        loading: true
      };
      await reloadOvpnModalConfig();
    };

    const reloadOvpnModalConfig = async () => {
      if (!ovpnModalData.value.node_id) return;
      ovpnModalData.value.loading = true;
      try {
        const useDdnsParam = ovpnModalData.value.use_ddns ? '?use_ddns=1' : '?use_ddns=0';
        const resp = await fetch(`/api/residential/node/${encodeURIComponent(ovpnModalData.value.node_id)}/ovpn${useDdnsParam}`);
        const d = await resp.json();
        if (d.code === 0) {
          ovpnModalData.value.config = d.config;
          if (d.hostname) ovpnModalData.value.hostname = d.hostname;
          if (d.ddns_domain) ovpnModalData.value.ddns_domain = d.ddns_domain;
        } else {
          ovpnModalData.value.config = '# 获取配置失败: ' + (d.detail || d.message);
        }
      } catch (e) {
        ovpnModalData.value.config = '# 请求异常: ' + e.message;
      } finally {
        ovpnModalData.value.loading = false;
        nextTick(() => { if (window.lucide) lucide.createIcons(); });
      }
    };

    const downloadOvpnFile = (node, useDdns = false) => {
      const ddnsQuery = useDdns ? '?use_ddns=1' : '';
      window.open(`/api/residential/node/${encodeURIComponent(node.node_id)}/download${ddnsQuery}`, '_blank');
    };

    const openResConfigModal = async () => {
      showResConfigModal.value = true;
      try {
        const resp = await fetch('/api/residential/config');
        const d = await resp.json();
        if (d.code === 0 && d.data) {
          const cfg = d.data;
          resConfigForm.value = {
            sources_text: (cfg.sources || []).join('\n'),
            probe_concurrency: cfg.probe_concurrency || 100,
            probe_timeout_seconds: cfg.probe_timeout_seconds || 3.0,
            max_fail_count: cfg.max_fail_count || 3,
            auto_poll_interval_minutes: cfg.auto_poll_interval_minutes || 20,
            auto_poll_enabled: cfg.auto_poll_enabled !== false,
            archived_probe_enabled: cfg.archived_probe_enabled !== false,
            archived_probe_interval_days: cfg.archived_probe_interval_days || 7,
            probe_via_proxy: cfg.probe_via_proxy !== false,
            target_countries_text: (cfg.target_countries || ['US', 'GB', 'FR', 'MX', 'DE']).join(', '),
            enforce_target_countries: cfg.enforce_target_countries !== false,
            max_target_hunt_rounds: cfg.max_target_hunt_rounds || 8,
            hunt_interval_seconds: cfg.hunt_interval_seconds || 6.0,
            export_max_ping_ms: cfg.export_max_ping_ms !== undefined ? cfg.export_max_ping_ms : 1000,
            export_min_speed_mbps: cfg.export_min_speed_mbps !== undefined ? cfg.export_min_speed_mbps : 5.0,
            export_max_nodes_per_country: cfg.export_max_nodes_per_country !== undefined ? cfg.export_max_nodes_per_country : 10,
            export_max_total_nodes: cfg.export_max_total_nodes !== undefined ? cfg.export_max_total_nodes : 100,
            export_country_whitelist_text: (cfg.export_country_whitelist || []).join(', ')
          };
        }
      } catch (e) {
        showToast('获取设置失败: ' + e.message);
      }
    };

    const setTargetPreset = (preset) => {
      resConfigForm.value.target_countries_text = preset;
    };

    const addTargetCountry = (code) => {
      const current = (resConfigForm.value.target_countries_text || '')
        .split(/[,，\s]+/)
        .map(s => s.trim().toUpperCase())
        .filter(s => s.length > 0);
      if (!current.includes(code.toUpperCase())) {
        current.push(code.toUpperCase());
        resConfigForm.value.target_countries_text = current.join(', ');
      }
    };

    const isAllTargetSatisfied = computed(() => {
      const ts = resStats.value.target_status;
      if (!ts || Object.keys(ts).length === 0) return true;
      return Object.values(ts).every(item => item.satisfied);
    });

    const saveResConfig = async () => {
      savingResConfig.value = true;
      try {
        const sources = resConfigForm.value.sources_text
          .split('\n')
          .map(s => s.trim())
          .filter(s => s.length > 0);
        
        const whitelist = (resConfigForm.value.export_country_whitelist_text || '')
          .split(/[,，\s]+/)
          .map(s => s.trim().toUpperCase())
          .filter(s => s.length > 0);

        const targetCountries = (resConfigForm.value.target_countries_text || 'US, GB, FR, MX, DE')
          .split(/[,，\s]+/)
          .map(s => s.trim().toUpperCase())
          .filter(s => s.length > 0);

        const payload = {
          sources: sources,
          probe_concurrency: Number(resConfigForm.value.probe_concurrency),
          probe_timeout_seconds: Number(resConfigForm.value.probe_timeout_seconds),
          max_fail_count: Number(resConfigForm.value.max_fail_count),
          auto_poll_interval_minutes: Number(resConfigForm.value.auto_poll_interval_minutes),
          auto_poll_enabled: Boolean(resConfigForm.value.auto_poll_enabled),
          archived_probe_enabled: Boolean(resConfigForm.value.archived_probe_enabled),
          archived_probe_interval_days: Number(resConfigForm.value.archived_probe_interval_days) || 7,
          probe_via_proxy: Boolean(resConfigForm.value.probe_via_proxy),
          target_countries: targetCountries,
          enforce_target_countries: Boolean(resConfigForm.value.enforce_target_countries),
          max_target_hunt_rounds: Number(resConfigForm.value.max_target_hunt_rounds) || 8,
          hunt_interval_seconds: Number(resConfigForm.value.hunt_interval_seconds) || 6.0,
          export_max_ping_ms: Number(resConfigForm.value.export_max_ping_ms),
          export_min_speed_mbps: Number(resConfigForm.value.export_min_speed_mbps),
          export_max_nodes_per_country: Number(resConfigForm.value.export_max_nodes_per_country),
          export_max_total_nodes: Number(resConfigForm.value.export_max_total_nodes),
          export_country_whitelist: whitelist
        };
        const resp = await fetch('/api/residential/config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        });
        const d = await resp.json();
        showToast(d.message || '设置已保存并生效');
        showResConfigModal.value = false;
        fetchResidentialStats();
      } catch (e) {
        showToast('保存设置失败: ' + e.message);
      } finally {
        savingResConfig.value = false;
      }
    };

    const formatResTime = (ts) => {
      if (!ts) return '从未';
      const d = new Date(ts * 1000);
      const now = new Date();
      if (d.toDateString() === now.toDateString()) {
        return d.toLocaleTimeString('zh-CN', { hour12: false });
      }
      const m = String(d.getMonth() + 1).padStart(2, '0');
      const day = String(d.getDate()).padStart(2, '0');
      const h = String(d.getHours()).padStart(2, '0');
      const min = String(d.getMinutes()).padStart(2, '0');
      return `${m}/${day} ${h}:${min}`;
    };

    const showFetchHistoryModal = ref(false);
    const fetchHistoryList = ref([]);
    const loadingFetchHistory = ref(false);

    const openFetchHistoryModal = async () => {
      showFetchHistoryModal.value = true;
      loadingFetchHistory.value = true;
      try {
        const resp = await fetch('/api/residential/history?limit=50');
        const d = await resp.json();
        if (d.code === 0) {
          fetchHistoryList.value = d.data || [];
        }
      } catch (e) {
        showToast('获取拉取历史失败: ' + e.message);
      } finally {
        loadingFetchHistory.value = false;
      }
    };

    const clearFetchHistory = async () => {
      if (!confirm('确认清空所有节点抓取历史记录吗？')) return;
      try {
        const resp = await fetch('/api/residential/history/clear', { method: 'POST' });
        const d = await resp.json();
        if (d.code === 0) {
          fetchHistoryList.value = [];
          showToast('历史记录已清空');
        }
      } catch (e) {
        showToast('清空失败: ' + e.message);
      }
    };

    const formatHistoryTime = (ts) => {
      if (!ts) return '';
      const d = new Date(ts * 1000);
      return d.toLocaleString('zh-CN', { hour12: false });
    };

    onMounted(async () => {
      console.log('[DEBUG] onMounted STARTED');
      try {
        await fetchConfig();
        console.log('[DEBUG] after fetchConfig');
        await fetchSources();
        console.log('[DEBUG] after fetchSources');
        await fetchStatus();
        console.log('[DEBUG] after fetchStatus');
        await fetchStats();
        console.log('[DEBUG] after fetchStats');
        await fetchCleanIps();
        console.log('[DEBUG] after fetchCleanIps');
        await fetchProberStatus();
        await fetchCfboxConfig();
        console.log('[DEBUG] after fetchCfboxConfig');
        console.log('[CFPROXY DEBUG] Calling fetchCfproxyConfig');
        await fetchCfproxyConfig();
        await fetchScheduledTasks();
        startLogStream();
      } catch (err) {
        console.error('[onMounted ERROR]', err);
      }

      // 定时轮询状态
      setInterval(fetchStatus, 3000);
      setInterval(fetchStats, 15000);
      setInterval(fetchProberStatus, 10000);
      setInterval(() => { if (currentTab.value === 'residential') { fetchResidentialStats(); } }, 3000);
      setInterval(() => { if (currentTab.value === 'settings') { fetchScheduledTasks(); } }, 10000);

      // 监听键盘 ESC 键关闭弹窗
      window.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
          showOvpnModal.value = false;
          showResConfigModal.value = false;
          showFetchHistoryModal.value = false;
        }
      });

      // 初始化图标
      nextTick(() => { lucide.createIcons(); });
    });

    watch(currentTab, (newTab) => {
      nextTick(() => {
        lucide.createIcons();
        if (newTab === 'dashboard') renderCharts();
        if (newTab === 'cf') { fetchProberStatus(); fetchProberPool(); }
        if (newTab === 'cfbox') fetchCfboxConfig();
        if (newTab === 'cfproxy') { fetchCfproxyConfig(); fetchCfproxyCountries(); }
        if (newTab === 'custom_sub') { fetchCustomZones(); fetchCustomJobs(); }
        if (newTab === 'residential') { fetchResidentialStats(); fetchResidentialCountries(); fetchResidentialNodes(); }
        if (newTab === 'settings') { fetchScheduledTasks(); }
      });
    });

    return {
      // Scheduled Tasks Manager exports
      scheduledTasks, loadingTasks, taskRunning, fetchScheduledTasks, toggleTask, saveTaskRule, triggerTaskNow,

      // Residential Pool Middleware exports
      resStats, resCountries, resSelectedCountry, resNodesData, resLoadingNodes, resSearch,
      resFilterAlive, resSortBy, resStatusFilter, resPage, resLimit, resProbingSingle, showOvpnModal,
      ovpnModalData, showResConfigModal, resConfigForm, savingResConfig,
      showFetchHistoryModal, fetchHistoryList, loadingFetchHistory, openFetchHistoryModal, clearFetchHistory, formatHistoryTime,
      fetchResidentialStats, fetchResidentialCountries, fetchResidentialNodes, selectResidentialCountry,
      triggerResidentialCollect, triggerResidentialProbe, triggerResidentialPurge, triggerResidentialProbeArchived, triggerSingleProbe,
      openOvpnModal, reloadOvpnModalConfig, downloadOvpnFile, openResConfigModal, saveResConfig, formatResTime,
      setTargetPreset, addTargetCountry, isAllTargetSatisfied,
      totalResPages, setResLimit, prevResPage, nextResPage, goToResPage,

      currentTab, tabs, status, stats, config, sources, cleanIps, testingCf,
      logs, customIpsText, showAddModal, newSource, showEditModal, editSourceForm, toast, nameTags, previewNodeName,
      subUrl, copyText, stageName, getLogColor, clearLogs, insertTag,
      triggerRun, toggleSource, deleteSource, openAddSourceModal, confirmAddSource,
      openEditSourceModal, confirmEditSource,
      testSource, saveNamingRule, saveCleanIpConfig, saveGlobalSettings, testCleanIps,
      // Nodes modal
      showNodesModal, nodesModalFilter, nodesList, loadingNodes, nodesSearch, nodesProtoFilter,
      nodesPage, nodesPerPage, availableProtos, filteredNodes, totalNodesPages, paginatedNodes,
      openNodesModal, copyAllFilteredNodes, copyNodeUri, getProtoBadgeClass,
      // Batch modal
      showBatchModal, batchUrlsText, batchPrefix, openBatchSourceModal, fillRecommendedSources,
      getBatchUrlCount, confirmBatchAddSources,
      // Batch selection & delete
      selectedSourceIds, isAllSourcesSelected, toggleSelectAllSources, batchDeleteSources,
      // GitHub modal
      showGitHubModal, testingGitHub, syncingGitHub, ghForm, openGitHubModal,
      getJsdelivrUrl, getGithubRawUrl, testGitHubConnection, saveGitHubConfig, syncGitHubNow,
      loadingGhHistory, ghHistory, ghNodeCounts, loadGitHubHistory, clearGitHubHistory,
      // Prober, CFBox & CustomSub exports
      proberStatus, proberPoolType, proberPoolData, proberSelectedCountry, proberIpListText, loadingProberPool,
      cfboxConfig, countryRulesList, syncingCfbox, cfboxSyncMsg, showDeployModal, deploying, deployForm,
      customZones, selectedZone, zoneCidrs, customJobs, scanForm, scanProgress, scanningCustom,
      fetchProberStatus, fetchProberPool, updateProberIpList, triggerProberRaw, triggerProberTested, triggerUpdateMMDB,
      fetchCfboxConfig, addCountryRuleRow, removeCountryRuleRow, saveCfboxConfig, triggerCfboxSync,
      openDeployModal, submitDeployCFBox, fetchCustomZones, loadZoneCidrs, fetchCustomJobs, triggerCustomScan,
      executeCustomJob, deleteCustomJob,
      // CFProxy exports
      cfproxyConfig, syncingCfproxy, cfproxySyncMsg, loadingCfproxyCountries, showCfproxyAddModal, editingCfproxyInst,
      cfproxyForm, cfproxyRuleList, ALL_COUNTRIES,
      fetchCfproxyConfig, saveCfproxyConfig, triggerCfproxySync, triggerCfproxySyncAll, fetchCfproxyCountries,
      openAddCfproxyInstance, editCfproxyInstance, saveCfproxyInstance, deleteCfproxyInstance, toggleCfproxyInstance,
      toggleCfproxyCountrySelection, addCfproxyRule, removeCfproxyRule
    };
  }
}).mount('#app');


