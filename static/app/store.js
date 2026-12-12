export const dashboardState = {
  data: {
    tasks: [],
    routes: [],
    provider_options: [],
    cabin_options: [],
    last_run: { running: false, saved: 0, errors: [] },
  },
  activeTaskView: "all",
  expandedTaskGroups: new Set(),
  pollTimer: null,
  pollInFlight: false,
  taskRenderSignature: "",
  routeRenderSignature: "",
  optionsSignature: "",
  sessionHintSignature: "",
};

export const workspaceState = {
  activeTab: localStorage.getItem("activeWorkspaceTab") || "routes",
};

export const browserProfileState = {
  data: { providers: [] },
};

export const tailState = {
  form: {
    safeBatchSize: 3,
    defaultProfiles: {},
    candidateProfileOverride: "",
    candidatesManual: false,
    savedCandidates: null,
    candidatesLoaded: false,
    touched: false,
    candidateNames: {},
  },
  job: {
    activeId: "",
    activeTimer: null,
    items: [],
    historyItems: [],
    selectedId: "",
    selected: null,
    pollFailures: 0,
  },
  results: {
    items: [],
    view: "current",
    request: 0,
    offset: 0,
    hasMore: false,
    loaded: false,
    disclosureState: new Map(),
    historySort: "date",
  },
  connection: {
    unknown: false,
    submitting: false,
  },
};

