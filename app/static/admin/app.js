/* X 内容运营后台前端逻辑（纯静态，无构建） */
const { ElMessage, ElMessageBox } = ElementPlus;

/* 状态文案与颜色映射 */
const STATUS_TEXT = {
  new: '新采集',
  analyzed: '已分析',
  generated: '已生成',
  ignored: '已忽略',
  pending: '待发布',
  publishing: '发布中',
  success: '已发布',
  failed: '失败',
  canceled: '已取消',
  pending_review: '待审核',
  approved: '已通过',
  rejected: '已驳回',
  published: '已发布',
};

const STATUS_TYPE = {
  new: 'info',
  analyzed: 'primary',
  generated: 'success',
  ignored: 'info',
  pending: 'warning',
  publishing: 'warning',
  success: 'success',
  failed: 'danger',
  canceled: 'info',
  pending_review: 'warning',
  approved: 'success',
  rejected: 'danger',
  published: 'success',
};

const ANGLES = [
  { value: 'general', label: '事实梳理' },
  { value: 'automation', label: '对自动化的影响' },
  { value: 'cost', label: '成本与效率影响' },
  { value: 'limitation', label: '风险与局限' },
  { value: 'comparison', label: '对比与替代' },
  { value: 'client', label: '企业落地影响' },
];

const ANGLE_DESC = {
  general: '按事实本身梳理，适合快速信息帖，不额外站队。',
  automation: '重点讲对脚本、工作流和开发效率的影响，适合工具类素材。',
  cost: '算清时间、人力和成本变化，适合对比和商业化内容。',
  limitation: '提醒风险、边界和不适合的场景，建立可信度。',
  comparison: '和上一代产品或替代方案对比，帮读者做选择。',
  client: '解释对企业落地和采用的影响，适合吸引潜在客户。',
};

const POST_TYPES = [
  { value: 'tools_list', label: '实用工具推荐', desc: '5 个工具清单，读者可以直接拿走，适合引流' },
  { value: 'tool_deep_dive', label: '工具深度拆解', desc: '单个工具或仓库，5-7 段讲清问题、能力和限制' },
  { value: 'tutorial', label: '手把手教程', desc: '分步骤讲清楚怎么做，适合配代码和截图' },
  { value: 'workflow', label: '自动化工作流', desc: '输入 → 处理 → 输出，展示自动化开发能力' },
  { value: 'comparison', label: '工具横向对比', desc: '按维度对比多个工具，最好绑定实测记录' },
  { value: 'build_log', label: '开发过程与结果', desc: '记录今天做了什么、踩了什么坑、结果如何' },
  { value: 'qa', label: '真实问题解答', desc: '从社区真实问题里提炼原因和解决方案' },
  { value: 'opinion_take', label: '观点短评', desc: '单条 2-5 行，一个观察加一句判断，适合练观点和互动' },
];

/* 旧草稿仍在用的历史格式，只用于显示 */
const LEGACY_POST_TYPES = {
  quick: '短评（旧）',
  breakdown: '拆解（旧）',
  github_pick: 'GitHub 工具推荐',
  policy_take: 'AI 政策解读',
  resource_share: 'AI 资源分享',
  opinion: '观点（旧）',
  thread: '线程（旧）',
};

const SOURCE_TYPES = {
  rss: 'RSS 订阅',
  github: 'GitHub 发布',
  github_issues: 'GitHub Issues',
  hackernews: 'Hacker News',
  stackexchange: 'Stack Overflow',
  reddit: 'Reddit',
  v2ex: 'V2EX 免费赠送',
  tg_channel: 'Telegram 频道（网页版）',
};

const SCORE_LABELS = [
  ['relevance_score', '相关性'],
  ['value_score', '实用价值'],
  ['novelty_score', '新颖度'],
  ['source_confidence', '来源可信度'],
  ['expressiveness_score', '表达潜力'],
  ['commercial_relevance', '商业相关'],
  ['total', '总分'],
];

/* 统一请求封装：同源 fetch 自动携带 cookie，错误时抛出后由调用方提示 */
async function api(url, options) {
  const opts = Object.assign({ credentials: 'same-origin', headers: {} }, options || {});
  if (opts.body !== undefined && opts.body !== null && typeof opts.body !== 'string') {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch(url, opts);
  let data = null;
  const text = await res.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch (e) {
      data = text;
    }
  }
  if (!res.ok) {
    let detail = data && data.detail ? data.detail : '请求失败（' + res.status + '）';
    if (Array.isArray(detail)) {
      detail = detail
        .map(function (item) {
          return (item && item.msg) || JSON.stringify(item);
        })
        .join('；');
    } else if (typeof detail === 'object') {
      detail = JSON.stringify(detail);
    }
    const error = new Error(detail);
    error.status = res.status;
    if (res.status === 401) error.unauthorized = true;
    throw error;
  }
  return data;
}

/* 逗号分隔文本转数组 */
function splitList(text) {
  return String(text || '')
    .split(/[,，\n]/)
    .map(function (item) {
      return item.trim();
    })
    .filter(Boolean);
}

/* 采集结果转可读文本 */
function statsText(stats) {
  const s = stats || {};
  const dup = (s.dup_url || 0) + (s.dup_hash || 0) + (s.dup_title || 0);
  return (
    '抓取 ' + (s.fetched || 0) + ' 条，新增 ' + (s.inserted || 0) + ' 条，重复 ' + dup + ' 条，无效 ' + (s.invalid || 0) + ' 条'
  );
}

