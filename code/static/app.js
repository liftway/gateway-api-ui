/* Gateway API UI. Alpine component, defined before Alpine boots (non-deferred). */
// localStorage can be unavailable (private windows, blocked storage); never let that break the UI.
function store(key, value) {
  try {
    if (value === undefined) return localStorage.getItem(key);
    localStorage.setItem(key, value);
  } catch (e) { /* ignore */ }
  return null;
}

const SEV = { error: 0, warn: 1, unknown: 2, ok: 3 };
const HEALTH_LABEL = { ok: 'Healthy', warn: 'Warning', error: 'Error', unknown: 'Unknown' };
const NO_TRAFFIC_HELP = 'No traffic data: Prometheus has no series for this route in the selected window. Routes without a resolvable backend do not report upstream metrics.';
const CHART_EMPTY_HELP = 'No samples in this window. Prometheus has no series for this route, for example because it has no resolvable backend or has received no traffic.';

function gatewayUI() {
  // Caches that must not be reactive (reading/writing them inside render would loop).
  const memo = { key: '', rows: [], counts: { all: 0, error: 0, warn: 0, unknown: 0, ok: 0 } };
  const gmemo = { key: '', view: { cols: [], edges: [], hidden: 0, many: false } };
  return {
    // ---- state ----
    NO_TRAFFIC_HELP, CHART_EMPTY_HELP,
    REFRESH_OPTIONS: [0, 10, 30, 60],
    STATUS_CHIPS: [{ k: 'all', l: 'All' }, { k: 'error', l: 'Errors' }, { k: 'warn', l: 'Warnings' }, { k: 'unknown', l: 'Unknown' }, { k: 'ok', l: 'Healthy' }],
    ROUTE_TYPES: [{ k: 'all', l: 'All' }, { k: 'http', l: 'HTTP' }, { k: 'grpc', l: 'gRPC' }, { k: 'tls', l: 'TLS' }, { k: 'tcp', l: 'TCP' }],
    CHARTS: [
      { key: 'rps', title: 'Requests per second', cls: 'c-rps', unit: 'rps' },
      { key: 'p95Ms', title: 'p95 latency', cls: 'c-p95', unit: 'ms' },
      { key: 'errorRate', title: 'Error rate (5xx)', cls: 'c-err', unit: 'pct' },
    ],
    SHORTCUTS: [
      { title: 'Go to', items: [
        { k: ['g', 'o'], d: 'Overview' }, { k: ['g', 't'], d: 'Topology' }, { k: ['g', 'c'], d: 'Gateway Classes' }, { k: ['g', 'g'], d: 'Gateways' },
        { k: ['g', 'r'], d: 'Routes' }, { k: ['g', 'p'], d: 'Policies' }, { k: ['g', 'd'], d: 'Diagnostics' }, { k: ['g', 'q'], d: 'Request tester' }, { k: ['g', 'l'], d: 'Gateway API guide' } ] },
      { title: 'Lists', items: [
        { k: ['/'], d: 'Focus the list filter' }, { k: ['↑'], d: 'Previous row (table focused)' },
        { k: ['↓'], d: 'Next row (table focused)' }, { k: ['Enter'], d: 'Open the selected row' }, { k: ['Esc'], d: 'Close the detail panel' } ] },
      { title: 'Anywhere', items: [
        { k: ['⌘ K'], d: 'Search everything' }, { k: ['?'], d: 'Show this dialog' }, { k: ['⌘ ↵'], d: 'Apply in the editor' } ] },
    ],

    view: 'overview',
    namespace: store('ns') || 'all',
    routeType: 'all',
    search: '',
    status: 'all',
    sort: { key: 'status', dir: 'asc' },
    selKey: '',
    renderLimit: 100,
    loading: false,
    loaded: false,
    viewLoaded: {},
    countsReady: false,
    loadError: '',
    refreshSecs: 0,
    now: Date.now(),
    lastUpdated: 0,
    dark: document.documentElement.getAttribute('data-theme') === 'dark',
    toast: '',
    sidebarOpen: false,
    openMenu: null,
    wide: window.matchMedia ? window.matchMedia('(min-width:1280px)').matches : true,
    returnHash: '',
    lastListHash: '',
    _again: false,
    _dv: 0,
    groupsOpen: {},
    shortcuts: { open: false },
    // Diagnostics bundle export: scope 'namespace' from the page actions, 'gateway'
    // from the drawer; redact defaults to on because the bundle leaves the cluster.
    diagExport: { open: false, scope: 'namespace', namespace: '', gateway: '', redact: true, busy: false, error: '' },
    chord: false,
    learn: { topic: '', anchor: '', mounted: false, missing: false },
    // Request tester: the form mirrors the hash (#/tester?host=&path=&method=&scheme=&port=&header=Name:Value)
    tester: { host: '', path: '/', method: 'GET', scheme: 'http', port: '', headers: [], busy: false, error: '', result: null, ran: '', open: {} },

    ctx: { connected: false },
    me: { authEnabled: false, authenticated: true, allowed: true, name: '', email: '', username: '', groups: [], allowedGroups: [], logoutUrl: '/logout', visibilityMode: 'all', visibleNamespaces: null },
    counts: { gatewayClasses: 0, gateways: 0, routes: 0, policies: 0 },
    overview: {},
    gatewayClasses: [],
    gateways: [],
    routesAll: [],
    routesMode: 'unknown',
    routeCounts: null,
    smallServer: {},
    smallCounts: {},
    routeHasMore: false,
    whyOpen: '',
    provAll: false,
    routeTotal: 0,
    aiRoutes: [],
    aiAvailable: false,
    policies: [],
    policiesAvailable: false,
    providers: [],
    health: { gateways: {}, routes: {} },
    addrExpanded: {},
    addrLimit: 4,
    graph: { nodes: [], edges: [] },
    graphOpts: { onlyProblems: false, gw: '', zoom: 1, showAllBackends: false },
    graphDims: { w: 0, h: 0 },
    namespaces: [],
    incomplete: [],        // what the current view could not read (from the API's `incomplete`)
    sideIncomplete: [],    // the same, from the overview that keeps the sidebar fresh
    diag: { data: null },

    hoverId: null,
    related: new Set(),
    drawer: { open: false, tab: 'summary', kind: '', name: '', namespace: '', yaml: '', raw: null, loading: false, error: '', health: '', stale: false, generation: null, observedGeneration: null, unreportedParents: [], related: [], relatedIncomplete: [], relatedLoading: false,
              charts: { loading: false, window: 30, loaded: false, rps: [], p95Ms: [], errorRate: [], hover: {} } },
    routeMetrics: {},
    routeMetricsLoaded: false,
    editor: { open: false, mode: 'create', tab: 'form', title: '', form: null, formAvailable: true, yaml: '', busy: false, error: '', result: null, verdict: null, validating: false, dryRunSupported: true },
    dryRunSupported: true,
    formNamespaces: [],
    formServices: { ns: '', items: [], loading: false },
    formGateways: [],
    confirm: { open: false, target: null, busy: false, refs: [], refsLoading: false, typed: '', mustType: false },
    palette: { open: false, q: '', sel: 0, items: [] },
    nsPicker: { open: false, q: '', sel: 0 },
    lastFocused: null,

    _timer: null,

    // ---- lifecycle ----
    async init() {
      window.addEventListener('hashchange', () => this.route());
      window.addEventListener('keydown', (e) => this.onGlobalKey(e));
      if (window.matchMedia) {
        const mq = window.matchMedia('(min-width:1280px)');
        const onMq = () => { this.wide = mq.matches; this.afterGraphChange(); };
        mq.addEventListener ? mq.addEventListener('change', onMq) : mq.addListener(onMq);
        window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', (e) => {
          if (!store('theme')) this.applyTheme(e.matches ? 'dark' : 'light');
        });
      }
      window.addEventListener('resize', () => { if (this.view === 'topology') this.drawEdges(); });
      // freshness label ticks every second; a bundle never gets fresher, so its clock
      // is frozen at the export time (see loadContext)
      setInterval(() => { if (!this.bundleMode()) this.now = Date.now(); }, 1000);
      const saved = Number(store('refresh'));
      this.refreshSecs = this.REFRESH_OPTIONS.includes(saved) ? saved : (store('auto') === '1' ? 30 : 0);
      await this.boot();
    },

    async boot() {
      this.loaded = false; this.loadError = '';
      const target = this.parseHash();
      this.applyRoute(target);
      await this.loadMe();
      if (this.accessDenied()) {
        this.loaded = true;
        // The denied card covers the whole app: it must take and keep the focus.
        // x-show applies its display during Alpine's flush, which can land after boot
        // returns, and focus() on a hidden element is silently ignored — so retry
        // until the card has actually rendered.
        let frames = 0;
        const focusDenied = () => {
          const b = this.$refs.deniedBtn;
          if (!b) return;
          if (b.offsetParent === null && frames++ < 100) { requestAnimationFrame(focusDenied); return; }
          b.focus();
        };
        requestAnimationFrame(focusDenied);
        return;
      }
      await this.loadContext();
      if (!this.ctx.connected) { this.loaded = true; return; }
      await this.loadNamespaces();
      this.lastListHash = location.hash || '#/' + this.view;
      if (target.obj) this.returnHash = '#/' + target.view;
      this.loaded = true;
      this.watchSticky();
      await this.reload(true);
      this.setupAuto();
      this.afterRoute(target, true);
    },

    clusterDown() { return this.loaded && !this.ctx.connected; },
    canWrite() { return !!this.ctx.writeEnabled && this.me.canWrite !== false; },
    // A diagnostics bundle (started with BUNDLE_FILE) is a fixed picture of one past
    // moment: views work, but nothing refreshes, writes or queries live metrics.
    bundleMode() { return !!this.ctx.bundle; },
    bundleBanner() {
      const b = this.ctx.bundle; if (!b) return '';
      const s = b.scope || {};
      const scope = s.type === 'gateway' && s.gateway ? `gateway ${s.namespace}/${s.gateway}`
                                                      : `namespace ${s.namespace}`;
      let text = `Diagnostics bundle of ${scope}, exported ${this.fullDate(b.exportedAt)}`
        + ` by version ${b.dashboardVersion || 'unknown'}`
        + (b.redacted ? ', redacted' : ', not redacted') + '. Objects outside it are not shown.';
      if (b.skipped) {
        text += ` ${b.skipped} ${b.skipped === 1 ? 'object' : 'objects'} in the bundle could not be shown.`;
      }
      return text;
    },
    focusContent() { const c = document.getElementById('content'); if (c) c.focus(); },
    docked() { return this.wide; },
    viewReady() { return this.loaded && !!this.viewLoaded[this.view]; },
    isListView() { return ['gatewayclasses', 'gateways', 'routes', 'policies', 'ai'].includes(this.view); },
    toggleMenu(name) { this.openMenu = this.openMenu === name ? null : name; },
    closeMenu(name) {
      if (this.openMenu !== name) return;
      this.openMenu = null;
      // a dismissed pop-up returns the focus to its trigger, never to the body
      this.$nextTick(() => {
        const a = document.activeElement;
        if (!a || a === document.body || a.closest('.menu-pop')) {
          const b = this.$refs[name + 'Btn'];
          b && b.focus();
        }
      });
    },
    countText(k) { return this.countsReady ? (this.counts[k] ?? 0) : ''; },

    // ---- hash routing: #/<view>[/<namespace>/<name>][?kind=&tab=&status=&q=&sort=&type=] ----
    VIEWS: ['overview', 'topology', 'diagnostics', 'tester', 'gatewayclasses', 'gateways', 'routes', 'policies', 'ai', 'learn'],
    VIEW_OF_KIND: { GatewayClass: 'gatewayclasses', Gateway: 'gateways', HTTPRoute: 'routes', GRPCRoute: 'routes', TLSRoute: 'routes', TCPRoute: 'routes',
      AIGatewayRoute: 'ai', SecurityPolicy: 'policies', ClientTrafficPolicy: 'policies', BackendTrafficPolicy: 'policies', BackendSecurityPolicy: 'policies' },
    parseHash() {
      let h = location.hash.replace(/^#/, '').replace(/^\//, '');
      const qi = h.indexOf('?');
      const q = new URLSearchParams(qi >= 0 ? h.slice(qi + 1) : '');
      if (qi >= 0) h = h.slice(0, qi);
      const seg = h.split('/').filter(Boolean).map(x => { try { return decodeURIComponent(x); } catch (e) { return x; } });
      const view = this.VIEWS.includes(seg[0]) ? seg[0] : 'overview';
      let obj = null;
      if (view === 'gatewayclasses' && seg[1]) obj = { kind: 'GatewayClass', name: seg[1] };
      else if (view === 'gateways' && seg[2]) obj = { kind: 'Gateway', namespace: seg[1], name: seg[2] };
      else if (view === 'ai' && seg[2]) obj = { kind: 'AIGatewayRoute', namespace: seg[1], name: seg[2] };
      else if (view === 'routes' && seg[2]) obj = { kind: q.get('kind') || 'HTTPRoute', implicit: !q.get('kind'), namespace: seg[1], name: seg[2] };
      else if (view === 'policies' && seg[2]) obj = { kind: q.get('kind') || 'SecurityPolicy', implicit: !q.get('kind'), namespace: seg[1], name: seg[2] };
      const st = q.get('status');
      const sortParts = (q.get('sort') || 'status:asc').split(':');
      const type = q.get('type');
      return {
        view, obj, tab: q.get('tab') || 'summary',
        status: ['error', 'warn', 'unknown', 'ok'].includes(st) ? st : 'all',
        q: q.get('q') || '',
        sort: { key: ['name', 'namespace', 'status', 'age'].includes(sortParts[0]) ? sortParts[0] : 'status', dir: sortParts[1] === 'desc' ? 'desc' : 'asc' },
        type: ['http', 'grpc', 'tls', 'tcp'].includes(type) ? type : 'all',
        learn: view === 'learn' ? { topic: seg[1] || '', anchor: seg.slice(2).join('/') } : null,
        tester: view === 'tester' ? q : null,
      };
    },
    // list state mirrors the URL: a nav link without params resets filters
    applyRoute(r) {
      if (r.view !== 'topology') this._fitDone = false;
      this.view = r.view; this.status = r.status; this.search = r.q; this.sort = r.sort; this.routeType = r.type;
      if (r.learn) this.learn = { ...this.learn, topic: r.learn.topic, anchor: r.learn.anchor };
      this._dv++;
    },
    listParams() {
      const q = new URLSearchParams();
      if (this.status !== 'all') q.set('status', this.status);
      if (this.search.trim()) q.set('q', this.search.trim());
      if (!(this.sort.key === 'status' && this.sort.dir === 'asc')) q.set('sort', this.sort.key + ':' + this.sort.dir);
      if (this.view === 'routes' && this.routeType !== 'all') q.set('type', this.routeType);
      return q;
    },
    objHref(o, tab) {
      const view = this.VIEW_OF_KIND[o.kind] || 'overview';
      const path = '#/' + view + '/' + (o.namespace ? encodeURIComponent(o.namespace) + '/' : '') + encodeURIComponent(o.name);
      const q = view === this.view ? this.listParams() : new URLSearchParams();
      if (view === 'policies' || (view === 'routes' && o.kind !== 'HTTPRoute')) q.set('kind', o.kind);
      if (tab && tab !== 'summary') q.set('tab', tab);
      const qs = q.toString();
      return path + (qs ? '?' + qs : '');
    },
    // keep filters in the URL (shareable, survives reload) without adding history entries
    syncHash() {
      if (!this.isListView()) return;
      const cur = location.hash.replace(/^#/, '');
      const [path, qs] = cur.split('?');
      const old = new URLSearchParams(qs || '');
      const q = this.listParams();
      if (old.get('kind')) q.set('kind', old.get('kind'));
      if (old.get('tab')) q.set('tab', old.get('tab'));
      const s = q.toString();
      try { history.replaceState(null, '', '#' + (path || '/' + this.view) + (s ? '?' + s : '')); } catch (e) { /* ignore */ }
      this._sig = this.listParams().toString();
      if (!this.drawer.open) this.lastListHash = location.hash;
    },
    async route() {
      const r = this.parseHash();
      const changed = r.view !== this.view;
      const focusIt = !this._noFocus; this._noFocus = false;
      this.applyRoute(r);
      if (!changed) { const sig = this.listParams().toString(); if (sig !== this._sig && this.isListView()) this.refetchRoutes(); }
      this._sig = this.listParams().toString();
      this.sidebarOpen = false; this.openMenu = null;
      this.renderLimit = 100;
      if (!r.obj && this.drawer.open) this.hideDrawer();
      if (!r.obj) this.lastListHash = location.hash || '#/' + r.view;
      if (changed) this.incomplete = [];
      if (changed && this.ctx.connected) { this.selKey = ''; await this.reload(); }
      this.afterRoute(r, focusIt);
      if (changed && !r.obj) window.scrollTo(0, 0);
    },
    afterRoute(r, focusIt) {
      if (r.view === 'learn') this.mountLearn(r);
      if (r.view === 'tester') this.testerFromHash(r.tester);
      if (r.view === 'topology') this.afterGraphChange();
      if (!r.obj) return;
      this.selKey = this.keyOf(r.obj);
      const d = this.drawer;
      if (d.open && d.kind === r.obj.kind && d.name === r.obj.name && d.namespace === (r.obj.namespace || '')) {
        if (d.tab !== r.tab) this.drawerTab(r.tab, true);
        return;
      }
      if (!d.open) this.returnHash = this.lastListHash || '#/' + r.view;
      this.loadObject(r.obj, r.tab, focusIt);
      this.$nextTick(() => this.scrollRowIntoView());
    },
    keyOf(o) { return o.kind + '/' + (o.namespace || '') + '/' + o.name; },
    title() { return this.meta().title; },
    meta() {
      const rc = this.isListView() && this.viewReady() ? this.rows().length : null;
      const m = {
        overview: ['Dashboard', 'Overview', 'Health of your gateways and routes at a glance.', null],
        topology: ['Dashboard', 'Topology', 'How classes, gateways, routes and backends connect.', null],
        diagnostics: ['Dashboard', 'Diagnostics', 'What this dashboard is allowed to read in the cluster, resource by resource.', null],
        tester: ['Dashboard', 'Request tester', 'Describe a request and see which listener, route and backend would answer it. Nothing is sent.', null],
        gatewayclasses: ['Resources', 'Gateway Classes', 'Controllers registered in the cluster.', this.viewLoaded.gatewayclasses ? (this.listAll('gatewayclasses') ?? this.counts.gatewayClasses) : null],
        gateways: ['Resources', 'Gateways', 'Listeners, addresses and their attached routes.', this.viewLoaded.gateways ? (this.listAll('gateways') ?? this.counts.gateways) : null],
        routes: ['Resources', 'Routes', 'HTTP, gRPC, TLS and TCP routes and where they point.', this.viewLoaded.routes ? (this.listAll('routes') ?? this.counts.routes) : null],
        policies: ['Resources', 'Policies', 'Security and traffic policies attached to your resources.', this.viewLoaded.policies ? (this.listAll('policies') ?? this.counts.policies) : null],
        ai: ['Resources', 'AI Gateway', 'AI Gateway routes and their model backends.', this.viewLoaded.ai ? this.aiRoutes.length : null],
        learn: ['Learn', 'Gateway API guide', '', null],
      }[this.view] || ['Dashboard', 'Gateway API', '', null];
      return { group: m[0], title: m[1], desc: m[2], count: m[3] };
    },
    typeLabel(t) { return { http: 'HTTP', grpc: 'gRPC', tls: 'TLS', tcp: 'TCP', udp: 'UDP' }[t] || String(t || '').toUpperCase(); },
    methodLabel(m) { return (m && typeof m === 'object') ? [m.service, m.method].filter(Boolean).join('/') || 'method' : String(m); },
    // official logo files shipped in vendor/logos (see its README); everything else shows a neutral box icon
    // official logo files shipped in vendor/logos (see its README); everything else shows a neutral box icon
    LOGOS: {
      cilium: { file: 'cilium', light: true },        // official mark has dark-grey parts: light tile in both themes
      envoy: { file: 'envoy' }, envoyproxy: { file: 'envoy' }, istio: { file: 'istio' }, contour: { file: 'contour' },
      traefik: { file: 'traefik' },
      nginx: { file: 'nginx', crop: { zh: 1.0722, zl: 0.06 } },   // official file is mark + wordmark; only the mark is shown
      kong: { file: 'kong', dark: 'kong-dark' },       // the vendor's separate logomark for dark backgrounds
      haproxy: { file: 'haproxy', light: true },
    },
    hasLogo(key) { return !!this.LOGOS[key]; },
    logoSrc(key) {
      const l = this.LOGOS[key]; if (!l) return null;
      return '/vendor/logos/' + (this.dark && l.dark ? l.dark : l.file) + '.svg';
    },
    logoLight(key) { const l = this.LOGOS[key]; return !!(l && l.light); },
    logoClass(key) { const l = this.LOGOS[key]; return [l && l.light && 'on-light', l && l.crop && 'crop'].filter(Boolean).join(' '); },
    logoVars(key) { const l = this.LOGOS[key]; return l && l.crop ? `--zh:${l.crop.zh};--zl:${l.crop.zl}` : ''; },
    provKey(controller) {
      const p = this.providers.find(x => (x.controllers || []).includes(controller));
      return p ? p.key : 'generic';
    },
    healthLabel(h) { return HEALTH_LABEL[h] || 'Unknown'; },

    // ---- access gaps: what could not be read (see /api/diagnostics) ----
    ERROR_CLASS: { forbidden: 'not allowed', unauthorized: 'not authenticated', not_found: 'not found', timeout: 'timed out',
      rate_limited: 'rate limited', server_error: 'server error', connection: 'connection failed', tls: 'TLS error', client_error: 'rejected', other: 'error' },
    errorClass(c) { return this.ERROR_CLASS[c] || 'error'; },
    incompleteShown() { return this.incomplete.length > 0 && !this.clusterDown() && !['diagnostics', 'learn'].includes(this.view); },
    // the moment since which the view shows the last known state of something (watch cache, cluster does not answer)
    staleSince() {
      const times = this.incomplete.map(g => g.staleSince).filter(Boolean).sort();
      return times.length ? new Date(times[0]) : null;
    },
    incompleteText() {
      const seen = new Set();
      const gaps = this.incomplete.filter(g => !seen.has(g.resource) && seen.add(g.resource));
      const names = rows => rows.map(g => g.label + ' (' + this.errorClass(g.class) + ')').join(', ');
      const old = gaps.filter(g => g.staleSince), missing = gaps.filter(g => !g.staleSince), out = [];
      if (old.length) out.push('You see the last known state from ' + this.staleSince().toLocaleTimeString() + ' of ' + names(old) + '. Later changes are not shown.');
      if (missing.length) out.push(names(missing) + (missing.length === 1 ? ' was' : ' were') + ' not read, so this view can be missing items. It is not the same as nothing being there.');
      return out.join(' ');
    },
    diagState(i) {
      return { ok: 'Readable', forbidden: 'Not allowed', error: 'Error', absent: i.required ? 'Missing' : 'Not installed', unknown: 'Not checked' }[i.state] || 'Unknown';
    },
    diagBadge(i) {
      return { ok: 'ok', forbidden: 'error', error: 'error', absent: i.required ? 'warn' : '', unknown: '' }[i.state] || '';
    },
    diagHealth(i) { return { ok: 'ok', forbidden: 'error', error: 'error', absent: i.required ? 'warn' : 'unknown', unknown: 'unknown' }[i.state] || 'unknown'; },
    diagItems() { return (this.diag.data && this.diag.data.items) || []; },
    diagRuleLines() { const y = this.diag.data && this.diag.data.missingRulesYaml; return y ? y.replace(/\n$/, '').split('\n') : []; },
    diagProblems() { return this.diagItems().filter(i => i.state === 'forbidden' || i.state === 'error').length; },
    // Negative-polarity conditions (code/model.py NEGATIVE_CONDITIONS): True is the problem, False is healthy.
    NEG_CONDITIONS: ['Conflicted', 'Detached', 'OverlappingTLSConfig', 'PartiallyInvalid'],
    condNegative(c) { return this.NEG_CONDITIONS.includes(c.type); },
    condBad(c) { return this.condNegative(c) ? c.status !== 'False' : c.status !== 'True'; },
    condIsProblem(c) { return this.condNegative(c) ? c.status === 'True' : c.status === 'False'; },
    condHealth(c) {
      if (this.condNegative(c)) return c.status === 'False' ? 'ok' : (c.status === 'True' ? 'warn' : 'unknown');
      return c.status === 'True' ? 'ok' : (c.status === 'False' ? 'error' : 'unknown');
    },
    openSidebar() {
      this.sidebarOpen = true;
      this.$nextTick(() => { const a = document.querySelector('#sidebar .nav.active, #sidebar .brand'); a && a.focus(); });
    },
    closeSidebar() {
      this.sidebarOpen = false;
      // a dismissed phone menu must not strand the focus on one of its now-hidden links
      this.$nextTick(() => {
        const a = document.activeElement;
        if (!a || a === document.body || a.closest('#sidebar')) { const b = this.$refs.menuBtn; b && b.focus(); }
      });
    },

    // ---- Request tester (GET /api/trace; the matching logic lives in code/request_tester.py) ----
    TESTER_METHODS: ['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS', 'TRACE', 'CONNECT'],
    testerQuery() {
      const f = this.tester, q = new URLSearchParams();
      q.set('host', f.host.trim());
      if (f.path.trim() && f.path.trim() !== '/') q.set('path', f.path.trim());
      if (f.method !== 'GET') q.set('method', f.method);
      if (f.scheme !== 'http') q.set('scheme', f.scheme);
      if (String(f.port).trim()) q.set('port', String(f.port).trim());
      for (const h of f.headers) if (h.n.trim()) q.append('header', h.n.trim() + ':' + h.v.trim());
      return q;
    },
    testerFromHash(q) {
      const f = this.tester;
      if (!q || !q.get('host')) {
        // plain #/tester: keep what the user typed, drop a stale result of another request
        if (!q || ![...q.keys()].length) { f.result = null; f.error = ''; f.ran = ''; }
        return;
      }
      f.host = q.get('host') || ''; f.path = q.get('path') || '/'; f.method = this.TESTER_METHODS.includes(q.get('method')) ? q.get('method') : 'GET';
      f.scheme = q.get('scheme') === 'https' ? 'https' : 'http'; f.port = q.get('port') || '';
      f.headers = q.getAll('header').slice(0, 20).map(x => { const i = x.indexOf(':'); return { n: i < 0 ? x : x.slice(0, i), v: i < 0 ? '' : x.slice(i + 1).trim() }; });
      const sig = this.testerQuery().toString();
      if (sig !== f.ran) this.runTester();
    },
    testerSubmit() {
      const f = this.tester;
      if (!f.host.trim()) { f.error = 'Enter a host, for example app.example.com.'; f.result = null; return; }
      const hash = '#/tester?' + this.testerQuery().toString();
      if (location.hash === hash) this.runTester(); else location.hash = hash;
    },
    async runTester() {
      const f = this.tester, sig = this.testerQuery().toString();
      f.busy = true; f.error = ''; f.ran = sig;
      try { f.result = await this.api('/api/trace?' + sig); f.open = {}; }
      catch (e) { f.result = null; f.error = String(e.message || e); }
      finally { f.busy = false; }
    },
    testerAddHeader() { if (this.tester.headers.length < 20) this.tester.headers.push({ n: '', v: '' }); },
    testerReset() { this.tester = { ...this.tester, host: '', path: '/', method: 'GET', scheme: 'http', port: '', headers: [], error: '', result: null, ran: '' }; if (location.hash !== '#/tester') location.hash = '#/tester'; },
    testerCopyLink() { this.copy(location.origin + location.pathname + '#/tester?' + this.testerQuery().toString(), 'Link copied'); },
    // outcome and verdict wording; the server sends stable codes, this maps them to badges
    TESTER_OUTCOME: { matched: ['ok', 'Matched'], no_rule: ['error', '404: no rule matches'], no_route: ['error', '404: no route attached'],
                      no_listener: ['error', 'No listener accepts it'], no_gateway: ['unknown', 'No Gateways'] },
    testerOutcome(o) { return (this.TESTER_OUTCOME[o] || ['unknown', o || ''])[0]; },
    testerOutcomeLabel(o) { return (this.TESTER_OUTCOME[o] || ['unknown', o || ''])[1]; },
    TESTER_VERDICT: { winner: ['ok', 'Winner'], candidate: ['ok', 'Accepts the request'], outranked: ['warn', 'Matches, outranked'],
                      no_match: ['error', 'No rule matches'], rejected: ['unknown', 'Rejected'], not_evaluated: ['unknown', 'Not evaluated'] },
    testerVerdictClass(v) { return (this.TESTER_VERDICT[v] || ['unknown'])[0]; },
    testerVerdictLabel(v) { return (this.TESTER_VERDICT[v] || ['unknown', v])[1]; },
    testerGateways() { const r = this.tester.result; return r ? (r.gateways || []).filter(g => g.outcome !== 'no_listener' || (r.gateways || []).length === 1) : []; },
    testerHiddenGateways() { const r = this.tester.result; return r ? (r.gateways || []).filter(g => g.outcome === 'no_listener' && (r.gateways || []).length > 1) : []; },
    testerKey(g) { return g.namespace + '/' + g.name; },
    testerToggle(k) { this.tester.open = { ...this.tester.open, [k]: !this.tester.open[k] }; },
    testerRouteHref(r) { return '#/routes/' + encodeURIComponent(r.namespace) + '/' + encodeURIComponent(r.name) + (r.kind !== 'HTTPRoute' ? '?kind=' + encodeURIComponent(r.kind) : ''); },
    testerGatewayHref(g) { return '#/gateways/' + encodeURIComponent(g.namespace) + '/' + encodeURIComponent(g.name); },
    testerShare(b) { return b.weight === 0 ? '0%' : (b.share + '%'); },
    // ---- conflicts (GET /api/conflicts; findings arrive with /api/object, /api/overview and /api/routes) ----
    CONFLICT_LABEL: { identical_match: 'Identical match', shadowed_rule: 'Shadowed rule', cross_namespace_hostname: 'Shared hostname',
                      listener_overlap: 'Listener overlap', too_many_routes: 'Too many routes' },
    conflictLabel(f) { return f.type === 'listener_overlap' && f.conflict ? 'Listener conflict' : (this.CONFLICT_LABEL[f.type] || f.type); },
    conflictExplain(f) {
      const code = { identical_match: 'IdenticalMatch', shadowed_rule: 'ShadowedRule', cross_namespace_hostname: 'SharedHostname',
                     too_many_routes: 'TooManyRoutes' }[f.type] || (f.conflict || f.reason === 'ControllerOnly' ? 'ListenerConflict' : 'ListenerOverlap');
      return this.explainKey(code);
    },
    conflictRuleText(o) { return o.rule === null || o.rule === undefined ? '' : 'rule ' + (o.rule + 1) + (o.ruleName ? ' (' + o.ruleName + ')' : ''); },
    conflictRole(o) { return { winner: 'wins', loser: 'ignored', shadowing: 'takes the request', shadowed: 'never selected', claims: 'claims the hostname', listener: 'listener' }[o.role] || ''; },
    conflictTesterHref(f) {
      const t = f.tester;
      if (!t) return '';
      const q = new URLSearchParams();
      q.set('host', t.host);
      if (t.path && t.path !== '/') q.set('path', t.path);
      if (t.method && t.method !== 'GET') q.set('method', t.method);
      if (t.scheme && t.scheme !== 'http') q.set('scheme', t.scheme);
      if (t.port) q.set('port', String(t.port));
      for (const h of (t.headers || [])) q.append('header', h);
      return '#/tester?' + q.toString();
    },
    conflictControllerText(f) {
      const c = f.controller;
      if (!c) return '';
      const l = Object.entries(c.listeners || {}).map(([n, v]) => n + ': ' + v).join('; ');
      const verdict = { agree: 'The controller agrees.', dashboard_only: 'Dashboard and controller disagree: the controller does not report this conflict.',
                        controller_only: 'Dashboard and controller disagree: the controller reports a conflict the dashboard does not find.' }[c.agreement] || '';
      return 'Controller: ' + l + '. ' + verdict;
    },
    testerEndpoints(b) { return b.readyEndpoints === null || b.readyEndpoints === undefined ? '?' : b.readyEndpoints; },

    // ---- Learn guide (module lives in code/static/learn/) ----
    learnCtx() {
      const self = this;
      return {
        navigate: (hash) => { location.hash = String(hash).startsWith('#') ? hash : '#' + hash; },
        // live getters: the module can read fresh numbers at any time
        get counts() { return { gateways: self.counts.gateways || 0, routes: self.counts.routes || 0, classes: self.counts.gatewayClasses || 0, policies: self.counts.policies || 0 }; },
        get canWrite() { return self.canWrite(); },
        openEditor: (yaml) => { if (this.canWrite()) this.openCreateYaml('New resource', String(yaml || '')); },
      };
    },
    mountLearn(r) {
      const el = document.getElementById('learn-root');
      const L = window.GatewayLearn;
      if (!L || typeof L.mount !== 'function' || !el) { this.learn.missing = true; return; }
      this.learn.missing = false;
      try {
        if (!this.learn.mounted) { L.mount(el, this.learnCtx()); this.learn.mounted = true; }
        if (typeof L.navigate === 'function') L.navigate(r.learn ? r.learn.topic : '', r.learn ? r.learn.anchor : '');
      } catch (e) { this.learn.missing = true; }
    },
    // ---- data loading ----
    async api(path) {
      const r = await fetch(path);
      if (r.status === 401 || r.status === 403) {
        // Authorization changed under us — flip into the access-denied screen.
        this.me.authEnabled = true;
        this.me.authenticated = r.status !== 401;
        this.me.allowed = false;
        throw new Error('forbidden');
      }
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
      return r.json();
    },

    async loadMe() {
      try { this.me = await this.api('/api/me'); } catch (e) { /* stays open by default */ }
    },
    accessDenied() { return this.me.authEnabled && (!this.me.authenticated || !this.me.allowed); },
    logout() { window.location.href = this.me.logoutUrl || '/logout'; },
    userInitials() {
      const s = (this.me.name || this.me.username || this.me.email || '?').trim();
      const parts = s.split(/[\s._-]+/).filter(Boolean);
      return ((parts[0] || '?')[0] + (parts.length > 1 ? parts[parts.length - 1][0] : '')).toUpperCase();
    },

    async loadContext() {
      try { this.ctx = await this.api('/api/context'); }
      catch (e) { this.ctx = { connected: false, error: String(e.message || e) }; }
      if (this.bundleMode()) {
        document.title = 'Diagnostics bundle — Gateway API UI';
        // ages and every "ago" label count from the export, and they do not move
        const t = new Date(this.ctx.bundle.exportedAt).getTime();
        this.now = isNaN(t) ? 0 : t;
      }
    },

    async loadNamespaces() {
      try {
        this.namespaces = (await this.api('/api/namespaces')).namespaces || [];
        // Drop a stale persisted namespace that no longer has any resources.
        if (this.namespace !== 'all' && !this.namespaces.includes(this.namespace)) {
          this.namespace = 'all'; store('ns', 'all');
        }
      } catch (e) { /* ignore — 'all' still works */ }
    },

    qs() { return this.namespace && this.namespace !== 'all' ? `?namespace=${encodeURIComponent(this.namespace)}` : ''; },

    async reload(force) {
      if (this.loading) { this._again = true; return; }
      this.loading = true; this.loadError = '';
      store('ns', this.namespace);
      // a bundle has no cache to refresh; /api/refresh would only be a no-op round trip
      if (force && !this.bundleMode()) { try { await fetch('/api/refresh', { method: 'POST' }); } catch (e) {} }
      const v = this.view;
      try {
        const q = this.qs();
        if (v === 'overview') {
          this.overview = await this.api('/api/overview' + q);
          this.incomplete = this.overview.incomplete || [];
          this.counts = { ...this.counts, ...this.overview.counts };
          this.health = this.overview.health || { gateways: {}, routes: {} };
        } else if (v === 'gatewayclasses' || v === 'gateways' || v === 'policies') {
          await this.loadSmall(v);
        } else if (v === 'routes') {
          await this.loadRoutes(true);
        } else if (v === 'ai') {
          const ai = await this.api('/api/ai/routes' + q);
          this.aiRoutes = ai.items; this.incomplete = ai.incomplete || [];
        } else if (v === 'topology') {
          this.graph = await this.api('/api/graph' + q);
          this.incomplete = this.graph.incomplete || [];
        } else if (v === 'diagnostics') {
          this.diag.data = await this.api('/api/diagnostics');
          this.incomplete = [];
        }
        this.viewLoaded = { ...this.viewLoaded, [v]: true };
        this.lastUpdated = Date.now();
        this._dv++;
        this.refreshSidebarCounts();
      } catch (e) {
        this.loadError = String(e.message || e);
        // do not leave the skeleton up forever: show the error banner with the empty state underneath
        this.viewLoaded = { ...this.viewLoaded, [v]: this.viewLoaded[v] || false };
      } finally {
        this.loading = false;
        if (v === 'topology') this.afterGraphChange();
        if (this._again) { this._again = false; this.reload(); }
      }
    },

    async refreshSidebarCounts() {
      // keeps the sidebar (counts, problem flags, providers) fresh on every view;
      // all endpoints are server-side cached so this is cheap.
      try {
        const o = await this.api('/api/overview' + this.qs());
        this.counts = { ...this.counts, ...o.counts };
        this.health = o.health || { gateways: {}, routes: {} };
        if (this.view !== 'overview') this.overview = o;
        this.sideIncomplete = o.incomplete || [];
        const ai = await this.api('/api/ai/routes' + this.qs());
        if (this.view !== 'ai') this.aiRoutes = ai.items;
        this.aiAvailable = ai.available;
        const pol = await this.api('/api/policies' + this.qs());
        this.policiesAvailable = pol.anyAvailable;
        this.counts.policies = pol.items.length;
        if (this.view !== 'policies') this.policies = pol.items;
        this.providers = (await this.api('/api/providers')).items || [];
        this.countsReady = true;
        this.viewLoaded = { ...this.viewLoaded, overview: this.viewLoaded.overview || this.view === 'overview' };
      } catch (e) { /* sidebar is best-effort */ }
    },

    // Gateway classes, gateways and policies: the backend filters, sorts and counts when it returns `counts`
    // (same parameters as routes); older backends ignore them and the browser does it.
    async loadSmall(v) {
      const path = { gatewayclasses: '/api/gatewayclasses', gateways: '/api/gateways', policies: '/api/policies' }[v];
      const q = new URLSearchParams();
      if (v !== 'gatewayclasses' && this.namespace !== 'all') q.set('namespace', this.namespace);
      if (this.status !== 'all') q.set('status', this.status);
      if (this.search.trim()) q.set('q', this.search.trim());
      q.set('sort', this.sort.key); q.set('order', this.sort.dir);
      const d = await this.api(path + '?' + q);
      this.incomplete = d.incomplete || [];
      const server = !!d.counts;
      this.smallServer = { ...this.smallServer, [v]: server };
      this.smallCounts = { ...this.smallCounts, [v]: d.counts || null };
      // sidebar counts stay unfiltered: only client-side lists (the full set) update them
      if (v === 'gatewayclasses') { this.gatewayClasses = d.items; if (!server) this.counts.gatewayClasses = d.items.length; }
      else if (v === 'gateways') { this.gateways = d.items; if (!server) this.counts.gateways = d.items.length; }
      else { this.policies = d.items; if (!server) this.counts.policies = d.items.length; this.policiesAvailable = d.anyAvailable; }
    },
    listAll(v) { const c = v === 'routes' ? this.routeCounts : this.smallCounts[v]; return c ? c.all : null; },
    createdOf(o) { return (o && (o.createdAt || o.created)) || ''; },
    // Routes: server-side filtering / sorting / paging when the backend returns `counts`
    // (GET /api/routes?status=&sort=&order=&q=&type=&limit=&offset=); otherwise load every page
    // and filter, sort and count in the browser.
    routeParams(offset, limit) {
      const q = new URLSearchParams();
      q.set('limit', limit); q.set('offset', offset);
      if (this.namespace !== 'all') q.set('namespace', this.namespace);
      if (this.status !== 'all') q.set('status', this.status);
      if (this.search.trim()) q.set('q', this.search.trim());
      if (this.routeType !== 'all') q.set('type', this.routeType);
      q.set('sort', this.sort.key); q.set('order', this.sort.dir);
      return q;
    },
    async loadRoutes(reset) {
      const token = this._routesToken = (this._routesToken || 0) + 1;
      if (this.routesMode !== 'client') {
        const offset = reset ? 0 : this.routesAll.length;
        const d = await this.api('/api/routes?' + this.routeParams(offset, 100));
        if (token !== this._routesToken) return;
        this.incomplete = d.incomplete || [];
        if (d.counts) {
          this.routesMode = 'server';
          this.routesAll = reset ? d.items : this.routesAll.concat(d.items);
          this.routeCounts = d.counts; this.routeTotal = d.total; this.routeHasMore = !!d.hasMore;
          this.renderLimit = 1e9;
          this._dv++; this.viewLoaded = { ...this.viewLoaded, routes: true };
          if (reset) { this.routeMetricsLoaded = false; }
          this.loadRouteMetricsFor(d.items);
          return;
        }
        this.routesMode = 'client';
      }
      // older backend: everything client-side
      const q = this.namespace !== 'all' ? '&namespace=' + encodeURIComponent(this.namespace) : '';
      let offset = 0, items = [], total = 0;
      for (let i = 0; i < 40; i++) {
        const d = await this.api(`/api/routes?limit=500&offset=${offset}${q}`);
        items = items.concat(d.items); total = d.total; offset += d.items.length;
        if (!d.hasMore || !d.items.length) break;
      }
      if (token !== this._routesToken) return;
      this.routesAll = items; this.routeTotal = total; this.routeCounts = null; this.routeHasMore = false; this.counts.routes = total;
      this.routeMetricsLoaded = false;
      this.loadRouteMetricsFor(items);
    },
    serverRoutes() { return this.view === 'routes' && this.routesMode === 'server'; },
    serverList() { return this.serverRoutes() || (!!this.smallServer[this.view]); },
    listCounts() { return this.view === 'routes' ? this.routeCounts : this.smallCounts[this.view]; },
    refetchRoutes() {
      if (this.serverRoutes()) { clearTimeout(this._rt); this._rt = setTimeout(() => this.loadRoutes(true), 150); }
      else if (this.smallServer[this.view]) { clearTimeout(this._rt); this._rt = setTimeout(() => this.reload(), 150); }
    },
    moreAvailable() { return this.serverRoutes() ? this.routeHasMore : this.rows().length > this.renderLimit; },
    shownLabel() {
      const shown = this.visibleRows().length;
      const total = this.serverRoutes() ? this.routeTotal : this.rows().length;
      return { shown, total };
    },
    showMore() { if (this.serverRoutes()) this.loadRoutes(false); else this.renderLimit += 200; },

    // heading / toolbar heights feed the sticky offsets used while the detail panel is docked
    watchSticky() {
      if (this._stickyWatch || !window.ResizeObserver) return;
      this._stickyWatch = true;
      const set = (el, name) => {
        if (!el) return;
        const ro = new ResizeObserver(() => document.documentElement.style.setProperty(name, el.offsetHeight + 'px'));
        ro.observe(el);
      };
      this.$nextTick(() => { set(this.$refs.pageHead, '--head-h'); set(this.$refs.listBar, '--tool-h'); });
    },

    // ---- refresh controls ----
    setupAuto() {
      clearInterval(this._timer);
      // a bundle is opened once; re-reading the same file changes nothing
      if (this.refreshSecs && !this.bundleMode()) this._timer = setInterval(() => { if (!document.hidden) this.reload(); }, this.refreshSecs * 1000);
    },
    setRefresh(s) {
      this.refreshSecs = s; store('refresh', String(s)); this.openMenu = null; this.setupAuto();
      this.notify(s ? `Auto-refresh every ${s} seconds` : 'Auto-refresh off');
    },
    updatedLabel() {
      if (this.bundleMode()) return 'From bundle';
      if (!this.lastUpdated) return 'Loading…';
      if (this.staleSince()) return 'Not up to date';
      const s = Math.max(0, Math.round((this.now - this.lastUpdated) / 1000));
      if (s < 5) return 'Updated just now';
      if (s < 60) return `Updated ${s}s ago`;
      if (s < 3600) return `Updated ${Math.floor(s / 60)}m ago`;
      return `Updated ${Math.floor(s / 3600)}h ago`;
    },
    updatedExact() {
      if (this.bundleMode()) {
        return this.ctx.bundle.exportedAt ? 'Bundle exported at ' + this.fullDate(this.ctx.bundle.exportedAt)
                                          : 'Read from a diagnostics bundle';
      }
      if (this.staleSince()) return 'The cluster has not answered since ' + this.staleSince().toLocaleTimeString();
      return this.lastUpdated ? 'Last refreshed at ' + new Date(this.lastUpdated).toLocaleTimeString() : '';
    },
    applyTheme(t) {
      this.dark = t === 'dark';
      document.documentElement.setAttribute('data-theme', t);
      if (this.view === 'topology') this.$nextTick(() => this.drawEdges());
    },
    toggleTheme() {
      const t = this.dark ? 'light' : 'dark';
      store('theme', t);
      this.applyTheme(t);
    },

    // ---- list rows: status chips, text filter, sorting (client-side) ----
    rowsRaw() {
      const mk = (o, kind, ns) => ({ key: this.keyOf({ kind, namespace: ns, name: o.name }), kind, name: o.name, namespace: ns || '', health: o.health || 'unknown', created: this.createdOf(o) ? Date.parse(this.createdOf(o)) : 0, o });
      switch (this.view) {
        case 'gatewayclasses': return this.gatewayClasses.map(o => mk(o, 'GatewayClass', ''));
        case 'gateways': return this.gateways.map(o => mk(o, 'Gateway', o.namespace));
        case 'routes': return this.routesAll.map(o => mk(o, o.kind, o.namespace));
        case 'policies': return this.policies.map(o => mk(o, o.kind, o.namespace));
        case 'ai': return this.aiRoutes.map(o => mk(o, 'AIGatewayRoute', o.namespace));
        default: return [];
      }
    },
    rows() {
      const key = [this.view, this.status, this.search, this.sort.key, this.sort.dir, this.routeType, this._dv].join('|');
      if (memo.key === key) return memo.rows;
      if (this.serverList()) { memo.key = key; memo.rows = this.rowsRaw(); memo.counts = this.listCounts(); return memo.rows; }
      const s = this.search.trim().toLowerCase();
      let list = this.rowsRaw();
      if (this.view === 'routes' && this.routeType !== 'all') list = list.filter(r => r.o.routeType === this.routeType);
      if (s) list = list.filter(r => JSON.stringify(r.o).toLowerCase().includes(s));
      const counts = { all: list.length, error: 0, warn: 0, unknown: 0, ok: 0 };
      for (const r of list) counts[SEV[r.health] === undefined ? 'unknown' : r.health]++;
      if (this.status !== 'all') list = list.filter(r => r.health === this.status);
      const k = this.sort.key, dir = this.sort.dir === 'desc' ? -1 : 1;
      const byName = (a, b) => a.namespace.localeCompare(b.namespace) || a.name.localeCompare(b.name);
      const cmp = {
        name: (a, b) => a.name.localeCompare(b.name) || a.namespace.localeCompare(b.namespace),
        namespace: (a, b) => a.namespace.localeCompare(b.namespace) || a.name.localeCompare(b.name),
        status: (a, b) => (SEV[a.health] ?? 2) - (SEV[b.health] ?? 2) || byName(a, b),
        age: (a, b) => (b.created - a.created) || byName(a, b),  // ascending age = youngest first
      }[k];
      list = list.slice().sort((a, b) => dir * cmp(a, b));
      memo.key = key; memo.rows = list; memo.counts = counts;
      return list;
    },
    visibleRows(view) {
      if (view && view !== this.view) return [];
      return this.serverList() ? this.rows() : this.rows().slice(0, this.renderLimit);
    },
    statusCounts() { this.rows(); return memo.counts; },
    resultCount() {
      const total = memo.counts.all;
      const shown = this.serverRoutes() ? this.routeTotal : this.rows().length;
      return shown === total ? `${total} ${total === 1 ? 'item' : 'items'}` : `${shown} of ${total}`;
    },
    filterLabel() {
      return { gatewayclasses: 'Filter gateway classes…', gateways: 'Filter gateways…', routes: 'Filter routes…', policies: 'Filter policies…', ai: 'Filter AI routes…' }[this.view] || 'Filter…';
    },
    kindsLabel() { return { gatewayclasses: 'gateway classes', gateways: 'gateways', routes: 'routes', policies: 'policies', ai: 'AI routes' }[this.view] || 'items'; },
    statusWord() { return { error: 'Error', warn: 'Warning', unknown: 'Unknown', ok: 'Healthy' }[this.status] || ''; },
    hasActiveFilters() { return this.status !== 'all' || !!this.search.trim() || (this.view === 'routes' && this.routeType !== 'all'); },
    clearFilters() { this.status = 'all'; this.search = ''; this.routeType = 'all'; this._dv++; this.syncHash(); this.refetchRoutes(); },
    setStatus(k) { this.status = k; this.renderLimit = 100; this._dv++; this.syncHash(); this.refetchRoutes(); },
    setType(k) { this.routeType = k; this.renderLimit = 100; this._dv++; this.syncHash(); this.refetchRoutes(); },
    onFilterInput() { this.renderLimit = 100; this._dv++; this.syncHash(); this.refetchRoutes(); },
    sortBy(k) {
      if (this.sort.key === k) this.sort = { key: k, dir: this.sort.dir === 'asc' ? 'desc' : 'asc' };
      else this.sort = { key: k, dir: 'asc' };
      this._dv++; this.syncHash(); this.refetchRoutes();
    },
    ariaSort(k) { return this.sort.key === k ? (this.sort.dir === 'asc' ? 'ascending' : 'descending') : 'none'; },
    sortIcon(k) { return this.sort.key === k ? (this.sort.dir === 'asc' ? 'arrow-up' : 'arrow-down') : 'arrow-up-down'; },
    emptyTitle() {
      if (this.incomplete.length) return 'Nothing could be shown';
      return { gatewayclasses: 'No Gateway Classes', gateways: 'No Gateways', routes: 'No Routes', policies: 'No Policies', ai: 'No AI Gateway routes' }[this.view] || 'Nothing here';
    },
    emptyBody() {
      if (this.incomplete.length) return 'Some resources could not be read (see the notice above), so an empty list does not mean there are none.';
      return {
        gatewayclasses: 'No Gateway API controller is registered. Install a controller (for example Envoy Gateway) and it will create its GatewayClass.',
        gateways: this.namespace !== 'all' ? 'There are no Gateways in this namespace. Try All namespaces, or create one with kubectl.' : 'The cluster has no Gateways yet. A Gateway opens listeners and is what Routes attach to.',
        routes: 'There are no Routes in this scope. A Route says which hostnames and paths go to which Services.',
        policies: 'No Envoy Gateway or AI Gateway policies were found. If the policy CRDs are not installed, this view stays empty.',
        ai: 'No AIGatewayRoutes were found. If the AI Gateway CRDs are not installed, this view stays empty.',
      }[this.view] || '';
    },
    isEmptyCluster() {
      const c = this.overview.counts;
      return !!c && !c.gatewayClasses && !c.gateways && !c.routes && !(this.counts.policies) && !this.incomplete.length;
    },
    rowClass(row) { return this.selKey === row.key ? 'sel' : ''; },
    ageText(iso) {
      if (iso && typeof iso === 'object') iso = this.createdOf(iso);
      if (!iso) return '—';
      const s = Math.max(0, (this.now - new Date(iso).getTime()) / 1000);
      for (const [l, n] of [['y', 31536000], ['mo', 2592000], ['d', 86400], ['h', 3600], ['m', 60]]) if (s >= n) return Math.floor(s / n) + l;
      return Math.floor(s) + 's';
    },

    toggleWhy(p) { const k = p.kind + '/' + p.namespace + '/' + p.name; this.whyOpen = this.whyOpen === k ? '' : k; },
    onTableFocus() {
      // keyboard focus is shown on the selected row, so make sure a row is selected
      if (!this.selKey) { const r = this.visibleRows()[0]; if (r) this.selKey = r.key; }
    },

    // ---- keyboard on tables ----
    onTableKey(e) {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === 'ArrowDown') { e.preventDefault(); this.moveSel(1); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); this.moveSel(-1); }
      else if (e.key === 'Home') { e.preventDefault(); this.moveSel(-1e9); }
      else if (e.key === 'End') { e.preventDefault(); this.moveSel(1e9); }
      else if (e.key === 'Enter' && e.target === e.currentTarget) {
        const row = this.rows().find(r => r.key === this.selKey);
        if (row) { e.preventDefault(); location.hash = this.objHref(row); }
      }
    },
    moveSel(d) {
      const list = this.visibleRows();
      if (!list.length) return;
      let i = list.findIndex(r => r.key === this.selKey);
      i = i < 0 ? (d > 0 ? 0 : list.length - 1) : Math.min(list.length - 1, Math.max(0, i + d));
      const row = list[i];
      this.selKey = row.key;
      this.scrollRowIntoView();
      if (this.drawer.open && this.docked()) {
        // the docked panel follows the selection; focus stays in the table
        this._noFocus = true;
        const href = this.objHref(row);
        try { history.replaceState(null, '', href); } catch (e) { /* ignore */ }
        this.route();
      }
    },
    scrollRowIntoView() {
      this.$nextTick(() => {
        const el = document.getElementById('row-' + this.cssId(this.selKey));
        if (el) { const top = 64 + 44; const r = el.getBoundingClientRect(); if (r.top < top || r.bottom > window.innerHeight) el.scrollIntoView({ block: 'center' }); }
      });
    },
    openRow(row, e) {
      if (e && e.target && e.target.closest('a,button,input,select,summary')) return;
      this.selKey = row.key;
      location.hash = this.objHref(row);
    },
    openProblem(p, e) {
      if (e && e.target && e.target.closest('a,button')) return;
      location.hash = this.objHref(p);
    },
    // sidebar problem flag / KPI: land on the list with the matching chip selected
    goProblems(kind) {
      const h = this.health[kind] || {};
      const st = (h.error || 0) > 0 ? 'error' : ((h.warn || 0) > 0 ? 'warn' : 'unknown');
      location.hash = `#/${kind}?status=${st}`;
    },
    firstProblemHref() {
      const g = this.health.gateways || {}, r = this.health.routes || {};
      const sev = (h) => (h.error || 0) > 0 ? 'error' : ((h.warn || 0) > 0 ? 'warn' : ((h.unknown || 0) > 0 ? 'unknown' : ''));
      if (sev(r)) return `#/routes?status=${sev(r)}`;
      if (sev(g)) return `#/gateways?status=${sev(g)}`;
      return '#/routes';
    },
    navHealth(kind) { const h = this.health[kind] || {}; if ((h.error || 0) > 0) return 'error'; if ((h.warn || 0) > 0) return 'warn'; return ''; },
    navProblems(kind) { const h = this.health[kind] || {}; return (h.error || 0) + (h.warn || 0); },
    addrShown(g) {
      const a = g.addresses || [];
      const key = g.namespace + '/' + g.name;
      return (this.addrExpanded[key] || a.length <= this.addrLimit) ? a : a.slice(0, this.addrLimit);
    },
    isAddrExpanded(key) { return !!this.addrExpanded[key]; },
    toggleAddr(key) { this.addrExpanded[key] = !this.addrExpanded[key]; },
    healthyPct() {
      const g = this.overview.health?.gateways || {}, r = this.overview.health?.routes || {};
      const tot = (g.ok || 0) + (g.warn || 0) + (g.error || 0) + (g.unknown || 0) + (r.ok || 0) + (r.warn || 0) + (r.error || 0) + (r.unknown || 0);
      if (!tot) return 100;
      return Math.round(((g.ok || 0) + (r.ok || 0)) / tot * 100);
    },

    // providers with gateways first (stable), the rest after; long lists collapse behind "Show all N"
    PROV_LIMIT: 6,
    providersSorted() { return this.providers.map((p, i) => [p, i]).sort((a, b) => ((b[0].gateways > 0) - (a[0].gateways > 0)) || a[1] - b[1]).map(x => x[0]); },
    providersShown() { const l = this.providersSorted(); return this.provAll ? l : l.slice(0, this.PROV_LIMIT); },
    provHref(p) { const c = (p.controllers || []); return c.length === 1 ? '#/gatewayclasses?q=' + encodeURIComponent(c[0]) : '#/gatewayclasses'; },

    // ---- overview problems: grouped by severity, with plain-English explanations ----
    problemCounts() {
      const p = this.overview.problems || [];
      return { fix: p.filter(x => x.health === 'error' || x.health === 'warn').length, unknown: p.filter(x => x.health === 'unknown').length };
    },
    problemGroups() {
      const p = this.overview.problems || [];
      const defs = [
        { key: 'error', label: 'Errors', hint: 'Traffic is failing or a resource was rejected' },
        { key: 'warn', label: 'Warnings', hint: 'Working, but degraded' },
        { key: 'unknown', label: 'Unknown', hint: 'Not confirmed by a controller for the current spec' },
      ];
      return defs.map(d => ({ ...d, items: p.filter(x => x.health === d.key) })).filter(g => g.items.length);
    },
    groupOpen(k) {
      if (this.groupsOpen[k] !== undefined) return this.groupsOpen[k];
      const hasErrors = (this.overview.problems || []).some(x => x.health === 'error');
      return !(k === 'unknown' && hasErrors);
    },
    toggleGroup(k) { this.groupsOpen = { ...this.groupsOpen, [k]: !this.groupOpen(k) }; },
    problemRows(p) {
      const rows = [];
      if (p.details && p.details.length) {
        for (const d of p.details) {
          rows.push({
            text: d.type ? (d.listener ? 'listener ' + d.listener + ' · ' : '') + d.type + ': ' + (d.reason || d.status) : (d.reason || 'Condition not met'),
            msg: d.message || '', exp: this.explain(d.reason || d.message),
            // a row with its own severity (certificate issues) is drawn at that level, whatever the parent's health
            level: d.severity || p.health,
          });
        }
      } else {
        for (const t of (p.reasons || [])) rows.push({ text: t, msg: '', exp: this.explain(this.reasonToken(t)), level: p.health });
      }
      if (!rows.length) rows.push({ text: p.health === 'unknown' ? 'Not reported by a controller' : 'Condition not met', msg: '', exp: null, level: p.health });
      return rows;
    },
    reasonToken(t) {
      const s = String(t || '');
      if (/^no parent status/i.test(s)) return 'No parent status';
      if (/^stale status/i.test(s)) return 'Stale status';
      const m = s.match(/([A-Za-z]+)\)?\s*$/);
      return m ? m[1] : s;
    },
    kebab(s) { return String(s || '').replace(/[\s_]+/g, '-').replace(/([a-z0-9])([A-Z])/g, '$1-$2').toLowerCase(); },
    explainKey(key) {
      const db = window.GATEWAY_REASONS || {};
      const e = db[key];
      if (!e) return null;
      return { ...e, href: e.guide === false ? null : (e.href || '#/learn/troubleshooting/' + this.kebab(key)) };
    },
    explain(reason) {
      if (!reason) return null;
      const r = String(reason);
      if (/^no parent status/i.test(r)) return this.explainKey('No parent status');
      if (/^stale status/i.test(r)) return this.explainKey('Stale status');
      return this.explainKey(r);
    },

    // ---- traffic metrics helpers ----
    mxState(r) {
      if (!this.ctx.metricsEnabled) return 'off';
      if (this.routeMx(r)) return 'data';
      return this.routeMetricsLoaded ? 'none' : 'loading';
    },
    typeSortHint() { return ''; },

    // ---- formatters (units chosen by magnitude, ticks stay distinct) ----
    _trim(v, d) { return Number(v.toFixed(d)).toString(); },
    fmtLatency(ms) {
      if (ms == null || isNaN(ms)) return '—';
      if (ms <= 0) return '0 ms';
      if (ms < 1) return Math.round(ms * 1000) + ' µs';
      if (ms < 1000) return this._trim(ms, ms < 10 ? 2 : (ms < 100 ? 1 : 0)) + ' ms';
      return this._trim(ms / 1000, 2) + ' s';
    },
    fmtRps(v) {
      if (v == null || isNaN(v)) return '—';
      if (v <= 0) return '0 req/s';
      if (v < 0.01) return '<0.01 req/s';
      return this._trim(v, v >= 100 ? 0 : (v >= 10 ? 1 : 2)) + ' req/s';
    },
    fmtRpsNum(v) { return this.fmtRps(v).replace(' req/s', ''); },
    fmtErr(v) {
      if (v == null || isNaN(v)) return '—';
      const p = v * 100;
      if (p <= 0) return '0%';
      if (p < 0.01) return '<0.01%';
      return this._trim(p, p >= 10 ? 0 : (p >= 1 ? 1 : 2)) + '%';
    },
    // ---- detail panel ----
    DRAWER_KINDS: ['GatewayClass', 'Gateway', 'HTTPRoute', 'GRPCRoute', 'TLSRoute', 'TCPRoute', 'AIGatewayRoute', 'SecurityPolicy', 'ClientTrafficPolicy', 'BackendTrafficPolicy', 'BackendSecurityPolicy'],
    isDrawerKind(kind) { return this.DRAWER_KINDS.includes(kind); },
    // Opening an object is a navigation: the hash is the source of truth (see route()).
    openObj(o) {
      if (!o || !o.kind) return;
      if (!this.DRAWER_KINDS.includes(o.kind)) {
        this.notify(o.kind + ' ' + (o.namespace ? o.namespace + '/' : '') + o.name + ' is not a Gateway API object');
        return;
      }
      location.hash = this.objHref(o);
    },
    async loadObject(o, tab, focusPanel) {
      if (!this.DRAWER_KINDS.includes(o.kind)) { this.notify('Unknown resource kind: ' + o.kind); return; }
      if (!this.drawer.open && focusPanel !== false) this.lastFocused = document.activeElement;
      let keepTab = tab || (this.drawer.open ? this.drawer.tab : 'summary');
      const isRoute = this.routeKinds.includes(o.kind);
      if (keepTab === 'metrics' && !(isRoute && this.ctx.metricsEnabled)) keepTab = 'summary';
      if (!['summary', 'metrics', 'related', 'yaml'].includes(keepTab)) keepTab = 'summary';
      const win = this.drawer.charts ? this.drawer.charts.window : 30;
      const sameObj = this.drawer.open && this.drawer.name === o.name && this.drawer.namespace === (o.namespace || '');
      this.drawer = { open: true, tab: keepTab, kind: o.kind, name: o.name, namespace: o.namespace || '', yaml: '', raw: null, loading: true, error: '', health: sameObj ? this.drawer.health : '', stale: false, generation: null, observedGeneration: null, unreportedParents: [], certificates: {}, related: [], relatedIncomplete: [], relatedLoading: true, conflicts: [],
                      charts: { loading: false, window: win, loaded: false, rps: [], p95Ms: [], errorRate: [], hover: {} } };
      const token = this._drawerToken = (this._drawerToken || 0) + 1;
      if (keepTab === 'metrics') this.loadCharts();
      if (focusPanel !== false) setTimeout(() => { const el = this.docked() ? this.$refs.panel : this.$refs.drawerClose; el && el.focus(); }, 60);
      const kinds = o.implicit && isRoute ? this.routeKinds : [o.kind];
      let found = null, lastErr = null;
      for (const kind of kinds) {
        const q = o.namespace ? `&namespace=${encodeURIComponent(o.namespace)}` : '';
        const base = `kind=${encodeURIComponent(kind)}&name=${encodeURIComponent(o.name)}${q}`;
        try { found = { kind, base, d: await this.api('/api/object?' + base) }; break; }
        catch (e) { lastErr = e; if (this._drawerToken !== token) return; }
      }
      if (this._drawerToken !== token) return;  // superseded by another navigation
      if (!found) {
        this.drawer.error = String(lastErr && lastErr.message || lastErr || 'not found');
        this.drawer.loading = false; this.drawer.relatedLoading = false;
        return;
      }
      this.drawer.kind = found.kind;
      this.drawer.raw = found.d.raw; this.drawer.yaml = found.d.yaml;
      this.drawer.certificates = found.d.certificates || {}; this.drawer.conflicts = found.d.conflicts || [];
      // prefer the health the backend computed; fall back to a client-side estimate on older backends
      this.drawer.health = found.d.health || this.rowHealth(found.kind, o) || this.drawerHealth();
      // status freshness, computed by the backend (absent on older backends)
      this.drawer.stale = !!found.d.stale;
      this.drawer.generation = found.d.generation ?? null;
      this.drawer.observedGeneration = found.d.observedGeneration ?? null;
      this.drawer.unreportedParents = found.d.unreportedParents || [];
      this.drawer.loading = false;
      this.api('/api/related?' + found.base)
        .then(d => { if (this._drawerToken === token) { this.drawer.related = d.items; this.drawer.relatedIncomplete = d.incomplete || []; } })
        .catch(() => { if (this._drawerToken === token) this.drawer.related = []; })
        .finally(() => { if (this._drawerToken === token) this.drawer.relatedLoading = false; });
    },
    rowHealth(kind, o) {
      const r = this.rowsRaw().find(x => x.name === o.name && x.namespace === (o.namespace || '') && x.kind === kind);
      return r ? r.health : '';
    },
    // Listeners of the open Gateway with their own conditions (status.listeners is the source of listenerConditions).
    gatewayListeners() {
      const raw = this.drawer.raw || {};
      const st = {};
      for (const s of ((raw.status || {}).listeners || [])) st[s.name] = s;
      return ((raw.spec || {}).listeners || []).map(l => {
        const s = st[l.name] || {};
        const conds = (s.conditions || []);
        const bad = conds.some(c => !this.condNegative(c) && this.condIsProblem(c));
        const warn = conds.some(c => this.condNegative(c) && this.condIsProblem(c));
        const unk = !conds.length || conds.some(c => c.status === 'Unknown');
        return { name: l.name, protocol: l.protocol, port: l.port, hostname: l.hostname || '',
                 attachedRoutes: s.attachedRoutes ?? 0, conds, certs: (this.drawer.certificates || {})[l.name] || [],
                 health: bad ? 'error' : (warn ? 'warn' : (unk ? 'unknown' : 'ok')) };
      });
    },
    // ---- listener certificates (read from cert-manager Certificate objects, never Secrets) ----
    CERT_STATE: { ok: 'Valid', expiring: 'Expiring soon', expired: 'Expired', not_ready: 'Not ready',
                  mismatch: 'Hostname mismatch', no_expiry: 'No expiry reported',
                  no_certificate: 'No Certificate found', no_cert_manager: 'cert-manager not installed',
                  not_allowed: 'Not allowed', unreadable: 'Could not be read', not_checked: 'Not checked' },
    CERT_REASON: { expired: 'CertificateExpired', not_ready: 'CertificateNotReady',
                   expiring: 'CertificateExpiring', mismatch: 'CertificateHostnameMismatch' },
    certState(s) { return this.CERT_STATE[s] || s; },
    // the Gateways list cell: the nearest expiry, or why it is unknown
    certCell(x) {
      if (!x || !x.summary) return 'Expiry unknown';
      // not ready / wrong hostname: name the problem, the date is in the tooltip
      return ['not_ready', 'mismatch'].includes(x.state) ? this.certState(x.state) : x.summary;
    },
    certTitle(x) {
      if (!x) return '';
      return x.summary ? (this.certState(x.state) + ': ' + x.summary + ' (' + x.listener + ', Secret ' + x.secret + ')')
                       : (x.reason || this.certState(x.state));
    },
    certExplain(c) { const i = (c.issues || [])[0]; return i ? this.explainKey(this.CERT_REASON[i]) : null; },
    certIssuer(c) { return c.issuer ? (c.issuer.kind + ' ' + c.issuer.name) : '—'; },
    certNames(c) { return (c.names || []).length ? c.names.join(', ') : '—'; },
    drawerHealth() {
      if (this.drawer.kind === 'Gateway') {
        const ls = this.gatewayListeners();
        if (ls.some(l => l.health === 'error')) return 'error';
      }
      const c = this.drawerCondList();
      if (!c.length) return 'unknown';
      const bad = c.filter(x => this.condIsProblem(x));
      if (!bad.length) return 'ok';
      return bad.some(x => /Accepted|ResolvedRefs|Programmed/.test(x.type)) ? 'error' : 'warn';
    },
    drawerCondList() {
      const own = this.drawer.raw?.status?.conditions;
      return own && own.length ? own : this.drawerConds();
    },
    yamlLines() { return this.drawer.yaml ? this.drawer.yaml.replace(/\n$/, '').split('\n') : []; },
    drawerConds() {
      // routes carry conditions under status.parents[].conditions
      const parents = this.drawer.raw?.status?.parents || [];
      return parents.flatMap(p => (p.conditions || []).map(c => ({ ...c, controller: p.controllerName, parent: p.parentRef ? p.parentRef.name : '' })));
    },
    drawerIsRoute() { return this.routeKinds.includes(this.drawer.kind); },
    drawerTab(tab, fromHash) {
      this.drawer.tab = tab;
      if (tab === 'metrics' && !this.drawer.charts.loaded) this.loadCharts();
      if (!fromHash) {
        // keep the tab in the URL without adding history entries
        const href = this.objHref({ kind: this.drawer.kind, name: this.drawer.name, namespace: this.drawer.namespace }, tab);
        try { history.replaceState(null, '', href); } catch (e) { /* ignore */ }
      }
    },
    windowLabel(w) { return w < 60 ? w + ' min' : (w / 60) + (w === 60 ? ' hour' : ' hours'); },
    async loadCharts() {
      const d = this.drawer;
      if (!this.ctx.metricsEnabled || !this.drawerIsRoute()) return;
      d.charts.loading = true;
      try {
        const p = new URLSearchParams({ namespace: d.namespace, name: d.name, window: d.charts.window });
        const r = await this.api('/api/metrics/route?' + p.toString());
        d.charts.rps = r.rps || []; d.charts.p95Ms = r.p95Ms || []; d.charts.errorRate = r.errorRate || [];
        d.charts.loaded = true;
      } catch (e) { d.charts.rps = []; d.charts.p95Ms = []; d.charts.errorRate = []; d.charts.loaded = true; }
      finally { d.charts.loading = false; }
    },
    setChartWindow(w) { this.drawer.charts.window = w; this.loadCharts(); },

    // ---- SVG time-series chart (no chart lib); hover / keyboard read-out ----
    _niceMax(v) {
      if (!(v > 0)) return 1;
      const pow = Math.pow(10, Math.floor(Math.log10(v)));
      const n = v / pow;
      const step = n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10;
      return step * pow;
    },
    _hhmm(ts) { const d = new Date(ts * 1000); return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); },
    _num(v, max) {
      // axis ticks: enough decimals that 0 / half / max stay distinct
      const d = max >= 100 ? 0 : (max >= 10 ? 1 : (max >= 1 ? 1 : (max >= 0.1 ? 2 : 3)));
      return Number(v.toFixed(d)).toString();
    },
    axisFmt(unit, v, max) {
      if (unit === 'rps') return this._num(v, max);
      if (unit === 'pct') { const p = v * 100, pm = max * 100; return Number(p.toFixed(pm >= 10 ? 0 : (pm >= 1 ? 1 : 2))).toString() + '%'; }
      // latency (ms): pick µs / ms / s from the axis maximum so ticks never collapse to "0ms"
      if (max < 1) return Math.round(v * 1000) + 'µs';
      if (max >= 1000) return this._num(v / 1000, max / 1000) + 's';
      return this._num(v, max) + 'ms';
    },
    pointFmt(unit, v) { return unit === 'rps' ? this.fmtRps(v) : (unit === 'pct' ? this.fmtErr(v) : this.fmtLatency(v)); },
    chartPts(ch) { return this.drawer.charts[ch.key] || []; },
    chartIdx(ch) {
      const pts = this.chartPts(ch);
      const h = this.drawer.charts.hover[ch.key];
      return h == null ? null : Math.max(0, Math.min(pts.length - 1, h));
    },
    chartReadout(ch) {
      const pts = this.chartPts(ch);
      if (!pts.length) return 'no data';
      const i = this.chartIdx(ch);
      if (i == null) return this.pointFmt(ch.unit, pts[pts.length - 1][1]) + ' now';
      return this._hhmm(pts[i][0]) + ' · ' + this.pointFmt(ch.unit, pts[i][1]);
    },
    chartMove(e, ch) {
      const pts = this.chartPts(ch); if (pts.length < 1) return;
      const r = e.currentTarget.getBoundingClientRect();
      const W = 380, padL = 42, padR = 8;
      const x = (e.clientX - r.left) / r.width * W;
      const f = Math.max(0, Math.min(1, (x - padL) / (W - padL - padR)));
      const t0 = pts[0][0], t1 = pts[pts.length - 1][0], t = t0 + f * (t1 - t0);
      let best = 0, bd = Infinity;
      pts.forEach((p, i) => { const dd = Math.abs(p[0] - t); if (dd < bd) { bd = dd; best = i; } });
      this.drawer.charts.hover = { ...this.drawer.charts.hover, [ch.key]: best };
    },
    chartLeave(ch) { const h = { ...this.drawer.charts.hover }; delete h[ch.key]; this.drawer.charts.hover = h; },
    chartFocus(ch) { const pts = this.chartPts(ch); if (pts.length) this.drawer.charts.hover = { ...this.drawer.charts.hover, [ch.key]: pts.length - 1 }; },
    chartStep(ch, d) {
      const pts = this.chartPts(ch); if (!pts.length) return;
      const cur = this.chartIdx(ch); const i = cur == null ? pts.length - 1 : cur;
      this.drawer.charts.hover = { ...this.drawer.charts.hover, [ch.key]: Math.max(0, Math.min(pts.length - 1, i + d)) };
    },
    chartSvg(ch) {
      const points = this.chartPts(ch);
      const W = 380, H = 140, padL = 42, padR = 8, padT = 10, padB = 20;
      if (!points || points.length < 1) {
        return `<svg viewBox="0 0 ${W} ${H}" class="chart-svg" aria-hidden="true"><text x="${W / 2}" y="${H / 2}" text-anchor="middle" class="chart-ytick" style="text-anchor:middle">No data in this window</text></svg>`;
      }
      const t0 = points[0][0], t1 = points[points.length - 1][0];
      const dataMax = Math.max(...points.map(p => p[1]), ch.unit === 'pct' ? 0.01 : 0);
      const ymax = this._niceMax(dataMax || (ch.unit === 'ms' ? 1 : 1));
      const plotW = W - padL - padR, plotH = H - padT - padB;
      const single = points.length === 1 || t1 === t0;
      const X = t => single ? padL + plotW / 2 : padL + ((t - t0) / (t1 - t0)) * plotW;
      const Y = v => padT + plotH - (v / ymax) * plotH;
      const line = points.map((p, i) => (i ? 'L' : 'M') + X(p[0]).toFixed(1) + ' ' + Y(p[1]).toFixed(1)).join(' ');
      const area = `M${X(t0).toFixed(1)} ${(padT + plotH).toFixed(1)} ` +
        points.map(p => `L${X(p[0]).toFixed(1)} ${Y(p[1]).toFixed(1)}`).join(' ') +
        ` L${X(t1).toFixed(1)} ${(padT + plotH).toFixed(1)} Z`;
      let grid = '';
      [0, 0.5, 1].forEach(f => {
        const v = ymax * f, y = Y(v).toFixed(1);
        grid += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" class="chart-grid"/>` +
          `<text x="${padL - 6}" y="${(+y + 3).toFixed(1)}" class="chart-ytick">${this.axisFmt(ch.unit, v, ymax)}</text>`;
      });
      let xl = '';
      (single ? [[t0, 'middle']] : [[t0, 'start'], [(t0 + t1) / 2, 'middle'], [t1, 'end']]).forEach(([t, a]) => {
        xl += `<text x="${X(t).toFixed(1)}" y="${H - 5}" text-anchor="${a}" class="chart-xtick">${this._hhmm(t)}</text>`;
      });
      const uid = 'g' + Math.random().toString(36).slice(2, 7);
      // with only a few samples, mark each one so the chart stays readable
      const dots = points.length <= 8 ? points.map(p => `<circle cx="${X(p[0]).toFixed(1)}" cy="${Y(p[1]).toFixed(1)}" r="3" class="chart-pt"/>`).join('') : '';
      let cursor = '';
      const hi = this.chartIdx(ch);
      if (hi != null && points[hi]) {
        const cx = X(points[hi][0]).toFixed(1), cy = Y(points[hi][1]).toFixed(1);
        cursor = `<line x1="${cx}" y1="${padT}" x2="${cx}" y2="${padT + plotH}" class="chart-cursor"/><circle cx="${cx}" cy="${cy}" r="4.5" class="chart-dot"/>`;
      }
      return `<svg viewBox="0 0 ${W} ${H}" class="chart-svg" aria-hidden="true">` +
        `<defs><linearGradient id="${uid}" x1="0" y1="0" x2="0" y2="1">` +
        `<stop offset="0" stop-color="currentColor" stop-opacity="0.22"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/></linearGradient></defs>` +
        grid + (points.length > 1 ? `<path d="${area}" fill="url(#${uid})"/>` : '') +
        `<path d="${line}" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>` + dots + cursor +
        xl + `</svg>`;
    },
    openNode(n) {
      if (!n.ref || !n.ref.kind || n.ref.kind === 'Service') {
        this.notify(n.ref?.kind === 'Service' ? 'Backend Service: ' + n.label : n.label);
        return;
      }
      if (n.reduced) { this.notify('Gateway ' + n.label + ' is in a namespace you cannot see'); return; }
      this.openObj(n.ref);
    },

    // ---- route traffic metrics (Prometheus), scoped to the loaded routes ----
    async loadRouteMetricsFor(items) {
      if (!this.ctx.metricsEnabled || !items || !items.length) { this.routeMetricsLoaded = true; return; }
      let merged = {};
      try {
        for (let i = 0; i < items.length; i += 100) {
          const keys = items.slice(i, i + 100).map(r => r.namespace + '/' + r.name).join(',');
          const d = await this.api('/api/metrics/routes?keys=' + encodeURIComponent(keys));
          merged = { ...merged, ...(d.items || {}) };
        }
        this.routeMetrics = merged;
      } catch (e) { /* metrics are best-effort */ }
      this.routeMetricsLoaded = true;
    },
    routeMx(r) { return this.routeMetrics[r.namespace + '/' + r.name] || null; },
    sparkPoints(pts, w = 80, h = 22) {
      if (!pts || pts.length < 2) return '';
      const max = Math.max(...pts, 0.0001), n = pts.length;
      return pts.map((v, i) => {
        const x = (i / (n - 1)) * w;
        const y = h - (v / max) * (h - 2) - 1;
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      }).join(' ');
    },

    // ---- write mode: create / edit / delete ----
    routeKinds: ['HTTPRoute', 'GRPCRoute', 'TLSRoute', 'TCPRoute'],
    routeHasHostnames(kind) { return kind !== 'TCPRoute'; },
    routeHasPath(kind) { return kind === 'HTTPRoute'; },
    blankRule() {
      return { path: { type: 'PathPrefix', value: '/' }, backends: [{ name: '', port: 80, weight: '' }],
               rewritePrefix: '', setHeaders: [], timeoutRequest: '', timeoutBackend: '' };
    },
    blankForm() {
      return {
        kind: 'HTTPRoute',
        name: 'my-route',
        namespace: this.namespace !== 'all' ? this.namespace : 'default',
        parent: { name: '', namespace: '', sectionName: '' },
        hostnames: [''],
        rules: [this.blankRule()],
      };
    },
    // A plain YAML scalar has no escapes: quote every value the form carries (the form is
    // pre-filled from the object under edit), so that a newline or ": " in a hostile object
    // field cannot add keys or a second document. A value that YAML reads as a number, a
    // date, a boolean or null is quoted too; only a name, a path or a duration stays plain.
    _yq(v) {
      const s = String(v ?? '');
      const plain = /^(?:[A-Za-z/][\w./-]*|\d+(?:ms|s|m|h))$/.test(s) && !/^(?:true|false|yes|no|on|off|null|y|n)$/i.test(s);
      return plain ? s : JSON.stringify(s);
    },
    formToYaml() {
      const f = this.editor.form, L = [];
      const kind = f.kind || 'HTTPRoute';
      const apiv = (kind === 'TLSRoute' || kind === 'TCPRoute') ? 'v1alpha2' : 'v1';
      const isHttp = kind === 'HTTPRoute';
      L.push('apiVersion: gateway.networking.k8s.io/' + apiv, 'kind: ' + this._yq(kind), 'metadata:');
      L.push('  name: ' + this._yq(f.name || 'my-route'));
      L.push('  namespace: ' + this._yq(f.namespace || 'default'));
      L.push('spec:');
      if (f.parent.name) {
        L.push('  parentRefs:', '    - name: ' + this._yq(f.parent.name));
        if (f.parent.namespace) L.push('      namespace: ' + this._yq(f.parent.namespace));
        if (f.parent.sectionName) L.push('      sectionName: ' + this._yq(f.parent.sectionName));
      }
      if (this.routeHasHostnames(kind)) {
        const hosts = (f.hostnames || []).map(h => h.trim()).filter(Boolean);
        if (hosts.length) { L.push('  hostnames:'); hosts.forEach(h => L.push('    - ' + this._yq(h))); }
      }
      L.push('  rules:');
      (f.rules && f.rules.length ? f.rules : [this.blankRule()]).forEach(rule => {
        const r = [];  // relative lines (rule-item prefix added at the end)
        if (isHttp) r.push('matches:', '  - path:', '      type: ' + this._yq(rule.path.type), '      value: ' + this._yq(rule.path.value || '/'));
        const filters = [];
        if (rule.rewritePrefix) filters.push('- type: URLRewrite', '  urlRewrite:', '    path:', '      type: ReplacePrefixMatch', '      replacePrefixMatch: ' + this._yq(rule.rewritePrefix));
        const setH = (rule.setHeaders || []).filter(h => h.name && h.name.trim());
        if (setH.length) {
          filters.push('- type: RequestHeaderModifier', '  requestHeaderModifier:', '    set:');
          setH.forEach(h => filters.push('      - name: ' + this._yq(h.name), '        value: ' + this._yq(h.value ?? '')));
        }
        if (filters.length) { r.push('filters:'); filters.forEach(l => r.push('  ' + l)); }
        if (rule.timeoutRequest || rule.timeoutBackend) {
          r.push('timeouts:');
          if (rule.timeoutRequest) r.push('  request: ' + this._yq(rule.timeoutRequest));
          if (rule.timeoutBackend) r.push('  backendRequest: ' + this._yq(rule.timeoutBackend));
        }
        const backs = (rule.backends || []).filter(b => b.name && b.name.trim());
        const list = backs.length ? backs : [{ name: 'my-service', port: 80 }];
        r.push('backendRefs:');
        list.forEach(b => {
          r.push('  - name: ' + this._yq(b.name), '    port: ' + (Number(b.port) || 80));
          if (b.weight !== '' && b.weight != null && backs.length > 1) r.push('    weight: ' + Number(b.weight));
        });
        r.forEach((ln, i) => L.push((i ? '      ' : '    - ') + ln));
      });
      return L.join('\n') + '\n';
    },
    addHostname() { this.editor.form.hostnames.push(''); },
    removeHostname(i) { this.editor.form.hostnames.splice(i, 1); if (!this.editor.form.hostnames.length) this.editor.form.hostnames.push(''); },
    addRule() { this.editor.form.rules.push(this.blankRule()); },
    removeRule(ri) { this.editor.form.rules.splice(ri, 1); if (!this.editor.form.rules.length) this.addRule(); },
    addRuleBackend(ri) { this.editor.form.rules[ri].backends.push({ name: '', port: 80, weight: '' }); },
    removeRuleBackend(ri, bi) { const bs = this.editor.form.rules[ri].backends; bs.splice(bi, 1); if (!bs.length) bs.push({ name: '', port: 80, weight: '' }); },
    addSetHeader(ri) { this.editor.form.rules[ri].setHeaders.push({ name: '', value: '' }); },
    removeSetHeader(ri, hi) { this.editor.form.rules[ri].setHeaders.splice(hi, 1); },
    editorSetTab(tab) {
      if (tab === 'form' && this.editor.mode === 'edit') this.editor.form = this.objToForm(this.editor.raw);
      if (tab === 'yaml' && this.editor.tab === 'form') this.editor.yaml = this.formToYaml();
      this.editor.tab = tab;
      if (tab === 'form') this.ensureFormServices();
    },
    // ---- namespace / service pickers ----
    async loadFormNamespaces() {
      try { this.formNamespaces = (await this.api('/api/namespaces/all')).namespaces || []; }
      catch (e) { this.formNamespaces = this.namespaces.slice(); }
    },
    async ensureFormServices() {
      const ns = this.editor.form && this.editor.form.namespace;
      if (!ns || this.formServices.ns === ns) return;
      this.formServices = { ns, items: [], loading: true };
      try { this.formServices.items = (await this.api('/api/services?namespace=' + encodeURIComponent(ns))).items || []; }
      catch (e) { this.formServices.items = []; }
      finally { this.formServices.loading = false; }
    },
    comboStyle(rect) {
      // position the dropdown with position:fixed so it escapes the modal's
      // overflow clipping; flip above the input when there's no room below.
      if (!rect) return '';
      const below = window.innerHeight - rect.bottom;
      const base = `position:fixed;left:${Math.round(rect.left)}px;width:${Math.round(rect.width)}px;right:auto;z-index:90;`;
      if (below < 220 && rect.top > below) {
        return base + `bottom:${Math.round(window.innerHeight - rect.top + 4)}px;top:auto;`;
      }
      return base + `top:${Math.round(rect.bottom + 4)}px;`;
    },
    serviceNames() { return this.formServices.items.map(s => s.name); },
    servicePorts(name) { const s = this.formServices.items.find(x => x.name === name); return s ? s.ports : []; },
    // ---- gateway / listener pickers ----
    async loadFormGateways() {
      try {
        const items = (await this.api('/api/gateways')).items || [];
        this.formGateways = items.map(g => ({ name: g.name, namespace: g.namespace,
          listeners: (g.listeners || []).map(l => l.name).filter(Boolean) }));
      } catch (e) { this.formGateways = []; }
    },
    gatewayNameOptions() { return [...new Set(this.formGateways.map(g => g.name))]; },
    gatewayNsOptions() {
      const n = this.editor.form && this.editor.form.parent.name;
      const matched = this.formGateways.filter(g => !n || g.name === n).map(g => g.namespace);
      return [...new Set(matched.length ? matched : this.formGateways.map(g => g.namespace))];
    },
    listenerOptions() {
      const p = (this.editor.form && this.editor.form.parent) || {};
      const g = this.formGateways.find(x => x.name === p.name && x.namespace === p.namespace)
             || this.formGateways.find(x => x.name === p.name);
      return g ? g.listeners : [];
    },
    pickGatewayName(name) {
      const p = this.editor.form.parent;
      p.name = name;
      const matches = this.formGateways.filter(g => g.name === name);
      if (matches.length === 1) p.namespace = matches[0].namespace;
      if (p.sectionName && !this.listenerOptions().includes(p.sectionName)) p.sectionName = '';
    },
    pickService(ri, bi, name) {
      this.editor.form.rules[ri].backends[bi].name = name;
      const ports = this.servicePorts(name);
      if (ports.length) this.editor.form.rules[ri].backends[bi].port = ports[0];
    },
    objToForm(raw) {
      const spec = (raw && raw.spec) || {}, m = (raw && raw.metadata) || {};
      const p = (spec.parentRefs || [])[0] || {};
      const rules = (spec.rules || []).map(r => {
        const path = ((r.matches || [])[0] || {}).path || { type: 'PathPrefix', value: '/' };
        let rewritePrefix = '', setHeaders = [];
        (r.filters || []).forEach(f => {
          if (f.type === 'URLRewrite' && f.urlRewrite?.path?.type === 'ReplacePrefixMatch') rewritePrefix = f.urlRewrite.path.replacePrefixMatch || '';
          if (f.type === 'RequestHeaderModifier' && f.requestHeaderModifier?.set) setHeaders = f.requestHeaderModifier.set.map(h => ({ name: h.name, value: h.value ?? '' }));
        });
        const backs = (r.backendRefs || []).map(b => ({ name: b.name || '', port: b.port || 80, weight: b.weight ?? '' }));
        return {
          path: { type: path.type || 'PathPrefix', value: path.value || '/' },
          backends: backs.length ? backs : [{ name: '', port: 80, weight: '' }],
          rewritePrefix, setHeaders,
          timeoutRequest: (r.timeouts || {}).request || '',
          timeoutBackend: (r.timeouts || {}).backendRequest || '',
        };
      });
      return {
        kind: (raw && raw.kind) || 'HTTPRoute',
        name: m.name || '', namespace: m.namespace || 'default',
        parent: { name: p.name || '', namespace: p.namespace || '', sectionName: p.sectionName || '' },
        hostnames: (spec.hostnames && spec.hostnames.length) ? spec.hostnames.slice() : [''],
        rules: rules.length ? rules : [this.blankRule()],
      };
    },
    formRepresentable(raw) {
      // the form models rules with a single match and only URLRewrite(ReplacePrefixMatch)
      // + RequestHeaderModifier(set) filters + timeouts. Anything else -> YAML only.
      if (!raw || !this.routeKinds.includes(raw.kind)) return false;
      for (const r of ((raw.spec || {}).rules || [])) {
        if ((r.matches || []).length > 1) return false;
        for (const f of (r.filters || [])) {
          if (f.type === 'URLRewrite') {
            if (f.urlRewrite?.hostname) return false;
            if (f.urlRewrite?.path && f.urlRewrite.path.type !== 'ReplacePrefixMatch') return false;
          } else if (f.type === 'RequestHeaderModifier') {
            if (f.requestHeaderModifier?.add || f.requestHeaderModifier?.remove) return false;
          } else { return false; }
        }
      }
      return true;
    },
    openCreate() {
      if (!this.canWrite()) return;
      const form = this.blankForm();
      this.editor = { open: true, mode: 'create', tab: 'form', formAvailable: true,
        title: 'New route', form, raw: null, yaml: '', busy: false, error: '', result: null, verdict: null, validating: false, dryRunSupported: this.dryRunSupported };
      this._editorReturn = document.activeElement;
      this.formServices = { ns: '', items: [], loading: false };
      this.loadFormNamespaces();
      this.loadFormGateways();
      this.ensureFormServices();
      this.focusFirst('#f-name');
    },
    openCreateYaml(title, template) {
      if (!this.canWrite()) return;
      this.editor = { open: true, mode: 'create', tab: 'yaml', formAvailable: false,
        title, form: this.blankForm(), raw: null, yaml: template, busy: false, error: '', result: null, verdict: null, validating: false, dryRunSupported: this.dryRunSupported };
      this._editorReturn = document.activeElement;
      this.$nextTick(() => this.$refs.editorArea && this.$refs.editorArea.focus());
    },
    openEdit() {
      const raw = this.drawer.raw;
      const canForm = this.formRepresentable(raw);
      this.editor = { open: true, mode: 'edit', tab: canForm ? 'form' : 'yaml', formAvailable: canForm,
        title: 'Edit ' + this.drawer.kind + ' · ' + this.drawer.name,
        form: canForm ? this.objToForm(raw) : this.blankForm(), raw,
        yaml: this.drawer.yaml || '', busy: false, error: '', result: null, verdict: null, validating: false, dryRunSupported: this.dryRunSupported };
      this._editorReturn = document.activeElement;
      this.formServices = { ns: '', items: [], loading: false };
      this.loadFormNamespaces();
      this.loadFormGateways();
      if (canForm) this.ensureFormServices();
      if (canForm) this.focusFirst('#f-name');
      else this.$nextTick(() => this.$refs.editorArea && this.$refs.editorArea.focus());
    },
    focusFirst(sel) { this.$nextTick(() => { const el = document.querySelector(sel); el && el.focus(); }); },
    closeEditor() {
      this.editor.open = false;
      const back = this._editorReturn; this._editorReturn = null;
      this.$nextTick(() => { if (back && back.focus && document.contains(back)) back.focus(); });
    },
    // Server-side dry run: the apiserver's own verdict before anything is written.
    async validateEditor() {
      if (this.editor.tab === 'form') this.editor.yaml = this.formToYaml();
      this.editor.validating = true; this.editor.error = ''; this.editor.verdict = null;
      try {
        const r = await fetch('/api/apply?dryRun=true', { method: 'POST',
          headers: { 'content-type': 'application/json' }, body: JSON.stringify({ yaml: this.editor.yaml }) });
        const data = await r.json().catch(() => ({}));
        const detail = typeof data.detail === 'string' ? data.detail : (data.detail ? JSON.stringify(data.detail) : '');
        // an older backend does not know the parameter: hide the button instead of showing a confusing error
        if (r.status === 404 || r.status === 405 || (r.status === 400 && /dry.?run|unknown|unexpected|query/i.test(detail))) {
          this.dryRunSupported = false; this.editor.dryRunSupported = false; return;
        }
        if (!r.ok) throw new Error(detail || r.statusText);
        const verb = { created: 'create', configured: 'update', updated: 'update', unchanged: 'leave unchanged' };
        const res = (data.results || []).map(x => `${verb[x.action] || x.action} ${x.kind}/${x.name}`).join(', ');
        this.editor.verdict = { ok: true, text: 'The apiserver accepts this manifest' + (res ? ': would ' + res : '') + '. Nothing was changed.' };
      } catch (e) {
        this.editor.error = 'Validation failed: ' + String(e.message || e);
      } finally { this.editor.validating = false; }
    },
    async applyEditor() {
      if (this.editor.tab === 'form') this.editor.yaml = this.formToYaml();
      this.editor.busy = true; this.editor.error = ''; this.editor.result = null; this.editor.verdict = null;
      try {
        const r = await fetch('/api/apply', { method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({ yaml: this.editor.yaml }) });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || r.statusText);
        this.editor.result = data.results || [];
        const verbs = this.editor.result.map(x => `${x.action} ${x.kind}/${x.name}`).join(', ');
        this.notify('Applied ' + (verbs || 'manifest'));
        this.closeEditor();
        await this.reload(true);
      } catch (e) {
        this.editor.error = String(e.message || e);
      } finally { this.editor.busy = false; }
    },
    deleteObj(o) {
      // in-app confirmation dialog (no native confirm()); it names the object, lists what refers to it,
      // and asks for the name to be typed for Gateways and GatewayClasses
      if (!this.canWrite() || !o) return;
      this._confirmReturn = document.activeElement;
      this.confirm = { open: true, target: o, busy: false, refs: [], refsLoading: true, typed: '', mustType: ['Gateway', 'GatewayClass'].includes(o.kind) };
      this.$nextTick(() => { const el = this.confirm.mustType ? document.getElementById('confirm-type') : this.$refs.confirmCancel; el && el.focus(); });
      const same = this.drawer.kind === o.kind && this.drawer.name === o.name && !this.drawer.relatedLoading;
      const done = (items) => { this.confirm.refs = items || []; this.confirm.refsLoading = false; };
      if (same) { done(this.drawer.related); return; }
      const q = o.namespace ? `&namespace=${encodeURIComponent(o.namespace)}` : '';
      this.api(`/api/related?kind=${encodeURIComponent(o.kind)}&name=${encodeURIComponent(o.name)}${q}`).then(d => done(d.items)).catch(() => done([]));
    },
    confirmDeleteReady() { return !this.confirm.mustType || (this.confirm.target && this.confirm.typed === this.confirm.target.name); },
    closeConfirm() {
      if (this.confirm.busy) return;
      this.confirm.open = false;
      const back = this._confirmReturn; this._confirmReturn = null;
      this.$nextTick(() => { if (back && back.focus && document.contains(back)) back.focus(); });
    },
    async confirmDelete() {
      const o = this.confirm.target;
      if (!o || !this.confirmDeleteReady()) return;
      const label = o.kind + ' ' + (o.namespace ? o.namespace + '/' : '') + o.name;
      this.confirm.busy = true;
      try {
        const q = o.namespace ? `&namespace=${encodeURIComponent(o.namespace)}` : '';
        const r = await fetch(`/api/object?kind=${encodeURIComponent(o.kind)}&name=${encodeURIComponent(o.name)}${q}`,
          { method: 'DELETE' });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || r.statusText);
        this.confirm.open = false;
        this.notify('Deleted ' + label);
        this.closeDrawer();
        await this.reload(true);
      } catch (e) {
        this.notify('Delete failed: ' + (e.message || e));
      } finally { this.confirm.busy = false; }
    },

    securityPolicyTemplate() {
      const ns = this.namespace !== 'all' ? this.namespace : 'default';
      return [
        'apiVersion: gateway.envoyproxy.io/v1alpha1',
        'kind: SecurityPolicy',
        'metadata:',
        '  name: my-policy',
        '  namespace: ' + ns,
        'spec:',
        '  targetRefs:',
        '    - group: gateway.networking.k8s.io',
        '      kind: HTTPRoute',
        '      name: my-route',
        '  # one of: basicAuth / jwt / oidc / cors / apiKeyAuth / extAuth / authorization',
        '  cors:',
        '    allowOrigins:',
        '      - "https://example.com"',
        '    allowMethods: ["GET", "POST"]',
        '',
      ].join('\n');
    },
    // ---- topology: filters, zoom, per-edge routing, directional path highlight ----
    nodeKind(t) { return { gatewayclass: 'Gateway class', gateway: 'Gateway', route: 'Route', backend: 'Backend' }[t] || t; },
    nodeIcon(t) { return { gatewayclass: 'box', gateway: 'door-open', route: 'route', backend: 'server' }[t] || 'circle'; },
    cssId(id) { return String(id).replace(/[^a-zA-Z0-9_-]/g, '_'); },
    graphGateways() { return (this.graph.nodes || []).filter(n => n.type === 'gateway'); },
    _walk(start, adj) {
      const seen = new Set(), st = [start];
      while (st.length) { const x = st.pop(); for (const y of (adj[x] || [])) if (!seen.has(y)) { seen.add(y); st.push(y); } }
      return seen;
    },
    _adj() {
      const up = {}, down = {};
      for (const e of (this.graph.edges || [])) { (down[e.source] = down[e.source] || []).push(e.target); (up[e.target] = up[e.target] || []).push(e.source); }
      return { up, down };
    },
    graphView() {
      const o = this.graphOpts;
      const key = [this._dv, o.onlyProblems, o.gw, o.showAllBackends, (this.graph.nodes || []).length].join('|');
      if (gmemo.key === key) return gmemo.view;
      const nodes = this.graph.nodes || [], edges = this.graph.edges || [];
      const { up, down } = this._adj();
      let keep = new Set(nodes.map(n => n.id));
      if (o.gw && keep.has(o.gw)) { keep = new Set([o.gw]); this._walk(o.gw, up).forEach(x => keep.add(x)); this._walk(o.gw, down).forEach(x => keep.add(x)); }
      if (o.onlyProblems) {
        const k2 = new Set();
        for (const n of nodes) if (keep.has(n.id) && n.health !== 'ok') { k2.add(n.id); this._walk(n.id, up).forEach(x => k2.add(x)); this._walk(n.id, down).forEach(x => k2.add(x)); }
        keep = new Set([...keep].filter(x => k2.has(x)));
      }
      const routes = nodes.filter(n => n.type === 'route' && keep.has(n.id)).length;
      const many = routes > 40;
      let hidden = 0;
      if (many && !o.showAllBackends) {
        for (const n of nodes) if (n.type === 'backend' && keep.has(n.id) && n.health === 'ok') { keep.delete(n.id); hidden++; }
      }
      const order = [
        { type: 'gatewayclass', title: 'Gateway Classes' }, { type: 'gateway', title: 'Gateways' },
        { type: 'route', title: 'Routes' }, { type: 'backend', title: 'Backends' },
      ];
      // order nodes to keep edges short and avoid crossings: classes as given, gateways by class then name,
      // routes grouped by their parent gateway (gateway order, then name), backends by the first route using them
      const byType = (t) => nodes.filter(n => n.type === t && keep.has(n.id));
      const classes = byType('gatewayclass');
      const cIdx = new Map(classes.map((n, i) => [n.id, i]));
      const gwClass = (g) => { const p = (up[g.id] || []).find(x => cIdx.has(x)); return p === undefined ? 1e9 : cIdx.get(p); };
      const gateways = byType('gateway').slice().sort((a, b) => gwClass(a) - gwClass(b) || String(a.label).localeCompare(b.label));
      const gIdx = new Map(gateways.map((n, i) => [n.id, i]));
      const routeGw = (r) => { const idx = (up[r.id] || []).filter(x => gIdx.has(x)).map(x => gIdx.get(x)); return idx.length ? Math.min(...idx) : 1e9; };
      const routesN = byType('route').slice().sort((a, b) => routeGw(a) - routeGw(b) || String(a.label).localeCompare(b.label));
      const bIdx = new Map(); let bi = 0;
      for (const r of routesN) for (const t of (down[r.id] || [])) if (!bIdx.has(t)) bIdx.set(t, bi++);
      const backends = byType('backend').slice().sort((a, b) => (bIdx.has(a.id) ? bIdx.get(a.id) : 1e9) - (bIdx.has(b.id) ? bIdx.get(b.id) : 1e9) || String(a.label).localeCompare(b.label));
      const ordered = { gatewayclass: classes, gateway: gateways, route: routesN, backend: backends };
      const view = {
        cols: order.map(c => ({ ...c, nodes: ordered[c.type] || [] })),
        edges: edges.filter(e => keep.has(e.source) && keep.has(e.target)),
        hidden, many,
      };
      gmemo.key = key; gmemo.view = view;
      return view;
    },
    graphColumns() { return this.graphView().cols; },
    afterGraphChange() {
      if (this.view !== 'topology') return;
      this.$nextTick(() => {
        this.drawEdges();
        const cols = this.$refs.graphCols;
        // the graph can become visible or change size after data arrives: redraw whenever its box changes
        if (cols && !this._ro && window.ResizeObserver) {
          this._ro = new ResizeObserver(() => requestAnimationFrame(() => this.drawEdges()));
          this._ro.observe(cols);
        }
      });
    },
    graphSizer() { return `width:${Math.ceil(this.graphDims.w * this.graphOpts.zoom)}px;height:${Math.ceil(this.graphDims.h * this.graphOpts.zoom)}px`; },
    zoomBy(d) { this.graphOpts.zoom = Math.max(0.4, Math.min(1.6, Math.round((this.graphOpts.zoom + d) * 100) / 100)); },
    zoomFit() {
      const wrap = this.$refs.graphWrap; if (!wrap || !this.graphDims.w) return;
      this.graphOpts.zoom = Math.max(0.4, Math.min(1.2, Math.floor((wrap.clientWidth - 40) / this.graphDims.w * 100) / 100));
    },
    hover(id) {
      const { up, down } = this._adj();
      // the full path only: ancestors (class, gateway) and descendants (routes, backends), not siblings
      const rel = new Set([id]);
      this._walk(id, up).forEach(x => rel.add(x));
      this._walk(id, down).forEach(x => rel.add(x));
      this.hoverId = id; this.related = rel;
      this.highlightEdges();
    },
    unhover() { this.hoverId = null; this.related = new Set(); this.highlightEdges(); },
    drawEdges() {
      const svg = this.$refs.edges, cols = this.$refs.graphCols;
      if (!svg || !cols || this.view !== 'topology') return;
      const W = cols.offsetWidth, H = cols.offsetHeight;
      if (this.graphDims.w !== W || this.graphDims.h !== H) this.graphDims = { w: W, h: H };
      const wrap = this.$refs.graphWrap;
      if (!this._fitDone && W > 0 && wrap && wrap.clientWidth > 0) { this._fitDone = true; if (W + 40 > wrap.clientWidth) this.graphOpts.zoom = Math.max(0.4, Math.min(1, Math.floor((wrap.clientWidth - 40) / W * 100) / 100)); }
      svg.setAttribute('width', W); svg.setAttribute('height', H);
      svg.style.width = W + 'px'; svg.style.height = H + 'px';
      const view = this.graphView();
      const pos = {};
      for (const c of view.cols) for (const n of c.nodes) {
        const el = document.getElementById('node-' + this.cssId(n.id));
        if (el) pos[n.id] = { x: el.offsetLeft, y: el.offsetTop, w: el.offsetWidth, h: el.offsetHeight };
      }
      // spread edge ends along the node's side so edges from one gateway fan out instead of forming one bundle
      const out = {}, inn = {};
      for (const e of view.edges) { if (!pos[e.source] || !pos[e.target]) continue; (out[e.source] = out[e.source] || []).push(e); (inn[e.target] = inn[e.target] || []).push(e); }
      const slotOut = {}, slotIn = {};
      for (const [id, list] of Object.entries(out)) { list.sort((a, b) => pos[a.target].y - pos[b.target].y); list.forEach((e, i) => { slotOut[e.source + '>' + e.target] = [i, list.length]; }); }
      for (const [id, list] of Object.entries(inn)) { list.sort((a, b) => pos[a.source].y - pos[b.source].y); list.forEach((e, i) => { slotIn[e.source + '>' + e.target] = [i, list.length]; }); }
      const NS = 'http://www.w3.org/2000/svg';
      svg.replaceChildren();
      for (const e of view.edges) {
        const s = pos[e.source], t = pos[e.target];
        if (!s || !t) continue;
        const [oi, on] = slotOut[e.source + '>' + e.target], [ii, inn_] = slotIn[e.source + '>' + e.target];
        const ax = s.x + s.w, ay = s.y + 8 + (s.h - 16) * (oi + 1) / (on + 1);
        const bx = t.x, by = t.y + 8 + (t.h - 16) * (ii + 1) / (inn_ + 1);
        const k = Math.max(40, (bx - ax) * 0.5);  // smooth S-curve with horizontal tangents; no shared channel
        const p = document.createElementNS(NS, 'path');
        p.id = `edge-${this.cssId(e.source)}__${this.cssId(e.target)}`;
        p.setAttribute('d', `M${ax},${ay} C${ax + k},${ay} ${bx - k},${by} ${bx},${by}`);
        p.setAttribute('fill', 'none');
        p.style.stroke = 'var(--line-strong)';
        p.setAttribute('stroke-width', '1.4');
        svg.appendChild(p);
      }
      this.highlightEdges();
    },
    highlightEdges() {
      const svg = this.$refs.edges; if (!svg) return;
      const on = !!(this.hoverId && this.related.size);
      for (const p of svg.querySelectorAll('path')) {
        const [s, t] = p.id.replace('edge-', '').split('__');
        const active = on && this.isRelatedEdge(s, t);
        p.style.stroke = active ? 'var(--accent)' : 'var(--line-strong)';
        p.setAttribute('stroke-width', active ? '2.5' : '1.25');
        p.setAttribute('opacity', on ? (active ? '1' : '0.08') : '0.85');
      }
    },
    isRelatedEdge(sCss, tCss) {
      let inS = false, inT = false;
      for (const id of this.related) { const c = this.cssId(id); if (c === sCss) inS = true; if (c === tCss) inT = true; }
      return inS && inT;
    },

    // ---- panel close / escape / focus trap ----
    hideDrawer() {
      this.drawer.open = false;
      this._drawerToken = (this._drawerToken || 0) + 1;
      this.$nextTick(() => {
        let el = this.lastFocused && document.contains(this.lastFocused) ? this.lastFocused : null;
        if (!el && this.selKey) el = document.querySelector('#row-' + this.cssId(this.selKey) + ' a.cell-link');
        if (el && el.focus && (!document.activeElement || document.activeElement === document.body || this.$refs.panel.contains(document.activeElement))) el.focus();
      });
    },
    closeDrawer() {
      this.hideDrawer();
      const back = this.returnHash || ('#/' + this.view);
      if (location.hash !== back) location.hash = back;
    },
    closeShortcuts() {
      this.shortcuts.open = false;
      const back = this._scReturn; this._scReturn = null;
      this.$nextTick(() => { if (back && back.focus && document.contains(back)) back.focus(); });
    },
    // ---- diagnostics bundle export ----
    openDiagExport(scope) {
      const ns = scope === 'gateway' ? this.drawer.namespace
                                     : (this.namespace !== 'all' ? this.namespace : '');
      if (!ns) return;
      this.diagExport = { open: true, scope, namespace: ns,
                          gateway: scope === 'gateway' ? this.drawer.name : '',
                          redact: true, busy: false, error: '' };
      this._diagReturn = document.activeElement;
      this.$nextTick(() => this.$refs.diagExportGo && this.$refs.diagExportGo.focus());
    },
    closeDiagExport() {
      if (!this.diagExport.open) return;
      this.diagExport.open = false;
      const back = this._diagReturn; this._diagReturn = null;
      this.$nextTick(() => { if (back && back.focus && document.contains(back)) back.focus(); });
    },
    diagExportScope() {
      const d = this.diagExport;
      return d.scope === 'gateway' ? d.namespace + '/' + d.gateway : d.namespace;
    },
    async runDiagExport() {
      const d = this.diagExport;
      const scope = d.scope === 'gateway'
        ? 'gateway=' + encodeURIComponent(d.namespace + '/' + d.gateway)
        : 'namespace=' + encodeURIComponent(d.namespace);
      d.busy = true; d.error = '';
      try {
        const r = await fetch('/api/diagnostics?' + scope + '&redact=' + (d.redact ? 'true' : 'false'));
        if (r.status === 401 || r.status === 403) {
          // Authorization changed under us — flip into the access-denied screen.
          this.me.authEnabled = true;
          this.me.authenticated = r.status !== 401;
          this.me.allowed = false;
          this.diagExport.open = false;
          return;
        }
        if (!r.ok) {
          const detail = (await r.json().catch(() => ({}))).detail;
          throw new Error(typeof detail === 'string' ? detail : r.statusText);
        }
        const a = document.createElement('a');
        a.href = URL.createObjectURL(await r.blob());
        // the server names the file: with redaction on, the name is redacted too
        a.download = (/filename="([^"]+)"/.exec(r.headers.get('Content-Disposition') || '') || [])[1] || 'gateway-diagnostics.zip';
        document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(a.href), 10000); // Safari still reads it after the click
        this.closeDiagExport();
        this.notify('Diagnostics bundle downloaded' + (d.redact ? ' with redaction' : ''));
      } catch (e) {
        d.error = String(e.message || e);
      } finally { d.busy = false; }
    },

    openShortcuts() {
      this._scReturn = document.activeElement;
      this.shortcuts.open = true;
      this.$nextTick(() => this.$refs.shortcutsClose && this.$refs.shortcutsClose.focus());
    },
    dialogOpen() { return this.palette.open || this.editor.open || this.confirm.open || this.shortcuts.open || this.diagExport.open || this.accessDenied(); },
    onEscape() {
      const a = document.activeElement;
      if (a && a.id === 'list-filter' && this.search) { this.search = ''; this.onFilterInput(); return; }
      if (this.shortcuts.open) this.closeShortcuts();
      else if (this.confirm.open) this.closeConfirm();
      else if (this.palette.open) this.closePalette();
      else if (this.editor.open) this.closeEditor();
      else if (this.diagExport.open) this.closeDiagExport();
      else if (this.openMenu) this.openMenu = null;
      else if (this.nsPicker.open) this.nsPicker.open = false;
      else if (this.sidebarOpen) this.closeSidebar();
      else if (this.drawer.open) this.closeDrawer();
    },
    onGlobalKey(e) {
      if (e.defaultPrevented) return;
      if ((e.metaKey || e.ctrlKey) && (e.key === 'k' || e.key === 'K')) { e.preventDefault(); this.openPalette(); return; }
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const t = e.target;
      if (t && (['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) || t.isContentEditable)) return;
      if (this.dialogOpen()) return;
      if (this.chord) {
        this.chord = false; clearTimeout(this._chordT);
        const go = { o: 'overview', t: 'topology', g: 'gateways', r: 'routes', p: 'policies', d: 'diagnostics', l: 'learn', c: 'gatewayclasses', q: 'tester' }[e.key.toLowerCase()];
        if (go) { e.preventDefault(); location.hash = '#/' + go; }
        return;
      }
      if (e.key === 'g') { this.chord = true; clearTimeout(this._chordT); this._chordT = setTimeout(() => { this.chord = false; }, 1500); return; }
      if (e.key === '/') {
        const el = document.getElementById('list-filter');
        if (el && el.offsetParent !== null) { e.preventDefault(); el.focus(); el.select(); }
        return;
      }
      if (e.key === '?') { e.preventDefault(); this.openShortcuts(); }
    },
    trapTab(e) {
      const root = e.currentTarget;
      const f = [...root.querySelectorAll('a[href],button:not([disabled]),input:not([disabled]),select,textarea,summary,[tabindex]:not([tabindex="-1"])')]
        .filter(el => el.offsetParent !== null);
      if (!f.length) return;
      const first = f[0], last = f[f.length - 1];
      if (e.shiftKey && (document.activeElement === first || !root.contains(document.activeElement))) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    },

    // ---- searchable namespace picker ----
    toggleNsPicker() {
      this.nsPicker.open = !this.nsPicker.open;
      if (this.nsPicker.open) {
        this.nsPicker.q = ''; this.nsPicker.sel = 0;
        this.$nextTick(() => { this.$refs.nsInput && this.$refs.nsInput.focus(); });
      }
    },
    closeNsPicker() {
      if (!this.nsPicker.open) return;
      this.nsPicker.open = false;
      // a dismissed pop-up returns the focus to its trigger, never to the body
      this.$nextTick(() => {
        const a = document.activeElement;
        if (!a || a === document.body || a.closest('.ns-pop')) { const b = this.$refs.nsBtn; b && b.focus(); }
      });
    },
    nsResults() {
      const q = this.nsPicker.q.trim().toLowerCase();
      return q ? this.namespaces.filter(n => n.toLowerCase().includes(q)) : this.namespaces;
    },
    nsMove(d) {
      const n = this.nsResults().length + 1; // +1 for "All namespaces"
      this.nsPicker.sel = (this.nsPicker.sel + d + n) % n;
      this.$nextTick(() => { const el = document.querySelector('.ns-opt.active'); el && el.scrollIntoView({ block: 'nearest' }); });
    },
    nsEnter() {
      if (this.nsPicker.sel === 0) return this.nsSelect('all');
      const ns = this.nsResults()[this.nsPicker.sel - 1];
      if (ns) this.nsSelect(ns);
    },
    nsSelect(ns) {
      this.namespace = ns; this.closeNsPicker(); this.reload();
    },

    // ---- command palette ----
    async openPalette() {
      this._palReturn = document.activeElement;
      this.palette.open = true; this.palette.q = ''; this.palette.sel = 0;
      this.$nextTick(() => { this.$refs.paletteInput && this.$refs.paletteInput.focus(); });
      try { this.palette.items = (await this.api('/api/index')).items || []; } catch (e) {}
    },
    closePalette() {
      this.palette.open = false;
      const back = this._palReturn; this._palReturn = null;
      this.$nextTick(() => { if (back && back.focus && document.contains(back)) back.focus(); });
    },
    paletteResults() {
      const q = this.palette.q.trim().toLowerCase();
      let items = this.palette.items;
      if (q) {
        const terms = q.split(/\s+/);
        items = items.filter(r => {
          const hay = (r.name + ' ' + r.kind + ' ' + (r.namespace || '')).toLowerCase();
          return terms.every(t => hay.includes(t));
        });
      }
      return items.slice(0, 30);
    },
    paletteMove(d) {
      const n = this.paletteResults().length; if (!n) return;
      this.palette.sel = (this.palette.sel + d + n) % n;
      this.$nextTick(() => { const el = document.querySelector('.palette-item.sel'); el && el.scrollIntoView({ block: 'nearest' }); });
    },
    paletteEnter() { const r = this.paletteResults()[this.palette.sel]; if (r) this.paletteOpen(r); },
    paletteOpen(r) { this.closePalette(); this.openObj(r); },
    kindIcon(kind) {
      if (kind === 'GatewayClass') return 'box';
      if (kind === 'Gateway') return 'door-open';
      if (kind.endsWith('Route')) return 'route';
      if (kind.endsWith('Policy')) return 'shield-check';
      return 'circle';
    },

    // ---- clipboard + time ----
    copy(text, label) {
      const done = () => this.notify(label || 'Copied');
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done).catch(() => this.notify('Copy failed'));
      } else {
        const ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta);
        ta.select(); try { document.execCommand('copy'); done(); } catch (e) { this.notify('Copy failed'); }
        document.body.removeChild(ta);
      }
    },
    kubectlCmd() {
      const d = this.drawer;
      const ns = d.namespace ? ` -n ${d.namespace}` : '';
      return `kubectl${ns} get ${d.kind.toLowerCase()} ${d.name} -o yaml`;
    },
    timeAgo(iso) {
      if (!iso) return '';
      const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
      const u = [['y', 31536000], ['mo', 2592000], ['d', 86400], ['h', 3600], ['m', 60]];
      for (const [label, secs] of u) { if (s >= secs) return Math.floor(s / secs) + label + ' ago'; }
      return 'just now';
    },

    fullDate(iso) {
      if (!iso) return '';
      const d = new Date(iso);
      return isNaN(d) ? '' : d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'medium' });
    },

    notify(msg) { this.toast = msg; clearTimeout(this._toast); this._toast = setTimeout(() => this.toast = '', 2600); },
  };
}

