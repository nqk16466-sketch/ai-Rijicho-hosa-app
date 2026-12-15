// API サーバーの場所。GitHub Pages に置くときは、ビルド時に VITE_API_BASE で指定する
export const API_BASE = import.meta.env.VITE_API_BASE ?? "";

async function request(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, options);
  // 公開版でログインの期限が切れたとき：ログイン画面に移る
  if (res.status === 401 && !API_BASE) {
    window.location.href = `/login?next=${encodeURIComponent(window.location.pathname)}`;
    throw new Error("ログインし直してください");
  }
  if (!res.ok) {
    let message = `エラーが起きました（${res.status}）`;
    try {
      const body = await res.json();
      if (body.detail) message = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* 本文が JSON でないときは既定のメッセージ */
    }
    throw new Error(message);
  }
  return res.json();
}

const json = (method, body) => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

function upload(path, file, extra = {}) {
  const form = new FormData();
  form.append("file", file);
  Object.entries(extra).forEach(([k, v]) => form.append(k, v));
  return request(path, { method: "POST", body: form });
}

export const api = {
  status: () => request("/api/status"),
  listMinutes: () => request("/api/minutes"),
  getMinutes: (id) => request(`/api/minutes/${id}`),
  importMinutes: (file) => upload("/api/minutes/import", file),
  // 写真を選んだ順番どおりに送り、1つの議事録（複数ページ）として取り込む
  importPages: (files) => {
    const form = new FormData();
    files.forEach((f) => form.append("files", f));
    return request("/api/minutes/import-pages", { method: "POST", body: form });
  },
  editMinutes: (id, body) => request(`/api/minutes/${id}`, json("PATCH", body)),
  rereadMinutes: (id) => request(`/api/minutes/${id}/reread`, { method: "POST" }),
  moveMinutes: (id, kind) => request(`/api/minutes/${id}/move`, json("POST", { kind })),
  registerFinance: (id) => request(`/api/minutes/${id}/finance`, { method: "POST" }),
  deleteDocument: (id) => request(`/api/documents/${id}`, { method: "DELETE" }),
  fileUrl: (id) => `${API_BASE}/api/documents/${id}/file`,
  // 質問の根拠にする資料（bylaws：規約・細則／standard：標準管理規約など／finance：財政資料）
  listReferences: () => request("/api/references"),
  addReference: (file, kind, title = "") => upload("/api/references", file, { kind, title }),
  searchMinutes: (params) => request(`/api/search/minutes?${new URLSearchParams(params)}`),
  meetingNames: () => request("/api/meeting-names"),
  // mode：decisions（過去の決議）／rules（規約・法令）／finance（財政）
  // deep：高性能（高価）なモデルで「詳しく検討」
  ask: (question, mode, deep = false) => request("/api/ask", json("POST", { question, mode, deep })),
  listEstimates: () => request("/api/estimates"),
  addEstimate: (file, project) => upload("/api/estimates", file, { project }),
  compareEstimates: (ids, viewpoint) => request("/api/estimates/compare", json("POST", { ids, viewpoint })),
  listDrafts: () => request("/api/drafts"),
  getDraft: (id) => request(`/api/drafts/${id}`),
  // AI が作った下書き（議事録案・議案書案・引継ぎ書）の Word
  docxUrl: (id) => `${API_BASE}/api/documents/${id}/docx`,
  meetmemo: (body) => request("/api/meetmemo", json("POST", body)),
  listTasks: () => request("/api/tasks"),
  updateTask: (id, body) => request(`/api/tasks/${id}`, json("PATCH", body)),
  notifyTask: (id) => request(`/api/tasks/${id}/notify`, { method: "POST" }),
  nextMeeting: (body) => request("/api/next-meeting", json("POST", body)),
  listAgendas: () => request("/api/agendas"),
  listBudgets: () => request("/api/budgets"),
  xlsxUrl: (id) => `${API_BASE}/api/documents/${id}/xlsx`,
  getSettings: () => request("/api/settings"),
  saveSettings: (body) => request("/api/settings", json("PUT", body)),
  getAiDocument: (id) => request(`/api/ai-documents/${id}`),
  checkProgress: (assignee) => request("/api/tasks/check", json("POST", { assignee })),
  listNotes: () => request("/api/handover/notes"),
  addNote: (content, author) => request("/api/handover/notes", json("POST", { content, author })),
  deleteNote: (id) => request(`/api/handover/notes/${id}`, { method: "DELETE" }),
  createHandover: (body) => request("/api/handover", json("POST", body)),
  listHandovers: () => request("/api/handovers"),
  excelUrl: () => `${API_BASE}/api/export.xlsx`,
};