Vue.createApp({
  data() {
    return {
      booting: true,
      user: '',
      page: 'overview',
      // 按真实工作流排：看数据 → 找素材 → 加工选题 → 写内容 → 审核发布 → 配置。
      // group 相同时不重复画分组标题，见 index.html 的 nav 渲染。
      menu: [
        { group: '总览', key: 'overview', label: '概览', icon: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z' },

        { group: '素材来源', key: 'sources', label: '内容源', icon: 'M4 11a9 9 0 0 1 9 9M4 4a16 16 0 0 1 16 16M5 19h.01' },
        { group: '素材来源', key: 'github', label: 'GitHub 榜', icon: 'M6 3v12M18 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM6 21a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM18 9a9 9 0 0 1-9 9' },
        { group: '素材来源', key: 'hot', label: '热点榜', icon: 'M12 2c1.5 4 5 5.5 5 9a5 5 0 0 1-10 0c0-1.6.7-2.8 1.6-3.9.5 1.2 1.4 1.9 1.9 1.9.6 0 .9-.6.9-1.6C11.4 5.6 10.8 3.6 12 2z' },
        { group: '素材来源', key: 'xthread', label: 'X 帖拆解', icon: 'M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8z' },

        { group: '加工选题', key: 'items', label: '候选池', icon: 'M22 12h-6l-2 3h-4l-2-3H2M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z' },
        { group: '加工选题', key: 'topics', label: '话题聚合', icon: 'M12 2 2 7l10 5 10-5-10-5zM2 17l10 5 10-5M2 12l10 5 10-5' },
        { group: '加工选题', key: 'leads', label: '需求线索', icon: 'M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM12 18a6 6 0 1 0 0-12 6 6 0 0 0 0 12zM12 14a2 2 0 1 0 0-4 2 2 0 0 0 0 4z' },

        { group: '写内容', key: 'pillars', label: '内容栏目', icon: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM16.5 13v7M13 16.5h7' },
        { group: '写内容', key: 'opinions', label: '观点素材', icon: 'M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z' },
        { group: '写内容', key: 'experience', label: '经验库', icon: 'M4 19.5A2.5 2.5 0 0 1 6.5 17H20M4 19.5A2.5 2.5 0 0 1 6.5 22H20V2H6.5A2.5 2.5 0 0 0 4 4.5v15z' },
        { group: '写内容', key: 'styles', label: '文风库', icon: 'M3 21c3-1 6-3 8-5l8-8-3-3-8 8c-2 2-4 5-5 8zM14 6l3 3' },

        { group: '审核发布', key: 'drafts', label: '草稿审核', icon: 'M12 20h9M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z' },
        { group: '审核发布', key: 'tasks', label: '发布日历', icon: 'M8 2v4M16 2v4M3 10h18M5 4h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z' },

        { group: '系统', key: 'settings', label: '设置', icon: 'M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6' },
      ],
      xRedirect: new URLSearchParams(window.location.search).get('x') || '',
      translateDisabled: false,
      translateWarned: false,
      loginForm: { username: '', password: '' },
      loginLoading: false,
      loading: {
        overview: false,
        sources: false,
        github: false,
        topics: false,
        leads: false,
        items: false,
        pillars: false,
        hot: false,
        drafts: false,
        tasks: false,
        experience: false,
        styles: false,
        opinions: false,
        settings: false,
      },
      angles: ANGLES,
      postTypes: POST_TYPES,
      sourceTypes: SOURCE_TYPES,
      overview: null,
      /* 内容源 */
      sources: [],
      sourceDialog: false,
      sourceEditing: false,
      sourceSaving: false,
      sourceFormId: null,
      sourceForm: { name: '', source_type: 'rss', url: '', enabled: true, interval_minutes: 60 },
      sourceConfigText: '{}',
      runningSourceId: null,
      sourceRunResult: null,
      /* GitHub 增长榜 */
      githubData: null,
      githubStatus: null,
      githubWindow: 'trending',
      githubYoungOnly: true,
      githubQuery: '',
      githubLanguage: '',
      githubCollecting: false,
      githubResult: '',
      githubPracticalSeeding: false,
      githubPracticalResult: '',
      /* 话题聚合 */
      topicsData: { items: [], total: 0, draft_topics: 0 },
      topicStatus: 'active',
      topicQuery: '',
      topicDrawer: false,
      topicDetail: null,
      topicLoading: false,
      topicRebuilding: false,
      /* 需求线索 */
      leadsData: { items: [], total: 0, min_signal: 50 },
      leadMinSignal: 50,
      /* 候选池 */
      items: { total: 0, items: [] },
      itemQuery: { status: '', kind: '', q: '', page: 1, page_size: 20 },
      analyzingId: null,
      batchAnalyzing: false,
      batchDone: 0,
      itemDetail: null,
      detailVisible: false,
      detailLoading: false,
      translating: false,
      /* X 帖拆解 */
      xtUrl: '',
      xtLoading: false,
      xtTweet: null,
      xtComments: '',
      xtReplyLoading: false,
      xtReplyNote: '',
      xtAnalyzing: false,
      xtResult: null,
      xtSaving: false,
      xtSavedId: 0,
      xtRecordId: 0,
      xtRecords: [],
      xtRecordsLoading: false,
      xtShowRecords: false,
      xtRecordKeyword: '',
      xtTabbitInput: '',
      xtTabbitLoading: false,
      xtTabbitNote: '',
      xtReference: '',
      /* 内容栏目 */
      pillarKind: 'github',
      pillarGoal: 'reach',
      pillarGithub: [],
      pillarGithubWindow: 'trending',
      pillarGithubQuery: '',
      pillarFeed: [],
      pillarFeedQuery: '',
      pillarRaw: { title: '', url: '', text: '' },
      pillarLoading: false,
      pillarResult: null,
      pillarSaving: false,
      pillarSavedId: 0,
      pillarItemId: null,
      pillarFromRaw: false,
      weekPlan: [],
      weekNote: '',
      weekReadyCount: 0,
      weekPlanning: false,
      weekRunning: false,
      weekDone: 0,
      weekTotal: 0,
      /* 热点榜 */
      hotBoards: [],
      hotPlatform: 'x-cn',
      hotOnlyAi: false,
      hotOnlyRelevant: false,
      hotSort: 'rank',
      hotRadarNote: '',
      hotRefreshing: false,
      hotMeta: '',
      hotStaleNote: '',
      hotWatch: [],
      hotWatchInput: '',
      hotWatchSaving: false,
      hotStatus: [],
      hotStatusKind: 'all',
      tabbitStatus: null,
      sorsaStatus: null,
      sorsaUsage: null,
      checkingSorsaUsage: false,
      testingSorsa: false,
      testFormVisible: false,
      testSaving: false,
      testForm: {
        tool_name: '',
        task: '',
        setup_minutes: 0,
        steps: '',
        output_quality: 0,
        failure_modes: '',
        cost: '',
        verdict: '',
      },
      generateVisible: false,
      generateLoading: false,
      generateItem: null,
      generateRecommendation: null,
      recommendLoading: false,
      generateForm: { angle: 'general', post_type: 'workflow', language: 'en', experience_ids: [], test_record_id: null, style_id: null },
      /* 经验库 */
      experiences: [],
      expLoaded: false,
      expQuery: '',
      expDialog: false,
      expEditing: false,
      expSaving: false,
      expFormId: null,
      expForm: {
        category: '',
        title: '',
        context: '',
        what_i_did: '',
        result: '',
        limitation: '',
        snippet: '',
        enabled: true,
      },
      tagsText: '',
      /* 文风库 */
      styles: [],
      styleQuery: '',
      styleDialog: false,
      styleSaving: false,
      styleAnalyzing: false,
      styleFormId: null,
      styleForm: { name: '', description: '', sample_text: '', source_url: '', enabled: true },
      styleAnalyzeText: '',
      styleAnalyzeUrl: '',
      /* 观点素材 */
      opinionSeed: '',
      opinionLanguage: 'zh',
      opinionStyleId: null,
      opinionCount: 3,
      opinionExpanding: false,
      opinionItemId: null,
      opinionCandidates: [],
      opinionSavingIndex: null,
      opinionSavedIndexes: [],
      complaintLoading: false,
      complaints: [],
      /* 草稿 */
      drafts: [],
      draftStatus: '',
      draftLoading: false,
      draftDrawer: false,
      draftSaving: false,
      draftDetail: null,
      draftForm: { content: '', thread_parts: [], reviewer_note: '' },
      regenLoading: false,
      regenForm: { angle: 'general', post_type: 'workflow', language: 'en', style_id: null },
      scheduleAt: null,
      importXVisible: false,
      importXUrl: '',
      importingX: false,
      /* 发布任务 */
      tasks: [],
      /* 设置 */
      settings: null,
      xStatus: null,
      maxPosts: 5,
      savingMaxPosts: false,
      settingsForm: {
        llm_base_url: '',
        llm_model: '',
        llm_api_key: '',
        x_client_id: '',
        x_client_secret: '',
        x_redirect_uri: '',
        github_token: '',
        translate_provider: 'free',
        tabbit_token: '',
        sorsa_api_key: '',
      },
      savingLlm: false,
      savingX: false,
      savingGithub: false,
      savingTranslate: false,
      savingTabbit: false,
      savingSorsa: false,
      takePlaceholder: '{{TAKE}}',
    };
  },

  computed: {
    currentLabel() {
      const item = this.menu.find((m) => m.key === this.page);
      return item ? item.label : '';
    },
    /* 热点榜：当前平台要显示的条目 */
    currentHotItems() {
      const board = this.hotBoards.find((p) => p.key === this.hotPlatform);
      if (!board) return [];
      return (board.items || []).filter(function (row) {
        return row.status !== 'ignored';
      });
    },
    /* 从历史记录打开时没有互动数据，别显示一排 0 假装抓到了 */
    xtHasMetrics() {
      const m = (this.xtTweet && this.xtTweet.metrics) || {};
      return Boolean(m.likes || m.retweets || m.replies);
    },
    /* 热点榜：当前榜单的势能分布（在冲 / 核爆 / 跟我相关） */
    currentHotRadar() {
      const board = this.hotBoards.find((p) => p.key === this.hotPlatform);
      return (board && board.radar) || null;
    },
    /* 通道自检：异常排前面，正常的不占注意力 */
    hotStatusRows() {
      const kind = this.hotStatusKind;
      return this.hotStatus
        .filter(function (row) {
          return kind === 'all' || row.kind === kind;
        })
        .slice()
        .sort(function (a, b) {
          if (a.ok !== b.ok) return a.ok ? 1 : -1;
          return String(a.label).localeCompare(String(b.label));
        });
    },
    statCards() {
      if (!this.overview) return [];
      const i = this.overview.items || {};
      const d = this.overview.drafts || {};
      const t = this.overview.tasks || {};
      const s = this.overview.sources || {};
      return [
        { label: '今日发布', value: t.today_published || 0, sub: '成功发布数量' },
        { label: '待审核', value: d.pending_review || 0, sub: '草稿待处理' },
        { label: '候选内容', value: i.total || 0, sub: '新采集 ' + (i.new || 0) + ' 条' },
        { label: '已排期', value: t.pending || 0, sub: '待发布任务' },
        { label: '失败任务', value: t.failed || 0, sub: '需要人工处理' },
        { label: '启用来源', value: s.enabled || 0, sub: '共 ' + (s.total || 0) + ' 个来源' },
      ];
    },
    seriesMax() {
      if (!this.overview || !this.overview.series) return 0;
      return this.overview.series.reduce(function (max, item) {
        return Math.max(max, item.count || 0);
      }, 0);
    },
    sourceConfigHint() {
      const hints = {
        rss: '可选：max_age_hours、keywords。羊毛雷达线报 RSS 填 http://icb.qd.je/api.php?action=deals&format=rss',
        hackernews: '必填 mode：top / ask / show / discussion；可选 keywords、limit、min_comments（discussion 默认 40）',
        github: '必填 repos：仓库列表，例如 ["n8n-io/n8n"]',
        github_issues: '必填 queries：GitHub 搜索语句列表，例如 ["repo:n8n-io/n8n is:issue state:open"]；也可只填 repos',
        stackexchange: '必填 tags：标签列表，例如 ["fastapi","python"]；可选 site、limit、min_score',
        reddit: '必填 subreddits：例如 ["SaaS","LocalLLaMA"]；可选 limit；默认抓高赞评论，可用 include_comments、comment_posts、comment_limit 控制',
        v2ex: '可选 node（默认 free）、limit（默认 30）、keywords（命中才入库）。地址留空即可',
        tg_channel: '必填 channel：频道名如 baipiaotg；可选 limit、keywords。地址留空即可',
      };
      return '配置说明：' + (hints[this.sourceForm.source_type] || 'JSON 对象');
    },
    githubWindowLabel() {
      const labels = {
        trending: '近 7 天热门（GitHub Trending）',
        rising: '新项目飙升（120 天内创建）',
        '24h': '24 小时增长',
        '7d': '7 天增长',
        '30d': '30 天增长',
        month: '本月增长',
        new: '本月新建（按 Star）',
        practical: '实用资源（按实用性排序）',
      };
      return labels[this.githubWindow] || this.githubWindow;
    },
    scoreItems() {
      const detail = (this.itemDetail && this.itemDetail.score_detail) || {};
      const list = [];
      SCORE_LABELS.forEach(function (pair) {
        const value = detail[pair[0]];
        if (value !== undefined && value !== null) {
          list.push({ key: pair[0], label: pair[1], value: value });
        }
      });
      return list;
    },
    detailFacts() {
      const detail = (this.itemDetail && this.itemDetail.score_detail) || {};
      return Array.isArray(detail.key_facts) ? detail.key_facts : [];
    },
    detailWhy() {
      const detail = (this.itemDetail && this.itemDetail.score_detail) || {};
      return detail.why_it_matters || '';
    },
    detailProblem() {
      const detail = (this.itemDetail && this.itemDetail.score_detail) || {};
      return detail.problem_solved || '';
    },
    detailAudienceFit() {
      const detail = (this.itemDetail && this.itemDetail.score_detail) || {};
      return detail.audience_fit || '';
    },
    detailReaderValue() {
      const detail = (this.itemDetail && this.itemDetail.score_detail) || {};
      return detail.reader_value || '';
    },
    detailTopics() {
      const detail = (this.itemDetail && this.itemDetail.score_detail) || {};
      return Array.isArray(detail.topics) ? detail.topics : [];
    },
    detailLimitations() {
      const detail = (this.itemDetail && this.itemDetail.score_detail) || {};
      return Array.isArray(detail.source_limitations) ? detail.source_limitations : [];
    },
    detailFormat() {
      const detail = (this.itemDetail && this.itemDetail.score_detail) || {};
      return detail.recommended_format ? this.postTypeLabel(detail.recommended_format) : '';
    },
    enabledStyles() {
      return (this.styles || []).filter(function (s) {
        return s.enabled;
      });
    },
    generateRecords() {      if (!this.itemDetail || !this.generateItem) return [];
      if (this.itemDetail.id !== this.generateItem.id) return [];
      return this.itemDetail.test_records || [];
    },
    draftIsThread() {
      if (!this.draftDetail) return false;
      return (this.draftDetail.thread_parts || []).length > 0;
    },
    generateFormatDesc() {
      return this.postTypeDesc(this.generateForm.post_type);
    },
    generateStyleDesc() {
      const found = this.enabledStyles.find((item) => item.id === this.generateForm.style_id);
      if (!found) return '只影响语气、结构、emoji 习惯，事实仍来自素材；不选则用中性口吻。';
      const desc = String(found.description || '').replace(/\s+/g, ' ').trim();
      return '当前文风：' + (desc ? (desc.length > 90 ? desc.slice(0, 90) + '…' : desc) : found.name);
    },
    draftChars() {
      if (!this.draftDetail) return 0;
      if (this.draftIsThread) {
        return (this.draftForm.thread_parts || []).join('\n\n').length;
      }
      return (this.draftForm.content || '').length;
    },
    isXItem() {
      return !!(this.itemDetail && this.itemDetail.source_meta && this.itemDetail.source_meta.tweet_id);
    },
    xMetrics() {
      return (this.itemDetail && this.itemDetail.source_meta && this.itemDetail.source_meta.metrics) || {};
    },
    /* X 帖拆解：粘贴的评论按非空行计数 */
    xtCommentLines() {
      return (this.xtComments || '')
        .split('\n')
        .filter(function (line) {
          return line.trim().length > 3;
        }).length;
    },
    xtFullText() {
      const r = this.xtResult;
      if (!r) return '';
      const lines = [];
      if (r.title) lines.push(r.title);
      if (r.ask) lines.push('', '他在问什么：' + r.ask);
      if (r.facts && r.facts.length) lines.push('', '已知事实：', ...r.facts.map(function (x) { return '- ' + x; }));
      if (r.consensus && r.consensus.length) lines.push('', '评论区怎么说：', ...r.consensus.map(function (x) { return '- ' + x; }));
      if (r.disagreements && r.disagreements.length) lines.push('', '吵起来的点：', ...r.disagreements.map(function (x) { return '- ' + x; }));
      if (r.traps && r.traps.length) lines.push('', '坑：', ...r.traps.map(function (x) { return '- ' + x; }));
      if (r.verdict) lines.push('', '结论：' + r.verdict);
      if (r.steps && r.steps.length) lines.push('', '怎么做：', ...r.steps.map(function (x, i) { return i + 1 + '. ' + x; }));
      if (r.cost) lines.push('', '成本：' + r.cost);
      if (r.risks && r.risks.length) lines.push('', '还是会失败的地方：', ...r.risks.map(function (x) { return '- ' + x; }));
      if (r.post) lines.push('', '帖子草稿：', r.post);
      return lines.join('\n');
    },
    draftHasPlaceholder() {
      if (!this.draftDetail) return false;
      const placeholder = this.takePlaceholder;
      if (this.draftIsThread) {
        return (this.draftForm.thread_parts || []).some(function (part) {
          return (part || '').indexOf(placeholder) >= 0;
        });
      }
      return (this.draftForm.content || '').indexOf(placeholder) >= 0;
    },
    draftFinalParts() {
      if (!this.draftDetail) return [];
      if (this.draftIsThread) {
        return (this.draftForm.thread_parts || []).map(function (text, index) {
          return { index: index, text: text || '' };
        });
      }
      return [{ index: 0, text: this.draftForm.content || '' }];
    },
    draftFinalText() {
      if (!this.draftDetail) return '';
      if (this.draftIsThread) return (this.draftForm.thread_parts || []).join('\n\n');
      return this.draftForm.content || '';
    },
    draftOverParts() {
      const self = this;
      if (!this.draftIsThread) return this.xLength(this.draftForm.content || '') > 280 ? 1 : 0;
      return (this.draftForm.thread_parts || []).filter(function (part) {
        return self.xLength(part || '') > 280;
      }).length;
    },
    draftIsQuote() {
      const url = (this.draftDetail && this.draftDetail.source_url) || '';
      return /^https?:\/\/(www\.)?(x|twitter)\.com\//i.test(url);
    },
    taskGroups() {
      const list = (this.tasks || [])
        .slice()
        .sort(function (a, b) {
          return new Date(b.scheduled_at || 0).getTime() - new Date(a.scheduled_at || 0).getTime();
        })
        .slice(0, 60);
      const map = new Map();
      list.forEach((task) => {
        const key = this.localDateKey(task.scheduled_at);
        if (!map.has(key)) map.set(key, []);
        map.get(key).push(task);
      });
      const groups = [];
      map.forEach(function (items, date) {
        groups.push({ date: date, label: '', items: items });
      });
      groups.forEach((group) => {
        group.label = this.dayLabel(group.date);
      });
      return groups;
    },
  },

  mounted() {
    this.boot();
    window.addEventListener('resize', this.scheduleTableFit);
  },

  beforeUnmount() {
    window.removeEventListener('resize', this.scheduleTableFit);
    if (this._fitTimer) clearTimeout(this._fitTimer);
  },

  methods: {
    /* 表格自适应：把固定像素列宽按比例换算成百分比，随屏幕缩放 */
    scheduleTableFit() {
      if (this._fitTimer) clearTimeout(this._fitTimer);
      this._fitTimer = setTimeout(() => this.fitTables(), 120);
    },

    fitTables() {
      document.querySelectorAll('.content .el-table').forEach(function (wrap) {
        const tables = wrap.querySelectorAll('table');
        if (!tables.length) return;
        let widths = [];
        tables.forEach(function (table) {
          if (widths.length) return;
          const cols = table.querySelectorAll('colgroup col');
          if (!cols.length) return;
          const values = Array.prototype.map.call(cols, function (col) {
            return parseFloat(col.getAttribute('width') || col.style.width || 0) || 0;
          });
          if (values.some(function (value) { return value > 0; })) widths = values;
        });
        const total = widths.reduce(function (sum, value) { return sum + value; }, 0);
        if (!total || widths.length < 2) return;
        tables.forEach(function (table) {
          const cols = table.querySelectorAll('colgroup col');
          if (cols.length !== widths.length) return;
          cols.forEach(function (col, index) {
            col.removeAttribute('width');
            col.style.width = ((widths[index] / total) * 100).toFixed(4) + '%';
          });
          table.style.width = '100%';
          table.style.tableLayout = 'fixed';
        });
      });
    },

    /* 通用请求，失败时自动提示；返回 null 表示失败 */
    async req(url, options) {
      try {
        const data = await api(url, options);
        this.scheduleTableFit();
        return data;
      } catch (err) {
        if (err.unauthorized) {
          this.onUnauthorized();
        } else {
          ElMessage.error(err.message || '请求失败');
        }
        return null;
      }
    },

    /* 按需批量翻译列表里的英文标题/描述，结果缓存在后端 */
    async ensureTranslations(target, rows, withSummary) {
      if (this.translateDisabled || !Array.isArray(rows) || !rows.length) return;
      const hasCjk = function (text) {
        return /[\u4e00-\u9fff]/.test(text || '');
      };
      const pending = rows.filter(function (row) {
        if (!row || row._zhTried) return false;
        if (target === 'github') {
          return row.description && !hasCjk(row.description) && !row.description_zh;
        }
        if (row.title && !hasCjk(row.title) && !row.title_zh) return true;
        return !!(withSummary && row.summary && !hasCjk(row.summary) && !row.summary_zh);
      });
      if (!pending.length) return;
      pending.forEach(function (row) {
        row._zhTried = true;
      });
      /* 分批请求：单批失败不影响其他批次，译文逐步出现 */
      for (let start = 0; start < pending.length; start += 10) {
        const chunk = pending.slice(start, start + 10);
        const data = await this.req('/api/translate', {
          method: 'POST',
          body: {
            target: target,
            ids: chunk.map(function (row) {
              return target === 'github' ? row.repo_id : row.id;
            }),
            with_summary: !!withSummary,
          },
        });
        if (!data) continue;
        const map = data.map || {};
        chunk.forEach(function (row) {
          const key = String(target === 'github' ? row.repo_id : row.id);
          const item = map[key];
          if (!item) return;
          if (target === 'github') {
            if (item.description_zh) row.description_zh = item.description_zh;
            return;
          }
          if (item.title_zh) row.title_zh = item.title_zh;
          if (item.summary_zh) row.summary_zh = item.summary_zh;
        });
        if (data.error) {
          if (/未配置模型/.test(data.error)) this.translateDisabled = true;
          if (!this.translateWarned) {
            this.translateWarned = true;
            ElMessage.warning('部分译文生成失败：' + data.error);
          }
        }
      }
    },

    onUnauthorized() {
      if (!this.user) return;      this.user = '';
      this.page = 'overview';
      this.detailVisible = false;
      this.draftDrawer = false;
      this.generateVisible = false;
      this.sourceDialog = false;
      this.expDialog = false;
      Object.keys(this.loading).forEach((key) => {
        this.loading[key] = false;
      });
      ElMessage.warning('登录已过期，请重新登录');
    },

    cleanQuery() {
      window.history.replaceState({}, '', window.location.pathname);
    },

    async boot() {
      this.booting = true;
      try {
        const data = await api('/api/me');
        this.user = (data && data.username) || '';
      } catch (err) {
        this.user = '';
      }
      this.booting = false;
      if (this.user) await this.handleAfterLogin();
    },

    async handleAfterLogin() {
      if (this.xRedirect === 'connected') {
        this.xRedirect = '';
        this.cleanQuery();
        ElMessage.success('X 账号连接成功');
        await this.go('settings');
        return;
      }
      if (this.xRedirect === 'error') {
        this.xRedirect = '';
        this.cleanQuery();
        ElMessage.error('X 账号连接失败，请重试');
      }
      await this.loadStyles();
      await this.go('overview');
    },

    async submitLogin() {
      if (!this.loginForm.username || !this.loginForm.password) {
        ElMessage.warning('请输入用户名和密码');
        return;
      }
      this.loginLoading = true;
      try {
        const data = await api('/api/login', { method: 'POST', body: this.loginForm });
        this.user = (data && data.username) || this.loginForm.username;
        this.loginForm.password = '';
        ElMessage.success('登录成功');
        await this.handleAfterLogin();
      } catch (err) {
        ElMessage.error(err.message || '登录失败');
      } finally {
        this.loginLoading = false;
      }
    },

    async logout() {
      await this.req('/api/logout', { method: 'POST' });
      this.user = '';
      this.page = 'overview';
      this.loginForm.password = '';
      this.detailVisible = false;
      this.draftDrawer = false;
      this.generateVisible = false;
      this.sourceDialog = false;
      this.expDialog = false;
    },

    async go(page) {
      this.page = page;
      await this.loadPage(page);
      this.scheduleTableFit();
    },

    loadPage(page) {
      if (page === 'overview') return this.loadOverview();
      if (page === 'sources') return this.loadSources();
      if (page === 'github') return this.loadGithub();
      if (page === 'topics') return this.loadTopics();
      if (page === 'leads') return this.loadLeads();
      if (page === 'items') return this.loadItems();
      if (page === 'pillars') return this.loadPillars();
      if (page === 'hot') return this.loadHot();
      if (page === 'xthread') return this.loadThreadRecords();
      if (page === 'drafts') return this.loadDrafts();
      if (page === 'tasks') return this.loadTasks();
      if (page === 'experience') return this.loadExperience(false);
      if (page === 'styles') return this.loadStyles();
      if (page === 'opinions') return Promise.resolve();
      if (page === 'settings') return this.loadSettings();
    },

    /* 展示与格式化 */
    fmt(value) {
      if (!value) return '-';
      const date = new Date(value);
      if (isNaN(date.getTime())) return String(value);
      return date.toLocaleString('zh-CN');
    },
    shortDate(dateText) {
      return dateText ? dateText.slice(5) : '';
    },
    timeOnly(value) {
      if (!value) return '--:--';
      const date = new Date(value);
      if (isNaN(date.getTime())) return '--:--';
      return date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
    },
    localDateKey(value) {
      if (!value) return '未定';
      const date = new Date(value);
      if (isNaN(date.getTime())) return '未定';
      const month = String(date.getMonth() + 1).padStart(2, '0');
      const day = String(date.getDate()).padStart(2, '0');
      return date.getFullYear() + '-' + month + '-' + day;
    },
    dayLabel(key) {
      if (key === '未定') return key;
      const parts = key.split('-');
      const date = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
      const week = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][date.getDay()];
      return parts[0] + '年' + Number(parts[1]) + '月' + Number(parts[2]) + '日 ' + week;
    },
    preview(text, limit) {
      const content = String(text || '')
        .replace(/\s+/g, ' ')
        .trim();
      return content.length > limit ? content.slice(0, limit) + '…' : content || '（空）';
    },
    statusText(value) {
      return STATUS_TEXT[value] || value || '未知';
    },
    statusType(value) {
      return STATUS_TYPE[value] || 'info';
    },
    angleLabel(value) {
      const found = ANGLES.find(function (item) {
        return item.value === value;
      });
      return found ? found.label : value || '-';
    },
    postTypeLabel(value) {
      const found = POST_TYPES.find(function (item) {
        return item.value === value;
      });
      return found ? found.label : LEGACY_POST_TYPES[value] || value || '-';
    },
    angleDesc(value) {
      return ANGLE_DESC[value] || '';
    },
    postTypeDesc(value) {
      const found = POST_TYPES.find(function (item) {
        return item.value === value;
      });
      return found ? found.desc : '';
    },
    styleDesc(value) {
      const found = this.enabledStyles.find(function (item) {
        return item.id === value;
      });
      if (!found) return '不选则用中性口吻；选中后只影响语气和结构，事实仍来自素材。';
      const desc = String(found.description || '').replace(/\s+/g, ' ').trim();
      return desc ? (desc.length > 90 ? desc.slice(0, 90) + '…' : desc) : found.name;
    },
    sourceTypeLabel(value) {
      return SOURCE_TYPES[value] || value || '-';
    },
    recordLabel(record) {
      return (record.tool_name || '实测记录') + ' · ' + this.preview(record.task, 20);
    },
    barHeight(count) {
      if (!count) return '0%';
      const max = this.seriesMax || 0;
      const percent = max > 0 ? (count / max) * 100 : 0;
      return Math.max(4, percent) + '%';
    },
    canRetry(task) {
      return task.status === 'failed' || task.status === 'canceled';
    },
    async confirm(message, title) {
      try {
        await ElMessageBox.confirm(message, title || '确认操作', {
          confirmButtonText: '确定',
          cancelButtonText: '取消',
          type: 'warning',
        });
        return true;
      } catch (err) {
        return false;
      }
    },

    /* 概览 */
    async loadOverview() {
      this.loading.overview = true;
      const data = await this.req('/api/stats/overview');
      if (data) this.overview = data;
      this.loading.overview = false;
    },

    /* 内容源 */
    async loadSources() {
      this.loading.sources = true;
      const data = await this.req('/api/sources');
      if (data) this.sources = data.items || [];
      this.loading.sources = false;
    },

    openSourceDialog(row) {
      this.sourceEditing = !!row;
      this.sourceFormId = row ? row.id : null;
      this.sourceForm = {
        name: row ? row.name : '',
        source_type: row ? row.source_type : 'rss',
        url: row ? row.url || '' : '',
        enabled: row ? !!row.enabled : true,
        interval_minutes: row ? row.interval_minutes || 60 : 60,
      };
      const config = (row && row.config) || {};
      this.sourceConfigText = JSON.stringify(config, null, 2);
      this.sourceDialog = true;
    },

    async saveSource() {
      const type = this.sourceForm.source_type;
      const name = this.sourceForm.name.trim();
      if (!name) {
        ElMessage.warning('请填写来源名称');
        return;
      }
      if (type === 'rss' && !this.sourceForm.url.trim()) {
        ElMessage.warning('RSS 来源必须填写地址');
        return;
      }
      let config = {};
      const text = (this.sourceConfigText || '').trim();
      if (text) {
        try {
          config = JSON.parse(text);
        } catch (err) {
          ElMessage.warning('配置不是合法的 JSON');
          return;
        }
        if (!config || typeof config !== 'object' || Array.isArray(config)) {
          ElMessage.warning('配置必须是 JSON 对象');
          return;
        }
      }
      const body = {
        name: name,
        source_type: type,
        url: this.sourceForm.url.trim(),
        config: config,
        enabled: !!this.sourceForm.enabled,
        interval_minutes: Number(this.sourceForm.interval_minutes) || 60,
      };
      this.sourceSaving = true;
      const url = this.sourceEditing ? '/api/sources/' + this.sourceFormId : '/api/sources';
      const data = await this.req(url, { method: this.sourceEditing ? 'PUT' : 'POST', body: body });
      this.sourceSaving = false;
      if (!data) return;
      ElMessage.success(this.sourceEditing ? '来源已更新' : '来源已创建');
      this.sourceDialog = false;
      this.loadSources();
    },

    async toggleSource(row) {
      const body = {
        name: row.name,
        source_type: row.source_type,
        url: row.url || '',
        config: row.config || {},
        enabled: !!row.enabled,
        interval_minutes: Number(row.interval_minutes) || 60,
      };
      const data = await this.req('/api/sources/' + row.id, { method: 'PUT', body: body });
      if (!data) {
        row.enabled = !row.enabled;
        return;
      }
      ElMessage.success(row.enabled ? '来源已启用' : '来源已停用');
    },

    async runSource(row) {
      this.runningSourceId = row.id;
      const data = await this.req('/api/sources/' + row.id + '/run', { method: 'POST' });
      this.runningSourceId = null;
      if (!data) return;
      if (data.ok) {
        const text = '采集完成：' + statsText(data.stats);
        this.sourceRunResult = { ok: true, text: text };
        ElMessage.success(text);
      } else {
        const text = data.error || '采集失败';
        this.sourceRunResult = { ok: false, text: '采集失败：' + text };
        ElMessage.error(text);
      }
      this.loadSources();
    },

    async deleteSource(row) {
      const ok = await this.confirm('删除后该来源及其配置会一并移除，确定删除「' + row.name + '」吗？');
      if (!ok) return;
      const data = await this.req('/api/sources/' + row.id, { method: 'DELETE' });
      if (!data) return;
      ElMessage.success('来源已删除');
      this.loadSources();
    },

    /* GitHub 增长榜 */
    async loadGithub() {
      this.loading.github = true;
      const params = new URLSearchParams();
      params.set('window', this.githubWindow);
      params.set('limit', '30');
      if (this.githubWindow === 'trending' && !this.githubYoungOnly) params.set('max_age_days', '0');
      if (this.githubQuery) params.set('q', this.githubQuery);
      if (this.githubLanguage) params.set('language', this.githubLanguage);
      const data = await this.req('/api/github/trends?' + params.toString());
      if (data) {
        this.githubData = data;
        this.ensureTranslations('github', data.items);
      }
      const status = await this.req('/api/github/status');
      if (status) this.githubStatus = status;
      this.loading.github = false;
    },

    async collectGithub() {
      this.githubCollecting = true;
      const data = await this.req('/api/github/collect', { method: 'POST' });
      this.githubCollecting = false;
      if (!data) return;
      let text = '采集完成：查询 ' + data.queries + ' 组，抓取 ' + data.fetched + ' 条，新增仓库 ' + data.new_repos + ' 个，快照 ' + data.snapshots + ' 条。';
      if (data.practical) text += ' 实用资源重评：扫描 ' + data.practical.scanned + ' 个，打标 ' + data.practical.tagged + ' 个。';
      if (data.rate_remaining !== null && data.rate_remaining !== undefined) {
        text += ' Search 剩余额度：' + data.rate_remaining + '。';
      }
      if (data.errors && data.errors.length) {
        text += ' 提示：' + data.errors.join('；');
      }
      this.githubResult = text;
      ElMessage.success('GitHub 采集完成');
      await this.loadGithub();
    },

    async seedPractical() {
      this.githubPracticalSeeding = true;
      const data = await this.req('/api/github/practical/seed', { method: 'POST' });
      this.githubPracticalSeeding = false;
      if (!data) return;
      this.githubPracticalResult = '标杆仓库：请求 ' + data.requested + ' 个，新增 ' + data.added + ' 个，已存在 ' + data.updated + ' 个，打标 ' + data.tagged + ' 个。' + ((data.errors && data.errors.length) ? ' 提示：' + data.errors.join('；') : '');
      ElMessage.success('实用资源标杆已导入');
      await this.loadGithub();
    },

    async enrichPractical() {
      this.githubPracticalSeeding = true;
      const data = await this.req('/api/github/practical/enrich?limit=80', { method: 'POST' });
      this.githubPracticalSeeding = false;
      if (!data) return;
      this.githubPracticalResult = '实用性重评：扫描 ' + data.scanned + ' 个，打标 ' + data.tagged + ' 个，无 README ' + data.no_readme + ' 个。';
      ElMessage.success('实用性标签已更新');
      await this.loadGithub();
    },

    practicalReason(row) {
      const reasons = row.practical_reasons || [];
      return reasons.join(' · ');
    },

    async importRepo(row) {
      const data = await this.req('/api/github/repos/' + row.repo_id + '/import', { method: 'POST' });
      if (!data) return;
      if (data.duplicated) {
        ElMessage.info('该仓库已在候选池中');
      } else {
        ElMessage.success('已导入候选池，可以去生成草稿');
      }
    },

    gainText(row) {
      if (this.githubWindow === 'trending') {
        if (row.gain === null || row.gain === undefined) return '-';
        return '+' + row.gain + ' / 7 天';
      }
      if (this.githubWindow === 'rising') {
        if (row.stars_per_day === null || row.stars_per_day === undefined) return '-';
        return '+' + row.stars_per_day + ' / 天';
      }
      if (row.insufficient_history) return '历史不足';
      if (row.gain === null || row.gain === undefined) return '-';
      const sign = row.gain > 0 ? '+' : '';
      const pct = row.gain_pct === null || row.gain_pct === undefined ? '' : ' · ' + row.gain_pct + '%';
      return sign + row.gain + pct;
    },

    githubGainValue(row) {
      if (this.githubWindow === 'rising') return row.stars_per_day;
      return row.gain;
    },

    gainClass(gain) {
      if (gain === null || gain === undefined) return 'muted';
      if (gain > 0) return 'gh-gain-up';
      if (gain < 0) return 'gh-gain-down';
      return 'muted';
    },

    dateOnly(value) {
      if (!value) return '-';
      const date = new Date(value);
      if (isNaN(date.getTime())) return '-';
      return date.getFullYear() + '-' + String(date.getMonth() + 1).padStart(2, '0') + '-' + String(date.getDate()).padStart(2, '0');
    },

    /* 话题聚合 */
    async loadTopics() {
      this.loading.topics = true;
      const params = new URLSearchParams();
      if (this.topicStatus) params.set('status', this.topicStatus);
      if (this.topicQuery) params.set('q', this.topicQuery);
      const data = await this.req('/api/topics?' + params.toString());
      if (data) {
        this.topicsData = data;
        this.ensureTranslations('topics', data.items);
      }
      this.loading.topics = false;
    },

    topicCategoryLabel(value) {
      const labels = {
        AI_AGENT: 'Agent',
        AI_CODING: 'AI 编程',
        AI_MODEL: '模型',
        OPEN_SOURCE: '开源',
        BUSINESS: '商业',
        TOOL: '工具',
        NEWS: '资讯',
      };
      return labels[value] || value || '-';
    },

    /* 需求线索 */
    async loadLeads() {
      this.loading.leads = true;
      const params = new URLSearchParams();
      params.set('min_signal', this.leadMinSignal);
      params.set('limit', '50');
      const data = await this.req('/api/leads?' + params.toString());
      if (data) {
        this.leadsData = data;
        this.ensureTranslations('items', data.items);
      }
      this.loading.leads = false;
    },

    leadTypeLabel(value) {
      const labels = {
        automation: '自动化',
        scraping: '数据采集',
        api: 'API 集成',
        integration: '系统集成',
        hiring: '找人开发',
        other: '其他',
      };
      return labels[value] || '未分类';
    },

    async openTopic(row) {
      this.topicDrawer = true;
      this.topicLoading = true;
      this.topicDetail = null;
      const data = await this.req('/api/topics/' + row.id);
      this.topicLoading = false;
      if (data && data.id) {
        this.topicDetail = data;
        this.ensureTranslations('topics', [data]);
        this.ensureTranslations('items', data.items);
      }
    },

    async rebuildTopics() {
      const ok = await this.confirm('重建会清空现有聚合结果并重新分组，确定继续吗？');
      if (!ok) return;
      this.topicRebuilding = true;
      const data = await this.req('/api/topics/rebuild', { method: 'POST' });
      this.topicRebuilding = false;
      if (!data) return;
      ElMessage.success('聚合完成：' + data.clustered + ' 条内容，' + data.topics + ' 个话题');
      await this.loadTopics();
    },

    async ignoreTopic(row) {
      const data = await this.req('/api/topics/' + row.id + '/ignore', { method: 'POST' });
      if (!data) return;
      ElMessage.success('话题已忽略');
      if (this.topicDrawer) this.topicDrawer = false;
      this.loadTopics();
    },

    async restoreTopic(row) {
      const data = await this.req('/api/topics/' + row.id + '/restore', { method: 'POST' });
      if (!data) return;
      ElMessage.success('话题已恢复');
      this.loadTopics();
    },

    async topicGenerate(item) {
      this.topicDrawer = false;
      this.page = 'items';
      await this.loadItems();
      this.openGenerate(item);
    },

    /* 候选池 */
    async loadItems() {
      this.loading.items = true;
      const params = new URLSearchParams();
      if (this.itemQuery.status) params.set('status', this.itemQuery.status);
      if (this.itemQuery.kind) params.set('kind', this.itemQuery.kind);
      if (this.itemQuery.q) params.set('q', this.itemQuery.q);
      params.set('page', String(this.itemQuery.page));
      params.set('page_size', String(this.itemQuery.page_size));
      const data = await this.req('/api/items?' + params.toString());
      if (data) {
        this.items = { total: data.total || 0, items: data.items || [] };
        this.ensureTranslations('items', this.items.items);
      }
      this.loading.items = false;
    },

    searchItems() {
      this.itemQuery.page = 1;
      this.loadItems();
    },

    onItemPage(page) {
      this.itemQuery.page = page;
      this.loadItems();
    },

    async openItem(row) {
      this.detailVisible = true;
      this.detailLoading = true;
      this.itemDetail = null;
      this.testFormVisible = false;
      this.resetTestForm();
      const data = await this.req('/api/items/' + row.id);
      this.detailLoading = false;
      if (!data || !data.id) {
        this.detailVisible = false;
        return;
      }
      this.itemDetail = data;
      this.ensureTranslations('items', [data], true);
    },

    /* 详情页手动翻译：强制重译标题与摘要，默认走免费通道，不消耗模型额度 */
    async translateDetail() {
      if (!this.itemDetail || this.translating) return;
      const item = this.itemDetail;
      this.translating = true;
      const data = await this.req('/api/translate', {
        method: 'POST',
        body: {
          target: 'items',
          ids: [item.id],
          with_summary: true,
          force: true,
          provider: 'free',
        },
      });
      this.translating = false;
      if (!data) return;
      const hit = (data.map || {})[String(item.id)] || {};
      if (hit.title_zh) this.itemDetail.title_zh = hit.title_zh;
      if (hit.summary_zh) this.itemDetail.summary_zh = hit.summary_zh;
      if (data.error) {
        ElMessage.error('翻译失败：' + data.error);
        return;
      }
      if (!data.translated) {
        ElMessage.info('没有需要翻译的英文内容');
        return;
      }
      ElMessage.success('已翻译 ' + data.translated + ' 段');
    },

    /* X 帖拆解：读正文 → 收评论 → 生成方案 */
    async loadThread() {
      const url = (this.xtUrl || '').trim();
      if (!url) {
        ElMessage.warning('先贴一条 X 链接');
        return;
      }
      this.xtLoading = true;
      const data = await this.req('/api/x-thread/fetch', { method: 'POST', body: { url } });
      this.xtLoading = false;
      if (!data || !data.tweet) return;
      this.xtTweet = data.tweet;
      this.xtResult = null;
      this.xtSavedId = 0;
      this.xtRecordId = 0;
      this.xtReplyNote = '';
    },

    async tryFetchReplies() {
      if (!this.xtTweet) return;
      const url = this.xtTweet.url || this.xtUrl;
      this.xtReplyLoading = true;
      this.xtReplyNote = '正在抓评论（走 Sorsa 接口）…';

      // 服务端只有 Sorsa 一条通道，失败就退到官方 replies 接口
      try {
        // 失败时不弹错误提示，静默走下面的兜底
        const scraped = await api('/api/x-thread/scrape', {
          method: 'POST',
          body: { url },
        });
        if (scraped && scraped.count) {
          this.xtComments = (scraped.comments || []).join('\n');
          this.xtReplyNote = '从 Sorsa 接口抓到 ' + scraped.count + ' 条评论';
          this.xtReplyLoading = false;
          ElMessage.success('抓到 ' + scraped.count + ' 条（Sorsa 接口）');
          return;
        }
      } catch (e) {
        // 走下面的兜底
      }

      const data = await this.req('/api/x-thread/replies', {
        method: 'POST',
        body: { url },
      });
      this.xtReplyLoading = false;
      if (!data) return;
      if (data.count) {
        this.xtComments = (data.comments || []).join('\n');
        this.xtReplyNote = '自动抓到 ' + data.count + ' 条评论';
        ElMessage.success('抓到 ' + data.count + ' 条');
      } else {
        this.xtReplyNote = data.error || '没抓到评论，手动粘一下';
      }
    },

    /* 从 Tabbit 面板读模型总结：本机抓不到 X 评论，用它兜底 */
    async loadTabbitRoom() {
      const input = (this.xtTabbitInput || '').trim();
      if (!input) {
        ElMessage.warning('先贴 Tabbit 面板链接');
        return;
      }
      this.xtTabbitLoading = true;
      const data = await this.req('/api/tabbit/room', { method: 'POST', body: { input } });
      this.xtTabbitLoading = false;
      if (!data) return;
      this.xtReference = data.digest || data.summary || '';
      this.xtTabbitNote =
        '读到 ' + (data.message_count || 0) + ' 条对话，取 ' + this.xtReference.length + ' 字当评论证据';
      ElMessage.success('读到了');
    },

    async analyzeThread() {
      if (!this.xtTweet) {
        ElMessage.warning('先读原帖');
        return;
      }
      this.xtAnalyzing = true;
      const data = await this.req('/api/x-thread/analyze', {
        method: 'POST',
        body: {
          url: this.xtTweet.url || this.xtUrl,
          text: this.xtTweet.text,
          screen_name: this.xtTweet.screen_name,
          name: this.xtTweet.name,
          comments: this.xtComments,
          reference: this.xtReference,
        },
      });
      this.xtAnalyzing = false;
      if (!data || !data.result) return;
      this.xtResult = data.result;
      this.xtRecordId = data.record_id || 0;
      this.xtSavedId = data.draft ? data.draft.id : 0;
      if (this.xtSavedId) {
        ElMessage.success('方案出来了，已自动存入草稿 #' + this.xtSavedId + ' 待审核');
      } else {
        ElMessage.warning('方案出来了，但这次没有可发的帖子，没进草稿');
      }
      this.loadThreadRecords();
    },

    /* 把这次拆解存进草稿箱：原帖进内容库，方案进草稿的审核备注 */
    async saveThreadDraft() {
      if (!this.xtResult) {
        ElMessage.warning('先生成方案');
        return;
      }
      this.xtSaving = true;
      const data = await this.req('/api/x-thread/save-draft', {
        method: 'POST',
        body: {
          url: this.xtTweet ? this.xtTweet.url || this.xtUrl : this.xtUrl,
          text: this.xtTweet ? this.xtTweet.text : '',
          screen_name: this.xtTweet ? this.xtTweet.screen_name : '',
          name: this.xtTweet ? this.xtTweet.name : '',
          comments: this.xtComments,
          result: this.xtResult,
          record_id: this.xtRecordId,
        },
      });
      this.xtSaving = false;
      if (!data || !data.draft) return;
      this.xtSavedId = data.draft.id;
      ElMessage.success(data.duplicated ? '这条草稿之前存过了（ID ' + data.draft.id + '）' : '已存入草稿（ID ' + data.draft.id + '）');
      if (this.drafts && this.drafts.length) this.loadDrafts();
    },

    /* 存完草稿直接跳去审核 */
    async gotoDraft() {
      const id = this.xtSavedId;
      await this.go('drafts');
      if (id) this.openDraft({ id: id });
    },

    /* ================= 拆解记录：历史存档，可再打开 ================= */
    async loadThreadRecords() {
      this.xtRecordsLoading = true;
      const q = this.xtRecordKeyword ? '&keyword=' + encodeURIComponent(this.xtRecordKeyword) : '';
      const data = await this.req('/api/x-thread/records?limit=60' + q);
      this.xtRecordsLoading = false;
      if (!data) return;
      this.xtRecords = data.records || [];
      if (this.xtRecords.length) this.xtShowRecords = true;
    },

    async openThreadRecord(row) {
      const data = await this.req('/api/x-thread/records/' + row.id);
      if (!data) return;
      this.xtRecordId = data.id;
      this.xtUrl = data.url || '';
      this.xtTweet = {
        id: data.tweet_id || '',
        url: data.url || '',
        text: data.text || '',
        screen_name: data.screen_name || '',
        name: data.name || '',
        followers: 0,
        created_at: '',
        metrics: {},
      };
      this.xtComments = data.comments_raw || (data.comments || []).join('\n');
      this.xtReference = data.reference || '';
      this.xtResult = data.result || null;
      this.xtSavedId = data.draft_exists ? data.draft_id : 0;
      this.xtReplyNote = '';
      this.xtTabbitNote = '';
      ElMessage.success('已打开 ' + this.fmt(data.created_at) + ' 的拆解记录');
    },

    async deleteThreadRecord(row) {
      const ok = await this.confirm('删除这条拆解记录？草稿不会跟着删。', '删除记录');
      if (!ok) return;
      const data = await this.req('/api/x-thread/records/' + row.id, { method: 'DELETE' });
      if (!data) return;
      if (this.xtRecordId === row.id) this.xtRecordId = 0;
      this.loadThreadRecords();
      ElMessage.success('已删除');
    },

    /* 从记录再补一份草稿：草稿被删或当初没生成时用 */
    async recordToDraft(row) {
      const data = await this.req('/api/x-thread/records/' + row.id + '/draft', { method: 'POST' });
      if (!data || !data.draft) return;
      if (this.xtRecordId === row.id) this.xtSavedId = data.draft.id;
      ElMessage.success(data.duplicated ? '草稿已存在（#' + data.draft.id + '）' : '已存入草稿 #' + data.draft.id);
      this.loadThreadRecords();
      if (this.drafts && this.drafts.length) this.loadDrafts();
    },

    /* ================= 内容栏目：GitHub 工具 / AI 政策 / AI 资源 ================= */
    /* 热点榜：中文平台热榜 + X 趋势 + 关键词监控 + 通道自检 */
    hotQuery() {
      return (
        '/api/hot/boards?only_ai=' + (this.hotOnlyAi ? '1' : '0') +
        '&sort=' + this.hotSort +
        '&only_relevant=' + (this.hotOnlyRelevant ? '1' : '0')
      );
    },

    async loadHot() {
      this.loading.hot = true;
      const data = await this.req(this.hotQuery());
      this.loading.hot = false;
      if (!data) return;
      this.hotBoards = data.platforms || [];
      if (!this.hotBoards.some((p) => p.key === this.hotPlatform && p.items.length)) {
        const first = this.hotBoards.find((p) => p.items.length);
        if (first) this.hotPlatform = first.key;
      }
      this.hotMeta =
        data.total + ' 条在榜 · AI/科技 ' + data.ai_total + ' 条 · ' + this.hotAgeText(data.age_minutes);
      this.hotStaleNote = data.stale
        ? '榜单已经 ' + (data.age_minutes === null ? '很久没更新' : data.age_minutes + ' 分钟没更新') + '，点「抓一次」刷新'
        : '';
      // 空库时自动抓一次，省得进来先看一片空白
      if (data.empty && !this.hotRefreshing) {
        this.refreshHot();
        return;
      }
      this.loadHotWatch();
      this.loadHotStatus();
    },

    /* 势能徽章：把「每小时涨几名」翻译成一句人话 */
    hotMomentumText(row) {
      const m = row.momentum;
      if (!m) return '';
      const climb = m.climb_per_hour;
      if (climb === null || climb === undefined) return m.tier_label;
      if (climb >= 0.05) return m.tier_label + ' +' + climb.toFixed(1) + '/时';
      if (climb <= -0.05) return m.tier_label + ' ' + climb.toFixed(1) + '/时';
      return m.tier_label;
    },

    hotMomentumTip(row) {
      const m = row.momentum || {};
      const lines = [];
      lines.push('势能分 ' + (m.score || 0) + ' / 100');
      if (m.climb_per_hour !== null && m.climb_per_hour !== undefined) {
        lines.push('名次速度：' + m.climb_per_hour + ' 名/小时（基于 ' + (m.hours || 0) + ' 小时快照）');
      } else {
        lines.push('快照还不够，先用「当前名次 vs 最好名次」估的');
      }
      if (m.heat_per_hour) lines.push('热度增速：约 ' + m.heat_per_hour + ' /小时');
      if (row.cross > 1) lines.push('同时上了 ' + row.cross + ' 个榜');
      return lines.join('\n');
    },

    hotRelevanceTip(row) {
      const terms = row.matched_terms || [];
      if (!terms.length) return '标题里没有命中你的领域指纹';
      return '命中：' + terms.join('、');
    },

    hotAgeText(minutes) {
      if (minutes === null || minutes === undefined) return '还没抓过';
      if (minutes < 1) return '刚刚更新';
      if (minutes < 60) return minutes + ' 分钟前更新';
      return Math.floor(minutes / 60) + ' 小时前更新';
    },

    async refreshHot() {
      this.hotRefreshing = true;
      const data = await this.req('/api/hot/refresh', { method: 'POST', body: {} });
      this.hotRefreshing = false;
      if (!data) return;
      const failed = data.failed || [];
      if (failed.length) {
        ElMessage.warning('抓到 ' + data.ok.length + ' 个榜，' + failed.length + ' 个失败：' + failed[0].label);
      } else {
        ElMessage.success('抓到 ' + data.ok.length + ' 个榜，新增 ' + data.inserted + ' 条');
      }
      this.loading.hot = true;
      const boards = await this.req(this.hotQuery());
      this.loading.hot = false;
      if (boards) {
        this.hotBoards = boards.platforms || [];
        this.hotMeta =
          boards.total + ' 条在榜 · AI/科技 ' + boards.ai_total + ' 条 · ' + this.hotAgeText(boards.age_minutes);
        this.hotStaleNote = '';
      }
      this.loadHotWatch();
      this.loadHotStatus();
    },

    async loadHotWatch() {
      const data = await this.req('/api/hot/watch');
      if (!data) return;
      this.hotWatch = data.keywords || [];
    },

    async loadHotStatus() {
      const data = await this.req('/api/hot/status');
      if (!data) return;
      this.hotStatus = data.channels || [];
    },

    async addHotWatch() {
      const keyword = (this.hotWatchInput || '').trim();
      if (!keyword) {
        ElMessage.warning('先输入一个关键词');
        return;
      }
      this.hotWatchSaving = true;
      const data = await this.req('/api/hot/watch', { method: 'POST', body: { keyword: keyword } });
      this.hotWatchSaving = false;
      if (!data) return;
      this.hotWatchInput = '';
      ElMessage.success('已加上「' + keyword + '」');
      this.loadHotWatch();
    },

    async toggleHotWatch(row) {
      const data = await this.req('/api/hot/watch/' + row.id, {
        method: 'PATCH',
        body: { enabled: !row.enabled },
      });
      if (!data) return;
      this.loadHotWatch();
    },

    async removeHotWatch(row) {
      const data = await this.req('/api/hot/watch/' + row.id, { method: 'DELETE' });
      if (!data) return;
      ElMessage.success('已删除');
      this.loadHotWatch();
    },

    async ignoreHot(row) {
      const data = await this.req('/api/hot/ignore', { method: 'POST', body: { id: row.id } });
      if (!data) return;
      row.status = 'ignored';
    },

    /* 热榜条目转成素材，直接进栏目页写帖 */
    async hotToPillar(row, kind) {
      const used = await this.req('/api/hot/use', { method: 'POST', body: { id: row.id, kind: kind } });
      if (!used) return;
      row.status = 'used';
      row.item_id = used.item_id;
      if (used.reused) ElMessage.info('这条之前已经转过素材，直接用');
      await this.go('pillars');
      this.pillarKind = kind;
      await this.loadPillars();
      await this.runPillarGenerate({ kind: kind, item_id: used.item_id }, false);
    },

    hotKindLabel(kind) {
      const labels = { hot: '热榜', source: '内容源', internal: '内部' };
      return labels[kind] || kind;
    },

    loadPillars() {
      this.pillarResult = null;
      this.pillarSavedId = 0;
      this.pillarItemId = null;
      this.pillarFromRaw = false;
      if (this.pillarKind === 'github') return this.loadPillarGithub();
      return this.loadPillarFeed();
    },

    async loadPillarGithub() {
      this.loading.pillars = true;
      const data = await this.req(
        '/api/pillars/github?window=' +
          encodeURIComponent(this.pillarGithubWindow || 'trending') +
          '&limit=30&q=' +
          encodeURIComponent(this.pillarGithubQuery || '')
      );
      this.loading.pillars = false;
      if (!data) return;
      this.pillarGithub = data.items || [];
    },

    async loadPillarFeed() {
      this.loading.pillars = true;
      const data = await this.req(
        '/api/pillars/feed?kind=' +
          encodeURIComponent(this.pillarKind) +
          '&limit=30&q=' +
          encodeURIComponent(this.pillarFeedQuery || '')
      );
      this.loading.pillars = false;
      if (!data) return;
      this.pillarFeed = data.items || [];
    },

    /* GitHub 榜里直接写推荐帖：先切到栏目页，再生成 */
    async writeGithubPillar(row) {
      await this.go('pillars');
      this.pillarKind = 'github';
      await this.runPillarGenerate({ kind: 'github', repo_id: row.repo_id }, false);
    },

    generatePillarFromRepo(row) {
      return this.runPillarGenerate({ kind: 'github', repo_id: row.repo_id }, false);
    },

    generatePillarFromItem(row) {
      return this.runPillarGenerate({ kind: this.pillarKind, item_id: row.item_id }, false);
    },

    generatePillarRaw() {
      if (!(this.pillarRaw.text || '').trim() && !(this.pillarRaw.title || '').trim()) {
        ElMessage.warning('先贴点素材进来');
        return Promise.resolve();
      }
      return this.runPillarGenerate(
        {
          kind: this.pillarKind,
          raw: {
            title: this.pillarRaw.title,
            url: this.pillarRaw.url,
            text: this.pillarRaw.text,
            source_name: '',
          },
        },
        true
      );
    },

    async runPillarGenerate(body, fromRaw) {
      body.goal = this.pillarGoal || 'reach';
      this.pillarLoading = true;
      this.pillarResult = null;
      this.pillarSavedId = 0;
      const data = await this.req('/api/pillars/generate', { method: 'POST', body: body });
      this.pillarLoading = false;
      if (!data || !data.result) return;
      this.pillarResult = data.result;
      this.pillarItemId = data.item_id || null;
      this.pillarFromRaw = !!fromRaw;
      if (!data.result.worth_posting) {
        ElMessage.warning('这条不太值得发，看看下面的原因');
      } else {
        ElMessage.success('写好了');
      }
    },

    async savePillarDraft() {
      if (!this.pillarResult) {
        ElMessage.warning('先生成帖子');
        return;
      }
      this.pillarSaving = true;
      const body = { kind: this.pillarKind, goal: this.pillarGoal || 'reach', result: this.pillarResult };
      if (this.pillarItemId) body.item_id = this.pillarItemId;
      if (this.pillarFromRaw) {
        body.raw = {
          title: this.pillarRaw.title,
          url: this.pillarRaw.url,
          text: this.pillarRaw.text,
          source_name: '',
        };
      }
      const data = await this.req('/api/pillars/save', { method: 'POST', body: body });
      this.pillarSaving = false;
      if (!data || !data.draft) return;
      this.pillarSavedId = data.draft.id;
      ElMessage.success(
        data.duplicated ? '这条草稿之前存过了（ID ' + data.draft.id + '）' : '已存入草稿（ID ' + data.draft.id + '）'
      );
      if (this.drafts && this.drafts.length) this.loadDrafts();
    },

    /* 一周选题：先排素材，再逐条生成存草稿 */
    async planWeek() {
      this.weekPlanning = true;
      const body = { window: this.pillarGithubWindow || 'trending', exclude_repo_ids: [], exclude_item_ids: [] };
      if (this.weekPlan.length) {
        body.exclude_repo_ids = this.weekPlan.filter(function (d) { return d.repo_id; }).map(function (d) { return d.repo_id; });
        body.exclude_item_ids = this.weekPlan.filter(function (d) { return d.item_id; }).map(function (d) { return d.item_id; });
      }
      const data = await this.req('/api/pillars/week/plan', { method: 'POST', body: body });
      this.weekPlanning = false;
      if (!data) return;
      this.weekPlan = (data.days || []).map(function (d) {
        return Object.assign({}, d, { status: '' });
      });
      this.weekNote = data.note || '';
      this.weekReadyCount = data.ready_count || 0;
      this.weekDone = 0;
      this.weekTotal = this.weekReadyCount;
    },

    async generateOneForWeek(day) {
      const genKind = day.gen_kind || day.kind;
      const body = { kind: genKind, goal: day.goal };
      if (day.repo_id) body.repo_id = day.repo_id;
      if (day.item_id) body.item_id = day.item_id;
      const gen = await this.req('/api/pillars/generate', { method: 'POST', body: body });
      if (!gen || !gen.result) return false;
      if (!gen.result.worth_posting) {
        day.status = '不建议发';
        return false;
      }
      const saved = await this.req('/api/pillars/save', {
        method: 'POST',
        body: { kind: genKind, goal: day.goal, item_id: gen.item_id || day.item_id, result: gen.result },
      });
      if (!saved || !saved.draft) return false;
      day.status = '已存 #' + saved.draft.id;
      return true;
    },

    async runWeekDay(day) {
      this.weekRunning = true;
      const ok = await this.generateOneForWeek(day);
      this.weekRunning = false;
      if (ok) {
        this.weekDone += 1;
        ElMessage.success(day.day + ' 已存入草稿');
        this.loadDrafts();
      }
    },

    async runWeek() {
      const targets = this.weekPlan.filter(function (d) { return d.ready && !d.status; });
      if (!targets.length) {
        ElMessage.warning('没有可生成的条目');
        return;
      }
      this.weekRunning = true;
      this.weekDone = 0;
      this.weekTotal = targets.length;
      for (const day of targets) {
        const ok = await this.generateOneForWeek(day);
        if (ok) this.weekDone += 1;
        else if (!day.status) day.status = '生成失败';
      }
      this.weekRunning = false;
      ElMessage.success('完成 ' + this.weekDone + ' / ' + this.weekTotal);
      this.loadDrafts();
    },

    async gotoPillarDraft() {
      const id = this.pillarSavedId;
      await this.go('drafts');
      if (id) this.openDraft({ id: id });
    },

    copyText(text) {
      const value = String(text || '');
      if (!value) return;
      const done = () => ElMessage.success('已复制');
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(value).then(done).catch(() => this.copyFallback(value));
        return;
      }
      this.copyFallback(value);
    },

    copyFallback(value) {
      const area = document.createElement('textarea');
      area.value = value;
      area.style.position = 'fixed';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.select();
      try {
        document.execCommand('copy');
        ElMessage.success('已复制');
      } catch (e) {
        ElMessage.warning('复制失败，手动选中吧');
      }
      document.body.removeChild(area);
    },

    async analyzeItem(row) {
      this.analyzingId = row.id;
      const data = await this.req('/api/items/' + row.id + '/analyze', { method: 'POST' });
      this.analyzingId = null;
      if (!data) return;
      Object.assign(row, data);
      if (this.itemDetail && this.itemDetail.id === data.id) {
        this.itemDetail = Object.assign({}, this.itemDetail, data);
      }
      ElMessage.success('评分已更新：' + data.score);
    },

    /* 批量分析「新采集」内容：后端每次 5 条，前端循环，最多 60 条 */
    async analyzeBatch() {
      const ok = await this.confirm(
        '将对「新采集」状态的内容批量调用模型评分，每条消耗一次模型额度，单次最多 60 条。继续吗？'
      );
      if (!ok) return;
      this.batchAnalyzing = true;
      this.batchDone = 0;
      let analyzed = 0;
      let failed = 0;
      let remaining = null;
      try {
        for (let i = 0; i < 12; i++) {
          const data = await this.req('/api/items/analyze-batch', {
            method: 'POST',
            body: { limit: 5, status: 'new' },
          });
          if (!data) break;
          analyzed += data.analyzed || 0;
          failed += data.failed || 0;
          remaining = data.remaining;
          this.batchDone = analyzed;
          if (!data.analyzed || data.remaining === 0) break;
        }
        if (analyzed || failed) {
          const parts = ['成功 ' + analyzed + ' 条'];
          if (failed) parts.push('失败 ' + failed + ' 条');
          if (remaining) parts.push('剩余 ' + remaining + ' 条未分析');
          ElMessage.success('批量分析完成：' + parts.join('，'));
        } else {
          ElMessage.info('没有待分析的新内容');
        }
      } finally {
        this.batchAnalyzing = false;
        this.batchDone = 0;
        this.loadItems();
      }
    },

    async ignoreItem(row) {
      const ok = await this.confirm('忽略后该内容不会推荐生成草稿，确定忽略吗？');
      if (!ok) return;
      const data = await this.req('/api/items/' + row.id + '/ignore', { method: 'POST' });
      if (!data) return;
      row.status = 'ignored';
      if (this.itemDetail && this.itemDetail.id === row.id) this.itemDetail.status = 'ignored';
      ElMessage.success('已忽略');
    },

    openImportX() {
      this.importXUrl = '';
      this.importXVisible = true;
    },

    async importX() {
      const url = (this.importXUrl || '').trim();
      if (!url) return ElMessage.warning('请粘贴 X 帖子链接');
      this.importingX = true;
      const data = await this.req('/api/items/import-x', { method: 'POST', body: { url: url } });
      this.importingX = false;
      if (!data) return;
      this.importXVisible = false;
      ElMessage.success(data.duplicated ? '该帖子已在候选池，已为你打开' : '已导入候选池');
      this.searchItems();
      if (data.item) this.openItem(data.item);
    },

    loadGeneratePrefs() {
      try {
        const raw = window.localStorage.getItem('xgen_prefs');
        return raw ? JSON.parse(raw) : {};
      } catch (e) {
        return {};
      }
    },

    saveGeneratePrefs() {
      try {
        window.localStorage.setItem(
          'xgen_prefs',
          JSON.stringify({
            language: this.generateForm.language || 'en',
            style_id: this.generateForm.style_id || null,
          })
        );
      } catch (e) {
        /* 隐私模式下 localStorage 可能不可用，忽略 */
      }
    },

    async openGenerate(row) {
      this.generateItem = row;
      if (!this.expLoaded) await this.loadExperience(true);
      let detail = this.itemDetail && this.itemDetail.id === row.id ? this.itemDetail : null;
      if (!detail) {
        const data = await this.req('/api/items/' + row.id);
        if (data && data.id) {
          this.itemDetail = data;
          detail = data;
        }
      }
      const recommended = detail && detail.score_detail ? detail.score_detail.recommended_format : '';
      const allowed = POST_TYPES.map(function (item) {
        return item.value;
      });
      const prefs = this.loadGeneratePrefs();
      this.generateForm = {
        angle: 'automation',
        post_type: allowed.indexOf(recommended) >= 0 ? recommended : 'workflow',
        language: prefs.language || 'en',
        experience_ids: [],
        test_record_id: null,
        style_id: prefs.style_id || null,
      };
      this.generateVisible = true;
      this.generateRecommendation = null;
      this.fetchRecommendation(false);
    },

    async fetchRecommendation(refresh) {
      if (!this.generateItem || this.recommendLoading) return;
      this.recommendLoading = true;
      const data = await this.req('/api/items/' + this.generateItem.id + '/recommend', {
        method: 'POST',
        body: { refresh: !!refresh },
      });
      this.recommendLoading = false;
      if (!data || !data.angle) return;
      this.generateRecommendation = data;
      this.generateForm.angle = data.angle;
      if (data.post_type) this.generateForm.post_type = data.post_type;
      if (data.style_id) this.generateForm.style_id = data.style_id;
    },

    async submitGenerate() {
      if (!this.generateItem) return;
      this.generateLoading = true;
      const body = {
        angle: this.generateForm.angle,
        post_type: this.generateForm.post_type,
        language: this.generateForm.language || 'en',
        experience_ids: this.generateForm.experience_ids || [],
        test_record_id: this.generateForm.test_record_id || null,
        style_id: this.generateForm.style_id || null,
      };
      const data = await this.req('/api/items/' + this.generateItem.id + '/generate', {
        method: 'POST',
        body: body,
      });
      this.generateLoading = false;
      if (!data) return;
      this.saveGeneratePrefs();
      ElMessage.success('草稿已生成，请审核');
      this.generateVisible = false;
      this.detailVisible = false;
      this.draftStatus = 'pending_review';
      await this.go('drafts');
    },

    resetTestForm() {
      this.testForm = {
        tool_name: '',
        task: '',
        setup_minutes: 0,
        steps: '',
        output_quality: 0,
        failure_modes: '',
        cost: '',
        verdict: '',
      };
    },

    async saveTestRecord() {
      if (!this.itemDetail) return;
      if (!this.testForm.tool_name.trim()) {
        ElMessage.warning('请填写工具名称');
        return;
      }
      const body = {
        tool_name: this.testForm.tool_name,
        task: this.testForm.task,
        setup_minutes: Number(this.testForm.setup_minutes) || 0,
        steps: this.testForm.steps,
        output_quality: Number(this.testForm.output_quality) || 0,
        failure_modes: this.testForm.failure_modes,
        cost: this.testForm.cost,
        verdict: this.testForm.verdict,
      };
      this.testSaving = true;
      const data = await this.req('/api/items/' + this.itemDetail.id + '/test-records', {
        method: 'POST',
        body: body,
      });
      this.testSaving = false;
      if (!data) return;
      if (!this.itemDetail.test_records) this.itemDetail.test_records = [];
      this.itemDetail.test_records.unshift(data);
      this.resetTestForm();
      this.testFormVisible = false;
      ElMessage.success('实测记录已保存');
    },

    async deleteTestRecord(record) {
      const ok = await this.confirm('确定删除这条实测记录吗？');
      if (!ok) return;
      const data = await this.req('/api/test-records/' + record.id, { method: 'DELETE' });
      if (!data) return;
      this.itemDetail.test_records = this.itemDetail.test_records.filter(function (item) {
        return item.id !== record.id;
      });
      ElMessage.success('实测记录已删除');
    },

    /* 经验库 */
    async loadExperience(silent) {
      if (!silent) this.loading.experience = true;
      const query = this.expQuery.trim();
      const data = await this.req('/api/experience' + (query ? '?q=' + encodeURIComponent(query) : ''));
      if (data) {
        this.experiences = data.items || [];
        this.expLoaded = true;
      }
      if (!silent) this.loading.experience = false;
    },

    openExpDialog(row) {
      this.expEditing = !!row;
      this.expFormId = row ? row.id : null;
      this.expForm = {
        category: row ? row.category || '' : '',
        title: row ? row.title || '' : '',
        context: row ? row.context || '' : '',
        what_i_did: row ? row.what_i_did || '' : '',
        result: row ? row.result || '' : '',
        limitation: row ? row.limitation || '' : '',
        snippet: row ? row.snippet || '' : '',
        enabled: row ? !!row.enabled : true,
      };
      this.tagsText = row && Array.isArray(row.tags) ? row.tags.join(', ') : '';
      this.expDialog = true;
    },

    async saveExperience() {
      if (!this.expForm.title.trim()) {
        ElMessage.warning('请填写标题');
        return;
      }
      const body = {
        category: this.expForm.category,
        title: this.expForm.title.trim(),
        context: this.expForm.context,
        what_i_did: this.expForm.what_i_did,
        result: this.expForm.result,
        limitation: this.expForm.limitation,
        snippet: this.expForm.snippet,
        tags: splitList(this.tagsText),
        enabled: !!this.expForm.enabled,
      };
      this.expSaving = true;
      const url = this.expEditing ? '/api/experience/' + this.expFormId : '/api/experience';
      const data = await this.req(url, { method: this.expEditing ? 'PUT' : 'POST', body: body });
      this.expSaving = false;
      if (!data) return;
      ElMessage.success(this.expEditing ? '素材已更新' : '素材已创建');
      this.expDialog = false;
      this.loadExperience(true);
    },

    async toggleExperience(row) {
      const body = {
        category: row.category || '',
        title: row.title || '',
        context: row.context || '',
        what_i_did: row.what_i_did || '',
        result: row.result || '',
        limitation: row.limitation || '',
        snippet: row.snippet || '',
        tags: row.tags || [],
        enabled: !!row.enabled,
      };
      const data = await this.req('/api/experience/' + row.id, { method: 'PUT', body: body });
      if (!data) {
        row.enabled = !row.enabled;
        return;
      }
      ElMessage.success(row.enabled ? '素材已启用' : '素材已停用');
    },

    async deleteExperience(row) {
      const ok = await this.confirm('确定删除素材「' + row.title + '」吗？');
      if (!ok) return;
      const data = await this.req('/api/experience/' + row.id, { method: 'DELETE' });
      if (!data) return;
      ElMessage.success('素材已删除');
      this.loadExperience(true);
    },

    /* 文风库 */
    async loadStyles() {
      this.loading.styles = true;
      const query = this.styleQuery.trim();
      const data = await this.req('/api/styles' + (query ? '?q=' + encodeURIComponent(query) : ''));
      if (data) this.styles = data.items || [];
      this.loading.styles = false;
    },

    openStyleDialog(row) {
      this.styleFormId = row ? row.id : null;
      this.styleForm = {
        name: row ? row.name || '' : '',
        description: row ? row.description || '' : '',
        sample_text: row ? row.sample_text || '' : '',
        source_url: row ? row.source_url || '' : '',
        enabled: row ? !!row.enabled : true,
      };
      this.styleAnalyzeText = '';
      this.styleAnalyzeUrl = '';
      this.styleDialog = true;
    },

    async saveStyle() {
      if (!this.styleForm.name.trim()) {
        ElMessage.warning('请填写文风名称');
        return;
      }
      const body = {
        name: this.styleForm.name.trim(),
        description: this.styleForm.description,
        sample_text: this.styleForm.sample_text,
        source_url: this.styleForm.source_url,
        enabled: !!this.styleForm.enabled,
      };
      this.styleSaving = true;
      const url = this.styleFormId ? '/api/styles/' + this.styleFormId : '/api/styles';
      const data = await this.req(url, { method: this.styleFormId ? 'PUT' : 'POST', body: body });
      this.styleSaving = false;
      if (!data) return;
      ElMessage.success(this.styleFormId ? '文风已更新' : '文风已创建');
      this.styleDialog = false;
      this.loadStyles();
    },

    async deleteStyle(row) {
      const ok = await this.confirm('确定删除文风「' + row.name + '」吗？');
      if (!ok) return;
      const data = await this.req('/api/styles/' + row.id, { method: 'DELETE' });
      if (!data) return;
      ElMessage.success('文风已删除');
      this.loadStyles();
    },

    async analyzeStyle() {
      const text = this.styleAnalyzeText.trim();
      const url = this.styleAnalyzeUrl.trim();
      if (!text && !url) {
        ElMessage.warning('请粘贴帖子文字，或填写 X 链接');
        return;
      }
      this.styleAnalyzing = true;
      const data = await this.req('/api/styles/analyze', { method: 'POST', body: { text: text, url: url } });
      this.styleAnalyzing = false;
      if (!data) return;
      this.styleForm.name = data.name || this.styleForm.name;
      this.styleForm.description = data.description || this.styleForm.description;
      this.styleForm.sample_text = data.sample_text || this.styleForm.sample_text;
      this.styleForm.source_url = data.source_url || url || this.styleForm.source_url;
      ElMessage.success('已提炼风格，请检查后保存');
    },

    /* 观点素材 */
    async expandOpinion() {
      const text = this.opinionSeed.trim();
      if (text.length < 10) {
        ElMessage.warning('请至少写一句完整的观察或痛点');
        return;
      }
      this.opinionExpanding = true;
      const data = await this.req('/api/opinions/expand', {
        method: 'POST',
        body: {
          text: text,
          language: this.opinionLanguage,
          style_id: this.opinionStyleId || null,
          count: this.opinionCount,
        },
      });
      this.opinionExpanding = false;
      if (!data) return;
      this.opinionItemId = data.item_id;
      this.opinionCandidates = data.posts || [];
      this.opinionSavedIndexes = [];
      ElMessage.success('已生成 ' + this.opinionCandidates.length + ' 条，挑一条存为草稿');
    },

    async saveOpinionCandidate(candidate, index) {
      if (!this.opinionItemId) return;
      this.opinionSavingIndex = index;
      const data = await this.req('/api/opinions/save', {
        method: 'POST',
        body: {
          item_id: this.opinionItemId,
          content: candidate.content,
          language: this.opinionLanguage,
          style_id: this.opinionStyleId || null,
        },
      });
      this.opinionSavingIndex = null;
      if (!data) return;
      if (this.opinionSavedIndexes.indexOf(index) === -1) this.opinionSavedIndexes.push(index);
      ElMessage.success('已存入草稿审核');
    },

    async scanComplaints() {
      this.complaintLoading = true;
      const data = await this.req('/api/opinions/complaints', {
        method: 'POST',
        body: { days: 7, limit: 12 },
      });
      this.complaintLoading = false;
      if (!data) return;
      this.complaints = data.items || [];
      if (!this.complaints.length) ElMessage.info('最近没有提取到明显的抱怨句');
    },

    useComplaint(row) {
      this.opinionSeed = [row.idea, row.question, row.evidence].filter(Boolean).join('\n\n');
      window.scrollTo({ top: 0, behavior: 'smooth' });
    },

    isQuestionPost(text) {
      return /[?？]/.test(String(text || ''));
    },

    /* 草稿审核 */
    async loadDrafts() {
      this.loading.drafts = true;
      const query = this.draftStatus ? '?status=' + encodeURIComponent(this.draftStatus) : '';
      const data = await this.req('/api/drafts' + query);
      if (data) this.drafts = data.items || [];
      this.loading.drafts = false;
    },

    async openDraft(row) {
      this.draftDrawer = true;
      this.draftLoading = true;
      this.draftDetail = null;
      this.scheduleAt = null;
      const data = await this.req('/api/drafts/' + row.id);
      this.draftLoading = false;
      if (!data || !data.id) {
        this.draftDrawer = false;
        return;
      }
      this.draftDetail = data;
      this.regenForm = {
        angle: data.angle || 'general',
        post_type: data.post_type || 'workflow',
        language: data.language || 'en',
        style_id: data.style_id || null,
      };
      let parts = Array.isArray(data.thread_parts) ? data.thread_parts.slice() : [];
      if (!parts.length && ['thread', 'tools_list', 'tool_deep_dive', 'tutorial', 'comparison'].indexOf(data.post_type) >= 0) {
        parts = [''];
      }
      this.draftForm = {
        content: data.content || '',
        thread_parts: parts,
        reviewer_note: data.reviewer_note || '',
      };
    },

    async openRelatedItem(row) {
      const itemId = row && (row.item_id || row.id);
      if (!itemId) {
        ElMessage.warning('这条草稿没有关联内容');
        return;
      }
      await this.openItem({ id: itemId });
    },

    async regenerateDraft() {
      if (!this.draftDetail) return;
      try {
        await ElMessageBox.confirm(
          '重新生成会覆盖当前正文和分段，未保存的修改会丢失。确定继续？',
          '重新生成',
          { type: 'warning', confirmButtonText: '重新生成', cancelButtonText: '取消' }
        );
      } catch (e) {
        return;
      }
      this.regenLoading = true;
      const data = await this.req('/api/drafts/' + this.draftDetail.id + '/regenerate', {
        method: 'POST',
        body: {
          angle: this.regenForm.angle,
          post_type: this.regenForm.post_type,
          language: this.regenForm.language,
          style_id: this.regenForm.style_id || null,
          experience_ids: [],
          test_record_id: null,
        },
      });
      this.regenLoading = false;
      if (!data || !data.id) return;
      this.draftDetail = data;
      this.draftForm = {
        content: data.content || '',
        thread_parts: Array.isArray(data.thread_parts) ? data.thread_parts.slice() : [],
        reviewer_note: data.reviewer_note || '',
      };
      this.regenForm = {
        angle: data.angle || 'general',
        post_type: data.post_type || 'workflow',
        language: data.language || 'en',
        style_id: data.style_id || null,
      };
      ElMessage.success('已重新生成，请检查正文');
      this.loadDrafts();
    },

    addThreadPart() {
      this.draftForm.thread_parts.push('');
    },

    removeThreadPart(index) {
      this.draftForm.thread_parts.splice(index, 1);
      if (!this.draftForm.thread_parts.length) this.draftForm.thread_parts.push('');
    },

    applyTake(take) {
      const placeholder = this.takePlaceholder;
      if (this.draftIsThread) {
        const parts = (this.draftForm.thread_parts || []).slice();
        let index = parts.findIndex(function (part) {
          return (part || '').indexOf(placeholder) >= 0;
        });
        if (index < 0) index = parts.length - 1;
        if (index < 0) {
          parts.push(take);
        } else if ((parts[index] || '').indexOf(placeholder) >= 0) {
          parts[index] = parts[index].replace(placeholder, take);
        } else {
          parts[index] = (parts[index] || '') + '\n\n' + take;
        }
        this.draftForm.thread_parts = parts;
      } else {
        const content = this.draftForm.content || '';
        this.draftForm.content = content.indexOf(placeholder) >= 0
          ? content.replace(placeholder, take)
          : content + '\n\n' + take;
      }
      ElMessage.success('已填入，可以继续改成自己的表达');
    },

    /* X 网页发布：按 X 的权重计算长度，中文等宽字符按 2 计 */
    xLength(text) {
      let total = 0;
      for (const ch of String(text || '')) {
        total += /[\u1100-\u115f\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe30-\ufe4f\uff00-\uff60\uffe0-\uffe6]/.test(ch) ? 2 : 1;
      }
      return total;
    },

    async copyDraftText(text) {
      const value = String(text || '');
      if (!value.trim()) {
        ElMessage.warning('内容为空');
        return;
      }
      try {
        await navigator.clipboard.writeText(value);
        ElMessage.success('已复制');
      } catch (err) {
        ElMessage.error('复制失败，请手动选中复制');
      }
    },

    copyAllParts() {
      const text = this.draftFinalParts
        .map(function (p) {
          return p.text;
        })
        .join('\n\n');
      this.copyDraftText(text);
    },

    openXPost(text, isThread) {
      const value = String(text || '');
      if (!value.trim()) {
        ElMessage.warning('内容为空');
        return;
      }
      if (value.indexOf(this.takePlaceholder) >= 0) {
        ElMessage.warning('请先替换正文里的 ' + this.takePlaceholder + ' 观点占位符');
        return;
      }
      if (this.xLength(value) > 280) {
        ElMessage.warning(
          isThread
            ? '线程全文超过单条限制，已全部填入，请在 X 里按段拆分发布'
            : '超过 X 单条长度限制（280 权重），已照常打开，请自行删减'
        );
      }
      const url = 'https://x.com/intent/post?text=' + encodeURIComponent(value);
      window.open(url, '_blank', 'noopener');
    },

    async saveDraft(silent) {
      if (!this.draftDetail) return false;
      const isThread = this.draftIsThread;
      const parts = (this.draftForm.thread_parts || []).map(function (part) {
        return part || '';
      });
      const body = {
        content: isThread ? parts.filter((part) => part.trim()).join('\n\n') : this.draftForm.content,
        thread_parts: isThread ? parts : [],
        reviewer_note: this.draftForm.reviewer_note,
      };
      this.draftSaving = true;
      const data = await this.req('/api/drafts/' + this.draftDetail.id, { method: 'PUT', body: body });
      this.draftSaving = false;
      if (!data) return false;
      const prevSchedule = this.draftDetail.scheduled_at;
      const prevTaskStatus = this.draftDetail.task_status;
      this.draftDetail = Object.assign({}, this.draftDetail, data, {
        scheduled_at: prevSchedule,
        task_status: prevTaskStatus,
      });
      if (isThread) this.draftForm.content = data.content || '';
      if (!silent) ElMessage.success('已保存');
      this.loadDrafts();
      return true;
    },

    async approveDraft() {
      if (!this.draftDetail) return;
      const saved = await this.saveDraft(true);
      if (!saved) return;
      const data = await this.req('/api/drafts/' + this.draftDetail.id + '/approve', { method: 'POST' });
      if (!data) return;
      this.draftDetail.quality_status = 'approved';
      ElMessage.success('已通过审核，可以排期');
      this.loadDrafts();
    },

    async rejectDraft() {
      if (!this.draftDetail) return;
      const data = await this.req('/api/drafts/' + this.draftDetail.id + '/reject', { method: 'POST' });
      if (!data) return;
      this.draftDetail.quality_status = 'rejected';
      ElMessage.success('已驳回');
      this.loadDrafts();
    },

    async scheduleDraft() {
      if (!this.draftDetail) return;
      if (this.draftDetail.quality_status !== 'approved') {
        ElMessage.warning('草稿需先通过审核才能排期');
        return;
      }
      if (!this.scheduleAt) {
        ElMessage.warning('请选择发布时间');
        return;
      }
      const date = new Date(this.scheduleAt);
      if (isNaN(date.getTime())) {
        ElMessage.warning('发布时间格式不正确');
        return;
      }
      const data = await this.req('/api/drafts/' + this.draftDetail.id + '/schedule', {
        method: 'POST',
        body: { scheduled_at: date.toISOString() },
      });
      if (!data) return;
      this.draftDetail.scheduled_at = date.toISOString();
      this.draftDetail.task_status = 'pending';
      ElMessage.success('已排期');
      this.loadDrafts();
    },

    async deleteDraft() {
      if (!this.draftDetail) return;
      const ok = await this.confirm('删除后草稿和关联的发布任务会一起移除，确定删除吗？');
      if (!ok) return;
      const data = await this.req('/api/drafts/' + this.draftDetail.id, { method: 'DELETE' });
      if (!data) return;
      ElMessage.success('草稿已删除');
      this.draftDrawer = false;
      this.draftDetail = null;
      this.loadDrafts();
    },

    /* 发布日历 */
    async loadTasks() {
      this.loading.tasks = true;
      const data = await this.req('/api/tasks');
      if (data) this.tasks = data.items || [];
      this.loading.tasks = false;
    },

    async retryTask(task) {
      const data = await this.req('/api/tasks/' + task.id + '/retry', { method: 'POST' });
      if (!data) return;
      ElMessage.success('任务已重新加入队列');
      this.loadTasks();
    },

    async cancelTask(task) {
      const ok = await this.confirm('确定取消这条待发布任务吗？');
      if (!ok) return;
      const data = await this.req('/api/tasks/' + task.id + '/cancel', { method: 'POST' });
      if (!data) return;
      ElMessage.success('任务已取消');
      this.loadTasks();
    },

    /* 设置 */
    async loadSettings() {
      this.loading.settings = true;
      const settingsData = await this.req('/api/settings');
      const xData = await this.req('/api/auth/x/status');
      const tabbitData = await this.req('/api/tabbit/status');
      if (tabbitData) this.tabbitStatus = tabbitData;
      const sorsaData = await this.req('/api/sorsa/status');
      if (sorsaData) this.sorsaStatus = sorsaData;
      if (settingsData) {
        this.settings = settingsData;
        this.maxPosts = settingsData.max_posts_per_day || 5;
        this.settingsForm.llm_base_url = settingsData.llm_base_url || '';
        this.settingsForm.llm_model = settingsData.llm_model || '';
        this.settingsForm.x_redirect_uri = settingsData.x_redirect_uri || '';
        this.settingsForm.translate_provider = settingsData.translate_provider || 'free';
      }
      if (xData) {
        this.xStatus = xData;
        this.settingsForm.x_client_id = xData.client_id || this.settingsForm.x_client_id;
        this.settingsForm.x_redirect_uri = xData.redirect_uri || this.settingsForm.x_redirect_uri;
      }
      this.loading.settings = false;
    },

    async saveLlmConfig() {
      this.savingLlm = true;
      const data = await this.req('/api/settings', {
        method: 'PUT',
        body: {
          llm_base_url: this.settingsForm.llm_base_url,
          llm_model: this.settingsForm.llm_model,
          llm_api_key: this.settingsForm.llm_api_key,
        },
      });
      this.savingLlm = false;
      if (!data) return;
      this.settings = data;
      this.settingsForm.llm_api_key = '';
      ElMessage.success('模型配置已保存，立即生效');
    },

    async saveTabbitToken() {
      if (!this.settingsForm.tabbit_token) {
        ElMessage.warning('先填 token');
        return;
      }
      this.savingTabbit = true;
      const data = await this.req('/api/tabbit/token', {
        method: 'PUT',
        body: { token: this.settingsForm.tabbit_token },
      });
      this.savingTabbit = false;
      if (!data) return;
      this.tabbitStatus = data;
      this.settingsForm.tabbit_token = '';
      ElMessage.success('Tabbit token 已保存');
    },

    async saveSorsaKey() {
      if (!this.settingsForm.sorsa_api_key) {
        ElMessage.warning('先填 Sorsa API Key');
        return;
      }
      this.savingSorsa = true;
      const data = await this.req('/api/sorsa/key', {
        method: 'PUT',
        body: { key: this.settingsForm.sorsa_api_key },
      });
      this.savingSorsa = false;
      if (!data) return;
      this.sorsaStatus = data;
      this.settingsForm.sorsa_api_key = '';
      this.sorsaUsage = null;
      ElMessage.success('Sorsa Key 已保存');
    },

    async loadSorsaUsage() {
      this.checkingSorsaUsage = true;
      const data = await this.req('/api/sorsa/usage');
      this.checkingSorsaUsage = false;
      if (data) this.sorsaUsage = data;
    },

    async testSorsa() {
      this.testingSorsa = true;
      try {
        const data = await api('/api/sorsa/comments', {
          method: 'POST',
          body: { url: 'https://x.com/Weishizlxi/status/2130946275185152387' },
        });
        ElMessage.success('Sorsa 正常，抓到 ' + (data.count || 0) + ' 条评论');
      } catch (e) {
        ElMessage.error('测试失败：' + (e.message || '未知错误'));
      } finally {
        this.testingSorsa = false;
      }
    },

    async saveTranslateProvider() {
      this.savingTranslate = true;
      const data = await this.req('/api/settings', {
        method: 'PUT',
        body: { translate_provider: this.settingsForm.translate_provider },
      });
      this.savingTranslate = false;
      if (!data) return;
      this.settings = data;
      ElMessage.success(
        '翻译通道已切换为' + (data.translate_provider === 'llm' ? '大模型' : '免费通道')
      );
    },

    async saveXConfig() {
      this.savingX = true;
      const data = await this.req('/api/settings', {
        method: 'PUT',
        body: {
          x_client_id: this.settingsForm.x_client_id,
          x_client_secret: this.settingsForm.x_client_secret,
          x_redirect_uri: this.settingsForm.x_redirect_uri,
        },
      });
      this.savingX = false;
      if (!data) return;
      this.settingsForm.x_client_secret = '';
      const xData = await this.req('/api/auth/x/status');
      if (xData) {
        this.xStatus = xData;
        this.settingsForm.x_client_id = xData.client_id || this.settingsForm.x_client_id;
      }
      ElMessage.success('X 配置已保存，可以点击「连接 X 账号」');
    },

    async saveGithubToken() {
      if (!this.settingsForm.github_token) {
        ElMessage.warning('请填写 GitHub Token');
        return;
      }
      this.savingGithub = true;
      const data = await this.req('/api/settings', {
        method: 'PUT',
        body: { github_token: this.settingsForm.github_token },
      });
      this.savingGithub = false;
      if (!data) return;
      this.settings = data;
      this.settingsForm.github_token = '';
      ElMessage.success('GitHub Token 已保存，立即生效');
    },

    async saveMaxPosts() {
      this.savingMaxPosts = true;
      const data = await this.req('/api/settings', {
        method: 'PUT',
        body: { max_posts_per_day: Number(this.maxPosts) || 1 },
      });
      this.savingMaxPosts = false;
      if (!data) return;
      this.settings = data;
      this.maxPosts = data.max_posts_per_day || this.maxPosts;
      ElMessage.success('每日发布上限已保存');
    },

    async connectX() {
      const data = await this.req('/api/auth/x/login');
      if (!data || !data.url) return;
      const win = window.open(data.url, '_blank');
      if (!win) {
        ElMessage.warning('浏览器拦截了新窗口，请允许弹窗后重试');
        return;
      }
      ElMessage.info('已打开 X 授权页面，完成授权后会自动返回');
    },

    async disconnectX() {
      const ok = await this.confirm('断开后需要重新授权才能发布内容，确定断开 X 账号吗？');
      if (!ok) return;
      const data = await this.req('/api/auth/x/disconnect', { method: 'POST' });
      if (!data) return;
      ElMessage.success('X 账号已断开');
      this.loadSettings();
    },
  },
})
  .use(ElementPlus)
  .mount('#app');
